/**
 * The page's client for the EFP local bridge (efp-bridge on 127.0.0.1).
 *
 * This is the only code in the Portal that calls the bridge: the chat's
 * connector module (connectors/local_bridge.js) and the Mobile testing panel
 * (mobile_testing.js) both go through `window.efpBridge`. It finds the bridge
 * (one probe shared by every tab of this Portal), pairs with it (a key kept
 * per browser profile and handed over in the start link), runs commands and
 * follows them as jobs, moves files to and from it, and hands a job that
 * waits for the member's confirmation to whoever draws the card.
 *
 * The bridge's HTTP API is docs/BRIDGE.md in the tools repository (protocol
 * version 2); what the page does with it is docs/CONNECTORS_CONTRACT.md
 * section 6.
 */
(function () {
  "use strict";

  const PROTOCOL_VERSION = 2;
  const PORT_RANGE = [8765, 8766, 8767, 8768, 8769, 8770];
  const PING_TIMEOUT_MS = 1500;
  const PROBE_CACHE_MS = 10000;
  // One /run or job.wait request waits this long on the bridge; the HTTP
  // request itself is given REQUEST_GRACE_MS more.
  const WAIT_SECONDS = 25;
  const MAX_WAIT_SECONDS = 55;
  const REQUEST_GRACE_MS = 10000;
  // What a command gets on top of its own budget before the page gives up on
  // it, and how long a confirmation may stay unanswered: the bridge denies
  // one after 5 minutes, so the page waits a little longer than that.
  const RESPONSE_GRACE_MS = 10000;
  const APPROVAL_BUDGET_MS = 315000;
  const DEFAULT_TIMEOUT_SECONDS = 30;
  const STAGE_TIMEOUT_MS = 120000;
  const APPROVAL_TIMEOUT_MS = 15000;
  // Lost asks after a job, in a row, before the bridge counts as gone.
  const LOST_RETRIES = 3;
  const LOST_RETRY_MS = 1500;
  // The output of a command that keeps running is collected up to this much.
  const MAX_COLLECTED_OUTPUT = 256 * 1024;
  const KEY_STORAGE = "efp.connectors.local_bridge.key";
  const PORT_KEY = "efp.connectors.local_bridge.port";
  const PROBE_KEY = "efp.connectors.local_bridge.probe";
  const KEY_HEADER = "X-EFP-Bridge-Key";
  const KEY_PATTERN = /^[A-Za-z0-9_-]{32,128}$/;
  const DEFAULT_SESSION = "default";
  const ENDED_STATES = ["done", "failed", "stopped", "denied"];

  const bridge = {
    port: 0,
    alive: false,
    paired: false,
    protocolVersion: 0,
    version: "",
    origin: "",
    os: "",
    arch: "",
    settingsUrl: "",
    capabilities: {},
    lastPing: null,
    probedAt: 0,
    probing: null,
    // The member's configured port (Connectors > Local bridge), asked before
    // the rest of the range.
    preferredPort: 0,
  };
  const listeners = new Set();
  let fallbackKey = "";
  // Who draws a confirmation: { show(entry), retire(approvalId, job) }.
  let approvalHandler = null;
  // job id -> the approval id shown for it.
  const shownApprovals = new Map();

  // ---- small helpers ------------------------------------------------------

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function asObject(value) {
    return value && typeof value === "object" && !Array.isArray(value) ? value : {};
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

  // An error the bridge, or the way to it, answered with: thrown by stage()
  // and download(), whose callers pass `bridgeError` on as the outcome.
  function failure(code, message, hint) {
    const error = new Error(message);
    error.bridgeError = { code, message };
    if (hint) error.bridgeError.hint = hint;
    error.code = code;
    return error;
  }

  function baseUrl(port) {
    return `http://127.0.0.1:${port || bridge.port}`;
  }

  function portalOrigin() {
    return window.location.origin;
  }

  // ---- pairing key ----------------------------------------------------------
  //
  // One key per browser profile, shared by every tab of this Portal: the
  // bridge answers nothing but /ping without it. It reaches the bridge in the
  // start link, which `efp-bridge launch` stores on the member's computer.

  function makeKey() {
    const bytes = new Uint8Array(32);
    const source = typeof crypto !== "undefined" && crypto && typeof crypto.getRandomValues === "function" ? crypto : null;
    if (source) {
      source.getRandomValues(bytes);
    } else {
      for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256);
    }
    let binary = "";
    bytes.forEach((byte) => { binary += String.fromCharCode(byte); });
    // 32 bytes are 43 characters of URL-safe base64 without padding.
    return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  function pairingKey() {
    try {
      const stored = localStorage.getItem(KEY_STORAGE);
      if (stored && KEY_PATTERN.test(stored)) return stored;
      const made = makeKey();
      localStorage.setItem(KEY_STORAGE, made);
      return made;
    } catch (_error) {
      if (!fallbackKey) fallbackKey = makeKey();
      return fallbackKey;
    }
  }

  // ---- finding the bridge -----------------------------------------------------

  function storedPort() {
    try {
      const value = Number(localStorage.getItem(PORT_KEY));
      return Number.isInteger(value) && value > 0 ? value : 0;
    } catch (_error) {
      return 0;
    }
  }

  function rememberPort(port) {
    try {
      if (port) localStorage.setItem(PORT_KEY, String(port));
    } catch (_error) {
      /* storage unavailable */
    }
  }

  function setPreferredPort(port) {
    const value = Number(port);
    bridge.preferredPort = Number.isInteger(value) && value > 0 ? value : 0;
  }

  // Ports in the order they are worth asking: the one that answered last (to
  // this page, then to any page of this Portal in this browser), the member's
  // preferred port, then the rest of the range the bridge falls back to.
  function candidatePorts() {
    const known = [bridge.port, storedPort(), bridge.preferredPort];
    return [...known, ...PORT_RANGE].filter((port, index, list) => Number.isInteger(port) && port > 0 && list.indexOf(port) === index);
  }

  async function pingOnce(port, withKey) {
    try {
      const options = { method: "GET", mode: "cors", cache: "no-store" };
      if (withKey) options.headers = { [KEY_HEADER]: pairingKey() };
      const response = await fetchWithTimeout(`${baseUrl(port)}/ping`, options, PING_TIMEOUT_MS);
      if (!response.ok) return null;
      const payload = await response.json();
      if (!payload || payload.ok !== true) return null;
      return payload.data || {};
    } catch (_error) {
      return null;
    }
  }

  // The first look carries no key: /ping answers anyone with the bridge's
  // version, so a bridge too old for the key header is still seen (and shown
  // as outdated) and a port nobody listens on costs one failed request. A
  // bridge that speaks this protocol is asked again with the key for the
  // rest: whether it knows the key, and what is switched on.
  async function pingPort(port) {
    const open = await pingOnce(port, false);
    if (!open) return null;
    if (Number(open.protocol_version || 0) < PROTOCOL_VERSION) return open;
    const full = await pingOnce(port, true);
    return full || open;
  }

  // The last probe, shared with the other tabs of this Portal through
  // localStorage: one tab's requests serve them all for PROBE_CACHE_MS, so a
  // member with several chats open does not have each tab ask six ports.
  function readSharedProbe() {
    try {
      const raw = localStorage.getItem(PROBE_KEY);
      if (!raw) return null;
      const record = JSON.parse(raw);
      if (!record || typeof record !== "object" || !Number.isFinite(record.at)) return null;
      const age = Date.now() - record.at;
      if (age < 0 || age >= PROBE_CACHE_MS) return null;
      return record;
    } catch (_error) {
      return null;
    }
  }

  function writeSharedProbe(port, data, at) {
    try {
      localStorage.setItem(PROBE_KEY, JSON.stringify({ at, port: port || 0, data: data || null }));
    } catch (_error) {
      /* storage unavailable */
    }
  }

  // The bridge stopped answering a command: the next probe, in every tab,
  // asks for real instead of trusting a record from moments before.
  function forgetSharedProbe() {
    try {
      localStorage.removeItem(PROBE_KEY);
    } catch (_error) {
      /* storage unavailable */
    }
  }

  // "not_running", "outdated" (a bridge older than this protocol),
  // "not_paired" (it does not know this browser's key), or "ready".
  function status() {
    if (!bridge.alive) return "not_running";
    if (bridge.protocolVersion < PROTOCOL_VERSION) return "outdated";
    if (!bridge.paired) return "not_paired";
    return "ready";
  }

  function capability(name) {
    const block = bridge.capabilities[String(name)];
    return block && typeof block === "object" ? block : null;
  }

  // Whether a capability is switched on on the member's computer. Only the
  // member changes that, on the bridge's own settings page.
  function capabilityOn(name) {
    const block = capability(name);
    return status() === "ready" && Boolean(block && block.enabled === true);
  }

  // Every browser session the bridge's computer knows: name -> {alive, tabCount}.
  function browserSessions() {
    const browser = capability("browser");
    const sessions = {};
    if (!browser) return sessions;
    (Array.isArray(browser.sessions) ? browser.sessions : []).forEach((entry) => {
      if (!entry || typeof entry !== "object" || !entry.name) return;
      sessions[String(entry.name)] = { alive: Boolean(entry.alive), tabCount: Number(entry.tab_count || 0) };
    });
    const own = asObject(browser.session);
    if (own.name && !sessions[String(own.name)]) sessions[String(own.name)] = { alive: Boolean(own.alive), tabCount: Number(own.tab_count || 0) };
    return sessions;
  }

  // Whether a browser session (the shared window, or an assistant's own) is
  // open, from the last probe.
  function sessionAliveFor(name) {
    if (status() !== "ready") return false;
    const wanted = String(name || "").trim() || DEFAULT_SESSION;
    const session = browserSessions()[wanted];
    return Boolean(session && session.alive);
  }

  function view() {
    const browser = asObject(capability("browser"));
    const session = asObject(browser.session);
    const state = status();
    return {
      state,
      alive: bridge.alive,
      ready: state === "ready",
      paired: bridge.paired,
      outdated: state === "outdated",
      port: bridge.port,
      version: bridge.version,
      protocolVersion: bridge.protocolVersion,
      origin: bridge.origin,
      os: bridge.os,
      arch: bridge.arch,
      settingsUrl: bridge.settingsUrl,
      capabilities: bridge.capabilities,
      sessionName: session.name ? String(session.name) : DEFAULT_SESSION,
      sessionAlive: state === "ready" && Boolean(session.alive),
      tabCount: Number(session.tab_count || 0),
    };
  }

  // What a change of must be told to the page: the state, and what is on.
  function signature() {
    const on = Object.keys(bridge.capabilities).filter((name) => capabilityOn(name)).sort();
    return `${status()}|${bridge.port}|${on.join(",")}`;
  }

  function notify() {
    listeners.forEach((listener) => {
      try {
        listener(view());
      } catch (_error) {
        /* a listener's failure is its own */
      }
    });
  }

  function onChange(listener) {
    if (typeof listener !== "function") return () => {};
    listeners.add(listener);
    return () => listeners.delete(listener);
  }

  // The bridge's own settings page, on the member's computer. Only an
  // address on the bridge's own port is taken, so nothing the page opens for
  // the member leads anywhere else.
  function settingsUrlOf(data, port) {
    const raw = String((data && data.settings_url) || "").trim();
    if (!raw) return "";
    try {
      const parsed = new URL(raw);
      const local = parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost";
      return parsed.protocol === "http:" && local && Number(parsed.port) === Number(port) ? parsed.toString() : "";
    } catch (_error) {
      return "";
    }
  }

  // Reads one /ping answer (or none, when nothing listened) into the bridge
  // state. Whichever probe sees the bridge appear, go away, pair, or change
  // what is switched on tells the listeners, so a sweep started by one panel
  // redraws the others.
  function applyPing(port, data, at) {
    const before = signature();
    const found = Boolean(data && typeof data === "object");
    bridge.probedAt = at || Date.now();
    bridge.alive = found;
    bridge.port = found ? port : 0;
    bridge.lastPing = found ? data : null;
    bridge.version = found ? String(data.version || "") : "";
    bridge.protocolVersion = found ? Number(data.protocol_version || 0) : 0;
    bridge.origin = found ? String(data.origin || "") : "";
    bridge.paired = found && data.paired === true;
    bridge.os = found ? String(data.os || "") : "";
    bridge.arch = found ? String(data.arch || "") : "";
    bridge.settingsUrl = found ? settingsUrlOf(data, port) : "";
    bridge.capabilities = found ? asObject(data.capabilities) : {};
    if (found) rememberPort(port);
    if (signature() !== before) notify();
  }

  async function probe({ force = false, quick = false } = {}) {
    if (!force && bridge.probedAt && Date.now() - bridge.probedAt < PROBE_CACHE_MS) return view();
    if (!force) {
      // Another tab of this Portal asked moments ago; its answer serves here.
      const shared = readSharedProbe();
      if (shared) {
        applyPing(shared.port, shared.data, shared.at);
        return view();
      }
    }
    if (bridge.probing) return bridge.probing;
    bridge.probing = (async () => {
      let found = null;
      try {
        // The port that answered last (or the preferred one) is asked alone
        // first: while the bridge runs, the usual case, no request fails in
        // the console. Only when it does not answer are the other ports swept
        // together (one by one would cost up to 9 s when nothing listens). A
        // request in flight cannot afford even that sweep and asks the next
        // candidate only.
        const ports = candidatePorts();
        const first = await pingPort(ports[0]);
        if (first) {
          found = { port: ports[0], data: first };
        } else {
          const rest = quick ? ports.slice(1, 2) : ports.slice(1);
          const results = await Promise.all(rest.map(async (port) => ({ port, data: await pingPort(port) })));
          found = results.find((entry) => entry.data) || null;
        }
      } finally {
        bridge.probing = null;
      }
      const at = Date.now();
      applyPing(found ? found.port : 0, found ? found.data : null, at);
      // A quick look that found nothing asked two ports only; it is not the
      // sweep the other tabs may trust.
      if (found || !quick) writeSharedProbe(found ? found.port : 0, found ? found.data : null, at);
      return view();
    })();
    return bridge.probing;
  }

  // A call failed on the way: the next probe asks for real, here and in the
  // other tabs.
  function forget() {
    const before = signature();
    bridge.alive = false;
    bridge.paired = false;
    bridge.probedAt = 0;
    forgetSharedProbe();
    if (signature() !== before) notify();
  }

  // ---- the start link -----------------------------------------------------------

  // efp-bridge://start carries the Portal's origin and this browser's key:
  // `efp-bridge launch` stores the key, then starts the bridge or, when one
  // runs already, leaves it running. noBrowser asks a bridge the link starts
  // for no browser window (browser=off).
  function startLink({ port = 0, startUrl = "", noBrowser = false } = {}) {
    const targetPort = port || bridge.preferredPort || PORT_RANGE[0];
    let link = `efp-bridge://start?origin=${encodeURIComponent(portalOrigin())}&port=${encodeURIComponent(String(targetPort))}&key=${encodeURIComponent(pairingKey())}`;
    if (startUrl) link += `&url=${encodeURIComponent(startUrl)}`;
    if (noBrowser) link += "&browser=off";
    return link;
  }

  // What to run by hand where the link itself is blocked.
  function launchCommand(options) {
    return `efp-bridge launch "${startLink(options)}"`;
  }

  function launch(options) {
    // A registered protocol handler opens the launcher without leaving the
    // page; an unregistered one is simply ignored by Chrome (after an optional
    // "no app found" dialog). Either way the caller polls /ping afterwards.
    const anchor = document.createElement("a");
    anchor.href = startLink(options);
    anchor.rel = "noopener";
    anchor.style.display = "none";
    document.body.appendChild(anchor);
    anchor.click();
    setTimeout(() => anchor.remove(), 0);
  }

  // After the protocol link: the bridge is expected on `port`, so that port
  // alone is asked every half second, with a full sweep every two seconds
  // for a bridge that landed on the next port because that one was busy. The
  // wait ends when the bridge answers and knows this browser's key (or is too
  // old to know any), since the link is also how a running bridge is paired.
  // Only an answer this wait got itself ends it: what an earlier probe saw
  // may be the bridge that has just gone.
  async function waitFor({ timeoutMs = 6000, port = 0, intervalMs = 500 } = {}) {
    const startedAt = Date.now();
    const settled = () => status() === "ready" || status() === "outdated";
    let looks = 0;
    let fresh = false;
    while (Date.now() - startedAt < timeoutMs) {
      if (port && looks % 4 !== 3) {
        const data = await pingPort(port);
        if (data) {
          const at = Date.now();
          applyPing(port, data, at);
          writeSharedProbe(port, data, at);
          fresh = true;
        }
      } else {
        await probe({ force: true });
        fresh = true;
      }
      if (fresh && settled()) return view();
      looks += 1;
      await sleep(intervalMs);
    }
    return probe({ force: true });
  }

  // ---- calls ----------------------------------------------------------------------

  function unavailable(state) {
    if (state === "outdated") {
      return { code: "bridge_outdated", message: "The local bridge on this computer is older than this Portal.", hint: "Ask the member to download the current bridge from Connectors > Local bridge, install it, and start it again." };
    }
    if (state === "not_paired") {
      return { code: "bridge_not_paired", message: "The local bridge on this computer is not connected to this browser.", hint: "Ask the member to click Connect on the Local bridge pill, or under Connectors > Local bridge." };
    }
    return { code: "bridge_unreachable", message: "The local bridge is not running.", hint: "Open Connectors > Local bridge and start it." };
  }

  // null when the bridge can be called, else the error that says why not.
  async function ensureReady() {
    if (status() !== "ready") await probe({ force: true, quick: true });
    const state = status();
    return state === "ready" ? null : unavailable(state);
  }

  async function post(path, body, timeoutMs) {
    const response = await fetchWithTimeout(`${baseUrl()}${path}`, {
      method: "POST",
      mode: "cors",
      cache: "no-store",
      headers: { "Content-Type": "application/json", [KEY_HEADER]: pairingKey() },
      body: JSON.stringify(body),
    }, timeoutMs);
    let payload = null;
    try {
      payload = await response.json();
    } catch (_error) {
      payload = null;
    }
    return { status: response.status, payload };
  }

  function ended(job) {
    return !job || ENDED_STATES.indexOf(String(job.state || "")) >= 0;
  }

  function briefJob(job) {
    return job && job.id ? { id: String(job.id), state: String(job.state || "") } : null;
  }

  // One bridge answer, read: {ok, data, job} or {ok:false, error, job}. A
  // failed command's data (a playbook's steps, a timed-out command's output)
  // travels with its error.
  function readAnswer(httpStatus, payload) {
    if (!payload || typeof payload !== "object") {
      return { ok: false, error: { code: "bridge_bad_response", message: `Bridge returned HTTP ${httpStatus} without a JSON body.` }, job: null };
    }
    const job = payload.job && typeof payload.job === "object" ? payload.job : null;
    if (payload.ok === true) return { ok: true, data: payload.data, job };
    const error = payload.error && typeof payload.error === "object" ? { ...payload.error } : { code: "bridge_error", message: `Bridge returned HTTP ${httpStatus}.` };
    if (payload.data && typeof payload.data === "object" && error.data === undefined) error.data = payload.data;
    if (error.code === "not_paired") {
      // The bridge forgot this browser's key (its keys file was removed, or
      // another profile filled it): the pill offers Connect again.
      bridge.paired = false;
      bridge.probedAt = 0;
      forgetSharedProbe();
      notify();
    }
    return { ok: false, error, job };
  }

  function clampWait(seconds) {
    const value = Number(seconds);
    if (!Number.isFinite(value) || value < 0) return WAIT_SECONDS;
    return Math.min(MAX_WAIT_SECONDS, Math.floor(value));
  }

  function setApprovalHandler(handler) {
    approvalHandler = handler && typeof handler === "object" ? handler : null;
  }

  // Tells the card's drawer what a job snapshot means for its confirmation:
  // one to show (once per approval), or one that is over.
  function noteApproval(job, meta) {
    if (!job || !job.id) return;
    const id = String(job.id);
    const approval = String(job.state || "") === "waiting_approval" && job.approval && typeof job.approval === "object" && job.approval.id ? job.approval : null;
    const shown = shownApprovals.get(id);
    if (approval) {
      if (shown === String(approval.id)) return;
      if (shown) retireApproval(id, job);
      shownApprovals.set(id, String(approval.id));
      if (approvalHandler && typeof approvalHandler.show === "function") {
        try {
          approvalHandler.show({ approval, job, command: meta.command, context: meta.context || null, requestId: meta.requestId || "" });
        } catch (_error) {
          /* the card is the handler's business */
        }
      }
      return;
    }
    if (shown) retireApproval(id, job);
  }

  function retireApproval(jobId, job) {
    const shown = shownApprovals.get(jobId);
    if (!shown) return;
    shownApprovals.delete(jobId);
    if (approvalHandler && typeof approvalHandler.retire === "function") {
      try {
        approvalHandler.retire(shown, job || null);
      } catch (_error) {
        /* the card is the handler's business */
      }
    }
  }

  function unreachable(error) {
    const aborted = error && error.name === "AbortError";
    return {
      code: aborted ? "bridge_timeout" : "bridge_unreachable",
      message: aborted ? "The local bridge did not answer in time." : "Could not reach the local bridge.",
    };
  }

  /**
   * Runs one bridge command and follows it to its end.
   *
   * Every command is a job on the bridge: one that ends inside the first
   * request answers there, another is followed with job.wait. Resolves to
   * {ok: true, result, job} or {ok: false, error, job}; never rejects.
   *
   * options:
   *   session         the browser session of a browser.* command
   *   requestId       makes the call safe to repeat (a page that reloads
   *                   attaches to the job the first call started)
   *   timeoutSeconds  the command's own budget on the bridge
   *   context         {agent_id, session_id, label}: for whom the page asks
   *   credentials, proxy  what a mobile.* command reaches its service with
   *   background      resolve as soon as the program runs, with its job
   *   follow          false: one answer, a job still running included
   *   waitSeconds     how long one request waits on the bridge
   *   waitBudgetMs    how long the page follows the job before it gives up
   *   onJob(job)      every snapshot of the job (state, progress, output)
   *   onLost(job, n)  an ask that was lost; the follow carries on
   *   retries, retryMs  lost asks in a row before the bridge counts as gone
   */
  async function run(command, params, options = {}) {
    const blocked = await ensureReady();
    if (blocked) return { ok: false, error: blocked, job: null };
    const follow = options.follow !== false;
    const waitSeconds = clampWait(options.waitSeconds);
    const timeoutSeconds = Number(options.timeoutSeconds) > 0 ? Math.ceil(Number(options.timeoutSeconds)) : 0;
    const meta = { command: String(command), context: options.context || null, requestId: options.requestId ? String(options.requestId) : "" };
    const body = { command: meta.command, params: asObject(params), wait_seconds: waitSeconds };
    if (options.session) body.session = String(options.session);
    if (meta.requestId) body.request_id = meta.requestId;
    if (timeoutSeconds) body.timeout_seconds = timeoutSeconds;
    if (options.context) body.context = options.context;
    if (options.credentials !== undefined) body.credentials = options.credentials || {};
    if (options.proxy !== undefined) body.proxy = String(options.proxy || "");
    const requestMs = waitSeconds * 1000 + REQUEST_GRACE_MS;
    const retries = Number.isInteger(options.retries) ? options.retries : LOST_RETRIES;
    const retryMs = Number.isFinite(options.retryMs) ? options.retryMs : LOST_RETRY_MS;
    let deadline = Date.now() + (Number(options.waitBudgetMs) > 0 ? Number(options.waitBudgetMs) : (timeoutSeconds || DEFAULT_TIMEOUT_SECONDS) * 1000 + RESPONSE_GRACE_MS);

    let answer;
    try {
      const { status: httpStatus, payload } = await post("/run", body, requestMs);
      answer = readAnswer(httpStatus, payload);
    } catch (error) {
      forget();
      return { ok: false, error: unreachable(error), job: null };
    }

    let collected = "";
    let offset = 0;
    let lost = 0;
    let approvalSince = 0;
    const finish = (outcome) => {
      if (answer.job) retireApproval(String(answer.job.id), answer.job);
      return outcome;
    };
    const collect = (job) => {
      const output = job && job.output && typeof job.output === "object" ? job.output : null;
      if (!output) return;
      if (typeof output.text === "string" && output.text) collected = (collected + output.text).slice(-MAX_COLLECTED_OUTPUT);
      if (Number.isFinite(Number(output.next_offset))) offset = Number(output.next_offset);
    };
    const snapshot = (job) => ({ job: briefJob(job), output: { text: collected, next_offset: offset } });

    for (;;) {
      const job = answer.job;
      if (ended(job)) {
        if (job && typeof options.onJob === "function") options.onJob(job);
        if (answer.ok) return finish({ ok: true, result: answer.data === undefined ? {} : answer.data, job });
        return finish({ ok: false, error: answer.error, job });
      }
      collect(job);
      if (typeof options.onJob === "function") options.onJob(job);
      noteApproval(job, meta);
      if (!follow) return { ok: true, result: { ...snapshot(job), ...(job.progress ? { progress: job.progress } : {}) }, job };
      if (options.background && String(job.state) === "running") return finish({ ok: true, result: snapshot(job), job });

      // The command's clock does not run while the member is asked.
      const waiting = String(job.state) === "waiting_approval";
      const now = Date.now();
      if (waiting && !approvalSince) approvalSince = now;
      if (!waiting && approvalSince) {
        deadline += now - approvalSince;
        approvalSince = 0;
      }
      const overdue = waiting ? now - approvalSince > APPROVAL_BUDGET_MS : now > deadline;
      if (overdue) {
        return finish({
          ok: false,
          error: {
            code: "bridge_timeout",
            message: waiting ? "The confirmation on the member's computer was not answered in time." : `The local bridge is still running ${meta.command}; the page stopped waiting for it.`,
            hint: waiting ? "Ask the member, then try again." : "Ask for the job's state with its id before starting the command again.",
            job: briefJob(job),
          },
          job,
        });
      }

      let next = null;
      try {
        const waitParams = { id: job.id, rev: job.rev, offset, wait_seconds: waitSeconds };
        const { status: httpStatus, payload } = await post("/run", { command: "job.wait", params: waitParams, wait_seconds: waitSeconds }, requestMs);
        next = readAnswer(httpStatus, payload);
      } catch (error) {
        // An ask that was lost (a slow answer, a moment's "Failed to fetch")
        // does not end the follow: the bridge keeps working meanwhile.
        lost += 1;
        if (!(error && error.name === "AbortError")) forget();
        if (lost > retries) {
          return finish({ ok: false, error: { ...unreachable(error), code: "bridge_unreachable", message: "The local bridge stopped answering while it was working.", job: briefJob(job) }, job });
        }
        if (typeof options.onLost === "function") options.onLost(job, lost);
        await sleep(retryMs);
        if (status() !== "ready") await probe({ force: true, quick: true });
        continue;
      }
      lost = 0;
      if (!next.ok && !next.job) return finish({ ok: false, error: next.error, job });
      answer = next;
    }
  }

  function stopJob(id) {
    return run("job.stop", { id: String(id) }, { follow: false, timeoutSeconds: 15 });
  }

  // The member's answer to a confirmation: allow or deny, and for how long
  // (once, this chat, always). Only a click in this page reaches the route.
  async function resolveApproval(id, decision, remember) {
    try {
      const { status: httpStatus, payload } = await post(`/approvals/${encodeURIComponent(String(id))}`, { decision: decision === "allow" ? "allow" : "deny", remember: remember || "once" }, APPROVAL_TIMEOUT_MS);
      const answer = readAnswer(httpStatus, payload);
      if (answer.ok) return { ok: true, job: answer.job || (answer.data && answer.data.job) || null };
      return { ok: false, error: answer.error };
    } catch (error) {
      return { ok: false, error: unreachable(error) };
    }
  }

  // ---- file transfer ------------------------------------------------------------

  function stagedFrom(httpStatus, payload, name) {
    const staged = payload && payload.ok === true && payload.data && payload.data.file;
    if (staged && staged.id) return staged;
    const error = payload && payload.error && typeof payload.error === "object" ? payload.error : {};
    throw failure(error.code || "staging_failed", error.message || `Bridge returned HTTP ${httpStatus} while staging ${name}.`, error.hint);
  }

  // The same POST with XMLHttpRequest, for the progress events fetch does
  // not have; onRequest gets the request so the copy can be given up.
  function stageWithProgress(url, form, name, { onProgress, onRequest, timeoutMs }) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", url);
      xhr.setRequestHeader(KEY_HEADER, pairingKey());
      xhr.timeout = timeoutMs;
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable && typeof onProgress === "function") onProgress(event.loaded / event.total);
      };
      xhr.onload = () => {
        let payload = null;
        try {
          payload = JSON.parse(xhr.responseText);
        } catch (_error) {
          payload = null;
        }
        try {
          resolve(stagedFrom(xhr.status, payload, name));
        } catch (error) {
          reject(error);
        }
      };
      xhr.onerror = () => {
        forget();
        reject(failure("bridge_unreachable", `The local bridge did not take ${name}.`));
      };
      xhr.onabort = () => reject(failure("upload_cancelled", `The copy of ${name} was cancelled.`));
      xhr.ontimeout = () => reject(failure("bridge_timeout", `The local bridge did not take ${name} in time.`));
      if (typeof onRequest === "function") onRequest(xhr);
      xhr.send(form);
    });
  }

  /**
   * Stages a file on the bridge and resolves to {id, name, bytes, expires_at}.
   * purpose: "browser" (a page upload), "files" (to be saved into an
   * authorised folder), or "mobile" (a build for BrowserStack). Rejects with
   * an error carrying `bridgeError`.
   */
  async function stage(file, purpose, options = {}) {
    const blocked = await ensureReady();
    if (blocked) throw failure(blocked.code, blocked.message, blocked.hint);
    const name = String(options.name || (file && file.name) || "file");
    const form = new FormData();
    form.append("file", file, name);
    const url = `${baseUrl()}/files?purpose=${encodeURIComponent(String(purpose || "browser"))}`;
    const timeoutMs = Number(options.timeoutMs) > 0 ? Number(options.timeoutMs) : STAGE_TIMEOUT_MS;
    if (typeof options.onProgress === "function" || typeof options.onRequest === "function") {
      return stageWithProgress(url, form, name, { onProgress: options.onProgress, onRequest: options.onRequest, timeoutMs });
    }
    let response;
    try {
      response = await fetchWithTimeout(url, { method: "POST", mode: "cors", cache: "no-store", headers: { [KEY_HEADER]: pairingKey() }, body: form }, timeoutMs);
    } catch (error) {
      const aborted = error && error.name === "AbortError";
      if (!aborted) forget();
      throw failure(aborted ? "bridge_timeout" : "bridge_unreachable", `The local bridge did not take ${name}.`);
    }
    let payload = null;
    try {
      payload = await response.json();
    } catch (_error) {
      payload = null;
    }
    return stagedFrom(response.status, payload, name);
  }

  // The bytes of a file a command offered for download (files.send), as a Blob.
  async function download(id, options = {}) {
    const blocked = await ensureReady();
    if (blocked) throw failure(blocked.code, blocked.message, blocked.hint);
    const timeoutMs = Number(options.timeoutMs) > 0 ? Number(options.timeoutMs) : STAGE_TIMEOUT_MS;
    let response;
    try {
      response = await fetchWithTimeout(`${baseUrl()}/files/${encodeURIComponent(String(id))}`, { method: "GET", mode: "cors", cache: "no-store", headers: { [KEY_HEADER]: pairingKey() } }, timeoutMs);
    } catch (error) {
      const aborted = error && error.name === "AbortError";
      if (!aborted) forget();
      throw failure(aborted ? "bridge_timeout" : "bridge_unreachable", "The local bridge did not hand the file over.");
    }
    if (!response.ok) {
      let payload = null;
      try {
        payload = await response.json();
      } catch (_error) {
        payload = null;
      }
      const error = payload && payload.error && typeof payload.error === "object" ? payload.error : {};
      throw failure(error.code || "download_failed", error.message || `Bridge returned HTTP ${response.status} for the file.`, error.hint);
    }
    return response.blob();
  }

  window.efpBridge = {
    protocolVersion: PROTOCOL_VERSION,
    portRange: PORT_RANGE.slice(),
    defaultSession: DEFAULT_SESSION,
    pairingKey,
    setPreferredPort,
    probe,
    view,
    status,
    capability,
    capabilityOn,
    browserSessions,
    sessionAliveFor,
    onChange,
    forget,
    startLink,
    launchCommand,
    launch,
    waitFor,
    run,
    stopJob,
    resolveApproval,
    setApprovalHandler,
    stage,
    download,
    failure,
  };
})();
