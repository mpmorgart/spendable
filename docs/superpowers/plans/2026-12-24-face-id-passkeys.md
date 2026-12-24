# Face ID Passkeys Implementation Plan

**Goal:** Passkey (Face ID) sign-in, management on Account and Admin, and an iPhone install hint.
**Spec:** docs/superpowers/specs/2026-12-24-face-id-passkeys-design.md

### Task 1: Storage
- `Passkey` model (user_id, cred_bidx unique, credential_id, public_key, sign_count, transports,
  name, created_at, last_used_at) and `AuthChallenge` (hash unique, purpose, user_id, created_at).
- Migration 0010. CLI key rotation re-computes `cred_bidx`.

### Task 2: `app/passkeys.py` (pure-ish helpers)
- `rp_id()`, `origin()` from `FT_BASE_URL`; `user_handle(user)`.
- `registration_options(db, user) -> str` and `verify_registration(db, user, credential_json, name) -> Passkey`.
- `authentication_options(db) -> str` and `verify_authentication(db, credential_json) -> User`.
- `new_challenge`/`take_challenge` (single use, 5 minutes, purpose-bound). Raise `PasskeyError`.

### Task 3: Routes and pages
- `POST /account/passkeys/options` (password required), `POST /account/passkeys`, `POST /account/passkeys/{id}/delete`.
- `POST /login/passkey/options`, `POST /login/passkey` (pre-login CSRF, rate limit, lockout/disabled checks,
  full session, audit `login.success` detail `passkey`).
- Admin user page: list and remove.
- `static/passkey.js`: base64url conversion, register, sign-in button, conditional (autofill) sign-in.
- iPhone install hint in `app.js`.

### Task 4: Verify
- Tests with a software authenticator (EC P-256, "none" attestation): register, sign in, replayed
  challenge rejected, other user's challenge rejected, wrong password, disabled user, locked user,
  admin removal, viewer of another account cannot remove.
- Full pytest + ruff, screenshots light/dark/phone. README section.
