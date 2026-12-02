"""Node harness: the page's one client of the local bridge.

``connectors/bridge_client.js`` (``window.efpBridge``) is the only code in the
Portal that calls efp-bridge on 127.0.0.1. These tests load it whole against a
scripted bridge and drive what the rest of the page relies on: finding the
bridge and telling "not running" from "too old" from "not paired" from
"ready", the pairing key on every call, a command followed as a job to its
end, the confirmation a waiting job asks for, and files staged and fetched.
The bridge's side is docs/BRIDGE.md in the tools repository (protocol 2).
"""

import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest


CLIENT_SRC = Path("app/static/js/connectors/bridge_client.js")


def _node_bin() -> str:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node is not installed; skipping bridge client test")
    return node_bin


# The page's globals, and a bridge that answers from a script. `bridges` maps
# a port to what listens there; `routes` answers POST /run and the other
# calls in order. Every request is recorded with its headers.
SHIM = r"""
const assert = require("node:assert/strict");
globalThis.window = globalThis;
globalThis.location = { origin: "https://portal.example.test" };
const store = {};
globalThis.localStorage = {
  getItem: (key) => (key in store ? store[key] : null),
  setItem: (key, value) => { store[key] = String(value); },
  removeItem: (key) => { delete store[key]; },
};
if (!globalThis.crypto || !globalThis.crypto.getRandomValues) globalThis.crypto = require("node:crypto").webcrypto;
const KEY_HEADER = "X-EFP-Bridge-Key";
const calls = [];
// port -> { protocol, version, keys: Set, capabilities, settings_url }
const bridges = {};
// Answers of POST /run (and job.wait, which is a /run too), oldest first:
// { status, body, delay? } or { fail: "fetch" | "abort" }.
const runAnswers = [];
const otherAnswers = {};
function json(status, body) {
  return { ok: status >= 200 && status < 300, status, json: async () => body, blob: async () => new Blob([JSON.stringify(body)]) };
}
function keyOf(options) {
  return (options.headers && options.headers[KEY_HEADER]) || "";
}
globalThis.fetch = async (url, options = {}) => {
  const parsed = new URL(url);
  const port = Number(parsed.port);
  const call = { url, port, path: parsed.pathname + parsed.search, method: options.method || "GET", key: keyOf(options), body: null };
  if (typeof options.body === "string") call.body = JSON.parse(options.body);
  else if (options.body) call.form = options.body;
  calls.push(call);
  const bridge = bridges[port];
  if (!bridge) throw new TypeError("Failed to fetch");
  if (parsed.pathname === "/ping") {
    const base = { version: bridge.version, protocol_version: bridge.protocol, origin: "https://portal.example.test" };
    if (bridge.protocol < 2) return json(200, { ok: true, data: { ...base, capabilities: ["browser", "mobile"] } });
    const paired = bridge.keys.has(call.key);
    if (!paired) return json(200, { ok: true, data: { ...base, paired: false } });
    return json(200, { ok: true, data: { ...base, paired: true, os: "windows", arch: "amd64", settings_url: bridge.settings_url, capabilities: bridge.capabilities } });
  }
  if (!bridge.keys.has(call.key)) return json(401, { ok: false, error: { code: "not_paired", message: "This bridge does not know the key.", status: 401 } });
  if (parsed.pathname === "/run") {
    const answer = runAnswers.shift();
    if (!answer) throw new Error("no /run answer scripted for " + JSON.stringify(call.body));
    if (answer.delay) await new Promise((resolve) => setTimeout(resolve, answer.delay));
    if (answer.fail === "fetch") throw new TypeError("Failed to fetch");
    if (answer.fail === "abort") {
      const aborted = new Error("The operation was aborted.");
      aborted.name = "AbortError";
      throw aborted;
    }
    return json(answer.status, answer.body);
  }
  const scripted = otherAnswers[parsed.pathname];
  if (scripted) {
    if (scripted.blob) return { ok: true, status: 200, blob: async () => new Blob([scripted.blob]) };
    return json(scripted.status, scripted.body);
  }
  return json(404, { ok: false, error: { code: "not_found", message: "Unknown bridge path.", status: 404 } });
};
const CAPABILITIES = {
  browser: { enabled: true, session: { name: "default", alive: true, debug_port: 5, tab_count: 2 }, sessions: [{ name: "default", alive: true, tab_count: 2 }, { name: "agent-A", alive: false, tab_count: 0 }], max_file_bytes: 1000 },
  mobile: { enabled: true, available: true },
  files: { enabled: false, folders: [] },
  terminal: { enabled: true, shell: "powershell", shells: ["powershell", "cmd"], home: "C:\\Users\\me" },
};
function runs() { return calls.filter((call) => call.path === "/run"); }
"""


def _run(tmp_path, body: str) -> None:
    script = SHIM + CLIENT_SRC.read_text(encoding="utf-8") + textwrap.dedent(body)
    # A file, not node -e: the inlined module is past Windows' command-line limit.
    path = tmp_path / "bridge_client_test.js"
    path.write_text(script, encoding="utf-8")
    result = subprocess.run([_node_bin(), str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ok" in result.stdout


def test_the_client_tells_a_missing_an_old_an_unpaired_and_a_ready_bridge_apart(tmp_path):
    _run(tmp_path, r"""
        (async () => {
          const B = window.efpBridge;
          const seen = [];
          B.onChange((view) => seen.push(view.state));
          assert.equal(B.protocolVersion, 2);

          // Nothing listens: six looks, none of them with the key (a port
          // nobody listens on costs one failed request, not two).
          let view = await B.probe({ force: true });
          assert.equal(view.state, "not_running");
          assert.equal(view.alive, false);
          assert.deepEqual(calls.map((call) => call.port), [8765, 8766, 8767, 8768, 8769, 8770]);
          assert.ok(calls.every((call) => call.path === "/ping" && call.key === ""));
          assert.equal(JSON.parse(store["efp.connectors.local_bridge.probe"]).data, null);

          // A bridge of protocol 1 answers the first look and is never sent
          // the key: it is shown as outdated, not as missing.
          calls.length = 0;
          bridges[8767] = { protocol: 1, version: "0.1.0", keys: new Set() };
          view = await B.probe({ force: true });
          assert.equal(view.state, "outdated");
          assert.equal(view.outdated, true);
          assert.equal(view.port, 8767);
          assert.equal(B.capabilityOn("browser"), false, "nothing is on in a bridge the page cannot drive");
          assert.ok(calls.every((call) => call.key === ""));
          assert.equal(store["efp.connectors.local_bridge.port"], "8767");
          const blocked = await B.run("browser.tab.list", {});
          assert.equal(blocked.ok, false);
          assert.equal(blocked.error.code, "bridge_outdated");
          assert.equal(runs().length, 0, "an old bridge is not sent a command");

          // A bridge of this protocol that does not know this browser's key:
          // the second look carries the key, the answer says not paired.
          calls.length = 0;
          bridges[8767] = { protocol: 2, version: "0.2.0", keys: new Set(), capabilities: CAPABILITIES, settings_url: "http://127.0.0.1:8767/settings?k=tok-123" };
          view = await B.probe({ force: true });
          assert.equal(view.state, "not_paired");
          const key = B.pairingKey();
          assert.match(key, /^[A-Za-z0-9_-]{43}$/);
          assert.equal(store["efp.connectors.local_bridge.key"], key, "one key per browser profile");
          assert.equal(B.pairingKey(), key);
          assert.deepEqual(calls.map((call) => [call.port, call.key]), [[8767, ""], [8767, key]]);
          const unpaired = await B.run("browser.tab.list", {});
          assert.equal(unpaired.error.code, "bridge_not_paired");

          // The start link hands the key over; where the link is blocked the
          // same link is a command.
          B.setPreferredPort(8767);
          const link = B.startLink({ startUrl: "https://portal.example.test/app", noBrowser: true });
          assert.equal(link, `efp-bridge://start?origin=${encodeURIComponent("https://portal.example.test")}&port=8767&key=${key}&url=${encodeURIComponent("https://portal.example.test/app")}&browser=off`);
          assert.equal(B.launchCommand({ port: 8770 }), `efp-bridge launch "efp-bridge://start?origin=${encodeURIComponent("https://portal.example.test")}&port=8770&key=${key}"`);

          // `efp-bridge launch` stored the key: the page is paired, and reads
          // what is switched on on the member's computer.
          bridges[8767].keys.add(key);
          view = await B.waitFor({ timeoutMs: 2000, port: 8767, intervalMs: 1 });
          assert.equal(view.state, "ready");
          assert.equal(view.ready, true);
          assert.equal(view.os, "windows");
          // The settings page's address, token and all, for the member's
          // browser to open: the page links to it and passes it on nowhere.
          assert.equal(view.settingsUrl, "http://127.0.0.1:8767/settings?k=tok-123");
          assert.equal(view.sessionAlive, true);
          assert.equal(view.tabCount, 2);
          assert.equal(B.capabilityOn("browser"), true);
          assert.equal(B.capabilityOn("terminal"), true);
          assert.equal(B.capabilityOn("files"), false);
          assert.equal(B.capabilityOn("nothing"), false);
          assert.equal(B.capability("terminal").shell, "powershell");
          assert.equal(B.sessionAliveFor("default"), true);
          assert.equal(B.sessionAliveFor("agent-A"), false);
          assert.equal(B.sessionAliveFor("agent-B"), false);
          assert.deepEqual(B.browserSessions()["agent-A"], { alive: false, tabCount: 0 });
          assert.deepEqual(seen, ["outdated", "not_paired", "ready"]);

          // A fresh answer serves the next look, here and in the other tabs.
          calls.length = 0;
          await B.probe();
          assert.equal(calls.length, 0);
          assert.equal(JSON.parse(store["efp.connectors.local_bridge.probe"]).port, 8767);

          // Only an address on the bridge's own port is taken as its settings page.
          bridges[8767].settings_url = "https://elsewhere.example/settings";
          view = await B.probe({ force: true });
          assert.equal(view.settingsUrl, "");
          bridges[8767].settings_url = "http://127.0.0.1:9999/settings";
          assert.equal((await B.probe({ force: true })).settingsUrl, "");

          // The bridge forgot the key (its keys file was removed): the next
          // call says so and the page offers Connect again.
          bridges[8767].keys.clear();
          const forgotten = await B.run("browser.tab.list", {});
          assert.equal(forgotten.ok, false);
          assert.equal(forgotten.error.code, "not_paired");
          assert.equal(B.status(), "not_paired");
          assert.equal(seen[seen.length - 1], "not_paired");
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """)


def test_after_the_start_link_the_expected_port_is_asked_alone_with_a_sweep_now_and_then(tmp_path):
    _run(tmp_path, r"""
        (async () => {
          const B = window.efpBridge;
          const key = B.pairingKey();
          // The bridge landed on the next port because the expected one was
          // busy: the expected port is asked alone three looks in four, and
          // the full sweep every fourth look finds it.
          bridges[8766] = { protocol: 2, version: "0.2.0", keys: new Set([key]), capabilities: CAPABILITIES, settings_url: "" };
          const view = await B.waitFor({ timeoutMs: 3000, port: 8765, intervalMs: 1 });
          assert.equal(view.state, "ready");
          assert.equal(view.port, 8766);
          assert.deepEqual(calls.slice(0, 3).map((call) => call.port), [8765, 8765, 8765]);
          assert.ok(calls.slice(3).some((call) => call.port === 8766));

          // A bridge that answers but does not know this browser's key yet
          // (the launcher is still storing it) is waited for until it does:
          // the link is also how a running bridge is paired.
          calls.length = 0;
          bridges[8766].keys.clear();
          B.forget();
          setTimeout(() => bridges[8766].keys.add(key), 20);
          const paired = await B.waitFor({ timeoutMs: 3000, port: 8766, intervalMs: 5 });
          assert.equal(paired.state, "ready");
          assert.ok(calls.filter((call) => call.key === key).length > 1, "it was asked again until it knew the key");

          // Nothing comes: the wait ends with what the last sweep saw.
          delete bridges[8766];
          const none = await B.waitFor({ timeoutMs: 30, port: 8765, intervalMs: 5 });
          assert.equal(none.state, "not_running");
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """)


def test_a_command_is_followed_as_a_job_until_it_ends(tmp_path):
    _run(tmp_path, r"""
        (async () => {
          const B = window.efpBridge;
          const key = B.pairingKey();
          bridges[8765] = { protocol: 2, version: "0.2.0", keys: new Set([key]), capabilities: CAPABILITIES, settings_url: "" };
          await B.probe({ force: true });
          calls.length = 0;

          // A command that ends inside the first request: one call, with the
          // key, the session, the request's id and for whom the page asks.
          runAnswers.push({ status: 200, body: { ok: true, data: { tabs: [{ id: "t1" }] }, job: { id: "j_1", command: "browser.tab.list", state: "done", rev: 2 } } });
          const context = { agent_id: "agent-A", session_id: "chat-1", label: "Release notes" };
          let out = await B.run("browser.tab.list", { limit: 5 }, { session: "agent-A", requestId: "cr_1", timeoutSeconds: 30, context });
          assert.equal(out.ok, true);
          assert.deepEqual(out.result, { tabs: [{ id: "t1" }] });
          assert.equal(out.job.id, "j_1");
          assert.equal(runs().length, 1);
          assert.equal(runs()[0].key, key);
          assert.deepEqual(runs()[0].body, { command: "browser.tab.list", params: { limit: 5 }, wait_seconds: 25, session: "agent-A", request_id: "cr_1", timeout_seconds: 30, context });

          // A command that outlasts the request: 202 with the job, then
          // job.wait from the revision and the output the page has, until the
          // job has ended. Its envelope is the command's.
          calls.length = 0;
          const snapshots = [];
          runAnswers.push({ status: 202, body: { ok: true, job: { id: "j_2", command: "terminal.run", state: "running", rev: 1, output: { offset: 0, next_offset: 4, text: "one\n" } } } });
          runAnswers.push({ status: 202, body: { ok: true, job: { id: "j_2", command: "terminal.run", state: "running", rev: 2, output: { offset: 4, next_offset: 8, text: "two\n" } } } });
          runAnswers.push({ status: 200, body: { ok: true, data: { exit_code: 0, output: { offset: 0, next_offset: 8, text: "one\ntwo\n" } }, job: { id: "j_2", command: "terminal.run", state: "done", rev: 3 } } });
          out = await B.run("terminal.run", { command: "npm test" }, { timeoutSeconds: 600, onJob: (job) => snapshots.push(`${job.state}:${job.rev}`) });
          assert.equal(out.ok, true);
          assert.equal(out.result.exit_code, 0);
          assert.equal(out.result.output.text, "one\ntwo\n");
          assert.deepEqual(snapshots, ["running:1", "running:2", "done:3"]);
          assert.deepEqual(runs().map((call) => call.body.command), ["terminal.run", "job.wait", "job.wait"]);
          assert.deepEqual(runs()[1].body.params, { id: "j_2", rev: 1, offset: 4, wait_seconds: 25 });
          assert.deepEqual(runs()[2].body.params, { id: "j_2", rev: 2, offset: 8, wait_seconds: 25 });
          assert.equal(runs()[0].body.timeout_seconds, 600);

          // A command that failed keeps what it left behind with its error.
          runAnswers.push({ status: 202, body: { ok: true, job: { id: "j_3", state: "running", rev: 1 } } });
          runAnswers.push({ status: 408, body: { ok: false, error: { code: "timeout", message: "The command ran out of time.", status: 408 }, data: { output: { text: "half" } }, job: { id: "j_3", state: "failed", rev: 2 } } });
          out = await B.run("terminal.run", { command: "sleep 99" }, { timeoutSeconds: 5 });
          assert.equal(out.ok, false);
          assert.equal(out.error.code, "timeout");
          assert.equal(out.error.data.output.text, "half");
          assert.equal(out.job.state, "failed");

          // A program that keeps running answers as soon as it runs, with
          // its job and the output so far; nothing waits for its end.
          calls.length = 0;
          runAnswers.push({ status: 202, body: { ok: true, job: { id: "j_4", state: "running", rev: 1, output: { offset: 0, next_offset: 9, text: "listening" } } } });
          out = await B.run("terminal.run", { command: "appium", background: true }, { background: true });
          assert.equal(out.ok, true);
          assert.deepEqual(out.result, { job: { id: "j_4", state: "running" }, output: { text: "listening", next_offset: 9 } });
          assert.equal(runs().length, 1);

          // follow: false is one answer, a job still running included.
          calls.length = 0;
          runAnswers.push({ status: 202, body: { ok: true, job: { id: "j_4", state: "running", rev: 5, output: { offset: 9, next_offset: 12, text: "..." } } } });
          out = await B.run("job.wait", { id: "j_4", offset: 9, wait_seconds: 0 }, { follow: false, waitSeconds: 0 });
          assert.deepEqual(out.result, { job: { id: "j_4", state: "running" }, output: { text: "...", next_offset: 12 } });
          assert.equal(runs().length, 1);
          assert.equal(runs()[0].body.wait_seconds, 0);

          // A lost ask (a slow answer, a moment's "Failed to fetch") does not
          // end the follow: the bridge keeps working.
          const lost = [];
          runAnswers.push({ status: 202, body: { ok: true, job: { id: "j_5", state: "running", rev: 1, progress: { status: "sending", sent: 10, total: 30 } } } });
          runAnswers.push({ fail: "fetch" });
          runAnswers.push({ fail: "abort" });
          runAnswers.push({ status: 200, body: { ok: true, data: { app: { app_url: "bs://1" } }, job: { id: "j_5", state: "done", rev: 4 } } });
          out = await B.run("mobile.apps.upload", { file_id: "f1" }, { credentials: { username: "alice" }, proxy: "", retryMs: 1, onLost: (job, count) => lost.push(`${job.id}:${count}`) });
          assert.equal(out.ok, true);
          assert.deepEqual(out.result.app, { app_url: "bs://1" });
          assert.deepEqual(lost, ["j_5:1", "j_5:2"]);
          const upload = runs().find((call) => call.body.command === "mobile.apps.upload");
          assert.deepEqual(upload.body.credentials, { username: "alice" });
          assert.equal(upload.body.proxy, "");
          assert.equal("timeout_seconds" in upload.body, false, "no budget is sent unless the caller names one");

          // More lost asks in a row than allowed: the bridge is gone.
          runAnswers.push({ status: 202, body: { ok: true, job: { id: "j_6", state: "running", rev: 1 } } });
          runAnswers.push({ fail: "fetch" }, { fail: "fetch" }, { fail: "fetch" });
          out = await B.run("mobile.apps.upload", { file_id: "f2" }, { retries: 2, retryMs: 1 });
          assert.equal(out.ok, false);
          assert.equal(out.error.code, "bridge_unreachable");
          assert.deepEqual(out.error.job, { id: "j_6", state: "running" });

          // The page stops waiting when the command's time is up; the job
          // goes on, so its id travels with the error.
          runAnswers.push({ status: 202, delay: 20, body: { ok: true, job: { id: "j_7", state: "running", rev: 1 } } });
          out = await B.run("terminal.run", { command: "build" }, { waitBudgetMs: 5, waitSeconds: 0 });
          assert.equal(out.error.code, "bridge_timeout");
          assert.deepEqual(out.error.job, { id: "j_7", state: "running" });

          // No bridge at all.
          delete bridges[8765];
          out = await B.run("browser.tab.list", {});
          assert.equal(out.error.code, "bridge_unreachable");
          assert.equal(B.status(), "not_running");
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """)


def test_a_waiting_job_asks_through_the_card_and_only_the_page_answers(tmp_path):
    _run(tmp_path, r"""
        (async () => {
          const B = window.efpBridge;
          const key = B.pairingKey();
          bridges[8765] = { protocol: 2, version: "0.2.0", keys: new Set([key]), capabilities: CAPABILITIES, settings_url: "" };
          await B.probe({ force: true });
          const shown = [];
          const retired = [];
          B.setApprovalHandler({ show: (entry) => shown.push(entry), retire: (id) => retired.push(id) });

          const approval = { id: "a_1", capability: "terminal", title: "Run a command on this computer", detail: "git push origin main", reasons: ["No rule allows: git push"], remember: ["once", "chat", "always"], rule: "git push" };
          const context = { agent_id: "agent-A", session_id: "chat-1", label: "Release" };
          runAnswers.push({ status: 202, body: { ok: true, job: { id: "j_1", state: "waiting_approval", rev: 1, approval } } });
          // The same confirmation seen again draws nothing new.
          runAnswers.push({ status: 202, body: { ok: true, job: { id: "j_1", state: "waiting_approval", rev: 1, approval } } });
          runAnswers.push({ status: 202, body: { ok: true, job: { id: "j_1", state: "running", rev: 2 } } });
          runAnswers.push({ status: 200, body: { ok: true, data: { exit_code: 0 }, job: { id: "j_1", state: "done", rev: 3 } } });
          const out = await B.run("terminal.run", { command: "git push origin main" }, { requestId: "cr_9", timeoutSeconds: 60, context });
          assert.equal(out.ok, true);
          assert.equal(shown.length, 1);
          assert.equal(shown[0].approval.id, "a_1");
          assert.equal(shown[0].command, "terminal.run");
          assert.equal(shown[0].requestId, "cr_9");
          assert.deepEqual(shown[0].context, context);
          assert.deepEqual(retired, ["a_1"], "the card goes when the job moves on");

          // The member's click goes to the approvals route, with the key.
          otherAnswers["/approvals/a_1"] = { status: 200, body: { ok: true, job: { id: "j_1", state: "running", rev: 2 } } };
          calls.length = 0;
          let answer = await B.resolveApproval("a_1", "allow", "chat");
          assert.equal(answer.ok, true);
          assert.equal(calls[0].path, "/approvals/a_1");
          assert.equal(calls[0].method, "POST");
          assert.equal(calls[0].key, key);
          assert.deepEqual(calls[0].body, { decision: "allow", remember: "chat" });
          // Anything but "allow" is a refusal.
          await B.resolveApproval("a_1", "maybe");
          assert.deepEqual(calls[1].body, { decision: "deny", remember: "once" });
          // One that was answered already says so.
          answer = await B.resolveApproval("a_2", "allow", "once");
          assert.equal(answer.ok, false);
          assert.equal(answer.error.code, "not_found");

          // A refusal ends the command as the bridge's own error.
          runAnswers.push({ status: 202, body: { ok: true, job: { id: "j_2", state: "waiting_approval", rev: 1, approval: { ...approval, id: "a_3" } } } });
          runAnswers.push({ status: 403, body: { ok: false, error: { code: "approval_denied", message: "The member refused.", status: 403 }, job: { id: "j_2", state: "denied", rev: 2 } } });
          const denied = await B.run("terminal.run", { command: "git push origin main" }, { timeoutSeconds: 60 });
          assert.equal(denied.error.code, "approval_denied");
          assert.deepEqual(retired, ["a_1", "a_3"]);
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """)


def test_files_go_to_and_from_the_bridge_with_the_key(tmp_path):
    _run(tmp_path, r"""
        (async () => {
          const B = window.efpBridge;
          const key = B.pairingKey();
          bridges[8765] = { protocol: 2, version: "0.2.0", keys: new Set([key]), capabilities: CAPABILITIES, settings_url: "" };
          await B.probe({ force: true });
          calls.length = 0;

          // Staging: one multipart part named file, under the name to keep,
          // for the purpose named in the query.
          otherAnswers["/files"] = { status: 200, body: { ok: true, data: { file: { id: "f_1", name: "report.pdf", bytes: 5 } } } };
          const staged = await B.stage(new Blob(["bytes"]), "browser", { name: "report.pdf" });
          assert.deepEqual(staged, { id: "f_1", name: "report.pdf", bytes: 5 });
          assert.equal(calls[0].path, "/files?purpose=browser");
          assert.equal(calls[0].method, "POST");
          assert.equal(calls[0].key, key);
          assert.equal(calls[0].form.get("file").name, "report.pdf");
          assert.equal(await calls[0].form.get("file").text(), "bytes");

          // The bridge's refusal reaches the caller as it is.
          otherAnswers["/files"] = { status: 413, body: { ok: false, error: { code: "payload_too_large", message: "The file is larger than 100 MB.", status: 413 } } };
          await assert.rejects(B.stage(new Blob(["x"]), "files", { name: "big.bin" }), (error) => error.bridgeError.code === "payload_too_large" && /100 MB/.test(error.message));

          // With progress wanted the copy is an XMLHttpRequest, which carries
          // the key as well and can be given up.
          const xhrs = [];
          globalThis.XMLHttpRequest = class {
            constructor() { this.upload = {}; this.headers = {}; xhrs.push(this); }
            open(method, url) { this.method = method; this.url = url; }
            setRequestHeader(name, value) { this.headers[name] = value; }
            send(body) {
              this.body = body;
              setTimeout(() => {
                if (this.aborted) return;
                this.upload.onprogress({ lengthComputable: true, loaded: 5, total: 10 });
                this.upload.onprogress({ lengthComputable: true, loaded: 10, total: 10 });
                this.status = 200;
                this.responseText = JSON.stringify({ ok: true, data: { file: { id: "f_2", name: "fx.ipa", bytes: 10 } } });
                this.onload();
              }, 1);
            }
            abort() { this.aborted = true; this.onabort(); }
          };
          const fractions = [];
          const build = await B.stage(new Blob(["0123456789"]), "mobile", { name: "fx.ipa", onProgress: (fraction) => fractions.push(fraction) });
          assert.equal(build.id, "f_2");
          assert.deepEqual(fractions, [0.5, 1]);
          assert.equal(xhrs[0].url, "http://127.0.0.1:8765/files?purpose=mobile");
          assert.equal(xhrs[0].headers[KEY_HEADER], key);
          assert.equal(xhrs[0].body.get("file").name, "fx.ipa");
          await assert.rejects(B.stage(new Blob(["0123456789"]), "mobile", { name: "fx.ipa", onRequest: (xhr) => xhr.abort() }), (error) => error.bridgeError.code === "upload_cancelled");

          // Downloading what a command offered (files.send).
          calls.length = 0;
          otherAnswers["/files/f_9"] = { blob: "the file" };
          const blob = await B.download("f_9");
          assert.equal(await blob.text(), "the file");
          assert.equal(calls[0].path, "/files/f_9");
          assert.equal(calls[0].method, "GET");
          assert.equal(calls[0].key, key);
          await assert.rejects(B.download("gone"), (error) => error.bridgeError.code === "not_found");
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """)
