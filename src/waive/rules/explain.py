"""Plain-language messages for seniors and caregivers (spec sections 9 and 11)."""

from waive.atlas.schema import APPROVAL_CONDITION, FOLDED_CONDITIONS
from waive.atlas.verify import SPAN_SEPARATOR, shown_quote
from waive.rules.eligibility import (
    APPROVAL_PATH,
    ASSET_WARNING,
    HELP_TIERS,
    INSURED_WARNING,
    RESIDENCY_PATH,
    STATE_FIRST_PATH,
    EligibilityResult,
    Reason,
    Tier,
    above_table,
    ruled_out,
    undecided,
)

DISCLAIMER = "This is an estimate. The hospital makes the final decision."
SHIP_PHONE = "1-877-839-2675"
# The result card's last line when help is likely: Waive fills in the hospital's form...
FORM_CLOSING = "We can fill in the form for you."
# ...except where the hospital's own program takes the state's application and needs no form of
# its own (programs.state_first): the owner's wording of 2026-11-27. The result page puts the
# policy's own line beside it (card_quotes), and the packet letter asks for that help.
STATE_FIRST_CLOSING = (
    "You apply through the state. That application also counts as your application to this "
    "hospital. Waive can write a letter asking the hospital to help you apply."
)


def _policy_line(reason: Reason) -> str | None:
    """'Policy says: "..."' for the reason's quote, unless its text already quotes it."""
    if not reason.quote or shown_quote(reason.quote) in reason.text:
        return None
    return f'Policy says: "{shown_quote(reason.quote)}"'


def card_quotes(result: EligibilityResult) -> list[str]:
    """The policy's words to sit directly under the result card, on both links: for an answer
    the patient's own reply decided, or an income above the table, what it rests on; for an
    answer that offers help, the approval line (Baystate page 10) and the line that says the
    state application counts (the last span of the state-first quote, page 12)."""
    if ruled_out(result) or undecided(result) or above_table(result):
        return [line for reason in result.reasons if (line := _policy_line(reason))]
    lines = []
    for reason in result.conditions:
        if reason.field_path == APPROVAL_PATH and (line := _policy_line(reason)):
            lines.append(line)
        if reason.field_path == STATE_FIRST_PATH and reason.quote:
            *before, last = reason.quote.split(SPAN_SEPARATOR)
            lines.append(f'Policy says: "{"\u2026 " if before else ""}{last.strip()}"')
    return lines


def folded_conditions(result: EligibilityResult) -> list[tuple[str, str | None]]:
    """The conditions folded away under the result card, each with its policy line."""
    return [
        (reason.text, _policy_line(reason))
        for reason in result.conditions
        if reason.field_path in FOLDED_CONDITIONS
    ]


def _sentence(name: str) -> str:
    """A name as a sentence end: "P.A." and "Inc." keep their period, nothing gets two."""
    return name if name.endswith(".") else name + "."


def senior_message(
    result: EligibilityResult,
    hospital_name: str,
    *,
    alone: bool = False,
    card: str = "Medicaid",
    payee: str | None = None,
    route: str = "payee_request",
) -> str:
    """`alone`: the reader holds the full link, so there is no helper to send them to; what
    comes next is on their own next page. `card` is the state's Medicaid name (NOT_OWED);
    `payee` and `route` say who sent a bill the policy does not cover (NOT_COVERED)."""
    if result.tier is Tier.NOT_OWED:
        sender = _sentence(payee) if payee else "the hospital."
        return (
            "This bill is likely not yours to pay. "
            f"The law protects people with a {card} or QMB card from it. "
            f"We make a letter that tells {sender[:-1]} to cancel it."
        )
    if result.tier is Tier.NOT_COVERED:
        who = _sentence(payee or "another business")
        if route == "ship":
            return (
                f"{hospital_name}'s policy likely does not cover this bill. "
                f"It comes from an ambulance service, {who} "
                f"Call SHIP, the free Medicare help line, at {SHIP_PHONE}. "
                "They can appeal it through Medicare."
            )
        return (
            f"{hospital_name}'s policy likely does not cover this bill. "
            f"It comes from {who} "
            "Ask them for their own financial assistance. "
            "We make that letter for you."
        )
    if ruled_out(result):
        # The condition the answer does not meet, then the routes that remain: never a word on
        # help elsewhere being refused.
        return " ".join([*(reason.text for reason in result.reasons), *result.warnings])
    if undecided(result):
        lines = ["We can't tell yet.", *(reason.text for reason in result.reasons)]
        return " ".join([*lines, *result.warnings])
    if above_table(result):
        return result.reasons[0].text
    # The hospital's own program's conditions, each said ("may" while the county is unanswered);
    # the state-first one is said by the closing, the approval by its own line, and the folded
    # ones under the card.
    unsaid = {STATE_FIRST_PATH, APPROVAL_PATH, *FOLDED_CONDITIONS}
    conditions = [c.text for c in result.conditions if c.field_path not in unsaid]
    closing = STATE_FIRST_CLOSING if result.state_first else FORM_CLOSING
    if ASSET_WARNING in result.warnings:
        # A condition the person can check (savings), said beside every answer that offers help.
        closing = f"{ASSET_WARNING} {closing}"
    sure = not result.unanswered  # every condition Waive asks about is answered
    if result.needs_approval and result.tier in HELP_TIERS:
        # The hospital gives final approval: say what its table shows for people who qualify,
        # never how likely help is (Waive cannot know the state's decision that comes first).
        lines = [_table_line(result), "That is for people who qualify for its own program."]
        if result.limit:
            lines.append(result.limit)
        if INSURED_WARNING in result.warnings:
            lines += [
                "Your insurance paid part of this bill.",
                "So this discount likely does not lower what you owe.",
            ]
        return " ".join([*lines, APPROVAL_CONDITION, *conditions, closing])
    if result.tier is Tier.FREE and result.conditions:
        return " ".join(
            [
                "Good news. You may not have to pay this bill.",
                f"{hospital_name} gives free care to people like you."
                if sure
                else f"{hospital_name} may give you free care.",
                *conditions,
                closing,
            ]
        )
    if result.tier is Tier.FREE:
        return (
            "Good news. You may not have to pay this bill. "
            f"{hospital_name} gives free care to people like you. "
            f"{closing}"
        )
    if result.tier is Tier.DISCOUNT and result.conditions and sure and not result.limit:
        return " ".join(
            [
                f"Good news. You likely get {result.discount_percent}% off this bill.",
                f"{hospital_name} gives discounts to people like you.",
                *conditions,
                closing,
            ]
        )
    if result.tier is Tier.DISCOUNT and (result.limit or result.conditions):
        # The band may not reduce what this person owes (full charges only, or a condition):
        # never "off this bill", and the limit is said in the policy's own terms.
        lines = [f"{hospital_name} may give you a {result.discount_percent}% discount."]
        if result.limit:
            lines.append(result.limit)
        if INSURED_WARNING in result.warnings:
            lines += [
                "Your insurance paid part of this bill.",
                "So this discount likely does not lower what you owe.",
            ]
        return " ".join([*lines, *conditions, closing])
    if result.tier is Tier.DISCOUNT:
        return (
            f"Good news. You likely get {result.discount_percent}% off this bill. "
            f"{hospital_name} gives discounts to people like you. "
            f"{closing}"
        )
    if result.tier is Tier.ASSISTANCE:
        # The policy states who can get help, not how much: never promise free care here.
        return " ".join(
            [
                "Good news. You can likely get help with this bill."
                if sure
                else "Good news. You may get help with this bill.",
                f"{hospital_name} decides how much help you get.",
                *conditions,
                closing,
            ]
        )
    if result.tier is Tier.NOT_ELIGIBLE:
        follow_up = (
            "The next page shows the details we used."
            if alone
            else "Your helper can look at other options with you."
        )
        return f"This bill likely does not qualify under {hospital_name}'s rules. {follow_up}"
    if result.tier is Tier.NEEDS_INFO:
        follow_up = "You can add it on the next page." if alone else "Your helper will ask you."
        return f"We need one more thing to check this bill. {follow_up}"
    return f"We are still learning {hospital_name}'s rules. We will tell you soon."


def _table_line(result: EligibilityResult) -> str:
    if result.tier is Tier.FREE:
        return "At your income, the hospital's table shows 100% help with charges."
    if result.tier is Tier.DISCOUNT:
        return f"At your income, the hospital's table shows a {result.discount_percent}% discount."
    return "At your income, the hospital's policy offers help."


def caregiver_summary(result: EligibilityResult, hospital_name: str) -> str:
    # A limited band, or the county unanswered: "Possible". The conditions a person can check
    # (where they live, other coverage) are listed below either way. Where the hospital gives
    # final approval, the headline says what its table shows, for people who qualify.
    likely = not (result.limit or result.unanswered)
    if result.needs_approval and result.tier in HELP_TIERS:
        shows = {
            Tier.FREE: "100% help with charges",
            Tier.DISCOUNT: f"a {result.discount_percent}% discount",
        }.get(result.tier, "help")
        headline = f"{hospital_name}'s table shows {shows} at this income, for people who qualify"
    elif above_table(result):
        headline = f"{hospital_name}'s table has no row at this income"
    else:
        headline = _headline(result, hospital_name, likely)
    at = (
        result.tier is Tier.NOT_COVERED
        or ruled_out(result)
        or above_table(result)
        or (result.needs_approval and result.tier in HELP_TIERS)
    )
    lines = [f"{headline}." if at else f"{headline} at {hospital_name}."]
    for reason in (*result.reasons, *result.conditions):
        lines.append(reason.text)
        if line := _policy_line(reason):
            lines.append(line)
    if result.missing:
        lines.append("Still needed: " + ", ".join(result.missing) + ".")
    lines.extend(result.warnings)
    lines.append(DISCLAIMER)
    return "\n".join(lines)


def _headline(result: EligibilityResult, hospital_name: str, likely: bool) -> str:
    return {
        Tier.FREE: "Likely free care" if likely else "Possible free care",
        Tier.DISCOUNT: f"{'Likely' if likely else 'Possible'} {result.discount_percent}% discount",
        Tier.ASSISTANCE: f"{'Likely' if likely else 'Possibly'} eligible for assistance",
        Tier.NOT_OWED: "Likely not owed at all (QMB or Medicaid cost-sharing protection)",
        Tier.NOT_COVERED: f"Likely not covered by {hospital_name}'s policy",
        Tier.NOT_ELIGIBLE: _ruled_out_headline(result, hospital_name)
        if ruled_out(result)
        else "Likely not eligible",
        Tier.NEEDS_INFO: "We can't tell yet" if undecided(result) else "More information needed",
        Tier.UNKNOWN: "Policy not yet known",
    }[result.tier]


def _ruled_out_headline(result: EligibilityResult, hospital_name: str) -> str:
    if any(reason.field_path == RESIDENCY_PATH for reason in result.reasons):
        return f"Outside the area of {hospital_name}'s own program"
    return f"{hospital_name}'s own program may not be available to people who can get job coverage"
