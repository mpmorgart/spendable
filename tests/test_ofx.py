"""Bank statement files (OFX / QFX): reading, review, bank-ID duplicates and matching hand-entered expenses."""
import html as htmllib
import re

import pytest

from app import importer as im
from tests.conftest import csrf, csrf_from, login, make_user
from tests.test_bulk import _count, _rows, _upload
from tests.test_business import _create

# Old-style OFX (SGML: no closing tags on values), as most US banks and Quicken (.qfx) send it.
SGML = b"""OFXHEADER:100
DATA:OFXSGML
VERSION:102
SECURITY:NONE
ENCODING:USASCII
CHARSET:1252

<OFX><SIGNONMSGSRSV1><SONRS><STATUS><CODE>0<SEVERITY>INFO</STATUS><DTSERVER>20260201120000</SONRS></SIGNONMSGSRSV1>
<BANKMSGSRSV1><STMTTRNRS><TRNUID>1<STMTRS><CURDEF>USD
<BANKACCTFROM><BANKID>123456789<ACCTID>000111222<ACCTTYPE>CHECKING</BANKACCTFROM>
<BANKTRANLIST><DTSTART>20260101<DTEND>20260131
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20260105120000[-5:EST]<TRNAMT>-84.20<FITID>2026010501<NAME>KROGER #123<MEMO>POS PURCHASE</STMTTRN>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20260109<TRNAMT>-12.99<FITID>2026010902<NAME>OFFICE DEPOT &amp; CO</STMTTRN>
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20260115<TRNAMT>1,250.00<FITID>2026011503<NAME>ACME PAYROLL<MEMO>DIRECT DEP</STMTTRN>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20260120<TRNAMT>-45.00<FITID>2026012004<MEMO>CHECK 1042</STMTTRN>
</BANKTRANLIST><LEDGERBAL><BALAMT>1000.00<DTASOF>20260131</LEDGERBAL></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>
"""

XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<?OFX OFXHEADER="200" VERSION="220" SECURITY="NONE" OLDFILEUID="NONE" NEWFILEUID="NONE"?>
<OFX><CREDITCARDMSGSRSV1><CCSTMTTRNRS><CCSTMTRS><CCACCTFROM><ACCTID>4111</ACCTID></CCACCTFROM>
<BANKTRANLIST>
<STMTTRN><TRNTYPE>DEBIT</TRNTYPE><DTPOSTED>20260203</DTPOSTED><TRNAMT>-30.50</TRNAMT><FITID>A1</FITID><NAME>Gas Station</NAME></STMTTRN>
<STMTTRN><TRNTYPE>CREDIT</TRNTYPE><DTPOSTED>20260204</DTPOSTED><TRNAMT>30.50</TRNAMT><FITID>A2</FITID><NAME>Refund</NAME></STMTTRN>
</BANKTRANLIST></CCSTMTRS></CCSTMTTRNRS></CREDITCARDMSGSRSV1></OFX>
"""


def test_reads_sgml_and_xml_statements():
    assert im.is_ofx(SGML) and im.is_ofx(XML) and not im.is_ofx(b"Date,Description,Amount\r\n")
    header, rows = im.read_file(SGML)
    assert header == im.OFX_HEADER
    assert rows[0] == ["2026-01-05", "KROGER #123", "-84.20", "POS PURCHASE", "000111222:2026010501"]
    assert rows[1][1] == "OFFICE DEPOT & CO" and rows[1][3] == ""
    assert rows[2][2] == "1250.00"
    assert rows[3][1] == "CHECK 1042" and rows[3][3] == ""          # no NAME: the memo becomes the description
    header, rows = im.read_file(XML)
    assert [r[1] for r in rows] == ["Gas Station", "Refund"] and rows[0][4] == "4111:A1"


def test_bad_statement_files():
    with pytest.raises(im.FormError, match="no transactions"):
        im.read_file(b"OFXHEADER:100\n\n<OFX><BANKTRANLIST></BANKTRANLIST></OFX>")
    big = b"OFXHEADER:100\n<OFX>" + b"<STMTTRN><DTPOSTED>20260101<TRNAMT>-1<NAME>x</STMTTRN>" * (im.MAX_ROWS + 1)
    with pytest.raises(im.FormError, match="at most"):
        im.read_file(big)


def test_expense_import_skips_matching_and_marks_money_in(client):
    from app.models import ImportDraft, Transaction
    make_user("me@example.com")
    login(client, "me@example.com")
    r = _upload(client, "/import/expenses", SGML, "statement.qfx")
    loc = r.headers["location"]
    assert r.status_code == 303 and re.fullmatch(r"/import/draft/\d+", loc)       # no column matching step
    html = client.get(loc).text
    assert "4 rows read" in html and "from your bank's statement" in html and "Change column matching" not in html
    assert 'name="k0" value="1" checked' in html and 'name="k2" value="1" aria-label' in html   # payroll: money in
    assert 'name="b0" value="000111222:2026010501"' in html
    assert 'value="84.20"' in html and 'value="-1250.00"' in html

    form = {k: htmllib.unescape(v) for k, v in re.findall(r'name="([a-z]+\d+|count)" value="([^"]*)"', html)}
    form = {k: v for k, v in form.items() if not k.startswith("k")}
    form.update({"csrf_token": csrf_from(html), "k0": "1", "k1": "1", "k3": "1"})
    assert client.post(loc, data=form, follow_redirects=False).status_code == 303
    assert sorted(t.description for t in _count(Transaction)) == ["CHECK 1042", "KROGER #123", "OFFICE DEPOT & CO"]
    assert _count(ImportDraft) == []

    # Next month's download overlaps: the rows already imported start unticked.
    html = client.get(_upload(client, "/import/expenses", SGML, "statement.qfx").headers["location"]).text
    assert html.count("Already imported from your bank") == 3
    assert 'name="k0" value="1" aria-label' in html


def test_matches_expenses_typed_in_by_hand(client):
    make_user("me@example.com")
    login(client, "me@example.com")
    token = csrf(client, "/bulk/expenses")
    client.post("/bulk/expenses", data={"csrf_token": token, "count": "2", **_rows({
        0: {"d": "2026-01-03", "s": "Groceries", "a": "84.20", "l": ""},     # 2 days before the bank posted it
        1: {"d": "2025-12-01", "s": "Paper", "a": "12.99", "l": ""},         # same amount, long before: not a match
    })})
    html = client.get(_upload(client, "/import/expenses", SGML, "statement.ofx").headers["location"]).text
    assert "Might already be entered as “Groceries” on Jan 3" in html
    assert 'name="k0" value="1" aria-label' in html and 'name="k1" value="1" checked' in html


def test_business_import_sets_income_and_expense(client):
    from app.models import BusinessEntry
    make_user("me@example.com")
    login(client, "me@example.com")
    bid = _create(client, "Studio")
    html = client.get(_upload(client, f"/business/{bid}/import-csv", SGML, "biz.ofx").headers["location"]).text
    assert re.search(r'name="y2"[^>]*>.*?<option value="income" selected', html, re.S)
    assert re.search(r'name="y0"[^>]*>.*?<option value="expense" selected', html, re.S)
    form = {k: htmllib.unescape(v) for k, v in re.findall(r'name="([a-z]+\d+|count)" value="([^"]*)"', html)}
    form.update({f"y{i}": y for i, y in enumerate(["expense", "expense", "income", "expense"])})
    form = {k: v for k, v in form.items() if not k.startswith("k")}
    form.update({"csrf_token": csrf_from(html), "k2": "1"})
    r = client.post(re.search(r'action="(/import/draft/\d+)"', html).group(1), data=form, follow_redirects=False)
    assert r.status_code == 303
    assert [e.description for e in _count(BusinessEntry)] == ["ACME PAYROLL"]


def test_upload_page_offers_bank_files(client):
    make_user("me@example.com")
    login(client, "me@example.com")
    html = client.get("/import/expenses").text
    assert ".ofx" in html and ".qfx" in html
