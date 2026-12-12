"""Tags, search, split expenses, the business flag and encrypted receipts."""
import datetime as dt
from decimal import Decimal

from sqlalchemy import select, text

from tests.conftest import csrf, login, make_user

JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"receipt-pixels" * 20
PDF = b"%PDF-1.7\n% total 42.00\n"


def _txns(uid):
    from app.db import SessionLocal
    from app.models import Transaction

    with SessionLocal() as db:
        return sorted(db.scalars(select(Transaction).where(Transaction.owner_id == uid)), key=lambda t: t.id)


def _cat(client, t, name):
    client.post("/categories/new", data={"csrf_token": t, "name": name, "kind": "spending", "alloc_type": "fixed",
                "alloc_value": "100", "active": "on"})


def _setup(client, email="e@example.com"):
    uid = make_user(email)
    login(client, email)
    t = csrf(client)
    _cat(client, t, "Groceries")
    _cat(client, t, "Work")
    from app.db import SessionLocal
    from app.models import Category

    with SessionLocal() as db:
        cats = {c.name: c.id for c in db.scalars(select(Category).where(Category.owner_id == uid))}
    return uid, t, cats


def test_tags_business_and_search(client):
    uid, t, cats = _setup(client)
    today = dt.date.today().isoformat()
    r = client.post("/transactions/new", data={"csrf_token": t, "amount": "42.10", "description": "Printer ink",
                    "category_id": cats["Work"], "date": today, "tax_line": "office",
                    "tags": "#Client-Acme, office ,office", "notes": "for the Acme job"}, follow_redirects=False)
    assert r.status_code == 303
    client.post("/transactions/new", data={"csrf_token": t, "amount": "88", "description": "Groceries run",
                "category_id": cats["Groceries"], "date": today, "tags": "family"})
    a, b = _txns(uid)
    assert a.tags == "client-acme,office" and a.tax_line == "office" and b.tax_line is None

    page = client.get("/transactions").text
    assert "Business" in page and "#client-acme" in page and 'href="/transactions?&tag=family"' in page

    def found(**params):
        html = client.get("/transactions", params=params).text
        return [d for d in ("Printer ink", "Groceries run") if f'row-title">{d}' in html]

    assert found(q="acme") == ["Printer ink"]                 # notes and tags are searched
    assert found(q="88") == ["Groceries run"]                  # amounts match exactly
    assert found(q="groceries") == ["Groceries run"]           # category names too
    assert found(business="1") == ["Printer ink"]
    assert found(tag="family") == ["Groceries run"]
    assert found(q="office supplies") == []                    # every word must match
    assert found(q="office expense") == ["Printer ink"]        # the Schedule C line name

    r = client.post("/transactions/new", data={"csrf_token": t, "amount": "1", "description": "x", "date": today,
                    "tags": "<script>"})
    assert r.status_code == 400
    r = client.post("/transactions/new", data={"csrf_token": t, "amount": "1", "description": "x", "date": today,
                    "tax_line": "made-up"})
    assert r.status_code == 400


def test_split_expense(client):
    uid, t, cats = _setup(client)
    today = dt.date.today().isoformat()
    r = client.post("/transactions/new", data={
        "csrf_token": t, "amount": "150", "description": "Costco", "category_id": cats["Groceries"], "date": today,
        "split_amount": ["40", "", ""], "split_category": [cats["Work"], "", ""], "split_tax": ["supplies", "", ""]},
        follow_redirects=False)
    assert r.status_code == 303
    main, part = _txns(uid)
    assert main.amount == Decimal("110.00") and main.category_id == cats["Groceries"] and main.tax_line is None
    assert part.amount == Decimal("40.00") and part.category_id == cats["Work"] and part.tax_line == "supplies"
    assert main.split_group == part.split_group == main.id
    assert part.date == main.date and part.description == "Costco"
    edit = client.get(f"/transactions/{main.id}/edit").text
    assert "Other parts of this purchase" in edit and f"/transactions/{part.id}/edit" in edit

    # Splits must leave something on the original, and only use your own categories.
    r = client.post("/transactions/new", data={"csrf_token": t, "amount": "10", "description": "Too much",
                    "date": today, "split_amount": ["10"], "split_category": [""], "split_tax": [""]})
    assert r.status_code == 400 and "must be less than" in r.text
    assert len(_txns(uid)) == 2  # nothing saved
    other = make_user("o@example.com")
    from app.db import SessionLocal
    from app.models import Category

    with SessionLocal() as db:
        db.add(Category(owner_id=other, name="Theirs", kind="spending", alloc_type="fixed",
                        alloc_value=Decimal(1), active=True))
        db.commit()
        foreign = db.scalar(select(Category.id).where(Category.owner_id == other))
    r = client.post("/transactions/new", data={"csrf_token": t, "amount": "20", "description": "Sneaky",
                    "date": today, "split_amount": ["5"], "split_category": [str(foreign)], "split_tax": [""]})
    assert r.status_code == 400 and "Invalid category" in r.text


def test_receipts_encrypted_and_private(client):
    uid, t, cats = _setup(client)
    today = dt.date.today().isoformat()
    r = client.post("/transactions/new", data={"csrf_token": t, "amount": "42", "description": "Lunch with client",
                    "date": today, "tax_line": "meals"},
                    files={"receipt": ("../../etc/IMG 0042.HEIC.jpg", JPEG, "image/jpeg")}, follow_redirects=False)
    assert r.status_code == 303
    (txn,) = _txns(uid)
    from app.db import SessionLocal
    from app.models import Receipt

    with SessionLocal() as db:
        rec = db.scalar(select(Receipt).where(Receipt.transaction_id == txn.id))
        rid = rec.id
        assert rec.filename == "IMG 0042.HEIC.jpg" and rec.content_type == "image/jpeg" and rec.size == len(JPEG)
        raw = db.execute(text("SELECT data, filename FROM receipts")).one()
        assert b"receipt-pixels" not in bytes(raw[0]) and "IMG 0042" not in raw[1]   # encrypted at rest

    res = client.get(f"/receipts/{rid}")
    assert res.status_code == 200 and res.content == JPEG
    assert res.headers["content-type"] == "image/jpeg"
    assert "sandbox" in res.headers["content-security-policy"]
    assert res.headers["content-disposition"].startswith("inline")
    assert "receipt" in client.get("/transactions").text
    assert f'/receipts/{rid}' in client.get(f"/transactions/{txn.id}/edit").text

    # A PDF downloads instead of rendering in the page; other file types are refused.
    r = client.post(f"/transactions/{txn.id}/edit", data={"csrf_token": t, "amount": "42", "description": "Lunch",
                    "date": today}, files={"receipt": ("bill.pdf", PDF, "application/pdf")}, follow_redirects=False)
    assert r.status_code == 303, r.text[-3000:]
    r = client.post(f"/transactions/{txn.id}/edit", data={"csrf_token": t, "amount": "42", "description": "Lunch",
                    "date": today}, files={"receipt": ("evil.html", b"<html><script>", "image/jpeg")})
    assert r.status_code == 400 and "photo" in r.text
    with SessionLocal() as db:
        pdf_id = next(r.id for r in db.scalars(select(Receipt)) if r.filename == "bill.pdf")
    assert client.get(f"/receipts/{pdf_id}").headers["content-disposition"].startswith("attachment")

    # Too big.
    big = b"\xff\xd8\xff" + b"0" * (10 * 1024 * 1024)
    r = client.post(f"/transactions/{txn.id}/edit", data={"csrf_token": t, "amount": "42", "description": "Lunch",
                    "date": today}, files={"receipt": ("big.jpg", big, "image/jpeg")})
    assert r.status_code == 400 and "10 MB" in r.text

    # Someone else can't see or delete it.
    client.post("/logout", data={"csrf_token": t})
    make_user("x@example.com")
    login(client, "x@example.com")
    t2 = csrf(client)
    assert client.get(f"/receipts/{rid}").status_code == 404
    assert client.post(f"/receipts/{rid}/delete", data={"csrf_token": t2}).status_code == 404

    # The owner can remove it, and deleting the expense removes the rest.
    client.post("/logout", data={"csrf_token": t2})
    login(client, "e@example.com")
    t = csrf(client)
    client.post(f"/receipts/{rid}/delete", data={"csrf_token": t})
    client.post(f"/transactions/{txn.id}/delete", data={"csrf_token": t})
    with SessionLocal() as db:
        assert db.scalar(select(Receipt.id)) is None


def test_receipt_key_rotation(app_env, monkeypatch):
    from app import config, crypto
    from app.cli import rotate_key
    from app.crypto import generate_key
    from app.db import SessionLocal
    from app.models import Receipt, Transaction

    uid = make_user("k@example.com")
    with SessionLocal() as db:
        txn = Transaction(owner_id=uid, date=dt.date.today(), amount=Decimal(5), description="x")
        db.add(txn)
        db.flush()
        db.add(Receipt(owner_id=uid, transaction_id=txn.id, filename="a.jpg", content_type="image/jpeg",
                       size=len(JPEG), data=JPEG))
        db.commit()
    old = config.get_settings().encryption_key
    monkeypatch.setenv("FT_ENCRYPTION_KEY", generate_key())
    monkeypatch.setenv("FT_OLD_ENCRYPTION_KEYS", old)
    config.get_settings.cache_clear()
    crypto.reset_keyring()
    rotate_key()
    monkeypatch.setenv("FT_OLD_ENCRYPTION_KEYS", "")
    config.get_settings.cache_clear()
    crypto.reset_keyring()
    with SessionLocal() as db:
        assert db.scalar(select(Receipt)).data == JPEG     # readable with only the new key
    monkeypatch.setenv("FT_ENCRYPTION_KEY", old)
    config.get_settings.cache_clear()
    crypto.reset_keyring()
