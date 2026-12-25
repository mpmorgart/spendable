# Summary page: all savings goals, and charts you can click into

**Why:** the Summary page should show progress on every savings goal, and the two circle
charts should answer "what's in this?" without leaving the page.

## What the owner sees
- **Savings goals card** shows every active goal: nearest target date first, reached goals
  last. Past 6 goals, the rest sit behind a "Show all N goals" button that opens in place.
- **Where your paycheck goes:** clicking a slice or its legend line opens the pop-up panel
  (slides up on iPhone) for this pay period:
  - Bills: each bill, due date, amount, paid or not.
  - Debt payments: each debt, payment, remaining balance.
  - Spending: each spending category, budgeted / spent / left.
  - Savings: each savings category and the goal it feeds.
  - Unallocated: what's not assigned, with a link to Budget.
  Each panel has a small circle chart of its parts and a list.
- **Spending by category:** clicking a category opens its expenses this pay period,
  newest first, with "$X of $Y used, $Z left" at the top. Uncategorized and "Other" work too.
- Panel closes with ✕, Escape or tapping outside; slices and legend lines work by keyboard.

## Approaches
- Pop-up panel on the Summary page (chosen): stays on the page, scoped to this pay period.
- Going to existing pages: less to build, but those show everything, not this pay period.

## Builder's calls
- New read-only routes `/breakdown/{part}` and `/breakdown/category/{id|none|other}`,
  rendered as `.sheet-content` so the existing panel loads them; they work as full pages too.
- Legend lines become links (`data-sheet`); a click on a slice follows its legend link.
- No database changes.
