"""Paychecks inside an expense import: spotted, matched to a payday, and logged as received."""
import datetime as dt
import html as htmllib
import re
from urllib.parse import unquote

from tests.conftest import csrf, csrf_from, login, make_user
from tests.test_bulk import _count, _upload
from tests.test_ofx import SGML  # has "ACME PAYROLL" +1,250.00 on 2026-01-15


def _paycheck(client, name="Job", amount="1250", start="2026-01-16", frequency="biweekly"):
    t = csrf(client)
    r = client.post("/paychecks/new", data={"csrf_token": t, "name": name, "amount": amount,
                                            "frequency": frequency, "start_date": start, "active": "on"},
                    follow_redirects=False)
    assert r.status_code == 303
    from app.db import SessionLocal
    from app.models import Paycheck
    with SessionLocal() as db:
        return [p.id for p in db.query(Paycheck).all() if p.name == name][0]


def _form(html: str) -> dict:
    form = {k: htmllib.unescape(v) for k, v in re.findall(r'name="([a-z]+\d+|count)" value="([^"]*)"', html)}
    for name, value in re.findall(r'<select name="(w\d+)"[^>]*>.*?<option value="([^"]*)" selected', html, re.S):
        form[name] = value
    form = {k: v for k, v in form.items() if not re.fullmatch(r"k\d+", k)}
    form["csrf_token"] = csrf_from(html)
    return form


def test_payroll_deposit_is_matched_to_the_nearest_payday(client):
    from app.models import Occurrence, Transaction
    make_user("me@example.com")
    login(client, "me@example.com")
    pid = _paycheck(client)
    loc = _upload(client, "/import/expenses", SGML, "jan.qfx").headers["location"]
    html = client.get(loc).text
    # Row 2 (ACME PAYROLL, Jan 15) is set to the paycheck, ticked, and shown as money received.
    assert re.search(rf'name="w2"[^>]*>.*?<option value="pay:{pid}" selected>Paycheck: Job', html, re.S)
    assert 'name="k2" value="1" checked' in html and 'name="a2" value="1250.00"' in html
    assert "Logs Job’s Jan 16 payday as received" in html
    # Other rows offer the choice too, starting as expenses.
    assert re.search(r'name="w0"[^>]*>.*?<option value="expense" selected>Expense', html, re.S)

    form = _form(html)
    form.update({"k0": "1", "k2": "1"})
    r = client.post(loc, data=form, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert "Imported 1 expense ($84.20), 1 paycheck ($1,250.00)." in unquote(r.headers["set-cookie"])
    occ = _count(Occurrence)
    assert len(occ) == 1 and occ[0].kind == "income" and occ[0].ref_id == pid
    assert occ[0].due_date == dt.date(2026, 1, 16) and occ[0].done_on == dt.date(2026, 1, 15)
    assert str(occ[0].amount) == "1250.00"
    assert [t.description for t in _count(Transaction)] == ["KROGER #123"]      # the paycheck isn't an expense

    # Importing an overlapping file again: that payday is already received, so it starts unticked.
    html = client.get(_upload(client, "/import/expenses", SGML.replace(b"<FITID>2026011503", b"<FITID>X"),
                              "again.qfx").headers["location"]).text
    assert 'name="k2" value="1" aria-label' in html and "already marked received" in html


def test_amount_close_to_a_paycheck_counts_even_without_payroll_words(client):
    make_user("me@example.com")
    login(client, "me@example.com")
    pid = _paycheck(client, "Side job", amount="1200")
    data = SGML.replace(b"<NAME>ACME PAYROLL<MEMO>DIRECT DEP", b"<NAME>ACH CREDIT 0042")
    html = client.get(_upload(client, "/import/expenses", data, "x.ofx").headers["location"]).text
    assert re.search(rf'name="w2"[^>]*>.*?<option value="pay:{pid}" selected', html, re.S)


def test_choosing_other_income_and_bad_paycheck_choices(client):
    from app.models import OtherIncome
    make_user("me@example.com")
    login(client, "me@example.com")
    pid = _paycheck(client, start="2026-03-06")                      # no payday anywhere near January
    loc = _upload(client, "/import/expenses", SGML, "jan.qfx").headers["location"]
    html = client.get(loc).text
    assert re.search(r'name="w2"[^>]*>.*?<option value="expense" selected', html, re.S)   # no payday close by
    form = _form(html)
    form.update({"k2": "1", "w2": f"pay:{pid}"})
    r = client.post(loc, data=form)
    assert r.status_code == 400 and "No Job payday within 5 days of Jan 15" in htmllib.unescape(r.text)
    form.update({"w2": "pay:99999"})
    assert client.post(loc, data=form).status_code == 400
    form.update({"w2": "income"})
    r = client.post(loc, data=form, follow_redirects=False)
    assert r.status_code == 303
    inc = _count(OtherIncome)
    assert [(i.description, str(i.amount)) for i in inc] == [("ACME PAYROLL", "1250.00")]


def test_two_rows_cant_fill_the_same_payday(client):
    make_user("me@example.com")
    login(client, "me@example.com")
    pid = _paycheck(client)
    loc = _upload(client, "/import/expenses", SGML, "jan.qfx").headers["location"]
    form = _form(client.get(loc).text)
    form.update({"k1": "1", "w1": f"pay:{pid}", "a1": "1250", "d1": "2026-01-15", "k2": "1"})
    r = client.post(loc, data=form)
    assert r.status_code == 400 and "same payday" in r.text


def test_no_paychecks_set_up_still_offers_other_income(client):
    make_user("me@example.com")
    login(client, "me@example.com")
    html = client.get(_upload(client, "/import/expenses", SGML, "jan.qfx").headers["location"]).text
    assert '<option value="income"' in html and "pay:" not in html
