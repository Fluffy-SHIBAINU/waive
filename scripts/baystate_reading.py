"""The builder's reading of Baystate's four sheets, for comparison with an independent reading
(docs/reviews/baystate-builder-reading-2026-11-27.md). Generated, never written by hand:

- each hospital's sheet is built from the two corrections files Waive ships
  (corrections-ma-2026-11-27: the free-care quote; corrections-ma-baystate-tiers: the band, the
  counties, state first, the coverage exclusion), as `waive atlas correct` writes them;
- each quote's page is found in the policy's page-marked text (`=====PAGE n=====` lines), with
  the same word-for-word match `waive atlas correct` uses (verify.quote_found);
- the worked cases run through evaluate_eligibility and the messages the result card, the check
  page and the packet print (rules/explain.py).

Only the sheet fields the corrections files fill are built: the live sheets hold others
(presumptive programs, documents, contacts) that none of these cases reach. No patient data,
no network, no database.

    uv run python scripts/baystate_reading.py --pages <page-marked policy text> \\
        --out docs/reviews/baystate-builder-reading-2026-11-27.md
"""

import argparse
import json
import re
from decimal import Decimal
from pathlib import Path

from waive.atlas.corrections import corrections_file, load_corrections
from waive.atlas.schema import ProcedureSheet
from waive.atlas.scout import source_id_for
from waive.atlas.verify import SPAN_SEPARATOR, quote_found, shown_quote
from waive.rules.coverage import cost_sharing_result, medicaid_name
from waive.rules.eligibility import Household, evaluate_eligibility
from waive.rules.explain import card_quotes, caregiver_summary, senior_message
from waive.web.plain import field_label, plain_lines

CCNS = ("220077", "220016", "220065", "220030")
# The 2026 poverty guideline for a household of two (rules/data/fpl_2026.json).
GUIDELINE_2 = Decimal(21640)
CASES = [
    ("1", "Hampden County, 120%, no coverage", 120, "Hampden", "no", None),
    ("2", "Hampden County, 200%, no coverage", 200, "Hampden", "no", None),
    (
        "3",
        "Suffolk County, 120%: answers 'Another county or another state'",
        120,
        "other",
        "no",
        None,
    ),
    ("4", "Not sure of the county, 120%", 120, "unsure", "no", None),
    (
        "5",
        "Hampden County, 200%, on Medicare; the photo of the bill shows a Medicare payment",
        200,
        "Hampden",
        "no",
        True,
    ),
    (
        "6",
        "Hampden County, 120%, can get coverage through a spouse's job: answers Yes",
        120,
        "Hampden",
        "yes",
        None,
    ),
    ("7", "Hampden County, 120%, job coverage available: Yes", 120, "Hampden", "yes", None),
    ("8", "Hampden County, 120%, job coverage: I'm not sure", 120, "Hampden", "unsure", None),
    # The full-text second read's two cases this set lacked, and its 320% case.
    (
        "9",
        "Hampden County, 120%, approved for MassHealth, a balance MassHealth did not pay: "
        "answers 'Yes, MassHealth' to the card question",
        120,
        "Hampden",
        "no",
        None,
    ),
    (
        "10",
        "Hampden County, exactly 150%, privately insured (a plan bought on their own, not "
        "through a job), a co-insurance balance; the photo of the bill shows the insurance payment",
        150,
        "Hampden",
        "no",
        True,
    ),
    ("11", "Hampden County, 320%, no coverage", 320, "Hampden", "no", None),
]
# Waive asks "Do you have MassHealth or a QMB card?"; Yes answers the case by federal law (the
# cost-sharing letter), before the hospital's policy is read (cases/service.py).
MASSHEALTH = {"9"}
ANSWER = {
    "no": "No",
    "yes": "Yes",
    "unsure": "I'm not sure",
    "other": "Another county or another state",
}


def pages_of(path: Path) -> dict[int, str]:
    text = path.read_text(encoding="utf-8")
    parts = re.split(r"=====PAGE (\d+)=====", text)
    return {int(number): body for number, body in zip(parts[1::2], parts[2::2], strict=True)}


def page_numbers(quote: str, pages: dict[int, str]) -> str:
    """The page of each span of the quote, where the span is found word for word."""
    found = []
    for span in quote.split(SPAN_SEPARATOR):
        hits = [number for number, body in pages.items() if quote_found(span.strip(), body)]
        found.append(str(hits[0]) if len(hits) == 1 else f"not found on one page ({hits})")
    return ", ".join(dict.fromkeys(found))


def sheets() -> dict[str, ProcedureSheet]:
    """The four sheets' fields as the two corrections files write them."""
    entries = [
        c
        for name in ("ma-2026-11-27", "ma-baystate-tiers")
        for c in load_corrections(corrections_file(name))
        if c.ccn in CCNS
    ]
    checked = json.loads(corrections_file("ma-baystate-tiers").read_text())["checked_on"]
    [spec] = {c.source for c in entries}
    source = {
        "id": source_id_for("fap", spec.sha256),
        "kind": "hospital_web",
        "url": spec.url,
        "title": spec.title,
        "fetched_on": checked,
        "sha256": spec.sha256,
        "effective_date": spec.effective_date.isoformat(),
    }
    built = {}
    for ccn in CCNS:
        name = next(c.hospital for c in entries if c.ccn == ccn)
        body = {
            "hospital": {
                "ccn": ccn,
                "name": name,
                "city": "",
                "state": "MA",
                "zip": "",
                "ownership": "",
            },
            "version": 1,
            "status": "published",
            "eligibility": {},
            "programs": {},
            "apply": {},
            "sources": [source],
        }
        for c in (c for c in entries if c.ccn == ccn):
            section, field = c.field.split(".")
            body[section][field] = {
                "value": c.value,
                "quote": c.quote,
                "source_id": source["id"],
                "checked_on": checked,
            }
        built[ccn] = ProcedureSheet.model_validate(body)
    return built


def values(sheet: ProcedureSheet, pages: dict[int, str]) -> list[str]:
    [source] = sheet.sources
    lines = [
        f"### {sheet.hospital.ccn} {sheet.hospital.name}",
        "",
        f"Source: {source.title}, `{source.id}`, in effect from {source.effective_date}.",
        "",
        "| Field | Value | Plain words Waive shows | Quote (exact) | Page | In effect from |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for path, cited in sheet.field_paths():
        value = json.dumps(cited.model_dump(mode="json")["value"], ensure_ascii=False)
        plain = " / ".join(plain_lines(cited.value, path))
        quote = (cited.quote or "").replace("|", "\\|")  # a two-span quote's " || " in a table
        lines.append(
            f"| {field_label(path)} (`{path}`) | `{value}` | {plain} | "
            f'"{quote}" | {page_numbers(cited.quote or "", pages)} | {source.effective_date} |'
        )
        if path == "eligibility.discount_tiers":
            top = max(tier.max_fpl_inclusive for tier in cited.value)
            lines.append(
                f"| Top limit (not stored: the top of the table) | `{top}` | Above {top}% of the "
                f"poverty level the evaluator says the policy helps up to {top}%. | the band's "
                f"quote | {page_numbers(cited.quote or '', pages)} | {source.effective_date} |"
            )
    return lines


def cases(sheet: ProcedureSheet) -> list[str]:
    name = sheet.hospital.name
    lines = []
    for number, label, percent, county, employer, insured in CASES:
        income = GUIDELINE_2 * percent / 100
        household = Household(2, income, "MA", county=county, employer=employer, insured=insured)
        if number in MASSHEALTH:
            result = cost_sharing_result()
            words = {"card": medicaid_name("MA")}
        else:
            result = evaluate_eligibility(sheet, household)
            words = {}
        summary = caregiver_summary(result, name).split("\n")
        lines += [
            f"### Case {number}: {label}",
            "",
            f"- Household of 2, income ${income:,.0f} a year ({percent}% of the poverty level)"
            + (": MassHealth card answered Yes." if number in MASSHEALTH else "."),
            f"- County answer: {ANSWER.get(county, county + ' County')}. Job coverage answer: "
            f"{ANSWER[employer]}. Insurance seen on the bill: "
            f"{'yes' if insured else 'not known (a typed bill)'}.",
            f"- Tier: `{result.tier.value}`.",
            f"- Headline (check page; the packet when the answer offers help): {summary[0]}",
            f"- Result card (as read aloud): {senior_message(result, name, alone=True, **words)}",
        ]
        for quote in card_quotes(result):
            lines.append(f"- Directly under the card: {quote}")
        lines.append("- Check page lines:")
        lines += [f"  - {line}" for line in summary[1:]]
        lines.append("")
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--pages", type=Path, required=True, help="Page-marked policy text")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    pages = pages_of(args.pages)
    built = sheets()
    lines = [
        "# Baystate: the builder's reading (generated)",
        "",
        "Generated by `scripts/baystate_reading.py` from the two corrections files Waive ships "
        "and the BH Hospitals Financial Assistance Policy's page-marked text. Nothing here is "
        "written by hand. It holds no patient data: the cases are made-up households.",
        "",
        "Pages are the policy's page markers; a quote in two spans (` || `) names both pages. "
        "Patients never see ` || `: every page shows the spans joined by an ellipsis "
        f'("{shown_quote("a || b")}").',
        "",
        "## The values each corrected sheet will hold",
        "",
    ]
    for sheet in built.values():
        lines += [*values(sheet, pages), ""]
    lines += [
        "## Worked cases at Baystate Medical Center (220077)",
        "",
        "Cases 6 and 7 render the same: the question asks about a job of the patient's own or "
        "a family member's. Case 9: Waive asks whether the patient has a MassHealth or QMB card, "
        "not whether MassHealth paid this balance; a Yes answers the case by federal law (the "
        "cost-sharing letter), and the hospital's own program is not read.",
        "",
        *cases(built["220077"]),
    ]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
