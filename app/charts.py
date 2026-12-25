"""Chart data for the pie/donut, ring and bar charts.

Colors are CSS tokens (c1..c7, other, bills, debts, spend, save, rest) that the
stylesheet maps to light- and dark-mode values validated for colour-blind
separation. A category keeps its colour (by position in the owner's category
list) no matter which chart or filter it appears in; anything past the 7th
slot is folded into a grey "Other" slice rather than given a generated hue.
"""
from __future__ import annotations

from decimal import Decimal

from .budget import Period

SLOTS = ["c1", "c2", "c3", "c4", "c5", "c6", "c7"]


def color_map(ids: list[int]) -> dict[int, str]:
    return {i: (SLOTS[n] if n < len(SLOTS) else "other") for n, i in enumerate(sorted(ids))}


def _f(v) -> float:
    return float(round(Decimal(v), 2))


def donut(items: list[tuple], center_label: str, total=None, other_href: str | None = None) -> dict:
    """items: (label, value, color) or (label, value, color, href). Zero/negative values are
    dropped; 'other' is merged. A slice with an href opens that breakdown when clicked."""
    kept: list[dict] = []
    other = Decimal(0)
    for label, value, color, *rest in items:
        if value is None or value <= 0:
            continue
        if color == "other":
            other += value
        else:
            kept.append({"label": label, "value": _f(value), "color": color, "href": rest[0] if rest else None})
    kept.sort(key=lambda x: -x["value"])
    if other > 0:
        kept.append({"label": "Other", "value": _f(other), "color": "other", "href": other_href})
    whole = sum(x["value"] for x in kept)
    # Arc geometry on a circle with pathLength=100, starting at 12 o'clock.
    gap = 0.8 if len(kept) > 1 else 0.0
    start = 0.0
    for x in kept:
        share = x["value"] / whole * 100 if whole else 0
        x["pct"] = round(share)
        x["start"] = round(start + gap / 2, 3)
        x["len"] = round(max(share - gap, 0.4), 3)
        start += share
    return {
        "type": "donut",
        "center": center_label,
        "total": _f(total) if total is not None else round(whole, 2),
        "items": kept,
    }


def allocation_items(p: Period) -> list[tuple[str, Decimal, str]]:
    return [
        ("Bills", p.bills_total, "bills"),
        ("Debt payments", p.debts_total, "debts"),
        ("Spending", p.spending_alloc_total, "spend"),
        ("Savings", p.savings_total, "save"),
        ("Unallocated", p.unallocated, "rest"),
    ]


ALLOC_PARTS = {"bills": "bills", "debts": "debts", "spend": "spending", "save": "savings", "rest": "unallocated"}


def allocation_donut(p: Period) -> dict:
    items = [(label, value, color, f"/breakdown/{ALLOC_PARTS[color]}") for label, value, color in allocation_items(p)]
    return donut(items, "Income", p.income_total)


def spending_donut(p: Period, names: dict[int, str], colors: dict[int, str]) -> dict:
    items = [(c.name, c.spent, colors.get(c.id, "other"), f"/breakdown/category/{c.id}")
             for c in sorted(p.categories, key=lambda c: c.kind != "spending")]
    if p.uncategorized_spent > 0:
        # Its own grey slice, not folded into "Other", so it can open just the uncategorized expenses.
        items.append(("Uncategorized", p.uncategorized_spent, "_unc", "/breakdown/category/none"))
    chart = donut(items, "Spent", p.spent if p.spent > 0 else None, other_href="/breakdown/spending")
    for x in chart["items"]:
        if x["color"] == "_unc":
            x["color"] = "other"
    return chart


def rings(p: Period, colors: dict[int, str]) -> dict:
    out = []
    for c in p.categories:
        if c.kind != "spending":
            continue
        pct = float(c.spent / c.available * 100) if c.available > 0 else (100.0 if c.spent > 0 else 0.0)
        out.append({
            "label": c.name, "color": colors.get(c.id, "other"), "pct": round(max(pct, 0), 1),
            "spent": _f(c.spent), "allocated": _f(c.available), "left": _f(c.remaining),
            "carry": _f(c.carry) if c.rollover else None,
        })
    return {"type": "rings", "items": out}


def plan_bars(periods: list[Period]) -> dict:
    """Stacked horizontal bars on one shared scale, so periods compare by length."""
    scale = max(
        [max(p.income_total, sum((v for _, v, _ in allocation_items(p) if v > 0), Decimal(0))) for p in periods]
        or [Decimal(1)]
    ) or Decimal(1)
    rows = []
    for p in periods:
        x = 0.0
        segs = []
        for lbl, v, col in allocation_items(p):
            if v <= 0:
                continue
            w = float(v / scale * 100)
            segs.append({"label": lbl, "value": _f(v), "color": col, "x": round(x, 3), "w": round(max(w - 0.4, 0.2), 3)})
            x += w
        rows.append({
            "label": f"{p.start:%b %-d} – {p.end:%b %-d}",
            "income": _f(p.income_total),
            "spendable": _f(p.spendable),
            "unallocated": _f(p.unallocated),
            "segments": segs,
            "short": p.is_shortfall or p.unallocated < 0,
        })
    return {"type": "bars", "rows": rows}
