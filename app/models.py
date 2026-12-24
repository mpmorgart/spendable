"""Database models.

Every user-supplied field uses an Encrypted* column type. Only primary keys,
foreign keys, timestamps, security counters and one-way hashes are stored in
plain form, because the database needs them for joins and lookups.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from .crypto import EncryptedBlob, EncryptedBool, EncryptedDate, EncryptedDecimal, EncryptedInt, EncryptedString
from .db import Base


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC).replace(tzinfo=None)


class Role(Base):
    __tablename__ = "roles"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    description: Mapped[str | None] = mapped_column(EncryptedString("roles.description"))
    is_system: Mapped[bool] = mapped_column(Boolean, default=False)
    permissions: Mapped[str] = mapped_column(Text, default="")  # comma-separated

    @property
    def permission_set(self) -> set[str]:
        return {p for p in self.permissions.split(",") if p}


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(EncryptedString("users.email"))
    email_bidx: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(EncryptedString("users.display_name"))
    password_hash: Mapped[str] = mapped_column(Text)  # Argon2id, one-way
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)

    totp_secret: Mapped[str | None] = mapped_column(EncryptedString("users.totp_secret"))
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    totp_last_step: Mapped[int | None] = mapped_column(Integer)  # blocks code replay
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[dt.datetime | None] = mapped_column(DateTime)

    timezone: Mapped[str] = mapped_column(EncryptedString("users.timezone"))
    daily_email: Mapped[bool] = mapped_column(EncryptedBool("users.daily_email"))
    email_hour: Mapped[int] = mapped_column(EncryptedInt("users.email_hour"))
    last_email_date: Mapped[dt.date | None] = mapped_column(EncryptedDate("users.last_email_date"))
    weekly_email: Mapped[bool | None] = mapped_column(EncryptedBool("users.weekly_email"))    # Mondays
    monthly_email: Mapped[bool | None] = mapped_column(EncryptedBool("users.monthly_email"))  # the 1st
    alert_email: Mapped[bool | None] = mapped_column(EncryptedBool("users.alert_email"))      # when daily is off
    last_weekly_date: Mapped[dt.date | None] = mapped_column(EncryptedDate("users.last_weekly_date"))
    last_monthly_date: Mapped[dt.date | None] = mapped_column(EncryptedDate("users.last_monthly_date"))
    last_alert_date: Mapped[dt.date | None] = mapped_column(EncryptedDate("users.last_alert_date"))
    push_alerts: Mapped[bool | None] = mapped_column(EncryptedBool("users.push_alerts"))

    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[dt.datetime | None] = mapped_column(DateTime)

    role: Mapped[Role] = relationship(lazy="joined")

    @property
    def permissions(self) -> set[str]:
        return self.role.permission_set if self.role else set()

    def can(self, perm: str) -> bool:
        return perm in self.permissions


class Passkey(Base):
    """A WebAuthn credential (Face ID, Touch ID, a security key). Looked up by a keyed hash of its id."""

    __tablename__ = "passkeys"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    cred_bidx: Mapped[str] = mapped_column(String(64), unique=True)
    credential_id: Mapped[bytes] = mapped_column(EncryptedBlob("passkeys.credential_id"))
    public_key: Mapped[bytes] = mapped_column(EncryptedBlob("passkeys.public_key"))
    sign_count: Mapped[int] = mapped_column(EncryptedInt("passkeys.sign_count"))
    transports: Mapped[str | None] = mapped_column(EncryptedString("passkeys.transports"))  # comma-separated
    name: Mapped[str] = mapped_column(EncryptedString("passkeys.name"))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)
    last_used_at: Mapped[dt.datetime | None] = mapped_column(DateTime)


class AuthChallenge(Base):
    """A single-use WebAuthn challenge, stored as a hash and deleted when used or after 5 minutes."""

    __tablename__ = "auth_challenges"
    id: Mapped[int] = mapped_column(primary_key=True)
    challenge_hash: Mapped[str] = mapped_column(String(64), unique=True)
    purpose: Mapped[str] = mapped_column(String(16))  # register | login
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow, index=True)


class UserSession(Base):
    __tablename__ = "sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime)
    pending_2fa: Mapped[bool] = mapped_column(Boolean, default=False)
    ip: Mapped[str | None] = mapped_column(EncryptedString("sessions.ip"))
    user_agent: Mapped[str | None] = mapped_column(EncryptedString("sessions.user_agent"))
    active_ledger_id: Mapped[int | None] = mapped_column(Integer)


class LedgerShare(Base):
    """Lets one user grant another user view or edit access to their finances."""

    __tablename__ = "ledger_shares"
    __table_args__ = (UniqueConstraint("owner_id", "grantee_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    grantee_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    level: Mapped[str] = mapped_column(String(8))  # "view" | "edit"
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)

    owner: Mapped[User] = relationship(foreign_keys=[owner_id])
    grantee: Mapped[User] = relationship(foreign_keys=[grantee_id])


class Paycheck(Base):
    __tablename__ = "paychecks"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(EncryptedString("paychecks.name"))
    amount = mapped_column(EncryptedDecimal("paychecks.amount"))
    frequency: Mapped[str] = mapped_column(EncryptedString("paychecks.frequency"))
    start_date: Mapped[dt.date] = mapped_column(EncryptedDate("paychecks.start_date"))
    second_day: Mapped[int | None] = mapped_column(EncryptedInt("paychecks.second_day"))
    active: Mapped[bool] = mapped_column(EncryptedBool("paychecks.active"))
    # Pay that changes from check to check: actual amounts are logged per payday,
    # and unlogged paydays are estimated from the most recent ones.
    variable: Mapped[bool | None] = mapped_column(EncryptedBool("paychecks.variable"))


class Bill(Base):
    __tablename__ = "bills"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(EncryptedString("bills.name"))
    amount = mapped_column(EncryptedDecimal("bills.amount"))
    frequency: Mapped[str] = mapped_column(EncryptedString("bills.frequency"))
    next_due: Mapped[dt.date] = mapped_column(EncryptedDate("bills.next_due"))
    category: Mapped[str | None] = mapped_column(EncryptedString("bills.category"))
    autopay: Mapped[bool] = mapped_column(EncryptedBool("bills.autopay"))
    notes: Mapped[str | None] = mapped_column(EncryptedString("bills.notes"))
    active: Mapped[bool] = mapped_column(EncryptedBool("bills.active"))
    subscription: Mapped[bool | None] = mapped_column(EncryptedBool("bills.subscription"))
    tax_line: Mapped[str | None] = mapped_column(EncryptedString("bills.tax_line"))  # business bill, see app/tax.py


class Debt(Base):
    __tablename__ = "debts"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(EncryptedString("debts.name"))
    balance = mapped_column(EncryptedDecimal("debts.balance"))
    apr = mapped_column(EncryptedDecimal("debts.apr"))
    min_payment = mapped_column(EncryptedDecimal("debts.min_payment"))
    extra_payment = mapped_column(EncryptedDecimal("debts.extra_payment"))
    next_due: Mapped[dt.date] = mapped_column(EncryptedDate("debts.next_due"))
    notes: Mapped[str | None] = mapped_column(EncryptedString("debts.notes"))
    active: Mapped[bool] = mapped_column(EncryptedBool("debts.active"))


class Category(Base):
    """A budget envelope funded from each paycheck."""

    __tablename__ = "categories"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(EncryptedString("categories.name"))
    kind: Mapped[str] = mapped_column(EncryptedString("categories.kind"))  # spending | savings
    alloc_type: Mapped[str] = mapped_column(EncryptedString("categories.alloc_type"))  # fixed | percent
    alloc_value = mapped_column(EncryptedDecimal("categories.alloc_value"))
    active: Mapped[bool] = mapped_column(EncryptedBool("categories.active"))
    # Carry unspent (or overspent) money into the next pay period, counted from this date.
    rollover: Mapped[bool | None] = mapped_column(EncryptedBool("categories.rollover"))
    rollover_since: Mapped[dt.date | None] = mapped_column(EncryptedDate("categories.rollover_since"))
    # With rollover on: send leftovers to this savings goal instead of the next period.
    rollover_goal_id: Mapped[int | None] = mapped_column(Integer)  # Goal.id; ownership checked in code


class Goal(Base):
    """A savings goal. Progress = starting amount + money added by hand + every
    allocation of its linked savings envelope (counted from funded_since) +
    leftovers swept in from rollover envelopes."""

    __tablename__ = "goals"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(EncryptedString("goals.name"))
    target = mapped_column(EncryptedDecimal("goals.target"))
    target_date: Mapped[dt.date | None] = mapped_column(EncryptedDate("goals.target_date"))
    saved = mapped_column(EncryptedDecimal("goals.saved"))
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id", ondelete="SET NULL"))
    funded_since: Mapped[dt.date | None] = mapped_column(EncryptedDate("goals.funded_since"))
    active: Mapped[bool] = mapped_column(EncryptedBool("goals.active"))


class Account(Base):
    """Something you own (cash, savings, investments, a house) or owe that isn't
    tracked as a debt (a mortgage, a car loan you only want a balance for).
    Debts are counted as liabilities automatically."""

    __tablename__ = "accounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(EncryptedString("accounts.name"))
    kind: Mapped[str] = mapped_column(EncryptedString("accounts.kind"))  # asset | liability
    type: Mapped[str] = mapped_column(EncryptedString("accounts.type"))
    balance = mapped_column(EncryptedDecimal("accounts.balance"))
    notes: Mapped[str | None] = mapped_column(EncryptedString("accounts.notes"))
    active: Mapped[bool] = mapped_column(EncryptedBool("accounts.active"))


class NetWorthSnapshot(Base):
    """Assets and liabilities on one day, so net worth can be charted over time."""

    __tablename__ = "net_worth_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    day: Mapped[dt.date] = mapped_column(EncryptedDate("net_worth_snapshots.day"))
    assets = mapped_column(EncryptedDecimal("net_worth_snapshots.assets"))
    liabilities = mapped_column(EncryptedDecimal("net_worth_snapshots.liabilities"))


class Transaction(Base):
    """A spending entry. Negative amounts are refunds."""

    __tablename__ = "transactions"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    category_id: Mapped[int | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL"), index=True
    )
    date: Mapped[dt.date] = mapped_column(EncryptedDate("transactions.date"))
    amount = mapped_column(EncryptedDecimal("transactions.amount"))
    description: Mapped[str] = mapped_column(EncryptedString("transactions.description"))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    tags: Mapped[str | None] = mapped_column(EncryptedString("transactions.tags"))  # comma-separated
    notes: Mapped[str | None] = mapped_column(EncryptedString("transactions.notes"))
    # Business expense: the Schedule C line it belongs on (see app/tax.py). None = personal.
    tax_line: Mapped[str | None] = mapped_column(EncryptedString("transactions.tax_line"))
    # Parts of one split purchase share the id of the first part.
    split_group: Mapped[int | None] = mapped_column(Integer, index=True)

    @property
    def tag_list(self) -> list[str]:
        return [t for t in (self.tags or "").split(",") if t]


class Receipt(Base):
    """A receipt photo or PDF attached to an expense. The file itself is encrypted."""

    __tablename__ = "receipts"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    transaction_id: Mapped[int] = mapped_column(ForeignKey("transactions.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(EncryptedString("receipts.filename"))
    content_type: Mapped[str] = mapped_column(EncryptedString("receipts.content_type"))
    size: Mapped[int] = mapped_column(EncryptedInt("receipts.size"))
    data: Mapped[bytes] = mapped_column(EncryptedBlob("receipts.data"), deferred=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=lambda: dt.datetime.now(dt.UTC))


class Occurrence(Base):
    """One scheduled paycheck, bill or debt payment that has actually happened.

    kind is "income", "bill" or "debt"; ref_id is the paycheck, bill or debt id;
    due_date is the scheduled date it settles. amount is what was actually paid
    or received. For debts, principal is how much the payment lowered the balance,
    so un-marking it can restore the balance exactly.
    """

    __tablename__ = "occurrences"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(EncryptedString("occurrences.kind"))
    ref_id: Mapped[int] = mapped_column(Integer, index=True)
    due_date: Mapped[dt.date] = mapped_column(EncryptedDate("occurrences.due_date"))
    amount = mapped_column(EncryptedDecimal("occurrences.amount"))
    done_on: Mapped[dt.date] = mapped_column(EncryptedDate("occurrences.done_on"))
    principal = mapped_column(EncryptedDecimal("occurrences.principal"), nullable=True)
    note: Mapped[str | None] = mapped_column(EncryptedString("occurrences.note"))


class Business(Base):
    """A business with its own books, kept apart from the owner's personal budget.

    color is the brand color (#rrggbb) used to theme the business's pages; logo is
    an optional PNG, JPEG or WebP image, encrypted like receipts."""

    __tablename__ = "businesses"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(EncryptedString("businesses.name"))
    short_name: Mapped[str | None] = mapped_column(EncryptedString("businesses.short_name"))
    color: Mapped[str] = mapped_column(EncryptedString("businesses.color"))
    logo: Mapped[bytes | None] = mapped_column(EncryptedBlob("businesses.logo"), deferred=True)
    logo_type: Mapped[str | None] = mapped_column(EncryptedString("businesses.logo_type"))
    logo_version: Mapped[int] = mapped_column(Integer, default=0)  # changes the logo URL when it's replaced
    active: Mapped[bool] = mapped_column(EncryptedBool("businesses.active"))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)

    @property
    def initials(self) -> str:
        words = [w for w in (self.short_name or self.name or "").split() if w[:1].isalnum()]
        return ("".join(w[0] for w in words[:2]) or "?").upper()

    @property
    def label(self) -> str:
        return self.short_name or self.name


class BusinessShare(Base):
    """Gives another user view or edit access to one business (separate from personal sharing)."""

    __tablename__ = "business_shares"
    __table_args__ = (UniqueConstraint("business_id", "grantee_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)
    grantee_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    level: Mapped[str] = mapped_column(String(8))  # "view" | "edit"
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)

    grantee: Mapped[User] = relationship(foreign_keys=[grantee_id])


class BusinessEntry(Base):
    """Money in or out of a business.

    kind: "income" (a payment from a client; status "paid" or "pending", counted on
    paid_on), "expense" (tax_line is its Schedule C line; negative = refund) or
    "draw" (money the owner took out; not an expense)."""

    __tablename__ = "business_entries"
    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(EncryptedString("business_entries.kind"))
    date: Mapped[dt.date] = mapped_column(EncryptedDate("business_entries.date"))
    amount = mapped_column(EncryptedDecimal("business_entries.amount"))
    description: Mapped[str] = mapped_column(EncryptedString("business_entries.description"))
    party: Mapped[str | None] = mapped_column(EncryptedString("business_entries.party"))  # client or vendor
    tax_line: Mapped[str | None] = mapped_column(EncryptedString("business_entries.tax_line"))
    status: Mapped[str | None] = mapped_column(EncryptedString("business_entries.status"))
    paid_on: Mapped[dt.date | None] = mapped_column(EncryptedDate("business_entries.paid_on"))
    notes: Mapped[str | None] = mapped_column(EncryptedString("business_entries.notes"))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)
    # Posted automatically by a recurring entry (BusinessRecurring.id); ownership checked in code.
    recurring_id: Mapped[int | None] = mapped_column(Integer, index=True)

    @property
    def pending(self) -> bool:
        return self.kind == "income" and self.status == "pending"

    @property
    def cash_date(self) -> dt.date:
        """The day the money actually moved (cash basis)."""
        return (self.paid_on or self.date) if self.kind == "income" else self.date


class BusinessReceipt(Base):
    """A receipt attached to a business entry. The file itself is encrypted."""

    __tablename__ = "business_receipts"
    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("business_entries.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(EncryptedString("business_receipts.filename"))
    content_type: Mapped[str] = mapped_column(EncryptedString("business_receipts.content_type"))
    size: Mapped[int] = mapped_column(EncryptedInt("business_receipts.size"))
    data: Mapped[bytes] = mapped_column(EncryptedBlob("business_receipts.data"), deferred=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=lambda: dt.datetime.now(dt.UTC))


class BusinessRecurring(Base):
    """Income or an expense that repeats on a schedule. Each due date up to today is
    posted as a BusinessEntry automatically; posted_through is the last date handled."""

    __tablename__ = "business_recurring"
    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(EncryptedString("business_recurring.kind"))  # income | expense
    description: Mapped[str] = mapped_column(EncryptedString("business_recurring.description"))
    party: Mapped[str | None] = mapped_column(EncryptedString("business_recurring.party"))
    amount = mapped_column(EncryptedDecimal("business_recurring.amount"))
    tax_line: Mapped[str | None] = mapped_column(EncryptedString("business_recurring.tax_line"))
    status: Mapped[str | None] = mapped_column(EncryptedString("business_recurring.status"))  # income: paid | pending
    frequency: Mapped[str] = mapped_column(EncryptedString("business_recurring.frequency"))
    start_date: Mapped[dt.date] = mapped_column(EncryptedDate("business_recurring.start_date"))
    end_date: Mapped[dt.date | None] = mapped_column(EncryptedDate("business_recurring.end_date"))
    posted_through: Mapped[dt.date | None] = mapped_column(EncryptedDate("business_recurring.posted_through"))
    skip_dates: Mapped[str | None] = mapped_column(EncryptedString("business_recurring.skip_dates"))  # ISO, comma-separated
    notes: Mapped[str | None] = mapped_column(EncryptedString("business_recurring.notes"))
    active: Mapped[bool] = mapped_column(EncryptedBool("business_recurring.active"))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)

    @property
    def skipped(self) -> set[dt.date]:
        return {dt.date.fromisoformat(x) for x in (self.skip_dates or "").split(",") if x}


class OtherIncome(Base):
    """One-off personal income (a refund, side cash, a gift). It's added to the pay period it falls in."""

    __tablename__ = "other_income"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    date: Mapped[dt.date] = mapped_column(EncryptedDate("other_income.date"))
    amount = mapped_column(EncryptedDecimal("other_income.amount"))
    description: Mapped[str] = mapped_column(EncryptedString("other_income.description"))
    notes: Mapped[str | None] = mapped_column(EncryptedString("other_income.notes"))


class ImportDraft(Base):
    """An uploaded CSV waiting to be matched and reviewed. Encrypted; deleted after import or within a day."""

    __tablename__ = "import_drafts"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    target: Mapped[str] = mapped_column(EncryptedString("import_drafts.target"))  # expenses | income | business
    business_id: Mapped[int | None] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"))
    ledger_id: Mapped[int] = mapped_column(Integer)  # whose personal records (owner id) it goes into
    filename: Mapped[str] = mapped_column(EncryptedString("import_drafts.filename"))
    data: Mapped[bytes] = mapped_column(EncryptedBlob("import_drafts.data"), deferred=True)
    settings: Mapped[str | None] = mapped_column(EncryptedString("import_drafts.settings"))  # JSON: mapping etc.
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow, index=True)


class ImportedRef(Base):
    """A bank transaction already imported, so an overlapping statement doesn't bring it in twice.

    Only a keyed hash of where it went and the bank's own ID is stored."""

    __tablename__ = "imported_refs"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    ref_bidx: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)


class ImportProfile(Base):
    """Remembered column matching for one bank's export layout (identified by a keyed hash of its headers)."""

    __tablename__ = "import_profiles"
    __table_args__ = (UniqueConstraint("user_id", "layout_bidx"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    layout_bidx: Mapped[str] = mapped_column(String(64))
    settings: Mapped[str] = mapped_column(EncryptedString("import_profiles.settings"))


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow, index=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(64), index=True)
    target_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    ip: Mapped[str | None] = mapped_column(EncryptedString("audit_log.ip"))
    detail: Mapped[str | None] = mapped_column(EncryptedString("audit_log.detail"))


class LedgerVersion(Base):
    """Change counter per ledger; bumped on every write so open pages can update live."""

    __tablename__ = "ledger_versions"
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=0)


LEDGER_MODELS = (Paycheck, Bill, Debt, Category, Transaction, Occurrence, Goal, Receipt, Account, OtherIncome)


@event.listens_for(Session, "before_flush")
def _bump_ledger_versions(session, flush_context, instances):
    owners = {
        obj.owner_id
        for obj in (*session.new, *session.dirty, *session.deleted)
        if isinstance(obj, LEDGER_MODELS) and obj.owner_id is not None
    }
    if not owners:
        return
    with session.no_autoflush:
        for owner_id in owners:
            row = session.get(LedgerVersion, owner_id)
            if row is None:
                session.add(LedgerVersion(owner_id=owner_id, version=1))
            else:
                row.version = (row.version or 0) + 1


class PushSubscription(Base):
    """A browser or installed app that accepts push notifications for a user."""

    __tablename__ = "push_subscriptions"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    endpoint: Mapped[str] = mapped_column(EncryptedString("push_subscriptions.endpoint"))
    endpoint_bidx: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    p256dh: Mapped[str] = mapped_column(EncryptedString("push_subscriptions.p256dh"))
    auth: Mapped[str] = mapped_column(EncryptedString("push_subscriptions.auth"))
    label: Mapped[str] = mapped_column(EncryptedString("push_subscriptions.label"))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=lambda: dt.datetime.now(dt.UTC))


class SentAlert(Base):
    """Alerts already pushed, so each one is sent once. The key is stored as a keyed hash."""

    __tablename__ = "sent_alerts"
    __table_args__ = (UniqueConstraint("user_id", "key_bidx"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    key_bidx: Mapped[str] = mapped_column(String(64))
    sent_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=lambda: dt.datetime.now(dt.UTC))


class AppSetting(Base):
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(EncryptedString("app_settings.value"))


# All encrypted (table, column) pairs, used by the key rotation command.
def encrypted_blob_columns():
    from .crypto import EncryptedBlob

    for table in Base.metadata.sorted_tables:
        for col in table.columns:
            if isinstance(col.type, EncryptedBlob):
                yield table, col


def encrypted_columns():
    from .crypto import _Encrypted

    for table in Base.metadata.sorted_tables:
        for col in table.columns:
            if isinstance(col.type, _Encrypted):
                yield table, col
