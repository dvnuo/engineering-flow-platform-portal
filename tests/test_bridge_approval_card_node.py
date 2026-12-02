"""Node harness: the card that asks the member before the bridge goes on.

A command that needs the member's say (a command line no rule allows, a click
with consequences, a file about to be replaced) waits on the local bridge.
``connectors/local_bridge.js`` draws the bridge's question under the chat as
plain text, with one button per answer the bridge offers, and sends the click
to the bridge's approvals route. These tests drive that card against a small
fake DOM: what the bridge wrote is never parsed as markup, the clicked button
shows that it is working while the others wait, a click that fails says so
and can be tried again, and a card belongs to the chat it was asked in.
"""

import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from tests._js_extract_helpers import I18N_STUB, _extract_js_function


BRIDGE_SRC = Path("app/static/js/connectors/local_bridge.js")

CARD_FUNCTIONS = [
    "asObject",
    "busy",
    "client",
    "approvalRowId",
    "textNode",
    "buildApprovalCard",
    "approvalVisibleHere",
    "mountApproval",
    "revealApproval",
    "showApproval",
    "retireApproval",
    "remountApprovals",
    "onApprovalClick",
]


def _node_bin() -> str:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node is not installed; skipping bridge approval card test")
    return node_bin


# Elements keep children, attributes, a dataset and a class list, and can be
# found by id, by tag, or by the two data attributes the card uses. Setting
# innerHTML throws: the card must never be built from markup.
HARNESS = r"""
const assert = require("node:assert/strict");
const APPROVAL_ROW_PREFIX = "portal-bridge-approval-";
class El {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.children = [];
    this.parent = null;
    this.attrs = {};
    this.dataset = {};
    this.className = "";
    this.id = "";
    this.disabled = false;
    this.text = "";
    const self = this;
    this.classList = {
      list: () => self.className.split(/\s+/).filter(Boolean),
      contains: (name) => self.classList.list().includes(name),
      add: (name) => { if (!self.classList.contains(name)) self.className = [...self.classList.list(), name].join(" "); },
      remove: (name) => { self.className = self.classList.list().filter((item) => item !== name).join(" "); },
    };
  }
  set innerHTML(_value) { throw new Error("the card was built from markup"); }
  set textContent(value) { this.children = []; this.text = String(value); }
  get textContent() { return this.text + this.children.map((child) => child.textContent).join(""); }
  append(...nodes) { nodes.forEach((node) => { node.parent = this; this.children.push(node); }); }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((child) => child !== this); this.parent = null; }
  all() { return this.children.filter((child) => child instanceof El).flatMap((child) => [child, ...child.all()]); }
  matches(selector) {
    if (selector === "button") return this.tagName === "BUTTON";
    if (selector === "[data-interactive-msg]") return this.dataset.interactiveMsg !== undefined;
    if (selector === "[data-bridge-approval]") return this.dataset.bridgeApproval !== undefined;
    throw new Error("unexpected selector " + selector);
  }
  querySelector(selector) { return this.all().find((node) => node.matches(selector)) || null; }
  querySelectorAll(selector) { return this.all().filter((node) => node.matches(selector)); }
  closest(selector) { for (let node = this; node; node = node.parent) if (node.matches(selector)) return node; return null; }
}
const messageList = new El("div");
messageList.id = "message-list";
const scroll = new El("div");
scroll.id = "message-scroll";
scroll.scrollHeight = 900;
globalThis.document = {
  createElement: (tag) => new El(tag),
  createTextNode: (text) => ({ textContent: String(text), parent: null }),
  getElementById: (id) => [messageList, scroll, ...messageList.all()].find((node) => node.id === id) || null,
};
const toasts = [];
const busied = [];
let restored = 0;
globalThis.window = {
  showToast: (text) => toasts.push(text),
  portalBusyButton: (button, label) => { busied.push([button.textContent, label]); button.disabled = true; return () => { restored += 1; button.disabled = false; }; },
};
const state = { approvals: new Map() };
let openAgent = "agent-A";
let openSession = "chat-1";
function currentAgentId() { return openAgent; }
function currentSessionId() { return openSession; }
// The bridge's answer to a click is scripted; every click sent is recorded.
const resolved = [];
let resolveAnswer = { ok: true };
let release = null;
window.efpBridge = {
  resolveApproval: (id, decision, remember) => {
    resolved.push([id, decision, remember]);
    return new Promise((resolve) => { release = () => resolve(resolveAnswer); });
  },
};
function rowOf(id) { return document.getElementById(APPROVAL_ROW_PREFIX + id); }
function buttonsOf(id) { return rowOf(id).querySelectorAll("button"); }
function labelsOf(id) { return buttonsOf(id).map((button) => button.textContent); }
function shown(id, extra = {}) {
  return {
    approval: { id, capability: "terminal", title: "Run a command on this computer", detail: "git push origin main", reasons: ["No rule allows: git push"], remember: ["once", "chat", "always"], rule: "git push", ...extra },
    job: { id: "j_" + id, state: "waiting_approval" },
    context: { agent_id: "agent-A", session_id: "chat-1", label: "Release" },
  };
}
"""


def _extract_const_block(src: str, opening: str) -> str:
    start = src.index(opening)
    end = src.index("\n  };\n", start) + len("\n  };\n")
    return src[start:end]


def _run(tmp_path, body: str) -> None:
    src = BRIDGE_SRC.read_text(encoding="utf-8")
    script = (
        I18N_STUB
        + HARNESS
        + _extract_const_block(src, "  const APPROVAL_BUTTONS = {")
        + "\n".join(_extract_js_function(src, name) for name in CARD_FUNCTIONS)
        + textwrap.dedent(body)
    )
    path = tmp_path / "bridge_approval_card_test.js"
    path.write_text(script, encoding="utf-8")
    result = subprocess.run([_node_bin(), str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ok" in result.stdout


def test_the_card_shows_the_bridges_words_as_text_and_one_button_per_answer(tmp_path):
    _run(tmp_path, r"""
        (async () => {
          // Whatever the bridge (or, through a command line, the assistant)
          // wrote is text. Markup in it stays markup on the screen.
          const hostile = '<img src=x onerror="alert(1)">';
          showApproval(shown("a_1", { title: `Run ${hostile}`, detail: `echo ${hostile} && rm -rf ~`, reasons: [`No rule allows: ${hostile}`, "", 7], rule: `echo ${hostile}` }));
          const row = rowOf("a_1");
          assert.ok(row, "the card is under the chat");
          assert.equal(row.parent, messageList);
          assert.equal(row.dataset.bridgeApproval, "a_1");
          assert.equal(row.all().filter((node) => node.tagName === "IMG").length, 0);
          const texts = row.all().map((node) => node.textContent);
          assert.ok(texts.includes(`Run ${hostile}`));
          assert.ok(texts.includes(`echo ${hostile} && rm -rf ~`));
          assert.ok(texts.includes(`No rule allows: ${hostile}`));
          assert.ok(texts.includes(`echo ${hostile}`), "the rule Always allow would add is shown");
          assert.equal(row.all().filter((node) => node.tagName === "LI").length, 1, "only the reasons that are text");
          assert.equal(scroll.scrollTop, 900, "the card is brought into view");
          assert.equal(toasts.length, 0);

          // One button per answer the bridge offers, the least far-reaching
          // last where a card's primary button sits; Deny is always there.
          assert.deepEqual(labelsOf("a_1"), ["Deny", "Always allow", "Allow in this chat", "Allow once"]);
          const allowOnce = buttonsOf("a_1")[3];
          assert.ok(allowOnce.classList.contains("is-primary"));
          assert.equal(allowOnce.dataset.bridgeApprovalDecision, "allow");
          assert.equal(allowOnce.dataset.bridgeApprovalRemember, "once");
          assert.equal(buttonsOf("a_1")[0].dataset.bridgeApprovalDecision, "deny");
          assert.ok(buttonsOf("a_1").every((button) => button.type === "button"), "no button submits the chat form around it");
          // The message line is there from the start, so a message moves nothing.
          const message = row.querySelector("[data-interactive-msg]");
          assert.ok(message);
          assert.equal(message.textContent, "");

          // A risky click offers no rule: once or for the chat, nothing more.
          showApproval(shown("a_2", { capability: "browser", title: "Click Submit on jira.example.test", detail: "Submit", remember: ["once", "chat"], rule: "" }));
          assert.deepEqual(labelsOf("a_2"), ["Deny", "Allow in this chat", "Allow once"]);
          assert.equal(rowOf("a_2").all().some((node) => node.tagName === "CODE"), false);
          // An answer the page does not know is not offered; with none left
          // the card still lets the member allow it once.
          showApproval(shown("a_3", { remember: ["forever"] }));
          assert.deepEqual(labelsOf("a_3"), ["Deny", "Allow once"]);

          // Seen again (a reload attached to the same job), the card is not
          // drawn twice.
          showApproval(shown("a_1"));
          assert.equal(messageList.all().filter((node) => node.dataset.bridgeApproval === "a_1").length, 1);

          // The job moved on: its card goes, the others stay.
          retireApproval("a_2");
          assert.equal(rowOf("a_2"), null);
          assert.ok(rowOf("a_1") && rowOf("a_3"));
          assert.deepEqual([...state.approvals.keys()], ["a_1", "a_3"]);
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """)


def test_a_click_goes_to_the_bridge_and_the_card_waits_without_moving(tmp_path):
    _run(tmp_path, r"""
        (async () => {
          showApproval(shown("a_1"));
          const [deny, always, chat, once] = buttonsOf("a_1");
          const row = rowOf("a_1");
          const message = row.querySelector("[data-interactive-msg]");

          // The clicked button turns (it keeps its size: dialogs.js) and the
          // others wait; a second click while it is on its way does nothing.
          let clicking = onApprovalClick(chat);
          assert.deepEqual(resolved, [["a_1", "allow", "chat"]]);
          assert.deepEqual(busied, [["Allow in this chat", "Sending\u2026"]]);
          assert.equal(row.dataset.busy, "1");
          assert.ok([deny, always, once].every((button) => button.disabled));
          await onApprovalClick(once);
          assert.equal(resolved.length, 1);

          // The answer did not reach the bridge: the card says so in the line
          // it kept free, and every button can be pressed again.
          resolveAnswer = { ok: false, error: { code: "bridge_unreachable", message: "Could not reach the local bridge." } };
          release();
          await clicking;
          assert.equal(restored, 1);
          assert.ok(rowOf("a_1"), "the card stays");
          assert.equal(message.textContent, "The answer did not reach the local bridge: Could not reach the local bridge.");
          assert.ok(message.classList.contains("is-error"));
          assert.ok([deny, always, chat, once].every((button) => !button.disabled));
          assert.equal(row.dataset.busy, "");

          // Tried again, with another answer: the message clears while it is
          // on its way, and the card goes once the bridge has it.
          resolveAnswer = { ok: true, job: { id: "j_a_1", state: "running" } };
          clicking = onApprovalClick(always);
          assert.equal(message.textContent, "");
          assert.equal(message.classList.contains("is-error"), false);
          release();
          await clicking;
          assert.deepEqual(resolved[1], ["a_1", "allow", "always"]);
          assert.equal(rowOf("a_1"), null);
          assert.equal(state.approvals.size, 0);

          // Deny is an answer like the others.
          showApproval(shown("a_2"));
          clicking = onApprovalClick(buttonsOf("a_2")[0]);
          release();
          await clicking;
          assert.deepEqual(resolved[2], ["a_2", "deny", "once"]);
          assert.equal(rowOf("a_2"), null);

          // The bridge answered it already (five minutes passed, or another
          // tab did): the card goes without a complaint.
          showApproval(shown("a_3"));
          resolveAnswer = { ok: false, error: { code: "not_found", message: "No such confirmation." } };
          clicking = onApprovalClick(buttonsOf("a_3")[3]);
          release();
          await clicking;
          assert.equal(rowOf("a_3"), null);
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """)


def test_a_card_belongs_to_the_chat_it_was_asked_in(tmp_path):
    _run(tmp_path, r"""
        (async () => {
          // A confirmation for another chat is not drawn under this one; the
          // member is told it waits there.
          const other = shown("a_9");
          other.context = { agent_id: "agent-A", session_id: "chat-2", label: "Another chat" };
          showApproval(other);
          assert.equal(rowOf("a_9"), null);
          assert.deepEqual(toasts, ["The local bridge is waiting for your confirmation in another chat."]);
          assert.ok(state.approvals.has("a_9"), "it is kept for when that chat is opened");

          showApproval(shown("a_1"));
          assert.ok(rowOf("a_1"));

          // The member opens the other chat: the transcript is drawn again,
          // this chat's card leaves and the other chat's comes.
          openSession = "chat-2";
          messageList.children = [];
          remountApprovals();
          assert.ok(rowOf("a_9"));
          assert.equal(rowOf("a_1"), null);

          // Back again, or after a reload of the transcript: the same.
          openSession = "chat-1";
          remountApprovals();
          assert.ok(rowOf("a_1"));
          assert.equal(rowOf("a_9"), null);

          // Another assistant's chat shows neither.
          openAgent = "agent-B";
          remountApprovals();
          assert.equal(rowOf("a_1"), null);
          assert.equal(rowOf("a_9"), null);
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """)


def test_the_card_is_built_without_markup_and_wired_to_the_approvals_route_only():
    src = BRIDGE_SRC.read_text(encoding="utf-8")
    card = _extract_js_function(src, "buildApprovalCard")
    assert "innerHTML" not in card and "insertAdjacentHTML" not in card
    # The page answers a confirmation through the client's own call; nothing
    # the dispatcher forwards for an assistant can name that route.
    click = _extract_js_function(src, "onApprovalClick")
    assert "client().resolveApproval(id, decision, remember)" in click
    assert 'const FORWARDED_PREFIXES = ["browser.", "files.", "terminal."];' in src
    assert 'const FORWARDED_JOB_COMMANDS = ["job.wait", "job.stop", "job.list"];' in src
    assert "client().setApprovalHandler({ show: showApproval, retire: retireApproval });" in src
    # The card comes back with the transcript, in the chat it belongs to.
    history = src[src.index('document.addEventListener("portal:history-rendered"'):]
    assert "remountApprovals();" in history[: history.index("document.addEventListener(", 10)]
    css = Path("app/static/css/app.css").read_text(encoding="utf-8")
    rule = css[css.index(".portal-bridge-approval-msg {"):]
    rule = rule[: rule.index("}")]
    assert "min-height:" in rule and "line-height:" in rule
