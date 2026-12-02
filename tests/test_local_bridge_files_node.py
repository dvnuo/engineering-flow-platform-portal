"""Node harness: what the chat page forwards to the local bridge, and the files
it carries between an assistant's workspace and the member's computer.

A connector request names a bridge command. The page forwards only the
commands of the three capabilities an assistant can have (and the three job
commands the terminal tool follows a command with), runs browser commands in
the assistant's own window, and passes the request's id so a reload attaches
to the command already started. For files it is the carrier in both
directions: workspace files are pulled through the Server files download and
staged on the bridge (a page upload, a playbook, a save into an authorised
folder), and a file on the computer is read from the bridge and posted to the
Server files upload. These tests drive that code with a stubbed bridge client
and stubbed fetches.
"""

import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from tests._js_extract_helpers import _extract_js_function


BRIDGE_SRC = Path("app/static/js/connectors/local_bridge.js")
CHAT_SRC = Path("app/static/js/chat_ui.js")

BRIDGE_FUNCTIONS = [
    "asObject",
    "client",
    "runLocalBridge",
    "workspaceFileUrl",
    "bridgeFailure",
    "errorOf",
    "fetchWorkspaceFile",
    "withoutFiles",
    "stageWorkspaceFiles",
    "stageRequestFiles",
    "stepOptions",
    "joinWorkspacePath",
    "uploadToWorkspace",
    "toWorkspace",
    "fromWorkspace",
    "forwardable",
    "jobParams",
    "chatLabel",
    "withJob",
    "trackJob",
    "windowKey",
    "windowChoice",
    "bridgeSessionName",
]


def _node_bin() -> str:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node is not installed; skipping local bridge dispatch test")
    return node_bin


def _extract_const_block(src: str, opening: str) -> str:
    """A top-level ``const name = { ... };`` of the module, by its opening line."""
    start = src.index(opening)
    end = src.index("\n  };\n", start) + len("\n  };\n")
    return src[start:end]


def _run(tmp_path, script: str) -> None:
    # A file, not node -e: the bundle is close to Windows' command-line limit.
    path = tmp_path / "local_bridge_dispatch_test.js"
    path.write_text(script, encoding="utf-8")
    result = subprocess.run([_node_bin(), str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ok" in result.stdout


# The bridge client is a stub that records what the page asks of it: every
# command run (with its options), every file staged, every download. The
# Portal's own routes (the workspace download and upload) answer from
# `fetchWithTimeout`.
HARNESS = r"""
const assert = require("node:assert/strict");
const LOCAL_BRIDGE_TYPE = "local_bridge";
const FORWARDED_PREFIXES = ["browser.", "files.", "terminal."];
const FORWARDED_JOB_COMMANDS = ["job.wait", "job.stop", "job.list"];
const STAGE_TIMEOUT_MS = 120000;
const WORKSPACE_UPLOAD_FOLDER = "uploads";
const DEFAULT_SESSION = "default";
const WINDOW_KEY_PREFIX = "efp.connectors.local_bridge.window:";
const WINDOW_SHARED = "shared";
const WINDOW_OWN = "own";
const store = {};
globalThis.localStorage = {
  getItem: (key) => (key in store ? store[key] : null),
  setItem: (key, value) => { store[key] = String(value); },
  removeItem: (key) => { delete store[key]; },
};
globalThis.window = globalThis;
const sessionRows = [{ dataset: { sessionId: "chat-1", sessionName: "Release notes" } }, { dataset: { sessionId: "chat-2", sessionName: "" } }];
globalThis.document = {
  querySelectorAll: (selector) => (selector === ".sessions-item-main[data-session-id]" ? sessionRows : []),
};
function localBridgeConfig() { return { preferred_port: 8765 }; }
function currentAgentId() { return "agent-A"; }
function probeLocalBridge() {}
const runs = [];
const staged = [];
const downloads = [];
// The jobs of the connector requests under way (the dispatcher fills it).
const inFlight = new Map();
// What a command answers, by its name; the default is an empty success.
const answers = {};
let stageFails = null;
let downloadFails = null;
const capabilities = { browser: { max_file_bytes: 100 * 1024 * 1024 }, files: { max_file_bytes: 100 * 1024 * 1024 } };
function failure(code, message, hint) {
  const error = new Error(message);
  error.bridgeError = { code, message };
  if (hint) error.bridgeError.hint = hint;
  return error;
}
window.efpBridge = {
  setPreferredPort() {},
  failure,
  capability: (name) => capabilities[name] || null,
  run: async (command, params, options) => {
    runs.push({ command, params, options });
    const answer = answers[command];
    if (typeof answer === "function") return answer(params, options);
    return answer || { ok: true, result: {}, job: { id: `j_${runs.length}`, state: "done" } };
  },
  stage: async (blob, purpose, options) => {
    if (stageFails) throw failure(stageFails, "The local bridge did not take the file.");
    staged.push({ purpose, name: options.name, text: await blob.text() });
    return { id: `id-${staged.length}`, name: options.name, bytes: blob.size };
  },
  download: async (id) => {
    if (downloadFails) throw failure(downloadFails, "The local bridge did not hand the file over.");
    downloads.push(id);
    return new Blob([`bytes of ${id}`]);
  },
};
const fetched = [];
let workspaceStatus = 200;
let uploadAnswer = { status: 200, body: { success: true, mode: "file_save", uploaded_filename: "", target_path: "" } };
async function fetchWithTimeout(url, options, timeoutMs) {
  const method = (options && options.method) || "GET";
  if (method === "GET" && url.startsWith("/a/")) {
    fetched.push({ method, url, timeoutMs, credentials: options.credentials });
    return { ok: workspaceStatus === 200, status: workspaceStatus, blob: async () => new Blob(["bytes of " + url]) };
  }
  if (method === "POST" && url.endsWith("/api/server-files/upload")) {
    const part = options.body.get("file");
    fetched.push({ method, url, timeoutMs, credentials: options.credentials, path: options.body.get("path"), name: part.name, text: await part.text() });
    const body = { ...uploadAnswer.body };
    if (body.success && !body.uploaded_filename) body.uploaded_filename = part.name;
    if (body.success && !body.target_path) body.target_path = options.body.get("path");
    return { ok: uploadAnswer.status === 200, status: uploadAnswer.status, json: async () => body };
  }
  throw new Error("unexpected " + method + " " + url);
}
"""


def _script(body: str) -> str:
    src = BRIDGE_SRC.read_text(encoding="utf-8")
    return (
        HARNESS
        + "\n".join(_extract_js_function(src, name) for name in BRIDGE_FUNCTIONS)
        + "\n"
        + _extract_const_block(src, "  const localBridgeModule = {")
        + textwrap.dedent(body)
    )


def test_page_upload_and_playbook_requests_stage_files_then_run(tmp_path):
    _run(tmp_path, _script(r"""
        (async () => {
          // browser.page.upload: every file is fetched from the workspace by
          // path, staged under its own name for the browser, and replaced by
          // file_ids.
          let out = await stageRequestFiles("agent-A", "browser.page.upload", {
            ref: "r12",
            files: [
              { path: "output/report.pdf", name: "report.pdf", bytes: 10 },
              { path: "uploads/a b.png", name: "a b.png", bytes: 20 },
            ],
          });
          assert.equal(out.ok, true);
          assert.deepEqual(out.params, { ref: "r12", file_ids: ["id-1", "id-2"] });
          assert.deepEqual(fetched.map((call) => call.url), [
            "/a/agent-A/api/server-files/download?paths=output%2Freport.pdf",
            "/a/agent-A/api/server-files/download?paths=uploads%2Fa%20b.png",
          ]);
          assert.ok(fetched.every((call) => call.credentials === "same-origin" && call.timeoutMs === STAGE_TIMEOUT_MS));
          assert.deepEqual(staged, [
            { purpose: "browser", name: "report.pdf", text: "bytes of /a/agent-A/api/server-files/download?paths=output%2Freport.pdf" },
            { purpose: "browser", name: "a b.png", text: "bytes of /a/agent-A/api/server-files/download?paths=uploads%2Fa%20b.png" },
          ]);

          // browser.workflow.run: staged ids land in vars under the file's variable.
          out = await stageRequestFiles("agent-A", "browser.workflow.run", {
            workflow_yaml: "steps: []",
            vars: { instruction: "Summarize" },
            files: [{ var: "file", path: "uploads/contract.pdf", name: "contract.pdf", bytes: 5 }],
            dry_run: true,
          });
          assert.equal(out.ok, true);
          assert.deepEqual(out.params, { workflow_yaml: "steps: []", vars: { instruction: "Summarize", file: "id-3" }, dry_run: true });
          assert.equal("files" in out.params, false);

          // Several files for one variable: their ids are joined with commas,
          // which the bridge splits; another variable keeps its own id.
          out = await stageRequestFiles("agent-A", "browser.workflow.run", {
            workflow_yaml: "steps: []",
            files: [
              { var: "files", path: "uploads/a.pdf", name: "a.pdf", bytes: 1 },
              { var: "files", path: "uploads/b.png", name: "b.png", bytes: 1 },
              { var: "cover", path: "uploads/c.jpg", name: "c.jpg", bytes: 1 },
            ],
          });
          assert.deepEqual(out.params.vars, { files: "id-4,id-5", cover: "id-6" });

          // No files: nothing is fetched, the params pass through.
          fetched.length = 0;
          out = await stageRequestFiles("agent-A", "browser.workflow.run", { workflow_yaml: "steps: []", files: [] });
          assert.deepEqual(out.params, { workflow_yaml: "steps: []" });
          assert.deepEqual(fetched, []);

          // A file the workspace no longer has stops the request; nothing
          // is staged.
          const files = [{ path: "output/report.pdf", name: "report.pdf", bytes: 10 }];
          staged.length = 0;
          workspaceStatus = 404;
          out = await stageRequestFiles("agent-A", "browser.page.upload", { ref: "r1", files });
          assert.equal(out.error.code, "file_fetch_failed");
          assert.match(out.error.message, /HTTP 404/);
          assert.equal(staged.length, 0);
          workspaceStatus = 200;

          // A file over the bridge's limit is refused before it is fetched.
          fetched.length = 0;
          capabilities.browser.max_file_bytes = 5;
          out = await stageRequestFiles("agent-A", "browser.page.upload", { ref: "r1", files });
          assert.equal(out.error.code, "payload_too_large");
          assert.equal(fetched.length, 0);
          capabilities.browser.max_file_bytes = 0;

          // What the bridge says about a file it will not take is the answer.
          stageFails = "too_many_files";
          out = await stageRequestFiles("agent-A", "browser.page.upload", { ref: "r1", files });
          assert.equal(out.error.code, "too_many_files");
          stageFails = null;
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """))


def test_the_page_forwards_only_the_commands_of_an_assistants_capabilities(tmp_path):
    _run(tmp_path, _script(r"""
        (async () => {
          const context = { agentId: "agent-A", sessionId: "chat-1" };
          const request = (action, params = {}, extra = {}) => ({ id: "cr_1", action, params, timeout_seconds: 60, ...extra });

          // Nothing else an assistant names reaches the bridge: a protocol 1
          // action, mobile recording, the kernel's other commands, an attempt
          // at the approvals route, a bare prefix.
          for (const action of ["page.snapshot", "tab.list", "mobile.session.start", "job.get", "approval.resolve", "approvals/a_1", "settings.update", "browser.", "files.", "terminal.", "", "job.wait.x"]) {
            const out = await localBridgeModule.execute(request(action), context);
            assert.equal(out.ok, false, action);
            assert.equal(out.error.code, "command_not_allowed", action);
          }
          assert.equal(runs.length, 0, "nothing was sent to the bridge");
          assert.equal(forwardable("browser.page.click"), true);
          assert.equal(forwardable("files.read"), true);
          assert.equal(forwardable("terminal.run"), true);
          assert.equal(forwardable("job.wait"), true);

          // A browser command runs in the assistant's own window when it has
          // one, with the request's id (a reload attaches to the same job),
          // the request's budget, and for whom the page asks. The bridge's
          // job travels with the result.
          localStorage.setItem(WINDOW_KEY_PREFIX + "agent-A", "own");
          answers["browser.page.click"] = { ok: true, result: { clicked: true }, job: { id: "j_9", state: "done", rev: 3 } };
          let out = await localBridgeModule.execute(request("browser.page.click", { ref: "e12" }), context);
          assert.deepEqual(out, { ok: true, result: { clicked: true, job: { id: "j_9", state: "done" } } });
          // The page also hears every snapshot of the job, so that it can
          // stop a command whose request the runtime gave up on.
          const { onJob, ...sentOptions } = runs[0].options;
          assert.equal(typeof onJob, "function");
          assert.deepEqual({ ...runs[0], options: sentOptions }, {
            command: "browser.page.click",
            params: { ref: "e12" },
            options: { requestId: "cr_1", timeoutSeconds: 60, context: { agent_id: "agent-A", session_id: "chat-1", label: "Release notes" }, session: "agent-agent-A" },
          });
          localStorage.removeItem(WINDOW_KEY_PREFIX + "agent-A");

          // Files and the terminal have no browser session; a chat without a
          // title sends an empty label.
          runs.length = 0;
          await localBridgeModule.execute(request("files.read", { path: "C:\\notes.txt" }), { agentId: "agent-A", sessionId: "chat-2" });
          assert.equal("session" in runs[0].options, false);
          assert.equal(runs[0].options.context.label, "");

          // A program that keeps running answers as soon as it runs.
          runs.length = 0;
          await localBridgeModule.execute(request("terminal.run", { command: "appium", background: true }, { timeout_seconds: 3600 }), context);
          assert.equal(runs[0].options.background, true);
          assert.equal(runs[0].options.timeoutSeconds, 3600);
          assert.deepEqual(runs[0].params, { command: "appium", background: true });
          await localBridgeModule.execute(request("terminal.run", { command: "npm test" }), context);
          assert.equal("background" in runs[1].options, false);

          // The job commands: one answer each, the tool's job_id as the
          // bridge's id, and never a request id of their own (asking twice
          // must ask twice).
          runs.length = 0;
          answers["job.wait"] = { ok: true, result: { job: { id: "j_4", state: "running" }, output: { text: "...", next_offset: 12 } }, job: { id: "j_4", state: "running" } };
          out = await localBridgeModule.execute(request("job.wait", { job_id: "j_4", offset: 9, wait_seconds: 20 }), context);
          assert.deepEqual(out.result, { job: { id: "j_4", state: "running" }, output: { text: "...", next_offset: 12 } });
          assert.deepEqual(runs[0].params, { id: "j_4", offset: 9, wait_seconds: 20 });
          assert.equal(runs[0].options.follow, false);
          assert.equal(runs[0].options.requestId, "");
          assert.equal(runs[0].options.waitSeconds, 20);
          await localBridgeModule.execute(request("job.stop", { job_id: "j_4" }), context);
          assert.deepEqual(runs[1].params, { id: "j_4" });
          // The bridge answers a stop with how the command ended, an error
          // of its own for one that was stopped; to the tool that asked for
          // the stop it is the success, with what the command printed.
          answers["job.stop"] = { ok: false, error: { code: "stopped", message: "The command was stopped.", data: { exit_code: 1, output: { text: "tail", offset: 0, next_offset: 4, truncated: false } } }, job: { id: "j_4", state: "stopped" } };
          out = await localBridgeModule.execute(request("job.stop", { job_id: "j_4" }), context);
          assert.deepEqual(out, { ok: true, result: { exit_code: 1, output: { text: "tail", offset: 0, next_offset: 4, truncated: false }, job: { id: "j_4", state: "stopped" } } });
          // A stop the bridge could not carry out stays a failure.
          answers["job.stop"] = { ok: false, error: { code: "job_not_found", message: "The bridge does not remember a job with that id." }, job: null };
          out = await localBridgeModule.execute(request("job.stop", { job_id: "j_gone" }), context);
          assert.equal(out.ok, false);
          assert.equal(out.error.code, "job_not_found");
          delete answers["job.stop"];
          runs.length = 2;
          // An assistant follows the terminal's jobs and no others.
          await localBridgeModule.execute(request("job.list", { capability: "mobile" }), context);
          assert.deepEqual(runs[2].params, { capability: "terminal" });

          // A refusal is the bridge's own; a command the page stopped waiting
          // for keeps its job in the error, as the client put it there.
          answers["terminal.run"] = { ok: false, error: { code: "command_denied", message: "A rule refuses: git push" }, job: { id: "j_5", state: "denied" } };
          out = await localBridgeModule.execute(request("terminal.run", { command: "git push" }), context);
          assert.deepEqual(out, { ok: false, error: { code: "command_denied", message: "A rule refuses: git push" } });

          // A page upload stages first, then runs with the staged ids.
          runs.length = 0;
          delete answers["browser.page.upload"];
          out = await localBridgeModule.execute(request("browser.page.upload", { ref: "r1", files: [{ path: "output/a.pdf", name: "a.pdf", bytes: 3 }] }), context);
          assert.equal(out.ok, true);
          assert.deepEqual(runs[0].params, { ref: "r1", file_ids: ["id-1"] });
          assert.equal(runs[0].options.requestId, "cr_1");
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """))


def test_a_file_on_the_computer_is_copied_into_the_workspace(tmp_path):
    _run(tmp_path, _script(r"""
        (async () => {
          const context = { agentId: "agent-A", sessionId: "chat-1" };
          const request = (params) => ({ id: "cr_7", action: "files.to_workspace", params, timeout_seconds: 60 });

          // The bridge offers the file (files.send, under an id of its own so
          // a reload does not run it twice), the page reads the bytes and
          // posts them to the Server files upload, as the Files panel does.
          answers["files.send"] = { ok: true, result: { file: { id: "f_3", name: "notes.txt", bytes: 11 } }, job: { id: "j_1", state: "done" } };
          let out = await localBridgeModule.execute(request({ path: "C:\\Users\\me\\Documents\\notes.txt" }), context);
          assert.deepEqual(out, { ok: true, result: { path: "uploads/notes.txt", name: "notes.txt", bytes: 11 } });
          assert.deepEqual(runs[0].params, { path: "C:\\Users\\me\\Documents\\notes.txt" });
          assert.equal(runs[0].command, "files.send");
          assert.equal(runs[0].options.requestId, "cr_7:send");
          assert.equal(runs[0].options.context.label, "Release notes");
          assert.deepEqual(downloads, ["f_3"]);
          const upload = fetched.find((call) => call.method === "POST");
          assert.equal(upload.url, "/a/agent-A/api/server-files/upload");
          assert.equal(upload.credentials, "same-origin");
          assert.equal(upload.path, "uploads");
          assert.equal(upload.name, "notes.txt");
          assert.equal(upload.text, "bytes of f_3");

          // Another folder of the workspace, when the assistant names one.
          fetched.length = 0;
          out = await localBridgeModule.execute(request({ path: "/home/me/a.csv", to: "data/in/" }), context);
          assert.equal(fetched[0].path, "data/in/");
          assert.equal(out.result.path, "data/in/notes.txt");

          // The workspace unpacks a zip on its own: the answer says where.
          uploadAnswer = { status: 200, body: { success: true, mode: "zip_extract", extracted_count: 4, target_path: "uploads" } };
          out = await localBridgeModule.execute(request({ path: "/home/me/all.zip" }), context);
          assert.deepEqual(out.result, { path: "uploads", name: "notes.txt", bytes: 11, extracted: true, extracted_count: 4 });

          // A file over the Portal's upload limit, which the page knows, is
          // refused before it is read from the bridge.
          downloads.length = 0;
          fetched.length = 0;
          window.getChatUploadPolicy = () => ({ maxUploadMb: 0.000001 });
          out = await localBridgeModule.execute(request({ path: "/home/me/big.bin" }), context);
          assert.equal(out.error.code, "file_too_large");
          assert.match(out.error.message, /upload limit/);
          assert.equal(downloads.length + fetched.length, 0);
          delete window.getChatUploadPolicy;

          // The Portal's refusal (too large for its upload limit) is told as such.
          uploadAnswer = { status: 413, body: { detail: "File too large" } };
          out = await localBridgeModule.execute(request({ path: "/home/me/big.bin" }), context);
          assert.equal(out.ok, false);
          assert.equal(out.error.code, "workspace_upload_failed");
          assert.match(out.error.message, /HTTP 413/);
          assert.match(out.error.message, /File too large/);
          uploadAnswer = { status: 200, body: { success: true, mode: "file_save" } };

          // The bridge's refusals are its own: a path outside the authorised
          // folders, a file it will not hand over.
          answers["files.send"] = { ok: false, error: { code: "path_not_authorised", message: "Not inside an authorised folder." } };
          out = await localBridgeModule.execute(request({ path: "C:\\Windows\\win.ini" }), context);
          assert.equal(out.error.code, "path_not_authorised");
          answers["files.send"] = { ok: true, result: { file: { id: "f_4", name: "x", bytes: 1 } } };
          downloadFails = "not_found";
          out = await localBridgeModule.execute(request({ path: "/home/me/x" }), context);
          assert.equal(out.error.code, "not_found");
          downloadFails = null;

          // Nothing to copy without a path.
          runs.length = 0;
          out = await localBridgeModule.execute(request({}), context);
          assert.equal(out.error.code, "invalid_args");
          assert.equal(runs.length, 0);
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """))


def test_workspace_files_are_saved_into_a_folder_on_the_computer(tmp_path):
    _run(tmp_path, _script(r"""
        (async () => {
          const context = { agentId: "agent-A", sessionId: "chat-1" };
          const request = (params) => ({ id: "cr_8", action: "files.from_workspace", params, timeout_seconds: 90 });
          const files = [
            { path: "output/report.pdf", name: "report.pdf", bytes: 10 },
            { path: "output/data.csv", name: "data.csv", bytes: 20 },
          ];

          // Each file is pulled from the workspace, staged for the files
          // capability, and moved into the folder by the bridge (files.save),
          // one command per file, each under an id of its own.
          answers["files.save"] = (params) => ({ ok: true, result: { path: `${params.dir}\\${params.name}`, bytes: 7 }, job: { id: "j", state: "done" } });
          let out = await localBridgeModule.execute(request({ files, dir: "C:\\Users\\me\\Documents\\efp" }), context);
          assert.deepEqual(out, { ok: true, result: { files: [
            { path: "C:\\Users\\me\\Documents\\efp\\report.pdf", bytes: 7 },
            { path: "C:\\Users\\me\\Documents\\efp\\data.csv", bytes: 7 },
          ] } });
          assert.deepEqual(fetched.map((call) => call.url), [
            "/a/agent-A/api/server-files/download?paths=output%2Freport.pdf",
            "/a/agent-A/api/server-files/download?paths=output%2Fdata.csv",
          ]);
          assert.deepEqual(staged.map((file) => `${file.purpose}:${file.name}`), ["files:report.pdf", "files:data.csv"]);
          assert.deepEqual(runs.map((run) => [run.command, run.params, run.options.requestId, run.options.timeoutSeconds]), [
            ["files.save", { file_id: "id-1", dir: "C:\\Users\\me\\Documents\\efp", name: "report.pdf" }, "cr_8:save:0", 90],
            ["files.save", { file_id: "id-2", dir: "C:\\Users\\me\\Documents\\efp", name: "data.csv" }, "cr_8:save:1", 90],
          ]);

          // overwrite travels only when the assistant asked for it; the
          // bridge still asks the member before it replaces a file.
          runs.length = 0;
          await localBridgeModule.execute(request({ files: files.slice(0, 1), dir: "/home/me/out", overwrite: true }), context);
          assert.equal(runs[0].params.overwrite, true);

          // A save the bridge refuses ends the request; what was saved before
          // it stays saved and is named with the error.
          runs.length = 0;
          let count = 0;
          answers["files.save"] = (params) => {
            count += 1;
            if (count === 2) return { ok: false, error: { code: "approval_denied", message: "The member refused." }, job: { id: "j", state: "denied" } };
            return { ok: true, result: { path: `/home/me/out/${params.name}`, bytes: 3 } };
          };
          out = await localBridgeModule.execute(request({ files, dir: "/home/me/out" }), context);
          assert.equal(out.ok, false);
          assert.equal(out.error.code, "approval_denied");
          assert.deepEqual(out.error.data, { files: [{ path: "/home/me/out/report.pdf", bytes: 3 }] });

          // Nothing reaches the bridge when a file is missing in the
          // workspace, or when the request names no file or no folder.
          runs.length = 0;
          staged.length = 0;
          workspaceStatus = 404;
          out = await localBridgeModule.execute(request({ files, dir: "/home/me/out" }), context);
          assert.equal(out.error.code, "file_fetch_failed");
          workspaceStatus = 200;
          out = await localBridgeModule.execute(request({ files: [], dir: "/home/me/out" }), context);
          assert.equal(out.error.code, "invalid_args");
          out = await localBridgeModule.execute(request({ files }), context);
          assert.equal(out.error.code, "invalid_args");
          assert.equal(runs.length + staged.length, 0);
          console.log("ok");
        })().catch((error) => { console.error(error); process.exit(1); });
        """))


def test_timeline_rows_are_named_for_the_capability(tmp_path):
    src = CHAT_SRC.read_text(encoding="utf-8")
    start = src.index("const CONNECTOR_ROW_TEXT_MAX")
    constants = src[start:src.index("\n\n", start)]
    script = (
        "\n".join(_extract_js_function(src, name) for name in ("connectorRequestDetail", "connectorCapability", "connectorRowView"))
        + "\n"
        + constants
        + textwrap.dedent(
            r"""
            const assert = require("node:assert/strict");
            const row = (action, data = {}) => connectorRowView(action, data);
            // Browser: the bridge command without its prefix, with how many
            // workspace files an upload carries and which playbook runs. The
            // request event carries the prepared params (file entries).
            assert.deepEqual(row("browser.page.snapshot"), { capability: "browser", icon: "globe", title: "Browser: page.snapshot", waiting: "waiting for your browser" });
            assert.equal(row("browser.page.upload", { connector_request: { params: { ref: "r1", files: [{ path: "a" }, { path: "b" }] } } }).title, "Browser: page.upload (2 files)");
            assert.equal(row("browser.page.upload", { connector_request: { params: { ref: "r1", files: [{ path: "a" }] } } }).title, "Browser: page.upload (1 file)");
            assert.equal(row("browser.page.upload", { connector_request: { params: { ref: "r1", clear: true } } }).title, "Browser: page.upload");
            assert.equal(row("browser.workflow.run", { arguments: { params: { workflow: "productivity-suite-analyze-file/workflow.yaml", files: { file: "uploads/c.pdf" } } } }).title, "Browser: workflow.run (productivity-suite-analyze-file/workflow.yaml, 1 file)");
            assert.equal(row("browser.workflow.run", { connector_request: { params: { workflow_yaml: "steps: []" } } }).title, "Browser: workflow.run");

            // Files: what is done, and where. Never what a file holds.
            assert.deepEqual(row("files.read", { connector_request: { params: { path: "C:\\Users\\me\\notes.txt" } } }), { capability: "files", icon: "folder", title: "Files: read C:\\Users\\me\\notes.txt", waiting: "waiting for your computer" });
            assert.equal(row("files.write", { connector_request: { params: { path: "/home/me/a.txt", text: "the content stays out of the row" } } }).title, "Files: write /home/me/a.txt");
            assert.equal(row("files.from_workspace", { connector_request: { params: { files: [{ path: "a" }, { path: "b" }], dir: "/home/me/out" } } }).title, "Files: from_workspace (2 files) /home/me/out");
            assert.equal(row("files.roots").title, "Files: roots");

            // Terminal: the command line, on one line and cut short; a job
            // command says what is asked of the job.
            assert.deepEqual(row("terminal.run", { connector_request: { params: { command: "git status" } } }), { capability: "terminal", icon: "terminal", title: "Terminal: git status", waiting: "waiting for your computer" });
            assert.equal(row("terminal.run", { connector_request: { params: { command: "echo one\n  echo two" } } }).title, "Terminal: echo one echo two");
            const long = row("terminal.run", { connector_request: { params: { command: "x".repeat(400) } } }).title;
            assert.equal(long.length, "Terminal: ".length + 120);
            assert.ok(long.endsWith("\u2026"));
            assert.equal(row("job.wait", { connector_request: { params: { id: "j_1" } } }).title, "Terminal: status");
            assert.equal(row("job.stop").title, "Terminal: stop");
            assert.equal(row("job.list").title, "Terminal: list");

            // The response event may name only the tool's own action: the
            // tool says which capability it is.
            assert.equal(connectorCapability("run", { tool_name: "local_terminal" }), "terminal");
            assert.equal(connectorCapability("read", { tool_name: "local_files" }), "files");
            assert.equal(connectorCapability("page.click", { tool_name: "browser" }), "browser");
            assert.equal(row("run", { tool_name: "local_terminal", arguments: { params: { command: "npm test" } } }).title, "Terminal: npm test");
            assert.equal(row("status", { tool_name: "local_terminal", arguments: { params: { job_id: "j_1" } } }).title, "Terminal: status");
            assert.equal(row("read", { tool_name: "local_files", arguments: { params: { path: "/tmp/a" } } }).title, "Files: read /tmp/a");
            assert.equal(row("page.click", { tool_name: "browser" }).title, "Browser: page.click");
            console.log("ok");
            """
        )
    )
    _run(tmp_path, script)
