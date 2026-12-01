/*
 * Portal tooltips.
 *
 * Replaces the browser's native `title` bubble, which is slow to appear, cannot
 * be themed, never shows for keyboard users, and truncates awkwardly. Hints are
 * read from `data-tooltip`; any legacy `title` is upgraded to one on first
 * contact so the two can never both appear.
 *
 * Everything is delegated from the document, so hints work on markup that htmx
 * swaps in and on rows chat_ui.js builds at runtime, with nothing to re-init.
 *
 * Public API (also on window):
 *   setTooltip(el, text)   -> set or clear an element's hint
 *   hideTooltip()          -> dismiss immediately
 */
(function () {
  "use strict";

  // Anything that can carry a hint: an explicit one, a legacy title, or an
  // interactive control the registry below may have an entry for.
  var SELECTOR = [
    "[data-tooltip]",
    "[title]",
    "button",
    "a[href]",
    'input:not([type="hidden"])',
    "select",
    "textarea",
    '[role="button"]',
  ].join(", ");
  var SHOW_DELAY_MS = 350;
  // Moving between two adjacent targets shouldn't replay the delay.
  var GRACE_MS = 320;
  var GAP_PX = 8;
  var VIEWPORT_MARGIN_PX = 8;

  var bubble = null;
  var arrow = null;
  var currentTarget = null;
  var showTimer = 0;
  var lastHiddenAt = 0;
  var seq = 0;
  // Touch devices fire a synthetic mouseover on tap; a tooltip that then sticks
  // over the thing you just tapped is worse than no tooltip.
  var pointerIsCoarse = false;

  function ensureBubble() {
    if (bubble) return bubble;
    bubble = document.createElement("div");
    bubble.className = "portal-tooltip";
    bubble.setAttribute("role", "tooltip");
    bubble.id = "portal-tooltip-bubble";
    arrow = document.createElement("span");
    arrow.className = "portal-tooltip-arrow";
    var text = document.createElement("span");
    text.className = "portal-tooltip-text";
    bubble.append(text, arrow);
    document.body.appendChild(bubble);
    return bubble;
  }

  // Hints for controls that carry no attribute of their own, resolved lazily by
  // selector. Kept here rather than stamped into the templates because the
  // settings panels are dense single-line markup and because Jira/Confluence
  // instance cards are cloned at runtime — a hint written into the template
  // would not reach the copies. First match wins.
  var HINTS = [
    // --- rail: what each section of the product actually is ---
    ["#rail-assistants-btn", t("Assistants — each one is a running workspace you chat with")],
    ["#apps-menu-btn", t("Apps \u2014 small web apps members publish; each opens in a new tab")],
    ["#tasks-menu-btn", t("Tasks — work an assistant runs on its own, tracked to completion")],
    ["#delegations-menu-btn", t("Delegations — rules that start work automatically from GitHub, Jira, or a timer")],
    ["#users-menu-btn", t("Administration — members, roles, and who is allowed to sign in")],
    ["#connectors-menu-btn", t("Connectors — the model provider and every service your assistants can reach")],
    // Help, Theme and Sign out are menu items with visible labels now, so only
    // the button that opens the menu needs a hint.
    ["#account-menu-btn", t("Your account — theme, language, help, keyboard shortcuts, and sign out")],

    // --- main header ---
    ["#header-new-chat-btn", t("Start a fresh conversation (Ctrl/Cmd + Shift + O)")],
    ["#btn-sessions", t("Earlier conversations with this assistant")],
    ["#btn-context", t("How much of the model's context window this conversation is using")],
    ["#btn-files", t("Browse the files in this assistant's workspace")],
    ["#server-files-panel .sf-upload-btn", t("Add files to this folder; a zip is unpacked. Files and folders can also be dropped on the panel.")],
    ["#server-files-panel .sf-new-btn", t("Create an empty file or a folder here")],
    ["[data-sf-row-menu]", t("Rename, move, download, copy the path, or delete")],
    ["#detail-toggle", t("Assistant status, configuration, and start/stop actions")],
    ["#header-add-allowlist-btn", t("Let more usernames register and sign in")],
    ["#header-create-app", t("Publish a directory of a GitHub repository as a web app")],
    ["#header-app-open", t("Open this app in a new tab")],
    ["#header-app-copy-link", t("Copy this app's address to share it")],

    // --- workspace list ---
    ["#add-agent-btn", t("Create a new assistant")],
    ["#add-task-btn", t("Hand a piece of work to an assistant to run on its own")],
    ["#add-delegation-btn", t("Create a rule that starts work automatically")],
    ["#agent-search-input", t("Filter by assistant name")],
    ["#task-owner-filter", t("Show every task you can see, or only your own")],
    ["#task-status-filter", t("Show only tasks in one state")],
    ["#delegation-owner-filter", t("Show every delegation you can see, or only your own")],
    ["#delegation-source-filter", t("Show only rules triggered by one source")],
    ["#user-management-nav-item", t("Members, roles, allowlist access, and per-member usage")],
    ["#connector-nav-list .portal-connector-row", t("Set up this connector for all your assistants")],
    ["#task-nav-list [data-task-id]", t("Open this task's detail, output, and run history")],
    ["#delegation-rule-nav-list [data-delegation-rule-id]", t("Open this rule's trigger, schedule, and recent runs")],

    // --- home quick actions ---
    ["#home-create-agent-btn", t("Create your first assistant and start chatting")],
    ["#home-start-chat-btn", t("Start a fresh conversation with the selected assistant")],
    ["#home-open-tasks-btn", t("See what assistants are working on right now")],
    ["#home-open-delegations-btn", t("See the rules that start work automatically")],

    // --- composer ---
    ["#composer-attach-btn", t("Attach images, PDFs, or documents to this message")],
    ["#send-chat-btn", t("Send (Enter). Shift + Enter starts a new line.")],
    ["#abort-chat-run-btn", t("Stop the assistant's current turn (Esc)")],
    ["#composer-model-select", t("Model for this message only — the Model provider default is unchanged")],
    ["#composer-reasoning-select", t("How much reasoning the model does before answering. Higher is slower but better on hard problems.")],
    ["#composer-context-select", t("Largest context window this request may use")],
    ["#chat-input", t("Ask anything. Enter sends, Shift + Enter starts a new line.")],
    ["#jump-to-latest-btn", t("Scroll back to the newest message")],

    // --- tool panel ---
    ["#pin-tool-panel", t("Keep this panel open beside the conversation instead of over it")],
    ["#close-tool-panel", t("Close this panel")],

    // --- overview screens ---
    ['[data-task-overview-scope="all"]', t("Include tasks from every assistant you can see")],
    ['[data-task-overview-scope="mine"]', t("Only tasks on assistants you own")],
    ["#header-task-refresh", t("Reload task health, workload, and recent activity")],
    ["#header-delegation-refresh", t("Reload delegation health and recent runs")],
    ["[data-refresh-task-overview]", t("Reload the numbers on this page")],
    ["[data-open-create-task-main]", t("Hand a piece of work to an assistant to run on its own")],
    ['[data-delegation-overview-scope="all"]', t("Include delegations from every assistant you can see")],
    ['[data-delegation-overview-scope="mine"]', t("Only delegations on assistants you own")],
    ["[data-refresh-delegation-overview]", t("Reload the numbers on this page")],
    ["[data-open-create-delegation-main]", t("Create a rule that starts work automatically from GitHub, Jira, or a timer")],

    // --- user management ---
    // The Role column header explains the three roles; the select says what it does.
    ["[data-admin-role-select]", t("What this member can do. Saved as soon as you pick another role.")],
    ["[data-remove-allowlist]", t("Revoke access. They lose sign-in immediately and existing sessions end.")],
    ["[data-allow-member]", t("Put this member back on the allowlist so they can sign in again")],
    ["[data-admin-member-search]", t("Filter by name or username")],
    ["[data-admin-member-access-filter]", t("Everyone, or only the members who need access, ran nothing in the period, or are administrators")],
    ["[data-admin-row-menu-trigger]", t("Usage details and access")],

    // --- connector: proxy ---
    ['input[name="proxy_enabled"]', t("Route the assistant's outbound traffic through a proxy")],
    ['[data-instance-item="proxy"] input[data-field="name"]', t("What the dropdowns below call this proxy: letters, digits, - and _")],
    ['[data-instance-item="proxy"] input[data-field="url"]', t("Proxy address including the port, for example http://proxy.example.com:8080")],
    ['[data-instance-item="proxy"] input[data-field="username"]', t("Only needed if the proxy requires authentication")],
    ['[data-instance-item="proxy"] input[data-field="password"]', t("Only needed if the proxy requires authentication")],
    ['[data-instance-item="proxy"] input[data-field="no_proxy"]', t("Hosts this proxy must not be used for, comma separated; a leading dot covers subdomains")],
    ['select[data-proxy-default]', t("The proxy the assistant's environment gets; tools that only read the environment always use it")],
    ['select[data-proxy-assign]', t("Which proxy this connector goes through: the default, none (direct), or one by name")],
    ['[data-test-target="proxy"]', t("Check that the proxy is reachable with these settings")],

    // --- connector: model provider ---
    ["#llm_provider", t("Which service answers the assistant's messages")],
    ["#llm_model", t("Model used when a message does not override it")],
    ['select[name="llm_reasoning_effort"]', t("Default reasoning effort. Higher is slower but better on hard problems.")],
    ['select[name="llm_max_context_tokens"]', t("Largest context window your assistants may use by default")],
    ['input[name="llm_max_steps"]', t("Model calls one message may take before the assistant pauses and offers Continue; blank follows the default")],
    ['input[name="llm_api_key"]', t("Filled in automatically after you authorize GitHub Copilot below")],
    ["[data-copilot-auth-button]", t("Get a Copilot token through GitHub's device flow — always uses github.com")],
    ["[data-copilot-copy-button]", t("Copy this code, then paste it on the GitHub page")],
    ['input[name="llm_ai_platform_username"]', t("AI Platform account username")],
    ['input[name="llm_ai_platform_password"]', t("AI Platform account password")],
    ['input[name="llm_ai_platform_usercase"]', t("AI Platform usercase identifier issued to your team")],
    ['[data-test-target="llm"]', t("Send a one-word request to the model provider with these settings")],

    // --- connector: image analysis ---
    ['input[name="image_analysis_enabled"]', t("Let your assistants read images through AI Platform")],
    ['input[name="image_analysis_ai_platform_username"]', t("AI Platform account username")],
    ['input[name="image_analysis_ai_platform_password"]', t("AI Platform account password")],
    ['input[name="image_analysis_ai_platform_usercase"]', t("AI Platform usercase identifier issued to your team")],
    ["#image_analysis_model", t("The AI Platform model that reads the images, not the one you chat with")],
    ['[data-test-target="image_analysis"]', t("Send one tiny image to AI Platform with these settings")],

    // --- connectors: integrations ---
    ['input[name="jira_enabled"]', t("Let your assistants read and update Jira")],
    ['input[name="confluence_enabled"]', t("Let your assistants read and write Confluence")],
    ['input[name="github_enabled"]', t("Let your assistants use the GitHub API")],
    ['[data-action="add-instance"][data-group="jira"]', t("Connect another Jira site")],
    ['[data-action="add-instance"][data-group="confluence"]', t("Connect another Confluence site")],
    ['[data-action="remove-instance"]', t("Remove this row from the connector")],
    ['[data-test-target="jira"]', t("Check these Jira credentials against the server")],
    ['[data-test-target="confluence"]', t("Check these Confluence credentials against the server")],
    ['[data-test-target="github"]', t("Check these GitHub credentials against the API")],
    // AWS account cards come before the generic [data-instance-item] entries:
    // the first matching selector wins, and their name field is a CLI profile
    // name rather than a display label.
    ['[data-action="add-instance"][data-group="aws_accounts"]', t("Add another AWS account the assistant may sign in to")],
    ['[data-instance-item="aws_accounts"] [data-field="name"]', t("Short name for this account. It becomes the AWS CLI profile the assistant passes as --profile.")],
    ['[data-instance-item="aws_accounts"] [data-field="account_id"]', t("The 12-digit AWS account id")],
    ['[data-instance-item="aws_accounts"] [data-field="role"]', t("IAM role to assume in this account. Choose a read-only one.")],
    ['[data-instance-item="aws_accounts"] [data-field="regions"]', t("Regions this account is used in; pick one or more. The first is the default for cluster commands.")],
    ['[data-instance-item="aws_accounts"] [data-field="enabled"]', t("Turn this account on or off without deleting its row")],
    ['[data-action="add-instance"][data-group="aws_eks_clusters"]', t("Add an EKS cluster that is reached through a PrivateLink endpoint")],
    ['[data-instance-item="aws_eks_clusters"] [data-field="account"]', t("The AWS account this cluster belongs to, one of the rows above")],
    ['[data-instance-item="aws_eks_clusters"] [data-field="cluster"]', t("The EKS cluster name")],
    ['[data-instance-item="aws_eks_clusters"] [data-field="region"]', t("Only needed when the same cluster name exists in several regions of this account")],
    ['[data-instance-item="aws_eks_clusters"] [data-field="private_endpoint"]', t("The PrivateLink address kubectl connects to instead of the endpoint AWS reports")],
    ['[data-instance-item="aws_eks_clusters"] [data-field="server_ca"]', t("Whose certificate answers at the private endpoint: the cluster's own (the endpoint passes TLS through; keep the cluster CA) or the endpoint's own (it terminates TLS; the runtime's trust store verifies it). The assistant's aws-auth eks endpoint command tells which.")],
    ['[data-instance-item="aws_eks_clusters"] [data-field="tls_server_name"]', t("Leave empty: the certificate is verified under the cluster's hostname (cluster CA) or the endpoint's hostname (system trust store). Set only if the platform team says the certificate carries another name.")],
    ['[data-instance-item="aws_eks_clusters"] [data-field="enabled"]', t("Turn this row on or off without deleting it")],
    // Troubleshooting CLIs (nexus, splunk, pgsql). Scoped before the
    // generic card hints: their name is the --instance the assistant passes,
    // their username is rarely an email, and pgsql has no token at all.
    ['input[name="nexus_enabled"]', t("Let your assistants look up artifacts in Nexus (read-only)")],
    ['input[name="nexus_default_instance"]', t("Instance used when a nexus command does not name one with --instance")],
    ['[data-action="add-instance"][data-group="nexus"]', t("Connect another Nexus repository manager")],
    ['[data-test-target="nexus"]', t("List repositories on the default Nexus instance with these credentials")],
    ['[data-instance-item="nexus"] [data-field="url"]', t("Nexus base address, for example https://nexus.example.com")],
    ['[data-instance-item="nexus"] [data-field="username"]', t("Read-only account. Leave blank with the token for anonymous reads.")],
    ['[data-instance-item="nexus"] [data-field="token"]', t("Nexus user token for this account, preferred over the password")],
    ['input[name="heet_enabled"]', t("Let your assistants look up engineering metrics in HEET (read-only)")],
    ['input[name="heet_default_instance"]', t("Instance used when a heet command does not name one with --instance")],
    ['[data-action="add-instance"][data-group="heet"]', t("Connect another HEET environment")],
    ['[data-test-target="heet"]', t("Read the data update status of the default HEET instance with this token")],
    ['[data-instance-item="heet"] [data-field="url"]', t("Address of the HEET API, the part before paths such as /people/v2")],
    ['[data-instance-item="heet"] [data-field="token"]', t("Your HEET token, pasted as HEET issued it. Test tells you when it expires.")],
    ['[data-instance-item="heet"] [data-field="application_name"]', t("The name the assistant gives itself to HEET on every request; blank means efp")],
    ['input[name="splunk_enabled"]', t("Let your assistants run Splunk searches (read-only, always time-bounded)")],
    ['input[name="splunk_default_instance"]', t("Instance used when a splunk command does not name one with --instance")],
    ['[data-action="add-instance"][data-group="splunk"]', t("Connect another Splunk deployment")],
    ['[data-test-target="splunk"]', t("Check these credentials against the default Splunk management API")],
    ['[data-instance-item="splunk"] [data-field="url"]', t("Management API address with its port, usually 8089, not the web UI")],
    ['[data-instance-item="splunk"] [data-field="username"]', t("Only needed without a token")],
    ['[data-instance-item="splunk"] [data-field="token"]', t("Authentication token from Splunk Settings, Tokens")],
    ['[data-instance-item="splunk"] [data-field="default_index"]', t("Index searched when a query does not name one")],
    ['[data-instance-item="splunk"] [data-field="default_earliest"]', t("Time range applied when a request gives none, for example -1h or -24h")],
    ['[data-instance-item="splunk"] [data-field="max_results"]', t("Largest number of events a search may return: 1 to 10000")],
    ['input[name="pgsql_enabled"]', t("Let your assistants inspect schemas and query PostgreSQL")],
    ['input[name="pgsql_default_instance"]', t("Instance used when a pgsql command does not name one with --instance")],
    ['select[name="pgsql_access"]', t("Read-only: the assistant's pgsql tool refuses every statement that changes data or server state before it connects, whatever the role allows. Read-write: the database role decides. Applies to every instance.")],
    ['select[name="pgsql_sslmode"]', t("TLS mode for every instance: require unless the servers offer a certificate the runtime can verify; prefer only for databases without TLS")],
    ['input[name="pgsql_statement_timeout_seconds"]', t("Server-side statement timeout for every query the assistant runs; blank means the runtime's default of 30 seconds")],
    ['input[name="pgsql_max_rows"]', t("Most rows one query may return, whatever --limit the assistant asks for; blank means the runtime's default of 5000")],
    ['[data-action="add-instance"][data-group="pgsql"]', t("Connect another PostgreSQL database")],
    ['[data-test-target="pgsql"]', t("Check that the default database host and port answer from the Portal, through the proxy the runtime would use. Credentials are verified inside the runtime.")],
    ['[data-instance-item="pgsql"] [data-field="host"]', t("Database host name or address")],
    ['[data-instance-item="pgsql"] [data-field="port"]', t("TCP port, 5432 unless your DBA says otherwise")],
    ['[data-instance-item="pgsql"] [data-field="database"]', t("Database name to connect to")],
    ['[data-instance-item="pgsql"] [data-field="username"]', t("A read-only role: SELECT on what the assistant may see, nothing else")],
    ['[data-instance-item="pgsql"] [data-field="password"]', t("Password of the role")],
    ['[data-instance-item="nexus"] [data-field="name"], [data-instance-item="splunk"] [data-field="name"], [data-instance-item="pgsql"] [data-field="name"], [data-instance-item="heet"] [data-field="name"]', t("Short name for this instance. The assistant passes it as --instance.")],
    ['[data-instance-item] [data-field="name"]', t("A label for this connection, shown to the assistant")],
    ['[data-instance-item="jira"] [data-field="url"]', t("Jira site address, for example https://yourcompany.atlassian.net")],
    ['[data-instance-item="confluence"] [data-field="url"]', t("Confluence address, usually the site URL followed by /wiki")],
    ['[data-instance-item] [data-field="username"]', t("The account email for this site")],
    ['[data-instance-item] [data-field="password"]', t("Use an API token instead where the site supports it")],
    ['[data-instance-item] [data-field="token"]', t("API token — preferred over a password")],
    ['[data-instance-item] [data-field="project"]', t("Default Jira project key, for example ENG")],
    ['[data-instance-item] [data-field="space"]', t("Default Confluence space key")],
    ['[data-instance-item] [data-field="api_version"]', t("Leave on Auto unless the site needs a specific REST version")],
    ['[data-instance-item] [data-field="enabled"]', t("Turn this single connection on or off without deleting it")],
    ['input[name="mobile_enabled"]', t("Let your assistants drive mobile test devices")],
    ['input[name="aws_enabled"]', t("Let your assistants reach AWS with these credentials")],
    ['input[name="aws_domain"]', t("Directory domain the sign-in account belongs to, for example HBEU")],
    ['input[name="aws_username"]', t("Directory account aws-auth signs in with")],
    ['input[name="aws_password"]', t("Password of the sign-in account. Not needed for the assume-role provider.")],
    ['select[name="aws_provider"]', t("How aws-auth signs in: ADFS with an assumed role (default), saml2aws, or an assume-role chain from a source profile")],
    ['input[name="aws_idp_url"]', t("ADFS IdP-initiated sign-on URL. Only the saml2aws provider uses it.")],
    ['input[name="aws_source_profile"]', t("AWS CLI profile whose credentials start the assume-role chain. Only the assume-role provider uses it.")],
    ['input[name="aws_default_account"]', t("Account name or id aws-auth uses when a command does not name one")],
    ['input[name="aws_default_region"]', t("Region used when an account lists none, for example ap-east-1")],
    ['input[name="aws_session_duration_seconds"]', t("How long each assumed-role session lasts: 900 to 43200 seconds (15 minutes to 12 hours)")],
    ['input[name="aws_kubeconfig_path"]', t("Where aws-auth writes the kubeconfig for EKS clusters. Leave blank for the default.")],
    ['input[name="jenkins_enabled"]', t("Let your assistants trigger and read Jenkins jobs")],
    ['[data-action="add-instance"][data-group="jenkins"]', t("Connect another Jenkins controller")],
    ['[data-test-target="jenkins"]', t("Check these credentials against the default Jenkins controller")],
    ['input[name="git_user_name"]', t("Name recorded as the author on commits the assistant makes")],
    ['input[name="git_user_email"]', t("Email recorded as the author on commits the assistant makes")],
    ["#connector-settings-form button[type=\"submit\"]", t("Save this connector for all your assistants. Idle ones restart to pick it up; busy ones ask you to restart them.")],
    ["[data-restart-agent-id]", t("Restart this assistant now so it uses your latest connector settings")],

    // --- assistant create/edit wizard ---
    ['[data-load-branches], [data-edit-load-branches]', t("Fetch the branch list from this repository")],
    ['input[name="agent_settings_repo_url"]', t("Repository holding the instructions that shape how this assistant behaves. Leave empty for the configured default.")],
    ['input[name="skill_repo_url"]', t("Repository of packaged skills to install. Leave empty for the configured default.")],
  ];

  var compiledHints = null;

  function hintFromRegistry(el) {
    if (!compiledHints) compiledHints = HINTS;
    for (var i = 0; i < compiledHints.length; i += 1) {
      try {
        if (el.matches(compiledHints[i][0])) return compiledHints[i][1];
      } catch (_error) { /* skip a selector this browser rejects */ }
    }
    return "";
  }

  function tooltipTextFor(el) {
    if (!el || el.nodeType !== 1) return "";

    // A legacy title is retired either way, so the native bubble can never
    // double up. Keep the element's accessible name: an icon-only button whose
    // only name was the title would otherwise go mute.
    var title = el.getAttribute("title");
    if (title && title.trim()) {
      title = title.trim();
      el.removeAttribute("title");
      if (!el.getAttribute("aria-label") && !(el.textContent || "").trim()) {
        el.setAttribute("aria-label", title);
      }
    } else {
      title = "";
    }

    var explicit = el.getAttribute("data-tooltip");
    if (explicit && explicit.trim()) return explicit.trim();

    // Registry beats a legacy title: most of those just repeated the visible
    // label ("Sessions", "Tasks"), which is not a hint. Resolve once and cache
    // on the element so repeated hovers and cloned cards cost nothing.
    if (el.dataset.tooltipResolved !== "1") {
      el.dataset.tooltipResolved = "1";
      var registryHint = hintFromRegistry(el);
      if (registryHint) {
        el.setAttribute("data-tooltip", registryHint);
        return registryHint;
      }
      if (title) {
        el.setAttribute("data-tooltip", title);
        return title;
      }
      return "";
    }

    return title || "";
  }

  function place(el) {
    var target = el.getBoundingClientRect();
    var box = bubble.getBoundingClientRect();
    var preferred = el.getAttribute("data-tooltip-placement") || "top";

    var placement = preferred;
    if (placement === "top" && target.top - box.height - GAP_PX < VIEWPORT_MARGIN_PX) placement = "bottom";
    else if (placement === "bottom" && target.bottom + box.height + GAP_PX > window.innerHeight - VIEWPORT_MARGIN_PX) placement = "top";
    else if (placement === "left" && target.left - box.width - GAP_PX < VIEWPORT_MARGIN_PX) placement = "right";
    else if (placement === "right" && target.right + box.width + GAP_PX > window.innerWidth - VIEWPORT_MARGIN_PX) placement = "left";

    var top;
    var left;
    if (placement === "top" || placement === "bottom") {
      top = placement === "top" ? target.top - box.height - GAP_PX : target.bottom + GAP_PX;
      left = target.left + target.width / 2 - box.width / 2;
    } else {
      top = target.top + target.height / 2 - box.height / 2;
      left = placement === "left" ? target.left - box.width - GAP_PX : target.right + GAP_PX;
    }

    // Keep the bubble on screen, then point the arrow at the target anyway.
    var maxLeft = window.innerWidth - box.width - VIEWPORT_MARGIN_PX;
    var maxTop = window.innerHeight - box.height - VIEWPORT_MARGIN_PX;
    var clampedLeft = Math.max(VIEWPORT_MARGIN_PX, Math.min(left, maxLeft));
    var clampedTop = Math.max(VIEWPORT_MARGIN_PX, Math.min(top, maxTop));

    bubble.dataset.placement = placement;
    bubble.style.top = Math.round(clampedTop) + "px";
    bubble.style.left = Math.round(clampedLeft) + "px";

    if (placement === "top" || placement === "bottom") {
      var centre = target.left + target.width / 2 - clampedLeft;
      arrow.style.left = Math.round(Math.max(10, Math.min(centre, box.width - 10))) + "px";
      arrow.style.top = "";
    } else {
      var middle = target.top + target.height / 2 - clampedTop;
      arrow.style.top = Math.round(Math.max(10, Math.min(middle, box.height - 10))) + "px";
      arrow.style.left = "";
    }
  }

  function show(el, text) {
    ensureBubble();
    currentTarget = el;
    bubble.querySelector(".portal-tooltip-text").textContent = text;

    seq += 1;
    var id = "portal-tooltip-" + seq;
    bubble.id = id;
    // Only describe; the element keeps its own accessible name.
    if (!el.getAttribute("aria-describedby")) {
      el.setAttribute("aria-describedby", id);
      el.dataset.tooltipDescribed = "1";
    }

    bubble.classList.add("is-measuring");
    bubble.classList.add("is-visible");
    place(el);
    bubble.classList.remove("is-measuring");
  }

  function hideTooltip() {
    window.clearTimeout(showTimer);
    showTimer = 0;
    if (currentTarget) {
      if (currentTarget.dataset.tooltipDescribed === "1") {
        currentTarget.removeAttribute("aria-describedby");
        delete currentTarget.dataset.tooltipDescribed;
      }
      currentTarget = null;
    }
    if (bubble && bubble.classList.contains("is-visible")) {
      bubble.classList.remove("is-visible");
      lastHiddenAt = Date.now();
    }
  }

  function scheduleShow(el, immediate) {
    var text = tooltipTextFor(el);
    if (!text) return;
    if (currentTarget === el && bubble && bubble.classList.contains("is-visible")) return;

    window.clearTimeout(showTimer);
    var withinGrace = Date.now() - lastHiddenAt < GRACE_MS;
    var delay = immediate || withinGrace ? 0 : SHOW_DELAY_MS;
    showTimer = window.setTimeout(function () {
      // The pointer may have left, or the element may have been swapped out.
      if (!el.isConnected) return;
      show(el, tooltipTextFor(el) || text);
    }, delay);
  }

  function candidateFromEvent(event) {
    var direct = event.target && event.target.closest ? event.target.closest(SELECTOR) : null;
    if (direct) return direct;
    // Disabled controls never dispatch mouse events, and they carry some of the
    // most useful hints ("Select an assistant first"), so look under the pointer.
    if (typeof event.clientX !== "number") return null;
    var under = document.elementFromPoint(event.clientX, event.clientY);
    return under && under.closest ? under.closest(SELECTOR) : null;
  }

  document.addEventListener("mouseover", function (event) {
    if (pointerIsCoarse) return;
    var el = candidateFromEvent(event);
    if (!el) {
      if (currentTarget) hideTooltip();
      return;
    }
    if (el === currentTarget) return;
    hideTooltip();
    scheduleShow(el, false);
  });

  document.addEventListener("mouseout", function (event) {
    if (!currentTarget && !showTimer) return;
    var to = event.relatedTarget;
    if (to && currentTarget && currentTarget.contains(to)) return;
    var next = to && to.closest ? to.closest(SELECTOR) : null;
    if (next === currentTarget && next) return;
    hideTooltip();
  });

  // Keyboard users get the same hints; native title never gave them any.
  document.addEventListener("focusin", function (event) {
    var el = event.target && event.target.closest ? event.target.closest(SELECTOR) : null;
    if (!el) return;
    // Only for keyboard focus — clicking a button shouldn't pop its own hint.
    if (!el.matches(":focus-visible")) return;
    hideTooltip();
    scheduleShow(el, true);
  });

  document.addEventListener("focusout", function () {
    hideTooltip();
  });

  // A hint must never outlive what it describes or sit stale over the page.
  document.addEventListener("click", hideTooltip, true);
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") hideTooltip();
  });
  window.addEventListener("scroll", hideTooltip, true);
  window.addEventListener("resize", hideTooltip);
  window.addEventListener("blur", hideTooltip);

  document.addEventListener("pointerdown", function (event) {
    pointerIsCoarse = event.pointerType === "touch" || event.pointerType === "pen";
    if (pointerIsCoarse) hideTooltip();
  }, true);

  function setTooltip(el, text) {
    if (!el) return;
    if (text) {
      el.setAttribute("data-tooltip", text);
      el.removeAttribute("title");
    } else {
      el.removeAttribute("data-tooltip");
      if (currentTarget === el) hideTooltip();
    }
  }

  window.setTooltip = setTooltip;
  window.hideTooltip = hideTooltip;
})();
