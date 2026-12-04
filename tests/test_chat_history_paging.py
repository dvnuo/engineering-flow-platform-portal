"""A conversation is loaded a page at a time: its end first, earlier turns on the way up."""

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from _js_extract_helpers import _extract_js_function


CHAT_JS = Path("app/static/js/chat_ui.js").read_text(encoding="utf-8")
CSS = Path("app/static/css/app.css").read_text(encoding="utf-8")


def _run_node(script: str):
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node is not installed; skipping the history paging test")
    # Through a file: a bundle on the command line runs into Windows' limit.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "history_paging_case.js"
        path.write_text(script, encoding="utf-8")
        result = subprocess.run([node_bin, str(path)], check=False, text=True, capture_output=True, encoding="utf-8")
    if result.returncode != 0:
        raise AssertionError(f"node failed\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}")
    return json.loads(result.stdout.strip().splitlines()[-1])


def _constant(name: str) -> str:
    match = re.search(rf"^const {name} = \d+;$", CHAT_JS, flags=re.M)
    assert match, name
    return match.group(0)


def _bundle(*names: str) -> str:
    return "\n".join(_extract_js_function(CHAT_JS, name) for name in names)


PAGING = (
    "sessionTranscriptPath",
    "currentTranscriptToken",
    "transcriptTokenIsCurrent",
    "messageScrollContainer",
    "setEarlierHistory",
    "earlierHistoryCredits",
    "earlierHistoryRow",
    "syncEarlierHistoryRow",
    "maybeLoadEarlierHistory",
    "loadEarlierHistory",
    "prependEarlierHistory",
)

# A list whose rows are 100px high inside a scroller, and everything the paging
# code calls that is not its own.
HARNESS = """
function makeNode(tag) {
  return {
    tag, className: "", dataset: {}, textContent: "", type: "", children: [], parent: null, listeners: {},
    appendChild(child) { return this.insertBefore(child, null); },
    removeChild(child) {
      const at = this.children.indexOf(child);
      if (at >= 0) this.children.splice(at, 1);
      child.parent = null;
      return child;
    },
    insertBefore(child, ref) {
      if (child === ref) return child;
      if (child.parent) child.parent.removeChild(child);
      const at = ref ? this.children.indexOf(ref) : -1;
      child.parent = this;
      if (at < 0) this.children.push(child); else this.children.splice(at, 0, child);
      return child;
    },
    remove() { if (this.parent) this.parent.removeChild(this); },
    addEventListener(name, fn) { this.listeners[name] = fn; },
    querySelector(selector) {
      if (selector === "button") return this.children.find((child) => child.tag === "button") || null;
      if (selector === '[data-history-earlier="1"]') return this.children.find((child) => child.dataset.historyEarlier === "1") || null;
      return null;
    },
    get firstChild() { return this.children[0] || null; },
    get nextSibling() {
      if (!this.parent) return null;
      return this.parent.children[this.parent.children.indexOf(this) + 1] || null;
    },
  };
}
const document = { createElement: makeNode };
const list = makeNode("div");
const scroller = { scrollTop: 0, clientHeight: 400, get scrollHeight() { return list.children.length * 100; } };
const dom = { messageList: list, messageScroll: scroller };
const state = { selectedAgentId: "agent-1" };
const transcript = { agentId: "agent-1", sessionId: "s 1", generation: 1, phase: "ready", earlier: { before: "", credits: null, loading: false } };

const seen = { requests: [], busy: [], released: 0, rendered: [], decorated: [], editPasses: 0, settled: 0, toasts: [], reloads: [], drawn: [] };
let answer = async () => ({ messages: [], page: null });
async function agentApiFor(agentId, path) { seen.requests.push([agentId, path]); return answer(path); }
const window = {
  portalBusyButton(button, label) {
    seen.busy.push(label);
    button.busy = true;
    return () => { button.busy = false; seen.released += 1; };
  },
};
function renderChatHistory(messages, metadata, { into = null } = {}) {
  seen.drawn.push({ ids: messages.map((message) => message.id), separate: Boolean(into) });
  messages.forEach((message) => {
    const row = makeNode("div");
    row.dataset.messageId = message.id;
    into.appendChild(row);
  });
}
function renderMarkdown(row) { seen.rendered.push(row.dataset.messageId); }
function decorateToolMessages(row) { seen.decorated.push(row.dataset.messageId); }
function addEditButtonsToMessages() { seen.editPasses += 1; }
function settleMessageRows() { seen.settled += 1; }
function showToast(message) { seen.toasts.push(message); }
async function loadSessionForAgent(agentId, sessionId, options) { seen.reloads.push([agentId, sessionId, options]); }

function addRow(id) {
  const row = makeNode("div");
  row.dataset.messageId = id;
  list.appendChild(row);
  return row;
}
function rowIds() {
  return list.children.map((child) => (child.dataset.historyEarlier === "1" ? "(earlier)" : child.dataset.messageId));
}
"""


def _script(body: str) -> str:
    return "\n".join([_constant("TRANSCRIPT_PAGE_MESSAGES"), _constant("EARLIER_HISTORY_SCROLL_PX"), HARNESS, _bundle(*PAGING), body])


def test_a_session_is_asked_for_as_a_transcript_page():
    script = _constant("TRANSCRIPT_PAGE_MESSAGES") + "\n" + _bundle("sessionTranscriptPath") + """
console.log(JSON.stringify({
  last: sessionTranscriptPath("s 1"),
  earlier: sessionTranscriptPath("s-1", { before: "msg/7" }),
  one: sessionTranscriptPath("s-1", { limit: 1 }),
}));
"""
    paths = _run_node(script)
    assert paths == {
        "last": "/api/sessions/s%201?view=transcript&limit=60",
        "earlier": "/api/sessions/s-1?view=transcript&limit=60&before=msg%2F7",
        "one": "/api/sessions/s-1?view=transcript&limit=1",
    }


def test_the_row_above_the_messages_follows_what_the_runtime_says():
    script = _script("""
addRow("u-9");
addRow("a-9");
const steps = [];
const note = (label) => steps.push({ label, rows: rowIds(), earlier: { ...transcript.earlier } });

setEarlierHistory({ has_more: true, before: "u-9", earlier_credits: 12.5 });
note("more above");
const row = list.children[0];
const button = row.children[0];

// Something else was put in front (a restored row, a notice): the offer goes back to the top.
list.insertBefore(makeNode("div"), list.firstChild).dataset.messageId = "notice";
setEarlierHistory({ has_more: true, before: "u-9" });
note("moved back");
const sameRow = list.children[0] === row;

setEarlierHistory({ has_more: false, before: "u-1", earlier_credits: 3 });
note("start reached");
setEarlierHistory(null);
note("an image without the view");

console.log(JSON.stringify({
  steps, sameRow,
  row: { className: row.className, tag: row.tag },
  button: { tag: button.tag, type: button.type, className: button.className, text: button.textContent, clickable: typeof button.listeners.click },
}));
""")
    out = _run_node(script)

    by_label = {step["label"]: step for step in out["steps"]}
    assert by_label["more above"]["rows"] == ["(earlier)", "u-9", "a-9"]
    assert by_label["more above"]["earlier"] == {"before": "u-9", "credits": 12.5, "loading": False}
    assert by_label["moved back"]["rows"] == ["(earlier)", "notice", "u-9", "a-9"]
    assert by_label["moved back"]["earlier"]["credits"] is None
    assert out["sameRow"] is True
    # Nothing above: no offer, and nothing to add to the session's total.
    assert by_label["start reached"]["rows"] == ["notice", "u-9", "a-9"]
    assert by_label["start reached"]["earlier"] == {"before": "", "credits": None, "loading": False}
    assert by_label["an image without the view"]["rows"] == ["notice", "u-9", "a-9"]
    assert out["row"] == {"className": "portal-history-earlier", "tag": "div"}
    assert out["button"] == {
        "tag": "button",
        "type": "button",
        "className": "toolbar-secondary-btn portal-history-earlier-btn",
        "text": "Load earlier messages",
        "clickable": "function",
    }


def test_an_earlier_page_goes_in_front_and_the_reader_stays_where_they_were():
    script = _script("""
["u-5", "a-5", "u-6", "a-6"].forEach(addRow);
setEarlierHistory({ has_more: true, before: "u-5", earlier_credits: 40 });
list.dataset.rowsSettled = "1";
scroller.scrollTop = 30;
answer = async () => ({
  messages: [{ id: "u-3" }, { id: "a-3" }, { id: "u-4" }, { id: "a-4" }],
  metadata: {},
  page: { has_more: true, before: "u-3", earlier_credits: 15 },
});
(async () => {
  const pending = loadEarlierHistory();
  const whileLoading = { loading: transcript.earlier.loading, busy: list.children[0].children[0].busy === true };
  // Reaching the top again while the page is on its way asks for nothing.
  maybeLoadEarlierHistory(scroller);
  const loaded = await pending;
  console.log(JSON.stringify({
    loaded, whileLoading, seen,
    rows: rowIds(),
    scrollTop: scroller.scrollTop,
    earlier: transcript.earlier,
    settledFlag: list.dataset.rowsSettled ?? null,
  }));
})();
""")
    out = _run_node(script)

    assert out["loaded"] is True
    assert out["whileLoading"] == {"loading": True, "busy": True}
    assert out["seen"]["requests"] == [["agent-1", "/api/sessions/s%201?view=transcript&limit=60&before=u-5"]]
    assert out["seen"]["busy"] == ["Loading\u2026"]
    assert out["seen"]["released"] == 1
    # Drawn on its own and put in front: what was on screen is not drawn again.
    assert out["seen"]["drawn"] == [{"ids": ["u-3", "a-3", "u-4", "a-4"], "separate": True}]
    assert out["rows"] == ["(earlier)", "u-3", "a-3", "u-4", "a-4", "u-5", "a-5", "u-6", "a-6"]
    assert out["seen"]["rendered"] == ["u-3", "a-3", "u-4", "a-4"]
    assert out["seen"]["decorated"] == ["u-3", "a-3", "u-4", "a-4"]
    assert out["seen"]["editPasses"] == 1
    # Four rows of 100px went in above: the same message is still at the top of the view.
    assert out["scrollTop"] == 430
    assert out["earlier"] == {"before": "u-3", "credits": 15, "loading": False}
    # Every row is laid out for the measurement, then the rows settle again.
    assert out["settledFlag"] is None
    assert out["seen"]["settled"] == 1


def test_the_last_page_takes_the_offer_away():
    script = _script("""
["u-2", "a-2"].forEach(addRow);
setEarlierHistory({ has_more: true, before: "u-2" });
answer = async () => ({ messages: [{ id: "u-1" }, { id: "a-1" }], page: { has_more: false, before: "u-1", earlier_credits: null } });
(async () => {
  await loadEarlierHistory();
  const again = await loadEarlierHistory();
  console.log(JSON.stringify({ rows: rowIds(), again, requests: seen.requests.length, scrollTop: scroller.scrollTop }));
})();
""")
    out = _run_node(script)

    assert out["rows"] == ["u-1", "a-1", "u-2", "a-2"]
    assert out["again"] is False
    assert out["requests"] == 1
    # Two rows in, the offer row out: one row's height further down.
    assert out["scrollTop"] == 100


def test_reaching_the_top_asks_for_the_page_above():
    script = _script("""
["u-2", "a-2"].forEach(addRow);
const asked = () => seen.requests.length;
const counts = {};

scroller.scrollTop = 100;
maybeLoadEarlierHistory(scroller);
counts.nothingAbove = asked();

setEarlierHistory({ has_more: true, before: "u-2" });
scroller.scrollTop = EARLIER_HISTORY_SCROLL_PX + 1;
maybeLoadEarlierHistory(scroller);
counts.notAtTheTop = asked();

transcript.phase = "loading";
scroller.scrollTop = 0;
maybeLoadEarlierHistory(scroller);
counts.whileTheConversationLoads = asked();

transcript.phase = "ready";
maybeLoadEarlierHistory(scroller);
counts.atTheTop = asked();
maybeLoadEarlierHistory(scroller);
counts.stillLoading = asked();
console.log(JSON.stringify(counts));
""")
    assert _run_node(script) == {
        "nothingAbove": 0,
        "notAtTheTop": 0,
        "whileTheConversationLoads": 0,
        "atTheTop": 1,
        "stillLoading": 1,
    }
    scroll = _extract_js_function(CHAT_JS, "handleMessageScroll")
    assert 'if (typeof maybeLoadEarlierHistory === "function") maybeLoadEarlierHistory(el);' in scroll


def test_an_answer_for_a_conversation_that_is_no_longer_shown_is_dropped():
    script = _script("""
["u-2", "a-2"].forEach(addRow);
setEarlierHistory({ has_more: true, before: "u-2" });
let deliver;
answer = () => new Promise((resolve) => { deliver = resolve; });
(async () => {
  const pending = loadEarlierHistory();
  // The reader opened another conversation while the page was on its way.
  transcript.generation += 1;
  transcript.sessionId = "s-2";
  transcript.earlier = { before: "", credits: null, loading: false };
  deliver({ messages: [{ id: "u-1" }, { id: "a-1" }], page: { has_more: false } });
  const loaded = await pending;
  console.log(JSON.stringify({ loaded, drawn: seen.drawn.length, earlier: transcript.earlier }));
})();
""")
    out = _run_node(script)
    assert out == {"loaded": False, "drawn": 0, "earlier": {"before": "", "credits": None, "loading": False}}


def test_a_page_asked_with_a_replaced_cursor_is_dropped():
    # The same conversation was drawn again (an edit, a restore) while the page
    # was on its way: the list has a new start, and the old page does not fit it.
    script = _script("""
["u-2", "a-2"].forEach(addRow);
setEarlierHistory({ has_more: true, before: "u-2" });
let deliver;
answer = () => new Promise((resolve) => { deliver = resolve; });
(async () => {
  const pending = loadEarlierHistory();
  setEarlierHistory({ has_more: true, before: "u-7" });
  deliver({ messages: [{ id: "u-1" }], page: { has_more: false } });
  const loaded = await pending;
  console.log(JSON.stringify({ loaded, drawn: seen.drawn.length, before: transcript.earlier.before }));
})();
""")
    assert _run_node(script) == {"loaded": False, "drawn": 0, "before": "u-7"}


def test_a_cursor_that_went_away_reloads_the_conversation_and_other_failures_can_be_retried():
    script = _script("""
["u-2", "a-2"].forEach(addRow);
setEarlierHistory({ has_more: true, before: "u-2" });
(async () => {
  answer = async () => { throw new Error('{"error": "Message not found", "code": "cursor_not_found"}'); };
  const gone = await loadEarlierHistory();
  const afterGone = { reloads: seen.reloads.slice(), toasts: seen.toasts.slice(), loading: transcript.earlier.loading };

  answer = async () => { throw new Error("upstream connect error"); };
  const failed = await loadEarlierHistory();
  const afterFailure = { toasts: seen.toasts.slice(), loading: transcript.earlier.loading, released: seen.released, rows: rowIds() };

  answer = async () => ({ messages: [{ id: "u-1" }], page: { has_more: false } });
  const retried = await loadEarlierHistory();
  console.log(JSON.stringify({ gone, afterGone, failed, afterFailure, retried, rows: rowIds() }));
})();
""")
    out = _run_node(script)

    assert out["gone"] is False
    # What is on screen is out of date as a whole: drawn again from the runtime, without a toast.
    assert out["afterGone"]["reloads"] == [["agent-1", "s 1", {"render": True, "force": True}]]
    assert out["afterGone"]["toasts"] == []
    assert out["afterGone"]["loading"] is False
    assert out["failed"] is False
    assert out["afterFailure"]["toasts"] == ["Could not load earlier messages: upstream connect error"]
    assert out["afterFailure"]["loading"] is False
    assert out["afterFailure"]["released"] == 2
    assert out["afterFailure"]["rows"] == ["(earlier)", "u-2", "a-2"]
    assert out["retried"] is True
    assert out["rows"] == ["u-1", "u-2", "a-2"]


def test_the_cost_of_the_turns_above_counts_only_for_the_assistant_on_screen():
    script = _script("""
setEarlierHistory({ has_more: true, before: "u-2", earlier_credits: 7 });
const mine = earlierHistoryCredits();
state.selectedAgentId = "agent-2";
const another = earlierHistoryCredits();
console.log(JSON.stringify({ mine, another }));
""")
    assert _run_node(script) == {"mine": 7, "another": None}
    # The Context panel's total is the turns on screen plus the ones above them.
    assert "const earlierCredits = (typeof earlierHistoryCredits === \"function\") ? earlierHistoryCredits() : null;" in CHAT_JS
    assert "(visibleCredits == null && earlierCredits == null) ? null : (visibleCredits || 0) + (earlierCredits || 0)" in CHAT_JS


def test_history_can_be_drawn_into_a_holder_without_touching_the_list():
    history = _extract_js_function(CHAT_JS, "renderChatHistory")
    assert "function renderChatHistory(messages, metadata = {}, { page = null, into = null } = {})" in history
    assert "const target = into || dom.messageList;" in history
    # Rows go to the target; only the whole-list path clears, scrolls and announces.
    assert "dom.messageList.appendChild(" not in history
    separate_ends = history.index("if (into) return;")
    for whole_list_only in (
        "renderMarkdown(dom.messageList);",
        "scrollToBottom({ force: true });",
        'if (typeof setEarlierHistory === "function") setEarlierHistory(page);',
        'new CustomEvent("portal:history-rendered"',
    ):
        assert history.index(whole_list_only) > separate_ends, whole_list_only
    assert history.index('dom.messageList.innerHTML = "";') < separate_ends
    # The pause notice with its Continue button belongs to the last turn of the conversation, never to an earlier page.
    assert "const lastAssistantEntry = into\n    ? null" in history


def test_every_reader_of_the_session_asks_for_the_transcript_view():
    load = _extract_js_function(CHAT_JS, "loadSessionForAgent")
    assert "sessionTranscriptPath(normalized)" in load
    assert "{ page: data?.page || null }" in load
    # A new conversation starts with nothing above it.
    begin = _extract_js_function(CHAT_JS, "beginTranscript")
    assert 'transcript.earlier = { before: "", credits: null, loading: false };' in begin
    # Asking which user message was last needs the last turn, not the session.
    assert CHAT_JS.count("sessionTranscriptPath(sessionId, { limit: 1 })") == 2
    # An edit answers with the page that is left, and says whether more lies above it.
    assert "`?view=transcript&limit=${TRANSCRIPT_PAGE_MESSAGES}`" in CHAT_JS
    assert "renderChatHistory(result.messages, {}, { page: result.page || null });" in CHAT_JS
    assert "renderChatHistory(messages, data.metadata || {}, { page: data.page || null });" in CHAT_JS
    # No reader is left that fetches the whole session.
    whole = re.findall(r"agentApiFor\([^)]*`/api/sessions/\$\{encodeURIComponent\(\w+\)\}`\)", CHAT_JS)
    assert whole == [], whole


def test_the_offer_row_has_a_fixed_height():
    # The row comes and goes; the button in it keeps one size while it is busy.
    assert ".portal-history-earlier {" in CSS
    assert ".portal-history-earlier-btn {" in CSS
    block = CSS[CSS.index(".portal-history-earlier {"):]
    assert "min-height: 32px;" in block[: block.index("}")]
