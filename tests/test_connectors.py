"""Connectors: registry, service, API, proxy injection, and schema wiring."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base, get_db
from app.deps import get_current_user
from app.models import AuditLog, User, UserConnector
from app.services import connector_service
from app.services.connector_registry import (
    CATEGORY_ORDER,
    CONNECTOR_REGISTRY,
    LOCAL_BRIDGE_TYPE,
    SETTINGS_CONNECTORS,
    get_connector_spec,
    list_connector_specs,
)
from app.services.runtime_profile_service import RuntimeProfileService
from app.services.schema_guard import REQUIRED_PORTAL_TABLES


@pytest.fixture
def db_session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    session = factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def users(db_session):
    alice = User(username="alice", password_hash="hash", role="user", is_active=True)
    bob = User(username="bob", password_hash="hash", role="user", is_active=True)
    db_session.add_all([alice, bob])
    db_session.commit()
    return alice, bob


def _client(db_session, user):
    from app.main import app

    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture
def alice_client(db_session, users):
    yield from _client(db_session, users[0])


# ---------------------------------------------------------------------------
# registry


def test_registry_has_local_bridge_with_defaults():
    spec = get_connector_spec(LOCAL_BRIDGE_TYPE)
    assert spec.kind == "local"
    assert spec.label == "Local bridge" and LOCAL_BRIDGE_TYPE == "local_bridge"
    assert spec.panel_template.endswith("connector_local_bridge_panel.html")
    assert spec.normalized_config(None) == {"auto_enable_in_new_chats": True, "preferred_port": 8765}
    assert [item.type for item in list_connector_specs()] == list(CONNECTOR_REGISTRY)
    with pytest.raises(KeyError):
        get_connector_spec("nope")


@pytest.mark.parametrize(
    "config, message",
    [
        ({"preferred_port": 80}, "preferred_port"),
        ({"preferred_port": "abc"}, "preferred_port"),
        ({"preferred_port": True}, "preferred_port"),
        ({"auto_enable_in_new_chats": 3}, "auto_enable_in_new_chats"),
        ({"surprise": 1}, "Unknown"),
        ({"mobile_proxy": "http://proxy:3128"}, "mobile_proxy"),
        ({"mobile_proxy": {"url": "ftp://proxy:3128"}}, "mobile_proxy.url"),
        ({"mobile_proxy": {"url": "proxy.example.com:3128"}}, "mobile_proxy.url"),
        ({"mobile_proxy": {"url": "http://alice:pw@proxy:3128"}}, "login"),
        ({"mobile_proxy": {"url": "http://proxy:3128", "host": "x"}}, "Unknown mobile_proxy"),
    ],
)
def test_registry_rejects_bad_local_bridge_config(config, message):
    with pytest.raises(ValueError) as excinfo:
        get_connector_spec(LOCAL_BRIDGE_TYPE).normalized_config(config)
    assert message in str(excinfo.value)


def test_registry_coerces_string_values():
    normalized = get_connector_spec(LOCAL_BRIDGE_TYPE).normalized_config(
        {"auto_enable_in_new_chats": "false", "preferred_port": "8766"}
    )
    assert normalized == {"auto_enable_in_new_chats": False, "preferred_port": 8766}


def test_registry_keeps_the_bridges_proxy_to_browserstack():
    # The proxy the bridge on the member's computer uses to reach
    # BrowserStack: the address alone, the login apart from it.
    spec = get_connector_spec(LOCAL_BRIDGE_TYPE)
    normalized = spec.normalized_config(
        {"preferred_port": 8766, "mobile_proxy": {"url": " http://Proxy.example.com:3128/ ", "username": "CORP\\alice", "password": "s3cret"}}
    )
    assert normalized["mobile_proxy"] == {"url": "http://proxy.example.com:3128", "username": "CORP\\alice", "password": "s3cret"}
    # An IPv6 address keeps its brackets; a port is kept as typed.
    assert spec.normalized_config({"mobile_proxy": {"url": "http://[fd00::1]:3128"}})["mobile_proxy"] == {"url": "http://[fd00::1]:3128"}
    assert spec.normalized_config({"mobile_proxy": {"url": "https://proxy.example.com"}})["mobile_proxy"] == {"url": "https://proxy.example.com"}
    # No address means the computer's own proxy settings: nothing is kept.
    assert "mobile_proxy" not in spec.normalized_config({"mobile_proxy": {"url": "", "username": "alice"}})
    assert "mobile_proxy" not in spec.normalized_config({"mobile_proxy": None})
    assert spec.private_config_keys == ("mobile_proxy",)


def test_service_keeps_the_bridges_proxy_off_the_runtime(db_session, users):
    alice, _bob = users
    entry = connector_service.update_for_user(
        db_session, alice, LOCAL_BRIDGE_TYPE, enabled=True, config={"mobile_proxy": {"url": "http://proxy.example.com:3128", "password": "s3cret"}}
    )
    assert entry["config"]["mobile_proxy"] == {"url": "http://proxy.example.com:3128", "password": "s3cret"}
    # The member's pages read it; a chat's runtime metadata never carries it.
    assert connector_service.local_bridge_mobile_proxy(db_session, alice.id) == {"url": "http://proxy.example.com:3128", "username": "", "password": "s3cret"}
    assert "mobile_proxy" not in connector_service.enabled_connectors_for_user(db_session, alice.id)[LOCAL_BRIDGE_TYPE]
    # Without an address the proxy is dropped from the row.
    cleared = connector_service.update_for_user(db_session, alice, LOCAL_BRIDGE_TYPE, enabled=True, config={"mobile_proxy": {"url": ""}})
    assert "mobile_proxy" not in cleared["config"]
    assert connector_service.local_bridge_mobile_proxy(db_session, alice.id) == {"url": "", "username": "", "password": ""}


# ---------------------------------------------------------------------------
# service


def _settings_types_in_category_order():
    order = {category: index for index, category in enumerate(CATEGORY_ORDER)}
    return [spec.type for spec in sorted(SETTINGS_CONNECTORS, key=lambda spec: order[spec.category])]


def _entry(entries, connector_type):
    return next(item for item in entries if item["type"] == connector_type)


def _save_member_settings(db_session, user, config):
    service = RuntimeProfileService(db_session)
    service.save_config(service.get_or_create_for_user(user), config)


def test_service_lists_every_type_with_defaults_when_no_row(db_session, users):
    alice, _ = users
    entries = connector_service.list_for_user(db_session, alice)
    assert [item["type"] for item in entries] == _settings_types_in_category_order() + [LOCAL_BRIDGE_TYPE]
    local = entries[-1]
    assert local["enabled"] is False
    assert local["config"] == {"auto_enable_in_new_chats": True, "preferred_port": 8765}
    assert local["last_verified_at"] is None
    assert connector_service.enabled_connectors_for_user(db_session, alice.id) == {}


def test_service_update_persists_validates_and_audits(db_session, users):
    alice, bob = users
    entry = connector_service.update_for_user(
        db_session,
        alice,
        LOCAL_BRIDGE_TYPE,
        enabled=True,
        config={"auto_enable_in_new_chats": False, "preferred_port": 8766},
    )
    assert entry["enabled"] is True
    assert entry["config"] == {"auto_enable_in_new_chats": False, "preferred_port": 8766}

    row = db_session.query(UserConnector).filter_by(owner_user_id=alice.id).one()
    assert json.loads(row.config_json) == {"auto_enable_in_new_chats": False, "preferred_port": 8766}
    assert connector_service.enabled_connectors_for_user(db_session, alice.id) == {
        LOCAL_BRIDGE_TYPE: {"auto_enable_in_new_chats": False, "preferred_port": 8766}
    }
    # Bob's view is untouched by Alice's row.
    assert connector_service.get_for_user(db_session, bob, LOCAL_BRIDGE_TYPE)["enabled"] is False
    assert connector_service.enabled_connectors_for_user(db_session, bob.id) == {}

    audit = db_session.query(AuditLog).filter_by(action="update_connector").one()
    assert audit.user_id == alice.id
    assert audit.target_type == "connector"
    assert audit.target_id == LOCAL_BRIDGE_TYPE
    assert json.loads(audit.details_json)["enabled"] is True

    with pytest.raises(ValueError):
        connector_service.update_for_user(db_session, alice, LOCAL_BRIDGE_TYPE, enabled=True, config={"preferred_port": 1})

    connector_service.update_for_user(db_session, alice, LOCAL_BRIDGE_TYPE, enabled=False, config={})
    assert connector_service.enabled_connectors_for_user(db_session, alice.id) == {}


def test_service_records_verification_only_when_ok(db_session, users):
    alice, _ = users
    failed = connector_service.record_verification(db_session, alice, LOCAL_BRIDGE_TYPE, ok=False, details={"code": "x"})
    assert failed == {"ok": False, "last_verified_at": None}
    passed = connector_service.record_verification(db_session, alice, LOCAL_BRIDGE_TYPE, ok=True, details={"port": 8765})
    assert passed["ok"] is True
    assert passed["last_verified_at"]
    entry = connector_service.get_for_user(db_session, alice, LOCAL_BRIDGE_TYPE)
    assert entry["last_verified_at"] == passed["last_verified_at"]
    # Verification never flips the enabled flag.
    assert entry["enabled"] is False


def test_service_tolerates_corrupt_stored_config(db_session, users):
    alice, _ = users
    db_session.add(UserConnector(owner_user_id=alice.id, connector_type=LOCAL_BRIDGE_TYPE, enabled=True, config_json="{not json"))
    db_session.commit()
    entry = connector_service.get_for_user(db_session, alice, LOCAL_BRIDGE_TYPE)
    assert entry["config"] == {"auto_enable_in_new_chats": True, "preferred_port": 8765}
    assert connector_service.enabled_connectors_for_user(db_session, alice.id)[LOCAL_BRIDGE_TYPE]["preferred_port"] == 8765


def test_download_url_prefers_configuration():
    class _Settings:
        local_bridge_download_url = ""

    assert connector_service.local_bridge_download_url(_Settings()) == "/static/downloads/efp-bridge-windows-amd64.zip"
    assert connector_service.local_bridge_download_url(_Settings(), "darwin-arm64") == "/static/downloads/efp-bridge-darwin-arm64.zip"
    # One package for every system when the URL carries no placeholder.
    _Settings.local_bridge_download_url = "https://artifacts.example.test/bridge.zip"
    assert connector_service.local_bridge_download_url(_Settings(), "linux-amd64") == "https://artifacts.example.test/bridge.zip"
    _Settings.local_bridge_download_url = "https://artifacts.example.test/efp-bridge-{platform}.zip"
    links = connector_service.local_bridge_download_links(_Settings())
    assert [item["platform"] for item in links] == ["windows-amd64", "windows-arm64", "darwin-arm64", "darwin-amd64", "linux-amd64", "linux-arm64"]
    assert links[2] == {
        "platform": "darwin-arm64",
        "label": "macOS (Apple silicon)",
        "url": "https://artifacts.example.test/efp-bridge-darwin-arm64.zip",
    }


def test_detect_local_bridge_platform_from_user_agent():
    from app.services.connector_registry import detect_local_bridge_platform

    chrome = "Mozilla/5.0 ({}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    assert detect_local_bridge_platform(chrome.format("Windows NT 10.0; Win64; x64")) == "windows-amd64"
    assert detect_local_bridge_platform(chrome.format("Windows NT 10.0; ARM64")) == "windows-arm64"
    # Apple silicon Macs still say Intel; the page corrects this with client hints.
    assert detect_local_bridge_platform(chrome.format("Macintosh; Intel Mac OS X 10_15_7")) == "darwin-arm64"
    assert detect_local_bridge_platform(chrome.format("X11; Linux x86_64")) == "linux-amd64"
    assert detect_local_bridge_platform(chrome.format("X11; Linux aarch64")) == "linux-arm64"
    assert detect_local_bridge_platform("") == "windows-amd64"
    assert detect_local_bridge_platform(None) == "windows-amd64"


def test_start_url_resolves_a_path_against_the_portal_origin():
    class _Settings:
        local_bridge_browser_start_url = ""

    assert connector_service.local_bridge_browser_start_url(_Settings(), "https://portal.example.test") == ""
    _Settings.local_bridge_browser_start_url = "/app#/chat"
    assert connector_service.local_bridge_browser_start_url(_Settings(), "https://portal.example.test/") == "https://portal.example.test/app#/chat"
    _Settings.local_bridge_browser_start_url = "app"
    assert connector_service.local_bridge_browser_start_url(_Settings(), "https://portal.example.test") == "https://portal.example.test/app"
    _Settings.local_bridge_browser_start_url = " https://sso.example.test/landing "
    assert connector_service.local_bridge_browser_start_url(_Settings(), "https://portal.example.test") == "https://sso.example.test/landing"
    # Without an origin a path is handed back as is for the page to resolve.
    _Settings.local_bridge_browser_start_url = "/app"
    assert connector_service.local_bridge_browser_start_url(_Settings()) == "/app"


def test_connectors_api_exposes_the_start_page_setting(alice_client, monkeypatch):
    from app.config import get_settings

    # Pinned rather than assumed: a developer's .env may configure a start page.
    monkeypatch.setattr(get_settings(), "local_bridge_browser_start_url", "")
    entry = alice_client.get(f"/api/connectors/{LOCAL_BRIDGE_TYPE}").json()
    assert entry["settings"] == {"start_url": ""}
    # Raw on purpose: the page resolves a path against the origin it runs on.
    monkeypatch.setattr(get_settings(), "local_bridge_browser_start_url", "/app#/chat")
    listing = alice_client.get("/api/connectors").json()
    assert _entry(listing, LOCAL_BRIDGE_TYPE)["settings"] == {"start_url": "/app#/chat"}


# ---------------------------------------------------------------------------
# API


def test_connectors_api_round_trip(alice_client):
    listing = alice_client.get("/api/connectors")
    assert listing.status_code == 200
    assert [item["type"] for item in listing.json()][-1] == LOCAL_BRIDGE_TYPE
    assert _entry(listing.json(), LOCAL_BRIDGE_TYPE)["enabled"] is False

    updated = alice_client.put(
        f"/api/connectors/{LOCAL_BRIDGE_TYPE}",
        json={"enabled": True, "config": {"auto_enable_in_new_chats": True, "preferred_port": 8767}},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["enabled"] is True
    assert updated.json()["config"]["preferred_port"] == 8767

    single = alice_client.get(f"/api/connectors/{LOCAL_BRIDGE_TYPE}")
    assert single.status_code == 200
    assert single.json()["enabled"] is True

    verified = alice_client.post(f"/api/connectors/{LOCAL_BRIDGE_TYPE}/verify", json={"ok": True, "details": {"tab_count": 2}})
    assert verified.status_code == 200
    assert verified.json()["ok"] is True
    assert verified.json()["last_verified_at"]

    bad = alice_client.put(f"/api/connectors/{LOCAL_BRIDGE_TYPE}", json={"enabled": True, "config": {"preferred_port": 1}})
    assert bad.status_code == 400
    assert "preferred_port" in bad.json()["detail"]

    assert alice_client.get("/api/connectors/unknown").status_code == 404
    assert alice_client.put("/api/connectors/unknown", json={"enabled": True}).status_code == 404
    assert alice_client.post("/api/connectors/unknown/verify", json={"ok": True}).status_code == 404


def test_connectors_api_hides_only_local_connectors_when_feature_disabled(alice_client, monkeypatch):
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "connectors_enabled", False)
    listing = alice_client.get("/api/connectors")
    assert listing.status_code == 200
    assert [item["type"] for item in listing.json()] == _settings_types_in_category_order()
    assert alice_client.get(f"/api/connectors/{LOCAL_BRIDGE_TYPE}").status_code == 404
    assert alice_client.put(f"/api/connectors/{LOCAL_BRIDGE_TYPE}", json={"enabled": True}).status_code == 404
    assert alice_client.post(f"/api/connectors/{LOCAL_BRIDGE_TYPE}/verify", json={"ok": True}).status_code == 404
    # Settings connectors stay reachable.
    assert alice_client.get("/api/connectors/jira").status_code == 200


def test_settings_connector_state_comes_from_member_settings(db_session, users):
    alice, bob = users
    _save_member_settings(
        db_session,
        alice,
        {
            "jira": {"enabled": True, "instances": [{"name": "main", "url": "https://jira.example.test", "token": "s3cret-jira"}]},
            "confluence": {"enabled": False, "instances": [{"name": "wiki", "url": "https://wiki.example.test", "token": "s3cret-wiki"}]},
        },
    )
    entries = connector_service.list_for_user(db_session, alice)
    jira = _entry(entries, "jira")
    assert (jira["state"], jira["status_label"], jira["enabled"]) == ("connected", "Connected", True)
    confluence = _entry(entries, "confluence")
    assert (confluence["state"], confluence["status_label"], confluence["enabled"]) == ("off", "Turned off", False)
    splunk = _entry(entries, "splunk")
    assert (splunk["state"], splunk["status_label"], splunk["enabled"]) == ("not_set_up", "Not set up", False)
    # Bob has his own row; Alice's settings never leak into his list.
    assert _entry(connector_service.list_for_user(db_session, bob), "jira")["state"] == "not_set_up"


def test_settings_connector_entries_never_include_values(alice_client, db_session, users):
    alice, _ = users
    _save_member_settings(
        db_session,
        alice,
        {"jira": {"enabled": True, "instances": [{"name": "main", "url": "https://jira.example.test", "token": "s3cret-jira"}]}},
    )
    listing = alice_client.get("/api/connectors")
    assert listing.status_code == 200
    assert "s3cret-jira" not in listing.text
    assert "jira.example.test" not in listing.text
    for item in listing.json():
        if item["kind"] == "settings":
            assert item["config"] == {}, item["type"]
            assert item["settings"] == {}, item["type"]
    single = alice_client.get("/api/connectors/jira")
    assert single.status_code == 200
    assert single.json()["state"] == "connected"
    assert single.json()["config"] == {}
    assert "s3cret-jira" not in single.text


def test_settings_connectors_reject_put(alice_client):
    put = alice_client.put("/api/connectors/jira", json={"enabled": True, "config": {}})
    assert put.status_code == 400
    assert "Connectors panel" in put.json()["detail"]


def test_settings_connectors_reject_verify(alice_client):
    verify = alice_client.post("/api/connectors/jira/verify", json={"ok": True})
    assert verify.status_code == 400
    assert "Connectors panel" in verify.json()["detail"]


def test_chat_ui_maps_legacy_runtime_profiles_hash_route_to_connectors():
    from pathlib import Path

    js = Path("app/static/js/chat_ui.js").read_text(encoding="utf-8")
    assert 'const LEGACY_PORTAL_ROUTE_SECTIONS = { "runtime-profiles": "connectors" };' in js
    assert "LEGACY_PORTAL_ROUTE_SECTIONS[section] || section" in js


def test_connector_panel_renders_guided_steps(db_session, users, monkeypatch):
    from app import web
    from app.main import app

    alice, _ = users
    monkeypatch.setattr(web, "_current_user_from_cookie", lambda request: alice)
    monkeypatch.setattr(web, "SessionLocal", lambda: db_session)
    original_close = db_session.close
    monkeypatch.setattr(db_session, "close", lambda: None)
    try:
        client = TestClient(app)
        response = client.get(f"/app/connectors/{LOCAL_BRIDGE_TYPE}/panel")
        assert response.status_code == 200, response.text
        html = response.text
        assert 'id="connector-panel-root"' in html
        assert "Step 1" in html and "Step 2" in html and "Step 3" in html
        # What the bridge may do is chosen on the member's own computer: the
        # panel names the four things, shows which are switched on (filled in
        # by the page from the bridge's /ping), and links to the bridge's
        # settings page; it has no switch of its own for any of them.
        assert "Local bridge" in html and "Choose what the bridge may do" in html and "Mobile recording" in html
        for capability in ("browser", "files", "terminal"):
            assert f'data-bridge-capability-state="{capability}"' in html
        assert 'data-connector-status="mobile"' in html and 'href="#/connectors/browserstack"' in html
        assert html.count("data-bridge-settings-link") == 1 and 'target="_blank" rel="noopener noreferrer" aria-disabled="true"' in html
        assert 'data-connector-field="files"' not in html and 'data-connector-field="terminal"' not in html
        # The start link also pairs the bridge with this browser, and where
        # the link is blocked the same link is a command to run by hand.
        assert "data-connector-launch-label" in html and "data-connector-launch-command" in html
        assert 'data-connector-action="copy-command"' in html and "The link is blocked on this computer" in html
        assert "In your chats" in html and "Browser automation" not in html
        # The installer asks for no address: the Start bridge link carries it.
        assert "efp-bridge register</code>" in html and "register --origin" not in html and "browser serve" not in html
        assert "when it asks for the Portal address" not in html and "it asks nothing" in html
        # The test client sends no browser User-Agent, so Windows x64 is offered
        # first; every other system stays one click away.
        assert "efp-bridge-windows-amd64.zip" in html and "Download for Windows (x64)" in html
        assert "efp-bridge-darwin-amd64.zip" in html and "efp-bridge-linux-arm64.zip" in html
        mac = client.get(
            f"/app/connectors/{LOCAL_BRIDGE_TYPE}/panel",
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"},
        ).text
        assert "Download for macOS (Apple silicon)" in mac and 'data-platform="darwin-arm64"' in mac
        assert "install-bridge.cmd" in html
        assert 'data-connector-action="test"' in html
        assert client.get("/app/connectors/unknown/panel").status_code == 404
        # The configured start page is named as the window's only tab.
        from app.config import get_settings

        monkeypatch.setattr(get_settings(), "local_bridge_browser_start_url", "/app#/chat")
        html = client.get(f"/app/connectors/{LOCAL_BRIDGE_TYPE}/panel").text
        assert "/app#/chat</code> as its only tab" in html
    finally:
        monkeypatch.setattr(db_session, "close", original_close)


def test_app_page_exposes_connectors_menu_when_enabled():
    from pathlib import Path

    html = Path("app/templates/app.html").read_text(encoding="utf-8")
    assert 'id="connectors-menu-btn"' in html
    assert 'id="connectors-nav-section"' in html
    assert 'id="composer-browser-toggle"' in html
    assert "js/connectors/local_bridge.js" in html
    # The pill is split: its main part is the on/off toggle and announces no
    # popup, and the arrow next to it (a button of its own) opens the panel
    # that says which EFP window the assistant drives (shared or its own),
    # with the choice as radios and a way to open that window.
    toggle = html[html.index('id="composer-browser-toggle"'):html.index('id="composer-browser-menu"')]
    assert "aria-haspopup" not in toggle and "aria-expanded" not in toggle
    # The pill's icon says which browser window the assistant drives (the
    # globe for the shared window, a window for its own); its text stays
    # "Local bridge".
    assert 'data-lucide="globe" data-browser-icon="shared"' in toggle
    assert 'data-lucide="app-window" data-browser-icon="own" class="w-4 h-4 hidden"' in toggle
    assert '<span id="composer-browser-toggle-text">{{ t("Local bridge") }}</span>' in toggle
    menu = html[html.index('id="composer-browser-menu"'):html.index('id="composer-browser-popover"')]
    assert 'aria-haspopup="dialog"' in menu and 'aria-expanded="false"' in menu
    assert 'aria-controls="composer-browser-popover"' in menu and 'data-lucide="chevron-down"' in menu
    assert 'id="composer-browser-popover"' in html
    assert html.count('name="composer-browser-window"') == 2
    assert 'value="shared" checked' in html and 'value="own"' in html
    assert "data-browser-window-open" in html and "data-browser-window-state" in html
    # The panel starts with what is switched on on the member's computer (one
    # line per capability an assistant can be offered, always there) and
    # links to the bridge's own settings page; mobile recording is the Mobile
    # testing panel's and has no line here.
    popover = html[html.index('id="composer-browser-popover"'):]
    popover = popover[:popover.index("{% endif %}")]
    for capability in ("browser", "files", "terminal"):
        assert popover.count(f'data-bridge-capability-state="{capability}"') == 1
    assert 'data-bridge-capability-state="mobile"' not in popover
    assert popover.count("data-bridge-settings-link") == 1 and 'rel="noopener noreferrer"' in popover
    # The one client of the bridge loads ahead of its two users.
    assert html.index("js/connectors/bridge_client.js") < html.index("js/mobile_testing.js") < html.index("js/connectors/local_bridge.js")


def test_browser_window_panel_opens_by_click_not_hover():
    from pathlib import Path

    js = Path("app/static/js/connectors/local_bridge.js").read_text(encoding="utf-8")
    css = Path("app/static/css/app.css").read_text(encoding="utf-8")
    # The arrow's click toggles the panel; a pointer crossing the pill or a
    # Tab through the composer opens nothing, so no delays bridge the gap
    # between pill and panel either.
    assert 'menu.addEventListener("click"' in js
    for listener in ('"mouseenter"', '"mouseleave"', '"focusin"'):
        assert listener not in js
    assert "POPOVER_OPEN_DELAY_MS" not in js and "POPOVER_CLOSE_DELAY_MS" not in js
    assert ".composer-browser-popover::before" not in css
    # A click anywhere else closes it, as for the Run settings panel.
    assert 'document.addEventListener("mousedown"' in js
    # The two buttons read as one pill: the arrow has no left border, and the
    # toggle loses its right rounding while the arrow is shown.
    assert ".composer-browser-wrap.has-menu .composer-pill-split-main" in css
    menu_rule_start = css.index(".composer-pill-split-menu {")
    menu_rule = css[menu_rule_start:css.index("}", menu_rule_start)]
    assert "border-left: 0;" in menu_rule
    # The two buttons sit in a box of their own, apart from the panel, so
    # hovering either half lifts both halves and only the halves: a pointer
    # over the panel, or over the Open window button inside it, lifts nothing
    # else.
    html = Path("app/templates/app.html").read_text(encoding="utf-8")
    assert html.index('class="composer-pill-split"') < html.index('id="composer-browser-toggle"') < html.index('id="composer-browser-menu"') < html.index('id="composer-browser-popover"')
    assert ".composer-pill-split:hover > .composer-pill-btn" in css
    assert ".composer-browser-wrap:hover .composer-pill-btn" not in css


def test_browser_pill_keeps_its_name_and_says_what_a_click_does():
    from pathlib import Path

    js = Path("app/static/js/connectors/local_bridge.js").read_text(encoding="utf-8")
    css = Path("app/static/css/app.css").read_text(encoding="utf-8")
    html = Path("app/templates/app.html").read_text(encoding="utf-8")
    # On or off, the pill reads "Local bridge", like the other composer pills:
    # the tint says which (aria-pressed for a screen reader), so neither a
    # state word nor a window suffix is in the text.
    for label in ('t("Browser on")', 't("Browser off")', 't("Local bridge on")', 't("Local bridge off")', 'own window")'):
        assert label not in js
    assert 'label: t("Local bridge")' in js and 'label: t("Browser")' not in js
    # Off is a plain pill, like Attach; only on is tinted. On is not colour
    # alone: it is set heavier too, and keeps a cue of its own where the
    # system replaces colours.
    assert '.composer-connector-toggle[data-state="off"]' not in css
    on_rule_start = css.index('.composer-connector-toggle[data-state="on"] {')
    assert "font-weight: 600;" in css[on_rule_start:css.index("}", on_rule_start)]
    forced = css.index("@media (forced-colors: active)", on_rule_start)
    assert '.composer-connector-toggle[data-state="on"]' in css[forced:css.index("}", forced)]
    # The text changes only where a click does something other than
    # switching: setting the connector up, starting the bridge, connecting a
    # bridge that does not know this browser, replacing one that is too old.
    # Those states are dashed like the others in which a click is not a switch.
    for label in ('t("Set up local bridge")', 't("Start local bridge")', 't("Connect local bridge")', 't("Update local bridge")'):
        assert label in js, label
    assert 't("Local bridge offline")' not in js
    for state in ("offline", "setup", "connect", "outdated"):
        assert f'.composer-connector-toggle[data-state="{state}"]' in css
    # Which window the assistant drives shows as the pill's icon and in the
    # arrow's label, not in the text; the panel calls the two windows
    # "Shared window" and "Own window".
    assert "icon.dataset.browserIcon" in js
    assert 't("Browser window: own")' in js and 't("Browser window: shared")' in js
    assert 't("Shared window")' in html and 't("Own window")' in html
    assert "Own window for this assistant" not in html and "Shared EFP window" not in html
    # Implementation words stay out of the panel: a member picks a window,
    # not a session, a Chrome profile or an EFP anything. The bridge is named
    # only where it is the thing meant: its own settings.
    popover_start = html.index('id="composer-browser-popover"')
    popover = html[popover_start:html.index("{% endif %}", popover_start)]
    for word in ("EFP", "Chrome", "profile", "session"):
        assert word not in popover
    import re

    shown = re.findall(r"""t\(["'](.*?)["']\)""", popover)
    assert "Bridge settings" in shown
    assert [text for text in shown if "bridge" in text.lower()] == ["Bridge settings"]


# ---------------------------------------------------------------------------
# proxy injection (CONNECTORS_CONTRACT §2)


def _injected(monkeypatch, payload, enabled):
    from app.api import proxy
    from app.services import connector_service as service_module

    monkeypatch.setattr(service_module, "enabled_connectors_for_user", lambda db, user_id: enabled)
    user = type("U", (), {"id": 7})()
    return proxy._inject_connectors_metadata(payload, db=None, user=user)


def test_proxy_injects_only_enabled_connectors(monkeypatch):
    payload = {
        "message": "hi",
        "metadata": {"portal_user": {"id": "7"}},
        "connectors": {
            "local_bridge": {
                "client_id": "tab-7f3a9c",
                "protocol_version": 2,
                "capabilities": ["terminal", "browser", "files"],
                "computer": {
                    "os": "windows",
                    "shell": "powershell",
                    "home": "C:\\Users\\me",
                    "folders": [{"path": "C:\\Users\\me\\Documents\\efp", "access": "write"}],
                },
            },
            "other": {"client_id": "tab-7f3a9c"},
        },
    }
    result = _injected(monkeypatch, payload, {"local_bridge": {"auto_enable_in_new_chats": True, "preferred_port": 8765}})
    assert "connectors" not in result  # the client hint never reaches the runtime as-is
    assert result["metadata"]["connectors"] == {
        "local_bridge": {
            "enabled": True,
            "client_id": "tab-7f3a9c",
            "protocol_version": 2,
            # In the contract's order, each once.
            "capabilities": ["browser", "files", "terminal"],
            "computer": {
                "os": "windows",
                "shell": "powershell",
                "home": "C:\\Users\\me",
                "folders": [{"path": "C:\\Users\\me\\Documents\\efp", "access": "write"}],
            },
            "config": {"auto_enable_in_new_chats": True, "preferred_port": 8765},
        }
    }
    # Protocol 1's flag is gone: the runtime offers the tool of each capability.
    assert "enable_browser_tool" not in result["metadata"]
    assert result["metadata"]["portal_user"] == {"id": "7"}


def test_proxy_drops_connectors_the_member_has_not_enabled(monkeypatch):
    payload = {"metadata": {}, "connectors": {"local_bridge": {"client_id": "tab-1", "protocol_version": 2, "capabilities": ["browser"]}}}
    result = _injected(monkeypatch, payload, {})
    assert "connectors" not in result["metadata"]
    assert "enable_browser_tool" not in result["metadata"]


def test_proxy_rejects_bad_client_ids_and_spoofed_metadata(monkeypatch):
    payload = {
        "metadata": {"connectors": {"local_bridge": {"enabled": True, "client_id": "spoof"}}, "enable_browser_tool": True},
        "connectors": {"local_bridge": {"client_id": "not valid!", "protocol_version": 2, "capabilities": ["browser"]}},
    }
    result = _injected(monkeypatch, payload, {"local_bridge": {}})
    assert "connectors" not in result["metadata"]
    assert "enable_browser_tool" not in result["metadata"]


@pytest.mark.parametrize(
    "hint",
    [
        {"client_id": "tab-1"},  # a page that predates protocol 2
        {"client_id": "tab-1", "protocol_version": 1, "capabilities": ["browser"]},
        {"client_id": "tab-1", "protocol_version": True, "capabilities": ["browser"]},
        {"client_id": "tab-1", "protocol_version": "2", "capabilities": ["browser"]},
        {"client_id": "tab-1", "protocol_version": 2},
        {"client_id": "tab-1", "protocol_version": 2, "capabilities": []},
        {"client_id": "tab-1", "protocol_version": 2, "capabilities": "browser"},
        # Mobile recording is the Mobile testing panel's, never an assistant's.
        {"client_id": "tab-1", "protocol_version": 2, "capabilities": ["mobile", "shell", 7]},
    ],
)
def test_proxy_omits_a_local_bridge_hint_that_offers_nothing(monkeypatch, hint):
    result = _injected(monkeypatch, {"metadata": {}, "connectors": {"local_bridge": hint}}, {"local_bridge": {}})
    assert "connectors" not in result["metadata"]


def test_proxy_bounds_what_the_page_says_about_the_computer(monkeypatch):
    long_path = "C:\\" + "a" * 400
    folders = [{"path": f"/home/me/f{i}", "access": "read"} for i in range(40)]
    hint = {
        "client_id": "tab-1",
        "protocol_version": 3,
        "capabilities": ["files", "files", "mobile", "terminal"],
        "computer": {
            "os": "beos",
            "shell": "PowerShell; rm -rf /",
            "home": long_path,
            "folders": [
                {"path": long_path, "access": "write"},
                {"path": "/home/me/notes", "access": "admin"},
                {"path": "", "access": "read"},
                {"path": "/home/me/line\nbreak", "access": "read"},
                "not a folder",
                {"path": "  /home/me/docs  ", "access": "write", "extra": "dropped"},
                *folders,
            ],
            "hostname": "my-laptop",
        },
        "config": {"preferred_port": 1},
        "enabled": False,
    }
    result = _injected(monkeypatch, {"metadata": {}, "connectors": {"local_bridge": hint}}, {"local_bridge": {"preferred_port": 8765}})
    entry = result["metadata"]["connectors"]["local_bridge"]
    assert entry["enabled"] is True and entry["protocol_version"] == 3
    assert entry["capabilities"] == ["files", "terminal"]
    # Whatever does not fit is dropped, never repaired; nothing else rides along.
    assert set(entry["computer"]) == {"folders"}
    assert entry["computer"]["folders"][0] == {"path": "/home/me/docs", "access": "write"}
    assert len(entry["computer"]["folders"]) == 32
    assert all(set(folder) == {"path", "access"} for folder in entry["computer"]["folders"])
    # The settings are the member's saved ones, not the page's.
    assert entry["config"] == {"preferred_port": 8765}
    assert set(entry) == {"enabled", "client_id", "protocol_version", "capabilities", "computer", "config"}

    # A hint without a usable computer block still names its capabilities.
    bare = _injected(monkeypatch, {"metadata": {}, "connectors": {"local_bridge": {"client_id": "tab-1", "protocol_version": 2, "capabilities": ["browser"], "computer": "windows"}}}, {"local_bridge": {}})
    assert bare["metadata"]["connectors"]["local_bridge"]["computer"] == {}


def test_proxy_survives_service_failure(monkeypatch):
    from app.api import proxy
    from app.services import connector_service as service_module

    def _boom(db, user_id):
        raise RuntimeError("db down")

    monkeypatch.setattr(service_module, "enabled_connectors_for_user", _boom)
    payload = {"metadata": {}, "connectors": {"local_bridge": {"client_id": "tab-1", "protocol_version": 2, "capabilities": ["browser"]}}}
    result = proxy._inject_connectors_metadata(payload, db=None, user=type("U", (), {"id": 1})())
    assert result["metadata"] == {}


# ---------------------------------------------------------------------------
# schema wiring


def test_schema_guard_and_migration_cover_user_connectors():
    from pathlib import Path

    assert "user_connectors" in REQUIRED_PORTAL_TABLES
    migration = Path("alembic/versions/20260913_0035_add_user_connectors.py").read_text(encoding="utf-8")
    assert 'down_revision = "20260828_0034"' in migration
    assert 'create_table(\n            "user_connectors"' in migration or 'create_table("user_connectors"' in migration.replace("\n", "").replace(" ", "")


def test_help_center_lists_local_bridge_connector_topic():
    from app.services.help_center import get_topic, topics_by_group

    topic = get_topic("local-bridge-connector")
    assert topic is not None
    assert topic.group == "Connectors"
    assert topic.steps
    assert topic.title == "Local bridge" and any("efp-bridge" in step for step in topic.steps)
    groups = dict(topics_by_group())
    assert "Connectors" in groups and any(item.id == "local-bridge-connector" for item in groups["Connectors"])
