"""Node harness: the composer's Local bridge pill and the browser window an
assistant drives.

Finding the bridge, pairing with it and following a command are the bridge
client's (tests/test_bridge_client_node.py). What is the chat page's own is
tested here against a stubbed client: how long the pill waits between looks
while the bridge is offline, which bridge session an assistant's browser
commands run in once the member gave it an own window, how the page gets a
bridge that is missing or not paired into shape, what a chat post says about
the member's computer, and the panel behind the pill's arrow against a small
fake DOM.
"""

import shutil
import subprocess
import tempfile
import textwrap
from pathlib import Path

import pytest

from tests._js_extract_helpers import _extract_js_function


BRIDGE_SRC = Path("app/static/js/connectors/local_bridge.js")

BRIDGE_FUNCTIONS = [
    "asObject",
    "client",
    "bridgeView",
    "probeLocalBridge",
    "assistantCapabilities",
    "sessionAliveFor",
    "mobileState",
    "runLocalBridge",
    "scheduleOfflineRecheck",
    "resetOfflineBackoff",
    "windowKey",
    "windowChoice",
    "setWindowChoice",
    "bridgeSessionName",
    "localBridgeStartUrl",
    "windowStartUrl",
    "launchOptions",
    "ensureBrowserSession",
    "computerHint",
    "chatRequestConnectors",
    "capabilityStatus",
    "renderCapabilityLines",
    "renderSettingsLinks",
    "renderToggle",
]


def _node_bin() -> str:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node is not installed; skipping local bridge pill test")
    return node_bin


def _run(script: str) -> None:
    # A file, not node -e: the bundle is close to Windows' command-line limit.
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "local_bridge_pill_test.js"
        path.write_text(script, encoding="utf-8")
        result = subprocess.run([_node_bin(), str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
    assert result.returncode == 0, result.stderr or result.stdout
    assert "ok" in result.stdout


# The constants and collaborators the extracted functions expect. The bridge
# client is a stub whose state the tests set: `bridge.state` is what the last
# probe saw, `bridge.capabilities` what is switched on on the member's
# computer; every launch, wait and command is recorded instead of performed.
HARNESS = r"""
const assert = require("node:assert/strict");
const PROTOCOL_VERSION = 2;
const DEFAULT_PORT = 8765;
const ASSISTANT_CAPABILITIES = ["browser", "files", "terminal"];
const OFFLINE_RECHECK_MS = 15000;
const OFFLINE_RECHECK_MAX_MS = 120000;
const DEFAULT_SESSION = "default";
const LOCAL_BRIDGE_TYPE = "local_bridge";
const WINDOW_KEY_PREFIX = "efp.connectors.local_bridge.window:";
const WINDOW_SHARED = "shared";
const WINDOW_OWN = "own";
let offlineRecheck = null;
let offlineRecheckDelay = OFFLINE_RECHECK_MS;
let offlineRecheckPending = false;
const store = {};
globalThis.localStorage = {
  getItem: (key) => (key in store ? store[key] : null),
  setItem: (key, value) => { store[key] = String(value); },
  removeItem: (key) => { delete store[key]; },
};
// Timers are recorded, never run: `timers` holds each wait scheduled,
// `cleared` each id cleared.
const timers = [];
const cleared = [];
globalThis.window = {
  setTimeout: (fn, ms) => { timers.push(ms); return timers.length; },
  clearTimeout: (id) => { if (id) cleared.push(id); },
  location: { pathname: "/app" },
};
globalThis.document = { visibilityState: "visible" };
// Waits inside the page (the settle after a window opens) pass at once.
globalThis.setTimeout = (fn) => { fn(); return 0; };
const state = { featureEnabled: true };
const config = { preferred_port: 8765, auto_enable_in_new_chats: true };
function localBridgeConfig() { return config; }
let connectorEnabled = true;
function localBridgeEnabled() { return connectorEnabled; }
let pillOn = true;
function toggleOn() { return pillOn; }
function isChromium() { return true; }
function clientId() { return "tab-1"; }
function currentAgentId() { return "A"; }
async function loadConnectors() { return []; }
let startUrlSetting = "";
function connectorEntry() { return { settings: { start_url: startUrlSetting } }; }
function portalOrigin() { return "https://portal.example.test"; }
const bridge = {
  state: "ready",
  port: 8765,
  os: "windows",
  settingsUrl: "http://127.0.0.1:8765/settings",
  capabilities: {
    browser: { enabled: true, sessions: { default: { alive: true, tabCount: 2 } } },
    files: { enabled: false, folders: [] },
    terminal: { enabled: false, shell: "powershell", home: "C:\\Users\\me" },
    mobile: { enabled: true, available: true },
  },
  // What the link does when the page opens it: the next state.
  afterLaunch: "ready",
};
const clientCalls = [];
let runResult = { ok: true, result: {} };
window.efpBridge = {
  setPreferredPort: (port) => { clientCalls.push(["preferred", port]); },
  view: () => ({ state: bridge.state, alive: bridge.state !== "not_running", ready: bridge.state === "ready", port: bridge.state === "not_running" ? 0 : bridge.port, os: bridge.os, settingsUrl: bridge.settingsUrl, version: "0.2.0" }),
  probe: async (options) => { clientCalls.push(["probe", options || {}]); return window.efpBridge.view(); },
  capability: (name) => bridge.capabilities[name] || null,
  capabilityOn: (name) => bridge.state === "ready" && Boolean(bridge.capabilities[name] && bridge.capabilities[name].enabled),
  sessionAliveFor: (name) => bridge.state === "ready" && Boolean((bridge.capabilities.browser.sessions[name] || {}).alive),
  browserSessions: () => bridge.capabilities.browser.sessions,
  launch: (options) => { clientCalls.push(["launch", options]); },
  waitFor: async (options) => { clientCalls.push(["waitFor", options]); bridge.state = bridge.afterLaunch; return window.efpBridge.view(); },
  run: async (command, params, options) => {
    clientCalls.push(["run", command, params, options]);
    if (runResult.ok && command === "browser.session.ensure") bridge.capabilities.browser.sessions[options.session] = { alive: true, tabCount: 1 };
    return runResult;
  },
};
function made(kind) { return clientCalls.filter((call) => call[0] === kind); }
"""


def _script(body: str) -> str:
    src = BRIDGE_SRC.read_text(encoding="utf-8")
    return HARNESS + "\n".join(_extract_js_function(src, name) for name in BRIDGE_FUNCTIONS) + textwrap.dedent(body)


def test_offline_looks_back_off_and_start_over_when_the_member_acts():
    _run(_script(r"""
        (async () => {
          // 15 s, 30 s, 60 s, then 120 s at most, one look at a time: a
          // redraw while a look is pending schedules nothing more, and
          // anything the member does cancels the pending look and starts
          // over at 15 s.
          assert.equal(scheduleOfflineRecheck(), 15000);
          assert.equal(scheduleOfflineRecheck(), 0, "a pending look is kept as it is");
          assert.equal(timers.length, 1);
          const delays = [15000];
          for (const expected of [30000, 60000, 120000, 120000]) {
            offlineRecheck = null; // the pending look fired
            delays.push(scheduleOfflineRecheck());
          }
          assert.deepEqual(delays, [15000, 30000, 60000, 120000, 120000]);
          assert.deepEqual(timers, delays);
          const pendingId = offlineRecheck;
          resetOfflineBackoff();
          assert.equal(offlineRecheck, null);
          assert.ok(cleared.includes(pendingId), "the pending look is cancelled by a reset");
          assert.equal(scheduleOfflineRecheck(), 15000);

          // Every look goes to the client, with the member's port ahead of the range.
          config.preferred_port = 8768;
          await probeLocalBridge({ force: true });
          assert.deepEqual(made("preferred").pop(), ["preferred", 8768]);
          assert.deepEqual(made("probe").pop(), ["probe", { force: true }]);
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """))


def test_an_assistant_drives_the_shared_window_unless_given_its_own():
    _run(_script(r"""
        (async () => {
          assert.equal(windowChoice("A"), "shared");
          assert.equal(bridgeSessionName("A"), "default");
          assert.equal(bridgeSessionName(""), "default");
          setWindowChoice("A", "own");
          assert.equal(windowChoice("A"), "own");
          assert.equal(bridgeSessionName("A"), "agent-A");
          // Session names allow letters, digits, dot, underscore, and hyphen.
          setWindowChoice("b c/d", "own");
          assert.equal(bridgeSessionName("b c/d"), "agent-b-c-d");
          setWindowChoice("A", "shared");
          assert.equal(windowChoice("A"), "shared");
          assert.equal(store[WINDOW_KEY_PREFIX + "A"], undefined);

          // The start link names the member's port and the configured first
          // tab, and asks the bridge for no shared window when the page opens
          // an own one itself right after.
          assert.deepEqual(launchOptions(0), { port: 8765, startUrl: "", noBrowser: false });
          assert.deepEqual(launchOptions(8770, { noBrowser: true }), { port: 8770, startUrl: "", noBrowser: true });
          // An own window opens on the Portal page of its assistant, unless
          // the administrator configured a start page.
          assert.equal(windowStartUrl("A", false), "");
          assert.equal(windowStartUrl("A", true), "https://portal.example.test/app#/assistants/A");
          startUrlSetting = "/welcome";
          assert.equal(windowStartUrl("A", true), "https://portal.example.test/welcome");
          assert.equal(launchOptions(0).startUrl, "https://portal.example.test/welcome");
          startUrlSetting = "";
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """))


def test_the_page_starts_or_connects_the_bridge_then_opens_the_assistants_window():
    _run(_script(r"""
        (async () => {
          // Ready, the shared window open: nothing to launch, nothing to run.
          let view = await ensureBrowserSession({ agentId: "A" });
          assert.equal(view.session, "default");
          assert.equal(view.sessionAlive, true);
          assert.equal(made("launch").length + made("run").length, 0);

          // An own window that is not open yet is asked for in the
          // assistant's session, on the Portal page of that assistant.
          setWindowChoice("A", "own");
          view = await ensureBrowserSession({ agentId: "A" });
          assert.equal(view.session, "agent-A");
          assert.equal(view.sessionAlive, true);
          const ensure = made("run").pop();
          assert.equal(ensure[1], "browser.session.ensure");
          assert.deepEqual(ensure[2], { url: "https://portal.example.test/app#/assistants/A" });
          assert.deepEqual(ensure[3], { timeoutSeconds: 60, session: "agent-A" });
          assert.equal(made("launch").length, 0);

          // No bridge: the link starts one, without the shared window when
          // the assistant has its own, and the page waits for it on the
          // port the link named.
          clientCalls.length = 0;
          bridge.state = "not_running";
          bridge.capabilities.browser.sessions = {};
          view = await ensureBrowserSession({ agentId: "A", port: 8767 });
          assert.deepEqual(made("launch")[0][1], { port: 8767, startUrl: "", noBrowser: true });
          assert.equal(made("waitFor")[0][1].port, 8767);
          assert.equal(view.state, "ready");
          assert.equal(view.sessionAlive, true);

          // A bridge that runs without knowing this browser is connected the
          // same way, on the port it answered on.
          clientCalls.length = 0;
          setWindowChoice("A", "shared");
          bridge.state = "not_paired";
          bridge.port = 8766;
          view = await ensureBrowserSession({ agentId: "A" });
          assert.deepEqual(made("launch")[0][1], { port: 8766, startUrl: "", noBrowser: false });
          assert.equal(view.state, "ready");

          // The link did not help (blocked, or refused): the error says which
          // of the two it is, and no command is tried.
          clientCalls.length = 0;
          bridge.state = "not_paired";
          bridge.afterLaunch = "not_paired";
          view = await ensureBrowserSession({ agentId: "A" });
          assert.equal(view.error.code, "bridge_not_paired");
          bridge.state = "not_running";
          bridge.afterLaunch = "not_running";
          view = await ensureBrowserSession({ agentId: "A" });
          assert.equal(view.error.code, "bridge_unreachable");
          assert.equal(made("run").length, 0);

          // A bridge too old for this page is not started again: it has to
          // be replaced.
          clientCalls.length = 0;
          bridge.state = "outdated";
          view = await ensureBrowserSession({ agentId: "A" });
          assert.equal(view.error.code, "bridge_outdated");
          assert.equal(made("launch").length, 0);

          // The browser is the member's to switch on: a bridge without it
          // has no window to open, and that is not an error.
          clientCalls.length = 0;
          bridge.state = "ready";
          bridge.afterLaunch = "ready";
          bridge.capabilities.browser.enabled = false;
          view = await ensureBrowserSession({ agentId: "A" });
          assert.equal(view.browserOff, true);
          assert.equal(view.error, undefined);
          assert.equal(made("run").length, 0);

          // A window that could not be opened keeps the bridge's own error.
          bridge.capabilities.browser.enabled = true;
          bridge.capabilities.browser.sessions = {};
          runResult = { ok: false, error: { code: "browser_not_found", message: "No Chrome." } };
          view = await ensureBrowserSession({ agentId: "A" });
          assert.equal(view.error.code, "browser_not_found");
          assert.equal(view.sessionAlive, false);
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """))


def test_a_chat_post_names_what_is_switched_on_on_the_members_computer():
    _run(_script(r"""
        (async () => {
          // Only the browser is on: the hint names it, and the system.
          assert.deepEqual(chatRequestConnectors("A"), {
            local_bridge: { client_id: "tab-1", protocol_version: 2, capabilities: ["browser"], computer: { os: "windows" } },
          });

          // Files and the terminal switched on on the member's computer: the
          // folders they authorised, the shell and the home directory travel
          // with the hint. Mobile recording never does: it is the Mobile
          // testing panel's, not an assistant's.
          bridge.capabilities.files = { enabled: true, folders: [{ path: "C:\\Users\\me\\Documents\\efp", access: "write" }, { path: "D:\\specs", access: "read" }, { access: "read" }, "junk", { path: "E:\\odd", access: "admin" }] };
          bridge.capabilities.terminal.enabled = true;
          const hint = chatRequestConnectors("A").local_bridge;
          assert.deepEqual(hint.capabilities, ["browser", "files", "terminal"]);
          assert.deepEqual(hint.computer, {
            os: "windows",
            shell: "powershell",
            home: "C:\\Users\\me",
            folders: [{ path: "C:\\Users\\me\\Documents\\efp", access: "write" }, { path: "D:\\specs", access: "read" }, { path: "E:\\odd", access: "read" }],
          });
          assert.equal(hint.capabilities.includes("mobile"), false);

          // The browser switched off there: the chat still gets the rest.
          bridge.capabilities.browser.enabled = false;
          assert.deepEqual(chatRequestConnectors("A").local_bridge.capabilities, ["files", "terminal"]);

          // Nothing an assistant could use is on: no connector for this chat.
          bridge.capabilities.files.enabled = false;
          bridge.capabilities.terminal.enabled = false;
          assert.equal(chatRequestConnectors("A"), null);
          bridge.capabilities.browser.enabled = true;

          // No connector either while the page cannot drive the bridge, the
          // pill is off, or the member has not enabled the connector.
          for (const blocked of ["not_running", "outdated", "not_paired"]) {
            bridge.state = blocked;
            assert.equal(chatRequestConnectors("A"), null, blocked);
          }
          bridge.state = "ready";
          pillOn = false;
          assert.equal(chatRequestConnectors("A"), null);
          pillOn = true;
          connectorEnabled = false;
          assert.equal(chatRequestConnectors("A"), null);
          connectorEnabled = true;
          assert.equal(chatRequestConnectors("A").local_bridge.protocol_version, 2);

          // Mobile recording, for the Connectors panel: on with mobile-auto
          // next to the bridge, on without it, or switched off there.
          assert.equal(mobileState(window.efpBridge.view()), "ready");
          bridge.capabilities.mobile.available = false;
          assert.equal(mobileState(window.efpBridge.view()), "no_mobile_auto");
          bridge.capabilities.mobile.enabled = false;
          assert.equal(mobileState(window.efpBridge.view()), "off");
          bridge.state = "not_paired";
          assert.equal(mobileState(window.efpBridge.view()), "");
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """))


def test_the_pill_says_what_a_click_does_in_each_state_of_the_bridge():
    _run(_script(r"""
        const CAPABILITY_LABELS = { browser: "Browser", files: "Files", terminal: "Terminal", mobile: "Mobile recording" };
        const applied = [];
        function toggleElements() { return {}; }
        function applyToggleView(view) { applied.push(view); }
        function renderWindowPopover() {}
        (async () => {
          const last = () => applied[applied.length - 1];
          // On for the chat, the bridge ready: the pill is a switch, and its
          // title names what the assistant can use on this computer.
          bridge.capabilities.terminal.enabled = true;
          await renderToggle();
          assert.equal(last().mode, "on");
          assert.equal(last().label, "Local bridge");
          assert.equal(Boolean(last().empty), false);
          assert.equal(last().title, "The assistant can use your computer in this chat: Browser, Terminal. Click to switch off.");

          // Ready, but nothing an assistant could use is switched on there:
          // still a switch, shown muted, and the title says where to look.
          bridge.capabilities.browser.enabled = false;
          bridge.capabilities.terminal.enabled = false;
          await renderToggle();
          assert.equal(last().mode, "on");
          assert.equal(last().empty, true);
          assert.match(last().title, /Nothing is switched on in the bridge settings/);
          bridge.capabilities.browser.enabled = true;

          // No bridge: a click starts it, and the page looks again by itself.
          bridge.state = "not_running";
          await renderToggle();
          assert.equal(last().mode, "offline");
          assert.equal(last().label, "Start local bridge");
          assert.deepEqual(timers, [15000]);

          // A bridge too old for this page: a click leads to the download.
          bridge.state = "outdated";
          await renderToggle();
          assert.equal(last().mode, "outdated");
          assert.equal(last().label, "Update local bridge");

          // A bridge that does not know this browser: a click connects it.
          bridge.state = "not_paired";
          await renderToggle();
          assert.equal(last().mode, "connect");
          assert.equal(last().label, "Connect local bridge");
          assert.equal(timers.length, 1, "one look pending, however often the pill is drawn");

          // The bridge answers again: the pending look is dropped.
          bridge.state = "ready";
          await renderToggle();
          assert.equal(last().mode, "on");
          assert.equal(offlineRecheck, null);

          // Which window the assistant drives travels with every state that
          // has a bridge to talk about.
          setWindowChoice("A", "own");
          await renderToggle();
          assert.equal(last().own, true);

          // Off for this chat: a plain pill with its name; no probe is needed.
          pillOn = false;
          const probes = made("probe").length;
          await renderToggle();
          assert.equal(last().mode, "off");
          assert.equal(last().label, "Local bridge");
          assert.equal(last().own, true);
          assert.equal(made("probe").length, probes);

          // The connector is not enabled in the Portal: a click sets it up.
          connectorEnabled = false;
          await renderToggle();
          assert.equal(last().mode, "setup");
          assert.equal(last().label, "Set up local bridge");

          // Without the feature the pill is not shown at all.
          state.featureEnabled = false;
          await renderToggle();
          assert.equal(last().mode, "hidden");
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """))


def test_the_panel_lists_what_is_on_and_links_to_the_bridges_own_settings():
    _run(_script(r"""
        (async () => {
          const view = () => window.efpBridge.view();
          bridge.capabilities.files = { enabled: true, folders: [{ path: "a", access: "read" }, { path: "b", access: "write" }] };
          bridge.capabilities.terminal = { enabled: true, shell: "zsh" };
          assert.deepEqual(capabilityStatus("browser", view()), { text: "On", tone: "ok" });
          assert.deepEqual(capabilityStatus("files", view()), { text: "On, 2 folders", tone: "ok" });
          assert.deepEqual(capabilityStatus("terminal", view()), { text: "On, zsh", tone: "ok" });
          bridge.capabilities.files = { enabled: true, folders: [{ path: "a", access: "read" }] };
          assert.equal(capabilityStatus("files", view()).text, "On, 1 folder");
          bridge.capabilities.terminal.enabled = false;
          assert.deepEqual(capabilityStatus("terminal", view()), { text: "Off", tone: "" });
          // A bridge the page cannot drive says nothing about what is on.
          bridge.state = "not_paired";
          assert.deepEqual(capabilityStatus("browser", view()), { text: "\u2013", tone: "" });
          bridge.state = "ready";

          // One line per capability, each filled in place.
          const lines = ["browser", "files", "terminal"].map((name) => ({ dataset: { bridgeCapabilityState: name }, textContent: "" }));
          const attrs = {};
          const classes = new Set();
          const link = {
            setAttribute: (name, value) => { attrs[name] = value; },
            removeAttribute: (name) => { delete attrs[name]; },
            classList: { toggle: (name, on) => { if (on) classes.add(name); else classes.delete(name); } },
          };
          const root = { querySelectorAll: (selector) => (selector === "[data-bridge-capability-state]" ? lines : selector === "[data-bridge-settings-link]" ? [link] : []) };
          renderCapabilityLines(root, view());
          assert.deepEqual(lines.map((line) => `${line.dataset.bridgeCapabilityState}=${line.textContent}:${line.dataset.tone}`), ["browser=On:ok", "files=On, 1 folder:ok", "terminal=Off:"]);

          // The settings are the bridge's own page, on the member's
          // computer; with no bridge to open it on the link leads nowhere.
          renderSettingsLinks(root, view());
          assert.equal(attrs.href, "http://127.0.0.1:8765/settings");
          assert.equal("aria-disabled" in attrs, false);
          assert.equal(classes.has("is-disabled"), false);
          bridge.state = "not_running";
          renderSettingsLinks(root, view());
          assert.equal("href" in attrs, false);
          assert.equal(attrs["aria-disabled"], "true");
          assert.equal(classes.has("is-disabled"), true);
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """))


PANEL_FUNCTIONS = [
    "toggleElements",
    "applyToggleView",
    "popoverAllowed",
    "windowPopoverOpen",
    "openWindowPopover",
    "closeWindowPopover",
    "toggleWindowPopover",
    "bindWindowPopover",
]


# A composer in miniature: the wrap holding the pill's two buttons and the
# panel with its radios, inside the chat form. Each node keeps classes,
# attributes, and listeners; an event fired on a node bubbles to its parents
# and then to the document, as in a browser.
PANEL_HARNESS = r"""
const assert = require("node:assert/strict");
const TOGGLE_ID = "composer-browser-toggle";
const TOGGLE_TEXT_ID = "composer-browser-toggle-text";
const WRAP_ID = "composer-browser-wrap";
const MENU_ID = "composer-browser-menu";
const POPOVER_ID = "composer-browser-popover";
const byId = {};
const documentListeners = {};
globalThis.t = (key) => key;
globalThis.document = {
  visibilityState: "visible",
  activeElement: null,
  getElementById: (id) => byId[id] || null,
  addEventListener: (type, fn) => { (documentListeners[type] = documentListeners[type] || []).push(fn); },
  handle: (type, event) => { (documentListeners[type] || []).forEach((fn) => fn(event)); },
};
function node(id, parent, { radio = "" } = {}) {
  const listeners = {};
  const classes = new Set();
  const self = {
    id, parent, attrs: {}, dataset: {}, title: "", textContent: "", checked: false, value: radio,
    classList: {
      add: (name) => { classes.add(name); },
      remove: (name) => { classes.delete(name); },
      contains: (name) => classes.has(name),
      toggle: (name, force) => { const on = force === undefined ? !classes.has(name) : Boolean(force); if (on) classes.add(name); else classes.delete(name); return on; },
    },
    setAttribute: (name, value) => { self.attrs[name] = String(value); },
    getAttribute: (name) => (name in self.attrs ? self.attrs[name] : null),
    addEventListener: (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); },
    handle: (type, event) => { (listeners[type] || []).forEach((fn) => fn(event)); },
    contains: (other) => { for (let n = other; n; n = n.parent) if (n === self) return true; return false; },
    focus: () => { document.activeElement = self; },
    closest: (selector) => (radio && selector.startsWith('input[name="composer-browser-window"]') ? self : null),
    querySelector: () => null,
    querySelectorAll: () => [],
    fire: (type, props = {}) => {
      const event = { type, target: self, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...props };
      for (let n = self; n; n = n.parent) n.handle(type, event);
      document.handle(type, event);
      return event;
    },
  };
  byId[id] = self;
  return self;
}
const root = node("root", null);
const form = node("chat-form", root);
const elsewhere = node("elsewhere", root);
const wrap = node(WRAP_ID, form);
const button = node(TOGGLE_ID, wrap);
const text = node(TOGGLE_TEXT_ID, button);
// The pill's two icons: the globe for the shared window, a window for an own
// one; one of them is hidden at a time.
const iconShared = node("icon-shared", button);
iconShared.dataset.browserIcon = "shared";
const iconOwn = node("icon-own", button);
iconOwn.dataset.browserIcon = "own";
iconOwn.classList.add("hidden");
button.querySelectorAll = (selector) => (selector === "[data-browser-icon]" ? [iconShared, iconOwn] : []);
const menu = node(MENU_ID, wrap);
const popover = node(POPOVER_ID, wrap);
const shared = node("window-shared", popover, { radio: "shared" });
const own = node("window-own", popover, { radio: "own" });
const openButton = node("window-open", popover);
shared.checked = true;
popover.classList.add("hidden");
popover.querySelector = (selector) => (selector.endsWith(":checked") ? [shared, own].find((input) => input.checked) || null : null);
button.dataset.state = "on";
const rendered = [];
function renderWindowPopover(agentId) { rendered.push(agentId); }
// Opening the panel asks the bridge again; the stub never answers, so each
// case reads the draw made at once.
function probeLocalBridge() { return new Promise(() => {}); }
const choices = [];
function onWindowChoice(choice) { choices.push(choice); }
function openAssistantWindow() {}
function currentAgentId() { return "A"; }
"""


def _panel_script(body: str) -> str:
    src = BRIDGE_SRC.read_text(encoding="utf-8")
    return PANEL_HARNESS + "\n".join(_extract_js_function(src, name) for name in PANEL_FUNCTIONS) + textwrap.dedent(body)


def test_the_window_panel_opens_by_click_and_closes_on_escape_or_a_click_elsewhere():
    _run(_panel_script(r"""
        bindWindowPopover();
        assert.equal(wrap.dataset.popoverBound, "1");
        // Hover and focus open nothing: the pill has no such listeners.
        wrap.fire("mouseenter");
        menu.fire("focusin");
        assert.equal(windowPopoverOpen(), false);

        // A click on the arrow opens the panel on the current assistant's
        // choice and leaves focus where it is; the next click closes it.
        let event = menu.fire("click", { detail: 1 });
        assert.ok(event.defaultPrevented);
        assert.equal(windowPopoverOpen(), true);
        assert.equal(menu.getAttribute("aria-expanded"), "true");
        assert.deepEqual(rendered, ["A"]);
        assert.equal(document.activeElement, null);
        menu.fire("click", { detail: 1 });
        assert.equal(windowPopoverOpen(), false);
        assert.equal(menu.getAttribute("aria-expanded"), "false");

        // Enter or Space on the arrow (a click with detail 0) hands focus to
        // the chosen radio, so the arrow keys move the choice.
        menu.fire("click", { detail: 0 });
        assert.equal(windowPopoverOpen(), true);
        assert.equal(document.activeElement, shared);

        // A mousedown inside the panel leaves it open; one anywhere else
        // closes it.
        own.fire("mousedown");
        assert.equal(windowPopoverOpen(), true);
        elsewhere.fire("mousedown");
        assert.equal(windowPopoverOpen(), false);

        // Escape closes an open panel and puts focus back on the arrow; with
        // the panel closed, Escape is not the pill's to handle.
        menu.fire("click", { detail: 0 });
        event = own.fire("keydown", { key: "Escape" });
        assert.ok(event.defaultPrevented);
        assert.equal(windowPopoverOpen(), false);
        assert.equal(document.activeElement, menu);
        event = menu.fire("keydown", { key: "Escape" });
        assert.equal(event.defaultPrevented, false);

        // Enter on a radio picks that window instead of submitting the chat
        // form around the panel; Enter on the panel's Open window button is
        // left to the button, which activates on it.
        menu.fire("click", { detail: 0 });
        event = own.fire("keydown", { key: "Enter" });
        assert.ok(event.defaultPrevented);
        assert.equal(own.checked, true);
        assert.deepEqual(choices, ["own"]);
        event = openButton.fire("keydown", { key: "Enter" });
        assert.equal(event.defaultPrevented, false);
        assert.deepEqual(choices, ["own"]);

        // Focus moving within the pill keeps the panel; focus leaving it
        // closes the panel.
        own.fire("focusout", { relatedTarget: menu });
        assert.equal(windowPopoverOpen(), true);
        own.fire("focusout", { relatedTarget: elsewhere });
        assert.equal(windowPopoverOpen(), false);

        // The arrow is the pill's other half once there is a bridge to talk
        // about (on, off, offline, to connect, to update); before the
        // connector is set up the pill is a single button and the arrow opens
        // nothing. The pill reads "Local bridge" unless a label says
        // otherwise; which window the assistant drives shows as the icon and
        // in the arrow's label.
        applyToggleView({ mode: "on", label: "Local bridge" });
        assert.equal(text.textContent, "Local bridge");
        assert.equal(button.getAttribute("aria-pressed"), "true");
        assert.equal(button.classList.contains("is-muted"), false);
        assert.equal(menu.classList.contains("hidden"), false);
        assert.equal(wrap.classList.contains("has-menu"), true);
        assert.equal(menu.dataset.state, "on");
        assert.equal(menu.title, "Browser window: shared");
        assert.equal(menu.getAttribute("aria-label"), "Browser window: shared");
        assert.equal(iconShared.classList.contains("hidden"), false);
        assert.equal(iconOwn.classList.contains("hidden"), true);
        menu.fire("click", { detail: 1 });
        assert.equal(windowPopoverOpen(), true);
        applyToggleView({ mode: "on", own: true, label: "Local bridge" });
        assert.equal(text.textContent, "Local bridge");
        assert.equal(menu.title, "Browser window: own");
        assert.equal(menu.getAttribute("aria-label"), "Browser window: own");
        assert.equal(iconShared.classList.contains("hidden"), true);
        assert.equal(iconOwn.classList.contains("hidden"), false);
        // On for the chat with nothing switched on on the computer: still
        // "on" (a click switches it off), but muted.
        applyToggleView({ mode: "on", empty: true });
        assert.equal(button.getAttribute("aria-pressed"), "true");
        assert.equal(button.classList.contains("is-muted"), true);
        applyToggleView({ mode: "setup", label: "Set up local bridge" });
        assert.equal(text.textContent, "Set up local bridge");
        assert.equal(menu.classList.contains("hidden"), true);
        assert.equal(wrap.classList.contains("has-menu"), false);
        assert.equal(windowPopoverOpen(), false);
        assert.equal(iconShared.classList.contains("hidden"), false);
        assert.equal(iconOwn.classList.contains("hidden"), true);
        menu.fire("click", { detail: 1 });
        assert.equal(windowPopoverOpen(), false);
        applyToggleView({ mode: "offline", own: true, label: "Start local bridge" });
        assert.equal(text.textContent, "Start local bridge");
        assert.equal(menu.classList.contains("hidden"), false);
        assert.equal(iconOwn.classList.contains("hidden"), false);
        for (const mode of ["connect", "outdated"]) {
          applyToggleView({ mode, label: mode });
          assert.equal(button.dataset.state, mode);
          assert.equal(button.getAttribute("aria-pressed"), "false");
          assert.equal(button.classList.contains("is-muted"), true);
          assert.equal(menu.classList.contains("hidden"), false, "the panel says what is wrong and links to the settings");
        }
        applyToggleView({ mode: "off" });
        assert.equal(text.textContent, "Local bridge");
        assert.equal(button.classList.contains("is-muted"), false);
        assert.equal(iconShared.classList.contains("hidden"), false);
        console.log("ok");
        """))
