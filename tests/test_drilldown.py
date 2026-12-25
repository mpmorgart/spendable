"""Summary page: every savings goal, and circle charts that open a breakdown."""
import datetime as dt
import re

from tests.conftest import csrf, login, make_user


def _setup(client):
    make_user("s@example.com")
    login(client, "s@example.com")
    t = csrf(client)
    today = dt.date.today()

    def post(path, **data):
        r = client.post(path, data={"csrf_token": t, "active": "on", **data}, follow_redirects=False)
        assert r.status_code == 303, (path, r.text[:300])

    post("/paychecks/new", name="Job", amount="2000", frequency="biweekly", start_date=today.isoformat())
    post("/bills/new", name="Mortgage", amount="900", frequency="once", next_due=today.isoformat())
    post("/debts/new", name="Card", balance="1000", apr="19.9", min_payment="35", next_due=today.isoformat())
    post("/categories/new", name="Groceries", kind="spending", alloc_type="fixed", alloc_value="300")
    post("/categories/new", name="Vacation", kind="savings", alloc_type="fixed", alloc_value="100")
    from app.db import SessionLocal
    from app.models import Category
    with SessionLocal() as db:
        ids = {c.name: c.id for c in db.query(Category).all()}
    post("/transactions/new", amount="25.50", date=today.isoformat(), description="Kroger",
         category_id=str(ids["Groceries"]), next="/")
    post("/transactions/new", amount="8", date=today.isoformat(), description="Coffee", next="/")
    return t, ids


def _goal(client, t, name, target, when=None):
    data = {"csrf_token": t, "name": name, "target": target, "active": "on"}
    if when:
        data["target_date"] = when
    assert client.post("/goals/new", data=data, follow_redirects=False).status_code == 303


def test_summary_shows_every_goal(client):
    t, _ = _setup(client)
    for n in range(8):
        _goal(client, t, f"Goal {n}", "1000", f"2030-0{n + 1}-01")
    page = client.get("/").text
    found = re.findall(r'<h3[^>]*>(Goal \d)</h3>', page) or re.findall(r'>(Goal \d)<', page)
    assert sorted(set(found)) == [f"Goal {n}" for n in range(8)]
    assert "Show all 8 goals" in page
    first = page.index("Goal 0")
    assert first < page.index("Goal 5") < page.index("Show all 8 goals") < page.index("Goal 6")


def test_few_goals_have_no_show_all(client):
    t, _ = _setup(client)
    for n in range(4):
        _goal(client, t, f"Goal {n}", "500")
    page = client.get("/").text
    assert all(f"Goal {n}" in page for n in range(4)) and "Show all" not in page


def test_paycheck_chart_slices_link_to_breakdowns(client):
    _setup(client)
    page = client.get("/").text
    for part in ("bills", "debts", "spending", "savings", "unallocated"):
        assert f'href="/breakdown/{part}"' in page, part
    assert 'data-sheet' in page


def test_bills_debts_spending_savings_breakdowns(client):
    _setup(client)
    bills = client.get("/breakdown/bills")
    assert bills.status_code == 200 and "sheet-content" in bills.text
    assert "Mortgage" in bills.text and "$900.00" in bills.text and "Not paid" in bills.text
    debts = client.get("/breakdown/debts").text
    assert "Card" in debts and "$35.00" in debts and "$1,000.00" in debts
    spending = client.get("/breakdown/spending").text
    assert "Groceries" in spending and "$300.00" in spending and "$25.50" in spending and "$274.50" in spending
    savings = client.get("/breakdown/savings").text
    assert "Vacation" in savings and "$100.00" in savings
    unalloc = client.get("/breakdown/unallocated").text
    assert 'href="/categories"' in unalloc and "$665.00" in unalloc   # 2000-900-35-300-100
    assert client.get("/breakdown/nope").status_code == 404


def test_spending_chart_opens_a_categorys_expenses(client):
    _, ids = _setup(client)
    page = client.get("/").text
    assert f'href="/breakdown/category/{ids["Groceries"]}"' in page
    assert 'href="/breakdown/category/none"' in page
    g = client.get(f"/breakdown/category/{ids['Groceries']}").text
    assert "Kroger" in g and "Coffee" not in g
    assert "$25.50 of $300.00 used" in g and "$274.50 left" in g
    u = client.get("/breakdown/category/none").text
    assert "Coffee" in u and "Kroger" not in u
    assert client.get("/breakdown/category/999999").status_code == 404


def test_breakdowns_are_private(client):
    _, ids = _setup(client)
    client.cookies.clear()
    make_user("other@example.com")
    login(client, "other@example.com")
    assert client.get(f"/breakdown/category/{ids['Groceries']}").status_code == 404
    assert "Mortgage" not in client.get("/breakdown/bills").text
