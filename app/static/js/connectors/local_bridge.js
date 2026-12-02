/**
 * Connectors bridge: lets an assistant reach programs on the member's own PC.
 *
 * The runtime cannot open a connection to the member's machine, so the chat
 * page relays for it. When a run needs a connector it publishes a
 * `connector.request` event on the events socket; this bundle executes the
 * request against the local program and posts the outcome back to
 * `/a/{agent}/api/sessions/{session}/connectors/respond`. Which browser tab
 * answers is decided by `target_client_id`: the tab that sent the chat message
 * generated it (see `chatRequestConnectors`), so two Portal tabs on the same
 * session never execute the same request twice.
 *
 * The one connector type is `local_bridge`, shown as Local bridge: the
 * efp-bridge process on 127.0.0.1. What it may do on the member's computer
 * (a Chrome window that belongs to EFP, the folders the member authorised,
 * command lines in their shell) is switched on and off on the bridge's own
 * settings page, on that computer; this page shows it and cannot change it.
 * Every call to the bridge goes through `window.efpBridge`
 * (connectors/bridge_client.js). Contract: docs/CONNECTORS_CONTRACT.md.
 */
(function () {
  "use strict";

  const PROTOCOL_VERSION = 2;
  const LOCAL_BRIDGE_TYPE = "local_bridge";
  const DEFAULT_PORT = 8765;
  // What an assistant can be offered; mobile recording is the Mobile testing
  // panel's and never an assistant's.
  const ASSISTANT_CAPABILITIES = ["browser", "files", "terminal"];
  // The only actions of a connector request the page forwards to the bridge:
  // the commands of the three capabilities, and the three job commands the
  // terminal tool follows a command with. Nothing else an assistant sends
  // reaches the bridge, the route that answers a confirmation least of all.
  const FORWARDED_PREFIXES = ["browser.", "files.", "terminal."];
  const FORWARDED_JOB_COMMANDS = ["job.wait", "job.stop", "job.list"];
  const STAGE_TIMEOUT_MS = 120000;
  const WORKSPACE_UPLOAD_FOLDER = "uploads";
  // While the composer says the bridge is offline, it looks again: a bridge
  // started from the Mobile testing panel or a terminal, after the chat
  // loaded, is picked up without a reload. The first look comes after
  // OFFLINE_RECHECK_MS and each next one waits twice as long, up to the
  // maximum, so an idle tab with no bridge asks a few times an hour, not every
  // 15 s; anything the member does (the pill, another assistant, the tab
  // coming back to the front) starts over at the short wait.
  const OFFLINE_RECHECK_MS = 15000;
  const OFFLINE_RECHECK_MAX_MS = 120000;
  let offlineRecheck = null;
  let offlineRecheckDelay = OFFLINE_RECHECK_MS;
  let offlineRecheckPending = false;
  // The bridge's own browser session: the EFP window every assistant shares
  // unless the member gives one its own window (bridgeSessionName).
  const DEFAULT_SESSION = "default";
  const CLIENT_ID_KEY = "efp.connectors.client_id";
  const TOGGLE_KEY_PREFIX = "efp.connectors.local_bridge.toggle:";
  // Per browser, not per tab: the window each assistant drives.
  const WINDOW_KEY_PREFIX = "efp.connectors.local_bridge.window:";
  const WINDOW_SHARED = "shared";
  const WINDOW_OWN = "own";
  const TOGGLE_ID = "composer-browser-toggle";
  const TOGGLE_TEXT_ID = "composer-browser-toggle-text";
  const WRAP_ID = "composer-browser-wrap";
  const MENU_ID = "composer-browser-menu";
  const POPOVER_ID = "composer-browser-popover";
  const PANEL_ROOT_ID = "connector-panel-root";
  const APPROVAL_ROW_PREFIX = "portal-bridge-approval-";

  const modules = new Map();
  const state = {
    connectors: null,
    connectorsLoadedAt: 0,
    connectorsLoading: null,
    featureEnabled: Boolean(document.getElementById("connectors-menu-btn")),
    handled: new Set(),
    // The confirmations the bridge waits on: approval id -> entry.
    approvals: new Map(),
  };

  // ---- small helpers ------------------------------------------------------

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function asObject(value) {
    return value && typeof value === "object" && !Array.isArray(value) ? value : {};
  }

  function currentAgentId() {
    return typeof window.currentPortalAgentId === "function" ? window.currentPortalAgentId() : null;
  }

  function currentSessionId() {
    return typeof window.currentPortalSessionId === "function" ? window.currentPortalSessionId() : null;
  }

  function isChromium() {
    const brands = navigator.userAgentData && Array.isArray(navigator.userAgentData.brands)
      ? navigator.userAgentData.brands
      : [];
    if (brands.length) {
      return brands.some((entry) => /chromium|google chrome|microsoft edge/i.test(String(entry.brand || "")));
    }
    return /Chrome\//.test(navigator.userAgent || "") && !/Firefox\//.test(navigator.userAgent || "");
  }

  function clientId() {
    try {
      let value = sessionStorage.getItem(CLIENT_ID_KEY);
      if (!value) {
        const random = (window.crypto && typeof window.crypto.randomUUID === "function")
          ? window.crypto.randomUUID().replace(/-/g, "").slice(0, 16)
          : Math.random().toString(36).slice(2, 18);
        value = `tab-${random}`;
        sessionStorage.setItem(CLIENT_ID_KEY, value);
      }
      return value;
    } catch (_error) {
      if (!state.fallbackClientId) state.fallbackClientId = `tab-${Math.random().toString(36).slice(2, 18)}`;
      return state.fallbackClientId;
    }
  }

  function portalOrigin() {
    return window.location.origin;
  }

  async function fetchWithTimeout(url, options, timeoutMs) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      return await fetch(url, { ...options, signal: controller.signal });
    } finally {
      clearTimeout(timer);
    }
  }

  async function requestJson(url, options = {}) {
    const response = await fetch(url, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json", ...(options.headers || {}) },
      ...options,
    });
    const text = await response.text();
    let payload = null;
    try {
      payload = text ? JSON.parse(text) : null;
    } catch (_error) {
      payload = null;
    }
    return { ok: response.ok, status: response.status, payload };
  }

  // A button that is working: it keeps its size and cannot be pressed twice
  // (dialogs.js). Returns the function that puts it back.
  function busy(button, label) {
    if (!button || typeof window.portalBusyButton !== "function") return function () {};
    return window.portalBusyButton(button, label);
  }

  // ---- connector settings (Portal side) -----------------------------------

  async function loadConnectors({ force = false } = {}) {
    if (!state.featureEnabled) {
      state.connectors = [];
      return state.connectors;
    }
    if (!force && state.connectors && Date.now() - state.connectorsLoadedAt < 60000) return state.connectors;
    if (state.connectorsLoading) return state.connectorsLoading;
    state.connectorsLoading = (async () => {
      try {
        const { ok, status, payload } = await requestJson("/api/connectors", { method: "GET" });
        if (status === 404) {
          state.featureEnabled = false;
          state.connectors = [];
        } else if (ok && Array.isArray(payload)) {
          state.connectors = payload;
        } else if (ok && payload && Array.isArray(payload.connectors)) {
          state.connectors = payload.connectors;
        } else {
          state.connectors = state.connectors || [];
        }
        state.connectorsLoadedAt = Date.now();
      } catch (_error) {
        state.connectors = state.connectors || [];
      } finally {
        state.connectorsLoading = null;
      }
      return state.connectors;
    })();
    return state.connectorsLoading;
  }

  function connectorEntry(type) {
    const list = Array.isArray(state.connectors) ? state.connectors : [];
    return list.find((item) => item && item.type === type) || null;
  }

  function localBridgeEnabled() {
    const entry = connectorEntry(LOCAL_BRIDGE_TYPE);
    return Boolean(entry && entry.enabled);
  }

  function localBridgeConfig() {
    const entry = connectorEntry(LOCAL_BRIDGE_TYPE);
    const config = entry && entry.config && typeof entry.config === "object" ? entry.config : {};
    return {
      auto_enable_in_new_chats: config.auto_enable_in_new_chats !== false,
      preferred_port: Number(config.preferred_port) || DEFAULT_PORT,
    };
  }

  // ---- the bridge, through its client ------------------------------------------

  function client() {
    return window.efpBridge;
  }

  // The bridge as the last probe saw it: {state, alive, port, version,
  // capabilities, sessionAlive, tabCount, settingsUrl, ...}.
  function bridgeView() {
    return client().view();
  }

  async function probeLocalBridge(options) {
    client().setPreferredPort(localBridgeConfig().preferred_port);
    return client().probe(options);
  }

  // The capabilities an assistant can be offered that are switched on on the
  // member's computer, as the last probe read them.
  function assistantCapabilities() {
    return ASSISTANT_CAPABILITIES.filter((name) => client().capabilityOn(name));
  }

  function sessionAliveFor(name) {
    return client().sessionAliveFor(name);
  }

  // What the bridge says about mobile recording: "ready", "off" (switched off
  // in the bridge settings), "no_mobile_auto" (mobile-auto is not next to
  // it), or "" when no bridge this page can drive answered.
  function mobileState(view) {
    if (!view || view.state !== "ready") return "";
    const mobile = client().capability("mobile");
    if (!mobile || mobile.enabled !== true) return "off";
    return mobile.available ? "ready" : "no_mobile_auto";
  }

  // Runs one bridge command; `options` are the client's (session, requestId,
  // timeoutSeconds, context, background, follow).
  function runLocalBridge(command, params, options) {
    client().setPreferredPort(localBridgeConfig().preferred_port);
    return client().run(command, params, options);
  }

  // First tab of the EFP window (LOCAL_BRIDGE_BROWSER_START_URL on the server): an
  // absolute URL as configured, a path resolved against this Portal's origin,
  // or "" when the bridge should open the origin itself.
  function localBridgeStartUrl() {
    const entry = connectorEntry(LOCAL_BRIDGE_TYPE);
    const raw = String((entry && entry.settings && entry.settings.start_url) || "").trim();
    if (!raw) return "";
    if (/^https?:\/\//i.test(raw)) return raw;
    try {
      return new URL(raw, `${portalOrigin()}/`).toString();
    } catch (_error) {
      return "";
    }
  }

  // First tab of a window this page opens: the configured start page, or for
  // an assistant's own window the Portal on that assistant, so the member can
  // tell the windows apart and sign in to each.
  function windowStartUrl(agentId, own) {
    const configured = localBridgeStartUrl();
    if (configured || !own || !agentId) return configured;
    return `${portalOrigin()}${window.location.pathname}#/assistants/${encodeURIComponent(agentId)}`;
  }

  // The start link for this Portal: its origin, this browser's pairing key,
  // the configured first tab. noBrowser asks a bridge started by the link for
  // no window (browser=off): the page opens the assistant's own window itself
  // right after, and the shared one must not open as well.
  function launchOptions(port, { noBrowser = false } = {}) {
    return { port: port || localBridgeConfig().preferred_port || DEFAULT_PORT, startUrl: localBridgeStartUrl(), noBrowser };
  }

  // Makes the bridge reachable and paired with this browser and, when the
  // browser is switched on there, the window the assistant drives open, in
  // that order: the shared EFP window, or the assistant's own when the member
  // picked one. The link does both of the first two: it starts a bridge that
  // is not running and hands a running one this browser's key. The bridge
  // outlives a window (closing Chrome leaves the bridge running), so a
  // reachable bridge whose window is closed, or that has never opened this
  // assistant's window, is asked for it through browser.session.ensure.
  // Resolves to the final view, with `session`, its `sessionAlive`, and
  // `error` set when the bridge or the window could not be had.
  async function ensureBrowserSession({ port, launchTimeoutMs = 8000, agentId = "" } = {}) {
    // The launch link and the reopen carry the configured start page, which
    // arrives with the connector list.
    await loadConnectors();
    const session = bridgeSessionName(agentId);
    const own = session !== DEFAULT_SESSION;
    let view = await probeLocalBridge({ force: true });
    if (view.state === "outdated") return { ...view, session, sessionAlive: false, error: { code: "bridge_outdated" } };
    if (view.state !== "ready") {
      const target = view.state === "not_paired" ? view.port : (port || localBridgeConfig().preferred_port || DEFAULT_PORT);
      client().launch(launchOptions(target, { noBrowser: own }));
      view = await client().waitFor({ timeoutMs: launchTimeoutMs, port: target });
      if (view.state !== "ready") {
        const code = view.state === "outdated" ? "bridge_outdated" : view.state === "not_paired" ? "bridge_not_paired" : "bridge_unreachable";
        return { ...view, session, sessionAlive: false, error: { code } };
      }
    }
    // The browser is the member's to switch on; a bridge without it has no
    // window to open.
    if (!client().capabilityOn("browser")) return { ...view, session, sessionAlive: false, browserOff: true };
    if (sessionAliveFor(session)) return { ...view, session, sessionAlive: true };
    // A bridge that has just started is still launching Chrome itself; the
    // call queues behind that and returns once the window is up.
    const startUrl = windowStartUrl(agentId, own);
    const outcome = await runLocalBridge("browser.session.ensure", startUrl ? { url: startUrl } : {}, { timeoutSeconds: 60, session });
    // Chrome lists a transient extra target for a moment after it starts; let
    // it settle so the tab count shown next to the status is the real one.
    await new Promise((resolve) => setTimeout(resolve, 1500));
    view = await probeLocalBridge({ force: true });
    const sessionAlive = sessionAliveFor(session);
    if (!outcome.ok) return { ...view, session, sessionAlive, error: outcome.error || { code: "session_not_running" } };
    return { ...view, session, sessionAlive };
  }

  // ---- workspace files -----------------------------------------------------------
  //
  // Chrome attaches only files on the member's computer, a folder there takes
  // only files that are there, and the bridge holds no Portal credentials, so
  // this page is the carrier in both directions. Towards the computer it
  // pulls each file the runtime named through the Server files download (the
  // request carries paths, names, and sizes, never bytes) and stages it on
  // the bridge; towards the workspace it reads the bytes the bridge offers
  // and posts them to the assistant's Server files upload.

  function workspaceFileUrl(agentId, path) {
    return `/a/${encodeURIComponent(agentId)}/api/server-files/download?paths=${encodeURIComponent(String(path))}`;
  }

  function bridgeFailure(code, message, hint) {
    return client().failure(code, message, hint);
  }

  function errorOf(error, fallbackCode) {
    if (error && error.bridgeError) return error.bridgeError;
    return { code: fallbackCode, message: String(error && error.message ? error.message : error) };
  }

  async function fetchWorkspaceFile(agentId, file) {
    let response;
    try {
      response = await fetchWithTimeout(workspaceFileUrl(agentId, file.path), { method: "GET", credentials: "same-origin" }, STAGE_TIMEOUT_MS);
    } catch (error) {
      throw bridgeFailure("file_fetch_failed", `Could not read ${file.path} from the workspace: ${error && error.name === "AbortError" ? "timed out" : String(error && error.message ? error.message : error)}.`);
    }
    if (!response.ok) {
      throw bridgeFailure("file_fetch_failed", `Could not read ${file.path} from the workspace (HTTP ${response.status}).`, "Check that the file still exists in the workspace.");
    }
    return response.blob();
  }

  function withoutFiles(params) {
    const next = {};
    Object.keys(params || {}).forEach((key) => { if (key !== "files") next[key] = params[key]; });
    return next;
  }

  // Pulls every workspace file a request names and stages it on the bridge
  // for `purpose`. Resolves to {ok: true, staged: [{...file, id}]}, or to
  // {ok: false, error} when a file cannot be fetched or staged, so nothing
  // partial reaches the page or the folder.
  async function stageWorkspaceFiles(agentId, files, purpose) {
    const limit = Number(asObject(client().capability(purpose === "files" ? "files" : "browser")).max_file_bytes || 0);
    const staged = [];
    for (const file of files) {
      if (!file || typeof file !== "object" || !file.path) {
        return { ok: false, error: { code: "invalid_args", message: "A file entry has no workspace path." } };
      }
      if (limit && Number(file.bytes) > limit) {
        return { ok: false, error: { code: "payload_too_large", message: `${file.name || file.path} is larger than the bridge accepts (${Math.round(limit / (1024 * 1024))} MB).` } };
      }
      try {
        const blob = await fetchWorkspaceFile(agentId, file);
        const entry = await client().stage(blob, purpose, { name: String(file.name || "file") });
        staged.push({ ...file, id: entry.id });
      } catch (error) {
        return { ok: false, error: errorOf(error, "file_fetch_failed") };
      }
    }
    return { ok: true, staged };
  }

  // Stages every file a browser.page.upload or browser.workflow.run request
  // names and returns the params to run: file_ids for the upload, the staged
  // ids merged into vars for the playbook.
  async function stageRequestFiles(agentId, action, params) {
    const files = Array.isArray(params.files) ? params.files : [];
    const outcome = await stageWorkspaceFiles(agentId, files, "browser");
    if (!outcome.ok) return outcome;
    const staged = outcome.staged;
    const next = withoutFiles(params);
    if (action === "browser.page.upload") {
      next.file_ids = staged.map((file) => file.id);
    } else if (action === "browser.workflow.run" && staged.length) {
      // Several files for one playbook variable become one comma-separated
      // value: the bridge splits it and attaches every staged file.
      next.vars = { ...(params.vars && typeof params.vars === "object" ? params.vars : {}) };
      const idsByVar = new Map();
      staged.forEach((file) => {
        if (!file.var) return;
        const key = String(file.var);
        idsByVar.set(key, [...(idsByVar.get(key) || []), file.id]);
      });
      idsByVar.forEach((ids, key) => { next.vars[key] = ids.join(","); });
    }
    return { ok: true, params: next, staged };
  }

  // One page action runs several bridge commands; each gets an id of its own
  // under the connector request's, so a page that reloads attaches each to
  // the command it already started instead of all of them to the first.
  function stepOptions(options, step) {
    return { ...options, requestId: options.requestId ? `${options.requestId}:${step}` : "" };
  }

  function joinWorkspacePath(folder, name) {
    const base = String(folder || "").replace(/\\/g, "/").replace(/^\.?\/+/, "").replace(/\/+$/, "");
    if (!name) return base;
    return base ? `${base}/${name}` : String(name);
  }

  // Posts bytes to the assistant's workspace the way the Files panel does:
  // one multipart request with the target folder and the file.
  async function uploadToWorkspace(agentId, folder, blob, name) {
    const form = new FormData();
    form.append("path", folder);
    form.append("file", blob, name);
    let response;
    try {
      response = await fetchWithTimeout(`/a/${encodeURIComponent(agentId)}/api/server-files/upload`, { method: "POST", credentials: "same-origin", body: form }, STAGE_TIMEOUT_MS);
    } catch (error) {
      throw bridgeFailure("workspace_upload_failed", `Could not put ${name} into the workspace: ${error && error.name === "AbortError" ? "timed out" : String(error && error.message ? error.message : error)}.`);
    }
    let payload = null;
    try {
      payload = await response.json();
    } catch (_error) {
      payload = null;
    }
    if (!response.ok || !payload || payload.success !== true) {
      const detail = payload && (payload.error || payload.detail);
      throw bridgeFailure("workspace_upload_failed", `Could not put ${name} into the workspace (HTTP ${response.status})${detail ? `: ${typeof detail === "string" ? detail : JSON.stringify(detail)}` : ""}.`, response.status === 413 ? "The file is larger than this Portal's upload limit." : "");
    }
    return payload;
  }

  // files.to_workspace: a file on the member's computer, copied into the
  // assistant's workspace. The bridge offers it (files.send), the page reads
  // the bytes and uploads them.
  async function toWorkspace(agentId, params, options) {
    const path = String(params.path || "").trim();
    const folder = String(params.to || "").trim() || WORKSPACE_UPLOAD_FOLDER;
    if (!path) return { ok: false, error: { code: "invalid_args", message: "path is required: the file on the member's computer." } };
    if (!agentId) return { ok: false, error: { code: "workspace_upload_failed", message: "No assistant is selected on this page, so nothing can be put into its workspace." } };
    const offered = await runLocalBridge("files.send", { path }, stepOptions(options, "send"));
    if (!offered.ok) return offered;
    const file = asObject(asObject(offered.result).file);
    if (!file.id) return { ok: false, error: { code: "bridge_bad_response", message: "The local bridge offered no file to download." } };
    const name = String(file.name || path.split(/[\\/]/).pop() || "file");
    // The Portal's own upload limit is known to the page, so a file over it
    // is refused here instead of after it has been read and sent.
    const policy = typeof window.getChatUploadPolicy === "function" ? window.getChatUploadPolicy() : null;
    const maxMb = policy && Number(policy.maxUploadMb) > 0 ? Number(policy.maxUploadMb) : 0;
    if (maxMb && Number(file.bytes) > maxMb * 1024 * 1024) {
      return { ok: false, error: { code: "file_too_large", message: `${name} is larger than this Portal's upload limit (${maxMb} MB).` } };
    }
    try {
      const blob = await client().download(file.id);
      const saved = await uploadToWorkspace(agentId, folder, blob, name);
      // The path the assistant gets is the one it can use: relative to its
      // workspace, built from the folder that was asked for. What the upload
      // answers as target_path is where the server put the file on its own
      // disk, which is not that.
      // The workspace unpacks a zip on its own instead of storing it.
      if (saved.mode === "zip_extract") {
        return { ok: true, result: { path: joinWorkspacePath(folder, ""), name, bytes: Number(file.bytes) || blob.size || 0, extracted: true, extracted_count: Number(saved.extracted_count) || 0 } };
      }
      const storedName = String(saved.uploaded_filename || name);
      return { ok: true, result: { path: joinWorkspacePath(folder, storedName), name: storedName, bytes: Number(file.bytes) || blob.size || 0 } };
    } catch (error) {
      return { ok: false, error: errorOf(error, "workspace_upload_failed") };
    }
  }

  // files.from_workspace: workspace files, saved into a folder the member
  // authorised. The page pulls each one, stages it, and has the bridge move
  // it into place (files.save), which asks before it replaces a file.
  async function fromWorkspace(agentId, params, options) {
    const files = Array.isArray(params.files) ? params.files : [];
    const dir = String(params.dir || params.to || "").trim();
    if (!files.length) return { ok: false, error: { code: "invalid_args", message: "files is required: the workspace files to save." } };
    if (!dir) return { ok: false, error: { code: "invalid_args", message: "dir is required: the folder on the member's computer." } };
    if (!agentId) return { ok: false, error: { code: "file_fetch_failed", message: "No assistant is selected on this page, so its workspace files cannot be read." } };
    const outcome = await stageWorkspaceFiles(agentId, files, "files");
    if (!outcome.ok) return outcome;
    const saved = [];
    for (let index = 0; index < outcome.staged.length; index += 1) {
      const file = outcome.staged[index];
      const saveParams = { file_id: file.id, dir, name: String(file.name || "file") };
      if (params.overwrite === true) saveParams.overwrite = true;
      const result = await runLocalBridge("files.save", saveParams, stepOptions(options, `save:${index}`));
      if (!result.ok) {
        const error = { ...asObject(result.error) };
        // What was saved before the one that failed stays saved.
        if (saved.length && error.data === undefined) error.data = { files: saved };
        return { ok: false, error };
      }
      const data = asObject(result.result);
      saved.push({ path: String(data.path || ""), bytes: Number(data.bytes) || Number(file.bytes) || 0 });
    }
    return { ok: true, result: { files: saved } };
  }

  // ---- connector module ---------------------------------------------------------

  function forwardable(action) {
    return FORWARDED_JOB_COMMANDS.indexOf(action) >= 0 || FORWARDED_PREFIXES.some((prefix) => action.startsWith(prefix) && action.length > prefix.length);
  }

  // The job commands as the bridge takes them: the tool names a job by
  // job_id, and it follows the terminal's jobs and no others.
  function jobParams(action, params) {
    if (action === "job.list") return { capability: "terminal" };
    const next = {};
    const id = params.id !== undefined ? params.id : params.job_id;
    if (id !== undefined) next.id = String(id);
    ["rev", "offset", "wait_seconds"].forEach((key) => { if (params[key] !== undefined) next[key] = params[key]; });
    return next;
  }

  // The chat's title as the sessions panel shows it, for the bridge's audit
  // log and its confirmation: what a person recognises the chat by.
  function chatLabel(sessionId) {
    if (!sessionId) return "";
    try {
      // The rows are compared, not selected by id: an id is never made part
      // of a selector.
      const rows = Array.from(document.querySelectorAll(".sessions-item-main[data-session-id]"));
      const row = rows.find((candidate) => candidate.dataset && candidate.dataset.sessionId === String(sessionId));
      return row && row.dataset.sessionName ? String(row.dataset.sessionName).slice(0, 120) : "";
    } catch (_error) {
      return "";
    }
  }

  // The bridge's job travels with the result, so the assistant can ask after
  // a command that keeps running; with an error only while the job has not
  // ended (the page stopped waiting, the command did not stop).
  function withJob(outcome) {
    const job = outcome && outcome.job && outcome.job.id ? { id: String(outcome.job.id), state: String(outcome.job.state || "") } : null;
    if (!outcome) return { ok: false, error: { code: "bridge_error", message: "Unknown bridge failure." } };
    if (outcome.ok) {
      const result = outcome.result;
      if (job && result && typeof result === "object" && !Array.isArray(result) && !result.job) return { ok: true, result: { ...result, job } };
      return { ok: true, result };
    }
    return { ok: false, error: outcome.error };
  }

  const localBridgeModule = {
    type: LOCAL_BRIDGE_TYPE,
    probe: probeLocalBridge,
    async execute(request, context) {
      const action = String(request.action || "");
      if (!forwardable(action)) {
        return { ok: false, error: { code: "command_not_allowed", message: `The page does not forward ${action || "an empty action"} to the local bridge.`, hint: "Use an action of the browser, local_files or local_terminal tool." } };
      }
      const params = asObject(request.params);
      const agentId = String((context && context.agentId) || currentAgentId() || "");
      const sessionId = String((context && context.sessionId) || "");
      const requestId = String(request.id || request.request_id || "");
      const options = {
        requestId,
        timeoutSeconds: request.timeout_seconds,
        context: { agent_id: agentId, session_id: sessionId, label: chatLabel(sessionId) },
        onJob: (job) => trackJob(requestId, job),
      };
      // The window this assistant drives: the shared EFP window, or its own.
      if (action.startsWith("browser.")) options.session = bridgeSessionName(agentId);
      if (action === "files.to_workspace") return toWorkspace(agentId, params, options);
      if (action === "files.from_workspace") return fromWorkspace(agentId, params, options);
      if (action === "browser.page.upload" || action === "browser.workflow.run") {
        if (!agentId && Array.isArray(params.files) && params.files.length) {
          return { ok: false, error: { code: "file_fetch_failed", message: "No assistant is selected on this page, so its workspace files cannot be read." } };
        }
        const staged = await stageRequestFiles(agentId, action, params);
        if (!staged.ok) return staged;
        return withJob(await runLocalBridge(action, staged.params, options));
      }
      if (FORWARDED_JOB_COMMANDS.indexOf(action) >= 0) {
        // One answer, a job still running included: the tool asks again.
        const outcome = await runLocalBridge(action, jobParams(action, params), { ...options, requestId: "", follow: false, waitSeconds: Number(params.wait_seconds) || 0 });
        // The bridge answers a stop with how the command ended, which for a
        // command that was stopped is an error of its own ("stopped"). To
        // whoever asked for the stop that is the success: the job has ended,
        // and what it printed comes with it.
        if (action === "job.stop" && outcome && !outcome.ok && outcome.job && ["done", "failed", "stopped", "denied"].indexOf(String(outcome.job.state || "")) >= 0) {
          return { ok: true, result: { ...asObject(asObject(outcome.error).data), job: { id: String(outcome.job.id), state: String(outcome.job.state) } } };
        }
        return withJob(outcome);
      }
      // A program that keeps running (a server) answers as soon as it runs.
      if (action === "terminal.run" && params.background === true) options.background = true;
      return withJob(await runLocalBridge(action, params, options));
    },
  };

  // ---- dispatcher -----------------------------------------------------------

  function register(module) {
    if (module && module.type) modules.set(String(module.type), module);
  }

  async function respond(agentId, sessionId, requestId, outcome) {
    const body = {
      request_id: requestId,
      client_id: clientId(),
      ok: outcome && outcome.ok === true,
    };
    if (body.ok) {
      body.result = outcome.result === undefined ? {} : outcome.result;
    } else {
      body.error = (outcome && outcome.error) || { code: "bridge_error", message: "Unknown bridge failure." };
    }
    try {
      const { ok, status } = await requestJson(
        `/a/${encodeURIComponent(agentId)}/api/sessions/${encodeURIComponent(sessionId)}/connectors/respond`,
        { method: "POST", body: JSON.stringify(body) }
      );
      if (!ok && status !== 409) {
        console.warn("[connectors] respond failed", status);
      }
    } catch (error) {
      console.warn("[connectors] respond failed", error);
    }
  }

  function eventData(detail) {
    const event = detail && detail.event ? detail.event : {};
    const data = event.data && typeof event.data === "object" ? event.data : event;
    return { event, data };
  }

  // A request the chat page marks as replayed was sent to whoever watched the
  // run when it happened -- this very tab, maybe, before it was refreshed. It
  // runs again only while the runtime still waits for its answer; the bridge
  // then attaches it to the command the first run started (the request's id
  // travels with it), so nothing happens twice. A runtime that cannot say (no
  // such endpoint, not reachable) is taken at its word, as before.
  async function connectorRequestStillPending(agentId, sessionId, requestId) {
    try {
      const { ok, payload } = await requestJson(
        `/a/${encodeURIComponent(agentId)}/api/sessions/${encodeURIComponent(sessionId)}/connectors/pending`,
        { method: "GET" }
      );
      if (!ok || !payload || !Array.isArray(payload.requests)) return true;
      return payload.requests.some((item) => item && String(item.id || item.request_id || "") === requestId);
    } catch (_error) {
      return true;
    }
  }

  async function handleConnectorRequest(detail) {
    const { event, data } = eventData(detail);
    const request = data.connector_request || data.connectorRequest;
    if (!request || typeof request !== "object") return;
    const requestId = String(request.id || request.request_id || "");
    if (!requestId || state.handled.has(requestId)) return;
    const type = String(data.connector_type || request.connector_type || "");
    const module = modules.get(type);
    if (!module) return;
    const target = String(request.target_client_id || data.target_client_id || "");
    if (target && target !== clientId()) return;
    const sessionId = String(data.session_id || event.session_id || "");
    const agentId = String(detail.agentId || currentAgentId() || "");
    if (!sessionId || !agentId) return;
    state.handled.add(requestId);
    if (state.handled.size > 500) {
      const first = state.handled.values().next().value;
      state.handled.delete(first);
    }
    if (event.replayed && !(await connectorRequestStillPending(agentId, sessionId, requestId))) return;
    inFlight.set(requestId, new Map());
    let outcome;
    try {
      outcome = await module.execute(request, { agentId, sessionId });
    } catch (error) {
      outcome = { ok: false, error: { code: "bridge_exception", message: String(error && error.message ? error.message : error) } };
    } finally {
      inFlight.delete(requestId);
    }
    await respond(agentId, sessionId, requestId, outcome);
  }

  // The bridge jobs a connector request has under way, by the request's id:
  // job id -> its last state. Kept so that a request the runtime gave up on
  // does not leave its command behind.
  const inFlight = new Map();

  function trackJob(requestId, job) {
    const jobs = inFlight.get(requestId);
    if (jobs && job && job.id) jobs.set(String(job.id), String(job.state || ""));
  }

  // The runtime stopped waiting for a request (the member stopped the run, or
  // the tool ran out of time) while its command is still on the bridge. Nobody
  // will read that command's answer, and a confirmation card answered later
  // would run something no one is waiting for: the command is stopped.
  function abandonRequest(requestId) {
    const jobs = inFlight.get(String(requestId || ""));
    if (!jobs) return;
    jobs.forEach((jobState, jobId) => {
      if (["done", "failed", "stopped", "denied"].indexOf(jobState) >= 0) return;
      client().stopJob(jobId).catch(() => {});
    });
  }

  function handleConnectorResponded(detail) {
    const { data } = eventData(detail);
    if (data.ok !== false) return;
    const code = String(data.error_code || "");
    if (code !== "connector_timeout" && code !== "connector_cancelled") return;
    abandonRequest(data.connector_request_id || data.id);
  }

  // ---- confirmation card ---------------------------------------------------------
  //
  // A command that needs the member's say (a command line no rule allows, a
  // click with consequences, a file about to be replaced) stops on the bridge
  // and waits. The card under the chat shows what the bridge asks, in the
  // bridge's own words as plain text, with one button per answer it offers.
  // The click goes to the bridge's approvals route, which nothing an
  // assistant sends can reach; the card goes when the job moves on.

  const APPROVAL_BUTTONS = {
    once: { label: N_("Allow once"), primary: true },
    chat: { label: N_("Allow in this chat"), primary: false },
    always: { label: N_("Always allow"), primary: false },
  };

  function approvalRowId(id) {
    return `${APPROVAL_ROW_PREFIX}${String(id).replace(/[^A-Za-z0-9_-]/g, "-")}`;
  }

  function textNode(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    node.textContent = String(text == null ? "" : text);
    return node;
  }

  // The card, built node by node: nothing the bridge or the assistant wrote
  // is ever parsed as markup.
  function buildApprovalCard(entry) {
    const approval = entry.approval;
    const row = document.createElement("div");
    row.id = approvalRowId(approval.id);
    row.className = "message-row message-row-assistant portal-interactive-row portal-bridge-approval-row";
    row.dataset.bridgeApproval = String(approval.id);

    const card = document.createElement("div");
    card.className = "portal-interactive-card is-permission portal-bridge-approval";
    card.setAttribute("role", "group");
    card.setAttribute("aria-label", t("Confirmation needed on your computer"));

    const head = document.createElement("div");
    head.className = "portal-interactive-head";
    const icon = document.createElement("i");
    icon.setAttribute("data-lucide", "shield-question");
    icon.className = "w-4 h-4";
    head.append(icon, textNode("span", "", t("Confirmation needed on your computer")));

    const body = document.createElement("div");
    body.className = "portal-interactive-body";
    body.append(textNode("p", "portal-question-text", approval.title || t("The assistant wants to do something on your computer.")));
    if (approval.detail) body.append(textNode("pre", "portal-panel-pre portal-interactive-preview portal-bridge-approval-detail", String(approval.detail).slice(0, 4000)));
    const reasons = (Array.isArray(approval.reasons) ? approval.reasons : []).filter((reason) => typeof reason === "string" && reason.trim());
    if (reasons.length) {
      const list = document.createElement("ul");
      list.className = "portal-bridge-approval-reasons";
      reasons.slice(0, 8).forEach((reason) => list.append(textNode("li", "", reason)));
      body.append(list);
    }
    const offered = (Array.isArray(approval.remember) ? approval.remember : ["once"]).filter((value) => APPROVAL_BUTTONS[value]);
    if (!offered.length) offered.push("once");
    if (offered.indexOf("always") >= 0 && approval.rule) {
      const rule = document.createElement("p");
      rule.className = "portal-bridge-approval-rule";
      rule.append(textNode("span", "", t("Always allow adds this rule on your computer:")), document.createTextNode(" "), textNode("code", "", approval.rule));
      body.append(rule);
    }

    const actions = document.createElement("div");
    actions.className = "portal-interactive-actions";
    const deny = textNode("button", "portal-btn", t("Deny"));
    deny.type = "button";
    deny.dataset.bridgeApprovalDecision = "deny";
    actions.append(deny);
    // Least far-reaching answer last, where the primary button of a card sits.
    ["always", "chat", "once"].filter((value) => offered.indexOf(value) >= 0).forEach((value) => {
      const spec = APPROVAL_BUTTONS[value];
      const button = textNode("button", spec.primary ? "portal-btn is-primary" : "portal-btn", tv(spec.label));
      button.type = "button";
      button.dataset.bridgeApprovalDecision = "allow";
      button.dataset.bridgeApprovalRemember = value;
      actions.append(button);
    });

    // The line is there from the start, so a message does not move the card.
    const message = textNode("p", "portal-interactive-msg portal-bridge-approval-msg", "");
    message.dataset.interactiveMsg = "";
    message.setAttribute("role", "status");

    card.append(head, body, actions, message);
    row.append(card);
    return row;
  }

  // The card belongs to the chat the command was asked in.
  function approvalVisibleHere(entry) {
    const agent = String(currentAgentId() || "");
    const session = String(currentSessionId() || "");
    if (entry.agentId && agent && entry.agentId !== agent) return false;
    if (entry.sessionId && session && entry.sessionId !== session) return false;
    return true;
  }

  function mountApproval(entry) {
    const list = document.getElementById("message-list");
    const id = approvalRowId(entry.approval.id);
    const existing = document.getElementById(id);
    if (!list || !approvalVisibleHere(entry)) {
      if (existing) existing.remove();
      return false;
    }
    if (existing) return true;
    list.append(buildApprovalCard(entry));
    if (window.lucide && typeof window.lucide.createIcons === "function") {
      try {
        window.lucide.createIcons();
      } catch (_error) {
        /* icons are cosmetic */
      }
    }
    revealApproval();
    return true;
  }

  // Brings a card that has just appeared into view: it asks for a click, and
  // sits under the reply, below what the member was reading. The transcript
  // lays its rows out lazily, so the height the card adds is only known a
  // frame or two after it was put there; the list is pinned to its end again
  // then (a timer covers a tab whose frames are paused).
  function revealApproval() {
    const scroll = document.getElementById("message-scroll");
    if (!scroll) return;
    const pin = () => { scroll.scrollTop = scroll.scrollHeight; };
    pin();
    if (typeof window.requestAnimationFrame === "function") {
      window.requestAnimationFrame(() => {
        pin();
        window.requestAnimationFrame(pin);
      });
    }
    setTimeout(pin, 300);
  }

  function showApproval(shown) {
    const approval = shown && shown.approval;
    if (!approval || !approval.id) return;
    const context = asObject(shown.context || approval.context);
    const entry = { approval, job: shown.job || null, agentId: String(context.agent_id || ""), sessionId: String(context.session_id || "") };
    state.approvals.set(String(approval.id), entry);
    if (!mountApproval(entry) && typeof window.showToast === "function") {
      window.showToast(t("The local bridge is waiting for your confirmation in another chat."));
    }
  }

  function retireApproval(id) {
    state.approvals.delete(String(id));
    const row = document.getElementById(approvalRowId(id));
    if (row) row.remove();
  }

  // The transcript was drawn again (another chat, a reload of this one): the
  // cards of this chat go back under it, the others leave.
  function remountApprovals() {
    state.approvals.forEach((entry) => mountApproval(entry));
  }

  async function onApprovalClick(button) {
    const row = button.closest("[data-bridge-approval]");
    if (!row || row.dataset.busy === "1") return;
    const id = row.dataset.bridgeApproval;
    const decision = button.dataset.bridgeApprovalDecision === "allow" ? "allow" : "deny";
    const remember = button.dataset.bridgeApprovalRemember || "once";
    const message = row.querySelector("[data-interactive-msg]");
    row.dataset.busy = "1";
    const others = Array.from(row.querySelectorAll("button")).filter((other) => other !== button && !other.disabled);
    others.forEach((other) => { other.disabled = true; });
    const restore = busy(button, t("Sending…"));
    if (message) {
      message.textContent = "";
      message.classList.remove("is-error");
    }
    const outcome = await client().resolveApproval(id, decision, remember);
    if (outcome.ok) {
      retireApproval(id);
      return;
    }
    restore();
    others.forEach((other) => { other.disabled = false; });
    row.dataset.busy = "";
    const error = asObject(outcome.error);
    // The bridge answered it already (five minutes passed, or another tab did).
    if (error.code === "not_found" || error.code === "approval_not_pending") {
      retireApproval(id);
      return;
    }
    if (message) {
      message.textContent = t("The answer did not reach the local bridge: {error}", { error: String(error.message || error.code || t("unknown error")) });
      message.classList.add("is-error");
    }
  }

  // ---- composer pill ---------------------------------------------------------

  function toggleKey(agentId) {
    return `${TOGGLE_KEY_PREFIX}${agentId || "none"}`;
  }

  function toggleOn(agentId) {
    try {
      const stored = sessionStorage.getItem(toggleKey(agentId));
      if (stored === "on") return true;
      if (stored === "off") return false;
    } catch (_error) {
      /* storage unavailable */
    }
    return localBridgeConfig().auto_enable_in_new_chats;
  }

  function setToggle(agentId, on) {
    try {
      sessionStorage.setItem(toggleKey(agentId), on ? "on" : "off");
    } catch (_error) {
      /* storage unavailable */
    }
  }

  // ---- browser window per assistant ----------------------------------------
  //
  // An assistant drives the shared EFP window (the bridge's default session)
  // unless the member picks an own window for it in the panel behind the
  // arrow next to the composer's Local bridge pill: its browser commands then
  // name the session agent-<assistant id>, which the bridge creates on the
  // first command as a separate Chrome window and profile. Assistants with
  // own windows work at the same time without touching each other's tabs;
  // each window is signed in on its own. The choice is per assistant and per
  // browser (localStorage), since the windows live on this computer.

  function windowKey(agentId) {
    return `${WINDOW_KEY_PREFIX}${agentId || "none"}`;
  }

  function windowChoice(agentId) {
    if (!agentId) return WINDOW_SHARED;
    try {
      return localStorage.getItem(windowKey(agentId)) === WINDOW_OWN ? WINDOW_OWN : WINDOW_SHARED;
    } catch (_error) {
      return WINDOW_SHARED;
    }
  }

  function setWindowChoice(agentId, choice) {
    if (!agentId) return;
    try {
      if (choice === WINDOW_OWN) localStorage.setItem(windowKey(agentId), WINDOW_OWN);
      else localStorage.removeItem(windowKey(agentId));
    } catch (_error) {
      /* storage unavailable */
    }
  }

  // The bridge session an assistant's browser commands run in. A session
  // name holds letters, digits, dot, underscore, and hyphen; an assistant id
  // is a UUID, and anything else is made to fit.
  function bridgeSessionName(agentId) {
    if (!agentId || windowChoice(agentId) !== WINDOW_OWN) return DEFAULT_SESSION;
    const safe = String(agentId).replace(/[^A-Za-z0-9_.-]/g, "-");
    return `agent-${safe || "x"}`;
  }

  function toggleElements() {
    const button = document.getElementById(TOGGLE_ID);
    const text = document.getElementById(TOGGLE_TEXT_ID);
    const wrap = document.getElementById(WRAP_ID);
    const menu = document.getElementById(MENU_ID);
    const popover = document.getElementById(POPOVER_ID);
    return button ? { button, text, wrap, menu, popover } : null;
  }

  // The pill's look for one state. Its text is "Local bridge" whether the
  // bridge is on or off for the chat: the tint says which (aria-pressed for a
  // screen reader), as for the other composer pills. The text changes only
  // where a click does something other than switching: set the connector up,
  // start the bridge, connect it to this browser, replace an old one. `own`
  // says the assistant drives a browser window of its own, which shows as the
  // pill's icon (a window instead of the globe) and in the arrow's label, so
  // it is seen without opening the panel.
  function applyToggleView(view) {
    const elements = toggleElements();
    if (!elements) return;
    const { button, text, wrap, menu } = elements;
    // The wrap holds the arrow and the panel too, so hiding it hides all three.
    (wrap || button).classList.toggle("hidden", view.mode === "hidden");
    button.dataset.state = view.mode;
    button.setAttribute("aria-pressed", view.mode === "on" ? "true" : "false");
    button.classList.toggle("is-active", view.mode === "on");
    button.classList.toggle("is-muted", ["offline", "setup", "connect", "outdated"].indexOf(view.mode) >= 0 || Boolean(view.empty));
    button.title = view.title || "";
    if (text) text.textContent = view.label || t("Local bridge");
    const own = Boolean(view.own);
    button.querySelectorAll("[data-browser-icon]").forEach((icon) => {
      icon.classList.toggle("hidden", icon.dataset.browserIcon !== (own ? "own" : "shared"));
    });
    // The arrow is the pill's other half while there is a bridge to talk
    // about; until the connector is set up the pill is a single button.
    const allowed = popoverAllowed();
    if (menu) {
      menu.dataset.state = view.mode;
      menu.classList.toggle("hidden", !allowed);
      const windowLabel = own ? t("Browser window: own") : t("Browser window: shared");
      menu.title = windowLabel;
      menu.setAttribute("aria-label", windowLabel);
    }
    if (wrap) wrap.classList.toggle("has-menu", Boolean(menu) && allowed);
    if (!allowed) closeWindowPopover();
  }

  const CAPABILITY_LABELS = { browser: N_("Browser"), files: N_("Files"), terminal: N_("Terminal"), mobile: N_("Mobile recording") };

  async function renderToggle({ probe = true } = {}) {
    if (!toggleElements()) return;
    if (!state.featureEnabled || !isChromium()) {
      applyToggleView({ mode: "hidden" });
      return;
    }
    await loadConnectors();
    const agentId = currentAgentId();
    if (!agentId) {
      applyToggleView({ mode: "hidden" });
      return;
    }
    if (!localBridgeEnabled()) {
      applyToggleView({ mode: "setup", label: t("Set up local bridge"), title: t("Open Connectors to set up the local bridge.") });
      return;
    }
    // Which window the assistant drives shows on the pill (icon, arrow label)
    // in every state that has a bridge to talk about, on or off.
    const own = windowChoice(agentId) === WINDOW_OWN;
    if (!toggleOn(agentId)) {
      applyToggleView({ mode: "off", own, label: t("Local bridge"), title: t("The assistant does not use your computer in this chat. Click to switch on.") });
      renderWindowPopover(agentId);
      return;
    }
    const view = probe ? await probeLocalBridge() : bridgeView();
    if (view.state === "not_running") {
      applyToggleView({ mode: "offline", own, label: t("Start local bridge"), title: t("The local bridge is not running on this computer. Click to start it.") });
      renderWindowPopover(agentId);
      scheduleOfflineRecheck();
      return;
    }
    if (view.state === "outdated") {
      applyToggleView({ mode: "outdated", own, label: t("Update local bridge"), title: t("The local bridge on this computer is older than this Portal. Click to download the current one.") });
      renderWindowPopover(agentId);
      scheduleOfflineRecheck();
      return;
    }
    if (view.state === "not_paired") {
      applyToggleView({ mode: "connect", own, label: t("Connect local bridge"), title: t("The local bridge on this computer does not know this browser yet. Click to connect it.") });
      renderWindowPopover(agentId);
      // Another tab, or the Connectors panel, may connect it meanwhile.
      scheduleOfflineRecheck();
      return;
    }
    resetOfflineBackoff();
    const capabilities = assistantCapabilities();
    applyToggleView({
      mode: "on",
      own,
      empty: !capabilities.length,
      label: t("Local bridge"),
      title: capabilities.length
        ? t("The assistant can use your computer in this chat: {capabilities}. Click to switch off.", { capabilities: capabilities.map((name) => tv(CAPABILITY_LABELS[name])).join(", ") })
        : t("Nothing is switched on in the bridge settings on this computer, so the assistant cannot use it. The arrow opens them."),
    });
    renderWindowPopover(agentId);
  }

  // Schedules the next look for a bridge while the composer waits for one,
  // unless a look is already pending: a redraw while waiting leaves the wait
  // as it is. Each look waits twice as long as the one before, up to the
  // maximum. A look that comes due while the tab is hidden waits for the tab
  // instead (onTabVisible). Returns the wait it scheduled, 0 when a look was
  // already pending.
  function scheduleOfflineRecheck() {
    if (offlineRecheck) return 0;
    const delay = offlineRecheckDelay;
    offlineRecheckDelay = Math.min(offlineRecheckDelay * 2, OFFLINE_RECHECK_MAX_MS);
    offlineRecheck = window.setTimeout(() => {
      offlineRecheck = null;
      if (document.visibilityState !== "visible") {
        offlineRecheckPending = true;
        return;
      }
      recheckOffline();
    }, delay);
    return delay;
  }

  // Back to the short wait with no look pending: the member did something,
  // or the bridge answered, so the next offline redraw looks again soon.
  function resetOfflineBackoff() {
    window.clearTimeout(offlineRecheck);
    offlineRecheck = null;
    offlineRecheckPending = false;
    offlineRecheckDelay = OFFLINE_RECHECK_MS;
  }

  // A look while offline goes through the caches, so a tab that asked moments
  // ago serves this one; renderToggle schedules the next look when the
  // bridge is still missing.
  async function recheckOffline() {
    offlineRecheckPending = false;
    await probeLocalBridge();
    await renderToggle({ probe: false });
  }

  // The member is back at this tab: a bridge started, connected or replaced
  // meanwhile is wanted now, so a pending or long-scheduled look happens at
  // once, at the short wait. With the pill on, the bridge is asked again
  // too: the member may be coming back from its settings page, and what they
  // switched on there belongs in the next message.
  function onTabVisible() {
    const elements = toggleElements();
    if (!elements) return;
    const mode = elements.button.dataset.state;
    if (mode === "on") {
      probeLocalBridge({ force: true });
      return;
    }
    if (["offline", "outdated", "connect"].indexOf(mode) < 0) return;
    if (!offlineRecheckPending && !offlineRecheck) return;
    resetOfflineBackoff();
    recheckOffline();
  }

  // Probe now and redraw: for whoever starts or changes the bridge outside
  // the pill.
  async function refreshToggle() {
    resetOfflineBackoff();
    await probeLocalBridge({ force: true });
    await renderToggle({ probe: false });
  }

  async function onToggleClick() {
    const agentId = currentAgentId();
    const elements = toggleElements();
    if (!elements || !agentId) return;
    resetOfflineBackoff();
    const mode = elements.button.dataset.state;
    const own = windowChoice(agentId) === WINDOW_OWN;
    if (mode === "setup") {
      window.location.hash = "#/connectors/local_bridge";
      return;
    }
    if (mode === "outdated") {
      closeWindowPopover();
      window.location.hash = "#/connectors/local_bridge?step=1";
      return;
    }
    if (mode === "offline" || mode === "connect") {
      applyToggleView(mode === "offline"
        ? { mode, own, label: t("Starting…"), title: t("Starting the local bridge on this computer.") }
        : { mode, own, label: t("Connecting…"), title: t("Connecting the local bridge on this computer to this browser.") });
      const view = await ensureBrowserSession({ agentId });
      if (view.state !== "ready") {
        // The setup steps replace the chat; a panel left open would wait
        // there for the member's return.
        closeWindowPopover();
        window.location.hash = "#/connectors/local_bridge?step=2";
      }
      await renderToggle({ probe: false });
      return;
    }
    if (mode === "on") {
      setToggle(agentId, false);
    } else {
      setToggle(agentId, true);
    }
    await renderToggle({ probe: true });
  }

  // ---- bridge panel (the arrow next to the Local bridge pill) ---------------------

  // The panel has something to say once the connector is set up: what is
  // switched on on this computer, which window this assistant drives and
  // whether that window is open.
  function popoverAllowed() {
    const elements = toggleElements();
    if (!elements || !elements.popover) return false;
    const mode = elements.button.dataset.state;
    return ["on", "off", "offline", "connect", "outdated"].indexOf(mode) >= 0;
  }

  // One capability's line: whether it is on, and what that covers.
  function capabilityStatus(name, view) {
    if (view.state !== "ready") return { text: "–", tone: "" };
    const block = asObject(client().capability(name));
    if (block.enabled !== true) return { text: t("Off"), tone: "" };
    if (name === "files") {
      const count = Array.isArray(block.folders) ? block.folders.length : 0;
      return { text: tn(count, "On, {n} folder", "On, {n} folders"), tone: "ok" };
    }
    if (name === "terminal" && block.shell) return { text: t("On, {shell}", { shell: String(block.shell) }), tone: "ok" };
    return { text: t("On"), tone: "ok" };
  }

  // Fills every [data-bridge-capability-state="<name>"] under `root`.
  function renderCapabilityLines(root, view) {
    root.querySelectorAll("[data-bridge-capability-state]").forEach((node) => {
      const status = capabilityStatus(node.dataset.bridgeCapabilityState, view);
      node.textContent = status.text;
      node.dataset.tone = status.tone;
    });
  }

  // The link to the bridge's own settings page, on this computer: there, not
  // here, the member switches things on and off.
  function renderSettingsLinks(root, view) {
    root.querySelectorAll("[data-bridge-settings-link]").forEach((link) => {
      const url = view.state === "ready" ? String(view.settingsUrl || "") : "";
      if (url) {
        link.setAttribute("href", url);
        link.removeAttribute("aria-disabled");
      } else {
        link.removeAttribute("href");
        link.setAttribute("aria-disabled", "true");
      }
      link.classList.toggle("is-disabled", !url);
    });
  }

  function renderWindowPopover(agentId) {
    const elements = toggleElements();
    if (!elements || !elements.popover) return;
    const { popover } = elements;
    const choice = windowChoice(agentId);
    popover.querySelectorAll('input[name="composer-browser-window"]').forEach((input) => {
      input.checked = input.value === choice;
    });
    const view = bridgeView();
    renderCapabilityLines(popover, view);
    renderSettingsLinks(popover, view);
    const session = bridgeSessionName(agentId);
    const browserOn = client().capabilityOn("browser");
    const alive = sessionAliveFor(session);
    let text;
    let tone = "";
    if (view.state === "not_running") {
      text = t("Local bridge not running");
    } else if (view.state === "outdated") {
      text = t("Local bridge needs an update");
    } else if (view.state === "not_paired") {
      text = t("Local bridge not connected to this browser");
    } else if (!browserOn) {
      text = t("Browser is switched off in the bridge settings");
    } else if (alive) {
      const entry = client().browserSessions()[session];
      text = tn(entry ? entry.tabCount : 0, "Window open ({n} tab)", "Window open ({n} tabs)");
      tone = "ok";
    } else {
      text = choice === WINDOW_OWN ? t("Window not open yet") : t("Window closed");
    }
    const stateNode = popover.querySelector("[data-browser-window-state]");
    if (stateNode) {
      stateNode.textContent = text;
      stateNode.dataset.tone = tone;
    }
    const openButton = popover.querySelector("[data-browser-window-open]");
    if (openButton) openButton.classList.toggle("hidden", view.state !== "ready" || !browserOn || alive);
  }

  function windowPopoverOpen() {
    const elements = toggleElements();
    return Boolean(elements && elements.popover && !elements.popover.classList.contains("hidden"));
  }

  // Opens the panel with its radios on the current choice. With `focus` (the
  // arrow was pressed from the keyboard) the chosen radio takes focus, so the
  // arrow keys move the choice; a click leaves focus where it is, like the
  // Run settings panel next to it.
  function openWindowPopover({ focus = false } = {}) {
    const elements = toggleElements();
    if (!popoverAllowed()) return;
    renderWindowPopover(currentAgentId());
    elements.popover.classList.remove("hidden");
    if (elements.menu) elements.menu.setAttribute("aria-expanded", "true");
    if (focus) {
      const checked = elements.popover.querySelector('input[name="composer-browser-window"]:checked');
      if (checked) checked.focus();
    }
    // What is switched on may have changed since the last look (the member
    // was just on the bridge's settings page): ask, and draw it again.
    probeLocalBridge({ force: true }).then(() => {
      if (windowPopoverOpen()) renderWindowPopover(currentAgentId());
    });
  }

  function closeWindowPopover() {
    const elements = toggleElements();
    if (!elements || !elements.popover) return;
    elements.popover.classList.add("hidden");
    if (elements.menu) elements.menu.setAttribute("aria-expanded", "false");
  }

  function toggleWindowPopover(options) {
    if (windowPopoverOpen()) closeWindowPopover();
    else openWindowPopover(options);
  }

  async function onWindowChoice(choice) {
    const agentId = currentAgentId();
    if (!agentId) return;
    const own = choice === WINDOW_OWN;
    setWindowChoice(agentId, own ? WINDOW_OWN : WINDOW_SHARED);
    resetOfflineBackoff();
    await renderToggle({ probe: false });
    // An own window picked while the bridge is on for this chat is opened
    // now, so the member can sign in there before the assistant needs it.
    if (own && toggleOn(agentId) && client().capabilityOn("browser") && !sessionAliveFor(bridgeSessionName(agentId))) {
      await openAssistantWindow();
    }
  }

  async function openAssistantWindow() {
    const agentId = currentAgentId();
    const elements = toggleElements();
    if (!agentId || !elements || !elements.popover) return;
    const stateNode = elements.popover.querySelector("[data-browser-window-state]");
    const restore = busy(elements.popover.querySelector("[data-browser-window-open]"), t("Opening…"));
    if (stateNode) {
      stateNode.textContent = t("Opening window…");
      stateNode.dataset.tone = "";
    }
    const view = await ensureBrowserSession({ agentId });
    restore();
    await renderToggle({ probe: false });
    if (view.error && stateNode) {
      const error = view.error;
      stateNode.textContent = troubleshootFor(error) || String(error.message || error.code || t("The window could not be opened."));
      stateNode.dataset.tone = "warn";
    }
  }

  // The panel opens and closes by a click on the arrow (Enter and Space on
  // it included), closes on a click anywhere else, on Escape, and when focus
  // leaves it, and never opens on hover or focus alone: a pointer crossing
  // the toolbar or a Tab through the composer shows nothing.
  function bindWindowPopover() {
    const elements = toggleElements();
    if (!elements || !elements.wrap || !elements.popover || !elements.menu || elements.wrap.dataset.popoverBound === "1") return;
    const { wrap, popover, menu } = elements;
    wrap.dataset.popoverBound = "1";
    menu.addEventListener("click", (event) => {
      event.preventDefault();
      // A click's detail counts mouse clicks; Enter and Space report 0.
      toggleWindowPopover({ focus: event.detail === 0 });
    });
    document.addEventListener("mousedown", (event) => {
      if (windowPopoverOpen() && !wrap.contains(event.target)) closeWindowPopover();
    });
    wrap.addEventListener("focusout", (event) => {
      if (event.relatedTarget && !wrap.contains(event.relatedTarget)) closeWindowPopover();
    });
    wrap.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        if (!windowPopoverOpen()) return;
        event.preventDefault();
        closeWindowPopover();
        menu.focus();
        return;
      }
      // The panel sits inside the chat form, where Enter on a radio would
      // submit the draft (Chrome's implicit submission); it picks the window
      // instead. Enter on the panel's Open window button is the button's own.
      if (event.key === "Enter" && popover.contains(event.target)) {
        const input = event.target.closest('input[name="composer-browser-window"]');
        if (!input) return;
        event.preventDefault();
        if (!input.checked) {
          input.checked = true;
          onWindowChoice(input.value);
        }
      }
    });
    popover.addEventListener("change", (event) => {
      const input = event.target.closest('input[name="composer-browser-window"]');
      if (input) onWindowChoice(input.value);
    });
    popover.addEventListener("click", (event) => {
      // A settings link with nowhere to go (no bridge to open it on).
      const settings = event.target.closest("[data-bridge-settings-link]");
      if (settings && settings.getAttribute("aria-disabled") === "true") {
        event.preventDefault();
        return;
      }
      const open = event.target.closest("[data-browser-window-open]");
      if (!open) return;
      event.preventDefault();
      openAssistantWindow();
    });
  }

  // What the assistant needs to address the member's computer: its system,
  // the default shell and home when the terminal is on, the authorised
  // folders when files are on. All of it is what /ping said.
  function computerHint(view, capabilities) {
    const computer = {};
    if (view.os) computer.os = String(view.os);
    if (capabilities.indexOf("terminal") >= 0) {
      const terminal = asObject(client().capability("terminal"));
      if (terminal.shell) computer.shell = String(terminal.shell);
      if (terminal.home) computer.home = String(terminal.home);
    }
    if (capabilities.indexOf("files") >= 0) {
      const folders = asObject(client().capability("files")).folders;
      computer.folders = (Array.isArray(folders) ? folders : [])
        .filter((folder) => folder && typeof folder === "object" && folder.path)
        .slice(0, 32)
        .map((folder) => ({ path: String(folder.path), access: folder.access === "write" ? "write" : "read" }));
    }
    return computer;
  }

  // The top-level `connectors` hint of a chat post: this tab, and what is
  // switched on on the member's computer as the last probe read it. Nothing
  // is sent while the pill is off, the bridge cannot be driven, or nothing
  // an assistant could use is switched on there.
  function chatRequestConnectors(agentId) {
    const agent = agentId || currentAgentId();
    if (!state.featureEnabled || !agent || !isChromium()) return null;
    if (!localBridgeEnabled() || !toggleOn(agent)) return null;
    const view = bridgeView();
    if (view.state !== "ready") return null;
    const capabilities = assistantCapabilities();
    if (!capabilities.length) return null;
    return {
      [LOCAL_BRIDGE_TYPE]: { client_id: clientId(), protocol_version: PROTOCOL_VERSION, capabilities, computer: computerHint(view, capabilities) },
    };
  }

  // ---- connector panel (Connectors > Local bridge) --------------------------

  function panelStatus(root, key, text, tone) {
    const node = root.querySelector(`[data-connector-status="${key}"]`);
    if (!node) return;
    node.textContent = text;
    node.dataset.tone = tone || "";
  }

  function setPanelResult(root, key, html, tone) {
    const node = root.querySelector(`[data-connector-result="${key}"]`);
    if (!node) return;
    node.innerHTML = html;
    node.className = `portal-inline-state${tone ? ` is-${tone}` : ""}`;
    node.classList.toggle("hidden", !html);
  }

  function panelPort(root) {
    return Number(root.querySelector('[data-connector-field="preferred_port"]')?.value) || undefined;
  }

  // The start link and, for where the link is blocked, the same link as a
  // command to run by hand. Both carry this browser's pairing key.
  function renderPanelLaunch(root, view) {
    const options = launchOptions(view.state === "not_paired" ? view.port : panelPort(root));
    const launchLink = root.querySelector("[data-connector-launch-link]");
    if (launchLink) launchLink.href = client().startLink(options);
    const label = root.querySelector("[data-connector-launch-label]");
    // A running bridge that does not know this browser is connected, not started.
    if (label) label.textContent = view.state === "not_paired" ? t("Connect") : t("Start bridge");
    const command = root.querySelector("[data-connector-launch-command]");
    if (command) command.textContent = client().launchCommand(options);
  }

  async function refreshPanelStatus(root, { force = true } = {}) {
    panelStatus(root, "bridge", t("checking…"), "");
    const view = await probeLocalBridge({ force });
    let bridgeStatus = t("not detected");
    let bridgeTone = "warn";
    if (view.state === "ready") {
      bridgeStatus = view.version
        ? t("running on port {port} (v{version})", { port: view.port, version: view.version })
        : t("running on port {port}", { port: view.port });
      bridgeTone = "ok";
    } else if (view.state === "not_paired") {
      bridgeStatus = t("running on port {port}, not connected to this browser yet (click Connect in step 2)", { port: view.port });
    } else if (view.state === "outdated") {
      bridgeStatus = view.version
        ? t("version {version} on port {port} is older than this Portal (download it again in step 1)", { port: view.port, version: view.version })
        : t("the bridge on port {port} is older than this Portal (download it again in step 1)", { port: view.port });
    }
    panelStatus(root, "bridge", bridgeStatus, bridgeTone);
    const browserOn = client().capabilityOn("browser");
    let sessionStatus = "–";
    if (view.state === "ready" && browserOn) {
      sessionStatus = view.sessionAlive
        ? tn(view.tabCount || 0, "Chrome window open ({n} tab)", "Chrome window open ({n} tabs)")
        : t("Chrome window closed (Start bridge reopens it)");
    }
    panelStatus(root, "session", sessionStatus, view.sessionAlive ? "ok" : "");
    renderCapabilityLines(root, view);
    renderSettingsLinks(root, view);
    renderPanelLaunch(root, view);
    const mobile = MOBILE_STATUS[mobileState(view)];
    panelStatus(root, "mobile", tv(mobile.short), mobile.tone);
    panelStatus(root, "mobile-detail", tv(mobile.detail), mobile.tone);
    root.querySelectorAll("[data-connector-step]").forEach((section) => {
      const step = section.dataset.connectorStep;
      // Step 2 is done with a bridge this browser can drive, step 3 once
      // something an assistant can use is switched on there; step 4 is the
      // chats (tested and switched on), step 5 mobile recording (switched on
      // on this computer, with mobile-auto next to the bridge).
      const done = (step === "2" && view.state === "ready")
        || (step === "3" && view.state === "ready" && assistantCapabilities().length > 0)
        || (step === "4" && root.dataset.lastVerified && root.dataset.enabled === "true")
        || (step === "5" && mobileState(view) === "ready");
      section.classList.toggle("is-done", Boolean(done));
    });
    return view;
  }

  // The short and detail texts are catalogue keys (N_), shown through tv().
  const MOBILE_STATUS = {
    "": { short: "–", tone: "", detail: N_("Start the bridge (step 2) to check.") },
    ready: { short: N_("ready"), tone: "ok", detail: N_("Ready. Add your BrowserStack username and access key under Connectors → BrowserStack, then choose Recording in an assistant's chat.") },
    off: { short: N_("switched off"), tone: "warn", detail: N_("Mobile recording is switched off in the bridge settings on this computer. Open Bridge settings above and switch it on.") },
    no_mobile_auto: { short: N_("mobile-auto missing"), tone: "warn", detail: N_("mobile-auto is not next to the bridge. Unzip the whole package again (step 1) into the same folder, then start the bridge again.") },
  };

  // What the panel tells the member next to a failed test or start; the
  // bridge's own error code and message stay as they are.
  function troubleshootFor(error) {
    const code = String((error && error.code) || "");
    if (code === "bridge_unreachable" || code === "bridge_timeout") {
      return t("The bridge is not running. Go back to step 2 and start it; if you just installed it, allow the efp-bridge link when Chrome asks.");
    }
    if (code === "bridge_not_paired" || code === "not_paired") {
      return t("The bridge runs but does not know this browser. Click Connect in step 2 and allow the efp-bridge link; where the link is blocked, run the command shown under it.");
    }
    if (code === "bridge_outdated") {
      return t("Your bridge is older than this Portal. Download the bridge again (step 1), run the installer once more, and start it again.");
    }
    if (code === "capability_disabled") {
      return t("That is switched off in the bridge settings on this computer. Open Bridge settings and switch it on.");
    }
    if (code === "devtools_unavailable") {
      return t("Chrome refused to expose its DevTools port. Check that the RemoteDebuggingAllowed policy is not set to false in chrome://policy.");
    }
    if (code === "origin_denied") {
      return t("The bridge was started for a different Portal address. Restart it with --origin {origin}.", { origin: portalOrigin() });
    }
    if (code === "command_not_allowed") {
      return t("Your bridge is older than this Portal. Download the bridge again (step 1) and run the installer once more.");
    }
    if (code === "browser_not_found") {
      return t("No Chrome, Edge, or Chromium was found on this PC. Install Chrome, then click Start bridge again.");
    }
    if (code === "session_not_running" || code === "session_not_found") {
      return t("The EFP browser window is closed. Click Start bridge to reopen it.");
    }
    if (code === "session_busy") {
      return t("Another browser command was still running. Wait a moment and test again.");
    }
    return "";
  }

  async function runPanelTest(root) {
    setPanelResult(root, "test", esc(t("Testing the bridge…")), "");
    const view = await refreshPanelStatus(root, { force: true });
    if (view.state !== "ready") {
      const code = view.state === "outdated" ? "bridge_outdated" : view.state === "not_paired" ? "bridge_not_paired" : "bridge_unreachable";
      const headline = view.state === "not_running" ? t("Bridge not detected.") : view.state === "outdated" ? t("Bridge too old.") : t("Bridge not connected.");
      setPanelResult(root, "test", `<strong>${esc(headline)}</strong> ${esc(troubleshootFor({ code }))}`, "error");
      await recordVerification(root, false, { reason: code });
      return;
    }
    if (!client().capabilityOn("browser")) {
      // No window to list: a bridge this browser can drive is the whole test.
      const reached = view.version
        ? t("Bridge v{version} on port {port}. The browser is switched off in its settings on this computer, so there is no window to list.", { version: view.version, port: view.port })
        : t("Bridge on port {port}. The browser is switched off in its settings on this computer, so there is no window to list.", { port: view.port });
      setPanelResult(root, "test", `<strong>${esc(t("Connected."))}</strong> ${esc(reached)}`, "success");
      await recordVerification(root, true, { version: view.version, port: view.port, browser: false });
      return;
    }
    const outcome = await runLocalBridge("browser.tab.list", {}, { timeoutSeconds: 20 });
    if (!outcome.ok) {
      const error = outcome.error || {};
      const hint = troubleshootFor(error) || String(error.hint || "");
      setPanelResult(root, "test", `<strong>${esc(t("Test failed:"))}</strong> ${esc(error.code || "error")} ${esc(error.message || "")}${hint ? `<br>${esc(hint)}` : ""}`, "error");
      await recordVerification(root, false, { code: error.code || "error" });
      return;
    }
    const tabs = outcome.result && Array.isArray(outcome.result.tabs) ? outcome.result.tabs : [];
    const rows = tabs.slice(0, 12).map((tab) => `<li>${tab.active ? "▶ " : ""}${esc(tab.title || t("(untitled)"))} <small>${esc(tab.url || "")}</small></li>`).join("");
    const summary = tn(
      tabs.length,
      "Bridge v{version} on port {port}; {n} tab in your EFP browser window.",
      "Bridge v{version} on port {port}; {n} tabs in your EFP browser window.",
      { version: view.version || "?", port: view.port }
    );
    setPanelResult(
      root,
      "test",
      `<strong>${esc(t("Connected."))}</strong> ${esc(summary)}${rows ? `<ul class="portal-connector-tab-list">${rows}</ul>` : ""}`,
      "success"
    );
    await recordVerification(root, true, { version: view.version, port: view.port, tab_count: tabs.length });
  }

  async function recordVerification(root, ok, details) {
    const type = root.dataset.connectorType || LOCAL_BRIDGE_TYPE;
    try {
      const { ok: saved, payload } = await requestJson(`/api/connectors/${encodeURIComponent(type)}/verify`, {
        method: "POST",
        body: JSON.stringify({ ok, details: details || {} }),
      });
      if (saved && ok) {
        const at = payload && payload.last_verified_at ? payload.last_verified_at : new Date().toISOString();
        root.dataset.lastVerified = at;
        panelStatus(root, "verified", at.replace("T", " ").slice(0, 19), "ok");
      }
    } catch (_error) {
      /* verification record is best-effort */
    }
  }

  async function savePanelSettings(root) {
    const type = root.dataset.connectorType || LOCAL_BRIDGE_TYPE;
    const enabled = Boolean(root.querySelector('[data-connector-field="enabled"]')?.checked);
    const autoEnable = Boolean(root.querySelector('[data-connector-field="auto_enable_in_new_chats"]')?.checked);
    const preferredPort = panelPort(root) || DEFAULT_PORT;
    setPanelResult(root, "save", esc(t("Saving…")), "");
    const { ok, payload } = await requestJson(`/api/connectors/${encodeURIComponent(type)}`, {
      method: "PUT",
      body: JSON.stringify({ enabled, config: { auto_enable_in_new_chats: autoEnable, preferred_port: preferredPort } }),
    });
    if (!ok) {
      const detail = payload && (payload.detail || payload.error) ? (payload.detail || payload.error) : t("Save failed.");
      setPanelResult(root, "save", esc(typeof detail === "string" ? detail : JSON.stringify(detail)), "error");
      return;
    }
    root.dataset.enabled = enabled ? "true" : "false";
    setPanelResult(root, "save", esc(enabled ? t("Saved. New chats can use the local bridge.") : t("Saved. Assistants will not use the local bridge.")), "success");
    await loadConnectors({ force: true });
    await refreshPanelStatus(root, { force: false });
    await renderToggle({ probe: false });
    document.dispatchEvent(new CustomEvent("portal:connectors-changed", { detail: { type, enabled } }));
  }

  // Which bridge package fits this browser's system. The server picks from the
  // User-Agent, where a Mac reads as Intel even on Apple silicon; client hints
  // name the CPU, so the primary download link is corrected here. Returns ""
  // when nothing better than the server's choice is known.
  async function detectDownloadPlatform() {
    const uaData = navigator.userAgentData;
    let os = uaData && uaData.platform ? String(uaData.platform) : "";
    let arch = "";
    if (uaData && typeof uaData.getHighEntropyValues === "function") {
      try {
        const hints = await uaData.getHighEntropyValues(["architecture", "platform"]);
        os = String(hints.platform || os);
        arch = String(hints.architecture || "");
      } catch (_error) {
        arch = "";
      }
    }
    const ua = navigator.userAgent || "";
    const source = os || ua;
    const family = /windows/i.test(source) ? "windows" : /mac/i.test(source) ? "darwin" : /linux|x11|cros/i.test(source) ? "linux" : "";
    if (!family) return "";
    if (!arch) {
      if (family === "darwin") return "";
      return `${family}-${/aarch64|arm64/i.test(ua) ? "arm64" : "amd64"}`;
    }
    return `${family}-${/arm/i.test(arch) ? "arm64" : "amd64"}`;
  }

  async function refineDownloadLink(root) {
    const primary = root.querySelector("[data-connector-download-primary]");
    if (!primary) return;
    const platform = await detectDownloadPlatform();
    if (!platform || primary.dataset.platform === platform) return;
    const match = root.querySelector(`[data-connector-download][data-platform="${platform}"]`);
    if (!match) return;
    primary.href = match.href;
    primary.dataset.platform = platform;
    const label = primary.querySelector("[data-connector-download-label]");
    if (label) label.textContent = t("Download for {platform}", { platform: match.dataset.label || platform });
  }

  // Start bridge, or Connect: the link starts a bridge that is not running
  // and hands a running one this browser's key, then the EFP window opens
  // where the browser is switched on.
  async function runPanelLaunch(root) {
    setPanelResult(root, "launch", esc(t("Starting the bridge… allow the efp-bridge link if Chrome asks.")), "");
    const view = await ensureBrowserSession({ port: panelPort(root) });
    // The markup around a sentence's words is built here and passed in as
    // a placeholder, so each sentence stays one catalogue key.
    const running = `<strong>${esc(t("Bridge is running"))}</strong>`;
    if (view.state === "ready" && view.sessionAlive) {
      setPanelResult(root, "launch", t("{running} on port {port} and the EFP browser window is open. Test it under In your chats below.", { running, port: esc(view.port) }), "success");
    } else if (view.state === "ready" && view.browserOff) {
      setPanelResult(root, "launch", t("{running} on port {port}. The browser is switched off in its settings on this computer, so no window opened.", { running, port: esc(view.port) }), "success");
    } else if (view.state === "ready") {
      const error = view.error || {};
      const hint = troubleshootFor(error) || String(error.hint || "");
      const failure = `${esc(error.code || "error")} ${esc(error.message || "")}`;
      setPanelResult(root, "launch", `${t("{running} on port {port}, but its Chrome window did not open: {error}", { running, port: esc(view.port), error: failure })}${hint ? `<br>${esc(hint)}` : ""}`, "error");
    } else if (view.state === "not_paired") {
      setPanelResult(root, "launch", `<strong>${esc(t("The bridge runs but is not connected to this browser yet."))}</strong> ${esc(t("If Chrome asked about the efp-bridge link, allow it and click Connect again. Where the link is blocked, run the command shown below in a terminal on this computer."))}`, "error");
    } else if (view.state === "outdated") {
      setPanelResult(root, "launch", `<strong>${esc(t("Bridge too old."))}</strong> ${esc(troubleshootFor({ code: "bridge_outdated" }))}`, "error");
    } else {
      const notDetected = `<strong>${esc(t("Bridge not detected yet."))}</strong>`;
      const logPath = "<code>.efp/bridge/logs/bridge.log</code>";
      setPanelResult(root, "launch", `${notDetected} ${t("If nothing happened, the protocol link is not registered: run install-bridge.cmd (Windows) or install-bridge.sh (macOS, Linux) from the unzipped folder, then try again. If it did start, the launcher writes what happened to {log} in your home folder; a bridge left running for a different Portal address is refused there by name.", { log: logPath })}`, "error");
    }
    await refreshPanelStatus(root, { force: false });
    await renderToggle({ probe: false });
  }

  async function copyPanelCommand(root, button) {
    const command = root.querySelector("[data-connector-launch-command]");
    const text = command ? String(command.textContent || "") : "";
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      button.classList.add("is-copied");
      window.setTimeout(() => button.classList.remove("is-copied"), 1200);
    } catch (_error) {
      // No clipboard here: the command is selected for the member to copy.
      const range = document.createRange();
      range.selectNodeContents(command);
      const selection = window.getSelection();
      if (selection) {
        selection.removeAllRanges();
        selection.addRange(range);
      }
    }
  }

  function initPanel(rootElement) {
    const root = rootElement || document.getElementById(PANEL_ROOT_ID);
    if (!root || root.dataset.connectorsBound === "1") return;
    root.dataset.connectorsBound = "1";
    const originNodes = root.querySelectorAll("[data-connector-origin]");
    originNodes.forEach((node) => { node.textContent = portalOrigin(); });
    renderPanelLaunch(root, bridgeView());
    refineDownloadLink(root);

    root.addEventListener("click", async (event) => {
      const actionNode = event.target.closest("[data-connector-action]");
      if (!actionNode) {
        const settings = event.target.closest("[data-bridge-settings-link]");
        if (settings && settings.getAttribute("aria-disabled") === "true") event.preventDefault();
        return;
      }
      const action = actionNode.dataset.connectorAction;
      // The button that was pressed turns while its action runs and keeps
      // its size, so nothing beside it moves; a second press while it turns
      // (the start link is an anchor, which cannot be disabled) does nothing.
      if (actionNode.classList.contains("is-busy")) {
        event.preventDefault();
        return;
      }
      if (action === "launch") {
        event.preventDefault();
        const restore = busy(actionNode, t("Starting…"));
        try {
          await runPanelLaunch(root);
        } finally {
          restore();
          // The button is back with the words it had; what it should say
          // now (Start bridge, or Connect) follows the bridge's state.
          renderPanelLaunch(root, bridgeView());
        }
      } else if (action === "test") {
        event.preventDefault();
        const restore = busy(actionNode, t("Testing…"));
        try {
          await runPanelTest(root);
          await renderToggle({ probe: false });
        } finally {
          restore();
        }
      } else if (action === "refresh") {
        event.preventDefault();
        const restore = busy(actionNode, t("Checking…"));
        try {
          await refreshPanelStatus(root, { force: true });
        } finally {
          restore();
        }
      } else if (action === "save") {
        event.preventDefault();
        const restore = busy(actionNode, t("Saving…"));
        try {
          await savePanelSettings(root);
        } finally {
          restore();
        }
      } else if (action === "copy-command") {
        event.preventDefault();
        await copyPanelCommand(root, actionNode);
      }
    });
    root.querySelectorAll("[data-connector-field]").forEach((field) => {
      field.addEventListener("change", () => {
        const saveButton = root.querySelector('[data-connector-action="save"]');
        if (saveButton) saveButton.classList.add("is-dirty");
        // The start link and the by-hand command name the port.
        if (field.dataset.connectorField === "preferred_port") renderPanelLaunch(root, bridgeView());
      });
    });
    const params = new URLSearchParams((window.location.hash.split("?")[1] || ""));
    const step = params.get("step");
    if (step) {
      const section = root.querySelector(`[data-connector-step="${step}"]`);
      if (section) section.scrollIntoView({ block: "start", behavior: "smooth" });
    }
    if (window.lucide && typeof window.lucide.createIcons === "function") {
      try {
        window.lucide.createIcons();
      } catch (_error) {
        /* icons are cosmetic */
      }
    }
    refreshPanelStatus(root, { force: true });
  }

  // ---- wiring -----------------------------------------------------------------

  function bind() {
    if (!client()) {
      console.warn("[connectors] bridge_client.js is not loaded; the local bridge is unavailable on this page");
      return;
    }
    register(localBridgeModule);
    bindWindowPopover();
    client().setApprovalHandler({ show: showApproval, retire: retireApproval });
    // Whoever probes (this pill, the Connectors panel, the Mobile testing
    // panel) and sees the bridge appear, go away, pair, or change what is
    // switched on, the pill follows.
    client().onChange(() => {
      if (toggleElements()) renderToggle({ probe: false });
    });
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") onTabVisible();
    });
    window.addEventListener("focus", onTabVisible);
    document.addEventListener("portal:runtime-event", (browserEvent) => {
      const detail = browserEvent.detail || {};
      const type = String(detail.event?.type || "");
      if (type === "connector.responded") {
        handleConnectorResponded(detail);
        return;
      }
      if (type !== "connector.request") return;
      handleConnectorRequest(detail);
    });
    document.addEventListener("click", (event) => {
      const decision = event.target.closest("[data-bridge-approval-decision]");
      if (decision) {
        event.preventDefault();
        onApprovalClick(decision);
        return;
      }
      const button = event.target.closest(`#${TOGGLE_ID}`);
      if (!button) return;
      event.preventDefault();
      onToggleClick();
    });
    document.addEventListener("portal:agent-selected", () => {
      // A panel left open belongs to the assistant just left.
      closeWindowPopover();
      resetOfflineBackoff();
      renderToggle({ probe: true });
      remountApprovals();
    });
    document.addEventListener("portal:history-rendered", () => {
      renderToggle({ probe: false });
      remountApprovals();
    });
    document.addEventListener("portal:connectors-changed", (browserEvent) => {
      // Our own save already refreshed; only react to changes made elsewhere.
      if (browserEvent.detail && browserEvent.detail.type) return;
      resetOfflineBackoff();
      loadConnectors({ force: true }).then(() => renderToggle({ probe: true }));
    });
    document.addEventListener("htmx:afterSwap", (event) => {
      const root = event.target && event.target.querySelector ? event.target.querySelector(`#${PANEL_ROOT_ID}`) : null;
      if (root) initPanel(root);
    });
    window.portalConnectors = {
      register,
      clientId,
      loadConnectors,
      probeLocalBridge,
      runLocalBridge,
      stageRequestFiles,
      workspaceFileUrl,
      ensureBrowserSession,
      windowChoice,
      setWindowChoice,
      bridgeSessionName,
      sessionAliveFor,
      chatRequestConnectors,
      renderToggle,
      refreshToggle,
      initPanel,
      protocolVersion: PROTOCOL_VERSION,
    };
    loadConnectors().then(() => renderToggle({ probe: true }));
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind, { once: true });
  } else {
    bind();
  }
})();
