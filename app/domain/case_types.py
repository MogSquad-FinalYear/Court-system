"""Configurable Indian Family Court case types and statutory metadata.

This module is the single source of truth for accepted Family Court case types,
their required/optional documents, required filing metadata, party fields,
permitted filing roles, privacy defaults, and workflow stages.

Important legal caveats:
- Availability of specific matrimonial remedies depends on the personal law
  applicable to the parties (e.g., Hindu Marriage Act 1955, Special Marriage
  Act 1954, Indian Divorce Act 1869, Parsi Marriage and Divorce Act 1936,
  Dissolution of Muslim Marriages Act 1939, Family Courts Act 1984, etc.).
  This registry does NOT assume every category applies under every personal law.
- Domestic violence matters are NOT automatically classified as Family Court
  proceedings; only matters falling within Family Court jurisdiction under
  applicable statutory provisions are accepted here.
- No fabricated limitation periods are enforced (`limitation_days=None`).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class CaseTypeConfig:
    case_type: str
    display_name: str
    description: str
    applicable_provisions: tuple[str, ...]
    required_party_fields: tuple[str, ...]
    required_filing_fields: tuple[str, ...]
    required_documents: tuple[str, ...]
    optional_documents: tuple[str, ...]
    validation_rules: dict[str, Any]
    permitted_filing_roles: tuple[str, ...]
    workflow: tuple[str, ...]
    privacy_classification: str = "restricted"
    child_sensitive: bool = False
    mediation_eligible: bool = True
    jurisdiction_restrictions: str = "Family Court territorial jurisdiction under Section 7, Family Courts Act, 1984"
    personal_law_note: str = "Subject to applicable personal law and statutory conditions."
    limitation_days: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_STANDARD_FILING_ROLES = ("registrar", "clerk", "advocate", "litigant")
_STANDARD_WORKFLOW = (
    "filed",
    "scrutiny",
    "registered",
    "notice_issued",
    "counselling_mediation",
    "interim_orders",
    "evidence",
    "arguments",
    "judgment",
    "closed",
)

CASE_TYPES: dict[str, CaseTypeConfig] = {
    ct.case_type: ct
    for ct in (
        CaseTypeConfig(
            case_type="DIVORCE",
            display_name="Divorce Petition",
            description="Contested petition for dissolution of marriage within Family Court jurisdiction.",
            applicable_provisions=(
                "Section 7(1)(a), Family Courts Act, 1984",
                "Applicable personal law (e.g., HMA 1955 s.13, SMA 1954 s.27, Divorce Act 1869 s.10, DMMA 1939)",
            ),
            required_party_fields=("side", "name", "address_for_service"),
            required_filing_fields=("marriage_date", "marriage_location", "grounds", "relief_requested"),
            required_documents=("petition", "marriage_proof", "affidavit", "vakalatnama"),
            optional_documents=("separation_proof", "children_details_annexure", "income_affidavit", "correspondence"),
            validation_rules={"require_respondent": True, "require_marriage_date_not_future": True},
            permitted_filing_roles=_STANDARD_FILING_ROLES,
            workflow=_STANDARD_WORKFLOW,
            privacy_classification="restricted",
            mediation_eligible=True,
        ),
        CaseTypeConfig(
            case_type="MUTUAL_DIVORCE",
            display_name="Mutual Consent Divorce",
            description="Joint petition by both spouses for dissolution of marriage by mutual consent.",
            applicable_provisions=(
                "Section 7(1)(a), Family Courts Act, 1984",
                "Applicable personal law (e.g., HMA 1955 s.13B, SMA 1954 s.28, Divorce Act 1869 s.10A)",
            ),
            required_party_fields=("side", "name", "address_for_service"),
            required_filing_fields=("marriage_date", "marriage_location", "separation_date", "settlement_terms"),
            required_documents=("joint_petition", "marriage_proof", "affidavit", "settlement_agreement"),
            optional_documents=("vakalatnama", "identity_proof", "children_details_annexure"),
            validation_rules={
                "require_respondent": True,
                "require_marriage_date_not_future": True,
                "require_separation_date": True,
            },
            permitted_filing_roles=_STANDARD_FILING_ROLES,
            workflow=("filed", "scrutiny", "registered", "first_motion", "counselling_mediation", "second_motion", "judgment", "closed"),
            privacy_classification="restricted",
            mediation_eligible=True,
        ),
        CaseTypeConfig(
            case_type="JUDICIAL_SEPARATION",
            display_name="Judicial Separation",
            description="Petition seeking a decree of judicial separation without dissolving the marriage.",
            applicable_provisions=(
                "Section 7(1)(a), Family Courts Act, 1984",
                "Applicable personal law (e.g., HMA 1955 s.10, SMA 1954 s.23)",
            ),
            required_party_fields=("side", "name", "address_for_service"),
            required_filing_fields=("marriage_date", "grounds", "relief_requested"),
            required_documents=("petition", "marriage_proof", "affidavit", "vakalatnama"),
            optional_documents=("correspondence", "children_details_annexure"),
            validation_rules={"require_respondent": True, "require_marriage_date_not_future": True},
            permitted_filing_roles=_STANDARD_FILING_ROLES,
            workflow=_STANDARD_WORKFLOW,
            privacy_classification="restricted",
            mediation_eligible=True,
        ),
        CaseTypeConfig(
            case_type="RCR",
            display_name="Restitution of Conjugal Rights",
            description="Petition seeking restoration of marital cohabitation under applicable personal law.",
            applicable_provisions=(
                "Section 7(1)(a), Family Courts Act, 1984",
                "Applicable personal law (e.g., HMA 1955 s.9, SMA 1954 s.22)",
            ),
            required_party_fields=("side", "name", "address_for_service"),
            required_filing_fields=("marriage_date", "separation_date", "relief_requested"),
            required_documents=("petition", "marriage_proof", "affidavit", "vakalatnama"),
            optional_documents=("correspondence", "legal_notice"),
            validation_rules={"require_respondent": True, "require_marriage_date_not_future": True},
            permitted_filing_roles=_STANDARD_FILING_ROLES,
            workflow=_STANDARD_WORKFLOW,
            privacy_classification="restricted",
            mediation_eligible=True,
        ),
        CaseTypeConfig(
            case_type="NULLITY",
            display_name="Annulment / Nullity of Marriage",
            description="Petition seeking a declaration that a marriage is null and void or voidable.",
            applicable_provisions=(
                "Section 7(1)(a), Family Courts Act, 1984",
                "Applicable personal law (e.g., HMA 1955 ss.11–12, SMA 1954 ss.24–25)",
            ),
            required_party_fields=("side", "name", "address_for_service"),
            required_filing_fields=("marriage_date", "marriage_location", "grounds", "relief_requested"),
            required_documents=("petition", "marriage_proof", "affidavit", "vakalatnama"),
            optional_documents=("medical_report", "identity_proof", "prior_marriage_proof"),
            validation_rules={"require_respondent": True, "require_marriage_date_not_future": True},
            permitted_filing_roles=_STANDARD_FILING_ROLES,
            workflow=_STANDARD_WORKFLOW,
            privacy_classification="restricted",
            mediation_eligible=False,
        ),
        CaseTypeConfig(
            case_type="MAINTENANCE",
            display_name="Maintenance Petition",
            description="Claim for interim or permanent maintenance / alimony within Family Court jurisdiction.",
            applicable_provisions=(
                "Section 7(1)(f) & 7(2)(a), Family Courts Act, 1984",
                "Applicable statutory provisions (e.g., BNSS 2023 s.144 / CrPC s.125, HMA ss.24–25, HAMA s.18)",
            ),
            required_party_fields=("side", "name", "address_for_service"),
            required_filing_fields=("relationship_details", "requested_amount"),
            required_documents=("petition", "affidavit", "assets_liabilities_disclosure", "vakalatnama"),
            optional_documents=("income_proof", "expense_statement", "existing_maintenance_orders", "marriage_proof"),
            validation_rules={"require_respondent": True, "require_positive_requested_amount": True},
            permitted_filing_roles=_STANDARD_FILING_ROLES,
            workflow=("filed", "scrutiny", "registered", "notice_issued", "interim_orders", "mediation", "evidence", "arguments", "judgment", "compliance", "closed"),
            privacy_classification="restricted",
            mediation_eligible=True,
        ),
        CaseTypeConfig(
            case_type="CUSTODY",
            display_name="Child Custody Petition",
            description="Petition concerning interim or permanent custody and welfare of a minor child.",
            applicable_provisions=(
                "Section 7(1)(g), Family Courts Act, 1984",
                "Guardians and Wards Act, 1890; applicable personal law (e.g., HMA s.26, HMGA 1956)",
            ),
            required_party_fields=("side", "name", "address_for_service"),
            required_filing_fields=("child_details", "current_caregiver", "child_residence", "requested_arrangement"),
            required_documents=("petition", "child_birth_proof", "affidavit", "vakalatnama"),
            optional_documents=("school_records", "medical_welfare_report", "existing_custody_orders"),
            validation_rules={"require_respondent": True, "child_sensitive": True},
            permitted_filing_roles=_STANDARD_FILING_ROLES,
            workflow=("filed", "scrutiny", "registered", "notice_issued", "counselling_mediation", "interim_orders", "welfare_report", "evidence", "arguments", "judgment", "compliance", "closed"),
            privacy_classification="restricted",
            child_sensitive=True,
            mediation_eligible=True,
        ),
        CaseTypeConfig(
            case_type="VISITATION",
            display_name="Child Visitation and Access Rights",
            description="Petition seeking structured visitation, holiday access, supervised access, or video contact with a minor child.",
            applicable_provisions=(
                "Section 7(1)(g), Family Courts Act, 1984",
                "Guardians and Wards Act, 1890; applicable personal law",
            ),
            required_party_fields=("side", "name", "address_for_service"),
            required_filing_fields=("child_details", "current_caregiver", "requested_arrangement"),
            required_documents=("petition", "affidavit", "vakalatnama"),
            optional_documents=("child_birth_proof", "existing_custody_orders", "proposed_schedule"),
            validation_rules={"require_respondent": True, "child_sensitive": True},
            permitted_filing_roles=_STANDARD_FILING_ROLES,
            workflow=("filed", "scrutiny", "registered", "notice_issued", "counselling_mediation", "interim_orders", "compliance", "closed"),
            privacy_classification="restricted",
            child_sensitive=True,
            mediation_eligible=True,
        ),
        CaseTypeConfig(
            case_type="GUARDIANSHIP",
            display_name="Guardianship Petition",
            description="Petition for appointment or declaration of a guardian of the person or property of a minor.",
            applicable_provisions=(
                "Section 7(1)(g), Family Courts Act, 1984",
                "Guardians and Wards Act, 1890; applicable personal law",
            ),
            required_party_fields=("side", "name", "address_for_service"),
            required_filing_fields=("child_details", "current_caregiver", "child_residence", "relief_requested"),
            required_documents=("petition", "child_birth_proof", "affidavit", "vakalatnama"),
            optional_documents=("school_records", "medical_welfare_report", "property_schedule", "death_certificate"),
            validation_rules={"require_respondent": True, "child_sensitive": True},
            permitted_filing_roles=_STANDARD_FILING_ROLES,
            workflow=("filed", "scrutiny", "registered", "notice_issued", "welfare_report", "evidence", "arguments", "judgment", "closed"),
            privacy_classification="restricted",
            child_sensitive=True,
            mediation_eligible=True,
        ),
        CaseTypeConfig(
            case_type="MARITAL_PROPERTY",
            display_name="Marital Property Dispute",
            description="Suit or proceeding between parties to a marriage regarding property of the parties or either of them.",
            applicable_provisions=(
                "Section 7(1)(c), Family Courts Act, 1984",
                "Applicable personal law and property statutes",
            ),
            required_party_fields=("side", "name", "address_for_service"),
            required_filing_fields=("relationship_details", "property_description", "relief_requested"),
            required_documents=("petition", "list_of_documents", "affidavit", "vakalatnama"),
            optional_documents=("title_deed", "marriage_proof", "valuation_report"),
            validation_rules={"require_respondent": True},
            permitted_filing_roles=_STANDARD_FILING_ROLES,
            workflow=_STANDARD_WORKFLOW,
            privacy_classification="restricted",
            mediation_eligible=True,
        ),
        CaseTypeConfig(
            case_type="MARITAL_INJUNCTION",
            display_name="Marital Relationship Injunction",
            description="Proceeding for an order or injunction in circumstances arising out of a marital relationship (excluding non-Family-Court criminal/DV matters).",
            applicable_provisions=(
                "Section 7(1)(d), Family Courts Act, 1984",
                "Specific Relief Act, 1963 where applicable",
            ),
            required_party_fields=("side", "name", "address_for_service"),
            required_filing_fields=("relationship_details", "grounds", "relief_requested"),
            required_documents=("petition", "affidavit", "vakalatnama"),
            optional_documents=("marriage_proof", "supporting_evidence", "correspondence"),
            validation_rules={"require_respondent": True},
            permitted_filing_roles=_STANDARD_FILING_ROLES,
            workflow=("filed", "scrutiny", "registered", "notice_issued", "interim_orders", "mediation", "evidence", "arguments", "judgment", "closed"),
            privacy_classification="restricted",
            mediation_eligible=True,
            personal_law_note="Do not automatically route standalone Protection of Women from Domestic Violence Act proceedings here unless within Family Court jurisdiction.",
        ),
        CaseTypeConfig(
            case_type="LEGITIMACY",
            display_name="Legitimacy Declaration",
            description="Suit or proceeding for a declaration as to the legitimacy of any person.",
            applicable_provisions=(
                "Section 7(1)(e), Family Courts Act, 1984",
                "Bharatiya Sakshya Adhiniyam, 2023 s.116 (formerly Indian Evidence Act s.112) as applicable",
            ),
            required_party_fields=("side", "name", "address_for_service"),
            required_filing_fields=("relationship_details", "declaration_sought"),
            required_documents=("petition", "affidavit", "vakalatnama"),
            optional_documents=("child_birth_proof", "marriage_proof", "supporting_evidence"),
            validation_rules={"require_respondent": True, "child_sensitive": True},
            permitted_filing_roles=_STANDARD_FILING_ROLES,
            workflow=_STANDARD_WORKFLOW,
            privacy_classification="restricted",
            child_sensitive=True,
            mediation_eligible=False,
        ),
    )
}

# Backwards-compatible mapping derived from CASE_TYPES.
REQUIRED_DOCUMENTS: dict[str, list[str]] = {
    ct: list(cfg.required_documents) for ct, cfg in CASE_TYPES.items()
}
LIMITATION_DAYS: dict[str, int | None] = {
    ct: cfg.limitation_days for ct, cfg in CASE_TYPES.items()
}


def get_case_type(case_type: str) -> CaseTypeConfig | None:
    return CASE_TYPES.get(case_type)


def list_case_types() -> list[CaseTypeConfig]:
    return [CASE_TYPES[k] for k in sorted(CASE_TYPES)]
