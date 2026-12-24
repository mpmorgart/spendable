"""CSV and bank statement (OFX/QFX) import: templates, reading bank/card exports, column
matching, and row clean-up.

Pure functions only: the router stores uploads and turns rows into records.
Everything is read as text; nothing in a file is ever evaluated.
"""
from __future__ import annotations

import csv
import datetime as dt
import html
import io
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from . import tax
from .web import FormError

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 2000


@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str            # the template's column header
    required: bool = False
    aliases: tuple[str, ...] = ()   # common bank-export header names


@dataclass(frozen=True)
class Target:
    key: str
    title: str
    fields: tuple[FieldSpec, ...]
    examples: tuple[tuple[str, ...], ...]

    @property
    def template_header(self) -> list[str]:
        return [f.label for f in self.fields]


_DATE = FieldSpec("date", "Date", True, ("transaction date", "posted date", "posting date", "trans date"))
_DESC = FieldSpec("description", "Description", True, ("payee", "merchant", "name", "memo", "details"))
_AMOUNT = FieldSpec("amount", "Amount", False, ("amount (usd)", "transaction amount"))
_DEBIT = FieldSpec("debit", "Debit", False, ("withdrawal", "withdrawals", "money out", "charges"))
_CREDIT = FieldSpec("credit", "Credit", False, ("deposit", "deposits", "money in", "payments"))
_NOTES = FieldSpec("notes", "Notes", False, ("note",))
_LINE = FieldSpec("tax_line", "Schedule C line", False, ("tax line", "business line", "schedule c"))

TARGETS: dict[str, Target] = {
    "expenses": Target("expenses", "Expenses", (
        _DATE, _DESC, _AMOUNT, FieldSpec("category", "Category", False, ("budget category",)), _LINE,
        FieldSpec("tags", "Tags"), _NOTES,
    ), (
        ("#2026-01-15", "Example: groceries (rows starting with # are skipped)", "84.20", "Groceries", "", "", ""),
        ("#2026-01-16", "Example: printer paper for the business", "12.99", "", "Supplies", "office", ""),
        ("#2026-01-20", "Example: refund (negative amount)", "-20.00", "Groceries", "", "", ""),
    )),
    "income": Target("income", "Other income", (_DATE, _DESC, _AMOUNT, _NOTES), (
        ("#2026-01-10", "Example: tax refund (rows starting with # are skipped)", "640.00", ""),
        ("#2026-02-03", "Example: sold a bike", "150.00", "Marketplace"),
    )),
    "business": Target("business", "Business income and expenses", (
        _DATE, FieldSpec("kind", "Type", False, ("transaction type",)), _DESC, _AMOUNT,
        FieldSpec("party", "Client or vendor", False, ("client", "vendor", "customer", "payee")),
        _LINE, FieldSpec("status", "Status"), FieldSpec("paid_on", "Paid on", False, ("date paid",)), _NOTES,
    ), (
        ("#2026-01-05", "Income", "Example: wedding shoot (rows starting with # are skipped)", "1800.00",
         "Smith family", "", "Paid", "2026-01-05", ""),
        ("#2026-01-08", "Expense", "Example: camera lens", "649.00", "B&H", "Supplies", "", "", ""),
        ("#2026-01-20", "Income", "Example: invoice not paid yet", "950.00", "Acme Corp", "", "Waiting", "", ""),
        ("#2026-01-31", "Owner draw", "Example: paid myself", "1000.00", "", "", "", "", ""),
    )),
}

# Fields a bank export is matched to (the template has its own simpler columns).
MAP_FIELDS: dict[str, tuple[FieldSpec, ...]] = {
    t.key: tuple(f for f in t.fields if f.key != "amount") + (_AMOUNT, _DEBIT, _CREDIT) for t in TARGETS.values()
}

DATE_FORMATS = {"mdy": "Month/Day/Year (US)", "dmy": "Day/Month/Year", "ymd": "Year-Month-Day"}
AMOUNT_MODES = {
    "spend_negative": "Money spent is negative (most banks)",
    "spend_positive": "Money spent is positive (most credit cards)",
    "debit_credit": "Separate columns for money out and money in",
}


# ---------------------------------------------------------------- reading

def read_csv(data: bytes) -> tuple[list[str], list[list[str]]]:
    """Header and rows. Handles a BOM, ; or tab delimiters, quoted fields; skips blank and # rows."""
    if len(data) > MAX_BYTES:
        raise FormError("Files can be at most 2 MB. Split it into smaller files.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    if "\x00" in text:
        raise FormError("That doesn't look like a CSV file. Save or export it as CSV and try again.")
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    lines = [r for r in csv.reader(io.StringIO(text), dialect)]
    lines = [[c.strip() for c in r] for r in lines if any(c.strip() for c in r)]
    if not lines:
        raise FormError("The file is empty.")
    header, rows = lines[0], [r for r in lines[1:] if not r[0].startswith("#")]
    if len(rows) > MAX_ROWS:
        raise FormError(f"Files can have at most {MAX_ROWS:,} rows. Split it into smaller files.")
    if not rows:
        raise FormError("The file has a header row but no entries.")
    return header, rows


# ---------------------------------------------------------------- bank statements (OFX / QFX)

# A statement becomes the same header-and-rows shape as a CSV, so it goes through the same review.
OFX_HEADER = ["Date", "Description", "Amount", "Notes", "Bank ID"]
OFX_SETTINGS = {"mapping": {"date": 0, "description": 1, "amount": 2, "notes": 3, "ref": 4},
                "date_fmt": "ymd", "amount_mode": "spend_negative", "auto": "bank"}
_TXN = re.compile(r"<STMTTRN>(.*?)(?:</STMTTRN>|(?=<STMTTRN>)|</BANKTRANLIST>)", re.S | re.I)
_ACCT = re.compile(r"<ACCTID>\s*([^<\r\n]+)", re.I)


def is_ofx(data: bytes) -> bool:
    head = data[:4096].lstrip(b"\xef\xbb\xbf \t\r\n").upper()
    return head.startswith(b"OFXHEADER") or (head.startswith(b"<?XML") and b"OFX" in head) \
        or head.startswith(b"<OFX>")


def _tag(block: str, name: str) -> str:
    """A value in either style: <NAME>value</NAME> (XML) or <NAME>value (SGML, no closing tag)."""
    m = re.search(rf"<{name}>([^<]*)", block, re.I)
    return html.unescape(" ".join(m.group(1).split())) if m else ""


def read_ofx(data: bytes) -> tuple[list[str], list[list[str]]]:
    """Transactions from a bank or card statement file. Amounts keep the bank's sign
    (negative is money out). Bank ID is the account and the bank's own transaction ID."""
    if len(data) > MAX_BYTES:
        raise FormError("Files can be at most 2 MB. Split it into smaller files.")
    text = data.decode("utf-8", errors="replace") if b"UTF-8" in data[:400].upper() \
        else data.decode("cp1252", errors="replace")
    acct = _ACCT.search(text)
    acct_id = acct.group(1).strip()[-12:] if acct else ""
    rows = []
    for m in _TXN.finditer(text):
        if len(rows) >= MAX_ROWS:
            raise FormError(f"Files can have at most {MAX_ROWS:,} rows. Download a shorter date range.")
        b = m.group(1)
        posted = re.sub(r"\D", "", _tag(b, "DTPOSTED"))[:8]
        date = f"{posted[:4]}-{posted[4:6]}-{posted[6:8]}" if len(posted) == 8 else ""
        amount = _tag(b, "TRNAMT").replace(",", "")
        name, memo = _tag(b, "NAME"), _tag(b, "MEMO")
        desc = name or memo or _tag(b, "PAYEE") or _tag(b, "TRNTYPE").title()
        notes = memo if name and memo and memo != name else ""
        fitid = _tag(b, "FITID")[:60]
        rows.append([date, desc, amount, notes, f"{acct_id}:{fitid}" if fitid else ""])
    if not rows:
        raise FormError("That statement file has no transactions. Download a date range with some activity.")
    return OFX_HEADER, rows


def read_file(data: bytes) -> tuple[list[str], list[list[str]]]:
    """A bank statement (OFX/QFX) or a CSV."""
    return read_ofx(data) if is_ofx(data) else read_csv(data)


def _norm(h: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9()]+", " ", h.lower()).split())


def signature(header: list[str]) -> str:
    """Identifies a bank's export layout, so its column matching can be remembered."""
    return "|".join(_norm(h) for h in header)


def auto_mapping(target: Target, header: list[str]) -> dict[str, int] | None:
    """Column positions when the file uses the template's headers (any order, any case)."""
    pos = {_norm(h): i for i, h in enumerate(header)}
    mapping = {}
    for f in target.fields:
        i = pos.get(_norm(f.label))
        if i is None:
            if f.required or f.key == "amount":
                return None
            continue
        mapping[f.key] = i
    return mapping


def guess_mapping(target: Target, header: list[str]) -> dict[str, int]:
    """Best guess for a bank export, as a starting point for the matching page."""
    pos = {_norm(h): i for i, h in enumerate(header)}
    out: dict[str, int] = {}
    for f in MAP_FIELDS[target.key]:
        for name in (f.label, *f.aliases):
            i = pos.get(_norm(name))
            if i is not None and i not in out.values():
                out[f.key] = i
                break
    return out


# ---------------------------------------------------------------- values

def parse_date(s: str, fmt: str = "mdy") -> dt.date:
    s = (s or "").strip().lstrip("#")
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[T ].*)?", s)
    try:
        if m:
            y, mo, d = (int(x) for x in m.groups())
        else:
            m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})(?: .*)?", s)
            if not m:
                raise ValueError
            a, b, y = (int(x) for x in m.groups())
            if y < 100:
                y += 2000 if y < 70 else 1900
            mo, d = (b, a) if fmt == "dmy" else (a, b)
        out = dt.date(y, mo, d)
    except ValueError as exc:
        raise ValueError(f"“{s}” isn't a date") from exc
    if not 1970 <= out.year <= 2200:
        raise ValueError(f"“{s}” is out of range")
    return out


def parse_amount(s: str) -> Decimal:
    raw = (s or "").strip()
    if not raw:
        raise ValueError("no amount")
    neg = False
    t = raw.replace("$", "").replace(",", "").replace(" ", "").replace("USD", "")
    if t.startswith("(") and t.endswith(")"):
        neg, t = True, t[1:-1]
    if t.upper().endswith("CR"):
        neg, t = not neg, t[:-2]
    elif t.upper().endswith("DR"):
        t = t[:-2]
    if t.startswith("-"):
        neg, t = not neg, t[1:]
    elif t.startswith("+"):
        t = t[1:]
    try:
        v = Decimal(t)
    except InvalidOperation as exc:
        raise ValueError(f"“{raw}” isn't an amount") from exc
    if not v.is_finite() or v > Decimal("1000000000"):
        raise ValueError(f"“{raw}” is out of range")
    return (-v if neg else v).quantize(Decimal("0.01"))


_LINE_LOOKUP: dict[str, str] = {}
for _ln in tax.LINES:
    for _k in (_ln.key, _ln.number, _ln.name, _ln.label):
        _LINE_LOOKUP[_norm(_k)] = _ln.key


def parse_line(s: str) -> str | None:
    s = _norm(s or "")
    if not s:
        return None
    if s.startswith("line "):
        s = s[5:]
    if s in _LINE_LOOKUP:
        return _LINE_LOOKUP[s]
    raise ValueError(f"“{s}” isn't a Schedule C line")


_KINDS = {"income": "income", "sale": "income", "sales": "income", "deposit": "income", "expense": "expense",
          "expenses": "expense", "purchase": "expense", "owner draw": "draw", "draw": "draw"}


# ---------------------------------------------------------------- rows

@dataclass
class Row:
    n: int                                  # line in the file (header is 1)
    values: dict = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    duplicate: bool = False
    note: str = ""                          # why a row starts unticked
    keep: bool = True


def _cell(r: list[str], i: int | None) -> str:
    return r[i].strip() if i is not None and i < len(r) else ""


def apply_mapping(target: Target, rows: list[list[str]], mapping: dict[str, int], date_fmt: str = "mdy",
                  amount_mode: str = "template") -> list[Row]:
    """Turn file rows into clean values. amount_mode: template (as written), spend_negative,
    spend_positive or debit_credit (bank exports)."""
    out: list[Row] = []
    for n, r in enumerate(rows, start=2):
        row = Row(n)
        v = row.values

        def get(key: str, r: list[str] = r) -> str:
            return _cell(r, mapping.get(key))

        v["description"] = get("description")[:120]
        if not v["description"]:
            row.errors.append("no description")
        try:
            v["date"] = parse_date(get("date"), date_fmt)
        except ValueError as exc:
            row.errors.append(str(exc))
        # Signed amount where positive means "money moved the usual way for this target"
        # (spent for expenses, received for income) and negative the other way.
        money_in = None
        try:
            if amount_mode == "debit_credit":
                d, c = get("debit"), get("credit")
                if d:
                    amount, money_in = abs(parse_amount(d)), False
                elif c:
                    amount, money_in = abs(parse_amount(c)), True
                else:
                    raise ValueError("no amount")
            else:
                amount = parse_amount(get("amount"))
                if amount_mode == "spend_negative":
                    money_in, amount = amount > 0, abs(amount)
                elif amount_mode == "spend_positive":
                    money_in, amount = amount < 0, abs(amount)
            v["amount"] = amount
        except ValueError as exc:
            row.errors.append(str(exc))
            v["amount"] = None
        v["notes"] = get("notes")[:1000] or None
        v["ref"] = get("ref")[:80]

        if target.key == "expenses":
            v["category"] = get("category")
            v["tags"] = get("tags")
            try:
                v["tax_line"] = parse_line(get("tax_line"))
            except ValueError as exc:
                row.errors.append(str(exc))
                v["tax_line"] = None
            if money_in is True and v["amount"] is not None:
                v["amount"] = -v["amount"]          # money back: a refund
                row.keep, row.note = False, "Money in. Keep it only if it's a refund."
        elif target.key == "income":
            if money_in is False:
                row.keep, row.note = False, "Money out, not income."
        else:
            kind_raw = _norm(get("kind"))
            if kind_raw:
                kind = _KINDS.get(kind_raw)
                if kind is None:
                    row.errors.append(f"“{get('kind')}” isn't Income, Expense or Owner draw")
                    kind = "expense"
            elif money_in is not None:
                kind = "income" if money_in else "expense"
            else:
                kind = "income"
                row.errors.append("no Type (Income, Expense or Owner draw)")
            v["kind"] = kind
            v["party"] = get("party")[:80] or None
            try:
                v["tax_line"] = parse_line(get("tax_line")) if kind == "expense" else None
            except ValueError as exc:
                row.errors.append(str(exc))
                v["tax_line"] = None
            status = _norm(get("status"))
            v["status"] = ("pending" if status in ("waiting", "pending", "unpaid", "open", "due") else "paid") \
                if kind == "income" else None
            v["paid_on"] = None
            if kind == "income" and v["status"] == "paid" and get("paid_on"):
                try:
                    v["paid_on"] = parse_date(get("paid_on"), date_fmt)
                except ValueError as exc:
                    row.errors.append(str(exc))
            if kind == "expense" and not v["tax_line"] and not any("Schedule C" in e for e in row.errors):
                row.note = "Choose a Schedule C line."
        out.append(row)
    return out


def dup_key(date: dt.date | None, amount, description: str) -> tuple:
    words = re.sub(r"[^a-z0-9]+", " ", (description or "").lower()).split()
    return (date, Decimal(amount).quantize(Decimal("0.01")) if amount is not None else None, " ".join(words[:4]))


def mark_duplicates(rows: list[Row], existing: set[tuple], known_refs: set[str] = frozenset()) -> None:
    """Untick rows already saved, already imported from the bank, or repeated in the same file."""
    seen: set[tuple] = set()
    seen_refs: set[str] = set()
    for row in rows:
        ref = row.values.get("ref")
        if ref and ref in known_refs:
            row.duplicate, row.keep, row.note = True, False, "Already imported from your bank."
            continue
        if ref and ref in seen_refs:
            row.duplicate, row.keep, row.note = True, False, "Same as an earlier row in this file."
            continue
        if ref:
            seen_refs.add(ref)
        if row.values.get("amount") is None or "date" not in row.values:
            continue
        key = dup_key(row.values["date"], row.values["amount"], row.values["description"])
        if key in existing:
            row.duplicate, row.keep, row.note = True, False, "Looks like it's already saved."
        elif key in seen:
            row.duplicate, row.keep, row.note = True, False, "Same as an earlier row in this file."
        seen.add(key)


MATCH_DAYS = 3


def match_entered(rows: list[Row], entered: list[tuple[dt.date, Decimal, str]]) -> None:
    """Untick bank rows that are probably something already typed in by hand: same amount,
    posted within a few days (banks post a day or more after the purchase). Each saved entry
    matches at most one row."""
    pool = sorted(entered, key=lambda e: e[0])
    used: set[int] = set()
    for row in rows:
        v = row.values
        if row.duplicate or not row.keep or v.get("amount") is None or not v.get("date"):
            continue
        amount = Decimal(v["amount"]).quantize(Decimal("0.01"))
        best = None
        for i, (d, a, desc) in enumerate(pool):
            if i in used or Decimal(a).quantize(Decimal("0.01")) != amount:
                continue
            gap = abs((d - v["date"]).days)
            if gap <= MATCH_DAYS and (best is None or gap < best[0]):
                best = (gap, i, d, desc)
        if best:
            used.add(best[1])
            row.keep, row.note = False, f"Might already be entered as “{best[3]}” on {best[2]:%b} {best[2].day}."


def template_csv(target: Target) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(target.template_header)
    w.writerows(target.examples)
    return ("\ufeff" + buf.getvalue()).encode()
