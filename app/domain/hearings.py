"""Configurable Indian Family Court hearing purposes and order types."""
from __future__ import annotations

HEARING_PURPOSES: dict[str, str] = {
    "initial_appearance": "Initial appearance / admission",
    "notice_and_response": "Service of notice and respondent reply",
    "counselling": "Mandatory/court-referred counselling session",
    "mediation": "Mediation / settlement conference",
    "interim_maintenance": "Hearing on interim maintenance application",
    "interim_custody": "Hearing on interim custody / visitation application",
    "evidence": "Recording of evidence / affidavits",
    "witness_examination": "Examination / cross-examination of witnesses",
    "arguments": "Final or interim arguments",
    "judgment": "Pronouncement of judgment / final decree",
    "compliance": "Compliance verification / enforcement review",
}

ORDER_TYPES: dict[str, str] = {
    "interim_order": "Interim Order",
    "maintenance_order": "Maintenance Order",
    "custody_order": "Child Custody Order",
    "visitation_order": "Visitation / Access Order",
    "procedural_direction": "Procedural Direction",
    "settlement_order": "Settlement / Consent Order",
    "final_judgment": "Final Judgment / Decree",
}

EVIDENCE_CATEGORIES: tuple[str, ...] = (
    "document",
    "photograph",
    "video",
    "audio",
    "communication_export",
    "screenshot",
    "financial_record",
    "medical_record",
    "welfare_report",
    "other",
)
