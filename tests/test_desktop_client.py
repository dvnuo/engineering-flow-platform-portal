"""The desktop app's side of the Portal: approving a sign-in, the token, the member's connectors and the downloads."""

import base64
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from fastapi.testclient import TestClient

from _apps_helpers import add_group, add_user, make_database, remove_from_allowlist
from app.config import get_settings
from app.db import get_db
from app.i18n import translate
from app.models.desktop_token import DesktopToken
from app.services.connector_registry import get_connector_spec
from app.services.desktop import catalogue, release as app_release, signin, tokens, tools_config
from app.services.group_service import GroupService
from app.services.runtime_profile_seed_service import RuntimeProfileSeedService
from app.services.runtime_profile_service import RuntimeProfileService

VERIFIER = "v" * 43
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")
STATE = "state-of-this-sign-in"
PORT = 49152
ASK = {"challenge": CHALLENGE, "state": STATE, "port": str(PORT), "name": "ALICE-PC"}

JIRA_EXE = b"MZ jira build 7"
AWS_ZIP = b"PK\x03\x04 aws folder"

PLATFORM_SEED = {
    "jenkins": {
        "enabled": True,
        "instances": [{"name": "ci", "url": "https://jenkins.corp.example/", "username": "svc-ci", "api_token": "platform-jenkins-token"}],
    },
    "heet": {"enabled": True, "token": "platform-heet-token"},
}
GROUP_CONFLUENCE = {
    "enabled": True,
    "instances": [{"name": "wiki", "url": "https://wiki.corp.example", "username": "someone", "token": "group-wiki-pat"}],
}
MEMBER_JIRA = {
    "enabled": True,
    "instances": [
        {"name": "cloud", "url": "https://acme.atlassian.net", "username": "alice@example.com", "token": "cloud-api-token", "api_version": "3"},
        {"name": "dc", "url": "https://jira.corp.example/", "username": "alice", "token": "dc-personal-token"},
        {"name": "old", "url": "https://old.corp.example", "token": "never-sent", "enabled": False},
    ],
}


@pytest.fixture
def harness(monkeypatch, tmp_path):
    from app.main import app
    import app.desktop_pages as pages
    import app.web as web_module

    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "jira.exe").write_bytes(JIRA_EXE)
    (tools / "confluence.exe").write_bytes(b"MZ confluence")
    (tools / "aws.zip").write_bytes(AWS_ZIP)
    (tools / "saml2aws.exe").write_bytes(b"MZ saml2aws")
    (tools / "rogue.exe").write_bytes(b"MZ not a tool the Portal knows")
    (tmp_path / "secret.txt").write_text("outside the tools directory")
    monkeypatch.setattr(get_settings(), "desktop_tools_dir", str(tools))
    monkeypatch.setattr(get_settings(), "heet_base_url", "https://heet.corp.example/")
    catalogue.reset_digests()

    factory, _engine = make_database()
    db = factory()
    RuntimeProfileSeedService(db).save_seed(PLATFORM_SEED)
    add_group(db, "Default", is_default=True)
    dev = add_group(db, "Dev")
    GroupService(db).save_group_defaults(dev, {"confluence": GROUP_CONFLUENCE}, {"confluence": "custom"})
    alice = add_user(db, "alice", group=dev, nickname="Alice <b>A</b>")
    bob = add_user(db, "bob", group=dev)
    service = RuntimeProfileService(db)
    row = service.get_or_create_for_user(alice)
    config = json.loads(row.config_json)
    config["jira"] = MEMBER_JIRA
    service.save_config(row, config)

    def override_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db
    monkeypatch.setattr(pages, "SessionLocal", factory)
    viewer = {"value": (None, "missing_session")}
    monkeypatch.setattr(web_module, "_session_user_access", lambda _request: viewer["value"])
    monkeypatch.setattr(web_module, "sso_enabled", lambda: True)
    monkeypatch.setattr(web_module, "sso_authorize_url", lambda state="": "https://idp.example.com/authorize")

    client = TestClient(app)
    try:
        yield SimpleNamespace(client=client, db=db, alice=alice, bob=bob, viewer=viewer, web=web_module, tools=tools, factory=factory)
    finally:
        app.dependency_overrides.pop(get_db, None)
        db.close()
        catalogue.reset_digests()


def _as(harness, user):
    harness.viewer["value"] = (user, None)


def _form_token(page_text):
    return re.search(r'name="token" value="([^"]+)"', page_text).group(1)


def _approve(harness, user, ask=ASK):
    """The member allows the request in their browser; returns the code the app is sent."""
    _as(harness, user)
    page = harness.client.get("/desktop/authorize", params=ask)
    assert page.status_code == 200
    answer = harness.client.post(
        "/desktop/authorize",
        data={**ask, "token": _form_token(page.text), "answer": "allow"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    location = urlsplit(answer.headers["location"])
    assert (location.scheme, location.netloc, location.path) == ("http", f"127.0.0.1:{ask['port']}", "/callback")
    query = parse_qs(location.query)
    assert query["state"] == [ask["state"]]
    return query["code"][0]


def _sign_in(harness, user, name="ALICE-PC"):
    code = _approve(harness, user)
    harness.viewer["value"] = (None, "missing_session")  # the app itself has no cookie
    issued = harness.client.post("/api/desktop/token", json={"code": code, "verifier": VERIFIER, "name": name})
    assert issued.status_code == 200, issued.text
    return issued.json()["token"]


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _profile(harness, token, **headers):
    response = harness.client.get("/api/desktop/profile", headers={**_bearer(token), **headers})
    assert response.status_code == 200, response.text
    return response.json()


def _connector(profile, connector_id):
    return next(item for item in profile["connectors"] if item["id"] == connector_id)


# --- a deployment without tools has no desktop side ----------------------------------------


def test_everything_answers_404_without_a_tools_directory(harness, monkeypatch):
    token = _sign_in(harness, harness.alice)
    monkeypatch.setattr(get_settings(), "desktop_tools_dir", "")
    _as(harness, harness.alice)
    assert harness.client.get("/desktop/authorize", params=ASK).status_code == 404
    assert harness.client.get("/desktop/devices").status_code == 404
    assert harness.client.post("/api/desktop/token", json={}).status_code == 404
    assert harness.client.get("/api/desktop/profile", headers=_bearer(token)).status_code == 404
    assert harness.client.get("/api/desktop/tools/jira", headers=_bearer(token)).status_code == 404
    # The account menu has no link to a page that is not there.
    assert catalogue.desktop_enabled() is False


def test_a_tools_directory_with_no_tool_in_it_is_no_desktop_side(harness, monkeypatch, tmp_path):
    # An image built without scripts/prepare-desktop-tools.sh: the directory and its README, no tool.
    token = _sign_in(harness, harness.alice)
    bare = tmp_path / "image-without-tools"
    bare.mkdir()
    (bare / "README.md").write_text("only the README")
    (bare / "rogue.exe").write_bytes(b"MZ not a tool the Portal knows")
    monkeypatch.setattr(get_settings(), "desktop_tools_dir", str(bare))
    _as(harness, harness.alice)
    assert catalogue.desktop_enabled() is False
    assert harness.client.get("/desktop/authorize", params=ASK).status_code == 404
    assert harness.client.get("/api/desktop/profile", headers=_bearer(token)).status_code == 404
    assert harness.web.templates.env.globals["desktop_enabled"]() is False

    # One tool is enough, a helper or a folder included.
    (bare / "saml2aws.zip").write_bytes(AWS_ZIP)
    assert catalogue.desktop_enabled() is True
    assert harness.client.get("/api/desktop/profile", headers=_bearer(token)).status_code == 200

    monkeypatch.setattr(get_settings(), "desktop_tools_dir", str(tmp_path / "not-there"))
    assert catalogue.desktop_enabled() is False


# --- the approval page -----------------------------------------------------------------------


def test_signed_out_goes_to_sign_in_and_comes_back_to_the_same_request(harness):
    response = harness.client.get("/desktop/authorize", params=ASK, follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == f"/login/sso?next={quote('/desktop/authorize', safe='')}"
    assert response.headers["cache-control"] == "no-store"
    parked = response.cookies.get(signin.REQUEST_COOKIE)
    assert parked and CHALLENGE not in response.headers["location"]

    # The sign-in pages accept that address as one to come back to, with nothing added to it.
    assert harness.web._safe_next_path("/desktop/authorize") == "/desktop/authorize"
    assert harness.web._safe_next_path("/desktop/devices") == "/desktop/devices"
    for elsewhere in ("/desktop/authorize?port=1", "/desktop/authorize/", "/desktop", "//evil.example/desktop/authorize"):
        assert harness.web._safe_next_path(elsewhere) == "", elsewhere

    # Signed in, the bare address shows the request that waited.
    _as(harness, harness.alice)
    harness.client.cookies.set(signin.REQUEST_COOKIE, parked, path="/desktop/authorize")
    page = harness.client.get("/desktop/authorize")
    assert page.status_code == 200
    assert "ALICE-PC" in page.text
    assert f'name="challenge" value="{CHALLENGE}"' in page.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]


def test_the_sign_in_script_knows_the_two_desktop_paths():
    from pathlib import Path

    js = (Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "auth_form.js").read_text(encoding="utf-8")
    assert 'candidate === "/desktop/authorize" || candidate === "/desktop/devices"' in js


def test_the_page_names_the_computer_and_escapes_what_it_was_given(harness):
    _as(harness, harness.alice)
    page = harness.client.get("/desktop/authorize", params={**ASK, "name": "<script>alert(1)</script>\r\nPC"})
    assert page.status_code == 200
    assert "<script>alert(1)</script>" not in page.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt; PC" in page.text
    # The member's own name is escaped too.
    assert "Alice &lt;b&gt;A&lt;/b&gt;" in page.text


@pytest.mark.parametrize(
    "bad",
    [
        {"challenge": "short"},
        {"state": "no spaces allowed"},
        {"port": "80"},
        {"port": "70000"},
        {"port": "abc"},
    ],
)
def test_a_request_that_is_not_the_apps_is_refused(harness, bad):
    _as(harness, harness.alice)
    page = harness.client.get("/desktop/authorize", params={**ASK, **bad})
    assert page.status_code == 400
    assert 'data-desktop-authorize="invalid"' in page.text
    answer = harness.client.post("/desktop/authorize", data={**ASK, **bad, "answer": "allow"}, follow_redirects=False)
    assert answer.status_code == 400


def test_a_bare_visit_has_nothing_to_approve(harness):
    _as(harness, harness.alice)
    assert harness.client.get("/desktop/authorize").status_code == 400


def test_cancel_tells_the_app_no_and_issues_nothing(harness):
    _as(harness, harness.alice)
    answer = harness.client.post("/desktop/authorize", data={**ASK, "answer": "deny"}, follow_redirects=False)
    assert answer.status_code == 303
    query = parse_qs(urlsplit(answer.headers["location"]).query)
    assert query == {"error": ["denied"], "state": [STATE]}


def test_allow_needs_the_form_this_member_was_shown(harness):
    _as(harness, harness.bob)
    bobs = _form_token(harness.client.get("/desktop/authorize", params=ASK).text)
    _as(harness, harness.alice)
    for token in ("", "made-up", bobs):
        answer = harness.client.post("/desktop/authorize", data={**ASK, "token": token, "answer": "allow"}, follow_redirects=False)
        assert answer.status_code == 200  # the page again, and no redirect to the app
        assert "location" not in answer.headers
    # A form made for another computer's request does not approve this one.
    other = _form_token(harness.client.get("/desktop/authorize", params={**ASK, "port": "50000"}).text)
    answer = harness.client.post("/desktop/authorize", data={**ASK, "token": other, "answer": "allow"}, follow_redirects=False)
    assert answer.status_code == 200


def test_a_member_without_access_approves_nothing(harness):
    harness.viewer["value"] = (harness.alice, "not_allowlisted")
    page = harness.client.get("/desktop/authorize", params=ASK, follow_redirects=False)
    assert page.status_code == 302 and page.headers["location"] == "/unauthorized"
    answer = harness.client.post("/desktop/authorize", data={**ASK, "answer": "allow"}, follow_redirects=False)
    assert answer.headers["location"] == "/unauthorized"


# --- the token -------------------------------------------------------------------------------


def test_the_code_and_the_verifier_make_one_token(harness):
    code = _approve(harness, harness.alice)
    harness.viewer["value"] = (None, "missing_session")
    body = {"code": code, "verifier": VERIFIER, "name": "ALICE-PC"}
    issued = harness.client.post("/api/desktop/token", json=body)
    assert issued.status_code == 200
    assert issued.headers["cache-control"] == "no-store"
    payload = issued.json()
    assert tokens.TOKEN_RE.match(payload["token"])
    assert payload["user"] == {"username": "alice", "name": "Alice <b>A</b>"}

    # Only the hash is stored.
    row = harness.db.query(DesktopToken).one()
    assert row.token_hash == hashlib.sha256(payload["token"].encode()).hexdigest()
    assert row.device_name == "ALICE-PC" and row.user_id == harness.alice.id
    assert payload["token"] not in json.dumps([row.token_hash, row.grant_id, row.device_name])

    # The same code a second time makes nothing.
    again = harness.client.post("/api/desktop/token", json=body)
    assert again.status_code == 400
    assert isinstance(again.json()["detail"], str)
    assert harness.db.query(DesktopToken).count() == 1


@pytest.mark.parametrize("verifier", ["w" * 43, "", "v" * 42, None])
def test_the_code_is_worth_nothing_without_the_verifier(harness, verifier):
    code = _approve(harness, harness.alice)
    refused = harness.client.post("/api/desktop/token", json={"code": code, "verifier": verifier, "name": "X"})
    assert refused.status_code == 400
    assert harness.db.query(DesktopToken).count() == 0


def test_a_made_up_or_old_code_is_refused(harness, monkeypatch):
    for body in (b"", b"not json", b"[]", json.dumps({"code": "made-up", "verifier": VERIFIER}).encode()):
        refused = harness.client.post("/api/desktop/token", content=body, headers={"Content-Type": "application/json"})
        assert refused.status_code == 400, body
    code = _approve(harness, harness.alice)
    monkeypatch.setattr(signin, "CODE_MAX_AGE", -1)
    assert harness.client.post("/api/desktop/token", json={"code": code, "verifier": VERIFIER}).status_code == 400


def test_a_member_who_lost_access_between_allow_and_exchange_gets_no_token(harness):
    code = _approve(harness, harness.alice)
    remove_from_allowlist(harness.db, "alice")
    assert harness.client.post("/api/desktop/token", json={"code": code, "verifier": VERIFIER}).status_code == 400


def test_calls_need_the_token_and_nothing_else_signs_the_app_in(harness):
    token = _sign_in(harness, harness.alice)
    _as(harness, harness.alice)  # a browser session is not a desktop sign-in
    for headers in ({}, {"Authorization": "Bearer"}, {"Authorization": "Bearer efpd_" + "x" * 43}, {"Authorization": f"Basic {token}"}):
        response = harness.client.get("/api/desktop/profile", headers=headers)
        assert response.status_code == 401, headers
        assert response.headers["www-authenticate"] == "Bearer"
    assert harness.client.get("/api/desktop/profile", headers=_bearer(token)).status_code == 200


def test_signing_out_ends_the_token(harness):
    token = _sign_in(harness, harness.alice)
    assert harness.client.delete("/api/desktop/token", headers=_bearer(token)).status_code == 204
    assert harness.client.get("/api/desktop/profile", headers=_bearer(token)).status_code == 401
    assert harness.client.delete("/api/desktop/token", headers=_bearer(token)).status_code == 401


def test_a_member_who_lost_access_is_signed_out(harness):
    token = _sign_in(harness, harness.alice)
    remove_from_allowlist(harness.db, "alice")
    assert harness.client.get("/api/desktop/profile", headers=_bearer(token)).status_code == 401
    assert harness.client.get("/api/desktop/tools/jira", headers=_bearer(token)).status_code == 401


def test_an_idle_sign_in_ends_and_a_used_one_does_not(harness):
    token = _sign_in(harness, harness.alice)
    now = datetime.utcnow()
    assert tokens.find(harness.db, token, now=now + timedelta(days=tokens.IDLE_DAYS - 1)) is not None
    assert tokens.find(harness.db, token, now=now + timedelta(days=tokens.IDLE_DAYS + 1)) is None

    row = tokens.find(harness.db, token)
    assert tokens.note_use(harness.db, row, now=now + timedelta(minutes=1)) is False  # noted a moment ago
    later = now + timedelta(days=tokens.IDLE_DAYS - 1)
    assert tokens.note_use(harness.db, row, now=later) is True
    harness.db.expire_all()
    assert tokens.find(harness.db, token, now=later + timedelta(days=2)) is not None


def test_the_oldest_sign_ins_make_room(harness, monkeypatch):
    monkeypatch.setattr(tokens, "MAX_TOKENS_PER_MEMBER", 2)
    start = datetime.utcnow()
    made = [tokens.issue(harness.db, harness.alice.id, f"grant-{index}", f"PC-{index}", now=start + timedelta(seconds=index)) for index in range(3)]
    assert [row.device_name for row in tokens.list_for(harness.db, harness.alice.id)] == ["PC-2", "PC-1"]
    assert tokens.find(harness.db, made[0]) is None and tokens.find(harness.db, made[2]) is not None
    # One approval makes one token.
    assert tokens.issue(harness.db, harness.alice.id, "grant-2", "again") is None


# --- the member's connectors -----------------------------------------------------------------


def test_the_profile_lists_the_desktop_connectors_in_the_portals_order(harness):
    profile = _profile(harness, _sign_in(harness, harness.alice))
    assert profile["user"] == {"username": "alice", "name": "Alice <b>A</b>"}
    assert profile["settings_url"] == "/app#/connectors"
    assert [item["id"] for item in profile["connectors"]] == ["jira", "confluence", "jenkins", "nexus", "heet", "aws", "splunk", "pgsql"]
    assert {item["id"]: item["source"] for item in profile["connectors"]} == {
        "jira": "member",
        "confluence": "group",
        "jenkins": "platform",
        "heet": "platform",
        "nexus": "",
        "aws": "",
        "splunk": "",
        "pgsql": "",
    }
    assert _connector(profile, "aws")["tools"] == ["aws-auth", "aws", "kubectl", "adfs-assume", "saml2aws"]
    for name in ("nexus", "aws", "splunk", "pgsql"):
        row = _connector(profile, name)
        assert (row["configured"], row["config"], row["secrets"], row["hosts"]) == (False, None, {}, [])


def test_a_members_own_jira_arrives_without_its_credentials_in_the_file(harness):
    jira = _connector(_profile(harness, _sign_in(harness, harness.alice)), "jira")
    assert jira["configured"] is True
    assert jira["hosts"] == ["https://acme.atlassian.net", "https://jira.corp.example"]
    assert jira["config"] == {
        "jira": {
            "default_instance": "cloud",
            "instances": [
                {
                    "name": "cloud",
                    "base_url": "https://acme.atlassian.net",
                    "rest_path": "/rest/api/3",
                    "api_version": "3",
                    # Atlassian Cloud: the API token goes with the account email.
                    "auth": {"type": "basic_api_key", "username": "alice@example.com", "api_key": "${EFPD_S1}"},
                },
                {
                    "name": "dc",
                    "base_url": "https://jira.corp.example",
                    "rest_path": "/rest/api/2",
                    "api_version": "2",
                    # Data Center: a personal access token is Bearer, and the username is left out.
                    "auth": {"type": "bearer_token", "token": "${EFPD_S2}"},
                },
            ],
        }
    }
    assert jira["secrets"] == {"EFPD_S1": "cloud-api-token", "EFPD_S2": "dc-personal-token"}
    text = json.dumps(jira["config"])
    assert "cloud-api-token" not in text and "dc-personal-token" not in text and "never-sent" not in json.dumps(jira)


def test_group_and_platform_defaults_are_handed_down(harness):
    profile = _profile(harness, _sign_in(harness, harness.alice))
    confluence = _connector(profile, "confluence")
    assert confluence["config"]["confluence"]["instances"] == [
        {"name": "wiki", "base_url": "https://wiki.corp.example", "rest_path": "/rest/api", "auth": {"type": "bearer_token", "token": "${EFPD_S1}"}}
    ]
    assert confluence["secrets"] == {"EFPD_S1": "group-wiki-pat"}

    jenkins = _connector(profile, "jenkins")
    assert jenkins["config"]["jenkins"] == {
        "default_instance": "ci",
        "instances": [
            {
                "name": "ci",
                "base_url": "https://jenkins.corp.example",
                "rest_path": "",
                "auth": {"type": "basic_api_key", "username": "svc-ci", "api_key": "${EFPD_S1}"},
            }
        ],
    }
    assert jenkins["secrets"] == {"EFPD_S1": "platform-jenkins-token"}

    heet = _connector(profile, "heet")
    assert heet["config"] == {"heet": {"token": "${EFPD_S1}"}}
    assert heet["secrets"] == {"EFPD_S1": "platform-heet-token"}
    assert heet["hosts"] == ["https://heet.corp.example"]


def test_every_secret_name_is_one_the_app_accepts(harness):
    profile = _profile(harness, _sign_in(harness, harness.alice))
    names = [name for item in profile["connectors"] for name in item["secrets"]]
    assert names and all(re.fullmatch(r"EFPD_[A-Z0-9_]{1,56}", name) for name in names)


def test_another_member_gets_their_own_settings(harness):
    profile = _profile(harness, _sign_in(harness, harness.bob, name="BOB-PC"))
    assert profile["user"]["username"] == "bob"
    # Bob set no Jira up; the group's Confluence and the platform's Jenkins reach him too.
    assert _connector(profile, "jira")["configured"] is False
    assert _connector(profile, "confluence")["source"] == "group"
    assert "dc-personal-token" not in json.dumps(profile)


def test_titles_follow_the_language_the_app_asks_for(harness):
    token = _sign_in(harness, harness.alice)
    spec = get_connector_spec("jira")
    english = _connector(_profile(harness, token), "jira")
    assert english["title"] == "Jira" and english["about"] == spec.description
    for locale in ("zh-Hans", "zh-Hant-HK"):
        translated = _connector(_profile(harness, token, **{"Accept-Language": locale}), "jira")
        assert translated["about"] == translate(locale, spec.description) != spec.description


# --- the tools' configuration, section by section ---------------------------------------------


def test_a_connector_that_is_switched_off_or_empty_renders_nothing():
    for config in (
        {},
        {"jira": {"enabled": False, "instances": [{"url": "https://jira.corp.example", "token": "t"}]}},
        {"jira": {"enabled": True, "instances": [{"name": "no address", "token": "t"}]}},
        {"jira": {"enabled": True, "instances": "not a list"}},
        {"jira": "not a section"},
    ):
        rendered = tools_config.render("jira", config)
        assert (rendered.config, rendered.secrets, rendered.hosts) == ({}, {}, []), config
    assert tools_config.render("heet", {"heet": {"enabled": True, "token": "  "}}).config == {}
    assert tools_config.render("heet", {"heet": {"enabled": False, "token": "t"}}).config == {}
    assert tools_config.render("aws", {"aws": {"enabled": True}}).config == {}
    assert tools_config.render("pgsql", {"pgsql": {"enabled": False, "instances": [{"host": "db"}]}}).config == {}
    assert tools_config.render("github", {"github": {"enabled": True, "api_token": "t"}}).config == {}
    assert tools_config.render("jira", None).config == {}


def test_instances_get_unique_names_defaults_and_the_right_sign_in():
    config = {
        "jenkins": {"enabled": True, "url": "https://old-jenkins.corp.example/", "username": "u", "password": "p"},
        "nexus": {
            "instances": [
                {"url": "https://nexus-a.corp.example", "token": "bare-token"},
                {"name": "same", "url": "https://nexus-b.corp.example", "username": "u", "password": "p", "token": "ignored"},
                {"name": "same", "baseUrl": "https://nexus-c.corp.example/", "username": "u", "api_key": "k"},
                {"name": "anonymous", "uri": "https://nexus-d.corp.example"},
            ],
            "default_instance": "gone",
        },
        "splunk": {
            "instances": [
                {
                    "name": "logs",
                    "url": "https://splunk.corp.example:8089",
                    "token": "splunk-token",
                    "default_index": "main",
                    "default_earliest": "",
                    "max_results": "500",
                    "app": "search",
                    "proxy": "none",
                }
            ]
        },
    }
    jenkins = tools_config.render("jenkins", config)
    # A Jenkins section from before it had instances is one row.
    assert jenkins.config == {
        "jenkins": {
            "default_instance": "jenkins",
            "instances": [
                {
                    "name": "jenkins",
                    "base_url": "https://old-jenkins.corp.example",
                    "rest_path": "",
                    "auth": {"type": "basic_password", "username": "u", "password": "${EFPD_S1}"},
                }
            ],
        }
    }

    nexus = tools_config.render("nexus", config)
    rows = nexus.config["nexus"]["instances"]
    assert [row["name"] for row in rows] == ["nexus-1", "same", "same-2", "anonymous"]
    assert nexus.config["nexus"]["default_instance"] == "nexus-1"  # the named default is not there
    assert [row.get("auth", {}).get("type") for row in rows] == ["bearer_token", "basic_password", "basic_api_key", None]
    assert nexus.secrets == {"EFPD_S1": "bare-token", "EFPD_S2": "p", "EFPD_S3": "k"}

    splunk = tools_config.render("splunk", config).config["splunk"]["instances"][0]
    assert splunk == {
        "name": "logs",
        "base_url": "https://splunk.corp.example:8089",
        "rest_path": "",
        "default_index": "main",
        "max_results": 500,  # a number, as the tools read it from a file
        "app": "search",
        "auth": {"type": "bearer_token", "token": "${EFPD_S1}"},
    }  # and no proxy: the tool follows the computer's own


def test_aws_and_pgsql_keep_their_shape_without_what_only_a_pod_needs():
    config = {
        "aws": {
            "enabled": True,
            "provider": "adfs-assume",
            "domain": "CORP",
            "username": "alice",
            "password": "directory-password",
            "idp_url": "https://adfs.corp.example/adfs/ls",
            "session_duration_seconds": "3600",
            "kubeconfig_path": "/home/assistant/.kube/config",
            "accounts": [{"name": "dev", "account_id": "111111111111", "role": "ReadOnly", "regions": ["ap-east-1"]}],
        },
        "pgsql": {
            "access": "read_only",
            "max_rows": 200,
            "instances": [
                {"name": "orders", "host": "db.corp.example", "port": "5432", "database": "orders", "username": "ro", "password": "db-password", "proxy": "corp"}
            ],
        },
    }
    aws = tools_config.render("aws", config)
    assert aws.config == {
        "aws": {
            "enabled": True,
            "provider": "adfs-assume",
            "domain": "CORP",
            "username": "alice",
            "password": "${EFPD_S1}",
            "idp_url": "https://adfs.corp.example/adfs/ls",
            "session_duration_seconds": 3600,
            "accounts": [{"name": "dev", "account_id": "111111111111", "role": "ReadOnly", "regions": ["ap-east-1"]}],
        }
    }
    assert aws.secrets == {"EFPD_S1": "directory-password"}
    assert aws.hosts == ["https://adfs.corp.example/adfs/ls", "https://sts.amazonaws.com"]
    # The member's settings themselves are left as they were.
    assert config["aws"]["password"] == "directory-password" and "kubeconfig_path" in config["aws"]

    pgsql = tools_config.render("pgsql", config)
    assert pgsql.config["pgsql"]["instances"] == [
        {"name": "orders", "host": "db.corp.example", "port": 5432, "database": "orders", "username": "ro", "password": "${EFPD_S1}"}
    ]
    assert pgsql.secrets == {"EFPD_S1": "db-password"} and pgsql.hosts == []


# --- the downloads -------------------------------------------------------------------------


def test_the_profile_offers_the_tools_the_portal_has(harness):
    profile = _profile(harness, _sign_in(harness, harness.alice))
    tools = {tool["name"]: tool for tool in profile["tools"]}
    assert list(tools) == ["jira", "confluence", "aws", "saml2aws"]  # the files that are there, and no stranger's
    assert tools["jira"] == {
        "name": "jira",
        "about": catalogue.tool_spec("jira").about,
        "hidden": False,
        "config": True,
        "size": len(JIRA_EXE),
        "sha256": hashlib.sha256(JIRA_EXE).hexdigest(),
        "archive": "",
        "entry": "",
        "url": "/api/desktop/tools/jira",
    }
    assert (tools["aws"]["archive"], tools["aws"]["config"], tools["aws"]["hidden"]) == ("zip", False, False)
    assert (tools["saml2aws"]["hidden"], tools["saml2aws"]["about"]) == (True, "")


def test_a_rebuilt_tool_is_offered_with_its_new_hash(harness):
    token = _sign_in(harness, harness.alice)
    before = next(tool for tool in _profile(harness, token)["tools"] if tool["name"] == "jira")
    (harness.tools / "jira.exe").write_bytes(b"MZ jira build 8, a little longer")
    after = next(tool for tool in _profile(harness, token)["tools"] if tool["name"] == "jira")
    assert after["sha256"] == hashlib.sha256(b"MZ jira build 8, a little longer").hexdigest() != before["sha256"]


def test_a_download_is_the_file_and_only_a_known_tool(harness):
    token = _sign_in(harness, harness.alice)
    response = harness.client.get("/api/desktop/tools/jira", headers=_bearer(token))
    assert response.status_code == 200 and response.content == JIRA_EXE
    assert response.headers["cache-control"] == "no-store"
    assert harness.client.get("/api/desktop/tools/aws", headers=_bearer(token)).content == AWS_ZIP
    for name in ("rogue", "kubectl", "jira.exe", "..%2Fsecret.txt", "%2e%2e%2fsecret.txt", "JIRA"):
        assert harness.client.get(f"/api/desktop/tools/{name}", headers=_bearer(token)).status_code == 404, name
    assert harness.client.get("/api/desktop/tools/jira").status_code == 401


def test_the_image_is_built_with_the_tools_the_catalogue_names():
    root = Path(__file__).resolve().parents[1]
    script = (root / "scripts" / "prepare-desktop-tools.sh").read_text(encoding="utf-8")
    # A shell script with Windows line ends does not run where the image is built.
    assert "\r" not in script
    assert "*.sh text eol=lf" in (root / ".gitattributes").read_text(encoding="utf-8")

    def listed(name):
        found = re.search(rf'^{name}="([^"]*)"$', script, re.MULTILINE)
        assert found, name
        return found.group(1).split()

    built, provided = listed("BUILT_TOOLS"), listed("PROVIDED_TOOLS")
    assert not set(built) & set(provided)
    assert sorted(built + provided) == sorted(spec.name for spec in catalogue.TOOL_SPECS)
    # The app itself comes with the statement its build signed, under the names the Portal looks for.
    assert f'"$STAGE/{app_release.APP_FILE}"' in script and f'"$STAGE/{app_release.RELEASE_FILE}"' in script
    assert '"$OUTPUT_DIR"/*.json' in script
    # Every tool the script is given has a source to be given from.
    for name in provided:
        assert re.search(rf"^    {re.escape(name)}\) printf '%s' \"\$\{{DESKTOP_[A-Z0-9_]+_SOURCE:-\}}\" ;;$", script, re.MULTILINE), name

    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY desktop-tools/ /opt/efp-desktop-tools/" in dockerfile
    assert "ENV EFP_DESKTOP_TOOLS_DIR=/opt/efp-desktop-tools" in dockerfile
    # The directory is in the repository, or the image would not build; what the script puts there is not.
    assert (root / "desktop-tools" / "README.md").is_file()
    ignored = (root / ".gitignore").read_text(encoding="utf-8").split()
    assert "desktop-tools/*" in ignored and "!desktop-tools/README.md" in ignored


# --- the computers signed in ---------------------------------------------------------------


def test_a_member_sees_their_computers_and_removes_one(harness):
    mine = _sign_in(harness, harness.alice, name="ALICE-PC")
    other = _sign_in(harness, harness.alice, name="ALICE-LAPTOP")
    bobs = _sign_in(harness, harness.bob, name="BOB-PC")

    harness.viewer["value"] = (None, "missing_session")
    # Whoever is not signed in is shown where to get the app, which links to the sign-in.
    signed_out = harness.client.get("/desktop/devices", follow_redirects=False)
    assert signed_out.status_code == 302 and signed_out.headers["location"] == "/desktop/download"

    _as(harness, harness.alice)
    page = harness.client.get("/desktop/devices")
    assert page.status_code == 200
    assert "ALICE-PC" in page.text and "ALICE-LAPTOP" in page.text and "BOB-PC" not in page.text
    form = _form_token(page.text)
    laptop = harness.db.query(DesktopToken).filter(DesktopToken.device_name == "ALICE-LAPTOP").one().id
    bob_row = harness.db.query(DesktopToken).filter(DesktopToken.device_name == "BOB-PC").one().id

    # Somebody else's computer, or a form that is not this member's, removes nothing.
    assert harness.client.post("/desktop/devices/remove", data={"id": bob_row, "token": form}, follow_redirects=False).headers["location"] == "/desktop/devices"
    assert harness.client.post("/desktop/devices/remove", data={"id": laptop, "token": "made-up"}, follow_redirects=False).headers["location"] == "/desktop/devices"
    assert harness.client.get("/api/desktop/profile", headers=_bearer(other)).status_code == 200

    removed = harness.client.post("/desktop/devices/remove", data={"id": laptop, "token": form}, follow_redirects=False)
    assert removed.status_code == 303 and removed.headers["location"] == "/desktop/devices?removed=1"
    assert harness.client.get("/api/desktop/profile", headers=_bearer(other)).status_code == 401
    assert harness.client.get("/api/desktop/profile", headers=_bearer(mine)).status_code == 200
    assert harness.client.get("/api/desktop/profile", headers=_bearer(bobs)).status_code == 200


def test_the_account_menu_links_to_the_computers_only_where_there_is_a_desktop_side(harness, monkeypatch):
    template = harness.web.templates.env.get_template("app.html")
    source = harness.web.templates.env.loader.get_source(harness.web.templates.env, "app.html")[0]
    assert "{% if desktop_enabled() %}" in source and 'href="/desktop/devices"' in source
    assert template is not None and harness.web.templates.env.globals["desktop_enabled"]() is True
    monkeypatch.setattr(get_settings(), "desktop_tools_dir", "")
    assert harness.web.templates.env.globals["desktop_enabled"]() is False


# --- the app itself ----------------------------------------------------------------------------

APP_EXE = b"MZ efp desktop 0.5.0"


def _offer_app(tools, version="0.5.0", program=APP_EXE, **changed):
    (tools / app_release.APP_FILE).write_bytes(program)
    statement = {"version": version, "size": len(program), "sha256": hashlib.sha256(program).hexdigest()}
    statement.update(changed)
    (tools / app_release.RELEASE_FILE).write_text(json.dumps(statement), encoding="utf-8")
    catalogue.reset_digests()


def test_the_app_itself_is_offered_as_its_build_described_it_without_a_sign_in(harness):
    assert harness.client.get("/api/desktop/release").status_code == 404
    assert harness.client.get(f"/api/desktop/release/{app_release.APP_FILE}").status_code == 404

    _offer_app(harness.tools)
    answer = harness.client.get("/api/desktop/release")
    assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store"
    assert answer.json() == {
        "version": "0.5.0",
        "size": len(APP_EXE),
        "sha256": hashlib.sha256(APP_EXE).hexdigest(),
        "minimum": "",
        "platform": "windows-amd64",
        "url": "/api/desktop/release/efp.exe",
    }
    program = harness.client.get(answer.json()["url"])
    assert program.status_code == 200 and program.content == APP_EXE
    assert 'filename="efp.exe"' in program.headers["content-disposition"]
    # The statement is not a tool, and no tool's address reaches the app.
    assert app_release.APP_FILE.removesuffix(".exe") not in {spec.name for spec in catalogue.TOOL_SPECS}


def test_the_signature_of_a_statement_from_before_0_9_is_left_out(harness):
    _offer_app(harness.tools, signature=base64.b64encode(b"s" * 64).decode())
    answer = harness.client.get("/api/desktop/release")
    assert answer.status_code == 200 and answer.json()["version"] == "0.5.0"
    assert "signature" not in answer.json()


def test_the_files_of_a_build_before_0_10_are_not_offered(harness):
    # The program was efp-desktop until 0.10.0; the Portal looks only for efp.
    (harness.tools / "efp-desktop.exe").write_bytes(APP_EXE)
    statement = {"version": "0.9.0", "size": len(APP_EXE), "sha256": hashlib.sha256(APP_EXE).hexdigest()}
    (harness.tools / "efp-desktop.release.json").write_text(json.dumps(statement), encoding="utf-8")
    catalogue.reset_digests()
    assert app_release.APP_FILE == "efp.exe" and app_release.RELEASE_FILE == "efp.release.json"
    assert harness.client.get("/api/desktop/release").status_code == 404
    assert harness.client.get("/api/desktop/release/efp-desktop.exe").status_code == 404


@pytest.mark.parametrize(
    "changed",
    [
        {"sha256": "0" * 64},
        {"size": len(APP_EXE) + 1},
        {"size": True},
        {"version": "newest"},
        {"version": "1"},
        {"version": 5},
    ],
)
def test_a_statement_that_does_not_describe_the_program_is_not_offered(harness, changed):
    _offer_app(harness.tools, **changed)
    assert app_release.current() is None
    assert harness.client.get("/api/desktop/release").status_code == 404
    assert harness.client.get(f"/api/desktop/release/{app_release.APP_FILE}").status_code == 404


def test_a_statement_alone_a_program_alone_or_an_oversized_statement_is_not_offered(harness):
    _offer_app(harness.tools)
    (harness.tools / app_release.APP_FILE).unlink()
    assert app_release.current() is None

    _offer_app(harness.tools)
    (harness.tools / app_release.RELEASE_FILE).unlink()
    assert app_release.current() is None

    _offer_app(harness.tools, note="x" * app_release.RELEASE_MAX_BYTES)
    assert app_release.current() is None
    (harness.tools / app_release.RELEASE_FILE).write_text("[1, 2]", encoding="utf-8")
    assert app_release.current() is None
    (harness.tools / app_release.RELEASE_FILE).write_text("{not json", encoding="utf-8")
    assert app_release.current() is None

    # A program that was replaced without its statement is no longer the one that was signed.
    _offer_app(harness.tools)
    assert app_release.current() is not None
    (harness.tools / app_release.APP_FILE).write_bytes(b"MZ another build, same name")
    catalogue.reset_digests()
    assert app_release.current() is None


def test_versions_compare_as_numbers():
    key = app_release.version_key
    assert key("0.5") == key("0.5.0") == (0, 5, 0, 0)
    assert key("0.10.0") > key("0.9.9") and key("1.0") > key("0.99.99.99")
    for not_a_version in ("", "5", "v0.5", "0.5-beta", "0.5.", "1.2.3.4.5", "0.1234567", None, 0.5):
        assert key(not_a_version) is None, not_a_version


def _asked_as(harness, token, agent, **headers):
    return harness.client.get("/api/desktop/profile", headers={**_bearer(token), "User-Agent": agent, **headers})


def test_an_app_older_than_the_portal_answers_is_told_to_update(harness, monkeypatch):
    token = _sign_in(harness, harness.alice)
    _offer_app(harness.tools)
    assert _asked_as(harness, token, "EFP-Desktop/0.1").status_code == 200  # no minimum: any app will do

    monkeypatch.setattr(get_settings(), "desktop_minimum_version", "0.5.0")
    assert harness.client.get("/api/desktop/release").json()["minimum"] == "0.5.0"
    for agent in ("EFP-Desktop/0.4.9", "EFP-Desktop/0.4", "Go-http-client/1.1", "EFP-Desktop/", "NotEFP-Desktop/0.3 EFP-Desktop/0.4.0"):
        refused = _asked_as(harness, token, agent)
        assert refused.status_code == 426, agent
        assert "too old" in refused.json()["detail"]
    for agent in ("EFP-Desktop/0.5.0", "EFP-Desktop/0.5", "EFP-Desktop/0.10.0 (Windows)", "EFP-Desktop/1.0"):
        assert _asked_as(harness, token, agent).status_code == 200, agent

    # Signing in is refused the same way, before the code is spent.
    code = _approve(harness, harness.alice)
    harness.viewer["value"] = (None, "missing_session")
    payload = {"code": code, "verifier": VERIFIER, "name": "ALICE-PC"}
    assert harness.client.post("/api/desktop/token", json=payload, headers={"User-Agent": "EFP-Desktop/0.4.0"}).status_code == 426
    assert harness.client.post("/api/desktop/token", json=payload, headers={"User-Agent": "EFP-Desktop/0.5.0"}).status_code == 200
    # The way out stays open to the app that was refused.
    assert harness.client.get("/api/desktop/release", headers={"User-Agent": "EFP-Desktop/0.1"}).status_code == 200
    assert harness.client.get(f"/api/desktop/release/{app_release.APP_FILE}", headers={"User-Agent": "EFP-Desktop/0.1"}).status_code == 200
    # A minimum that is not a version is no minimum.
    monkeypatch.setattr(get_settings(), "desktop_minimum_version", "newest")
    assert app_release.minimum_version() == ""
    assert _asked_as(harness, token, "EFP-Desktop/0.1").status_code == 200


def test_the_computers_page_offers_the_app_when_the_portal_has_it(harness):
    _as(harness, harness.alice)
    assert "data-desktop-download" not in harness.client.get("/desktop/devices").text
    _offer_app(harness.tools, version="0.6.1")
    page = harness.client.get("/desktop/devices").text
    assert 'href="/api/desktop/release/efp.exe"' in page and "data-desktop-download" in page
    assert "Download EFP Desktop 0.6.1 for Windows" in page


# --- a Mac --------------------------------------------------------------------------------------

MAC = "darwin-arm64"
MAC_JIRA = b"\xcf\xfa\xed\xfe jira for a Mac"
MAC_AWS = b"PK\x03\x04 aws folder for a Mac"
MAC_APP = b"PK\x03\x04 EFP Desktop.app"
MAC_APP_FILE = "efp-darwin-arm64.zip"
MAC_RELEASE_FILE = "efp-darwin-arm64.release.json"


def _offer_mac_app(tools, version="0.6.1", program=MAC_APP, **changed):
    home = tools / MAC
    home.mkdir(exist_ok=True)
    (home / MAC_APP_FILE).write_bytes(program)
    statement = {"version": version, "platform": MAC, "size": len(program), "sha256": hashlib.sha256(program).hexdigest()}
    statement.update(changed)
    (home / MAC_RELEASE_FILE).write_text(json.dumps(statement), encoding="utf-8")
    catalogue.reset_digests()


def test_a_mac_gets_the_tools_of_its_own_folder_and_windows_what_it_always_got(harness):
    token = _sign_in(harness, harness.alice)
    windows = _profile(harness, token)["tools"]
    # Nothing for a Mac yet: its profile is there, and lists no tools.
    mac = harness.client.get(f"/api/desktop/profile?platform={MAC}", headers=_bearer(token))
    assert mac.status_code == 200 and mac.json()["tools"] == []
    assert harness.client.get(f"/api/desktop/tools/jira?platform={MAC}", headers=_bearer(token)).status_code == 404

    home = harness.tools / MAC
    home.mkdir()
    (home / "jira").write_bytes(MAC_JIRA)
    (home / "aws.zip").write_bytes(MAC_AWS)
    (home / "confluence.exe").write_bytes(b"MZ a Windows name in the Mac's folder is nobody's")
    tools = {tool["name"]: tool for tool in harness.client.get(f"/api/desktop/profile?platform={MAC}", headers=_bearer(token)).json()["tools"]}
    assert list(tools) == ["jira", "aws"]
    assert tools["jira"] == {
        "name": "jira",
        "about": catalogue.tool_spec("jira").about,
        "hidden": False,
        "config": True,
        "size": len(MAC_JIRA),
        "sha256": hashlib.sha256(MAC_JIRA).hexdigest(),
        "archive": "",
        "entry": "",
        "url": f"/api/desktop/tools/jira?platform={MAC}",
    }
    assert (tools["aws"]["archive"], tools["aws"]["url"]) == ("zip", f"/api/desktop/tools/aws?platform={MAC}")
    assert harness.client.get(tools["jira"]["url"], headers=_bearer(token)).content == MAC_JIRA
    assert harness.client.get(tools["aws"]["url"], headers=_bearer(token)).content == MAC_AWS
    assert harness.client.get(tools["jira"]["url"]).status_code == 401

    # A Windows app asks as it always did and gets what it always got.
    assert _profile(harness, token)["tools"] == windows
    assert harness.client.get("/api/desktop/tools/jira", headers=_bearer(token)).content == JIRA_EXE
    assert harness.client.get("/api/desktop/tools/jira?platform=windows-amd64", headers=_bearer(token)).content == JIRA_EXE

    # A platform the Portal does not know has nothing here, and names no path.
    for address in (
        "/api/desktop/profile?platform=linux-amd64",
        "/api/desktop/tools/jira?platform=linux-amd64",
        "/api/desktop/tools/jira?platform=..%2Fdarwin-arm64",
        "/api/desktop/tools/jira?platform=darwin-arm64%2F..",
        "/api/desktop/release?platform=linux-amd64",
    ):
        assert harness.client.get(address, headers=_bearer(token)).status_code == 404, address


def test_a_portal_with_tools_for_a_mac_only_has_a_desktop_side(harness, monkeypatch, tmp_path):
    only_mac = tmp_path / "only-mac"
    (only_mac / MAC).mkdir(parents=True)
    monkeypatch.setattr(get_settings(), "desktop_tools_dir", str(only_mac))
    assert catalogue.desktop_enabled() is False
    (only_mac / MAC / "jira").write_bytes(MAC_JIRA)
    assert catalogue.desktop_enabled() is True
    assert catalogue.offered_tools() == [] and [tool["name"] for tool in catalogue.offered_tools(MAC)] == ["jira"]


def test_the_mac_app_is_offered_beside_the_windows_one_each_under_its_own_name(harness):
    assert harness.client.get(f"/api/desktop/release?platform={MAC}").status_code == 404
    assert harness.client.get(f"/api/desktop/release/{MAC_APP_FILE}").status_code == 404

    _offer_app(harness.tools)
    _offer_mac_app(harness.tools)
    answer = harness.client.get(f"/api/desktop/release?platform={MAC}")
    assert answer.status_code == 200 and answer.json() == {
        "version": "0.6.1",
        "size": len(MAC_APP),
        "sha256": hashlib.sha256(MAC_APP).hexdigest(),
        "minimum": "",
        "platform": MAC,
        "url": f"/api/desktop/release/{MAC_APP_FILE}",
    }
    download = harness.client.get(answer.json()["url"])
    assert download.status_code == 200 and download.content == MAC_APP
    assert f'filename="{MAC_APP_FILE}"' in download.headers["content-disposition"]
    # The Windows app's answer is its own.
    assert harness.client.get("/api/desktop/release").json()["version"] == "0.5.0"
    assert harness.client.get("/api/desktop/release/efp.exe").content == APP_EXE
    for name in (MAC_RELEASE_FILE, "efp.release.json", "jira.exe", "efp-linux-amd64.zip", "..%2Fsecret.txt"):
        assert harness.client.get(f"/api/desktop/release/{name}").status_code == 404, name


@pytest.mark.parametrize(
    "changed",
    [
        {"platform": "windows-amd64"},
        {"platform": ""},
        {"platform": None},
        {"platform": "darwin-amd64"},
        {"sha256": "0" * 64},
        {"version": "newest"},
    ],
)
def test_a_statement_for_another_platform_is_not_the_macs(harness, changed):
    _offer_mac_app(harness.tools, **changed)
    assert app_release.current(MAC) is None
    assert harness.client.get(f"/api/desktop/release?platform={MAC}").status_code == 404
    assert harness.client.get(f"/api/desktop/release/{MAC_APP_FILE}").status_code == 404


def test_a_statement_that_names_a_mac_is_not_the_windows_apps(harness):
    _offer_app(harness.tools, platform=MAC)
    assert app_release.current() is None
    _offer_app(harness.tools, platform="windows-amd64")
    assert app_release.current().version == "0.5.0"


def test_the_computers_page_offers_each_platforms_app(harness):
    _as(harness, harness.alice)
    _offer_mac_app(harness.tools, version="0.6.2")
    page = harness.client.get("/desktop/devices").text
    assert f'href="/api/desktop/release/{MAC_APP_FILE}"' in page and "Download EFP Desktop 0.6.2 for Mac" in page
    assert "for Windows" not in page
    _offer_app(harness.tools, version="0.6.1")
    page = harness.client.get("/desktop/devices").text
    assert "Download EFP Desktop 0.6.1 for Windows" in page and "Download EFP Desktop 0.6.2 for Mac" in page
    assert page.index("for Windows") < page.index("for Mac")


# --- the table ---------------------------------------------------------------------------------


def test_the_migration_makes_the_models_table_and_takes_it_away_again(tmp_path, monkeypatch):
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import UniqueConstraint, create_engine, inspect

    from app.db import Base
    from app.services.schema_guard import REQUIRED_PORTAL_TABLES, assert_portal_schema_ready

    database_url = f"sqlite:///{(tmp_path / 'desktop.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    config = Config(str(Path("alembic.ini")))
    config.set_main_option("sqlalchemy.url", database_url)
    try:
        command.upgrade(config, "head")
        engine = create_engine(database_url)
        try:
            inspector = inspect(engine)
            table = Base.metadata.tables["desktop_tokens"]
            assert "desktop_tokens" in REQUIRED_PORTAL_TABLES
            assert {column["name"] for column in inspector.get_columns("desktop_tokens")} == {column.name for column in table.columns}
            assert {index["name"] for index in inspector.get_indexes("desktop_tokens")} == {index.name for index in table.indexes}
            modeled = {item.name for item in table.constraints if isinstance(item, UniqueConstraint)}
            assert {item["name"] for item in inspector.get_unique_constraints("desktop_tokens")} == modeled
            assert modeled == {"uq_desktop_tokens_token_hash", "uq_desktop_tokens_grant_id"}
            assert_portal_schema_ready(engine)
            # Running it again changes nothing, and the way back takes the table alone.
            command.upgrade(config, "head")
            command.downgrade(config, "20261201_0052")
            assert "desktop_tokens" not in inspect(engine).get_table_names()
            assert "app_consents" in inspect(engine).get_table_names()
        finally:
            engine.dispose()
    finally:
        get_settings.cache_clear()
