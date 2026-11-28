"""FastAPI application factory."""

from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.exc import OperationalError
from starlette.formparsers import MultiPartParser

from waive.ai.client import AIClient, AIUnavailable
from waive.atlas.verify import shown_quote
from waive.auth.oidc import HTTP_TIMEOUT_SECONDS, GoogleSignIn
from waive.cases.service import TooManyReads
from waive.cases.vault import cipher_from_settings, signer_from_settings
from waive.config import Settings
from waive.db import init_db, make_engine
from waive.governor import BudgetExceeded, make_governor
from waive.ledger import web as ledger_web
from waive.logging_setup import configure_logging
from waive.rules.explain import card_quotes, folded_conditions
from waive.web.deps import STATIC_DIR, TEMPLATES_DIR, Deps, render, today_utc
from waive.web.headers import PrivateHeaders
from waive.web.limits import BodyLimit, RateLimiter, TooManyRequests, UploadTooLarge
from waive.web.plain import field_label, plain_lines
from waive.web.signin import home_page, kindred_reader, sign_in_url
from waive.web.wall import Wall

# Kindred's privacy and terms pages live on the family's site; Waive's addresses lead there. A
# temporary redirect, so browsers do not keep it if Waive ever gets pages of its own.
LEGAL_SITE = "https://kindred-ai.dev"

ROBOTS = """User-agent: *
Disallow: /start
Disallow: /cases
Disallow: /s/
Disallow: /c/
Disallow: /account
Disallow: /auth/
"""


def _default_ai(settings: Settings, governor):
    if settings.nebius_api_key is None:
        return None
    return AIClient(settings, governor)


def _google(settings: Settings) -> GoogleSignIn | None:
    """Sign-in with Google, only when its client id and secret are both set (Phase 9). Without
    them there is no sign-in anywhere and the app works as it always did."""
    if not settings.sign_in_configured:
        return None
    return GoogleSignIn(
        settings.google_client_id,
        settings.google_client_secret.get_secret_value(),
        httpx.Client(timeout=HTTP_TIMEOUT_SECONDS),
    )


def create_app(
    settings: Settings | None = None,
    *,
    engine=None,
    ai=None,
    cipher=None,
    signer=None,
    today_fn=None,
) -> FastAPI:
    configure_logging()
    settings = settings or Settings()
    engine = engine or make_engine(settings.database_url)
    init_db(engine)
    governor = make_governor(settings, engine)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Phase 7: the scouting job lives inside the app only when WAIVE_SCHEDULER=on; it is off
        # by default so a test client or a developer's `waive serve` never spends credits.
        scheduler = None
        if settings.scheduler == "on":
            from waive.atlas.schedule import make_scheduler

            scheduler = make_scheduler(engine, settings, governor, app.state.deps.ai)
            scheduler.start()
        app.state.scheduler = scheduler
        yield
        if scheduler is not None:
            scheduler.shutdown(wait=False)
        if app.state.google is not None:
            app.state.google.close()

    # No OpenAPI schema or docs pages: /openapi.json would publish the whole route map, every
    # /admin/* path included (security audit secrets-config-8).
    app = FastAPI(title="Waive", openapi_url=None, docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.governor = governor
    app.state.limiter = RateLimiter()
    app.state.admin_sessions = {}
    app.state.google = _google(settings)
    app.add_middleware(BodyLimit, max_body=settings.max_upload_bytes)
    app.add_middleware(PrivateHeaders)
    # The Kindred ID wall, added last so it is outermost: nothing below it, the body cap and the
    # private headers included, runs for a walled request without the family's session cookie.
    # The reading paths are open (`wall_exempt`, design §5.5); the account pages, Waive's own
    # sign-in and the admin console sit behind it (design §9.5).
    app.add_middleware(Wall, exempt_prefixes=settings.wall_exempt, env=settings.wall_env)
    # Starlette spools multipart files over 1 MiB to a plaintext temp file. With the cap in front
    # nothing admitted needs to leave memory, which keeps "photos are never written to disk" true.
    MultiPartParser.spool_max_size = settings.max_upload_bytes + 1
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    # `{{ cited.value | plain(path) }}`: cited atlas values in plain language (atlas_sheet.html).
    templates.env.filters["plain"] = plain_lines
    # `{{ path | label }}`: the plain label a reader sees in place of a sheet field's key.
    templates.env.filters["label"] = field_label
    # `{{ cited.quote | shown_quote }}`: a multi-span quote's spans joined by an ellipsis.
    templates.env.filters["shown_quote"] = shown_quote
    # `{{ case.result | card_quotes }}`: the policy's lines directly under the result card.
    templates.env.filters["card_quotes"] = card_quotes
    # `{{ case.result | folded_conditions }}`: the conditions folded away under the card.
    templates.env.filters["folded_conditions"] = folded_conditions
    # The footer's Kindred line (base.html): who is signed in, and where "Sign in" goes.
    templates.env.globals["kindred_reader"] = kindred_reader
    templates.env.globals["sign_in_url"] = sign_in_url
    ledger_web.install(templates, engine)
    app.state.deps = Deps(
        engine=engine,
        ai=ai if ai is not None else _default_ai(settings, governor),
        cipher=cipher or cipher_from_settings(settings),
        signer=signer or signer_from_settings(settings),
        today_fn=today_fn or today_utc,
        templates=templates,
    )
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    from waive.web import (
        routes_account,
        routes_admin,
        routes_atlas,
        routes_auth,
        routes_caregiver,
        routes_metrics,
        routes_senior,
    )

    app.include_router(routes_senior.router)
    app.include_router(routes_caregiver.router)
    app.include_router(routes_atlas.router)
    app.include_router(routes_metrics.router)
    app.include_router(routes_admin.router)
    app.include_router(routes_auth.router)
    app.include_router(routes_account.router)

    @app.get("/healthz")
    def healthz() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request) -> HTMLResponse:
        return home_page(request)

    @app.get("/robots.txt", response_class=PlainTextResponse)
    def robots() -> PlainTextResponse:
        """What crawlers may not follow: the confirm page a hospital page links to and the starts
        behind it (a crawler walking every hospital page would otherwise spend the case-per-minute
        ceiling), and the private addresses, whose pages say noindex too (web/headers.py). The
        atlas is meant to be found."""
        return PlainTextResponse(ROBOTS)

    @app.get("/favicon.ico")
    def favicon() -> FileResponse:
        """Kindred's mark, which browsers ask for at this address (a 404 here shows in the console)."""
        return FileResponse(STATIC_DIR / "favicon.ico", media_type="image/x-icon")

    @app.get("/privacy")
    def privacy() -> RedirectResponse:
        return RedirectResponse(f"{LEGAL_SITE}/privacy", status_code=307)

    @app.get("/terms")
    def terms() -> RedirectResponse:
        return RedirectResponse(f"{LEGAL_SITE}/terms", status_code=307)

    @app.exception_handler(PermissionError)
    def forbidden(request: Request, exc: PermissionError) -> HTMLResponse:
        return render(
            request,
            "error.html",
            status_code=403,
            title="This link is not valid",
            message="The link is not valid or has expired. Ask your helper for a new one.",
        )

    @app.exception_handler(routes_admin.AdminRequired)
    def admin_required(request: Request, exc: routes_admin.AdminRequired) -> HTMLResponse:
        return render(request, "admin_login.html", status_code=403, error=str(exc))

    @app.exception_handler(KeyError)
    def not_found(request: Request, exc: KeyError) -> HTMLResponse:
        return render(
            request,
            "error.html",
            status_code=404,
            title="Not found",
            message="We could not find that page.",
        )

    @app.exception_handler(UploadTooLarge)
    def too_large(request: Request, exc: UploadTooLarge) -> HTMLResponse:
        return render(
            request,
            "error.html",
            status_code=413,
            title="That photo is too large",
            message="Please take a smaller photo and try again.",
        )

    @app.exception_handler(TooManyRequests)
    def too_many_requests(request: Request, exc: TooManyRequests) -> HTMLResponse:
        return render(
            request,
            "error.html",
            status_code=429,
            title="Too many requests",
            message="Too many attempts in a short time. Please wait a few minutes and try again.",
        )

    @app.exception_handler(TooManyReads)
    def too_many_reads(request: Request, exc: TooManyReads) -> HTMLResponse:
        return render(
            request,
            "error.html",
            status_code=429,
            title="That is enough photos for today",
            message="This case has sent many photos today. Your helper can finish the check.",
        )

    @app.exception_handler(BudgetExceeded)
    def budget_exceeded(request: Request, exc: BudgetExceeded) -> HTMLResponse:
        # The governor stopped a paid read: the case is saved, nothing was lost, no traceback.
        return render(
            request,
            "error.html",
            status_code=503,
            title="Reading is paused",
            message=(
                "Reading photos is paused for now because the budget for today is used up. "
                "Your helper can finish the check later."
            ),
        )

    @app.exception_handler(OperationalError)
    def database_busy(request: Request, exc: OperationalError) -> HTMLResponse:
        # SQLite's single writer was still busy after the wait in db.make_engine (a scouting
        # batch on the same file): nothing was lost, so say so instead of a traceback page.
        if "locked" not in str(exc.orig).lower():
            raise exc
        return render(
            request,
            "error.html",
            status_code=503,
            title="One moment",
            message=(
                "Waive is busy saving other work. Nothing was lost: go back and try again "
                "in a minute."
            ),
        )

    @app.exception_handler(AIUnavailable)
    def ai_unavailable(request: Request, exc: AIUnavailable) -> HTMLResponse:
        return render(
            request,
            "error.html",
            status_code=503,
            title="Reading is paused",
            message=(
                "The reading service is not answering right now. The case is saved; "
                "your helper can try again later."
            ),
        )

    return app
