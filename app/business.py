"""Business books: brand colors, logo checks and the numbers on the business pages.

Money is counted on a cash basis: income counts on the day it was paid (pending
invoices are listed separately), expenses on the day they were paid. Owner draws
move money to the owner and are not expenses.
"""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal

from . import tax
from .receipts import sniff
from .web import FormError

ZERO = Decimal(0)

KINDS = {"income": "Income", "expense": "Expense", "draw": "Owner draw"}

# Brand color presets. None are purple or violet (Spendable's palette rule); any
# other color can still be typed in.
PRESETS: dict[str, str] = {
    "#047864": "Jade",
    "#0f766e": "Teal",
    "#15803d": "Forest",
    "#0369a1": "Ocean",
    "#1e3a8a": "Navy",
    "#334155": "Slate",
    "#a16207": "Gold",
    "#b45309": "Amber",
    "#c2410c": "Orange",
    "#be123c": "Crimson",
    "#78350f": "Walnut",
    "#18181b": "Charcoal",
}
DEFAULT_COLOR = "#047864"

_HEX = re.compile(r"^#[0-9a-f]{6}$")


def clean_color(value: str) -> str:
    v = (value or "").strip().lower()
    if re.fullmatch(r"#[0-9a-f]{3}", v):
        v = "#" + "".join(c * 2 for c in v[1:])
    if not _HEX.match(v):
        raise FormError("Brand color must be a color like #047864.")
    return v


# ---------------------------------------------------------------- colors

def _rgb(h: str) -> tuple[float, float, float]:
    return tuple(int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))  # type: ignore[return-value]


def _hex(rgb) -> str:
    return "#" + "".join(f"{round(max(0.0, min(1.0, c)) * 255):02x}" for c in rgb)


def _lum(h: str) -> float:
    def ch(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (ch(c) for c in _rgb(h))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def mix(a: str, b: str, t: float) -> str:
    """t of b mixed into a."""
    return _hex([x + (y - x) * t for x, y in zip(_rgb(a), _rgb(b), strict=True)])


def _toward(color: str, target: str, against: str, ratio: float) -> str:
    """Mix color toward target in small steps until it reaches ratio against a background."""
    t = 0.0
    c = color
    while contrast(c, against) < ratio and t < 1:
        t = min(1.0, t + 0.04)
        c = mix(color, target, t)
    return c


WHITE, INK = "#ffffff", "#0f172a"
LIGHT_BG, DARK_BG = "#f2f6f7", "#141b1e"


@dataclass
class BrandPalette:
    base: str
    accent: str           # links, icons, active tab (light mode): 4.5:1 on the page
    accent_dark: str      # the same in dark mode
    btn: str              # button fill
    btn_text: str         # white or ink, whichever reads better on btn
    btn_dark: str
    btn_text_dark: str
    soft: str
    soft_dark: str
    hero_a: str           # hero card gradient, carries white text
    hero_b: str
    hero_a_dark: str
    hero_b_dark: str


def _btn_text(fill: str) -> str:
    return WHITE if contrast(WHITE, fill) >= 4.5 or contrast(WHITE, fill) >= contrast(INK, fill) else INK


def palette(color: str) -> BrandPalette:
    base = clean_color(color)
    accent = _toward(base, "#000000", LIGHT_BG, 4.5)
    accent_dark = _toward(base, WHITE, DARK_BG, 4.5)
    btn_dark = base if contrast(base, DARK_BG) >= 1.6 else accent_dark
    hero_a = _toward(base, "#000000", WHITE, 4.6)
    return BrandPalette(
        base=base, accent=accent, accent_dark=accent_dark,
        btn=base, btn_text=_btn_text(base), btn_dark=btn_dark, btn_text_dark=_btn_text(btn_dark),
        soft=mix(base, WHITE, 0.9), soft_dark=mix(base, DARK_BG, 0.82),
        hero_a=hero_a, hero_b=mix(hero_a, INK, 0.35),
        hero_a_dark=mix(hero_a, "#000000", 0.25), hero_b_dark=mix(hero_a, INK, 0.6),
    )


def theme_css(color: str) -> str:
    p = palette(color)
    return (
        "/* Brand colors for one business. Status and chart colors are not changed. */\n"
        f"body.biz-theme {{ --accent: {p.accent}; --btn: {p.btn}; --btn-text: {p.btn_text}; "
        f"--accent-soft: {p.soft}; --hero-a: {p.hero_a}; --hero-b: {p.hero_b}; --brand: {p.base}; }}\n"
        "@media (prefers-color-scheme: dark) {\n"
        f"  body.biz-theme {{ --accent: {p.accent_dark}; --btn: {p.btn_dark}; --btn-text: {p.btn_text_dark}; "
        f"--accent-soft: {p.soft_dark}; --hero-a: {p.hero_a_dark}; --hero-b: {p.hero_b_dark}; }}\n"
        "}\n"
    )


# ---------------------------------------------------------------- logo

LOGO_MAX = 2 * 1024 * 1024
LOGO_TYPES = {"image/png", "image/jpeg", "image/webp"}


def validate_logo(upload) -> tuple[bytes, str]:
    data = upload.file.read(LOGO_MAX + 1)
    if not data:
        raise FormError("The logo file is empty.")
    if len(data) > LOGO_MAX:
        raise FormError("Logos can be at most 2 MB.")
    ctype = sniff(data)
    if ctype not in LOGO_TYPES:
        raise FormError("Logos must be a PNG, JPEG or WebP image.")
    return data, ctype


# ---------------------------------------------------------------- numbers

@dataclass
class Month:
    start: dt.date
    income: Decimal = ZERO
    expense: Decimal = ZERO
    h_income: int = 0
    h_expense: int = 0
    current: bool = False

    @property
    def label(self) -> str:
        return self.start.strftime("%b")

    @property
    def profit(self) -> Decimal:
        return self.income - self.expense


@dataclass
class Summary:
    month_income: Decimal = ZERO
    month_expense: Decimal = ZERO
    ytd_income: Decimal = ZERO
    ytd_expense: Decimal = ZERO
    ytd_draws: Decimal = ZERO
    pending: list = field(default_factory=list)
    months: list[Month] = field(default_factory=list)
    clients: list[tuple[str, Decimal]] = field(default_factory=list)
    lines: list[tuple[tax.Line, Decimal]] = field(default_factory=list)
    count: int = 0

    @property
    def month_profit(self) -> Decimal:
        return self.month_income - self.month_expense

    @property
    def ytd_profit(self) -> Decimal:
        return self.ytd_income - self.ytd_expense

    @property
    def pending_total(self) -> Decimal:
        return sum((e.amount for e in self.pending), ZERO)

    @property
    def margin(self) -> int | None:
        return round(self.ytd_profit / self.ytd_income * 100) if self.ytd_income > 0 else None


def _month_start(d: dt.date, back: int = 0) -> dt.date:
    y, m = d.year, d.month - back
    while m <= 0:
        y, m = y - 1, m + 12
    return dt.date(y, m, 1)


def summarize(entries: Iterable, today: dt.date) -> Summary:
    s = Summary()
    months = [Month(_month_start(today, n)) for n in range(11, -1, -1)]
    months[-1].current = True
    by_month = {(m.start.year, m.start.month): m for m in months}
    clients: dict[str, Decimal] = {}
    lines: dict[str, Decimal] = {}
    for e in entries:
        s.count += 1
        if e.pending:
            s.pending.append(e)
            continue
        d = e.cash_date
        if d is None or d > today:
            continue
        m = by_month.get((d.year, d.month))
        this_month = d.year == today.year and d.month == today.month
        this_year = d.year == today.year
        if e.kind == "income":
            if m:
                m.income += e.amount
            if this_month:
                s.month_income += e.amount
            if this_year:
                s.ytd_income += e.amount
                name = (e.party or "").strip() or "No client"
                clients[name] = clients.get(name, ZERO) + e.amount
        elif e.kind == "expense":
            if m:
                m.expense += e.amount
            if this_month:
                s.month_expense += e.amount
            if this_year:
                s.ytd_expense += e.amount
                lines[e.tax_line or ""] = lines.get(e.tax_line or "", ZERO) + e.amount
        elif e.kind == "draw" and this_year:
            s.ytd_draws += e.amount
    top = max([max(m.income, m.expense) for m in months] + [ZERO])
    for m in months:
        if top > 0:
            m.h_income = max(0, min(100, round(m.income / top * 100)))
            m.h_expense = max(0, min(100, round(m.expense / top * 100)))
    s.months = months
    s.pending.sort(key=lambda e: e.date)
    s.clients = sorted(clients.items(), key=lambda kv: -kv[1])[:5]
    order = {ln.key: n for n, ln in enumerate(tax.LINES)}
    s.lines = sorted(((tax.line(k) or OTHER_LINE, v) for k, v in lines.items() if v > 0),
                     key=lambda kv: (-kv[1], order.get(kv[0].key, 99)))
    return s


OTHER_LINE = tax.Line("", "", "Uncategorized")


def combine(summaries: Iterable[Summary]) -> dict[str, Decimal]:
    out = {"month_income": ZERO, "month_expense": ZERO, "ytd_income": ZERO, "ytd_expense": ZERO, "pending": ZERO}
    for s in summaries:
        out["month_income"] += s.month_income
        out["month_expense"] += s.month_expense
        out["ytd_income"] += s.ytd_income
        out["ytd_expense"] += s.ytd_expense
        out["pending"] += s.pending_total
    out["month_profit"] = out["month_income"] - out["month_expense"]
    out["ytd_profit"] = out["ytd_income"] - out["ytd_expense"]
    return out
