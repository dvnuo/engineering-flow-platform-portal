"""An app that uses each visitor's own model provider and connectors (``apps.connectors_from = "visitor"``).

The owner's choice and what it may be combined with, the permission a member
gives on the launch page, what the app host is told (the grant, or that the
member has to be asked), and whose settings an SDK call then runs on and is
counted against. docs/CONTRACTS.md, sections 5, 6.3 and 9.5.
"""

from datetime import date, datetime
import re
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from _apps_helpers import (
    HOST_TOKEN,
    REPO_URL,
    FakeHost,
    FakeSource,
    add_group,
    add_user,
    enable_apps,
    make_database,
    reset_apps_state,
    sign_visitor,
)
from app.config import get_settings
from app.db import get_db
from app.deps import get_current_user
from app.models import App, AppConsent, AppExecution, UsageDailyRollup
from app.security.session_cookie import session_cookie_name
from app.services import model_catalog_service
from app.services.app_sdk.llm_types import LlmGatewayError, LlmResult, LlmUsage
from app.services.apps import budget as app_budget
from app.services.apps import consent as app_consent
from app.services.apps import visitor_grant
from app.services.apps.access import handoff_codes
from app.services.apps.app_service import AppService
from app.services.apps.errors import AppValidationError
from app.services.apps.names import connectors_from
from app.services.auth_service import issue_session_token
from app.services.usage_rollup_service import UsageRollupService

SDK = "/api/app-sdk/v1"
HOST = "/api/app-host/v1"
HOST_AUTH = {"Authorization": f"Bearer {HOST_TOKEN}"}
APPS = "https://app.example.com"
PORTAL = "https://portal.example.com"
STATE = "state-of-a-sign-in-under-way-01"
HELLO = {"messages": [{"role": "user", "content": "Hello"}]}
NOON = datetime(2026, 12, 1, 12, 0, 0)


def copilot_settings(token: str) -> dict:
    """A member's effective settings with Copilot connected and Jira set up."""
    return {
        "llm": {"provider": "github_copilot", "model": "auto", "api_key": token},
        "jira": {
            "enabled": True,
            "instances": [{"name": "main", "url": "https://jira.example.test", "username": "svc", "token": "tok-" + token}],
        },
    }


class FakeGateway:
    """Stands in for ``llm_gateway.complete`` and ``llm_gateway.stream``; remembers whose settings each call got."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.script: list = []

    async def complete(self, **kwargs):
        self.calls.append(kwargs)
        return LlmResult(text="Hello there", model="gpt-6-sol", finish_reason="stop", usage=LlmUsage(10, 20, 0.004))

    async def stream(self, **kwargs):
        self.calls.append(kwargs)
        for item in self.script:
            if isinstance(item, Exception):
                raise item
            yield item


@pytest.fixture
def h(monkeypatch):
    from app.main import app
    import app.api.app_sdk as api
    import app.apps_pages as pages
    import app.web as web_module

    settings = enable_apps(monkeypatch, apps_default_daily_credits=50.0, apps_default_daily_tokens=2_000_000)
    monkeypatch.setattr(settings, "base_uri", PORTAL)
    reset_apps_state()
    app_budget.in_flight.reset()
    model_catalog_service.reset_catalog_state()
    factory, _engine = make_database()
    db = factory()
    default = add_group(db, "Default", is_default=True)
    qa = add_group(db, "QA")
    owner = add_user(db, "owner", group=qa, nickname="Olive")
    mate = add_user(db, "mate", group=qa, nickname="Bob")
    other = add_user(db, "other", group=default)
    admin = add_user(db, "admin", role="admin", group=default)
    host = FakeHost()
    service = AppService(db, host=host, source=FakeSource())
    row = service.create(owner, repo_url=REPO_URL, ref="main", name="Board", slug="board", visibility="public")
    service.update(
        row, owner, llm_enabled=True, connectors_enabled=["jira", "github"], connectors_write=["github"], connectors_from="visitor"
    )

    def override_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    viewer = {"user": None}
    configs = {owner.id: copilot_settings("owner"), mate.id: copilot_settings("mate"), admin.id: copilot_settings("admin")}
    gateway = FakeGateway()
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: viewer["user"]
    monkeypatch.setattr(pages, "SessionLocal", factory)
    monkeypatch.setattr(web_module, "_session_user_access", lambda _request: (viewer["user"], None) if viewer["user"] else (None, "missing_session"))
    monkeypatch.setattr(web_module, "sso_enabled", lambda: True)
    monkeypatch.setattr(api, "owner_config", lambda _db, app_row: configs.get(app_row.owner_user_id, {}))
    monkeypatch.setattr(api, "member_config", lambda _db, user_id: configs.get(user_id, {}))
    monkeypatch.setattr(api.llm_gateway, "complete", gateway.complete)
    monkeypatch.setattr(api.llm_gateway, "stream", gateway.stream)

    harness = SimpleNamespace(
        api=api, client=TestClient(app), db=db, service=service, host=host, app=row, token=row.token_value,
        owner=owner, mate=mate, other=other, admin=admin, viewer=viewer, configs=configs, gateway=gateway,
    )

    def reload():
        db.expire_all()
        return db.get(App, row.id)

    def header(user, *, grant="issue", **kwargs):
        """The visitor header the gateway gives the app for ``user``; ``grant=None`` leaves the grant out."""
        token = visitor_grant.issue(row.id, user.id) if grant == "issue" else grant
        return sign_visitor(row, user, grant=token, **kwargs)

    def sdk_post(path, body=None, *, visitor=None, **headers):
        sent = {"Authorization": f"Bearer {harness.token}", **headers}
        if visitor is not None:
            sent["X-EFP-Visitor"] = visitor
        return harness.client.post(SDK + path, json=body, headers=sent)

    def sdk_get(path, *, visitor=None, **headers):
        sent = {"Authorization": f"Bearer {harness.token}", **headers}
        if visitor is not None:
            sent["X-EFP-Visitor"] = visitor
        return harness.client.get(SDK + path, headers=sent)

    def host_post(path, body):
        return harness.client.post(HOST + path, json=body, headers=HOST_AUTH)

    def allow(user):
        return app_consent.give(db, reload(), user)

    def rows():
        db.expire_all()
        return db.query(AppExecution).order_by(AppExecution.id).all()

    harness.reload, harness.header, harness.sdk_post, harness.sdk_get = reload, header, sdk_post, sdk_get
    harness.host_post, harness.allow, harness.rows = host_post, allow, rows
    app_id = row.id
    try:
        yield harness
        assert app_budget.in_flight.calls(app_id) == 0
        for member in (owner, mate, other, admin):
            assert app_budget.in_flight.calls(app_budget.ledger_key(app_id, member.id)) == 0
    finally:
        app.dependency_overrides.clear()
        db.close()
        reset_apps_state()
        app_budget.in_flight.reset()
        model_catalog_service.reset_catalog_state()


def error_of(response) -> dict:
    body = response.json()
    assert set(body) == {"error"}, body
    assert {"code", "message"} <= set(body["error"]) <= {"code", "message", "user_message", "help_url"}, body
    return body["error"]


# --- the owner's choice -------------------------------------------------------------------


def test_an_app_uses_its_owners_connectors_until_the_owner_chooses_otherwise(h):
    plain = h.service.create(h.owner, repo_url=REPO_URL, ref="main", name="Notes", slug="notes")
    assert plain.connectors_from == "owner"
    assert connectors_from(plain) == "owner"
    assert h.service.update(plain, h.owner, connectors_from="visitor") == ["connectors_from"]
    assert connectors_from(plain) == "visitor"
    with pytest.raises(AppValidationError) as refused:
        h.service.update(plain, h.owner, connectors_from="everyone")
    assert refused.value.code == "connectors_from_invalid"


def test_an_app_open_to_anyone_cannot_use_each_visitors_own(h, monkeypatch):
    monkeypatch.setattr(get_settings(), "apps_anyone_enabled", True)
    app = h.reload()
    with pytest.raises(AppValidationError) as refused:
        h.service.update(app, h.owner, visibility="anyone")
    assert refused.value.code == "connectors_from_anyone"
    assert h.reload().visibility == "public", "nothing was changed"

    # Both in one save is how the page opens such an app to anyone.
    assert set(h.service.update(app, h.owner, visibility="anyone", connectors_from="owner")) == {"visibility", "connectors_from"}
    with pytest.raises(AppValidationError) as refused:
        h.service.update(app, h.owner, connectors_from="visitor")
    assert refused.value.code == "connectors_from_anyone"
    # Whatever a row holds, an app open to anyone is its owner's.
    app.connectors_from = "visitor"
    assert connectors_from(app) == "owner"


def test_the_host_is_told_when_the_choice_or_what_is_asked_changes(h, monkeypatch):
    monkeypatch.setattr(h.service, "host_known", lambda _app: True)
    app = h.reload()

    def told(**changes) -> int:
        before = h.host.names().count("put_app")
        h.service.update(app, h.owner, **changes)
        return h.host.names().count("put_app") - before

    # What visitors are asked for changed: the gateway must ask the Portal about each of them again.
    assert told(connectors_enabled=["jira", "github", "confluence"]) == 1
    assert told(connectors_write=[]) == 1
    assert told(connectors_from="owner") == 1
    # On the owner's settings a switch changes nothing for the gateway.
    assert told(llm_enabled=False) == 0
    assert told(connectors_from="visitor") == 1


def test_a_transferred_app_goes_back_to_its_owners_connectors_and_drops_what_visitors_allowed(h):
    h.allow(h.mate)
    h.service.transfer_owner(h.reload(), h.admin, h.other)
    app = h.reload()
    assert app.connectors_from == "owner"
    assert h.db.query(AppConsent).count() == 0


def test_what_members_allowed_ends_with_the_app(h):
    h.allow(h.mate)
    h.service.delete(h.reload(), h.owner)
    assert h.db.query(AppConsent).count() == 0


# --- what a member allows ------------------------------------------------------------------


def test_who_has_to_be_asked(h):
    app = h.reload()
    assert app_consent.needs_consent(h.db, app, h.mate) is True
    assert app_consent.needs_consent(h.db, app, h.owner) is False, "the owner's own app"
    h.allow(h.mate)
    assert app_consent.needs_consent(h.db, app, h.mate) is False

    # One more connector, or leave to write, is more than they agreed to.
    h.service.update(app, h.owner, connectors_enabled=["jira", "github", "confluence"])
    assert app_consent.needs_consent(h.db, app, h.mate) is True
    h.allow(h.mate)
    h.service.update(app, h.owner, connectors_write=["github", "jira"])
    assert app_consent.needs_consent(h.db, app, h.mate) is True
    h.allow(h.mate)
    # Less than they agreed to is covered.
    h.service.update(app, h.owner, connectors_enabled=["jira"], llm_enabled=False)
    assert app_consent.needs_consent(h.db, app, h.mate) is False

    # An app that uses nothing has nothing to ask for, and one on its owner's settings never asks.
    h.service.update(app, h.owner, connectors_enabled=[])
    assert app_consent.needs_consent(h.db, app, h.other) is False
    h.service.update(app, h.owner, llm_enabled=True, connectors_from="owner")
    assert app_consent.needs_consent(h.db, app, h.other) is False


def test_the_local_bridge_is_not_something_a_member_allows_in_the_portal(h):
    """It uses nothing of a member's settings: the app's own page asks, and the answer stays on their computer."""
    app = h.reload()
    h.allow(h.mate)
    asked = app_consent.required_scope(app)
    kinds = [item["kind"] for item in app_consent.asked_items(h.db, app, h.other)]

    h.service.update(app, h.owner, connectors_enabled=list(app.connectors_enabled) + ["local_bridge"])
    assert app_consent.required_scope(app) == asked and "local_bridge" not in asked["uses"]
    assert app_consent.needs_consent(h.db, app, h.mate) is False, "what they agreed to still covers the app"
    assert [item["kind"] for item in app_consent.asked_items(h.db, app, h.other)] == kinds

    # With nothing else on, the app asks for nothing in the Portal at all.
    h.service.update(app, h.owner, connectors_enabled=["local_bridge"], llm_enabled=False)
    assert app_consent.asks_for_anything(app_consent.required_scope(app)) is False
    assert app_consent.needs_consent(h.db, app, h.other) is False


def test_a_permission_can_be_taken_back(h):
    h.allow(h.mate)
    assert app_consent.withdraw(h.db, h.app.id, h.mate.id) is True
    assert app_consent.withdraw(h.db, h.app.id, h.mate.id) is False
    assert app_consent.needs_consent(h.db, h.reload(), h.mate) is True


# --- the grant ------------------------------------------------------------------------------


def test_a_grant_names_one_member_on_one_app_for_twelve_hours(h):
    now = 1_800_000_000
    grant = visitor_grant.issue(h.app.id, h.mate.id, now=now)
    assert re.fullmatch(r"g1\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", grant) and len(grant) <= visitor_grant.MAX_LENGTH
    assert visitor_grant.verify(grant, h.app.id, now=now + 12 * 3600) == h.mate.id
    assert visitor_grant.verify(grant, h.app.id, now=now + 12 * 3600 + 1) is None
    assert visitor_grant.verify(grant, "another-app", now=now) is None
    head, payload, signature = grant.split(".")
    assert visitor_grant.verify(f"{head}.{payload}.{signature[:-2]}AA", h.app.id, now=now) is None
    for junk in (None, "", 7, "g1.a.b", "v1." + payload + "." + signature, "x" * 600):
        assert visitor_grant.verify(junk, h.app.id, now=now) is None


def test_a_grant_is_not_signed_with_a_key_the_app_holds(h):
    # The visitor header is: the app could make one for anybody. A grant made with that key is no grant.
    forged = sign_visitor(h.app, h.mate).replace("v1.", "g1.", 1)
    assert visitor_grant.verify(forged, h.app.id) is None


# --- what the app host is told ---------------------------------------------------------------


def test_the_access_check_carries_the_grant_or_says_the_member_has_to_be_asked(h):
    def check(user):
        return h.host_post("/access/check", {"app_id": h.app.id, "user_id": user.id}).json()

    answer = check(h.owner)
    assert answer["allowed"] is True and visitor_grant.verify(answer["grant"], h.app.id) == h.owner.id

    answer = check(h.mate)
    assert (answer["allowed"], answer["reason"], answer["grant"]) == (False, "consent_required", None)
    assert answer["user"]["username"] == "mate"

    h.allow(h.mate)
    answer = check(h.mate)
    assert answer["allowed"] is True and answer["reason"] is None
    assert visitor_grant.verify(answer["grant"], h.app.id) == h.mate.id

    # Somebody the app is not open to is told so, whatever they allowed.
    assert check(h.other)["reason"] == "no_access"

    h.service.update(h.reload(), h.owner, connectors_from="owner")
    assert check(h.mate) == {"allowed": True, "reason": None, "grant": None, "user": answer["user"]}


def test_a_code_is_redeemed_with_the_grant_and_dies_when_the_member_has_to_be_asked(h):
    code = handoff_codes.issue(h.app.id, h.mate.id)
    response = h.host_post("/handoff/redeem", {"code": code})
    assert response.status_code == 400 and response.json()["error"]["code"] == "invalid_code"

    h.allow(h.mate)
    redeemed = h.host_post("/handoff/redeem", {"code": handoff_codes.issue(h.app.id, h.mate.id)}).json()
    assert redeemed["slug"] == "board"
    assert visitor_grant.verify(redeemed["grant"], h.app.id) == h.mate.id

    center = h.host_post("/handoff/redeem", {"code": handoff_codes.issue("", h.mate.id)}).json()
    assert center["grant"] is None


def test_the_catalog_says_whose_connectors_each_app_uses(h, monkeypatch):
    plain = h.service.create(h.owner, repo_url=REPO_URL, ref="main", name="Notes", slug="notes", visibility="public")
    for app in (h.reload(), plain):
        app.current_release_id = "release-of-" + app.slug
    h.db.commit()
    listed = h.host_post("/catalog", {"user_id": h.mate.id}).json()["apps"]
    assert {item["slug"]: item["connectors_from"] for item in listed} == {"board": "visitor", "notes": "owner"}


# --- the launch page asks -------------------------------------------------------------------


def launch(h, user, path="/apps/launch/board", **params):
    h.viewer["user"] = user
    params.setdefault("state", STATE)
    return h.client.get(path, params=params, follow_redirects=False)


def form_of(page) -> dict:
    return dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', page.text))


def test_a_member_is_asked_before_they_first_use_the_app(h):
    page = launch(h, h.mate, next="/board/sprint?id=3")
    assert page.status_code == 200
    assert 'data-app-launch="consent"' in page.text
    assert "Board" in page.text and "Olive" in page.text
    # What the owner turned on, the model provider first; GitHub may be written to.
    assert re.findall(r'data-consent-item="(\w+)"', page.text) == ["llm", "jira", "github"]
    assert "Read Jira with your connector" in page.text
    assert "Read and change things in GitHub with your connector" in page.text
    assert "50 credits and 2,000,000 tokens" in page.text
    # Never inside a frame, never kept, and no code yet.
    assert page.headers["content-security-policy"] == "frame-ancestors 'none'"
    assert page.headers["x-frame-options"] == "DENY"
    assert page.headers["cache-control"] == "no-store"
    form = form_of(page)
    assert form["next"] == "/board/sprint?id=3" and form["state"] == STATE and form["token"]
    assert 'action="/apps/launch/board/consent"' in page.text
    assert h.db.query(AppConsent).count() == 0


def test_the_page_says_what_the_member_has_not_set_up_and_where_to_do_it(h, monkeypatch):
    monkeypatch.setattr(app_consent, "member_config", lambda _db, _user: copilot_settings("mate"))
    page = launch(h, h.mate)
    items = dict(re.findall(r'data-consent-item="(\w+)">(.*?)</li>', page.text, flags=re.S))
    assert "You have not set this up yet." not in items["llm"]
    assert "You have not set this up yet." not in items["jira"]
    assert "You have not set this up yet." in items["github"]
    assert 'href="/app#/connectors/github"' in items["github"]
    assert "You can allow the app now and set those up afterwards" in page.text


def test_allowing_stores_the_permission_and_hands_the_member_on(h):
    form = form_of(launch(h, h.mate, next="/board/sprint"))
    response = h.client.post("/apps/launch/board/consent", data=form, follow_redirects=False)
    assert response.status_code == 302
    target = urlsplit(response.headers["location"])
    query = parse_qs(target.query)
    assert f"{target.scheme}://{target.netloc}{target.path}" == f"{APPS}/_efp/callback"
    assert query["next"] == ["/board/sprint"] and query["state"] == [STATE]
    grant = handoff_codes.redeem(query["code"][0])
    assert (grant.app_id, grant.user_id) == (h.app.id, h.mate.id)

    stored = app_consent.consent_of(h.db, h.app.id, h.mate.id)
    assert stored.owner_user_id == h.owner.id
    assert stored.scope == {"llm": True, "uses": ["github", "jira"], "write": ["github"]}

    # From now on the launch is the silent one.
    again = launch(h, h.mate)
    assert again.status_code == 302 and "/_efp/callback?code=" in again.headers["location"]


def test_a_form_that_is_not_the_one_the_member_was_shown_stores_nothing(h):
    form = form_of(launch(h, h.mate))
    # The owner switched one more connector on while the page was open.
    h.service.update(h.reload(), h.owner, connectors_enabled=["jira", "github", "confluence"])
    # The page's own form from before the change, no value, a made-up one, and one drawn for another member.
    for token in (form["token"], "", "made-up", app_consent.form_token(h.reload(), h.admin)):
        h.viewer["user"] = h.mate
        response = h.client.post("/apps/launch/board/consent", data={**form, "token": token}, follow_redirects=False)
        assert response.status_code == 200, token
        assert "Please check the list again" in response.text
        assert 'data-consent-item="confluence"' in response.text
        assert h.db.query(AppConsent).filter(AppConsent.user_id == h.mate.id).count() == 0

    # The form of the page as it is now does.
    fresh = form_of(launch(h, h.mate))
    assert h.client.post("/apps/launch/board/consent", data=fresh, follow_redirects=False).status_code == 302


def test_a_page_of_another_origin_cannot_allow_on_a_members_behalf(h):
    form = form_of(launch(h, h.mate))
    h.client.cookies.set(session_cookie_name(), issue_session_token(h.mate.id))
    response = h.client.post(
        "/apps/launch/board/consent",
        data=form,
        headers={"Origin": APPS, "Sec-Fetch-Site": "same-site"},
        follow_redirects=False,
    )
    assert response.status_code == 403
    assert h.db.query(AppConsent).count() == 0


def test_whoever_need_not_be_asked_is_handed_on_at_once(h):
    assert launch(h, h.owner).status_code == 302, "the owner's own app"
    h.service.update(h.reload(), h.owner, connectors_from="owner")
    response = launch(h, h.mate)
    assert response.status_code == 302 and "/_efp/callback?code=" in response.headers["location"]


def test_the_form_follows_the_same_rules_as_the_launch(h):
    form = form_of(launch(h, h.mate))
    # Signed out meanwhile: sign in, then the launch page asks again.
    h.viewer["user"] = None
    response = h.client.post("/apps/launch/board/consent", data=form, follow_redirects=False)
    assert response.status_code == 302 and response.headers["location"].startswith("/login/sso?next=")
    # Not open to this member.
    h.viewer["user"] = h.other
    assert h.client.post("/apps/launch/board/consent", data=form, follow_redirects=False).status_code == 403
    assert h.client.post("/apps/launch/nothing-here/consent", data=form, follow_redirects=False).status_code == 404
    assert h.db.query(AppConsent).count() == 0


# --- whose settings an SDK call runs on -----------------------------------------------------------


def test_a_call_for_a_member_runs_on_that_members_settings_and_is_counted_against_them(h):
    h.allow(h.mate)
    response = h.sdk_post("/llm/complete", HELLO, visitor=h.header(h.mate))
    assert response.status_code == 200, response.text
    assert h.gateway.calls[-1]["config"]["llm"]["api_key"] == "mate"
    (row,) = h.rows()
    assert (row.owner_user_id, row.visitor_user_id, row.billed_user_id) == (h.owner.id, h.mate.id, h.mate.id)

    # The owner is a visitor of their own app like anybody else, with nothing to allow.
    assert h.sdk_post("/llm/complete", HELLO, visitor=h.header(h.owner)).status_code == 200
    assert h.gateway.calls[-1]["config"]["llm"]["api_key"] == "owner"
    assert h.rows()[-1].billed_user_id == h.owner.id


def test_a_call_that_shows_nobody_is_refused_and_never_runs_on_the_owners_settings(h):
    h.allow(h.mate)
    stale = visitor_grant.issue(h.app.id, h.mate.id, now=time.time() - visitor_grant.LIFETIME_SECONDS - 5)
    elsewhere = visitor_grant.issue("another-app", h.mate.id)
    for visitor in (
        None,
        h.header(h.mate, grant=None),  # the header alone: the app could have made it
        h.header(h.mate, grant=stale),
        h.header(h.mate, grant=elsewhere),
        h.header(h.mate, grant="g1.not.a-grant"),
        h.header(h.other),  # a grant for somebody the app is not open to
    ):
        for path, body in (("/llm/complete", HELLO), ("/connectors/jira/request", {"method": "GET", "path": "/rest/api/2/myself"})):
            response = h.sdk_post(path, body, visitor=visitor)
            error = error_of(response)
            assert (response.status_code, error["code"]) == (403, "visitor_required"), (path, visitor)
            assert error["user_message"] == "This app needs to know who is using it. Reload the page and try again."
    assert h.gateway.calls == [] and h.rows() == []


def test_a_member_who_has_not_allowed_the_app_or_took_it_back_is_not_run_as(h):
    visitor = h.header(h.mate)
    response = h.sdk_post("/llm/complete", HELLO, visitor=visitor)
    error = error_of(response)
    assert (response.status_code, error["code"]) == (403, "visitor_consent_required")
    assert "mate" in error["message"] and "Reload the page to review it" in error["user_message"]

    h.allow(h.mate)
    assert h.sdk_post("/llm/complete", HELLO, visitor=visitor).status_code == 200
    # The same grant, still valid for hours: what counts is asked on every call.
    app_consent.withdraw(h.db, h.app.id, h.mate.id)
    assert error_of(h.sdk_post("/llm/complete", HELLO, visitor=visitor))["code"] == "visitor_consent_required"
    h.allow(h.mate)
    h.service.update(h.reload(), h.owner, visibility="private")
    assert error_of(h.sdk_post("/llm/complete", HELLO, visitor=visitor))["code"] == "visitor_required"


def test_the_member_is_the_one_the_grant_names_whatever_the_header_claims(h):
    # A header the app signed for one member around the grant of another.
    owners_grant = visitor_grant.issue(h.app.id, h.owner.id)
    response = h.sdk_post("/llm/complete", HELLO, visitor=h.header(h.mate, grant=owners_grant))
    assert response.status_code == 200
    assert h.gateway.calls[-1]["config"]["llm"]["api_key"] == "owner"
    assert h.rows()[-1].visitor_user_id == h.owner.id


def test_a_developers_machine_runs_on_the_owners_settings(h):
    response = h.sdk_post("/llm/complete", HELLO, **{"X-EFP-Run-As": "owner"})
    assert response.status_code == 200
    assert h.gateway.calls[-1]["config"]["llm"]["api_key"] == "owner"
    (row,) = h.rows()
    assert (row.visitor_user_id, row.billed_user_id) == (None, h.owner.id)
    # Anything else in that header means nothing.
    assert error_of(h.sdk_post("/llm/complete", HELLO, **{"X-EFP-Run-As": "mate"}))["code"] == "visitor_required"


def test_what_is_wrong_with_a_members_own_settings_is_told_to_that_member(h):
    h.allow(h.mate)
    h.configs[h.mate.id] = {}
    visitor = h.header(h.mate)

    response = h.sdk_post("/llm/complete", HELLO, visitor=visitor)
    error = error_of(response)
    assert (response.status_code, error["code"]) == (424, "visitor_setup_required")
    assert "owner" not in error["message"] and "The visitor is mate" in error["message"]
    assert error["user_message"].startswith("Your model provider in the EFP Portal is not connected")
    assert error["help_url"] == f"{PORTAL}/app#/connectors/llm"

    response = h.sdk_post("/connectors/jira/request", {"method": "GET", "path": "/rest/api/2/myself"}, visitor=visitor)
    error = error_of(response)
    assert (response.status_code, error["code"]) == (424, "visitor_setup_required")
    assert error["message"].startswith("The visitor's jira connector is not set up")
    assert error["user_message"] == (
        "You have not set up the Jira connector in the EFP Portal yet. Open Connectors there, set it up, then try again."
    )
    assert error["help_url"] == f"{PORTAL}/app#/connectors/jira"

    # On the owner's settings the same failures keep the owner's codes and words.
    h.service.update(h.reload(), h.owner, connectors_from="owner")
    h.configs[h.owner.id] = {}
    error = error_of(h.sdk_post("/llm/complete", HELLO, visitor=visitor))
    assert error["code"] == "provider_auth_failed" and "The owner's model provider" in error["message"]
    assert set(error) == {"code", "message"}


def test_a_streamed_answer_tells_its_failures_the_same_way(h):
    h.allow(h.mate)
    refused = LlmGatewayError("provider_auth_failed", "GitHub did not accept the owner's Copilot authorization (HTTP 401).")

    h.gateway.script = [refused]
    response = h.sdk_post("/llm/complete", {**HELLO, "stream": True}, visitor=h.header(h.mate))
    assert (response.status_code, error_of(response)["code"]) == (424, "visitor_setup_required")

    h.gateway.script = [{"type": "delta", "text": "Hel"}, refused]
    response = h.sdk_post("/llm/complete", {**HELLO, "stream": True}, visitor=h.header(h.mate))
    assert response.status_code == 200
    last = response.text.strip().split("\n\n")[-1]
    assert '"code": "visitor_setup_required"' in last and "the visitor's Copilot authorization" in last
    assert '"help_url": "%s/app#/connectors/llm"' % PORTAL in last
    assert [row.error_code for row in h.rows()] == ["provider_auth_failed", "provider_auth_failed"]


def test_each_member_has_a_day_of_their_own(h, monkeypatch):
    monkeypatch.setattr(app_budget, "utcnow", lambda: NOON)
    h.allow(h.mate)
    h.service.update(h.reload(), h.admin, daily_credits=1.0)
    h.db.add(
        AppExecution(
            app_id=h.app.id, owner_user_id=h.owner.id, visitor_user_id=h.mate.id, billed_user_id=h.mate.id,
            kind="llm", status="succeeded", credits=1.5, created_at=NOON,
        )
    )
    h.db.commit()

    response = h.sdk_post("/llm/complete", HELLO, visitor=h.header(h.mate))
    error = error_of(response)
    assert (response.status_code, error["code"]) == (429, "budget_exceeded")
    assert error["message"].startswith("mate has used their daily credits in this app")
    assert error["user_message"] == "You have used up today's AI budget in this app. It starts again in about 12 hours."
    assert response.headers["retry-after"] == str(12 * 3600)

    # What one member spent is nobody else's.
    assert h.sdk_post("/llm/complete", HELLO, visitor=h.header(h.owner)).status_code == 200
    budget = h.sdk_get("/app", visitor=h.header(h.mate)).json()["budget"]
    assert (budget["daily_credits"], budget["used_credits"]) == (1.0, 1.5)
    assert h.sdk_get("/app", visitor=h.header(h.owner)).json()["budget"]["used_credits"] == 0.004


def test_the_reads_describe_the_member_or_the_owner_when_they_are_shown_nobody(h):
    h.allow(h.mate)
    h.configs[h.mate.id] = {"llm": copilot_settings("mate")["llm"]}  # no Jira of their own

    info = h.sdk_get("/app").json()
    assert info["connectors_from"] == "visitor"
    assert [item["type"] for item in info["connectors"]] == ["jira"], "the owner's, for want of anybody"
    assert h.sdk_get("/app", visitor=h.header(h.mate)).json()["connectors"] == []
    assert h.sdk_get("/connectors", visitor=h.header(h.mate)).json() == {"connectors": []}
    assert [item["type"] for item in h.sdk_get("/connectors").json()["connectors"]] == ["jira"]

    h.service.update(h.reload(), h.owner, connectors_from="owner")
    assert h.sdk_get("/app", visitor=h.header(h.mate)).json()["connectors_from"] == "owner"


def test_on_the_owners_settings_a_grant_changes_nothing(h):
    h.service.update(h.reload(), h.owner, connectors_from="owner")
    for visitor in (None, h.header(h.mate), h.header(h.mate, grant=None)):
        assert h.sdk_post("/llm/complete", HELLO, visitor=visitor).status_code == 200
        assert h.gateway.calls[-1]["config"]["llm"]["api_key"] == "owner"
    assert [row.billed_user_id for row in h.rows()] == [None, None, None]
    assert [row.visitor_user_id for row in h.rows()] == [None, h.mate.id, h.mate.id]


# --- where the use is counted ---------------------------------------------------------------


def test_usage_is_counted_for_whoever_paid_for_it(h):
    day = date(2026, 12, 1)
    for billed, credits in ((None, 1.0), (h.mate.id, 2.0), (h.mate.id, 0.5)):
        h.db.add(
            AppExecution(
                app_id=h.app.id, owner_user_id=h.owner.id, visitor_user_id=h.mate.id, billed_user_id=billed,
                kind="llm", status="succeeded", model="gpt-6-sol", input_tokens=10, output_tokens=5, credits=credits,
                created_at=datetime(2026, 12, 1, 9, 0, 0),
            )
        )
    h.db.commit()
    UsageRollupService(h.db).rollup_day(day)
    h.db.commit()
    spent = {row.user_id: row.credits for row in h.db.query(UsageDailyRollup).filter(UsageDailyRollup.app_id == h.app.id)}
    assert spent == {h.owner.id: 1.0, h.mate.id: 2.5}


# --- the member's own view of the app -------------------------------------------------------


def test_a_member_sees_what_they_allowed_and_can_take_it_back(h):
    h.viewer["user"] = h.mate
    seen = h.client.get(f"/api/apps/{h.app.id}").json()
    assert (seen["connectors_from"], seen["my_consent"]) == ("visitor", None)

    h.allow(h.mate)
    seen = h.client.get(f"/api/apps/{h.app.id}").json()
    assert seen["my_consent"]["llm"] is True
    assert (seen["my_consent"]["uses"], seen["my_consent"]["write"]) == (["github", "jira"], ["github"])

    after = h.client.delete(f"/api/apps/{h.app.id}/consent")
    assert after.status_code == 200 and after.json()["my_consent"] is None
    assert app_consent.consent_of(h.db, h.app.id, h.mate.id) is None
    # Nothing to take back is no error, and somebody the app is not open to learns nothing.
    assert h.client.delete(f"/api/apps/{h.app.id}/consent").status_code == 200
    h.viewer["user"] = h.other
    assert h.client.delete(f"/api/apps/{h.app.id}/consent").status_code == 404


def test_the_owner_changes_the_choice_through_the_api(h, monkeypatch):
    h.viewer["user"] = h.owner
    settings = h.client.get("/api/apps/settings").json()
    assert settings["connectors_from"] == ["owner", "visitor"]
    changed = h.client.patch(f"/api/apps/{h.app.id}", json={"connectors_from": "owner"})
    assert changed.status_code == 200 and changed.json()["connectors_from"] == "owner"
    refused = h.client.patch(f"/api/apps/{h.app.id}", json={"connectors_from": "nobody"})
    assert refused.status_code == 422 and "connectors_from_invalid" in refused.text
    h.viewer["user"] = h.mate
    assert h.client.patch(f"/api/apps/{h.app.id}", json={"connectors_from": "visitor"}).status_code == 403
