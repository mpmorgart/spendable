"""Passkeys (WebAuthn): sign in with Face ID, Touch ID or a security key.

A passkey is bound to the site's domain (the host in FT_BASE_URL), so it only works at
that address. Challenges are random, stored only as a hash, single use and valid for
five minutes. Every passkey requires user verification (Face ID, fingerprint or PIN).
"""
from __future__ import annotations

import datetime as dt
import hashlib
from urllib.parse import urlsplit

from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import (
    bytes_to_base64url,
    parse_authentication_credential_json,
    parse_client_data_json,
    parse_registration_credential_json,
)
from webauthn.helpers.exceptions import InvalidAuthenticationResponse, InvalidJSONStructure, InvalidRegistrationResponse
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from .config import get_settings
from .crypto import keyring
from .models import AuthChallenge, Passkey, User, utcnow

CHALLENGE_MINUTES = 5
MAX_PASSKEYS = 10
MAX_JSON = 20_000


class PasskeyError(Exception):
    """Shown to the user as is; never includes anything from the request."""


def origin() -> str:
    u = urlsplit(get_settings().base_url)
    return f"{u.scheme}://{u.netloc}"


def rp_id() -> str:
    return urlsplit(get_settings().base_url).hostname or "localhost"


def user_handle(user: User) -> bytes:
    """Stable per user, reveals nothing (not the id, not the email)."""
    return bytes.fromhex(keyring().blind_index(str(user.id), "webauthn.user"))


def cred_index(credential_id: bytes) -> str:
    return keyring().blind_index(bytes_to_base64url(credential_id), "webauthn.cred")


# ---------------------------------------------------------------- challenges

def _hash(challenge: bytes) -> str:
    return hashlib.sha256(challenge).hexdigest()


def _store(db: Session, challenge: bytes, purpose: str, user: User | None) -> None:
    cutoff = utcnow() - dt.timedelta(minutes=CHALLENGE_MINUTES)
    db.execute(delete(AuthChallenge).where(AuthChallenge.created_at < cutoff))
    db.add(AuthChallenge(challenge_hash=_hash(challenge), purpose=purpose, user_id=user.id if user else None))


def _take(db: Session, client_data_json: bytes, purpose: str, user: User | None) -> bytes:
    """The challenge the browser signed, if we issued it for this purpose (and user). Used up either way."""
    try:
        challenge = parse_client_data_json(client_data_json).challenge
    except Exception as exc:  # noqa: BLE001
        raise PasskeyError("That didn't work. Try again.") from exc
    row = db.scalar(select(AuthChallenge).where(AuthChallenge.challenge_hash == _hash(challenge)))
    if row is None:
        raise PasskeyError("That request expired. Try again.")
    db.delete(row)
    db.flush()
    fresh = row.created_at >= utcnow() - dt.timedelta(minutes=CHALLENGE_MINUTES)
    if not fresh or row.purpose != purpose or row.user_id != (user.id if user else None):
        raise PasskeyError("That request expired. Try again.")
    return challenge


def _check_size(credential_json: str) -> None:
    if not credential_json or len(credential_json) > MAX_JSON:
        raise PasskeyError("That didn't work. Try again.")


# ---------------------------------------------------------------- adding a passkey

def registration_options(db: Session, user: User) -> str:
    existing = list(db.scalars(select(Passkey).where(Passkey.user_id == user.id)))
    if len(existing) >= MAX_PASSKEYS:
        raise PasskeyError(f"You can have up to {MAX_PASSKEYS} passkeys. Remove one first.")
    opts = generate_registration_options(
        rp_id=rp_id(), rp_name=get_settings().app_name, user_id=user_handle(user),
        user_name=user.email, user_display_name=user.display_name or user.email,
        exclude_credentials=[PublicKeyCredentialDescriptor(id=p.credential_id) for p in existing],
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED),
        timeout=CHALLENGE_MINUTES * 60 * 1000,
    )
    _store(db, opts.challenge, "register", user)
    return options_to_json(opts)


def verify_registration(db: Session, user: User, credential_json: str, name: str) -> Passkey:
    _check_size(credential_json)
    try:
        cred = parse_registration_credential_json(credential_json)
    except (InvalidJSONStructure, InvalidRegistrationResponse, ValueError) as exc:
        raise PasskeyError("That didn't work. Try again.") from exc
    challenge = _take(db, cred.response.client_data_json, "register", user)
    try:
        v = verify_registration_response(credential=cred, expected_challenge=challenge, expected_origin=origin(),
                                         expected_rp_id=rp_id(), require_user_verification=True)
    except InvalidRegistrationResponse as exc:
        raise PasskeyError("Your device didn't confirm it. Try again.") from exc
    bidx = cred_index(v.credential_id)
    if db.scalar(select(Passkey).where(Passkey.cred_bidx == bidx)):
        raise PasskeyError("That passkey is already added.")
    transports = ",".join(t.value for t in (cred.response.transports or []) if isinstance(t, AuthenticatorTransport))
    pk = Passkey(user_id=user.id, cred_bidx=bidx, credential_id=v.credential_id, public_key=v.credential_public_key,
                 sign_count=v.sign_count, transports=transports or None, name=name)
    db.add(pk)
    db.flush()
    return pk


# ---------------------------------------------------------------- signing in

def authentication_options(db: Session) -> str:
    """Discoverable sign-in: the device offers whichever passkeys it holds for this site."""
    opts = generate_authentication_options(rp_id=rp_id(), user_verification=UserVerificationRequirement.REQUIRED,
                                           timeout=CHALLENGE_MINUTES * 60 * 1000)
    _store(db, opts.challenge, "login", None)
    return options_to_json(opts)


def verify_authentication(db: Session, credential_json: str) -> tuple[User, Passkey]:
    _check_size(credential_json)
    try:
        cred = parse_authentication_credential_json(credential_json)
    except (InvalidJSONStructure, InvalidAuthenticationResponse, ValueError) as exc:
        raise PasskeyError("That didn't work. Try again.") from exc
    challenge = _take(db, cred.response.client_data_json, "login", None)
    pk = db.scalar(select(Passkey).where(Passkey.cred_bidx == cred_index(cred.raw_id)))
    user = db.get(User, pk.user_id) if pk else None
    if pk is None or user is None:
        raise PasskeyError("This passkey isn't set up here. Sign in with your password, then add it on your Account page.")
    if cred.response.user_handle is not None and cred.response.user_handle != user_handle(user):
        raise PasskeyError("That didn't work. Try again.")
    try:
        v = verify_authentication_response(
            credential=cred, expected_challenge=challenge, expected_rp_id=rp_id(), expected_origin=origin(),
            credential_public_key=pk.public_key, credential_current_sign_count=pk.sign_count,
            require_user_verification=True)
    except InvalidAuthenticationResponse as exc:
        raise PasskeyError("Your device didn't confirm it. Try again.") from exc
    pk.sign_count = v.new_sign_count
    pk.last_used_at = utcnow()
    return user, pk
