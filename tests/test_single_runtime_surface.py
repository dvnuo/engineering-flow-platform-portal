"""One runtime: the Portal offers no engine to choose and names no second runtime.

Assistants ran on one of two runtimes until revision 0051
(tests/test_one_runtime_migration.py). These guards keep the choice from
coming back piecemeal: a field in a schema, a row in a panel, a branch in the
provisioning code.
"""
from __future__ import annotations

from pathlib import Path

from app.config import Settings
from app.models.agent import Agent
from app.models.assistant_type import AssistantType
from app.schemas.agent import AgentChatModelProfileResponse, AgentCreateRequest, AgentResponse, AgentUpdateRequest
from app.schemas.assistant_type import (
    AssistantTypeCreateRequest,
    AssistantTypeResponse,
    AssistantTypeUpdateRequest,
)

ROOT = Path(__file__).resolve().parents[1]
RETIRED = "open" + "code"
TEXT_SUFFIXES = {".py", ".js", ".html", ".css", ".md", ".json", ".txt", ".yaml", ".yml", ".sh", ".toml", ".ini"}
# Where "runtime_type" may still appear under app/: the three history tables
# keep an unread column of that name, and an app's rollup rows fill it.
RUNTIME_TYPE_ALLOWED = {
    "app/models/agent_execution.py",
    "app/models/error_event.py",
    "app/models/usage_daily_rollup.py",
    "app/services/usage_rollup_service.py",
}


def _text_files(*roots: str):
    for root in roots:
        base = ROOT / root
        if base.is_file():
            yield base
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.suffix in TEXT_SUFFIXES and "__pycache__" not in path.parts:
                yield path


def _relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def test_nothing_shipped_names_the_retired_runtime():
    offenders = [
        _relative(path)
        for path in _text_files("app", "docs", "k8s", "integration", "scripts", "README.md", "Dockerfile")
        if RETIRED in path.read_text(encoding="utf-8", errors="ignore").lower()
    ]
    assert offenders == []


def test_only_the_history_columns_still_say_runtime_type():
    offenders = []
    for path in _text_files("app"):
        text = path.read_text(encoding="utf-8", errors="ignore")
        if any(marker in text for marker in ("runtime_type", "RUNTIME_TYPE", "runtimeType", "runtime-type")):
            offenders.append(_relative(path))
    assert sorted(set(offenders) - RUNTIME_TYPE_ALLOWED) == []


def test_schemas_models_and_settings_carry_no_runtime_type():
    for schema in (
        AgentCreateRequest,
        AgentUpdateRequest,
        AgentResponse,
        AgentChatModelProfileResponse,
        AssistantTypeCreateRequest,
        AssistantTypeUpdateRequest,
        AssistantTypeResponse,
    ):
        assert "runtime_type" not in schema.model_fields, schema.__name__
    assert "runtime_type" not in Agent.__table__.c
    assert "runtime_type" not in AssistantType.__table__.c
    assert not [name for name in Settings.model_fields if "runtime_type" in name or RETIRED in name]


def test_the_wizards_and_the_types_panel_offer_no_engine():
    app_html = (ROOT / "app/templates/app.html").read_text(encoding="utf-8")
    panel = (ROOT / "app/templates/partials/assistant_types_panel.html").read_text(encoding="utf-8")
    for html in (app_html, panel):
        assert 't("Engine")' not in html
        assert "Runtime Type" not in html
    # Step 1 of both wizards asks for the name and nothing else.
    assert 'data-create-step-panel="name"' in app_html
    assert 'data-edit-step-panel="name"' in app_html
    assert app_html.count('<span class="create-agent-step-label">{{ t("Name") }}</span>') == 2


def test_usage_and_error_views_have_no_runtime_breakdown():
    usage = (ROOT / "app/templates/partials/admin_usage_panel.html").read_text(encoding="utf-8")
    assert "by_runtime" not in usage and "runtime_label" not in usage
    assert 't("By kind")' in usage and 't("Failures by kind")' in usage
    detail = (ROOT / "app/templates/partials/admin_error_detail.html").read_text(encoding="utf-8")
    assert 't("Runtime")' not in detail
