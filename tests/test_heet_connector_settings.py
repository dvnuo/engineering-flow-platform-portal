"""The HEET connector's settings: a switch and a token.

HEET is one service at one address, so its section has no instances, no
address and no application name. Everything a member, an administrator's
Default connectors and the runtime see of it is ``{"enabled", "token"}``.
"""

from pathlib import Path

import pytest
from starlette.datastructures import FormData

from tests.test_default_connections_form import _panel_html as _default_connections_html
from tests.test_jenkins_multi_instance_settings import _render_panel

from app.schemas.runtime_profile import (
    ALLOWED_RUNTIME_PROFILE_SECTIONS,
    PORTAL_MANAGED_FIELD_TREE,
    PROXY_ASSIGNABLE_CONNECTORS,
    TROUBLESHOOTING_INSTANCE_SECTIONS,
    redact_runtime_profile_config_for_public_response,
    sanitize_runtime_profile_config_dict,
)
from app.services.connection_guidance import CONNECTION_GUIDANCE
from app.services.connector_registry import STATE_CONNECTED, STATE_NOT_SET_UP, STATE_OFF, get_connector_spec
from app.services.help_center import get_topic
from app.services.profile_secret_encryption import ENC_PREFIX, decrypt_sensitive_fields, encrypt_sensitive_fields
from app.services.runtime_profile_context_projection import (
    _has_enabled_external_cli_config,
    build_runtime_profile_context_config,
)
from app.services.runtime_profile_service import RuntimeProfileService
from app.web import _seed_config_from_form, _settings_merge_payload

ROOT = Path(__file__).resolve().parents[1]

HEET = {"enabled": True, "token": "heet-token"}
# What a member saved while HEET still had named instances.
LEGACY = {
    "enabled": True,
    "default_instance": "main",
    "instances": [
        {"name": "off", "url": "https://old.example.test", "token": "off-token", "enabled": False},
        {
            "name": "main",
            "url": "https://api.heet.example.test",
            "token": "legacy-token",
            "application_name": "release-desk",
            "enabled": True,
        },
    ],
}


def _form(**overrides):
    form = {"__touch_heet": "1", "heet_enabled": "on", "heet_token": "heet-token"}
    form.update(overrides)
    return form


# --------------------------------------------------------------------------
# The section's shape
# --------------------------------------------------------------------------


def test_the_section_is_a_switch_and_a_token():
    assert "heet" in ALLOWED_RUNTIME_PROFILE_SECTIONS
    assert PORTAL_MANAGED_FIELD_TREE["heet"] == {"enabled": True, "token": True}
    # Not one of the sections with named instances.
    assert "heet" not in TROUBLESHOOTING_INSTANCE_SECTIONS
    assert RuntimeProfileService.default_profile_config()["heet"] == {"enabled": False}


def test_sanitizing_keeps_the_switch_and_the_token_and_nothing_else():
    sanitized = sanitize_runtime_profile_config_dict(
        {
            "heet": {
                "enabled": "on",
                "token": " heet-token ",
                # None of these is HEET's to hold.
                "url": "https://elsewhere.example.test",
                "base_url": "https://elsewhere.example.test",
                "application_name": "release-desk",
                "default_instance": "main",
                "proxy": "corp",
                "username": "someone",
                "password": "never-used",
            }
        }
    )
    assert sanitized["heet"] == HEET


def test_a_section_saved_with_instances_is_read_as_the_token_of_its_first_usable_row():
    assert sanitize_runtime_profile_config_dict({"heet": LEGACY})["heet"] == {"enabled": True, "token": "legacy-token"}
    # A token of its own wins over whatever rows are left beside it.
    both = {**LEGACY, "token": "own-token"}
    assert sanitize_runtime_profile_config_dict({"heet": both})["heet"] == {"enabled": True, "token": "own-token"}
    # No row that is on has a token: nothing is made up.
    none = {"enabled": True, "instances": [{"name": "main", "url": "https://h", "enabled": True}]}
    assert sanitize_runtime_profile_config_dict({"heet": none})["heet"] == {"enabled": True}


@pytest.mark.parametrize("section", [HEET, LEGACY])
def test_the_token_never_leaves_in_a_public_response(section):
    redacted = redact_runtime_profile_config_for_public_response({"heet": dict(section)})
    assert redacted["heet"] == {"enabled": True, "token_present": True}
    assert redact_runtime_profile_config_for_public_response({"heet": {"enabled": True}})["heet"]["token_present"] is False


def test_the_token_is_stored_encrypted(monkeypatch):
    monkeypatch.setenv("EFP_CONFIG_KEY", "unit-test-config-key")
    encrypted = encrypt_sensitive_fields({"heet": dict(HEET)})
    assert encrypted["heet"]["token"].startswith(ENC_PREFIX)
    assert decrypt_sensitive_fields(encrypted)["heet"] == HEET


def test_the_runtime_is_sent_the_switch_and_the_token():
    projected = build_runtime_profile_context_config({"heet": dict(HEET)})
    assert projected["heet"] == HEET
    assert build_runtime_profile_context_config({"heet": LEGACY})["heet"] == {"enabled": True, "token": "legacy-token"}


def test_the_cli_is_taught_only_while_heet_is_on_with_a_token():
    assert _has_enabled_external_cli_config({"heet": dict(HEET)}) is True
    assert _has_enabled_external_cli_config({"heet": {"enabled": False, "token": "heet-token"}}) is False
    assert _has_enabled_external_cli_config({"heet": {"enabled": True}}) is False


# --------------------------------------------------------------------------
# The member's form
# --------------------------------------------------------------------------


def test_the_form_stores_the_switch_and_the_token():
    merged, error = _settings_merge_payload({}, _form())
    assert error is None
    assert merged["heet"] == HEET


def test_a_posted_blank_clears_the_token_and_an_absent_field_keeps_it():
    merged, error = _settings_merge_payload({"heet": dict(HEET)}, _form(heet_token="  "))
    assert error is None and merged["heet"] == {"enabled": True}

    # A form that does not post the field (an older panel, a partial post).
    merged, error = _settings_merge_payload({"heet": dict(HEET)}, {"__touch_heet": "1", "heet_enabled": ""})
    assert error is None and merged["heet"] == {"enabled": False, "token": "heet-token"}


def test_saving_drops_what_a_section_with_instances_carried():
    merged, error = _settings_merge_payload({"heet": LEGACY}, {"__touch_heet": "1", "heet_enabled": "on"})
    assert error is None
    assert merged["heet"] == {"enabled": True, "token": "legacy-token"}


def test_an_untouched_section_is_left_alone():
    merged, error = _settings_merge_payload({"heet": dict(HEET)}, {"heet_enabled": "", "heet_token": "other"})
    assert error is None and merged["heet"] == HEET


def test_the_panel_asks_for_a_token_and_nothing_else(monkeypatch):
    html = _render_panel(monkeypatch, {"heet": dict(HEET)}, "heet")
    assert 'name="heet_enabled" checked' in html
    assert 'type="password" name="heet_token" value="heet-token"' in html
    assert 'data-test-target="heet"' in html
    assert 'name="__touch_heet"' in html
    # No instance cards, no address, no application name.
    for gone in ("heet_instance_count", "heet_default_instance", 'data-group="heet"', "application_name", "api.heet"):
        assert gone not in html, gone


def test_the_panel_shows_the_token_of_a_section_saved_with_instances(monkeypatch):
    html = _render_panel(monkeypatch, {"heet": LEGACY}, "heet")
    assert 'name="heet_token" value="legacy-token"' in html


# --------------------------------------------------------------------------
# The administrator's Default connectors
# --------------------------------------------------------------------------


def test_default_connections_form_offers_a_shared_token_and_reads_it_back():
    html = _default_connections_html(seed={"heet": {"enabled": True, "token": "shared-heet-token"}})
    assert "<h6>HEET</h6>" in html
    assert 'name="heet_enabled" checked' in html
    assert 'name="heet_token" value="shared-heet-token"' in html
    for gone in ("heet_instance_count", "heet_default_instance", 'data-instance-container="heet"'):
        assert gone not in html, gone

    config = _seed_config_from_form(FormData([("heet_enabled", "on"), ("heet_token", " shared-heet-token ")]))
    assert sanitize_runtime_profile_config_dict(config)["heet"] == {"enabled": True, "token": "shared-heet-token"}


def test_an_untouched_default_connections_section_stores_nothing():
    assert "heet" not in _seed_config_from_form(FormData([("heet_token", "")]))


# --------------------------------------------------------------------------
# The connector, its guidance and its help
# --------------------------------------------------------------------------


def test_the_connector_is_listed_with_its_test_and_follows_the_proxy_assignments():
    spec = get_connector_spec("heet")
    assert spec.label == "HEET" and spec.is_settings
    assert spec.config_sections == spec.form_sections == spec.managed_sections == ("heet",)
    assert spec.test_targets == ("heet",)
    assert spec.panel_template == "partials/connectors/heet.html"
    assert "heet" in PROXY_ASSIGNABLE_CONNECTORS and spec.proxy_choice == "selectable"
    assert spec.state_of({}) == STATE_NOT_SET_UP
    assert spec.state_of({"heet": {"enabled": True}}) == STATE_NOT_SET_UP
    assert spec.state_of({"heet": dict(HEET)}) == STATE_CONNECTED
    assert spec.state_of({"heet": {**HEET, "enabled": False}}) == STATE_OFF


def test_the_guidance_and_the_help_ask_for_the_token_alone():
    guidance = CONNECTION_GUIDANCE["heet"]
    assert guidance["user_fields"] == ["token"]
    steps = " ".join(guidance["steps"])
    assert "token" in steps
    for gone in ("address", "https://", "name the assistant"):
        assert gone not in steps, gone

    topic = get_topic("connect-heet")
    assert topic is not None
    for locale in ("", "zh-Hans", "zh-Hant-HK"):
        text = (ROOT / "app" / "help" / locale / "connect-heet.md").read_text(encoding="utf-8")
        for gone in ("API URL", "--instance", "`efp`"):
            assert gone not in text, (locale, gone)


def test_the_front_end_has_no_heet_instance_group():
    chat_ui = (ROOT / "app" / "static" / "js" / "chat_ui.js").read_text(encoding="utf-8")
    assert 'normalizeInstanceInputs(root, "heet")' not in chat_ui
    assert '"heet": [[' not in chat_ui
    tooltips = (ROOT / "app" / "static" / "js" / "tooltips.js").read_text(encoding="utf-8")
    assert 'input[name="heet_token"]' in tooltips
    assert 'data-instance-item="heet"' not in tooltips
    assert "heet_default_instance" not in tooltips
