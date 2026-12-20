"""Year-end business report for Schedule C, plus CSV and receipt exports.

Cash basis: an expense counts in the year it was paid. Business expenses are
transactions tagged with a Schedule C line; business bills count each time
they were marked paid. Meals are 50% deductible. This is a bookkeeping aid,
not tax advice.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import re
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from . import tax

CENT = Decimal("0.01")


def _money(v) -> Decimal:
    return Decimal(v or 0).quantize(CENT, ROUND_HALF_UP)


@dataclass
class Item:
    date: dt.date
    description: str
    line: tax.Line
    amount: Decimal
    source: str              # "Expense" or "Bill"
    ref_id: int
    category: str = ""
    tags: str = ""
    notes: str = ""
    receipts: int = 0

    @property
    def deductible(self) -> Decimal:
        return _money(self.amount * self.line.deductible)


@dataclass
class LineTotal:
    line: tax.Line
    gross: Decimal = Decimal(0)
    deductible: Decimal = Decimal(0)
    count: int = 0


@dataclass
class Report:
    year: int
    items: list[Item] = field(default_factory=list)
    lines: list[LineTotal] = field(default_factory=list)
    gross: Decimal = Decimal(0)
    deductible: Decimal = Decimal(0)
    missing_receipts: int = 0   # business expenses over $75 without a receipt
    years: list[int] = field(default_factory=list)
    # Business books only: income received in the year (Schedule C line 1).
    income: Decimal = Decimal(0)
    income_count: int = 0
    business: bool = False

    @property
    def gross_profit(self) -> Decimal:
        """Line 5: gross receipts minus purchases (line 4 before inventory changes)."""
        return self.income - (self.cogs.gross if self.cogs else Decimal(0))

    @property
    def net_profit(self) -> Decimal:
        """Line 31 before the home-office deduction (line 30), which isn't tracked here."""
        return self.gross_profit - self.deductible

    @property
    def cogs(self) -> LineTotal | None:
        return next((t for t in self.lines if t.line.key == "cogs"), None)

    @property
    def expense_lines(self) -> list[LineTotal]:
        return [t for t in self.lines if t.line.key != "cogs"]


RECEIPT_THRESHOLD = Decimal(75)  # the IRS generally wants receipts for lodging and for expenses of $75 or more


def build(year: int, transactions: Iterable, bills: Iterable, occurrences: Iterable,
          categories: dict[int, str] | None = None, receipt_counts: dict[int, int] | None = None) -> Report:
    categories = categories or {}
    receipt_counts = receipt_counts or {}
    report = Report(year=year)
    years: set[int] = set()
    for t in transactions:
        ln = tax.line(t.tax_line)
        if ln is None or t.date is None:
            continue
        years.add(t.date.year)
        if t.date.year != year:
            continue
        report.items.append(Item(t.date, t.description or "", ln, _money(t.amount), "Expense", t.id,
                                 categories.get(t.category_id, ""), t.tags or "", t.notes or "",
                                 receipt_counts.get(t.id, 0)))
    by_bill = {b.id: b for b in bills}
    for o in occurrences:
        bill = by_bill.get(o.ref_id) if o.kind == "bill" else None
        ln = tax.line(bill.tax_line) if bill is not None else None
        paid = o.done_on or o.due_date
        if ln is None or paid is None:
            continue
        years.add(paid.year)
        if paid.year != year:
            continue
        amount = o.amount if o.amount is not None else bill.amount
        report.items.append(Item(paid, bill.name, ln, _money(amount), "Bill", bill.id, bill.category or "",
                                 notes=o.note or ""))
    report.items.sort(key=lambda i: (i.date, i.description.lower()))

    totals: dict[str, LineTotal] = {}
    for i in report.items:
        lt = totals.setdefault(i.line.key, LineTotal(i.line))
        lt.gross += i.amount
        lt.deductible += i.deductible
        lt.count += 1
        if i.source == "Expense" and i.amount >= RECEIPT_THRESHOLD and not i.receipts:
            report.missing_receipts += 1
    order = {ln.key: n for n, ln in enumerate(tax.LINES)}
    report.lines = sorted(totals.values(), key=lambda t: order[t.line.key])
    report.gross = sum((t.gross for t in report.lines), Decimal(0))
    report.deductible = sum((t.deductible for t in report.expense_lines), Decimal(0))
    years.add(year)
    report.years = sorted(years, reverse=True)
    return report


# ---------------------------------------------------------------- CSV

_FORMULA = re.compile(r"^[=+\-@\t\r]")


def safe(text) -> str:
    """Neutralise spreadsheet formulas in user-entered text (CSV injection)."""
    s = "" if text is None else str(text)
    return "'" + s if _FORMULA.match(s) else s


def _csv(rows: list[list]) -> bytes:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\r\n").writerows(rows)
    return ("﻿" + buf.getvalue()).encode()  # BOM so Excel reads UTF-8


def schedule_c_csv(r: Report) -> bytes:
    rows: list[list] = [["Schedule C line", "Description", "Items", "Amount paid", "Deductible amount"]]
    if r.business:
        rows.append(["1", "Gross receipts or sales", r.income_count, f"{r.income:.2f}", ""])
    for t in r.expense_lines:
        rows.append([t.line.number, t.line.name, t.count, f"{t.gross:.2f}", f"{t.deductible:.2f}"])
    rows.append(["28", "Total expenses", sum(t.count for t in r.expense_lines), "",
                 f"{r.deductible:.2f}"])
    if r.cogs:
        rows.append([r.cogs.line.number, r.cogs.line.name, r.cogs.count, f"{r.cogs.gross:.2f}",
                     f"{r.cogs.deductible:.2f}"])
    if r.business:
        rows.append(["31", "Net profit (before home office)", "", "", f"{r.net_profit:.2f}"])
    return _csv(rows)


def entries_csv(entries: Iterable, receipt_counts: dict[int, int] | None = None) -> bytes:
    """Every entry in a business's books: income, expenses and owner draws."""
    receipt_counts = receipt_counts or {}
    kinds = {"income": "Income", "expense": "Expense", "draw": "Owner draw"}
    rows: list[list] = [["Date", "Type", "Description", "Client or vendor", "Schedule C line", "Amount",
                         "Status", "Paid on", "Notes", "Receipts"]]
    for e in sorted(entries, key=lambda e: (e.date or dt.date.min, e.id)):
        ln = tax.line(e.tax_line) if e.kind == "expense" else None
        status = ("Waiting for payment" if e.status == "pending" else "Paid") if e.kind == "income" else ""
        rows.append([e.date.isoformat() if e.date else "", kinds.get(e.kind, e.kind), safe(e.description),
                     safe(e.party), ln.label if ln else "", f"{_money(e.amount):.2f}", status,
                     e.paid_on.isoformat() if e.paid_on else "", safe(e.notes), receipt_counts.get(e.id, 0)])
    return _csv(rows)


def business_csv(r: Report) -> bytes:
    rows: list[list] = [["Date", "Description", "Schedule C line", "Line name", "Amount", "Deductible",
                         "Source", "Category", "Tags", "Notes", "Receipts"]]
    for i in r.items:
        rows.append([i.date.isoformat(), safe(i.description), i.line.number, i.line.name, f"{i.amount:.2f}",
                     f"{i.deductible:.2f}", i.source, safe(i.category), safe(i.tags), safe(i.notes), i.receipts])
    return _csv(rows)


def transactions_csv(transactions: Iterable, categories: dict[int, str]) -> bytes:
    rows: list[list] = [["Date", "Description", "Amount", "Category", "Business line", "Tags", "Notes"]]
    for t in sorted(transactions, key=lambda t: (t.date or dt.date.min, t.id)):
        ln = tax.line(t.tax_line)
        rows.append([t.date.isoformat() if t.date else "", safe(t.description), f"{_money(t.amount):.2f}",
                     safe(categories.get(t.category_id, "")), ln.label if ln else "", safe(t.tags),
                     safe(t.notes)])
    return _csv(rows)


# ---------------------------------------------------------------- receipts ZIP

def _slug(text: str, limit: int = 40) -> str:
    s = re.sub(r"[^\w\- ]+", "", text or "").strip().replace(" ", "-")
    return (s[:limit] or "expense").strip("-")


def receipts_zip(r: Report, receipts: Iterable[tuple[object, list[int]]]) -> bytes:
    """receipts: (receipt, ids of the transactions it covers; several for a split expense).
    Only receipts for this year's business expenses are included; names sort by date."""
    by_txn = {i.ref_id: i for i in r.items if i.source == "Expense"}
    buf = io.BytesIO()
    used: set[str] = set()
    index: list[list] = [["File", "Date", "Description", "Schedule C line", "Amount"]]
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rc, txn_ids in receipts:
            item = next((by_txn[t] for t in txn_ids if t in by_txn), None)
            if item is None:
                continue
            ext = rc.filename.rsplit(".", 1)[-1].lower() if "." in rc.filename else "bin"
            base = f"{item.date.isoformat()}_{_slug(item.description)}_{item.amount:.2f}"
            name, n = f"{base}.{ext}", 2
            while name in used:
                name, n = f"{base}_{n}.{ext}", n + 1
            used.add(name)
            zf.writestr(f"receipts-{r.year}/{name}", rc.data)
            index.append([name, item.date.isoformat(), safe(item.description), item.line.number,
                          f"{item.amount:.2f}"])
        zf.writestr(f"receipts-{r.year}/index.csv", _csv(index))
    return buf.getvalue()
