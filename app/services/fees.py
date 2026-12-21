"""Court fee calculation engine for Indian Family Court filings.

IMPORTANT — PLACEHOLDER DATA ONLY:
The fee calculation *engine* (effective-date versioning, fixed fees, optional
ad valorem slabs, surcharges, and exemptions) is real. The *figures* below are
PLACEHOLDER SAMPLES and NOT gazetted fees under any state Court Fees Act or
Family Court Rules. Replace `SCHEDULES` with verified statutory figures before
charging any litigant.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import date


@dataclass(frozen=True)
class FeeSchedule:
    effective_from: date
    currency: str
    fixed: dict[str, float]
    ad_valorem_slabs: list[tuple[float, float]]
    ad_valorem_cap: float
    surcharges: dict[str, float] = field(default_factory=dict)
    is_placeholder: bool = True


# *** PLACEHOLDER SAMPLE DATA -- NOT STATUTORY COURT FEES ***
SCHEDULES: list[FeeSchedule] = [
    FeeSchedule(
        effective_from=date(2020, 4, 1),
        currency="INR",
        fixed={
            "DIVORCE": 300.0,
            "MUTUAL_DIVORCE": 300.0,
            "JUDICIAL_SEPARATION": 250.0,
            "RCR": 250.0,
            "NULLITY": 300.0,
            "MAINTENANCE": 100.0,
            "CUSTODY": 200.0,
            "VISITATION": 150.0,
            "GUARDIANSHIP": 200.0,
            "MARITAL_PROPERTY": 250.0,
            "MARITAL_INJUNCTION": 200.0,
            "LEGITIMACY": 200.0,
        },
        ad_valorem_slabs=[(50_000.0, 0.01), (500_000.0, 0.02), (float("inf"), 0.03)],
        ad_valorem_cap=200_000.0,
        surcharges={"legal_services_authority": 25.0, "advocates_welfare": 15.0},
    ),
    FeeSchedule(
        effective_from=date(2024, 4, 1),
        currency="INR",
        fixed={
            "DIVORCE": 400.0,
            "MUTUAL_DIVORCE": 400.0,
            "JUDICIAL_SEPARATION": 300.0,
            "RCR": 300.0,
            "NULLITY": 400.0,
            "MAINTENANCE": 150.0,
            "CUSTODY": 250.0,
            "VISITATION": 200.0,
            "GUARDIANSHIP": 250.0,
            "MARITAL_PROPERTY": 300.0,
            "MARITAL_INJUNCTION": 250.0,
            "LEGITIMACY": 250.0,
        },
        ad_valorem_slabs=[(100_000.0, 0.01), (1_000_000.0, 0.02), (float("inf"), 0.03)],
        ad_valorem_cap=250_000.0,
        surcharges={"legal_services_authority": 50.0, "advocates_welfare": 25.0},
    ),
]

CASE_TYPES = sorted(SCHEDULES[-1].fixed)

EXEMPTIONS = {
    "legal_aid": "Legal aid beneficiary (requires legal_aid authority confirmation)",
    "in_forma_pauperis": "Permission to sue as an indigent person",
    "women_exemption": "Statutory exemption for eligible women petitioners where applicable",
    "child_welfare": "Statutory waiver where applicable in child welfare proceedings",
}


def schedule_for(on: date) -> FeeSchedule:
    """Return the fee schedule in force on a given date."""
    starts = [s.effective_from for s in SCHEDULES]
    idx = bisect_right(starts, on) - 1
    if idx < 0:
        raise ValueError(f"No fee schedule in force on {on.isoformat()}")
    return SCHEDULES[idx]


def _ad_valorem(claim_value: float, sched: FeeSchedule) -> tuple[float, list[dict]]:
    remaining = claim_value
    lower = 0.0
    total = 0.0
    lines: list[dict] = []
    for upper, rate in sched.ad_valorem_slabs:
        if remaining <= 0:
            break
        portion = min(remaining, upper - lower)
        amount = portion * rate
        total += amount
        lines.append({
            "slab": f"{lower:,.0f}–{'∞' if upper == float('inf') else format(upper, ',.0f')}",
            "rate": rate,
            "portion": round(portion, 2),
            "amount": round(amount, 2),
        })
        remaining -= portion
        lower = upper
    if total > sched.ad_valorem_cap:
        lines.append({
            "slab": "cap applied",
            "rate": 0.0,
            "portion": 0.0,
            "amount": round(sched.ad_valorem_cap - total, 2),
        })
        total = sched.ad_valorem_cap
    return total, lines


def calculate(
    *,
    case_type: str,
    claim_value: float | None = None,
    filing_date: date | None = None,
    exemptions: list[str] | None = None,
) -> dict:
    """Compute placeholder fee breakdown for a Family Court filing."""
    on = filing_date or date.today()
    sched = schedule_for(on)
    if case_type not in sched.fixed:
        raise ValueError(
            f"Unknown Family Court case_type '{case_type}'. Known: {sorted(sched.fixed)}"
        )

    exemptions = exemptions or []
    unknown = [e for e in exemptions if e not in EXEMPTIONS]
    if unknown:
        raise ValueError(f"Unknown exemption(s): {unknown}. Known: {sorted(EXEMPTIONS)}")

    lines = [{
        "label": f"Filing fee ({case_type})",
        "amount": round(sched.fixed[case_type], 2),
    }]

    av_detail: list[dict] = []
    if claim_value:
        val = float(claim_value)
        if val < 0:
            raise ValueError("claim_value cannot be negative.")
        av_total, av_detail = _ad_valorem(val, sched)
        lines.append({
            "label": f"Ad valorem on claim of {val:,.2f}",
            "amount": round(av_total, 2),
        })

    for name, amount in sched.surcharges.items():
        lines.append({"label": f"Surcharge: {name}", "amount": round(amount, 2)})

    subtotal = round(sum(line["amount"] for line in lines), 2)
    waived = 0.0
    if exemptions:
        waived = subtotal
        lines.append({
            "label": "Exemption: " + ", ".join(EXEMPTIONS[e] for e in exemptions),
            "amount": round(-waived, 2),
        })

    return {
        "case_type": case_type,
        "filing_date": on.isoformat(),
        "schedule_effective_from": sched.effective_from.isoformat(),
        "is_placeholder": sched.is_placeholder,
        "note": "Placeholder fee schedule — not statutory court fees.",
        "currency": sched.currency,
        "subtotal": subtotal,
        "waived": round(waived, 2),
        "total": round(subtotal - waived, 2),
        "lines": lines,
        "ad_valorem_slabs": av_detail,
    }
