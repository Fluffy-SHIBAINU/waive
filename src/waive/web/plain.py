"""Plain-language rendering of cited atlas values for the public sheet page.

The schema stores facts as Decimals, enums and small models. A senior reading the page should
see "250% of the federal poverty level" and "Photo ID", never Decimal('250') or a list repr.
Registered as the Jinja filter `plain` in `waive.web.app`; pure, so the unit tests call it
directly."""

from decimal import Decimal
from typing import Any

from waive.atlas.schema import DiscountTier, DocType, StateProgram, SubmitMethod

DOC_LABELS: dict[DocType, str] = {
    DocType.PHOTO_ID: "Photo ID",
    DocType.PROOF_OF_INCOME: "Proof of income",
    DocType.SOCIAL_SECURITY_LETTER: "Social Security letter",
    DocType.TAX_RETURN: "Tax return",
    DocType.PAY_STUBS: "Pay stubs",
    DocType.BANK_STATEMENTS: "Bank statements",
    DocType.PROOF_OF_RESIDENCY: "Proof of residency",
    DocType.INSURANCE_CARD: "Insurance card",
    DocType.MEDICAID_DENIAL: "Medicaid denial letter",
    DocType.OTHER: "Other documents",
}

# What a reader sees in place of each sheet field's key; the keys appear only in the JSON download.
FIELD_LABELS: dict[str, str] = {
    "eligibility.free_care_max_fpl": "Free care if income is up to",
    "eligibility.discount_tiers": "Discounts by income",
    "eligibility.assistance_ceiling_fpl": "Help if income is up to",
    "eligibility.asset_test": "Counts savings and other assets",
    "eligibility.residency": "Where you must live",
    "eligibility.insured_patients_covered": "Open to people with insurance",
    "eligibility.min_balance": "Smallest bill that qualifies",
    "eligibility.services_excluded": "Services not covered",
    "programs.presumptive": "Qualify automatically",
    "programs.state_programs": "State programs",
    "apply.form_url": "Application form",
    "apply.form_version": "Form version",
    "apply.documents_required": "Documents to send",
    "apply.documents_reported": "Documents people were asked for",
    "apply.submit_methods": "How to send it",
    "apply.window_days_from_first_bill": "Time to apply after the first bill",
    "apply.decision_days": "Time to decide",
    "apply.decision_days_reported": "Time to decide, as people report it",
    "collections.eca_wait_days": "Days before collection actions",
    "collections.collection_agencies": "Collection agencies",
    "contacts.phone": "Phone",
    "contacts.hours": "Hours",
    "contacts.languages": "Languages",
    "coverage.facilities": "Hospitals and sites covered",
    "coverage.provider_list_url": "List of covered providers",
    "coverage.covered_providers": "Providers covered",
}


def field_label(path: str) -> str:
    """The plain label for a sheet field ("eligibility.asset_test" reads "Counts savings and other
    assets"). A field added later without a label reads as its own name in words, never as a key."""
    return FIELD_LABELS.get(path) or path.rsplit(".", 1)[-1].replace("_", " ").capitalize()


def plain_lines(value: Any, path: str = "") -> list[str]:
    """Short lines of plain English for one cited value. `path` is the sheet field
    ("eligibility.free_care_max_fpl") and decides how a bare number reads: a percent of the
    poverty level, dollars, or a count of days. Lists give one line per item, repeats dropped."""
    if value is None:
        return []
    if isinstance(value, list):
        lines: list[str] = []
        for item in value:
            for line in plain_lines(item, path):
                if line not in lines:
                    lines.append(line)
        return lines
    return [_plain(value, path.rsplit(".", 1)[-1])]


def _plain(value: Any, field: str) -> str:
    # bool before int (a bool is an int); DocType before str (a StrEnum is a str).
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, DocType):
        return DOC_LABELS.get(value) or _humanise(value.value)
    if isinstance(value, str):
        return value
    if isinstance(value, Decimal):
        if field == "assistance_ceiling_fpl":
            # Decision 7.9a-2: the policy says who can get help, not how much.
            return (
                f"Assistance up to {_number(value)}% of the federal poverty level; "
                "the hospital decides the amount"
            )
        if field.endswith("_fpl"):
            return f"{_number(value)}% of the federal poverty level"
        return f"${value:,.2f}"
    if isinstance(value, int):
        if "days" in field:
            return "1 day" if value == 1 else f"{value} days"
        return str(value)
    if isinstance(value, DiscountTier):
        low, high = _number(value.min_fpl_exclusive), _number(value.max_fpl_inclusive)
        # A band starting at zero income is "Up to 400%", not "Above 0% up to 400%".
        band = f"Up to {high}%" if value.min_fpl_exclusive == 0 else f"Above {low}% up to {high}%"
        line = f"{band} of FPL: {value.discount_percent}% discount"
        return f"{line}. {value.limit}" if value.limit else line
    if isinstance(value, StateProgram):
        return f"{value.name}: {value.how_to_apply}" if value.how_to_apply.strip() else value.name
    if isinstance(value, SubmitMethod):
        return f"{_humanise(value.kind)}: {value.detail}"
    return str(value)


def _number(value: Decimal) -> str:
    """250 and 137.5, never 250.00 or 2.5E+2."""
    return format(value.normalize(), "f")


def _humanise(token: str) -> str:
    return token.replace("_", " ").capitalize()
