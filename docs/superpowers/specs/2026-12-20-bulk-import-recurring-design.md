# Bulk entry, CSV import with templates, other income, recurring business entries

## Why
Entering records one at a time is slow, and the owner wants to backfill history
(personal and business) from bank/card exports or spreadsheets. Business income and
expenses that repeat (retainers, software, rent) should record themselves.

## Goals
1. **Quick-entry grid** ("Add several"): 10 blank rows (add more), on personal Expenses,
   personal Other income, and each business's Income and Expenses. Blank rows are
   skipped; any row error highlights that row and nothing is saved.
2. **CSV import with templates**, for backtracking history:
   - Targets: personal expenses, personal other income, one business (income,
     expenses and draws in one file, a Type column says which).
   - **Template download** per target: the exact header row plus example rows. Rows
     whose first cell starts with `#` are skipped, so examples are harmless.
   - A file using the template's headers goes straight to review. Any other CSV
     (bank or card export) gets a one-time column-matching step; the matching is
     remembered per header layout.
   - Date formats auto-detected (YYYY-MM-DD, MM/DD/YYYY, M/D/YY, DD/MM/YYYY when
     chosen). Amounts: one signed column or separate debit/credit columns, `$`, `,`
     and `(12.00)` handled.
   - **Review** page (same row editor as the grid): every row editable, tick to
     keep; possible duplicates (same date + amount + description already saved, or
     repeated in the file) start unticked and are labelled.
   - Limits: 2 MB, 2,000 rows. The uploaded file is kept encrypted in the database
     only until it's imported or for 24 hours, then deleted.
3. **Other income (personal)**: one-off money in (refund, side cash, gift). Adds to
   the pay period it falls in, so it raises Available to Spend. CRUD page plus bulk
   and import.
4. **Recurring business entries**: per business, income or expense with amount,
   description, client/vendor, Schedule C line (expenses), schedule (weekly … yearly),
   start date, optional end date. Income can post as Paid or Waiting.
   - Entries are posted automatically for every due date up to today (on page load
     and by the scheduler), marked "auto". A start date in the past backfills.
   - Overview lists the next 30 days. Skip one upcoming date; pause; edit; delete
     (posted entries stay).

## Non-goals
Bank connections, OFX/QFX, personal recurring other income (paychecks cover that),
importing bills/debts/paychecks.

## Approaches considered
- Grid and import review as **one shared row editor** (picked) vs. two separate UIs:
  one editor means one validation path and consistent behaviour.
- Upload kept **server-side encrypted draft** (picked) vs. round-tripping the file in
  hidden form fields (bloats pages, leaks raw data into HTML) vs. client-side parsing
  (duplicates validation logic in JS).
- Recurring entries **auto-post** (picked, as proposed) vs. remind-and-confirm.

## Security
Same rules as the rest: encrypted columns, ownership re-checked on every id,
CSRF on every POST, audit events for imports and recurring changes, CSV parsed as
text only (no formulas evaluated), size and row caps.
