"""`waive atlas correct`: the quote and source under a published value replaced, the value
unchanged, only when the new quote is in the stored source word for word and passes the recheck
(atlas/corrections.py, docs/runbooks/atlas-quote-corrections-2026-11-27.md)."""

import hashlib
import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from waive.atlas import repo
from waive.atlas.corrections import (
    CorrectionRefused,
    apply_corrections,
    corrections_file,
    load_corrections,
)
from waive.atlas.holds import hold
from waive.atlas.schema import (
    Cited,
    Contacts,
    DiscountTier,
    Eligibility,
    ProcedureSheet,
    SheetStatus,
    SourceDoc,
    SourceKind,
    TierScope,
)
from waive.atlas.scout import source_id_for
from waive.cli import app
from waive.db import SourceDocRow, init_db, make_engine, session_scope

from tests.unit.test_publish_public import skip_without
from tests.unit.test_web_app import make_client
from tests.unit.test_web_atlas import REAL_HOSPITAL, seed

TODAY = date(2026, 11, 28)
POLICY_URL = "https://www.example.org/real-general/financial-assistance-policy.pdf"
HSN = (
    "generally provides payment for certain Medically Necessary Services provided to uninsured "
    "patients whose household income is equal to or less than 150% of the Federal Poverty Income "
    "Guidelines"
)
EXHIBIT_ROW = "0%-150% 100% 100%"
EFFECTIVE = "FINANCIAL ASSISTANCE PROGRAM Effective Date 1/1/2026"
OLD_TEXT = (
    "Real General Hospital Financial Assistance Policy. Effective Date 1/1/2025.\n"
    f"Health Safety Net - Primary {HSN}.\n"
    "Questions about financial assistance: call 508-555-0100.\n"
)
NEW_TEXT = (
    OLD_TEXT.replace("1/1/2025", "1/1/2026")
    + f"EXHIBIT 1\n{EFFECTIVE}\nIncome as a percentage of Federal Poverty Income Guidelines\n"
    f"{EXHIBIT_ROW}\n"
)
CHINESE = (
    "慈善医疗：根据这项政策，本医院将以 100%的折扣向家庭总收入在目前 FPL 的 150%或以下的病人提供护理。"
    * 3
)


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


OLD_ID, NEW_ID = source_id_for("fap", sha(OLD_TEXT)), source_id_for("fap", sha(NEW_TEXT))


def doc(source_id: str, text: str, url: str = POLICY_URL) -> SourceDoc:
    return SourceDoc(
        id=source_id,
        kind=SourceKind.HOSPITAL_WEB,
        url=url,
        title="Financial assistance policy (pdf)",
        fetched_on=date(2026, 10, 2),
        sha256=sha(text),
    )


def cite(value, quote: str, source_id: str = OLD_ID) -> dict:
    return {"value": value, "quote": quote, "source_id": source_id, "checked_on": date(2026, 10, 2)}


def seeded(engine):
    """Real General, published at version 1 with free care to 150% quoted from the Health Safety
    Net sentence of its stored policy."""
    init_db(engine)
    with session_scope(engine) as session:
        row = repo.upsert_hospital(session, REAL_HOSPITAL)
        repo.save_source(session, doc(OLD_ID, OLD_TEXT), OLD_TEXT, row.ccn)
        sheet = ProcedureSheet(
            hospital=repo.hospital_ref(row),
            version=1,
            status=SheetStatus.PUBLISHED,
            eligibility=Eligibility(free_care_max_fpl=Cited[Decimal](**cite(Decimal(150), HSN))),
            contacts=Contacts(
                phone=Cited[str](**cite("508-555-0100", "financial assistance: call 508-555-0100"))
            ),
            sources=[doc(OLD_ID, OLD_TEXT)],
        )
        repo.add_sheet_version(session, sheet, None)
    return engine


@pytest.fixture
def engine():
    return seeded(make_engine("sqlite+pysqlite:///:memory:"))


def corrections_json(tmp_path, source=None, **entry):
    """A corrections file for Real General: by default the Exhibit row, from a policy downloaded
    and pinned by the hash of its text."""
    data = {
        "checked_on": "2026-11-27",
        "sources": {
            "policy": {
                "type": "policy body",
                "title": "Real General Financial Assistance Policy",
                "url": POLICY_URL,
                "effective_date": "2026-01-01",
                "effective_quote": EFFECTIVE,
                **(source or {"sha256": sha(NEW_TEXT)}),
            }
        },
        "corrections": [
            {
                "ccn": "220031",
                "hospital": "REAL GENERAL HOSPITAL",
                "field": "eligibility.free_care_max_fpl",
                "value": "150",
                "was": HSN,
                "quote": EXHIBIT_ROW,
                "source": "policy",
                **entry,
            }
        ],
    }
    path = tmp_path / "corrections-test.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class Downloads:
    def __init__(self, text: str | None = NEW_TEXT) -> None:
        self.text, self.urls = text, []

    def __call__(self, url: str, domain: str | None) -> str | None:
        self.urls.append((url, domain))
        return self.text


def correct(engine, path, fetch=None, ccns=None):
    with session_scope(engine) as session:
        return apply_corrections(session, load_corrections(path), TODAY, fetch or Downloads(), ccns)


def newest(engine):
    with session_scope(engine) as session:
        return repo.latest_sheet(session, "220031")


def test_a_quote_only_correction_writes_a_version_with_the_new_quote_and_source(engine, tmp_path):
    downloads = Downloads()
    lines = correct(engine, corrections_json(tmp_path), downloads)

    assert downloads.urls == [(POLICY_URL, "example.org")]  # kept to the hospital's own site
    assert lines == [
        "220031 REAL GENERAL HOSPITAL: version 1 published -> version 2 published",
        "  eligibility.free_care_max_fpl: 150 (value unchanged)",
        f'    before: "{HSN}" [{OLD_ID}]',
        f'    after:  "{EXHIBIT_ROW}" [{NEW_ID}]',
        f"    source {NEW_ID}: Real General Financial Assistance Policy, effective 2026-01-01, "
        "fetched 2026-11-28 (downloaded in this run)",
    ]
    sheet, row = newest(engine)
    assert (sheet.version, sheet.status, row.status) == (2, SheetStatus.PUBLISHED, "published")
    free = sheet.eligibility.free_care_max_fpl
    assert (free.value, free.quote, free.source_id, free.checked_on) == (
        Decimal(150),
        EXHIBIT_ROW,
        NEW_ID,
        TODAY,
    )
    assert sheet.contacts.phone.source_id == OLD_ID  # the other fields keep their sources
    assert [source.id for source in sheet.sources] == [OLD_ID, NEW_ID]
    added = sheet.sources[1]
    assert (added.effective_date, added.fetched_on) == (date(2026, 1, 1), TODAY)
    assert row.diff == {
        "eligibility.free_care_max_fpl.quote": {"old": HSN, "new": EXHIBIT_ROW},
        "eligibility.free_care_max_fpl.source_id": {"old": OLD_ID, "new": NEW_ID},
    }
    with session_scope(engine) as session:
        stored = session.get(SourceDocRow, NEW_ID)
        assert (stored.text, stored.effective_date) == (NEW_TEXT, date(2026, 1, 1))
        assert {source.id for source, _ in repo.sources_for(session, "220031")} == {OLD_ID, NEW_ID}

    # Run again: the policy is stored now, so nothing is downloaded and nothing changes.
    again = correct(engine, corrections_json(tmp_path), Downloads(None))
    assert again[0] == "220031 REAL GENERAL HOSPITAL: version 2 published, unchanged"
    assert newest(engine)[0].version == 2


def test_a_stored_source_is_used_as_stored_and_gets_the_date_its_text_states(engine, tmp_path):
    # Mass General Brigham: the new quote is in the copy the sheet already cites, so nothing is
    # downloaded and the next refresh finds the document unchanged.
    with session_scope(engine) as session:
        session.get(SourceDocRow, OLD_ID).text = NEW_TEXT
    lines = correct(engine, corrections_json(tmp_path, source={"stored_id": OLD_ID}), Downloads())
    assert lines[4] == (
        f"    source {OLD_ID}: Financial assistance policy (pdf), effective 2026-01-01, "
        "fetched 2026-10-02 (stored)"
    )
    sheet, row = newest(engine)
    assert sheet.eligibility.free_care_max_fpl.source_id == OLD_ID
    assert [(s.id, s.effective_date) for s in sheet.sources] == [(OLD_ID, date(2026, 1, 1))]
    assert row.diff == {
        "eligibility.free_care_max_fpl.quote": {"old": HSN, "new": EXHIBIT_ROW},
        f"sources.{OLD_ID}.effective_date": {"old": None, "new": "2026-01-01"},
    }


def test_an_effective_date_the_stored_text_does_not_state_is_left_empty(engine, tmp_path):
    with session_scope(engine) as session:
        session.get(SourceDocRow, OLD_ID).text = NEW_TEXT.replace(EFFECTIVE, "EXHIBIT")
    lines = correct(engine, corrections_json(tmp_path, source={"stored_id": OLD_ID}))
    assert f'    its text does not say "{EFFECTIVE}": effective date left empty' in lines
    sheet, _ = newest(engine)
    assert (sheet.version, sheet.sources[0].effective_date) == (2, None)  # the quote still goes


@pytest.mark.parametrize(
    ("entry", "fetched", "refusal"),
    [
        ({}, NEW_TEXT + "Revised.\n", "changed since the check: its text hashes to"),
        ({}, None, f"could not download {POLICY_URL}"),
        ({"quote": "0%-200% 100% 100%"}, NEW_TEXT, "the new quote is not in"),
        ({"was": "another sentence"}, NEW_TEXT, "its quote is no longer the one the check found"),
        ({"value": "200"}, NEW_TEXT, "the field holds 150"),
        ({"hospital": "ANOTHER HOSPITAL"}, NEW_TEXT, "the file names it ANOTHER HOSPITAL"),
        # In the document word for word, but it states no free-care limit: the recheck rejects it.
        ({"quote": "Real General Hospital Financial Assistance Policy"}, NEW_TEXT, "REFUSED"),
    ],
)
def test_a_correction_that_does_not_hold_up_is_refused_and_nothing_is_written(
    engine, tmp_path, entry, fetched, refusal
):
    with pytest.raises(CorrectionRefused) as refused:
        correct(engine, corrections_json(tmp_path, **entry), Downloads(fetched))
    assert any("REFUSED" in line and refusal in line for line in refused.value.lines)
    sheet, _ = newest(engine)
    assert (sheet.version, sheet.eligibility.free_care_max_fpl.quote) == (1, HSN)
    with session_scope(engine) as session:
        assert session.get(SourceDocRow, NEW_ID) is None


def test_a_stored_source_the_hospital_does_not_have_is_refused(engine, tmp_path):
    path = corrections_json(tmp_path, source={"stored_id": "fap-0000000000000000"})
    with pytest.raises(CorrectionRefused, match="is not this hospital's stored copy"):
        correct(engine, path)


def test_one_refused_hospital_writes_nothing_for_the_others(engine, tmp_path):
    with session_scope(engine) as session:
        repo.upsert_hospital(
            session, {**REAL_HOSPITAL, "ccn": "220032", "name": "OTHER GENERAL HOSPITAL"}
        )
        repo.link_source(session, "220032", OLD_ID)
        sheet = repo.latest_sheet(session, "220031")[0]
        other = sheet.hospital.model_copy(update={"ccn": "220032", "name": "Other General"})
        repo.add_sheet_version(session, sheet.model_copy(update={"hospital": other}), None)
        hold(session, ["220032"], "rechecking", "owner", datetime(2026, 11, 27, tzinfo=UTC))
    path = corrections_json(tmp_path)
    data = json.loads(path.read_text())
    data["corrections"].append(
        {**data["corrections"][0], "ccn": "220032", "hospital": "OTHER GENERAL HOSPITAL"}
    )
    path.write_text(json.dumps(data))
    with pytest.raises(CorrectionRefused) as refused:
        correct(engine, path)
    assert refused.value.lines[-1] == (
        "220032 OTHER GENERAL HOSPITAL: REFUSED: on hold; corrections wait for "
        "`waive atlas release`"
    )
    assert newest(engine)[0].version == 1  # Real General passed, and is not written either
    # Leaving the held hospital out corrects the other one.
    assert correct(engine, path, ccns=["220031"])[0].endswith("-> version 2 published")


def test_a_translation_the_new_policy_sets_aside_is_noted_not_refused(engine, tmp_path):
    # BID Needham: the sheet quotes the Chinese policy, the only stored document that states the
    # income rules. Once the English policy is stored the Chinese one is set aside, so the next
    # recheck rejects the other field quoted from it; the free-care correction still goes in.
    chinese_id = source_id_for("fap", sha(CHINESE))
    chinese = doc(chinese_id, CHINESE, url=POLICY_URL + "?lang=zh")
    in_chinese = "家庭总收入在目前 FPL 的 150%或以下的病人提供护理"
    with session_scope(engine) as session:
        repo.unlink_source(session, "220031", OLD_ID)
        repo.save_source(session, chinese, CHINESE, "220031")
        sheet = repo.latest_sheet(session, "220031")[0]
        free = Cited[Decimal](**cite(Decimal(150), in_chinese, chinese_id))
        facilities = Cited[list[str]](**cite(["本医院"], "本医院将以 100%的折扣", chinese_id))
        sheet = sheet.model_copy(
            update={
                "version": 2,
                "eligibility": Eligibility(free_care_max_fpl=free),
                "contacts": Contacts(),
                "coverage": sheet.coverage.model_copy(update={"facilities": facilities}),
                "sources": [chinese],
            }
        )
        repo.add_sheet_version(session, sheet, None)
    lines = correct(engine, corrections_json(tmp_path, was=in_chinese))
    assert lines[-1] == (
        "220031: note: the next `waive atlas recheck` rejects coverage.facilities: quote is from "
        "a translation while an English document states the income rules"
    )
    assert newest(engine)[0].version == 3


def test_the_command_prints_before_and_after_and_a_dry_run_writes_nothing(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'local.db'}"
    monkeypatch.chdir(tmp_path)  # no .env
    monkeypatch.setenv("WAIVE_DATABASE_URL", url)
    engine = seeded(make_engine(url))
    path = corrections_json(tmp_path)
    monkeypatch.setattr("waive.cli.corrections_file", lambda name: path)

    class Downloader:
        def __init__(self, http, domain):
            pass

        def text(self, url):
            return NEW_TEXT

    monkeypatch.setattr("waive.cli.Downloader", Downloader)
    invoke = CliRunner().invoke

    dry = invoke(app, ["atlas", "correct", "test", "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert f'before: "{HSN}" [{OLD_ID}]' in dry.output
    assert f'after:  "{EXHIBIT_ROW}" [{NEW_ID}]' in dry.output
    assert dry.output.rstrip().endswith("Dry run: nothing was written.")
    with session_scope(engine) as session:
        assert repo.latest_sheet(session, "220031")[0].version == 1
        assert session.scalars(select(SourceDocRow.id)).all() == [OLD_ID]

    unknown = invoke(app, ["atlas", "correct", "test", "--ccn", "000000"])
    assert unknown.exit_code == 1
    assert "REFUSED: not in the corrections file: 000000" in unknown.output
    assert unknown.output.rstrip().endswith("Refused: nothing was written.")

    done = invoke(app, ["atlas", "correct", "test"])
    assert done.exit_code == 0, done.output
    assert done.output.rstrip().endswith("Done.")
    assert newest(engine)[0].version == 2
    engine.dispose()


def test_the_page_shows_when_the_quoted_document_took_effect():
    client, engine = make_client()
    seed(engine)  # the sample policy is stored as effective 2026-03-01
    page = client.get("/atlas/220031").text
    assert "· in effect from 2026-03-01" in page  # beside each quote from it
    assert "fetched 2026-10-02, in effect from 2026-03-01" in page  # in the list of sources
    assert client.get("/atlas/220031.json").json()["sources"][0]["effective_date"] == "2026-03-01"


def test_the_massachusetts_file_corrects_ten_free_care_quotes_and_nothing_else():
    skip_without(corrections_file("ma-2026-11-27"))
    corrections = load_corrections(corrections_file("ma-2026-11-27"))
    assert [c.ccn for c in corrections] == [
        "220077", "220016", "220065", "220030",
        "220071", "220119", "220075", "220101", "220035",
        "220083",
    ]  # fmt: skip
    # Not the three on hold, and not Sturdy (220008): that one needs a person.
    assert not {c.ccn for c in corrections} & {"220074", "220066", "221302", "220008"}
    assert {c.field for c in corrections} == {"eligibility.free_care_max_fpl"}
    assert [c.value for c in corrections] == ["150"] * 9 + ["400"]
    sources = {c.source.key: c.source for c in corrections}
    assert sources["mgb-policy"].stored_id == "fap-111a492d2aab30fc"
    assert sources["mgb-policy"].effective_date == date(2026, 1, 1)
    assert sources["baystate-policy"].effective_date == date(2026, 1, 1)
    assert sources["needham-policy"].effective_date is None  # it prints only "Revised April 2024"
    assert {c.quote for c in corrections if c.source.key == "baystate-policy"} == {EXHIBIT_ROW}


# Filling a field that is empty today (`was` null): Baystate's 151-300% band.

TIER_ROW = "151%-300% Real General Hospital 59%**"
TIER_TEXT = NEW_TEXT + f"{TIER_ROW}\n"
TIER_ID = source_id_for("fap", sha(TIER_TEXT))
BAND = {
    "min_fpl_exclusive": "150",
    "max_fpl_inclusive": "300",
    "discount_percent": 59,
    "applies_to": "gross_charges",
}


def fill_json(tmp_path, **entry):
    return corrections_json(
        tmp_path,
        source={"sha256": sha(TIER_TEXT)},
        **{"field": "eligibility.discount_tiers", "value": [BAND], "was": None, "quote": TIER_ROW}
        | entry,
    )


def test_a_correction_fills_an_empty_field_and_a_rerun_changes_nothing(engine, tmp_path):
    lines = correct(engine, fill_json(tmp_path), Downloads(TIER_TEXT))
    assert lines[:4] == [
        "220031 REAL GENERAL HOSPITAL: version 1 published -> version 2 published",
        f"  eligibility.discount_tiers: {json.dumps([BAND])} (fills an empty field)",
        "    before: empty",
        f'    after:  "{TIER_ROW}" [{TIER_ID}]',
    ]
    sheet, row = newest(engine)
    tiers = sheet.eligibility.discount_tiers
    assert (tiers.quote, tiers.source_id, tiers.checked_on) == (TIER_ROW, TIER_ID, TODAY)
    [band] = tiers.value
    assert (band.discount_percent, band.applies_to.value) == (59, "gross_charges")
    assert row.diff["eligibility.discount_tiers"] == {"old": None, "new": [BAND]}
    assert row.diff["eligibility.discount_tiers.quote"] == {"old": None, "new": TIER_ROW}
    assert sheet.eligibility.free_care_max_fpl.quote == HSN  # the other fields are untouched

    again = correct(engine, fill_json(tmp_path), Downloads(None))
    assert again[0] == "220031 REAL GENERAL HOSPITAL: version 2 published, unchanged"


@pytest.mark.parametrize(
    ("entry", "refusal"),
    [
        ({"quote": "151%-300% Real General Hospital 58%**"}, "not in fap-"),
        ({"value": [{**BAND, "discount_percent": 150}]}, "not a valid eligibility.discount_tiers"),
        (
            {"value": [BAND, {**BAND, "min_fpl_exclusive": "250", "max_fpl_inclusive": "400"}]},
            "the sheet would not be valid",
        ),
    ],
    ids=["quote-not-in-source", "bad-value", "overlapping-bands"],
)
def test_a_fill_that_does_not_hold_up_is_refused(engine, tmp_path, entry, refusal):
    with pytest.raises(CorrectionRefused) as refused:
        correct(engine, fill_json(tmp_path, **entry), Downloads(TIER_TEXT))
    assert any("REFUSED" in line and refusal in line for line in refused.value.lines)
    assert newest(engine)[0].version == 1


def test_a_fill_never_overwrites_a_value_someone_else_put_there(engine, tmp_path):
    correct(engine, fill_json(tmp_path), Downloads(TIER_TEXT))
    other = [{**BAND, "discount_percent": 60}]
    with pytest.raises(CorrectionRefused, match="the field is no longer empty"):
        correct(engine, fill_json(tmp_path, value=other), Downloads(None))


def test_the_baystate_tier_file_fills_four_bands_on_full_charges_only():
    skip_without(corrections_file("ma-baystate-tiers"))
    every = load_corrections(corrections_file("ma-baystate-tiers"))
    # Mercy is prepared only: never applied until its sheet is rebuilt (a run skips it).
    assert {c.ccn for c in every if c.prepared} == {"220066"}
    every = [c for c in every if not c.prepared]
    corrections = [c for c in every if c.field == "eligibility.discount_tiers"]
    assert [c.ccn for c in corrections] == ["220077", "220016", "220065", "220030"]
    assert {c.was for c in every} == {None}
    percents = []
    for correction in corrections:
        [band] = Cited[list[DiscountTier]](
            value=correction.value, quote=correction.quote, source_id="x", checked_on=TODAY
        ).value
        assert (band.min_fpl_exclusive, band.max_fpl_inclusive) == (150, 300)
        assert band.applies_to is TierScope.GROSS_CHARGES and band.condition is None
        percents.append(band.discount_percent)
        assert correction.quote.startswith("151%-300% Baystate Medical Center 59%**")
    assert percents == [59, 64, 64, 60]
    [source] = {c.source for c in corrections}
    assert source.sha256 == "bab34c10da4de8cf7607f55c6794eba8d59f107c2bc1e94cff5f40d7006f1192"
    assert source.effective_date == date(2026, 1, 1)
