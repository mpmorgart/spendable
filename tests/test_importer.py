"""CSV reading, column matching, amounts, dates and duplicate detection."""
import datetime as dt
from decimal import Decimal

import pytest

from app import importer as im
from app.web import FormError

D = dt.date


def test_read_csv_bom_semicolon_and_blank_rows():
    data = "\ufeffDate;Description;Amount\r\n2026-01-02;Coffee;3,50\r\n\r\n;;\r\n#2026-01-03;skip;1\r\n".encode()
    header, rows = im.read_csv(data)
    assert header == ["Date", "Description", "Amount"]
    assert rows == [["2026-01-02", "Coffee", "3,50"]]


def test_read_csv_limits():
    with pytest.raises(FormError):
        im.read_csv(b"")
    with pytest.raises(FormError):
        im.read_csv(b"Date,Description,Amount\n")
    with pytest.raises(FormError):
        im.read_csv(b"x" * (im.MAX_BYTES + 1))
    big = "Date,Description,Amount\n" + "2026-01-01,a,1\n" * (im.MAX_ROWS + 1)
    with pytest.raises(FormError):
        im.read_csv(big.encode())


@pytest.mark.parametrize("raw,want", [
    ("12.50", "12.50"), ("(12.50)", "-12.50"), ("-$1,234.56", "-1234.56"), ("$7", "7.00"),
    ("12.50 CR", "-12.50"), ("+3", "3.00"), ("1,000.10 USD", "1000.10"),
])
def test_parse_amount(raw, want):
    assert im.parse_amount(raw) == Decimal(want)


def test_parse_amount_rejects():
    for bad in ("", "abc", "1e999", "=1+1"):
        with pytest.raises(ValueError):
            im.parse_amount(bad)


def test_parse_date_formats():
    assert im.parse_date("2026-03-04") == D(2026, 3, 4)
    assert im.parse_date("03/04/2026", "mdy") == D(2026, 3, 4)
    assert im.parse_date("03/04/2026", "dmy") == D(2026, 4, 3)
    assert im.parse_date("3/4/26") == D(2026, 3, 4)
    assert im.parse_date("2026-03-04T00:00:00") == D(2026, 3, 4)
    for bad in ("13/40/2026", "yesterday", "1890-01-01"):
        with pytest.raises(ValueError):
            im.parse_date(bad)


def test_template_round_trip_auto_maps():
    for target in im.TARGETS.values():
        header, rows = im.read_csv(im.template_csv(target) + b"2026-01-01" + b"," * (len(target.fields) - 1) + b"\r\n")
        assert im.auto_mapping(target, header) is not None
        assert len(rows) == 1            # the # example rows are skipped


def test_expense_rows_from_template():
    t = im.TARGETS["expenses"]
    header = t.template_header
    rows = [["2026-01-02", "Paper", "12.99", "Office", "22", "work", ""],
            ["2026-01-03", "Refund", "-5", "", "", "", ""],
            ["nope", "", "x", "", "Line 99", "", ""]]
    out = im.apply_mapping(t, rows, im.auto_mapping(t, header))
    assert out[0].values["tax_line"] == "supplies" and out[0].values["amount"] == Decimal("12.99")
    assert out[1].values["amount"] == Decimal("-5.00") and out[1].keep
    assert len(out[2].errors) == 4


def test_bank_export_signs():
    t = im.TARGETS["expenses"]
    m = {"date": 0, "description": 1, "amount": 2}
    out = im.apply_mapping(t, [["01/05/2026", "Grocer", "-40.10"], ["01/06/2026", "Payroll", "1500"]], m,
                           "mdy", "spend_negative")
    assert out[0].values["amount"] == Decimal("40.10") and out[0].keep
    assert out[1].values["amount"] == Decimal("-1500.00") and not out[1].keep
    dc = im.apply_mapping(t, [["2026-01-05", "Shop", "25.00", ""], ["2026-01-06", "Return", "", "9.99"]],
                          {"date": 0, "description": 1, "debit": 2, "credit": 3}, "ymd", "debit_credit")
    assert dc[0].values["amount"] == Decimal("25.00") and dc[1].values["amount"] == Decimal("-9.99")


def test_business_rows():
    t = im.TARGETS["business"]
    m = im.auto_mapping(t, t.template_header)
    rows = [["2026-01-05", "Income", "Shoot", "1800", "Smith", "", "Waiting", "", ""],
            ["2026-01-08", "Expense", "Lens", "649", "B&H", "Supplies", "", "", ""],
            ["2026-01-31", "Owner draw", "Me", "1000", "", "", "", "", ""],
            ["2026-01-31", "Gift", "?", "1", "", "", "", "", ""]]
    out = im.apply_mapping(t, rows, m)
    assert out[0].values["kind"] == "income" and out[0].values["status"] == "pending"
    assert out[1].values["tax_line"] == "supplies"
    assert out[2].values["kind"] == "draw"
    assert out[3].errors
    bank = im.apply_mapping(t, [["2026-02-01", "Client pay", "500"], ["2026-02-02", "Adobe", "-60"]],
                            {"date": 0, "description": 1, "amount": 2}, "ymd", "spend_negative")
    assert [r.values["kind"] for r in bank] == ["income", "expense"]
    assert bank[1].note == "Choose a Schedule C line."


def test_duplicates():
    t = im.TARGETS["income"]
    m = im.auto_mapping(t, t.template_header)
    out = im.apply_mapping(t, [["2026-01-01", "Tax refund", "640", ""], ["2026-01-01", "Tax  Refund!", "640.00", ""],
                               ["2026-02-01", "Bike", "150", ""]], m)
    im.mark_duplicates(out, {im.dup_key(D(2026, 2, 1), Decimal("150"), "bike")})
    assert [r.keep for r in out] == [True, False, False]


def test_guess_mapping_bank_headers():
    t = im.TARGETS["expenses"]
    g = im.guess_mapping(t, ["Posted Date", "Payee", "Withdrawal", "Deposit", "Balance"])
    assert g == {"date": 0, "description": 1, "debit": 2, "credit": 3}
