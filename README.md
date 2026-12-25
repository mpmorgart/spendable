<p align="center"><img src="docs/brand/spendable-icon.svg" alt="" width="96"></p>

# Spendable

**How much can I safely spend right now?** Spendable answers that every day.

A self-hosted personal finance tracker you run with Docker on your own server.
Enter your paychecks, bills and debts. It splits each paycheck into a budget,
tracks spending, and emails you a daily recap that includes how much you can
still spend.

![Dashboard](docs/screenshots/dashboard.png)

<p>
  <img src="docs/screenshots/plan-dark.png" alt="Paycheck plan in dark mode" width="62%">
  <img src="docs/screenshots/phone.png" alt="Dashboard on a phone" width="22%">
</p>

## Features

**Budgeting**
- **Paychecks**: weekly, every 2 weeks, twice a month, monthly or one-time. Pay periods are built from these dates.
- **Bills**: weekly to yearly, or one-time, with autopay flag and category. Each bill is charged to the pay period it falls in.
- **Debts**: balance, APR, minimum and extra payment. Shows the payoff date per debt, and compares avalanche and snowball payoff strategies.
- **Budget categories (envelopes)**: a fixed amount per paycheck, an amount per month (each pay period gets its share by days, so a two-week period gets about 46%), or a percentage of income, marked as *spending* or *savings*.
- **Expenses**: log spending against categories. Negative amounts are refunds. Add tags, notes and receipt photos (JPEG, PNG, HEIC, WebP or PDF, stored encrypted). Split one purchase across up to four categories. Search by description, notes, tags or amount.
- **Scan a receipt**: on a new expense (personal or business), tap **Scan a receipt** and take a photo. Spendable reads the amount, date and store on your own server (Tesseract, no outside service), fills them in for you to check, and keeps the photo as the receipt.
- **Quick add**: long-press the app icon for **Add expense** or **Add business expense** (Android, and Chrome or Edge on a computer). On iPhone, the Account page shows how to make the same buttons with Apple's Shortcuts app, Siri or the Action button.
- **Variable paychecks and paid tracking**: mark bills and debt payments as paid, and log what a variable paycheck actually came to. Unpaid bills from earlier periods are flagged.
- **Rollover envelopes**: leftover money in a category carries into the next pay period, or is swept into a linked savings goal.
- **Available to spend** = this period's income − bills − debt payments − savings − what you've already spent, plus a per-day allowance.
- **Paycheck plan**: the next 3 to 26 pay periods, with shortfalls highlighted before they happen.
- **Savings goals**: target amount and date, a progress ring, and a forecast of when you'll get there. Add or take out money at any time. The Summary page shows every active goal, nearest target date first.
- **Debt what-if**: a slider shows how much sooner you'd be debt-free, and how much interest you'd save, by paying extra each month.
- **Subscriptions**: mark bills as subscriptions to see what they cost per month and per year.
- **Trends**: spending by month over the last year, category changes against your usual month, and plain-English insights.
- **Other income**: one-off money in, like a tax refund or side cash. It's added to the pay period it lands in and raises Available to spend.
- **Net worth**: list what you own and owe (cash, investments, property, loans, cards). A history chart is recorded automatically.

**Businesses**
- Add as many businesses as you like. Each keeps its own books, separate from your personal budget and from each other.
- Record **income** (paid, or waiting to be paid), **expenses** by Schedule C line, and **owner draws**, with receipts or attachments.
- Each business has an overview: profit this month and year to date, invoices waiting to be paid, 12 months of income and expenses, where the money went and top clients.
- **Custom branding:** a name, a logo and a brand color per business. The color themes that business's pages; button text switches between white and dark to stay readable, and status and chart colors never change.
- **Per-business access:** share a business with another user to view or edit. Sharing your personal finances never includes your businesses.
- One **Schedule C per business**, with gross receipts (line 1), expenses (line 28) and net profit (line 31). Print each one, or all of them at once, and download totals, every entry (CSV) and receipts (ZIP).
- Business expenses already tagged in your personal expenses can be moved into a business, receipts included.
- **Recurring income and expenses** (a retainer, rent, software): each one is added to the books on its date and marked *Auto*. Income can be added as paid or as waiting. Skip one date, pause, edit or delete at any time. A first date in the past fills in every date since then. The overview shows what's coming up in the next 30 days.

**Adding many at once**
- **Add several**: a quick-entry grid on Expenses, Other income, and each business's Income and Expenses. Empty rows are skipped. If any row has a problem, it's highlighted and nothing is saved until it's fixed.
- **Import CSV**, for filling in history. Download a template for each page, or upload a bank or card export as it is:
  - Match its columns once (one signed amount column, or separate money-out and money-in columns; US, day-first or ISO dates). Spendable remembers each bank's layout.
  - Review every row before saving. You can edit any field, and each row has a tick box. Rows that look already saved, money moving the wrong way, and unreadable lines (like a "Total" row) start unticked.
  - Paychecks in an expense import: each row has a *Save as* choice (Expense, one of your paychecks, or Other income). Deposits that look like pay (payroll words, or close to a paycheck's amount) within 5 days of one of its paydays are set to that paycheck. Saving marks that payday received with the amount the bank shows, the same as tapping Received on the Plan page. A payday already marked received starts unticked.
  - Files are up to 2 MB and 2,000 rows. Uploads are stored encrypted and deleted once imported, or after a day.

**Business expenses on personal records and taxes (sole proprietor / single-member LLC)**
- Tag any expense or bill with its **Schedule C** line: advertising, car, office, supplies, meals, utilities, cost of goods sold and more.
- The **Taxes** page shows the deductible total for line 28 and totals by line. Business bill payments are included, meals are counted at 50%, and business expenses of $75 or more without a receipt are flagged.
- Downloads:
  - a printable summary, which you can save as PDF;
  - Schedule C totals (CSV);
  - every business item (CSV);
  - a ZIP of that year's business receipts, named by date and amount;
  - all expenses for the year (CSV).
- This is a bookkeeping aid, not tax advice.

**Interface**
- Clean macOS/iOS style: sidebar on desktop, tab bar on phones, add and edit forms open as sheets, automatic light and dark mode.
- Interactive donut charts for where each paycheck goes, spending by category, bills, debts and the budget; activity rings per envelope; stacked bars across upcoming pay periods. Hover for a slice's amount. On the Summary page, click a slice or its legend line to open what's inside it for this pay period: each bill, debt, category or savings envelope, or one category's expenses with how much of its budget is used.
- **Live updates**: when anyone with access changes a ledger (another browser, a partner on a shared ledger), open pages update in place within about two seconds, without reloading.
- **Made for iPhone**: in Safari, tap Share → **Add to Home Screen**. It opens full screen with its own icon, like a native app: bottom tab bar, large titles, sheets you can swipe down to close, and it catches up on changes as soon as you switch back to it. It works on Android and desktop browsers too.
- **Works offline**: pages you've opened are kept on the device, so you can check your budget with no signal. Expenses you add while offline are stored on the device and sent when you're back online; a badge shows how many are waiting.
- **Push notifications**: optional alerts on your phone or computer when spending gets ahead of pace, an envelope goes over budget, or a bill is due or overdue. Each alert is sent once, between 8 AM and 9 PM your time.
- Works without JavaScript as well: every page and form is plain HTML first.

**Email**
- Each user opts in and picks the hour and time zone.
- **Daily recap**: available to spend, the daily allowance, a period summary, envelope balances, bills due in the next 7 days, and a *Heads up* section for anything that needs attention.
- **Weekly summary** (Mondays) and **monthly review** (the 1st): what you spent and where, compared with the period before, plus upcoming bills.
- **Alert emails**: on days without a recap, an email is sent only if something needs attention.
- Sent through your own SMTP server (STARTTLS, implicit TLS, or plain).

**Users and access control**
- Role-based permissions (13 permissions), with built-in roles: **Administrator**, **User Manager**, **Member**, **Read Only**. Administrators can create custom roles.
- **Ledger sharing**: a user can give another user *view only* or *can edit* access to their finances, for a partner or accountant.
- Admins can create, edit, disable, unlock or delete users, reset passwords, 2FA and passkeys, and sign users out of every session.
- Escalation guards:
  - You can only manage users whose permissions are a subset of yours.
  - You can only assign roles and grant permissions you already hold.
  - The last Administrator can't be removed.
- Audit log of logins, failures, lockouts, admin actions and data changes.

## Security design

| Area | What it does |
|---|---|
| **Data at rest** | Every user-entered value is encrypted with **AES-256-GCM** before it reaches PostgreSQL. This covers names, emails, amounts, dates, notes, TOTP secrets, IPs and audit details. The column name is bound as authenticated data, so ciphertext can't be moved between columns. Only IDs, foreign keys, timestamps and one-way hashes are stored in the clear. |
| **Keys** | One master key (`FT_ENCRYPTION_KEY`) lives only in your `.env`, never in the database. Sub-keys for encryption and lookup are derived with HKDF. Key rotation is supported. |
| **Lookups** | Emails are found through an HMAC-SHA256 "blind index", so the database never sees a plaintext email. |
| **Passwords** | Argon2id (64 MiB, t=3). Strength policy enforced. Login timing is the same whether or not the account exists. |
| **2FA** | TOTP (any authenticator app) with replay protection. Can be required for everyone. |
| **Passkeys (Face ID)** | Sign in with Face ID, Touch ID or a security key (WebAuthn). A passkey counts as both factors, so it replaces the password and 2FA code; it can't be phished. Adding one needs your password. User verification is always required. Challenges are single use, stored only as a hash, and expire in 5 minutes. Spendable stores only the public key (encrypted). Admins can remove a user's passkeys. |
| **Brute force** | Per-account lockout (5 failures → 15 min) plus per-IP rate limiting. |
| **Sessions** | Random 256-bit tokens, stored only as SHA-256 hashes. 30-minute idle timeout and 12-hour maximum. Users can see and revoke their sessions. Changing a password, resetting it, or changing a role signs out other sessions. |
| **Web** | CSRF tokens on every form. `HttpOnly`, `Secure`, `SameSite=Strict` cookies. Strict Content-Security-Policy with no inline or third-party scripts. HSTS, `X-Frame-Options: DENY`, `no-store` caching. |
| **Receipts and exports** | Receipt files are checked by their content (not the file name), capped at 10 MB, encrypted like everything else, and served with a sandboxing CSP. Exports are downloads only. They are never cached, every download is written to the audit log, and CSV cells are protected against spreadsheet formula injection. |
| **Offline and push** | The service worker never caches sign-in, account, admin, receipt or export pages. Signing out wipes the device's cache and offline queue (`Clear-Site-Data`) and removes that device's push subscription. Push endpoints are only accepted from the browser vendors' push services, and redirects are not followed, so a subscription can't make the server call internal addresses. Payloads are end-to-end encrypted (RFC 8291). |
| **Data isolation** | Every query is scoped to the owner of the ledger, and IDs from forms are re-checked against that owner. |
| **Container** | Runs as a non-root user on a read-only filesystem with all Linux capabilities dropped and `no-new-privileges`. PostgreSQL sits on an internal network with no outside route. The app binds to localhost by default. |

> **Back up `FT_ENCRYPTION_KEY`.** Without it the database is unreadable, which is the point, but it also means a lost key is lost data.

## Deploy on your server

Requirements: Docker with the Compose plugin, and a domain with HTTPS (a reverse proxy such as Caddy, Traefik or nginx).

```bash
git clone https://github.com/<you>/spendable.git
cd spendable
cp .env.example .env
```

Generate the two secrets and put them in `.env`:

```bash
docker run --rm python:3.12-slim python -c "import os,base64;print('FT_ENCRYPTION_KEY='+base64.b64encode(os.urandom(32)).decode())"
```

```bash
openssl rand -hex 32   # use as POSTGRES_PASSWORD
```

Fill in `FT_BASE_URL` and the `FT_SMTP_*` settings, then start everything:

```bash
docker compose up -d --build
```

### First-run setup

On first start the app prints a one-time setup token:

```bash
docker compose logs app | grep -A2 "setup token"
```

Open `https://your-domain/setup` and enter the token to create the Administrator account. The token stops working once the admin exists. After that:

1. Turn on two-factor authentication under **Account**.
1. On your iPhone, open Spendable in Safari, tap Share, then **Add to Home Screen**. Then add **Face ID** under **Account** to sign in with a look. Passkeys only work at the HTTPS address in `FT_BASE_URL` (for example `https://spendable.example.com`), not through a local IP address.
2. Add other people under **Users**. Each gets a temporary password that must be changed at first sign-in.
3. Each person adds their paychecks, bills, debts and categories, and turns on the daily email under **Account**.

### Reverse proxy (HTTPS)

The app listens on `127.0.0.1:8000`. Example with Caddy, which handles certificates automatically:

```
finance.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

Live updates use Server-Sent Events on `/api/events`. Caddy and Traefik pass them through as-is. With nginx, turn off buffering for that path (the app also sends `X-Accel-Buffering: no`):

```
location /api/events {
    proxy_pass http://127.0.0.1:8000;
    proxy_buffering off;
    proxy_read_timeout 1h;
}
```

Each open tab holds one connection, so keep `FT_WORKERS` at 2 or more.

Behind a proxy, set `FT_TRUST_PROXY_HEADERS=true` and `FT_UVICORN_EXTRA=--proxy-headers --forwarded-allow-ips=*` in `.env`, so rate limiting and audit logs see real client IPs. If your proxy runs in Docker on another network, change `FT_BIND` and restrict `--forwarded-allow-ips` to the proxy's address.

### Email

Set these in `.env`, then use **System → Send a test email** (or **Account → Send me today's recap now**):

| Variable | Example |
|---|---|
| `FT_SMTP_HOST` | `mail.example.com` |
| `FT_SMTP_PORT` | `587` (STARTTLS) or `465` (SSL) |
| `FT_SMTP_SECURITY` | `starttls`, `ssl` or `none` |
| `FT_SMTP_USERNAME` / `FT_SMTP_PASSWORD` | your SMTP login |
| `FT_SMTP_FROM` | `Spendable <budget@example.com>` |

The `scheduler` container checks every 5 minutes. It sends each opted-in user's emails (daily, weekly, monthly or alerts) once their chosen hour arrives in their time zone. Each kind is marked as sent only after a successful send, so restarts and SMTP outages never skip or duplicate one.

### Push notifications

Nothing to configure. The server's VAPID key is created on first use and stored encrypted in the database. Each person turns on notifications per device under **Account → Notifications**.

- Push needs HTTPS (see *Reverse proxy*), except on `localhost`.
- On iPhone and iPad (iOS 16.4 or later), first add the app to the Home Screen and open it from there.
- The server must be able to reach the browser push services over HTTPS: `fcm.googleapis.com`, `*.push.services.mozilla.com`, `web.push.apple.com` and `*.notify.windows.com`.

<img src="docs/screenshots/email.png" alt="Daily recap email on a phone" width="320">

## Operations

**Backups**: back up the database *and* keep your `.env` (with the key) somewhere safe and separate:

```bash
docker compose exec -T db pg_dump -U spendable spendable | gzip > backup-$(date +%F).sql.gz
```

**Updates**:

```bash
git pull && docker compose up -d --build
```

Database changes are applied automatically when the app starts (Alembic migrations in `app/migrations`). If both containers start at once, one migrates while the other waits. Back up before updating.

**Admin commands** (run inside the app container):

```bash
docker compose exec app python -m app.cli unlock user@example.com      # clear a lockout
docker compose exec app python -m app.cli reset-2fa user@example.com   # lost authenticator
docker compose exec app python -m app.cli send-test you@example.com    # SMTP check
```

**Rotating the encryption key**:

1. Set the current key as `FT_OLD_ENCRYPTION_KEYS` and a newly generated key as `FT_ENCRYPTION_KEY`.
2. Run `docker compose up -d`, then `docker compose exec app python -m app.cli rotate-key`.
3. Remove `FT_OLD_ENCRYPTION_KEYS` and run `docker compose up -d` again.

### Using the prebuilt image

On every push to `main`, GitHub Actions runs the tests and publishes an image to `ghcr.io/<you>/spendable`. To use it instead of building on the server, set in `.env`:

```
FT_IMAGE=ghcr.io/<you>/spendable:latest
```

then run `docker compose pull && docker compose up -d`. If the repository is private, run `docker login ghcr.io` first with a token that has `read:packages`.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q          # crypto, budget math, auth, RBAC, isolation, scheduler, migrations
ruff check .
```

The tests use SQLite. To run the app locally against PostgreSQL:

```bash
export FT_ENCRYPTION_KEY=$(python -m app.cli genkey) FT_SECURE_COOKIES=false \
       FT_DATABASE_URL=postgresql+psycopg://user:pass@localhost/ft
uvicorn app.main:app --reload
```

After changing a model, generate a migration and review it before committing:

```bash
python -m app.cli make-migration "add savings goals"
```

`tests/test_migrations.py` fails if the models and migrations disagree.

### Project layout

```
app/
  crypto.py       AES-256-GCM field encryption, blind index, key ring
  models.py       database tables (Encrypted* column types)
  security.py     passwords, sessions, CSRF, permissions, ledger access
  permissions.py  permission catalogue and built-in roles
  migrate.py      runs Alembic migrations at startup (app/migrations/versions)
  budget.py       schedules, pay periods, available-to-spend, debt payoff
  alerts.py       budget alerts (over pace, over budget, bills due or overdue)
  summaries.py    weekly and monthly email summaries
  emailer.py      SMTP and email rendering
  push.py         Web Push (VAPID, RFC 8291 payload encryption)
  trends.py       monthly spending trends and net worth history
  tax.py          Schedule C lines; taxreport.py builds the year-end report and exports
  receipts.py     receipt upload checks
  scheduler.py    emails, push alerts and net worth snapshots (separate container)
  charts.py       donut, ring and bar chart data (rendered as SVG on the server)
  routers/        auth, account, finance, admin pages; live.py streams change events
  templates/      server-rendered HTML; _ui.html holds the shared components
  static/         style.css (light/dark theme), app.js (live updates, sheets, charts, offline queue, push)
                  and sw.js (service worker: offline pages and notifications)
tests/            pytest suite
```

## Brand

The logo and app icons are in `docs/brand/`: the 1024×1024 app icon, the full-color SVG, and the symbol on its own in white and in jade. Colors:

| Role | Light | Dark |
|---|---|---|
| Brand jade (links, icons, active tab) | `#047864` | `#34D399` |
| Primary buttons (white text) | `#047864` | `#047864` |
| Main card gradient | `#047864` → `#0369A1` | `#065F46` → `#075985` |
| Good / under budget | `#0E7490` | `#22D3EE` |
| Warning | `#B45309` | `#FBBF24` |
| Over budget / overdue | `#BE123C` | `#FB7185` |

Chart colors and the rest of the palette are defined at the top of `app/static/style.css`. Never use purple or violet.

## Known limitations

- Because all values are encrypted, filtering and sorting happen in the app rather than in SQL. That is fine for personal and household use (thousands of records), but this is not built for millions of rows.
- No direct bank connection: records are entered by hand or imported from CSV files.
- Offline mode queues new expenses only. Other changes need a connection.
- Schedule C summaries don't include mileage, home office, inventory changes or quarterly estimates. Owner draws aren't added to your personal budget automatically; add them as a paycheck that varies.
- No 2FA recovery codes. An admin, or the `reset-2fa` command, restores access.
