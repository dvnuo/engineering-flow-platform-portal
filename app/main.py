import logging
import threading
import time
from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.applications import Starlette
from starlette.routing import Mount

from app.api.admin import router as admin_router
from app.api.auth import router as auth_router
from app.api.proxy import router as proxy_router
from app.api.runtime_profiles import router as runtime_profiles_router
from app.api.agent_tasks import router as agent_tasks_router
from app.api.internal_session_metadata import router as internal_session_metadata_router
from app.api.session_shares import router as session_shares_router
from app.share_pages import router as share_pages_router
from app.api.delegation_rules import router as delegation_rules_router
from app.api.runtime_capability_catalog import router as runtime_capability_catalog_router
from app.api.agents import router as agents_router
from app.api.assistant_types import router as assistant_types_router
from app.api.git_repos import router as git_repos_router
from app.api.users import router as users_router
from app.api.groups import router as groups_router
from app.api.copilot import router as copilot_router
from app.api.model_catalog import router as model_catalog_router
from app.api.connectors import router as connectors_router
from app.api.mobile import router as mobile_router
from app.api.suggestions import router as suggestions_router
from app.config import get_settings
from app.db import SessionLocal, engine
from app.i18n import bind_locale, reset_locale
from app.log_context import bind_log_context, generate_span_id, generate_trace_id, reset_log_context
from app.services.locale_service import resolve_locale_for_request
from app.logger import setup_logging
from app.security import install_portal_security
from app.services.access_control_service import AccessControlService
from app.services.connector_defaults_sync import rollout_profiles
from app.services.group_service import GroupService
from app.services.runtime_profile_secret_service import RuntimeProfileSecretService
from app.services.runtime_profile_service import RuntimeProfileService
from app.services.schema_guard import (
    assert_phase5_schema_compatibility,
    assert_portal_schema_ready,
    assert_runtime_profile_schema_compatibility,
)
from app.web import router as web_router
from app.services.delegation_worker import worker_singleton
from app.services.agent_task_reconcile_worker import agent_task_reconcile_worker_singleton
from app.services.idle_agent_stop_worker import idle_agent_stop_worker_singleton
from app.services.usage_rollup_worker import usage_rollup_worker_singleton
from app.services.error_log_service import ErrorCaptureMiddleware, install_error_log_handler, uninstall_error_log_handler

logger = logging.getLogger(__name__)

settings = get_settings()
app = FastAPI(title=settings.app_name, debug=settings.debug)

# Added before the request middlewares below, so it sits innermost: an unhandled
# exception is recorded while the request's log context (trace id) is still
# bound (app/services/error_log_service.py).
app.add_middleware(ErrorCaptureMiddleware, enabled=lambda: settings.error_log_enabled)

# The cross-site request guard, the cluster-only API prefixes and the startup
# checks on SECRET_KEY and the session cookie (app/security/). Here, ahead of
# the request middlewares below, so a refused request is still logged with its
# trace id, and ahead of on_startup, so nothing runs with the default key.
install_portal_security(app, settings)


@app.middleware("http")
async def bind_request_log_context(request, call_next):
    trace_id = generate_trace_id()
    token = bind_log_context(
        trace_id=trace_id,
        span_id=generate_span_id(),
        parent_span_id="-",
        path=request.url.path,
    )
    started_at = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
    finally:
        # trace_id is the closed-over local, never re-read from the log
        # contextvar: the contextvar is reset here and stays reset while a
        # StreamingResponse body is drained, so reading it back renders '-'.
        # duration_ms is time-to-response-headers; for SSE the body streams on
        # afterwards, so pair this with the proxy's ttfb_ms/total_ms line.
        logger.info(
            "HTTP request end method=%s path=%s status=%s duration_ms=%s trace_id=%s",
            request.method,
            request.url.path,
            status_code,
            round((time.perf_counter() - started_at) * 1000, 2),
            trace_id,
        )
        reset_log_context(token)
    response.headers["X-Trace-Id"] = trace_id
    return response


@app.middleware("http")
async def bind_request_locale(request, call_next):
    # The language everything rendered in this request uses (app/i18n.py's
    # t()): the browser's Accept-Language here, replaced by the member's saved
    # preference once a web route has loaded them (app.web._session_user_access).
    token = bind_locale(resolve_locale_for_request(request).ui_locale)
    try:
        return await call_next(request)
    finally:
        reset_locale(token)


@app.on_event("startup")
def on_startup() -> None:
    setup_logging(logging.DEBUG if settings.debug else logging.INFO)
    if settings.error_log_enabled:
        install_error_log_handler(settings)
    assert_portal_schema_ready(engine)
    assert_phase5_schema_compatibility(engine)
    assert_runtime_profile_schema_compatibility(engine)

    db = SessionLocal()
    released_profile_ids: list[str] = []
    try:
        runtime_profile_service = RuntimeProfileService(db)
        # The group the env allowlist, the bootstrap admin and accounts nobody
        # has allowlisted yet belong to (app/services/group_service.py).
        GroupService(db).default_group()
        admin_user = AccessControlService(db).ensure_configured_access(settings)
        if admin_user:
            runtime_profile_service.ensure_user_has_default_profile(admin_user)
        elif not settings.bootstrap_admin_password:
            logger.warning("BOOTSTRAP_ADMIN_PASSWORD not set; a missing bootstrap admin will not be created")

        runtime_profile_service.ensure_defaults_for_all_users(db)
        # Migrate any persisted profile still on a legacy (non-Copilot) provider:
        # canonicalize now coerces provider/model to GitHub Copilot, and this
        # rewrites existing rows so the UI and stored config stay consistent.
        runtime_profile_service.sanitize_all_persisted_runtime_profiles()
        # Rows from before connector modes existed: follow the Default
        # connectors where their values still equal them, custom elsewhere.
        runtime_profile_service.backfill_connector_modes()
        # The proxy is the platform's own now: rows that kept their own
        # follow the platform's, and their assistants pick it up below.
        released_profile_ids = [profile.id for profile in runtime_profile_service.release_platform_only_connectors()]
    finally:
        db.close()
    if released_profile_ids:
        threading.Thread(
            target=rollout_profiles,
            args=(released_profile_ids,),
            kwargs={
                "secret_service": RuntimeProfileSecretService(),
                "session_factory": SessionLocal,
                "reason": "proxy_follows_platform",
            },
            name="release-platform-proxy",
            daemon=True,
        ).start()

    if settings.delegation_rules_worker_enabled:
        worker_singleton.start()
    if settings.agent_task_reconcile_worker_enabled:
        agent_task_reconcile_worker_singleton.start()
    if settings.idle_agent_stop_worker_enabled:
        idle_agent_stop_worker_singleton.start()
    if settings.usage_rollup_worker_enabled:
        usage_rollup_worker_singleton.start()


@app.on_event("shutdown")
def shutdown_delegation_worker() -> None:
    worker_singleton.stop()
    agent_task_reconcile_worker_singleton.stop()
    idle_agent_stop_worker_singleton.stop()
    usage_rollup_worker_singleton.stop()
    uninstall_error_log_handler()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}

@app.get("/actuator/health")
def actuator_health() -> dict[str, str]:
    return {"status": "ok"}

class CachedStaticFiles(StaticFiles):
    """Static assets that always revalidate but rarely re-download.

    Filenames are not content-hashed, so any max-age at all means a deploy can
    serve stale JS until it expires — observed in practice: a browser kept
    running a five-minute-old chat_ui.js after a change shipped. "no-cache" is
    not "no store": the browser still caches the bytes and revalidates with the
    ETag, so an unchanged asset costs a 304 instead of a full transfer.

    Content-hashed filenames from a build step would allow immutable year-long
    caching and drop the revalidation entirely; until then, correctness after a
    deploy is worth more than the conditional requests.
    """

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers.setdefault("Cache-Control", "no-cache, must-revalidate")
        return response


# Serve the ~640KB chat bundle and ~1.3MB of vendored libs compressed; without
# this they went out as raw bytes even when the client offered gzip.
#
# Compression is scoped to /static rather than added app-wide on purpose: the
# chat proxy streams text/event-stream, and running those responses through gzip
# risks buffering tokens behind the compressor. Static assets are where
# essentially all of the transfer weight is anyway.
static_app = Starlette(routes=[Mount("/", app=CachedStaticFiles(directory="app/static"))])
static_app.add_middleware(GZipMiddleware, minimum_size=1024)

app.mount("/static", static_app, name="static")

app.include_router(web_router)
app.include_router(auth_router)
app.include_router(users_router)
app.include_router(groups_router)
app.include_router(agents_router)
app.include_router(assistant_types_router)
app.include_router(git_repos_router)
app.include_router(runtime_profiles_router)
app.include_router(connectors_router)
app.include_router(mobile_router)
app.include_router(admin_router)
app.include_router(proxy_router)
app.include_router(copilot_router)
app.include_router(model_catalog_router)
app.include_router(suggestions_router)
app.include_router(agent_tasks_router)
app.include_router(delegation_rules_router)
app.include_router(runtime_capability_catalog_router)
app.include_router(internal_session_metadata_router)
app.include_router(session_shares_router)
app.include_router(share_pages_router)

# The desktop app (docs/DESKTOP_CONTRACT.md): its API, which takes a desktop
# token and never a cookie, and the pages a member approves a sign-in on.
# All of it answers 404 while the deployment has no tool for the app.
from app.api.desktop import router as desktop_router  # noqa: E402
from app.api.desktop_shares import router as desktop_shares_router  # noqa: E402
from app.desktop_pages import router as desktop_pages_router  # noqa: E402

app.include_router(desktop_router)
app.include_router(desktop_shares_router)
app.include_router(desktop_pages_router)

# Apps (APPS_PLAN.md): the owner API, the app host's API, the launch page, and
# the deployments the last run left unfinished. All of it answers 404 and does
# nothing while APPS_ENABLED is off.
from app.api.app_host import router as app_host_router  # noqa: E402
from app.api.app_sdk import router as app_sdk_router  # noqa: E402
from app.api.apps import router as apps_router  # noqa: E402
from app.api.apps_templates import router as apps_templates_router  # noqa: E402
from app.api.apps_usage import router as apps_usage_router  # noqa: E402
from app.apps_pages import router as apps_pages_router  # noqa: E402
from app.services.apps.member_hooks import apps_shutdown, apps_startup  # noqa: E402

# Before the owner API: "/api/apps/templates" and "/api/apps/admin/..." are not app ids.
app.include_router(apps_templates_router)
app.include_router(apps_usage_router)
app.include_router(apps_router)
app.include_router(app_host_router)
# The SDK API (docs/CONTRACTS.md, section 9): an app's token, never a cookie.
app.include_router(app_sdk_router)
app.include_router(apps_pages_router)
app.add_event_handler("startup", apps_startup)
app.add_event_handler("shutdown", apps_shutdown)
