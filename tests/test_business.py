"""Business books: brand colors, summaries, access control, entries, tax exports and moving expenses."""
import csv
import datetime as dt
import io
import re
from decimal import Decimal
from types import SimpleNamespace as NS

from app import business as bz
from tests.conftest import csrf, csrf_from, login, make_user

D = dt.date
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


# ---------------------------------------------------------------- pure logic

def test_palette_keeps_text_readable():
    for color in list(bz.PRESETS) + ["#ffff00", "#000000", "#ffffff", "#7dd3fc", "#14532d"]:
        p = bz.palette(color)
        assert bz.contrast(p.accent, bz.LIGHT_BG) >= 4.5, color
        assert bz.contrast(p.accent_dark, bz.DARK_BG) >= 4.5, color
        assert bz.contrast(p.hero_a, "#ffffff") >= 4.5, color
        # Button text is whichever of white or ink reads better on the fill.
        best = max(bz.contrast("#ffffff", p.btn), bz.contrast(bz.INK, p.btn))
        assert bz.contrast(p.btn_text, p.btn) >= min(best, 4.5) - 1e-9, color
    assert bz.palette("#047864").btn_text == "#ffffff"
    assert bz.palette("#fde047").btn_text == bz.INK      # light yellow gets dark text


def test_clean_color():
    assert bz.clean_color(" #ABC ") == "#aabbcc"
    for bad in ("red", "#12345", "#1234567", "url(x)", "#04786g", "#047864;}body{x"):
        try:
            bz.clean_color(bad)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_presets_have_no_purple():
    import colorsys
    for h in bz.PRESETS:
        r, g, b = (int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))
        hue, _, sat = colorsys.rgb_to_hls(r, g, b)
        assert not (0.70 <= hue <= 0.90 and sat > 0.2), h


def _e(kind, date, amount, **kw):
    base = dict(id=0, kind=kind, date=date, amount=Decimal(amount), party=None, tax_line=None, status=None,
                paid_on=None)
    base.update(kw)
    e = NS(**base)
    e.pending = kind == "income" and e.status == "pending"
    e.cash_date = (e.paid_on or e.date) if kind == "income" else e.date
    return e


def test_summarize_cash_basis():
    today = D(2026, 12, 20)
    entries = [
        _e("income", D(2026, 12, 1), "1000", party="Acme", status="paid", paid_on=D(2026, 12, 5)),
        _e("income", D(2026, 11, 20), "500", party="Acme", status="paid", paid_on=D(2026, 12, 2)),  # paid in Dec
        _e("income", D(2026, 12, 10), "700", party="Beta", status="pending"),
        _e("income", D(2025, 12, 10), "999", party="Old", status="paid"),
        _e("expense", D(2026, 12, 3), "200", tax_line="supplies"),
        _e("expense", D(2026, 6, 3), "50", tax_line="meals"),
        _e("expense", D(2026, 12, 4), "-20", tax_line="supplies"),  # refund
        _e("draw", D(2026, 12, 6), "300"),
        _e("expense", D(2026, 12, 25), "80", tax_line="supplies"),  # future: not counted yet
    ]
    s = bz.summarize(entries, today)
    assert s.month_income == Decimal("1500") and s.month_expense == Decimal("180")
    assert s.month_profit == Decimal("1320")
    assert s.ytd_income == Decimal("1500") and s.ytd_expense == Decimal("230") and s.ytd_draws == Decimal("300")
    assert s.pending_total == Decimal("700") and len(s.pending) == 1
    assert s.clients == [("Acme", Decimal("1500"))]
    assert [ln.key for ln, _ in s.lines] == ["supplies", "meals"]
    assert s.months[-1].current and s.months[-1].h_income == 100
    assert s.months[0].start == D(2026, 1, 1)
    assert s.margin == 85


# ---------------------------------------------------------------- web

def _create(client, name="Morgart Photo", color="#0369a1", **extra):
    page = client.get("/business/new")
    assert page.status_code == 200
    data = {"csrf_token": csrf_from(page.text), "name": name, "short_name": "", "color": color, **extra}
    r = client.post("/business/new", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(re.search(r"/business/(\d+)", r.headers["location"]).group(1))


def _add(client, bid, kind, files=None, **fields):
    token = csrf(client, f"/business/{bid}/entries/new?kind={kind}")
    data = {"csrf_token": token, "kind": kind, "date": "2026-03-04", **fields}
    return client.post(f"/business/{bid}/entries/new", data=data, files=files, follow_redirects=False)


def test_business_flow(client):
    make_user("owner@example.com")
    login(client, "owner@example.com")
    bid = _create(client)

    page = client.get(f"/business/{bid}")
    assert page.status_code == 200 and "Morgart Photo" in page.text
    assert f'/business/{bid}/theme.css' in page.text and "biz-theme" in page.text

    css = client.get(f"/business/{bid}/theme.css")
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    assert "--btn: #0369a1" in css.text
    assert f".brand-{bid}" in client.get("/business/brands.css").text

    assert _add(client, bid, "income", amount="1200", description="Wedding", party="Smiths",
                status="paid").status_code == 303
    assert _add(client, bid, "income", amount="400", description="Portraits", party="Lee",
                status="pending").status_code == 303
    assert _add(client, bid, "expense", amount="300", description="Lens", party="B&H",
                tax_line="supplies", files={"receipt": ("r.png", PNG, "image/png")}).status_code == 303
    assert _add(client, bid, "expense", amount="90", description="Client lunch", tax_line="meals").status_code == 303
    assert _add(client, bid, "draw", amount="500", description="").status_code == 303

    bad = _add(client, bid, "expense", amount="10", description="No line")
    assert bad.status_code == 400 and "Schedule C line" in bad.text
    bad = _add(client, bid, "income", amount="-5", description="Negative", status="paid")
    assert bad.status_code == 400

    r = client.get(f"/business/{bid}/tax?year=2026")
    assert r.status_code == 200 and "$1,200.00" in r.text          # line 1 excludes the pending invoice
    rows = list(csv.reader(io.StringIO(client.get(f"/business/{bid}/tax/2026/schedule-c.csv").text.lstrip("﻿"))))
    by = {row[0]: row for row in rows[1:]}
    assert by["1"][3] == "1200.00"
    assert by["28"][4] == "345.00"                                 # 300 + 50% of 90
    assert by["31"][4] == "855.00"

    entries = client.get(f"/business/{bid}/tax/2026/entries.csv").text
    assert "Owner draw" in entries and "Waiting for payment" in entries
    z = client.get(f"/business/{bid}/tax/2026/receipts.zip")
    assert z.status_code == 200 and z.headers["content-type"] == "application/zip"
    assert client.get("/business/tax/2026/print").status_code == 200

    # The draw is not an expense; the pending invoice can be marked paid.
    inc = client.get(f"/business/{bid}/income").text
    eid = re.search(rf"/business/{bid}/entries/(\d+)/paid", inc).group(1)
    r = client.post(f"/business/{bid}/entries/{eid}/paid", data={"csrf_token": csrf_from(inc)}, follow_redirects=False)
    assert r.status_code == 303
    assert "Waiting to be paid" not in client.get(f"/business/{bid}/income").text

    # Business money never reaches the personal budget.
    assert "Wedding" not in client.get("/transactions?month=all").text


def test_logo_upload_and_validation(client):
    make_user("owner@example.com")
    login(client, "owner@example.com")
    page = client.get("/business/new")
    r = client.post("/business/new", data={"csrf_token": csrf_from(page.text), "name": "Logo Co", "color": "#047864"},
                    files={"logo": ("logo.svg", b"<svg onload=alert(1)>", "image/svg+xml")}, follow_redirects=False)
    assert r.status_code == 400 and "PNG, JPEG or WebP" in r.text
    r = client.post("/business/new", data={"csrf_token": csrf_from(page.text), "name": "Logo Co", "color": "custom",
                                           "color_custom": "#123456"},
                    files={"logo": ("logo.png", PNG, "image/png")}, follow_redirects=False)
    bid = int(re.search(r"/business/(\d+)", r.headers["location"]).group(1))
    logo = client.get(f"/business/{bid}/logo")
    assert logo.status_code == 200 and logo.headers["content-type"] == "image/png"
    assert "sandbox" in logo.headers["content-security-policy"]
    assert "--brand: #123456" in client.get("/business/brands.css").text


def test_access_control(client):
    make_user("owner@example.com")
    make_user("other@example.com")
    make_user("viewer@example.com")
    login(client, "owner@example.com")
    bid = _create(client, "Secret LLC")
    assert _add(client, bid, "income", amount="100", description="Job", status="paid").status_code == 303
    eid = re.search(rf"/business/{bid}/entries/(\d+)/edit", client.get(f"/business/{bid}/income").text).group(1)

    # A personal-ledger share does not include businesses.
    token = csrf(client)
    client.post("/account/shares", data={"csrf_token": token, "email": "other@example.com", "level": "edit"})
    s = client.get(f"/business/{bid}/settings").text
    client.post(f"/business/{bid}/shares", data={"csrf_token": csrf_from(s), "email": "viewer@example.com",
                                                 "level": "view"})

    login(client, "other@example.com")
    for path in (f"/business/{bid}", f"/business/{bid}/income", f"/business/{bid}/theme.css",
                 f"/business/{bid}/tax/2026/entries.csv", f"/business/{bid}/entries/{eid}/edit"):
        assert client.get(path).status_code == 404, path
    assert "Secret LLC" not in client.get("/business").text
    assert "Secret LLC" not in client.get("/business/brands.css").text
    token = csrf(client)
    r = client.post(f"/business/{bid}/entries/{eid}/delete", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 404

    login(client, "viewer@example.com")
    assert client.get(f"/business/{bid}").status_code == 200
    assert "Secret LLC" in client.get("/business").text
    assert client.get(f"/business/{bid}/entries/new?kind=income").status_code == 403
    assert client.get(f"/business/{bid}/settings").status_code == 403
    token = csrf(client)
    r = client.post(f"/business/{bid}/entries/{eid}/delete", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 403
    r = client.post(f"/business/{bid}/delete", data={"csrf_token": token, "confirm_name": "Secret LLC"},
                    follow_redirects=False)
    assert r.status_code == 403


def test_move_personal_business_expenses(client):
    uid = make_user("owner@example.com")
    login(client, "owner@example.com")
    token = csrf(client, "/transactions/new")
    client.post("/transactions/new", data={"csrf_token": token, "amount": "75", "description": "Printer ink",
                                           "date": "2026-02-02", "tax_line": "supplies"},
                files={"receipt": ("ink.png", PNG, "image/png")})
    client.post("/transactions/new", data={"csrf_token": token, "amount": "40", "description": "Groceries",
                                           "date": "2026-02-02", "tax_line": ""})
    bid = _create(client)
    assert "still in your personal expenses" in client.get(f"/business/{bid}").text
    page = client.get(f"/business/{bid}/import")
    ids = re.findall(r'name="txn" value="(\d+)"', page.text)
    assert len(ids) == 1
    r = client.post(f"/business/{bid}/import", data={"csrf_token": csrf_from(page.text), "txn": ids},
                    follow_redirects=False)
    assert r.status_code == 303
    personal = client.get("/transactions?month=all").text
    assert "Printer ink" not in personal and "Groceries" in personal
    exp = client.get(f"/business/{bid}/expenses?year=2026").text
    assert "Printer ink" in exp and "receipt" in exp

    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import BusinessReceipt, Receipt
    with SessionLocal() as db:
        assert db.scalars(select(Receipt).where(Receipt.owner_id == uid)).all() == []
        assert len(db.scalars(select(BusinessReceipt)).all()) == 1


def test_delete_business_needs_name(client):
    make_user("owner@example.com")
    login(client, "owner@example.com")
    bid = _create(client, "Gone Inc")
    _add(client, bid, "expense", amount="5", description="x", tax_line="supplies")
    s = client.get(f"/business/{bid}/settings").text
    r = client.post(f"/business/{bid}/delete", data={"csrf_token": csrf_from(s), "confirm_name": "nope"},
                    follow_redirects=False)
    assert r.status_code == 303 and client.get(f"/business/{bid}").status_code == 200
    r = client.post(f"/business/{bid}/delete", data={"csrf_token": csrf_from(s), "confirm_name": "gone inc"},
                    follow_redirects=False)
    assert r.status_code == 303 and client.get(f"/business/{bid}").status_code == 404


def test_party_type_ahead(client):
    from app.db import SessionLocal
    from app.routers.business import parties
    make_user("owner@example.com")
    login(client, "owner@example.com")
    bid = _create(client)
    other = _create(client, "Other Co")
    _add(client, bid, "income", amount="100", description="Shoot", party="Smith family", status="paid")
    _add(client, bid, "income", amount="200", description="Shoot 2", party="smith  FAMILY", status="paid",
         date="2026-04-01")
    _add(client, bid, "expense", amount="50", description="Lens", party="B&H", tax_line="supplies")
    _add(client, bid, "expense", amount="20", description="Ink", party="Adorama", tax_line="supplies")
    _add(client, other, "expense", amount="9", description="Secret", party="Hidden Vendor", tax_line="office")
    with SessionLocal() as db:
        assert parties(db, bid, "income") == ["smith FAMILY", "Adorama", "B&H"]   # latest spelling, merged
        assert parties(db, bid, "expense") == ["Adorama", "B&H", "smith FAMILY"]
    page = client.get(f"/business/{bid}/entries/new?kind=expense").text
    assert 'list="party-list"' in page and '<option value="B&amp;H">' in page
    assert "Hidden Vendor" not in page
    for path in (f"/business/{bid}/bulk?kind=expense", f"/business/{bid}/recurring/new"):
        assert '<datalist id="party-list">' in client.get(path).text, path
    assert "party-list" not in client.get(f"/business/{bid}/entries/new?kind=draw").text
