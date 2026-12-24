"""Admin command line.

    python -m app.cli genkey                 Print a new random encryption key
    python -m app.cli rotate-key             Re-encrypt every value with FT_ENCRYPTION_KEY
    python -m app.cli unlock <email>         Clear lockout and failed-login counter
    python -m app.cli reset-2fa <email>      Disable two-factor auth for a user
    python -m app.cli send-test <email>      Send a test email through the configured SMTP
    python -m app.cli migrate                Apply database migrations (also runs at startup)
    python -m app.cli make-migration <msg>   Developers: generate a migration from model changes
"""
from __future__ import annotations

import sys

from sqlalchemy import LargeBinary, Text, delete, select, type_coerce

from .crypto import email_index, generate_key, keyring
from .db import SessionLocal, engine
from .models import ImportedRef, Passkey, User, encrypted_blob_columns, encrypted_columns
from .passkeys import cred_index


def rotate_key() -> None:
    """Re-encrypt all data with the current key and rebuild blind indexes.

    Put the old key in FT_OLD_ENCRYPTION_KEYS and the new key in
    FT_ENCRYPTION_KEY, run this, then remove the old key.
    """
    kr = keyring()
    changed = 0
    with engine().begin() as conn:
        for table, col in encrypted_columns():
            pk = table.c.id if "id" in table.c else table.c.key
            raw = type_coerce(col, Text)  # bypass the decrypting column type
            ctx = col.type.context
            for pk_val, value in conn.execute(select(pk, raw)).all():
                if value is None or not kr.needs_rotation(value):
                    continue
                new = kr.encrypt(kr.decrypt(value, ctx), ctx)
                conn.execute(table.update().where(pk == pk_val).values({col.name: type_coerce(new, Text)}))
                changed += 1
        for table, col in encrypted_blob_columns():
            raw = type_coerce(col, LargeBinary)
            ctx = col.type.context
            for pk_val, value in conn.execute(select(table.c.id, raw)).all():
                if value is None or not kr.blob_needs_rotation(value):
                    continue
                new = kr.encrypt_bytes(kr.decrypt_bytes(value, ctx), ctx)
                conn.execute(table.update().where(table.c.id == pk_val).values({col.name: type_coerce(new, LargeBinary)}))
                changed += 1
    # Blind indexes depend on the key too.
    with SessionLocal() as db:
        for user in db.scalars(select(User)):
            user.email_bidx = email_index(user.email)
        for pk in db.scalars(select(Passkey)):
            pk.cred_bidx = cred_index(pk.credential_id)
        # Imported bank IDs are one-way hashes that can't be rebuilt: forget them. Duplicates
        # are still caught by date, amount and description.
        db.execute(delete(ImportedRef))
        db.commit()
    print(f"Re-encrypted {changed} values with key {kr.current.id}.")


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 1
    cmd, *args = argv
    if cmd == "genkey":
        print(generate_key())
        return 0
    if cmd == "rotate-key":
        rotate_key()
        return 0
    if cmd in ("unlock", "reset-2fa") and args:
        with SessionLocal() as db:
            user = db.scalar(select(User).where(User.email_bidx == email_index(args[0])))
            if not user:
                print("No such user")
                return 1
            if cmd == "unlock":
                user.failed_logins = 0
                user.locked_until = None
            else:
                user.totp_enabled = False
                user.totp_secret = None
            db.commit()
        print("Done.")
        return 0
    if cmd == "migrate":
        from .migrate import upgrade

        upgrade()
        print("Database is up to date.")
        return 0
    if cmd == "make-migration" and args:
        from .migrate import make_revision

        make_revision(" ".join(args))
        return 0
    if cmd == "send-test" and args:
        from .emailer import send_email

        send_email(args[0], "Spendable test email", "SMTP is configured correctly.")
        print("Sent.")
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
