"""Reading a receipt photo on the server: parsing the text, the scan endpoint, and the form wiring."""
import datetime as dt
import io
import shutil
from decimal import Decimal

import pytest

from app import receipt_scan as rs
from tests.conftest import csrf, login, make_user

TODAY = dt.date(2026, 12, 24)

WALMART = """
WALMART
Save money. Live better.
( 555 ) 123 - 4567
1234 MAIN ST ANYTOWN TX 75001
ST# 0512 OP# 00009 TE# 12 TR# 04512
BANANAS 000000004011 0.68 N
MILK GAL 007874235186 3.48 N
BREAD 007225003706 2.50 N
SUBTOTAL 6.66
TAX 1 8.250 % 0.55
TOTAL 7.21
VISA TEND 7.21
CHANGE DUE 0.00
12/19/26 14:22:05
"""

CAFE = """Blue Door Cafe
www.bluedoorcafe.com
Dec 3, 2026  8:14 AM
Latte          4,75
Croissant      3.25
Subtotal       8.00
Tip            1.60
Amount Due   $9.60
Cash        $20.00
Change      $10.40
Thank you!
"""


def test_parse_store_receipt():
    r = rs.parse(WALMART, TODAY)
    assert r == {"amount": Decimal("7.21"), "date": dt.date(2026, 12, 19), "vendor": "Walmart"}


def test_parse_cafe_receipt_prefers_amount_due_over_cash_and_change():
    r = rs.parse(CAFE, TODAY)
    assert r["amount"] == Decimal("9.60") and r["date"] == dt.date(2026, 12, 3) and r["vendor"] == "Blue Door Cafe"


@pytest.mark.parametrize("text,date", [
    ("Store\n2026-11-30\nTOTAL 5.00", dt.date(2026, 11, 30)),
    ("Store\n11-30-2026\nTOTAL 5.00", dt.date(2026, 11, 30)),
    ("Store\n30 Nov 2026\nTOTAL 5.00", dt.date(2026, 11, 30)),
    ("Store\n01/05/2031\nTOTAL 5.00", None),               # in the future: not a purchase date
    ("Store\n13/45/2026\nTOTAL 5.00", None),
])
def test_dates(text, date):
    assert rs.parse(text, TODAY)["date"] == date


def test_nothing_useful():
    assert rs.parse("", TODAY) == {"amount": None, "date": None, "vendor": None}
    assert rs.parse("~~ ## ..", TODAY)["vendor"] is None
    # No total line: the largest amount is the best guess.
    assert rs.parse("Shop\nItem 2.00\nItem 12.50\n", TODAY)["amount"] == Decimal("12.50")


def _receipt_png(lines: list[str]) -> bytes:
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.load_default(size=34)
    img = Image.new("RGB", (760, 70 + 52 * len(lines)), "white")
    d = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        d.text((40, 35 + 52 * i), line, fill="black", font=font)
    buf = io.BytesIO()
    img.rotate(90, expand=True).save(buf, "JPEG", quality=92, exif=_rotated_exif())   # sideways, like a phone photo
    return buf.getvalue()


def _rotated_exif():
    from PIL import Image
    exif = Image.Exif()
    exif[0x0112] = 6        # "rotate 90° clockwise to view": what an iPhone writes for a portrait photo
    return exif


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract not installed")
def test_scan_endpoint_reads_a_photo(client):
    make_user("me@example.com")
    login(client, "me@example.com")
    photo = _receipt_png(["CORNER MARKET", "12/20/2026", "Apples 3.10", "Coffee 9.99", "TOTAL 13.09"])
    token = csrf(client, "/transactions/new")
    r = client.post("/receipts/scan", data={"csrf_token": token}, files={"receipt": ("IMG_1.jpg", photo, "image/jpeg")})
    assert r.status_code == 200, r.text
    assert r.json() == {"amount": "13.09", "date": "2026-12-20", "vendor": "Corner Market", "found": True}


def test_scan_endpoint_refuses_bad_input(client):
    make_user("me@example.com")
    login(client, "me@example.com")
    token = csrf(client, "/transactions/new")
    r = client.post("/receipts/scan", data={"csrf_token": token}, files={"receipt": ("a.txt", b"hello", "text/plain")})
    assert r.status_code == 400 and "photo" in r.json()["error"]
    r = client.post("/receipts/scan", data={"csrf_token": token},
                    files={"receipt": ("a.pdf", b"%PDF-1.4 ...", "application/pdf")})
    assert r.status_code == 400
    assert client.post("/receipts/scan", files={"receipt": ("a.jpg", b"\xff\xd8\xff", "image/jpeg")}).status_code == 400
    client.cookies.clear()
    assert client.post("/receipts/scan", data={"csrf_token": token}, follow_redirects=False).status_code in (303, 400)


def _photo(lines: list[str], turn: int) -> bytes:
    """A receipt photo whose text is turned `turn` degrees, with no rotation tag to say so:
    a phone held sideways over the receipt, or a receipt lying sideways or upside down."""
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.load_default(size=34)
    img = Image.new("RGB", (760, 70 + 52 * len(lines)), "white")
    d = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        d.text((40, 35 + 52 * i), line, fill="black", font=font)
    page = Image.new("RGB", (img.width + 400, img.height + 400), (128, 100, 70))   # on a table
    page.paste(img, (200, 200))
    buf = io.BytesIO()
    page.rotate(turn, expand=True).save(buf, "JPEG", quality=90)
    return buf.getvalue()


RECEIPT = ["SUNRISE MARKET", "1200 MAPLE AVE", "12/26/2026 14:32", "Bananas 1.29", "Whole milk 3.79",
           "Bread 2.99", "SUBTOTAL 8.07", "TAX 0.50", "TOTAL 8.57", "VISA 8.57", "THANK YOU FOR SHOPPING"]


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract not installed")
@pytest.mark.parametrize("turn", [90, 180, 270])
def test_scan_reads_a_receipt_that_is_not_upright(turn):
    r = rs.scan(_photo(RECEIPT, turn), TODAY + dt.timedelta(days=4))
    assert r == {"amount": Decimal("8.57"), "date": dt.date(2026, 12, 26), "vendor": "Sunrise Market"}


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract not installed")
def test_upright_receipt_is_read_once(monkeypatch):
    calls = []
    real = rs._read
    monkeypatch.setattr(rs, "_read", lambda png, deadline: calls.append(1) or real(png, deadline))
    r = rs.scan(_photo(RECEIPT, 0), TODAY + dt.timedelta(days=4))
    assert r["amount"] == Decimal("8.57") and len(calls) == 1


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract not installed")
def test_blank_photo_tries_every_way_round_and_finds_nothing():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (1200, 900), (128, 100, 70)).save(buf, "JPEG")
    assert rs.scan(buf.getvalue(), TODAY) == {"amount": None, "date": None, "vendor": None}


def test_too_many_pixels_refused():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("L", (9000, 9000), 255).save(buf, "PNG")
    with pytest.raises(rs.ScanError, match="too large"):
        rs.prepare(buf.getvalue())


def test_forms_offer_scanning(client):
    from tests.test_business import _create
    make_user("me@example.com")
    login(client, "me@example.com")
    assert "data-scan" in client.get("/transactions/new").text
    bid = _create(client, "Studio")
    assert "data-scan" in client.get(f"/business/{bid}/entries/new?kind=expense").text
    assert "data-scan" not in client.get(f"/business/{bid}/entries/new?kind=income").text


def test_home_screen_shortcuts(client):
    m = client.get("/manifest.webmanifest").json()
    names = {s["name"]: s["url"] for s in m["shortcuts"]}
    assert names == {"Add expense": "/transactions/new", "Add business expense": "/quick/business-expense"}
    assert all(s["icons"] for s in m["shortcuts"])


def test_quick_business_expense_goes_to_the_right_place(client):
    from tests.test_business import _create
    make_user("me@example.com")
    login(client, "me@example.com")
    r = client.get("/quick/business-expense", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/business/new"        # none yet: make one
    bid = _create(client, "Studio")
    r = client.get("/quick/business-expense", follow_redirects=False)
    assert r.headers["location"] == f"/business/{bid}/entries/new?kind=expense"     # just one: straight there
    _create(client, "Shop")
    r = client.get("/quick/business-expense", follow_redirects=False)
    assert r.headers["location"] == "/business"                                      # several: pick one
    client.cookies.clear()
    assert client.get("/quick/business-expense", follow_redirects=False).headers["location"] == "/login"


def test_account_page_explains_iphone_shortcuts(client):
    make_user("me@example.com")
    login(client, "me@example.com")
    html = client.get("/account").text
    assert "Quick add on iPhone" in html and "/transactions/new" in html
