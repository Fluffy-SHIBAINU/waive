"""Public, read-only atlas pages (spec §7: open, cited, versioned).

Only published sheets are shown (audit rules-correctness-9): a hospital whose newest version is
held is "under review", with no figures, until an admin publishes it again. A hospital with no
sheet at all has a page too, which says it is not checked yet (live-site review, 2026-11-20:
445 hospitals on the list linked to a 404)."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from waive.atlas import repo
from waive.atlas.discover import domain_unconfirmed, website_page
from waive.atlas.schema import SheetStatus
from waive.atlas.skiplist import EVE_SKIP, plain_reason
from waive.db import HospitalRow, session_scope
from waive.learning.evidence import public_flag_level, slip_cases
from waive.ledger import web as ledger_web
from waive.ledger.view import ledger_json, ledger_view
from waive.rules.eligibility import program_conditions
from waive.web.deps import deps_of, render

router = APIRouter()
UNDER_REVIEW = "under_review"


def _not_checked(session, hospital: HospitalRow) -> dict[str, str | None]:
    """What the list says of a hospital with no sheet, for its own page: "not scouted" with the
    cause when the Eve agent could not build it, else "none". The newest open item gives the
    cause, as on the list."""
    items = repo.open_review_items(session, ccn=hospital.ccn, kind=EVE_SKIP)
    cause = plain_reason(str((items[-1].detail or {}).get("reason") or "")) if items else None
    return {
        "ccn": hospital.ccn,
        "name": hospital.name,
        "city": hospital.city,
        "state": hospital.state,
        "status": "not scouted" if items else "none",
        "cause": cause,
    }


def _own_website(session, hospital: HospitalRow) -> dict[str, str] | None:
    """The link to the hospital's website as the registry knows it, for the recheck notice: the
    page a person set (`waive atlas set-website`) while the domain is still its, else the `www.`
    host the website check links; None when it has none, or discovery matched it unsure and
    nobody confirmed it."""
    domain = hospital.website_domain
    if not domain or domain_unconfirmed(domain, hospital.domain_confidence):
        return None
    if page := website_page(session, hospital):
        return {"href": page, "text": page.removeprefix("https://").removesuffix("/")}
    host = domain if domain.startswith("www.") else f"www.{domain}"
    return {"href": f"https://{host}", "text": host}


def _under_review(hospital: HospitalRow) -> dict[str, str]:
    """What the public sees of a hospital whose sheet is held: who it is, and that it waits."""
    return {
        "ccn": hospital.ccn,
        "name": hospital.name,
        "city": hospital.city,
        "state": hospital.state,
        "status": UNDER_REVIEW,
    }


@router.get("/atlas", response_class=HTMLResponse)
def atlas_list(request: Request, q: str = "", demo: bool = False) -> HTMLResponse:
    """List hospitals; the fictional demo hospital only appears with `?demo=1`. A hospital
    without a sheet that the Eve agent could not build reads "not scouted" with the cause."""
    deps = deps_of(request)
    with session_scope(deps.engine) as session:
        # One query for every such hospital's cause, not one per row.
        not_scouted = {
            item.ccn: plain_reason(str((item.detail or {}).get("reason") or ""))
            for item in repo.open_review_items(session, kind=EVE_SKIP)
        }
        rows = []
        for hospital in repo.list_hospitals(session):
            if repo.is_demo(hospital.ccn) and not demo:
                continue
            if q and q.lower() not in f"{hospital.name} {hospital.city}".lower():
                continue
            found = repo.latest_sheet(session, hospital.ccn)
            published = found is not None and found[0].status is SheetStatus.PUBLISHED
            cause = None
            if found is None:
                status = "not scouted" if hospital.ccn in not_scouted else "none"
                cause = not_scouted.get(hospital.ccn)
            else:
                status = "published" if published else "under review"
            rows.append(
                {
                    "ccn": hospital.ccn,
                    "name": hospital.name,
                    "city": hospital.city,
                    "state": hospital.state,
                    "status": status,
                    "version": found[0].version if published else None,
                    "cause": cause,
                }
            )
    return render(request, "atlas_list.html", rows=rows, q=q)


@router.get("/atlas/{ccn}.json")
def atlas_json(request: Request, ccn: str) -> JSONResponse:
    deps = deps_of(request)
    with session_scope(deps.engine) as session:
        found = repo.published_sheet(session, ccn)
        if found is not None:
            body = found[0].model_dump(mode="json")
            tiers = found[0].eligibility.discount_tiers
            # Each band's limit in plain words beside its code; never stored (corrections compare
            # the stored value).
            if tiers is not None:
                for tier, dumped in zip(
                    tiers.value, body["eligibility"]["discount_tiers"]["value"], strict=True
                ):
                    if tier.limit:
                        dumped["limit"] = tier.limit
            # The hospital program's conditions in plain words beside their values, likewise.
            for reason in program_conditions(found[0]):
                section, name = reason.field_path.split(".")
                body[section][name]["condition"] = reason.text
            check = repo.second_check(session, ccn, version=found[0].version)
            return JSONResponse(
                {**body, "second_check": check, "ledger": ledger_json(session, ccn)}
            )
        hospital = repo.get_hospital(session, ccn)
        if hospital is None or repo.latest_sheet(session, ccn) is None:
            raise KeyError(ccn)
        # On hold (`waive atlas hold`) the ledger goes too: it can carry the old sheet's limit.
        ledger = None if repo.open_hold(session, ccn) else ledger_json(session, ccn)
        return JSONResponse({**_under_review(hospital), "ledger": ledger})


@router.get("/atlas/{ccn}", response_class=HTMLResponse)
def atlas_sheet(request: Request, ccn: str) -> HTMLResponse:
    deps = deps_of(request)
    with session_scope(deps.engine) as session:
        found = repo.published_sheet(session, ccn)
        if found is None:
            hospital = repo.get_hospital(session, ccn)
            if hospital is None:
                raise KeyError(ccn)
            if repo.latest_sheet(session, ccn) is None:
                return render(
                    request, "atlas_not_checked.html", hospital=_not_checked(session, hospital)
                )
            held = repo.open_hold(session, ccn) is not None
            return render(
                request,
                "atlas_under_review.html",
                hospital=_under_review(hospital),
                ledger=None if held else ledger_view(session, ccn),
                held=held,
                website=_own_website(session, hospital) if held else None,
            )
        sheet, row = found
        check = repo.second_check(session, ccn, version=sheet.version)
        sources = {s.id: s for s in sheet.sources}
        fields = [
            (path, cited, sources.get(cited.source_id)) for path, cited in sheet.field_paths()
        ]
        return render(
            request,
            "atlas_sheet.html",
            sheet=sheet,
            fields=fields,
            created=row.created_at,
            flag=public_flag_level(session, ccn),
            slip_count=slip_cases(session, ccn),
            ledger=ledger_view(session, ccn),
            second_check=repo.second_check_line(check) if check else None,
        )


router.include_router(ledger_web.router)
