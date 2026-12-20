"""One-off personal income joins the pay period it falls in."""
import datetime as dt
import re
from decimal import Decimal
from types import SimpleNamespace as NS

from app import budget
from tests.conftest import csrf, login, make_user

D = dt.date


def test_other_income_in_period():
    pay = NS(id=1, name="Job", amount=Decimal("1000"), frequency="biweekly", start_date=D(2026, 1, 2),
             second_day=None, active=True, variable=False)
    gift = NS(id=7, date=D(2026, 1, 5), amount=Decimal("250"), description="Gift")
    later = NS(id=8, date=D(2026, 3, 5), amount=Decimal("99"), description="Later")
    data = budget.LedgerData([pay], [], [], [], [], other_income=[gift, later])
    p = budget.build_period(data, D(2026, 1, 2), D(2026, 1, 15), D(2026, 1, 6))
    assert p.income_total == Decimal("1250")
    other = [i for i in p.income if i.kind == "other"]
    assert len(other) == 1 and other[0].done and other[0].name == "Gift"


def test_other_income_pages(client):
    make_user("me@example.com")
    login(client, "me@example.com")
    token = csrf(client, "/income/new")
    r = client.post("/income/new", data={"csrf_token": token, "amount": "640", "description": "Tax refund",
                                         "date": dt.date.today().isoformat()}, follow_redirects=False)
    assert r.status_code == 303
    assert "Tax refund" in client.get("/income").text
    bad = client.post("/income/new", data={"csrf_token": token, "amount": "0", "description": "x",
                                           "date": "2026-01-01"})
    assert bad.status_code == 400
    eid = re.search(r"/income/(\d+)/edit", client.get("/income").text).group(1)
    assert client.get(f"/income/{eid}/edit").status_code == 200
