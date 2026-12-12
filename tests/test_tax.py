"""Schedule C report, CSV exports and the receipts ZIP."""
import csv
import datetime as dt
import io
import zipfile
from decimal import Decimal
from types import SimpleNamespace as NS

from app import taxreport
from tests.conftest import login, make_user

D = dt.date


def _t(id, date, amount, line, desc="x", **kw):
    base = dict(id=id, date=date, amount=Decimal(amount), tax_line=line, description=desc, category_id=None,
                tags="", notes="", split_group=None)
    base.update(kw)
    return NS(**base)


def test_build_report():
    txns = [_t(1, D(2026, 2, 1), "100", "supplies"), _t(2, D(2026, 3, 1), "80.50", "meals"),
            _t(3, D(2026, 3, 2), "500", None), _t(4, D(2025, 12, 30), "40", "supplies"),
            _t(5, D(2026, 4, 1), "-20", "supplies", "refund"), _t(6, D(2026, 5, 1), "300", "cogs")]
    bills = [NS(id=9, name="Internet", amount=Decimal("70"), tax_line="utilities", category="Home"),
             NS(id=10, name="Rent", amount=Decimal("1500"), tax_line=None, category="")]
    occs = [NS(kind="bill", ref_id=9, due_date=D(2026, 1, 5), done_on=D(2026, 1, 4), amount=Decimal("72.10"),
               note=None),
            NS(kind="bill", ref_id=9, due_date=D(2026, 2, 5), done_on=D(2026, 2, 5), amount=None, note=None),
            NS(kind="bill", ref_id=10, due_date=D(2026, 1, 1), done_on=D(2026, 1, 1), amount=None, note=None),
            NS(kind="debt", ref_id=9, due_date=D(2026, 1, 1), done_on=D(2026, 1, 1), amount=None, note=None)]
    r = taxreport.build(2026, txns, bills, occs, receipt_counts={1: 1})
    by = {t.line.key: t for t in r.lines}
    assert by["supplies"].gross == Decimal("80") and by["supplies"].count == 2      # refund nets out
    assert by["meals"].gross == Decimal("80.50") and by["meals"].deductible == Decimal("40.25")
    assert by["utilities"].gross == Decimal("142.10") and by["utilities"].count == 2
    assert r.deductible == Decimal("80") + Decimal("40.25") + Decimal("142.10")    # line 28 excludes COGS
    assert r.cogs.gross == Decimal("300")
    assert r.missing_receipts == 2         # meals $80.50 and COGS $300; supplies $100 has a receipt
    assert r.years == [2026, 2025]
    assert [i.date for i in r.items] == sorted(i.date for i in r.items)

    rows = list(csv.reader(io.StringIO(taxreport.schedule_c_csv(r).decode("utf-8-sig"))))
    assert rows[0][0] == "Schedule C line"
    assert ["28", "Total expenses"] == rows[-2][:2] and rows[-2][4] == "262.35"
    assert rows[-1][0] == "36"


def test_csv_injection_is_neutralised():
    txns = [_t(1, D(2026, 1, 2), "5", "office", '=HYPERLINK("http://evil")', notes="+1", tags="@x")]
    out = taxreport.transactions_csv(txns, {}).decode("utf-8-sig")
    row = list(csv.reader(io.StringIO(out)))[1]
    assert row[1].startswith("'=") and row[2] == "5.00" and row[5] == "'@x" and row[6] == "'+1"
    r = taxreport.build(2026, txns, [], [])
    biz = list(csv.reader(io.StringIO(taxreport.business_csv(r).decode("utf-8-sig"))))[1]
    assert biz[1].startswith("'=")


def _seed(uid):
    from app.db import SessionLocal
    from app.models import Bill, Occurrence, Receipt, Transaction

    with SessionLocal() as db:
        a = Transaction(owner_id=uid, date=D(2026, 3, 4), amount=Decimal("120"), description="Printer ink",
                        tax_line="office")
        b = Transaction(owner_id=uid, date=D(2026, 3, 5), amount=Decimal("60"), description="Client lunch",
                        tax_line="meals")
        c = Transaction(owner_id=uid, date=D(2026, 3, 6), amount=Decimal("9"), description="Personal snack")
        db.add_all([a, b, c])
        bill = Bill(owner_id=uid, name="Phone", amount=Decimal("50"), frequency="monthly", next_due=D(2026, 4, 1),
                    autopay=True, active=True, tax_line="utilities")
        db.add(bill)
        db.flush()
        db.add(Occurrence(owner_id=uid, kind="bill", ref_id=bill.id, due_date=D(2026, 3, 1), done_on=D(2026, 3, 1),
                          amount=Decimal("50")))
        db.add(Receipt(owner_id=uid, transaction_id=a.id, filename="ink.jpg", content_type="image/jpeg", size=4,
                       data=b"\xff\xd8\xff\xe0"))
        db.add(Receipt(owner_id=uid, transaction_id=c.id, filename="snack.jpg", content_type="image/jpeg", size=4,
                       data=b"\xff\xd8\xff\xe1"))
        db.commit()


def test_tax_pages_and_downloads(client):
    uid = make_user("tax@example.com")
    make_user("other@example.com")
    _seed(uid)
    login(client, "tax@example.com")
    page = client.get("/tax?year=2026")
    assert page.status_code == 200
    assert "Office expense" in page.text and "Deductible meals" in page.text and "$200.00" in page.text  # 120+30+50

    r = client.get("/tax/2026/schedule-c.csv")
    assert r.headers["content-disposition"] == 'attachment; filename="schedule-c-2026.csv"'
    assert r.headers["cache-control"] == "no-store"
    assert "200.00" in r.text

    r = client.get("/tax/2026/business.csv")
    assert "Printer ink" in r.text and "Phone" in r.text and "Personal snack" not in r.text

    r = client.get("/transactions.csv?year=2026")
    assert "Personal snack" in r.text and "Printer ink" in r.text

    r = client.get("/tax/2026/receipts.zip")
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()
    assert "receipts-2026/2026-03-04_Printer-ink_120.00.jpg" in names
    assert not any("snack" in n.lower() for n in names)     # personal receipts stay out
    assert "receipts-2026/index.csv" in names

    r = client.get("/tax/2026/print")
    assert r.status_code == 200 and "Schedule C" in r.text and "Client lunch" in r.text

    # Every download is in the audit log.
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import AuditLog
    with SessionLocal() as db:
        actions = [a.action for a in db.scalars(select(AuditLog))]
    assert actions.count("export.download") == 4

    # Another user sees none of it.
    login(client, "other@example.com")
    assert "Printer ink" not in client.get("/tax/2026/business.csv").text
    assert "Printer ink" not in client.get("/transactions.csv").text
    assert client.get("/tax/99999/print").status_code == 404


def test_exports_need_sign_in(client):
    r = client.get("/tax/2026/business.csv", follow_redirects=False)
    assert r.status_code in (302, 303, 401)
