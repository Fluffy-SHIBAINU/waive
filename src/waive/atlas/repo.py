"""Database access for the atlas: hospitals, sources, sheet versions, review items."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from waive.atlas.schema import HospitalRef, ProcedureSheet, SheetStatus, SourceDoc
from waive.config import Settings
from waive.db import AtlasHoldRow, HospitalRow, ReviewItemRow, SheetRow, SourceDocRow

HOSPITAL_FIELDS = (
    "name",
    "address",
    "city",
    "state",
    "zip",
    "phone",
    "hospital_type",
    "ownership",
    "website_domain",
    "domain_confidence",
    "system",
)

# Fictional hospitals seeded by `waive demo seed` (St. Example Medical Center). They stay in the
# database so the phone demo works, but public exports, reports and the atlas list skip them.
DEMO_CCNS: frozenset[str] = frozenset({"229999"})


def is_demo(ccn: str) -> bool:
    return ccn in DEMO_CCNS


def upsert_hospital(session: Session, data: dict[str, Any]) -> HospitalRow:
    row = session.get(HospitalRow, data["ccn"]) or HospitalRow(ccn=data["ccn"])
    for field in HOSPITAL_FIELDS:
        if field in data:
            setattr(row, field, data[field])
    session.add(row)
    session.flush()
    return row


def get_hospital(session: Session, ccn: str) -> HospitalRow | None:
    return session.get(HospitalRow, ccn)


def lock_hospital(session: Session, ccn: str) -> HospitalRow | None:
    """The hospital's row read afresh and locked until the transaction ends (FOR UPDATE on
    PostgreSQL; SQLite has one writer at a time anyway), so two admin actions on one hospital run
    one after the other: a double click cannot publish the same sheet version twice."""
    query = (
        select(HospitalRow)
        .where(HospitalRow.ccn == ccn)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return session.scalars(query).first()


def list_hospitals(
    session: Session, state: str | None = None, missing_domain: bool = False
) -> list[HospitalRow]:
    query = select(HospitalRow).order_by(HospitalRow.name)
    if state:
        query = query.where(HospitalRow.state == state.upper())
    if missing_domain:
        query = query.where(HospitalRow.website_domain.is_(None))
    return list(session.scalars(query))


def siblings_on_domain(session: Session, domain: str, ccn: str) -> list[HospitalRow]:
    """The other registry hospitals whose website is `domain` (a health system's members), by CCN."""
    query = (
        select(HospitalRow)
        .where(HospitalRow.website_domain == domain, HospitalRow.ccn != ccn)
        .order_by(HospitalRow.ccn)
    )
    return list(session.scalars(query))


def link_source(session: Session, ccn: str, source_id: str) -> None:
    """Attach a stored document to another hospital (a system policy shared by its members)."""
    hospital = session.get(HospitalRow, ccn)
    row = session.get(SourceDocRow, source_id)
    if hospital is not None and row is not None and hospital not in row.hospitals:
        row.hospitals.append(hospital)
        session.flush()


def hospital_ref(row: HospitalRow) -> HospitalRef:
    return HospitalRef(
        ccn=row.ccn,
        name=row.name,
        city=row.city,
        state=row.state,
        zip=row.zip,
        phone=row.phone,
        ownership=row.ownership,
        website_domain=row.website_domain,
        system=row.system,
    )


def save_source(session: Session, doc: SourceDoc, text: str, ccn: str) -> SourceDocRow:
    row = session.get(SourceDocRow, doc.id)
    if row is None:
        # PostgreSQL refuses NUL characters in text, and a few fetched PDFs carry them; `sha256`
        # stays the hash of what was fetched, so a refresh still sees an unchanged document.
        row = SourceDocRow(
            id=doc.id,
            kind=doc.kind.value,
            url=doc.url,
            title=doc.title.replace("\x00", "") if doc.title else doc.title,
            fetched_on=doc.fetched_on,
            sha256=doc.sha256,
            effective_date=doc.effective_date,
            text=text.replace("\x00", ""),
        )
        session.add(row)
    hospital = session.get(HospitalRow, ccn)
    if hospital is not None and hospital not in row.hospitals:
        row.hospitals.append(hospital)
    session.flush()
    return row


def source_doc(row: SourceDocRow) -> SourceDoc:
    return SourceDoc(
        id=row.id,
        kind=row.kind,
        url=row.url,
        title=row.title,
        fetched_on=row.fetched_on,
        sha256=row.sha256,
        effective_date=row.effective_date,
    )


def sources_for(session: Session, ccn: str) -> list[tuple[SourceDoc, str]]:
    hospital = session.get(HospitalRow, ccn)
    if hospital is None:
        return []
    return [(source_doc(row), row.text) for row in hospital.sources]


def latest_sheet(session: Session, ccn: str) -> tuple[ProcedureSheet, SheetRow] | None:
    row = session.scalars(
        select(SheetRow).where(SheetRow.ccn == ccn).order_by(SheetRow.version.desc()).limit(1)
    ).first()
    if row is None:
        return None
    return ProcedureSheet.model_validate(row.body), row


def published_sheet(session: Session, ccn: str) -> tuple[ProcedureSheet, SheetRow] | None:
    """The hospital's sheet as seniors, caregivers and the public may use it: the newest version
    when it is published, else None (audit rules-correctness-9). A held newest version is still
    being checked, and when it follows a published one it withdrew it (another hospital's
    website, a failed place or website check, fields the current rules reject), so the older
    version is not offered either. Admin pages and the pipeline read `latest_sheet`."""
    found = latest_sheet(session, ccn)
    if found is None or found[0].status is not SheetStatus.PUBLISHED:
        return None
    return found


def open_hold(session: Session, ccn: str) -> AtlasHoldRow | None:
    """The hospital's hold from `waive atlas hold` while it lasts, else None (atlas/holds.py)."""
    query = select(AtlasHoldRow).where(AtlasHoldRow.ccn == ccn, AtlasHoldRow.released_at.is_(None))
    return session.scalars(query.order_by(AtlasHoldRow.id.desc()).limit(1)).first()


def intended_sheet(session: Session, ccn: str) -> tuple[ProcedureSheet, SheetRow] | None:
    """`latest_sheet` for writers that carry the newest version forward with its status (an
    overlay, the reported documents, `recheck --withdraw`): a version a hold or a person's check
    kept from being published reads as published, so their next version is blocked too, not
    taken for one the pipeline held, and release or approve can publish it."""
    found = latest_sheet(session, ccn)
    hold = open_hold(session, ccn)
    blocked = hold is not None and found is not None and hold.blocked_version == found[1].version
    if found is not None and (blocked or awaiting_check(session, ccn) is not None):
        return found[0].model_copy(update={"status": SheetStatus.PUBLISHED}), found[1]
    return found


# The open review item that keeps a version a person must compare with the policy text before it
# is published (WAIVE_REVIEW_REQUIRED_STATES), detail {version, reason}: `holds.approve_sheet`
# resolves it with who checked and when, and publishes that version.
PERSON_CHECK = "person_check"
PERSON_CHECK_REASON = (
    "a person must compare this version with the hospital's policy text before it is published "
    "(waive atlas approve --ccn ... --checked-by-kind person|ai --by ...)"
)


def second_check(session: Session, ccn: str, version: int | None = None) -> dict[str, Any] | None:
    """The newest second check that published a version of the hospital (a resolved
    `person_check` item): who or what checked, the model and evidence of an AI reviewer, the
    date, the version it checked and the version it published. With `version`, only the check
    that published exactly that version: any later write (a correction, a rebuild, an import)
    makes a new version no one has checked, and the label goes until a new approve. Every
    check stays in the history (the review items)."""
    query = (
        select(ReviewItemRow)
        .where(
            ReviewItemRow.ccn == ccn,
            ReviewItemRow.kind == PERSON_CHECK,
            ReviewItemRow.status == "resolved",
        )
        .order_by(ReviewItemRow.id.desc())
    )
    for item in session.scalars(query):
        detail = item.detail or {}
        if version is not None and detail.get("published_version") != version:
            return None  # the newest check covered another version
        if detail.get("checked_by"):
            return {
                # Approved before the kind was recorded: a person's name (--by was a name).
                "kind": detail.get("checked_by_kind") or "person",
                "by": detail["checked_by"],
                "model": detail.get("model"),
                "evidence": detail.get("evidence"),
                "date": detail.get("checked_on") or str(detail.get("checked_at", ""))[:10],
                "version": detail.get("version"),
                "published_version": detail.get("published_version"),
            }
    return None


def second_check_line(check: dict[str, Any]) -> str:
    """The plain line the atlas page shows for it."""
    if check["kind"] == "ai":
        return f"Second check by an AI reviewer ({check['model']}), {check['date']}"
    return f"Second check by {check['by']}, {check['date']}"


def review_required(state: str) -> bool:
    """Whether a person compares `state`'s new sheet versions with the policy text before they
    are published (WAIVE_REVIEW_REQUIRED_STATES, read on every write so a restart applies it)."""
    states = Settings().review_required_states.split(",")
    return state.upper() in {code.strip().upper() for code in states if code.strip()}


def needs_person_check(sheet: ProcedureSheet, checked_by: str | None) -> bool:
    """A version that would be published with no person behind it (`checked_by`: only
    `holds.approve_sheet` and `waive atlas correct` pass one), of a hospital in a review-required
    state. The fictional demo hospital is exempt: the phone demo publishes it."""
    return (
        sheet.status is SheetStatus.PUBLISHED
        and not (checked_by or "").strip()
        and not is_demo(sheet.hospital.ccn)
        and review_required(sheet.hospital.state)
    )


def awaiting_check(session: Session, ccn: str) -> ReviewItemRow | None:
    """The open `person_check` item of the hospital's newest version while that version is held
    for it alone, else None."""
    found = latest_sheet(session, ccn)
    if found is None or found[1].status != SheetStatus.HELD.value:
        return None
    items = open_review_items(session, ccn=ccn, kind=PERSON_CHECK)
    return next((i for i in items if (i.detail or {}).get("version") == found[1].version), None)


def ask_person_check(session: Session, ccn: str, version: int) -> None:
    """Keep `version` for a person's check: one open item names it; older open ones, which name
    a version that is no longer the newest, are dismissed."""
    for item in open_review_items(session, ccn=ccn, kind=PERSON_CHECK):
        if (item.detail or {}).get("version") == version:
            return
        item.status = "dismissed"
    add_review_item(session, ccn, PERSON_CHECK, {"version": version, "reason": PERSON_CHECK_REASON})


def drop_person_checks(session: Session, ccn: str) -> None:
    """The newest version no longer waits for a person's check (published, or held for another
    reason): its open items are dismissed, so approve publishes nothing."""
    for item in open_review_items(session, ccn=ccn, kind=PERSON_CHECK):
        item.status = "dismissed"
    session.flush()


def add_sheet_version(
    session: Session,
    sheet: ProcedureSheet,
    diff: dict[str, Any] | None,
    *,
    checked_by: str | None = None,
) -> SheetRow:
    """Every sheet version is written here. A hospital on hold never gets a published one: it is
    stored held and the hold notes it as blocked, whichever path wrote it (a build, a refresh, a
    rebuild, an import, publish-reported, the admin console). Nor does a hospital in a
    review-required state unless a person stands behind the version (`needs_person_check`): it
    is stored held with an open `person_check` item until `waive atlas approve`."""
    hold = open_hold(session, sheet.hospital.ccn)
    blocked = hold is not None and sheet.status is SheetStatus.PUBLISHED
    gated = not blocked and needs_person_check(sheet, checked_by)
    if blocked or gated:
        sheet = sheet.model_copy(update={"status": SheetStatus.HELD})
    row = SheetRow(
        ccn=sheet.hospital.ccn,
        version=sheet.version,
        status=sheet.status.value,
        body=sheet.model_dump(mode="json"),
        diff=diff,
    )
    session.add(row)
    session.flush()
    if hold is not None:
        hold.blocked_version = row.version if blocked else None
    if gated:
        ask_person_check(session, row.ccn, row.version)
    else:
        drop_person_checks(session, row.ccn)
    return row


def list_latest_sheets(session: Session, state: str) -> list[ProcedureSheet]:
    sheets = []
    for hospital in list_hospitals(session, state=state):
        found = latest_sheet(session, hospital.ccn)
        if found is not None:
            sheets.append(found[0])
    return sheets


def add_review_item(
    session: Session, ccn: str | None, kind: str, detail: dict[str, Any]
) -> ReviewItemRow:
    row = ReviewItemRow(ccn=ccn, kind=kind, detail=detail)
    session.add(row)
    session.flush()
    return row


def open_review_items(
    session: Session, ccn: str | None = None, kind: str | None = None
) -> list[ReviewItemRow]:
    query = select(ReviewItemRow).where(ReviewItemRow.status == "open")
    if ccn:
        query = query.where(ReviewItemRow.ccn == ccn)
    if kind:
        query = query.where(ReviewItemRow.kind == kind)
    return list(session.scalars(query.order_by(ReviewItemRow.id)))


def review_items_of_kind(session: Session, ccn: str, kind: str) -> list[ReviewItemRow]:
    """A hospital's review items of one kind, open or not, oldest first."""
    query = select(ReviewItemRow).where(ReviewItemRow.ccn == ccn, ReviewItemRow.kind == kind)
    return list(session.scalars(query.order_by(ReviewItemRow.id)))


def review_items_since(session: Session, ccn: str, since: datetime | None) -> list[ReviewItemRow]:
    """A hospital's review items, open or not, filed after `since` (all of them for None), oldest
    first."""
    query = select(ReviewItemRow).where(ReviewItemRow.ccn == ccn)
    if since is not None:
        query = query.where(ReviewItemRow.created_at > since)
    return list(session.scalars(query.order_by(ReviewItemRow.id)))


def set_review_status(session: Session, item_id: int, status: str) -> ReviewItemRow:
    row = session.get(ReviewItemRow, item_id)
    if row is None:
        raise KeyError(item_id)
    row.status = status
    session.flush()
    return row


def sheet_versions(session: Session, ccn: str) -> list[SheetRow]:
    """Every stored version of a hospital's sheet, newest first, each with its stored diff."""
    query = select(SheetRow).where(SheetRow.ccn == ccn).order_by(SheetRow.version.desc())
    return list(session.scalars(query))


def ccns_with_sheets(session: Session) -> set[str]:
    """Hospitals that have at least one stored sheet version (any status)."""
    return set(session.scalars(select(SheetRow.ccn).distinct()))


def touch_source(session: Session, source_id: str, fetched_on: date) -> None:
    """A re-fetch found the same content: record when, so staleness resets without a new sheet
    version (sheet versions only change when a value changes)."""
    row = session.get(SourceDocRow, source_id)
    if row is not None:
        row.fetched_on = fetched_on
        session.flush()


def unlink_source(session: Session, ccn: str, source_id: str) -> None:
    """Detach a superseded document from a hospital. The row stays: older sheet versions cite it."""
    hospital = session.get(HospitalRow, ccn)
    row = session.get(SourceDocRow, source_id)
    if hospital is not None and row is not None and hospital in row.hospitals:
        row.hospitals.remove(hospital)
        session.flush()
