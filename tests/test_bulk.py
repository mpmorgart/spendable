"""Quick-entry grid and CSV import: templates, matching, review, duplicates and access."""
import re

from sqlalchemy import select

from app import importer as im
from tests.conftest import csrf, csrf_from, login, make_user
from tests.test_business import _add, _create


def _rows(data: dict) -> dict:
    """Flatten {i: {field: value}} into the editor's form names."""
    out = {}
    for i, r in data.items():
        for k, v in r.items():
            out[f"{k}{i}"] = v
    return out


def _count(model, **where):
    from app.db import SessionLocal
    with SessionLocal() as db:
        items = list(db.scalars(select(model)))
    return [x for x in items if all(getattr(x, k) == v for k, v in where.items())]


def test_grid_expenses_all_or_nothing(client):
    from app.models import Transaction
    make_user("me@example.com")
    login(client, "me@example.com")
    page = client.get("/bulk/expenses")
    assert page.status_code == 200 and 'name="d9"' in page.text
    token = csrf_from(page.text)
    rows = {0: {"d": "2026-03-01", "s": "Groceries", "a": "84.20", "l": ""},
            1: {"d": "2026-03-02", "s": "", "a": "", "l": ""},                      # blank: skipped
            2: {"d": "2026-03-03", "s": "Bad one", "a": "abc", "l": ""}}
    r = client.post("/bulk/expenses", data={"csrf_token": token, "count": "3", **_rows(rows)})
    assert r.status_code == 400 and "1 row needs a fix" in r.text
    assert 'class="bulk-row bad"' in r.text and 'value="Groceries"' in r.text
    assert _count(Transaction) == []

    rows[2]["a"] = "-5.00"   # a refund
    r = client.post("/bulk/expenses", data={"csrf_token": token, "count": "3", "t0": "Food, weekly",
                                            **_rows(rows)}, follow_redirects=False)
    assert r.status_code == 303
    saved = sorted(_count(Transaction), key=lambda t: t.date)
    assert [(t.description, str(t.amount)) for t in saved] == [("Groceries", "84.20"), ("Bad one", "-5.00")]
    assert saved[0].tags == "food,weekly"


def test_grid_other_income_and_business(client):
    from app.models import BusinessEntry, OtherIncome
    make_user("me@example.com")
    login(client, "me@example.com")
    token = csrf(client, "/bulk/income")
    r = client.post("/bulk/income", data={"csrf_token": token, "count": "1",
                                          **_rows({0: {"d": "2026-02-01", "s": "Gift", "a": "50"}})},
                    follow_redirects=False)
    assert r.status_code == 303 and len(_count(OtherIncome)) == 1

    bid = _create(client)
    page = client.get(f"/business/{bid}/bulk?kind=expense")
    assert page.status_code == 200
    rows = {0: {"y": "income", "d": "2026-02-01", "s": "Shoot", "a": "900", "p": "Smith", "st": "pending"},
            1: {"y": "expense", "d": "2026-02-02", "s": "Lens", "a": "300", "l": ""}}
    r = client.post(f"/business/{bid}/bulk?kind=expense", data={"csrf_token": csrf_from(page.text), "count": "2",
                                                                  **_rows(rows)})
    assert r.status_code == 400 and "Schedule C" in r.text
    rows[1]["l"] = "supplies"
    r = client.post(f"/business/{bid}/bulk?kind=expense", data={"csrf_token": csrf_from(page.text), "count": "2",
                                                                  **_rows(rows)}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/business/{bid}/expenses"
    got = {e.description: e for e in _count(BusinessEntry, business_id=bid)}
    assert got["Shoot"].status == "pending" and got["Lens"].tax_line == "supplies"


def test_template_download(client):
    make_user("me@example.com")
    login(client, "me@example.com")
    r = client.get("/import/expenses/template.csv")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    assert r.content.decode("utf-8-sig").startswith("Date,Description,Amount,Category")
    bid = _create(client)
    r = client.get(f"/business/{bid}/import-csv/template.csv")
    assert "Client or vendor" in r.text
    assert client.get("/import/nope/template.csv").status_code == 404


def _upload(client, path, content: bytes, name="export.csv"):
    token = csrf(client, path)
    return client.post(path, data={"csrf_token": token}, files={"file": (name, content, "text/csv")},
                       follow_redirects=False)


def test_template_import_review_and_duplicates(client):
    from app.models import Category, ImportDraft, Transaction
    make_user("me@example.com")
    login(client, "me@example.com")
    token = csrf(client, "/categories/new")
    client.post("/categories/new", data={"csrf_token": token, "name": "Groceries", "kind": "spending",
                                          "alloc_type": "fixed", "alloc_value": "400"})
    cat = _count(Category)[0]
    # One already saved: it should start unticked.
    token = csrf(client, "/bulk/expenses")
    client.post("/bulk/expenses", data={"csrf_token": token, "count": "1",
                                        **_rows({0: {"d": "2026-01-15", "s": "Corner Market", "a": "84.20", "l": ""}})})

    csv_bytes = im.template_csv(im.TARGETS["expenses"]) + (
        b"2026-01-15,Corner Market,84.20,groceries,,,\r\n"
        b"2026-01-16,Paper,12.99,,Supplies,office,\r\n"
        b"not a date,Broken,1.00,,,,\r\n")
    r = _upload(client, "/import/expenses", csv_bytes)
    assert r.status_code == 303 and re.fullmatch(r"/import/draft/\d+", r.headers["location"])   # template: no matching step
    review = client.get(r.headers["location"])
    assert review.status_code == 200
    html = review.text
    assert "3 rows read" in html and "1 looks already saved" in html
    assert 'name="k0" value="1" aria-label="Import row 1">' in html                    # duplicate: unticked
    assert 'name="k1" value="1" checked' in html
    assert 'name="k2" value="1" aria-label' in html and "isn" in html                 # unreadable: unticked
    assert f'<option value="{cat.id}" selected>Groceries' in html                     # category matched by name

    form = {k: v for k, v in re.findall(r'name="([a-z]+\d+|count)" value="([^"]*)"', html)}
    form = {k: v for k, v in form.items() if not k.startswith("k")}
    form.update({"csrf_token": csrf_from(html), "k1": "1", "l1": "supplies", "c1": ""})
    r = client.post(r.headers["location"], data=form, follow_redirects=False)
    assert r.status_code == 303 and "Imported" in r.headers.get("set-cookie", "")
    assert sorted(t.description for t in _count(Transaction)) == ["Corner Market", "Paper"]
    assert _count(ImportDraft) == []


def test_bank_export_matching_is_remembered(client):
    from app.models import ImportProfile, OtherIncome
    make_user("me@example.com")
    login(client, "me@example.com")
    bank = b"Posting Date,Payee,Withdrawals,Deposits\n03/05/2026,IRS TREAS 310,,640.00\n03/06/2026,Coffee,4.50,\n"
    r = _upload(client, "/import/income", bank)
    assert r.headers["location"].endswith("/map")
    page = client.get(r.headers["location"])
    assert "Posting Date" in page.text
    token = csrf_from(page.text)
    data = {"csrf_token": token, "date_fmt": "mdy", "amount_mode": "debit_credit", "m_date": "0",
            "m_description": "1", "m_debit": "2", "m_credit": "3", "remember": "on"}
    bad = client.post(r.headers["location"], data={**data, "m_date": ""})
    assert bad.status_code == 400
    ok = client.post(r.headers["location"], data=data, follow_redirects=False)
    assert ok.status_code == 303
    html = client.get(ok.headers["location"]).text
    assert 'name="k0" value="1" checked' in html and 'value="640.00"' in html
    assert "Money out, not income" in html
    assert len(_count(ImportProfile)) == 1

    # Same layout again: goes straight to review.
    r2 = _upload(client, "/import/income", bank)
    assert not r2.headers["location"].endswith("/map")
    assert "columns matched like last time" in client.get(r2.headers["location"]).text
    # Cancelling deletes the upload.
    token = csrf(client, r2.headers["location"])
    client.post(r2.headers["location"] + "/cancel", data={"csrf_token": token})
    assert client.get(r2.headers["location"]).status_code == 404
    assert _count(OtherIncome) == []


def test_upload_errors(client):
    make_user("me@example.com")
    login(client, "me@example.com")
    r = _upload(client, "/import/expenses", b"Date,Description\n")
    assert r.status_code == 400 and "no entries" in r.text
    r = _upload(client, "/import/expenses", b"x" * (im.MAX_BYTES + 10))
    assert r.status_code == 400 and "2 MB" in r.text


def test_import_access(client):
    make_user("owner@example.com")
    make_user("viewer@example.com")
    make_user("other@example.com")
    login(client, "owner@example.com")
    bid = _create(client, "Secret LLC")
    _add(client, bid, "income", amount="100", description="Job", status="paid")
    s = client.get(f"/business/{bid}/settings").text
    client.post(f"/business/{bid}/shares", data={"csrf_token": csrf_from(s), "email": "viewer@example.com",
                                                 "level": "view"})
    r = _upload(client, f"/business/{bid}/import-csv", im.template_csv(im.TARGETS["business"]) +
                b"2026-01-05,Income,Shoot,100,Smith,,Paid,,\r\n")
    draft = r.headers["location"]
    assert client.get(draft).status_code == 200

    login(client, "other@example.com")              # someone else's draft and business
    assert client.get(draft).status_code == 404
    assert client.get(f"/business/{bid}/import-csv").status_code == 404
    assert client.get(f"/business/{bid}/bulk").status_code == 404

    login(client, "viewer@example.com")             # view-only
    assert client.get(f"/business/{bid}/import-csv").status_code == 403
    assert client.get(f"/business/{bid}/bulk").status_code == 403
    token = csrf(client)
    r = client.post(f"/business/{bid}/bulk", data={"csrf_token": token, "count": "0"})
    assert r.status_code == 403
