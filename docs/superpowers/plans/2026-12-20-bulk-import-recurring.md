# Bulk Entry, CSV Import, Other Income and Recurring Business Entries — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a quick-entry grid, CSV import with downloadable templates (personal and business), one-off personal income, and auto-posting recurring business entries.

**Architecture:** A pure `app/importer.py` parses CSV text into normalized rows (template detection, column mapping, date/amount parsing, duplicate marking). One router `app/routers/bulk.py` serves templates, uploads (stored as an encrypted `ImportDraft`), mapping, and a shared row editor used by both the grid and import review. `OtherIncome` joins the personal budget as extra period income. `BusinessRecurring` + `app/recurring.py` post due entries on page load and from the scheduler.

**Tech Stack:** FastAPI, SQLAlchemy 2, Jinja2, Alembic, pytest, stdlib `csv`.

**Spec:** `docs/superpowers/specs/2026-12-20-bulk-import-recurring-design.md`

## Global Constraints
- Every user-supplied column uses an `Encrypted*` type; ownership re-checked for every id; CSRF on every POST; strict CSP (no inline styles/scripts).
- Upload limit 2 MB, 2,000 rows; drafts deleted after import or after 24 hours.
- Template rows whose first cell starts with `#` are skipped.
- Grid: 10 blank rows; blank rows skipped; any row error → nothing saved, row highlighted.
- Duplicates (same date + amount + normalized description already saved, or repeated in the file) start unticked.
- Recurring frequencies = `budget.BILL_FREQUENCIES`; entries posted for due dates ≤ today; posted entries carry `recurring_id`.

## Review Focus
- Bank CSV with a UTF-8 BOM, `;` delimiter or trailing blank lines → parses normally (test in Task 1).
- Amounts like `(12.50)`, `-$1,234.56`, `12.50 CR`/debit+credit columns → correct sign (Task 1).
- Ambiguous date `03/04/2026` → follows the chosen format, default MM/DD/YYYY (Task 1).
- Recurring with a start date years back → backfills once, never duplicates on repeated page loads (Task 4).
- Another user's draft id or recurring id → 404 (Tasks 3, 4).

---

### Task 1: CSV parsing core (`app/importer.py`)
**Files:** Create `app/importer.py`; Test `tests/test_importer.py`
**Produces:**
- `TARGETS: dict[str, Target]` keys `expenses`, `income`, `business`; `Target.fields: list[FieldSpec]` (key, label, required), `Target.template_header: list[str]`, `Target.examples: list[list[str]]`.
- `read_csv(data: bytes) -> tuple[list[str], list[list[str]]]` (BOM, delimiter sniff, skip `#` and blank rows; raises `FormError` over limits).
- `parse_date(s: str, fmt: str) -> date`, `DATE_FORMATS` (`ymd`, `mdy`, `dmy`); `parse_amount(s: str) -> Decimal`.
- `auto_mapping(target, header) -> dict[str, int] | None` (case-insensitive template header match).
- `apply_mapping(target, header, rows, mapping, date_fmt, amount_mode) -> list[Row]`; `Row` has `values: dict`, `error: str | None`, `duplicate: bool`.
- `mark_duplicates(rows, existing: set[tuple[date, Decimal, str]])`.
- `template_csv(target) -> bytes`.
- [ ] Tests: BOM + `;` file; `(12.50)`→-12.50, `-$1,234.56`, debit/credit; `03/04/2026` mdy vs dmy; template round-trip auto-maps; duplicate in file and vs existing.
- [ ] Implement; run `pytest tests/test_importer.py`; commit.

### Task 2: Other income (personal)
**Files:** Modify `app/models.py` (`OtherIncome`: owner_id, date, amount, description, notes), migration `0009`, `app/budget.py` (`LedgerData.other_income`, period income `LineItem(kind="other", done=True)`), `app/routers/finance.py` (SPEC `income` at `/income`), dashboard checklist skips `kind == "other"`; nav link.
- [ ] Test: other income dated inside a period raises `income_total` and `available_to_spend`; outside does not; CRUD page works.
- [ ] Implement; run tests; commit.

### Task 3: Bulk router — templates, upload, mapping, shared row editor
**Files:** Create `app/routers/bulk.py`, templates `bulk/import.html`, `bulk/map.html`, `bulk/rows.html`; model `ImportDraft` (user_id, target, business_id, data blob, created_at) + `ImportProfile` (user_id, signature_bidx, mapping) in `0009`.
**Routes:** `GET /import/{target}` (target `expenses|income`, or `/business/{id}/import-csv`), `GET …/template.csv`, `POST …/upload`, `GET/POST /import/drafts/{id}/map`, `GET/POST /import/drafts/{id}/review`, `GET/POST /bulk/{target}` (grid, also `/business/{id}/bulk?kind=`).
- [ ] Tests: template download headers; template upload → review with rows; bank CSV → map → review; commit creates rows, skips unticked; row error saves nothing; other user's draft 404; viewer of business 403.
- [ ] Implement; scheduler purges drafts > 24 h; run tests; commit.

### Task 4: Recurring business entries
**Files:** Model `BusinessRecurring` + `BusinessEntry.recurring_id` in `0009`; `app/recurring.py` `post_due(db, business_id, today) -> int`, `upcoming(items, today, days=30)`; routes in `app/routers/business.py` (`/business/{id}/recurring` list/new/edit/delete/skip); overview "Coming up" card; scheduler daily job.
- [ ] Tests: start 3 months ago monthly → 3 entries; calling twice → still 3; end date respected; skipped date not posted; income default status pending honoured.
- [ ] Implement; run tests; commit.

### Task 5: Wiring, docs, visual check
- [ ] Buttons ("Add several", "Import CSV") on Expenses, Other income, business Income/Expenses; README; SW cache bump; full pytest + ruff; browser screenshots light/dark.
