"""Assistant rows in the sidebar: two lines on every row, both with something to say.

A row used to carry a runtime-type badge under the name. With one runtime that
badge went away, and most rows were left as a single line floating in a card
sized for two; the second line only appeared for a row with an unread count, a
running chat or a share mark, so a row also changed height when one arrived.

Now every row is the same two lines. The first is the name and when the
assistant was last used; the second is the status word, then the member's own
description (or what is happening while the assistant starts or needs
attention), with the badges at its end. Nothing here is a setting: all of it is
read from what the Portal already knows.

The pure helpers run under node; the markup, the in-place refresh and the
stylesheet are pinned by static assertions. The API half (last_activity_at on
the list and on every status reading) is in test_assistant_status_refresh.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from tests._js_extract_helpers import I18N_STUB, _extract_js_function

REPO = Path(__file__).resolve().parents[1]
CHAT_JS = (REPO / "app/static/js/chat_ui.js").read_text(encoding="utf-8")
CSS = (REPO / "app/static/css/app.css").read_text(encoding="utf-8")


def _run_node(script: str) -> dict:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node is not installed")
    with tempfile.TemporaryDirectory() as tmp:
        script_path = Path(tmp) / "case.js"
        script_path.write_text(I18N_STUB + script, encoding="utf-8")
        result = subprocess.run([node_bin, str(script_path)], check=False, text=True, capture_output=True, encoding="utf-8")
    if result.returncode != 0:
        raise AssertionError(f"node failed\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}")
    return json.loads(result.stdout.strip().splitlines()[-1])


def _functions(*names: str) -> str:
    return "\n".join(_extract_js_function(CHAT_JS, name) for name in names)


def _css_rule(selector: str) -> str:
    return CSS.split(f"{selector} {{", 1)[1].split("}", 1)[0]


# ------------------------------------------------------------------ last use


def test_last_use_is_a_short_relative_label_in_the_page_language():
    data = _run_node(
        _functions("formatAgentLastUsed")
        + """
const now = Date.parse("2026-12-01T12:00:00Z");
const label = (secondsAgo) => formatAgentLastUsed(now - secondsAgo * 1000, now);
const narrow = (locale) => new Intl.RelativeTimeFormat(locale, { numeric: "always", style: "narrow" });
const cases = [
  [60, 1, "minute"], [59 * 60 + 59, 59, "minute"],
  [3600, 1, "hour"], [23 * 3600, 23, "hour"],
  [86400, 1, "day"], [6 * 86400, 6, "day"],
  [7 * 86400, 1, "week"], [29 * 86400, 4, "week"],
  [30 * 86400, 1, "month"], [364 * 86400, 12, "month"],
  [365 * 86400, 1, "year"], [800 * 86400, 2, "year"],
];
const out = {
  justNow: [0, 1, 59].map(label),
  // A clock a little ahead of the server must not read as the future.
  ahead: formatAgentLastUsed(now + 90000, now),
  never: [NaN, undefined, null].map((value) => formatAgentLastUsed(value, now)),
  english: cases.map(([seconds, count, unit]) => label(seconds) === narrow("en").format(-count, unit)),
  sample: label(2 * 3600),
};
globalThis.window = { EFP_I18N: { locale: "zh-Hans" } };
out.chinese = label(2 * 3600) === narrow("zh-Hans").format(-2, "hour");
out.chineseDiffers = label(2 * 3600) !== out.sample;
globalThis.window = { EFP_I18N: { locale: "not a locale" } };
out.badLocale = label(2 * 3600) === out.sample;
console.log(JSON.stringify(out));
"""
    )
    assert data["justNow"] == ["just now", "just now", "just now"]
    assert data["ahead"] == "just now"
    assert data["never"] == ["", "", ""]
    assert all(data["english"]), data["english"]
    # Short enough for the corner of the row, and a count, not "yesterday".
    assert "2" in data["sample"] and len(data["sample"]) <= 12
    assert data["chinese"] and data["chineseDiffers"]
    assert data["badLocale"]


def test_last_use_reads_zoneless_times_as_utc_and_takes_the_later_reading():
    data = _run_node(
        "const state = { agentStatus: new Map() };\n"
        + _functions("runtimeTimestampMs", "agentLastActivityMs")
        + """
const utc = (text) => Date.parse(text);
const out = {};
out.zoneless = agentLastActivityMs({ id: "a", last_activity_at: "2026-11-30T09:30:00" }) === utc("2026-11-30T09:30:00Z");
out.micros = agentLastActivityMs({ id: "a", last_activity_at: "2026-11-30T09:30:00.123456" }) === utc("2026-11-30T09:30:00.123Z");
out.never = Number.isNaN(agentLastActivityMs({ id: "a", last_activity_at: null }));
out.noAgent = Number.isNaN(agentLastActivityMs(null));
// The status poll brings a newer time than the list had on load.
state.agentStatus.set("a", { status: "running", last_activity_at: "2026-12-01T08:00:00" });
out.pollWins = agentLastActivityMs({ id: "a", last_activity_at: "2026-11-30T09:30:00" }) === utc("2026-12-01T08:00:00Z");
// A reading without the field (an older server) keeps what the list said.
state.agentStatus.set("a", { status: "running" });
out.listKept = agentLastActivityMs({ id: "a", last_activity_at: "2026-11-30T09:30:00" }) === utc("2026-11-30T09:30:00Z");
// A stale poll never moves the time backwards.
state.agentStatus.set("a", { status: "running", last_activity_at: "2026-11-01T00:00:00" });
out.neverBackwards = agentLastActivityMs({ id: "a", last_activity_at: "2026-11-30T09:30:00" }) === utc("2026-11-30T09:30:00Z");
console.log(JSON.stringify(out));
"""
    )
    assert all(data.values()), data


# ---------------------------------------------------------------- second line


def test_second_line_says_what_the_assistant_is_for_unless_something_is_happening():
    data = _run_node(
        _functions("compactText", "agentRowNote")
        + """
const agent = { description: "  Cuts release notes\\n and tags  " };
const ready = { key: "ready", tone: "success", detail: "Ready to chat." };
const stopped = { key: "stopped", tone: "neutral", detail: "Start this assistant when you need it." };
const restartToApply = { key: "ready", tone: "warning", detail: "Your connector settings changed." };
const starting = { key: "starting", tone: "warning", detail: "Runtime is preparing.", busy: true };
const stopping = { key: "stopping", tone: "neutral", detail: "Pausing the runtime.", busy: true };
const attention = { key: "attention", tone: "error", detail: "ImagePullBackOff" };
console.log(JSON.stringify({
  ready: agentRowNote(agent, ready),
  stopped: agentRowNote(agent, stopped),
  restartToApply: agentRowNote(agent, restartToApply),
  starting: agentRowNote(agent, starting),
  stopping: agentRowNote(agent, stopping),
  attention: agentRowNote(agent, attention),
  noDescription: [agentRowNote({}, ready), agentRowNote({ description: null }, stopped), agentRowNote({ description: "   " }, ready)],
  long: agentRowNote({ description: "x".repeat(400) }, ready).length,
}));
"""
    )
    assert data["ready"] == "Cuts release notes and tags"
    assert data["stopped"] == "Cuts release notes and tags"
    # The label already says "Restart to apply"; the description stays.
    assert data["restartToApply"] == "Cuts release notes and tags"
    assert data["starting"] == "Runtime is preparing."
    assert data["stopping"] == "Pausing the runtime."
    assert data["attention"] == "ImagePullBackOff"
    # No description, nothing to report: the status word stands alone.
    assert data["noDescription"] == ["", "", ""]
    assert data["long"] <= 160


def test_hover_text_carries_what_the_row_has_no_room_for():
    data = _run_node(
        "const state = { agentStatus: new Map() };\n"
        + _functions("runtimeTimestampMs", "compactText", "agentLastActivityMs", "agentRowHoverText", "agentRowAriaLabel")
        + """
const health = { key: "ready", detail: "Ready to chat." };
const full = { id: "a", name: "Release helper", description: "Cuts release notes", last_activity_at: "2026-11-30T09:30:00" };
const bare = { id: "b", name: "" };
console.log(JSON.stringify({
  full: agentRowHoverText(full, "running", health).split("\\n"),
  bare: agentRowHoverText(bare, "stopped", health).split("\\n"),
  aria: agentRowAriaLabel(full, "running", health),
  ariaBare: agentRowAriaLabel(bare, "stopped", health),
}));
"""
    )
    assert data["full"][:4] == ["Release helper", "Status: running", "Ready to chat.", "Cuts release notes"]
    assert data["full"][4].startswith("Last used: ") and "2026" in data["full"][4]
    assert data["bare"] == ["Assistant", "Status: stopped", "Ready to chat."]
    assert data["aria"] == "Release helper. Status running. Ready to chat. Cuts release notes"
    assert data["ariaBare"] == "Assistant. Status stopped. Ready to chat."


# --------------------------------------------------------------------- markup


def test_every_row_is_built_with_both_lines_and_a_badge_holder():
    render = _extract_js_function(CHAT_JS, "renderAgentList")
    head = render.split('<div class="portal-agent-row-head">', 1)[1].split("</div>", 1)[0]
    sub = render.split('<div class="portal-agent-row-sub">', 1)[1].split("</div>", 1)[0]

    assert "portal-agent-name" in head
    assert '<span class="portal-agent-row-time">${safe(formatAgentLastUsed(agentLastActivityMs(agent)))}</span>' in head
    assert "portal-agent-status-label" not in head

    assert 'portal-agent-status-label is-${safe(health.tone)}' in sub
    assert '<span class="portal-agent-row-note">${safe(agentRowNote(agent, health))}</span>' in sub
    # Always there, even with nothing in it: an unread count has somewhere to
    # land, and the row does not grow a line when one arrives.
    assert '<span class="portal-agent-row-badges">${rowBadges}</span>' in sub
    assert "${rowBadges ?" not in render

    assert "row.title = agentRowHoverText(agent, status, health);" in render
    assert 'row.setAttribute("aria-label", agentRowAriaLabel(agent, status, health));' in render


def test_rows_are_refreshed_in_place_including_the_note_and_the_last_use():
    sync = _extract_js_function(CHAT_JS, "syncAgentListStatus")
    assert 'row.querySelector(".portal-agent-row-note")' in sync
    assert "note.textContent = agentRowNote(agent, health);" in sync
    # A hovered row keeps its hint in data-tooltip, which beats a later title.
    assert "setAgentRowHoverText(row, agentRowHoverText(agent, status, health));" in sync
    assert "row.title =" not in sync
    hover = _extract_js_function(CHAT_JS, "setAgentRowHoverText")
    assert 'if (typeof setTooltip === "function") setTooltip(row, text);' in hover

    activity = _extract_js_function(CHAT_JS, "syncAgentListActivity")
    assert 'row.querySelector(".portal-agent-row-time")' in activity
    # A poll that brings nothing new must not touch the DOM.
    assert "if (time.textContent === label) return;" in activity
    assert "renderAgentList" not in activity

    snapshot = _extract_js_function(CHAT_JS, "applyAgentStatusSnapshot")
    assert snapshot.index("syncAgentListActivity();") < snapshot.index("if (!changed.length) return;")

    unread = _extract_js_function(CHAT_JS, "syncAgentRowUnreadBadge")
    assert 'badges.insertBefore(unreadBadge, badges.querySelector(".portal-agent-shared"));' in unread


# ----------------------------------------------------------------- stylesheet


def test_both_lines_have_a_fixed_height_so_no_row_changes_size():
    assert "height: 20px" in _css_rule(".portal-agent-row-head")
    sub = _css_rule(".portal-agent-row-sub")
    assert "height: 18px" in sub
    # Under the name, not under the status dot.
    assert "padding-left: 16px" in sub

    summary = _css_rule(".portal-agent-row-summary")
    assert "text-overflow: ellipsis" in summary and "white-space: nowrap" in summary and "min-width: 0" in summary

    badges = _css_rule(".portal-agent-row-badges")
    assert "flex-wrap" not in badges
    assert "flex: 0 0 auto" in badges
    assert ".portal-agent-row-badges:empty { display: none; }" in CSS
    # Every badge fits the 18px line: 14px of text, 1px padding, 1px border.
    for selector in (".portal-agent-shared", ".portal-agent-chat-badge"):
        rule = _css_rule(selector)
        assert "line-height: 14px" in rule and "padding: 1px " in rule
    assert "height: 18px" in _css_rule(".portal-agent-unread")


def test_the_status_word_reads_as_text_and_the_note_brings_its_own_separator():
    label = _css_rule(".portal-agent-status-label")
    assert "text-transform" not in label
    assert "font-size" not in label
    # The dot between status and note exists only when there is a note.
    assert '.portal-agent-row-note:not(:empty)::before { content: "\\00b7";' in CSS
