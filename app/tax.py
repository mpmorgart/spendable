"""Business expenses for a sole proprietor or single-member LLC (IRS Schedule C).

Each business expense or bill is tagged with the Schedule C line it belongs on.
Line numbers follow the current Schedule C (Form 1040) Part II, plus Part III
(cost of goods sold) purchases and Part V (other expenses). This is a
bookkeeping aid, not tax advice: check the IRS instructions or a tax
professional for what is deductible.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Line:
    key: str
    number: str
    name: str
    deductible: Decimal = Decimal(1)  # share that is deductible (business meals: 50%)
    hint: str = ""

    @property
    def label(self) -> str:
        return f"{self.name} (line {self.number})"


LINES: list[Line] = [
    Line("advertising", "8", "Advertising", hint="Ads, business cards, website, promotion"),
    Line("car", "9", "Car and truck expenses", hint="Gas, repairs, parking and tolls for business driving"),
    Line("commissions", "10", "Commissions and fees", hint="Platform, marketplace and payment processing fees"),
    Line("contract_labor", "11", "Contract labor", hint="Freelancers and contractors (not employees)"),
    Line("depreciation", "13", "Depreciation and section 179", hint="Equipment and computers you expense or depreciate"),
    Line("benefits", "14", "Employee benefit programs"),
    Line("insurance", "15", "Insurance (other than health)", hint="Liability, business property, professional"),
    Line("interest_mortgage", "16a", "Interest: mortgage", hint="On business property"),
    Line("interest_other", "16b", "Interest: other", hint="Business loans and business credit cards"),
    Line("legal", "17", "Legal and professional services", hint="Accountant, attorney, tax prep"),
    Line("office", "18", "Office expense", hint="Postage, software, printer ink, small office items"),
    Line("pension", "19", "Pension and profit-sharing plans", hint="For employees"),
    Line("rent_equipment", "20a", "Rent or lease: vehicles, machinery, equipment"),
    Line("rent_property", "20b", "Rent or lease: other business property", hint="Office, studio or storage rent"),
    Line("repairs", "21", "Repairs and maintenance"),
    Line("supplies", "22", "Supplies", hint="Materials and supplies used up in the business"),
    Line("taxes_licenses", "23", "Taxes and licenses", hint="Business licenses, permits, payroll and sales taxes"),
    Line("travel", "24a", "Travel", hint="Airfare, lodging and transport for business trips"),
    Line("meals", "24b", "Deductible meals", Decimal("0.5"), hint="Business meals; generally 50% deductible"),
    Line("utilities", "25", "Utilities", hint="Phone and internet used for business, business-site utilities"),
    Line("wages", "26", "Wages", hint="Paid to employees"),
    Line("other", "27a", "Other expenses", hint="Bank fees, subscriptions, education, dues (itemized in Part V)"),
    Line("cogs", "36", "Cost of goods sold: purchases", hint="Inventory and materials for products you sell (Part III)"),
]

BY_KEY: dict[str, Line] = {ln.key: ln for ln in LINES}

# For form selects: "" = personal.
CHOICES: dict[str, str] = {"": "Personal"} | {ln.key: f"Business · {ln.label}" for ln in LINES}


def line(key: str | None) -> Line | None:
    return BY_KEY.get(key or "")
