"""A compaction no longer removes messages: the transcript keeps them and shows where it happened."""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from _js_extract_helpers import _extract_js_function
from app.api.proxy import _session_turn_request_session_id


CHAT_JS = Path("app/static/js/chat_ui.js").read_text(encoding="utf-8")
CSS = Path("app/static/css/app.css").read_text(encoding="utf-8")


def _run_node(script: str):
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node is not installed; skipping the compaction divider test")
    # Through a file: a bundle on the command line runs into Windows' limit.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "compaction_divider_case.js"
        path.write_text(script, encoding="utf-8")
        result = subprocess.run([node_bin, str(path)], check=False, text=True, capture_output=True)
    if result.returncode != 0:
        raise AssertionError(f"node failed\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}")
    return json.loads(result.stdout.strip())


def _bundle(*names: str) -> str:
    return "\n".join(_extract_js_function(CHAT_JS, name) for name in names)


BOUNDARY = {
    "id": "b1",
    "role": "system",
    "type": "compaction_summary",
    "content": "## Goal\n- ship it",
    "metadata": {"compaction_boundary": True, "auto": True},
    "parts": [
        {
            "type": "compaction",
            "compaction": {
                "summary": "## Goal\n- ship it",
                "auto": True,
                "metadata": {"boundary": True, "compacted_message_count": 4},
            },
        }
    ],
}
REWRITE = {
    "id": "s1",
    "role": "system",
    "type": "compaction_summary",
    "content": "old summary",
    "parts": [{"type": "compaction", "compaction": {"summary": "old summary", "auto": False, "metadata": {}}}],
}


def test_a_compaction_is_its_own_entry_and_splits_the_assistant_bubble():
    messages = [
        {"id": "u1", "role": "user", "content": "Q"},
        {"id": "a1", "role": "assistant", "content": "before"},
        BOUNDARY,
        {"id": "a2", "role": "assistant", "content": "after"},
        {"id": "u2", "role": "user", "content": "Q2"},
        REWRITE,
        {"id": "a3", "role": "assistant", "content": "later"},
        {"id": "sys", "role": "system", "content": "an ordinary system note"},
    ]
    script = _bundle(
        "compactionFromMessage",
        "getAssistantDisplayGroupKey",
        "questionAnswerFromMessage",
        "groupSessionMessagesForDisplay",
        "getAssistantGroupMessageIds",
    ) + f"""
const entries = groupSessionMessagesForDisplay({json.dumps(messages)});
console.log(JSON.stringify(entries.map((entry) => ({{
  type: entry.type,
  ids: entry.type === "assistant_group" ? getAssistantGroupMessageIds(entry) : [entry.message?.id],
  boundary: entry.boundary,
  auto: entry.auto,
  summary: entry.summary,
}}))));
"""
    entries = _run_node(script)

    assert [(entry["type"], entry["ids"]) for entry in entries] == [
        ("message", ["u1"]),
        ("assistant_group", ["a1"]),
        ("compaction", ["b1"]),
        ("assistant_group", ["a2"]),
        ("message", ["u2"]),
        ("compaction", ["s1"]),
        ("assistant_group", ["a3"]),
    ]
    assert entries[2]["boundary"] is True and entries[2]["auto"] is True
    assert entries[2]["summary"] == "## Goal\n- ship it"
    assert entries[5]["boundary"] is False and entries[5]["auto"] is False


def test_grouping_still_works_in_a_bundle_without_the_compaction_helper():
    # Other node tests bundle the grouping on its own.
    script = _bundle(
        "getAssistantDisplayGroupKey",
        "questionAnswerFromMessage",
        "groupSessionMessagesForDisplay",
    ) + f"""
console.log(JSON.stringify(groupSessionMessagesForDisplay({json.dumps([{"id": "u1", "role": "user", "content": "Q"}, BOUNDARY])}).map((entry) => entry.type)));
"""
    assert _run_node(script) == ["message"]


DOM_STUB = """
function makeNode(tag) {
  const node = {
    tag, className: "", dataset: {}, textContent: "", children: [], listeners: {}, type: "",
    _html: "",
    appendChild(child) { this.children.push(child); return child; },
    addEventListener(name, fn) { this.listeners[name] = fn; },
  };
  Object.defineProperty(node, "innerHTML", { get() { return this._html; }, set(value) { this._html = String(value); } });
  return node;
}
const document = { createElement: makeNode };
const window = {};
function safe(value) { return String(value).replace(/&/g, "&amp;").replace(/</g, "&lt;"); }
let writable = true;
function getSelectedAgent() { return { id: "agent-1" }; }
function canWriteAgent() { return writable; }
function describe(node) {
  return { tag: node.tag, className: node.className, dataset: node.dataset, text: node.textContent, html: node._html, children: node.children.map(describe) };
}
"""


def test_the_divider_of_a_boundary_shows_its_summary_and_offers_nothing_to_restore():
    script = DOM_STUB + _bundle("compactionFromMessage", "compactedHistoryIsRestorable", "buildCompactionDividerNode") + f"""
const entry = compactionFromMessage({json.dumps(BOUNDARY)});
const node = buildCompactionDividerNode(entry, {{ restorable: false }});
console.log(JSON.stringify(describe(node)));
"""
    node = _run_node(script)

    assert node["className"] == "portal-compaction-divider"
    assert node["dataset"] == {"compactionKind": "boundary", "messageId": "b1"}
    assert len(node["children"]) == 1
    details = node["children"][0]
    assert details["tag"] == "details"
    label, body = details["children"]
    assert label["tag"] == "summary"
    assert "Earlier conversation summarized" in label["html"]
    assert "The messages above are unchanged." in body["children"][0]["text"]
    summary = body["children"][1]
    assert "md-render" in summary["className"]
    assert summary["dataset"]["md"] == "## Goal\n- ship it"


def test_the_divider_of_an_old_rewrite_offers_to_restore_when_a_checkpoint_exists():
    script = DOM_STUB + _bundle("compactionFromMessage", "compactedHistoryIsRestorable", "buildCompactionDividerNode") + f"""
const entry = compactionFromMessage({json.dumps(REWRITE)});
const withCheckpoint = compactedHistoryIsRestorable({{ last_manual_compact_checkpoint_id: "checkpoint_1" }});
const withoutCheckpoint = compactedHistoryIsRestorable({{ last_manual_compact_checkpoint_id: null }});
writable = false;
const readOnly = compactedHistoryIsRestorable({{ last_manual_compact_checkpoint_id: "checkpoint_1" }});
const node = buildCompactionDividerNode(entry, {{ restorable: withCheckpoint }});
console.log(JSON.stringify({{ withCheckpoint, withoutCheckpoint, readOnly, node: describe(node) }}));
"""
    out = _run_node(script)

    assert out["withCheckpoint"] is True
    assert out["withoutCheckpoint"] is False
    # Restoring rewrites the session: not for someone who can only read it.
    assert out["readOnly"] is False
    node = out["node"]
    assert node["dataset"]["compactionKind"] == "rewrite"
    details, actions = node["children"]
    assert "Earlier messages replaced by a summary" in details["children"][0]["html"]
    assert "removed the messages before this point" in details["children"][1]["children"][0]["text"]
    button = actions["children"][0]
    assert button["tag"] == "button"
    assert button["text"] == "Restore earlier messages"


def test_history_draws_the_divider_and_the_page_can_ask_for_a_restore():
    assert 'if (entry.type === "compaction") {' in CHAT_JS
    assert "restorable: !entry.boundary && compactedHistoryIsRestorable(metadata)," in CHAT_JS
    assert "/history/restore`" in CHAT_JS
    assert 'tn(count, "1 earlier message restored", "{n} earlier messages restored")' in CHAT_JS
    # The restore button shows it is working and does not fire twice.
    assert 'window.portalBusyButton(button, t("Restoring' in CHAT_JS
    for selector in (
        ".portal-compaction-divider {",
        ".portal-compaction-label {",
        ".portal-compaction-body {",
        ".portal-compaction-details[open] .portal-compaction-chevron",
    ):
        assert selector in CSS, selector


def test_compact_says_what_it_does_now_and_handles_a_conversation_too_short_to_compact():
    start = CHAT_JS.index("async function compactCurrentConversation()")
    body = CHAT_JS[start:CHAT_JS.index("\nfunction setMainView(", start)]
    assert "Nothing is removed from the transcript." in body
    assert "recovery checkpoint" not in CHAT_JS
    assert "const compacted = result?.compacted !== false;" in body
    assert 't("This conversation is too short to compact")' in body
    # Nothing changed, so the transcript is not reloaded for it.
    assert body.index("if (compacted) {") < body.index("await loadSessionForAgent(")


def test_a_compact_request_is_recognised_as_a_turn():
    assert _session_turn_request_session_id("POST", "api/sessions/s-1/compact") == "s-1"
    assert _session_turn_request_session_id("post", "/api/sessions/S-2/compact/") == "S-2"
    assert _session_turn_request_session_id("GET", "api/sessions/s-1/compact") is None
    assert _session_turn_request_session_id("POST", "api/sessions/s-1/history/restore") is None
    assert _session_turn_request_session_id("POST", "api/sessions/s-1/context-usage") is None


def test_the_proxy_gives_a_compact_request_the_runtime_profile_and_leaves_a_restore_alone(monkeypatch):
    from app.main import app
    import app.api.proxy as proxy_module

    fake_user = SimpleNamespace(id=77, username="runtime-user", nickname="Runtime User", role="user", preferences_json="{}")
    fake_agent = SimpleNamespace(id="agent-1", owner_user_id=77, visibility="private", status="running", name="Agent One")

    def _override_db():
        yield object()

    app.dependency_overrides[proxy_module.get_current_user] = lambda: fake_user
    app.dependency_overrides[proxy_module.get_db] = _override_db
    captured = []
    try:
        monkeypatch.setattr(proxy_module, "AgentRepository", lambda _db: SimpleNamespace(get_by_id=lambda _agent_id: fake_agent))
        monkeypatch.setattr(
            proxy_module.runtime_execution_context_service,
            "build_runtime_metadata",
            lambda _db, _agent: {"runtime_profile_id": "server-runtime", "provider": "openai", "model": "gpt-5"},
        )
        monkeypatch.setattr(
            proxy_module,
            "apply_session_run_settings",
            lambda _db, _agent, payload: {**payload, "model_override": "gpt-6-sol"},
        )

        async def _fake_forward(**kwargs):
            captured.append(kwargs)
            return 200, b'{"success": true}', "application/json"

        monkeypatch.setattr(proxy_module.proxy_service, "forward", _fake_forward)
        client = TestClient(app)
        compact = client.post(
            "/a/agent-1/api/sessions/s-1/compact",
            json={"metadata": {"provider": "spoofed"}},
        )
        restore = client.post("/a/agent-1/api/sessions/s-1/history/restore", json={})
    finally:
        app.dependency_overrides.clear()

    assert (compact.status_code, restore.status_code) == (200, 200)
    compact_body = json.loads(captured[0]["body"].decode("utf-8"))
    # The server-owned profile replaces whatever the browser sent, and the
    # session's own model writes the summary.
    assert compact_body["metadata"]["provider"] == "openai"
    assert compact_body["metadata"]["runtime_profile_id"] == "server-runtime"
    assert compact_body["session_id"] == "s-1"
    assert compact_body["model_override"] == "gpt-6-sol"
    # A restore makes no model call: forwarded as it came.
    assert json.loads(captured[1]["body"].decode("utf-8")) == {}
