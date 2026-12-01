import asyncio
import base64
import json
import socket
import ssl
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlparse

import httpx

from app.schemas.runtime_profile import HEET_DEFAULT_APPLICATION_NAME, PGSQL_DEFAULT_PORT
from app.services import connector_http
from app.services.ai_platform_config import (
    IMAGE_ANALYSIS_SECTION,
    materialize_ai_platform_llm_config,
    materialize_image_analysis_config,
)
from app.services.proxy_plan import (
    DEFAULT_NO_PROXY,
    KIND_NONE,
    KIND_PROXY,
    SOURCE_ASSIGNMENT,
    SOURCE_DEFAULT,
    SOURCE_NO_PROXY,
    ProxyChoice,
    ProxyPlan,
    build_proxy_plan,
    hostname_of,
    no_proxy_exempts,
)
from app.services.tls_trust import describe_verification_failure, trust_context

PGSQL_PROBE_TIMEOUT_SECONDS = 5


class RuntimeProfileTestService:
    def __init__(self, settings=None) -> None:
        self.settings = settings

    @staticmethod
    def _llm_base_url(llm_cfg: dict, default: str) -> str:
        for key in ("base_url", "api_base", "baseURL", "endpoint"):
            value = str(llm_cfg.get(key) or "").strip()
            if value:
                return value.rstrip("/")
        return default

    # 1x1 transparent PNG: enough for the gateway to accept or reject image content.
    _IMAGE_ANALYSIS_SMOKE_IMAGE = (
        "data:image/png;base64,"
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
    )

    async def run_test(self, target: str, config: dict, *, proxy_name: str | None = None) -> tuple[bool, str]:
        if target == "proxy":
            return await self._test_proxy(config, proxy_name=proxy_name)
        if target == "github":
            return await self._test_github(config)
        if target == "jira":
            return await self._test_jira(config)
        if target == "confluence":
            return await self._test_confluence(config)
        if target == "jenkins":
            return await self._test_jenkins(config)
        if target == "nexus":
            return await self._test_nexus(config)
        if target == "splunk":
            return await self._test_splunk(config)
        if target == "heet":
            return await self._test_heet(config)
        if target == "pgsql":
            return await self._test_pgsql(config)
        if target == "llm":
            return await self._test_llm(config)
        if target == IMAGE_ANALYSIS_SECTION:
            return await self._test_image_analysis(config)
        return False, f"Unsupported test target: {target}"

    # ------------------------------------------------------------------
    # Instance sections tested against their default instance
    # ------------------------------------------------------------------

    @staticmethod
    def _default_instance(section_cfg: dict) -> dict | None:
        """The instance a test runs against: the named default, else the first.

        Mirrors the CLI, which uses the section's default_instance when a
        command carries no --instance. A disabled default is skipped, since
        the assistant could not use it either.
        """
        return connector_http.default_instance(section_cfg)

    @staticmethod
    def _basic_auth_header(username: str, secret: str) -> dict:
        return connector_http.basic_auth_header(username, secret)

    # ------------------------------------------------------------------
    # Egress: along the path the runtime's tool would take
    # ------------------------------------------------------------------

    @staticmethod
    def _egress(config: dict, connector: str, host: str, instance_setting: str | None = None) -> tuple[ProxyChoice, ProxyPlan]:
        """Where the runtime's connection from ``connector`` to ``host`` leaves:
        the proxy the Proxy connector assigns it (or the default), or a direct
        connection; see app/services/proxy_plan.py. Shared with the starter-card
        pickers (app/services/connector_http.py), so they leave the same way."""
        return connector_http.egress(config, connector, host, instance_setting)

    @staticmethod
    def _no_proxy_exempts(host: str, no_proxy) -> bool:
        """Whether NO_PROXY keeps host off the proxy, with the runtime's default
        list when the proxy sets none (app/services/proxy_plan.py)."""
        return no_proxy_exempts(host, str(no_proxy or "").strip() or DEFAULT_NO_PROXY)

    @staticmethod
    def _client_kwargs(choice: ProxyChoice, plan: ProxyPlan) -> dict:
        """httpx client arguments for a probe along ``choice``.

        Without a configured Proxy connector the Portal keeps probing the way it
        always did (its own environment); with one, the probe goes exactly
        where the runtime's tool goes, the Portal's environment left aside.
        Every probe verifies TLS against the shared trust context (system
        store, certifi, PORTAL_CA_BUNDLE), so ``trust_env=False`` changes the
        path and not what is trusted.
        """
        return connector_http.client_kwargs(choice, plan)

    @staticmethod
    def _path_text(choice: ProxyChoice, connector_label: str) -> str:
        """How the probe went, for the message; never the proxy credentials."""
        if choice.kind == KIND_PROXY:
            entry = choice.entry
            if entry is None:
                parsed = urlparse(choice.url)
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                return f" through the proxy at {parsed.hostname}:{port}"
            if choice.source == SOURCE_DEFAULT:
                origin = "the Proxy connector"
            else:
                origin = f"the Proxy connector's {entry.name}"
            return f" through the proxy at {entry.address()} ({origin})"
        if choice.kind == KIND_NONE:
            if choice.source == SOURCE_NO_PROXY:
                return " (direct: NO_PROXY of the Proxy connector exempts this host)"
            if choice.source == SOURCE_ASSIGNMENT:
                return f" (direct: the Proxy connector assigns none to {connector_label})"
        return ""

    @staticmethod
    def _instance_label(instance: dict, fallback: str) -> str:
        return str(instance.get("name") or fallback)

    async def _test_jenkins(self, config: dict) -> tuple[bool, str]:
        jenkins_cfg = config.get("jenkins") if isinstance(config.get("jenkins"), dict) else {}
        if not bool(jenkins_cfg.get("enabled")):
            return False, "Jenkins test requires jenkins.enabled=true."
        instance = self._default_instance(jenkins_cfg)
        base_url = str((instance or {}).get("url") or "").strip().rstrip("/")
        if not instance or not base_url:
            return False, "No usable Jenkins instance found. Provide a URL, and a username with an API token or password."

        username = str(instance.get("username") or "").strip()
        secret = str(instance.get("token") or instance.get("password") or "").strip()
        headers = self._basic_auth_header(username, secret) if username and secret else {}
        choice, plan = self._egress(config, "jenkins", hostname_of(base_url), instance.get("proxy"))
        ok, message, data = await self._http_request(
            method="GET",
            url=f"{base_url}/whoAmI/api/json",
            headers={**headers, "Accept": "application/json"},
            timeout=15.0,
            client_kwargs=self._client_kwargs(choice, plan),
        )
        if not ok:
            return False, message + self._path_text(choice, "Jenkins")
        who = data if isinstance(data, dict) else {}
        name = self._instance_label(instance, base_url)
        # whoAmI answers 200 for anonymous callers too; say which it was so a
        # rejected credential that Jenkins quietly downgraded is not read as OK.
        if who.get("authenticated") is True:
            return True, f"Jenkins connection OK for {name} as {who.get('name') or username or 'unknown user'}."
        return True, f"Jenkins reachable for {name}, but the request was not authenticated (anonymous access)."

    async def _test_nexus(self, config: dict) -> tuple[bool, str]:
        nexus_cfg = config.get("nexus") if isinstance(config.get("nexus"), dict) else {}
        if not bool(nexus_cfg.get("enabled")):
            return False, "Nexus test requires nexus.enabled=true."
        instance = self._default_instance(nexus_cfg)
        base_url = str((instance or {}).get("url") or "").strip().rstrip("/")
        if not instance or not base_url:
            return False, "No usable Nexus instance found. Provide a URL; add a username with a token or password unless anonymous reads are allowed."

        username = str(instance.get("username") or "").strip()
        secret = str(instance.get("token") or instance.get("password") or "").strip()
        headers = self._basic_auth_header(username, secret) if username and secret else {}
        choice, plan = self._egress(config, "nexus", hostname_of(base_url), instance.get("proxy"))
        ok, message, data = await self._http_request(
            method="GET",
            url=f"{base_url}/service/rest/v1/repositories",
            headers={**headers, "Accept": "application/json"},
            timeout=15.0,
            client_kwargs=self._client_kwargs(choice, plan),
        )
        if not ok:
            return False, message + self._path_text(choice, "Nexus")
        name = self._instance_label(instance, base_url)
        count = len(data) if isinstance(data, list) else 0
        mode = "authenticated" if headers else "anonymous"
        return True, f"Nexus connection OK for {name} ({mode}): {count} repositories visible."

    async def _test_heet(self, config: dict) -> tuple[bool, str]:
        heet_cfg = config.get("heet") if isinstance(config.get("heet"), dict) else {}
        if not bool(heet_cfg.get("enabled")):
            return False, "HEET test requires heet.enabled=true."
        instance = self._default_instance(heet_cfg)
        base_url = str((instance or {}).get("url") or "").strip().rstrip("/")
        if not instance or not base_url:
            return False, "No usable HEET instance found. Provide the API URL and a token."

        # HEET takes the token bare, with no Bearer in front of it, and wants
        # the caller named beside it. The heet CLI sends the same two headers
        # (engineering-flow-platform-tools internal/heet/client.go); keep the
        # two the same, or the token a member's Test proved is not what the
        # assistant sends.
        token = str(instance.get("token") or "").strip()
        application_name = str(instance.get("application_name") or "").strip() or HEET_DEFAULT_APPLICATION_NAME
        headers = {"Accept": "application/json", "application-name": application_name}
        if token:
            headers["Authorization"] = token
        choice, plan = self._egress(config, "heet", hostname_of(base_url), instance.get("proxy"))
        ok, message, _ = await self._http_request(
            method="GET",
            url=f"{base_url}/update-status",
            headers=headers,
            timeout=15.0,
            client_kwargs=self._client_kwargs(choice, plan),
        )
        expiry = heet_token_expiry(token)
        if not ok:
            if expiry is not None and expiry <= datetime.now(timezone.utc):
                message += f" The token expired on {_hong_kong_time(expiry)}; paste a new one."
            return False, message + self._path_text(choice, "HEET")
        name = self._instance_label(instance, base_url)
        if not token:
            return True, f"HEET reachable for {name}, but no token is set (anonymous access)."
        valid_until = f" The token is valid until {_hong_kong_time(expiry)}." if expiry is not None else ""
        return True, f"HEET connection OK for {name}.{valid_until}"

    async def _test_splunk(self, config: dict) -> tuple[bool, str]:
        splunk_cfg = config.get("splunk") if isinstance(config.get("splunk"), dict) else {}
        if not bool(splunk_cfg.get("enabled")):
            return False, "Splunk test requires splunk.enabled=true."
        instance = self._default_instance(splunk_cfg)
        base_url = str((instance or {}).get("url") or "").strip().rstrip("/")
        if not instance or not base_url:
            return False, "No usable Splunk instance found. Provide the management API URL (port 8089) and a token or username+password."

        token = str(instance.get("token") or "").strip()
        username = str(instance.get("username") or "").strip()
        password = str(instance.get("password") or "").strip()
        if token:
            headers = {"Authorization": f"Bearer {token}"}
        elif username and password:
            headers = self._basic_auth_header(username, password)
        else:
            return False, "Splunk test needs an authentication token, or a username and password."
        choice, plan = self._egress(config, "splunk", hostname_of(base_url), instance.get("proxy"))
        ok, message, data = await self._http_request(
            method="GET",
            url=f"{base_url}/services/authentication/current-context?output_mode=json",
            headers={**headers, "Accept": "application/json"},
            timeout=15.0,
            client_kwargs=self._client_kwargs(choice, plan),
        )
        if not ok:
            return False, message + self._path_text(choice, "Splunk")
        name = self._instance_label(instance, base_url)
        entries = (data or {}).get("entry") if isinstance(data, dict) else None
        who = ""
        if isinstance(entries, list) and entries and isinstance(entries[0], dict):
            content = entries[0].get("content") if isinstance(entries[0].get("content"), dict) else {}
            who = str(content.get("username") or entries[0].get("name") or "").strip()
        return True, f"Splunk connection OK for {name} as {who or username or 'token user'}."

    async def _test_pgsql(self, config: dict) -> tuple[bool, str]:
        """Reachability only, along the path the pgsql CLI takes inside the
        runtime: a CONNECT tunnel through the proxy the Proxy connector
        assigns to PostgreSQL unless its NO_PROXY says direct. The Portal
        often cannot resolve the database itself (that is what the proxy is
        for), so a direct probe would say nothing about the runtime. The
        credentials are exercised where they are used, by `pgsql auth test`."""
        pgsql_cfg = config.get("pgsql") if isinstance(config.get("pgsql"), dict) else {}
        if not bool(pgsql_cfg.get("enabled")):
            return False, "PostgreSQL test requires pgsql.enabled=true."
        instance = self._default_instance(pgsql_cfg)
        host = str((instance or {}).get("host") or "").strip()
        if not instance or not host:
            return False, "No usable PostgreSQL instance found. Provide a host, database and username."
        try:
            port = int(instance.get("port") or PGSQL_DEFAULT_PORT)
        except (TypeError, ValueError):
            port = PGSQL_DEFAULT_PORT
        name = self._instance_label(instance, host)
        choice, _plan = self._egress(config, "pgsql", host)
        path = self._path_text(choice, "PostgreSQL")
        try:
            if choice.kind == KIND_PROXY:
                await asyncio.to_thread(self._tcp_connect_via_proxy, choice.proxy_url, host, port)
            else:
                await asyncio.to_thread(self._tcp_connect, host, port)
        except OSError as exc:
            verification = describe_verification_failure(exc, host=urlparse(choice.proxy_url).hostname or host) if choice.kind == KIND_PROXY else None
            if verification:
                return False, f"PostgreSQL connection failed for {name} at {host}:{port}{path}: {verification}"
            return False, f"PostgreSQL connection failed for {name} at {host}:{port}{path}: {exc}"
        return (
            True,
            f"PostgreSQL TCP reachability OK for {name}: {host}:{port}{path}. "
            "Credentials are verified inside the runtime by `pgsql auth test`.",
        )

    @staticmethod
    def _tcp_connect(host: str, port: int) -> None:
        """Open and close one TCP connection, in a worker thread.

        socket.create_connection blocks for as long as an unreachable host takes
        to fail, and its DNS lookup is not bounded by the timeout at all. Run on
        the event loop, that stalls every request the Portal is serving, and an
        unreachable database is the common case here, not the exception.
        """
        with socket.create_connection((host, port), timeout=PGSQL_PROBE_TIMEOUT_SECONDS):
            pass

    @staticmethod
    def _tcp_connect_via_proxy(proxy_url: str, host: str, port: int) -> None:
        """Ask the proxy for a CONNECT tunnel to host:port, in a worker thread.

        The host name goes to the proxy unresolved, as the pgsql CLI sends it,
        so a name only the proxy can resolve is still checked. Anything but a
        200 is a refusal and is reported with the proxy's answer; the proxy's
        credentials go into Proxy-Authorization and never into an error.
        """
        parsed = urlparse(proxy_url)
        scheme = (parsed.scheme or "http").lower()
        proxy_host = parsed.hostname or ""
        if scheme not in {"http", "https"} or not proxy_host:
            raise OSError(f"the proxy must be an http:// or https:// URL with a host, not {scheme}://")
        proxy_port = parsed.port or (443 if scheme == "https" else 80)
        target = f"{host}:{port}"
        sock = socket.create_connection((proxy_host, proxy_port), timeout=PGSQL_PROBE_TIMEOUT_SECONDS)
        try:
            sock.settimeout(PGSQL_PROBE_TIMEOUT_SECONDS)
            if scheme == "https":
                sock = trust_context().wrap_socket(sock, server_hostname=proxy_host)
            request = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
            username, password = unquote(parsed.username or ""), unquote(parsed.password or "")
            if username or password:
                token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
                request += f"Proxy-Authorization: Basic {token}\r\n"
            request += "\r\n"
            sock.sendall(request.encode("utf-8"))
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 8192:
                chunk = sock.recv(1024)
                if not chunk:
                    break
                head += chunk
        finally:
            sock.close()
        status_line = head.split(b"\r\n", 1)[0].decode("latin-1", "replace").strip()
        parts = status_line.split(" ", 2)
        if len(parts) < 2 or not parts[0].startswith("HTTP/"):
            raise OSError(f"proxy {proxy_host}:{proxy_port} gave no HTTP answer to CONNECT {target}")
        if parts[1] != "200":
            raise OSError(f"proxy {proxy_host}:{proxy_port} answered CONNECT {target} with {status_line.split(' ', 1)[1]}")

    async def _test_proxy(self, config: dict, proxy_name: str | None = None) -> tuple[bool, str]:
        """TCP reachability of one named proxy (the default when none is named)."""
        proxy_cfg = config.get("proxy") if isinstance(config.get("proxy"), dict) else {}
        if not bool(proxy_cfg.get("enabled")):
            return False, "Proxy test requires proxy.enabled=true."

        plan = build_proxy_plan(proxy_cfg)
        wanted = str(proxy_name or "").strip()
        entry = plan.entry(wanted) if wanted else plan.default
        if entry is None:
            if wanted:
                return False, f"No proxy named {wanted} is saved; add it with a name and an http(s) URL, then test it."
            return False, "Proxy URL is required."

        parsed = urlparse(entry.url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False, "Proxy URL must be a valid http(s) URL with a hostname."

        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            await asyncio.to_thread(self._tcp_connect, host, port)
            return True, f"Proxy TCP reachability OK for {entry.name}: {host}:{port}."
        except OSError as exc:
            return False, f"Proxy connection failed for {entry.name} at {host}:{port}: {exc}"

    async def _test_github(self, config: dict) -> tuple[bool, str]:
        github_cfg = config.get("github") if isinstance(config.get("github"), dict) else {}
        if not bool(github_cfg.get("enabled")):
            return False, "GitHub test requires github.enabled=true."

        token = str(github_cfg.get("api_token") or "").strip()
        if not token:
            return False, "GitHub API token is required."

        base_url = str(github_cfg.get("base_url") or "https://api.github.com").strip().rstrip("/")
        endpoint = f"{base_url}/user"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        }
        choice, plan = self._egress(config, "github", hostname_of(base_url))
        return await self._http_json_smoke(
            method="GET",
            url=endpoint,
            headers=headers,
            payload=None,
            timeout=15.0,
            success_message_builder=lambda data: f"GitHub connection OK as {data.get('login') or 'unknown user'}.",
            client_kwargs=self._client_kwargs(choice, plan),
        )

    async def _test_jira(self, config: dict) -> tuple[bool, str]:
        jira_cfg = config.get("jira") if isinstance(config.get("jira"), dict) else {}
        if not bool(jira_cfg.get("enabled")):
            return False, "Jira test requires jira.enabled=true."

        instance = self._first_auth_instance(jira_cfg.get("instances") or [])
        if not instance:
            return False, "No usable Jira instance found. Provide URL plus one of: username+token, token-only, or username+password."

        base_url = str(instance.get("url") or "").strip().rstrip("/")
        endpoint = f"{base_url}/rest/api/2/myself"
        headers = self._build_auth(instance)
        choice, plan = self._egress(config, "jira", hostname_of(base_url), instance.get("proxy"))
        ok, message, data = await self._http_json_request(
            method="GET",
            url=endpoint,
            headers=headers,
            payload=None,
            timeout=15.0,
            client_kwargs=self._client_kwargs(choice, plan),
        )
        if not ok:
            return False, message + self._path_text(choice, "Jira")
        display = (data or {}).get("displayName") or (data or {}).get("accountId") or "unknown"
        name = str(instance.get("name") or base_url)
        return True, f"Jira connection OK for {name} as {display}."

    async def _test_confluence(self, config: dict) -> tuple[bool, str]:
        confluence_cfg = config.get("confluence") if isinstance(config.get("confluence"), dict) else {}
        if not bool(confluence_cfg.get("enabled")):
            return False, "Confluence test requires confluence.enabled=true."

        instance = self._first_auth_instance(confluence_cfg.get("instances") or [])
        if not instance:
            return False, "No usable Confluence instance found. Provide URL plus one of: username+token, token-only, or username+password."

        base_url = str(instance.get("url") or "").strip().rstrip("/")
        endpoint = f"{base_url}/rest/api/space?limit=1"
        headers = self._build_auth(instance)
        choice, plan = self._egress(config, "confluence", hostname_of(base_url), instance.get("proxy"))
        ok, message, _data = await self._http_json_request(
            method="GET",
            url=endpoint,
            headers=headers,
            payload=None,
            timeout=15.0,
            client_kwargs=self._client_kwargs(choice, plan),
        )
        if not ok:
            return False, message + self._path_text(choice, "Confluence")
        name = str(instance.get("name") or base_url)
        return True, f"Confluence connection OK for {name}."

    async def _test_llm(self, config: dict) -> tuple[bool, str]:
        from app.contracts.llm_catalog import normalize_provider

        llm_cfg = config.get("llm") if isinstance(config.get("llm"), dict) else {}
        llm_cfg = materialize_ai_platform_llm_config(llm_cfg, settings=self.settings)
        provider = normalize_provider(llm_cfg.get("provider"))
        model = str(llm_cfg.get("model") or "").strip()

        if not model:
            return False, "LLM model is required."

        if provider == "ai_platform":
            return await self._test_ai_platform(llm_cfg, model, config=config)

        api_key = str(llm_cfg.get("api_key") or "").strip()
        if not api_key:
            return False, "LLM API key is required."

        api_base = self._llm_base_url(llm_cfg, "https://api.githubcopilot.com")
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2023-06-01",
            "Accept": "application/vnd.github.copilot-chat-preview+json",
            "copilot-integration-id": "vscode-chat",
        }
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": "ping"}],
        }
        # Along the path the runtime's provider client takes: the proxy the
        # Proxy connector assigns to the model provider, or the default.
        choice, plan = self._egress(config, "llm", hostname_of(api_base))
        return await self._provider_request(
            provider,
            model,
            f"{api_base}/chat/completions",
            headers,
            payload,
            client_kwargs=self._client_kwargs(choice, plan),
            path_text=self._path_text(choice, "the model provider"),
        )

    async def _provider_request(
        self,
        provider: str,
        model: str,
        endpoint: str,
        headers: dict,
        payload: dict,
        *,
        success_label: str = "LLM smoke test OK",
        client_kwargs: dict | None = None,
        path_text: str = "",
    ) -> tuple[bool, str]:
        ok, message, _data = await self._http_json_request(
            method="POST",
            url=endpoint,
            headers=headers,
            payload=payload,
            timeout=20.0,
            client_kwargs=client_kwargs,
        )
        if not ok:
            return False, f"{provider}/{model} test failed: {message}{path_text}"
        return True, f"{success_label}: {provider}/{model}."

    async def _test_image_analysis(self, config: dict) -> tuple[bool, str]:
        """The Image analysis connector, the way inspect-image uses it: exchange
        the account for an iB2B token, then send one tiny image to
        chat/completions with the connector's model. Both requests leave
        through the proxy the Proxy connector assigns to image_analysis."""
        section = materialize_image_analysis_config(config.get(IMAGE_ANALYSIS_SECTION), settings=self.settings)
        if section is None:
            return False, "Turn on Image analysis before testing it."
        return await self._test_ai_platform(
            section,
            str(section.get("model") or ""),
            config=config,
            connector=IMAGE_ANALYSIS_SECTION,
            connector_label="Image analysis",
            image_data_uri=self._IMAGE_ANALYSIS_SMOKE_IMAGE,
        )

    @staticmethod
    def _ai_platform_endpoint_is_responses(endpoint: str) -> bool:
        path = urlparse(endpoint).path.rstrip("/").lower()
        return path.endswith("/responses") or path.endswith("/responses/compact")

    async def _test_ai_platform(
        self,
        llm_cfg: dict,
        model: str,
        *,
        config: dict | None = None,
        connector: str = "llm",
        connector_label: str = "the model provider",
        image_data_uri: str | None = None,
    ) -> tuple[bool, str]:
        """One AI Platform round trip: the iB2B exchange, then one request.

        ``llm_cfg`` is any section that carries a materialized ``ai_platform``
        block: the model provider's, or the Image analysis connector's.
        ``connector`` is whose proxy assignment the two requests follow and
        ``connector_label`` how a failure names the path. With
        ``image_data_uri`` the request is a chat/completions message holding
        that one image, which is what inspect-image sends.
        """
        ap = llm_cfg.get("ai_platform") if isinstance(llm_cfg.get("ai_platform"), dict) else {}
        chat = ap.get("chat") if isinstance(ap.get("chat"), dict) else {}
        responses = ap.get("responses") if isinstance(ap.get("responses"), dict) else {}
        ib2b = ap.get("ib2b") if isinstance(ap.get("ib2b"), dict) else {}
        auth = ap.get("auth") if isinstance(ap.get("auth"), dict) else {}
        # Mirror the runtime: it prefers the Responses endpoint when one is
        # configured. inspect-image only speaks chat/completions, which is
        # what an image smoke test stands in for.
        use_responses = bool(str(responses.get("uri") or "").strip()) and not image_data_uri
        endpoint_config = responses if use_responses else chat
        chat_host = str(endpoint_config.get("host") or chat.get("host") or "").strip()
        chat_uri = str(endpoint_config.get("uri") or "/v1/api/v1/chat/completions").strip()
        ib2b_host = str(ib2b.get("host") or "").strip()
        ib2b_uri = str(ib2b.get("uri") or "").strip()
        username = str(auth.get("username") or "").strip()
        password = str(auth.get("password") or "").strip()
        usercase = str(auth.get("usercase") or "").strip()
        trust_header = str(auth.get("trust_token_header") or "X-XXXX-E2E-Trust-Token").strip()
        prefix = str(auth.get("tracking_prefix") or "EFP").strip()
        token = str(auth.get("token") or "").strip()

        if not chat_host:
            return False, "AI Platform chat host is not configured in Portal."

        # Exchange username/password for a short-lived JWT via iB2B unless a token
        # was supplied directly.
        if not token:
            if not (username and password and usercase):
                return False, "AI Platform username, password, and usercase are required."
            if not (ib2b_host and ib2b_uri):
                return False, "AI Platform iB2B host/URI are not configured in Portal."
            exchange_url = self._join_url(ib2b_host, ib2b_uri)
            exchange_choice, exchange_plan = self._egress(config or {}, connector, hostname_of(exchange_url))
            ok, message, data = await self._http_json_request(
                method="POST",
                url=exchange_url,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                payload={
                    "input_token_state": {"token_type": "CREDENTIAL", "username": username, "password": password},
                    "output_token_state": {"token_type": "JWT"},
                },
                timeout=20.0,
                client_kwargs=self._client_kwargs(exchange_choice, exchange_plan),
            )
            if not ok:
                return False, f"AI Platform token exchange failed: {message}{self._path_text(exchange_choice, connector_label)}"
            token = str((data or {}).get("issued_token") or "").strip()
            if not token:
                return False, "AI Platform token exchange did not return issued_token."

        endpoint = self._join_url(chat_host, chat_uri)
        tracking = f"{prefix}-smoketest"
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            trust_header: token,
            "x-correlation-id": tracking,
            "x-usersession-id": tracking,
        }
        if self._ai_platform_endpoint_is_responses(endpoint):
            # The Responses gateway also expects the JWT as a Bearer token and
            # routes the use case through the URL rather than a ``user`` field.
            headers["Authorization"] = f"Bearer {token}"
            payload: dict = {"model": model, "input": "ping"}
        else:
            content: object = "ping"
            if image_data_uri:
                content = [
                    {"type": "text", "text": "ping"},
                    {"type": "image_url", "image_url": {"url": image_data_uri}},
                ]
            # No cap on the answer. This probe used to ask for one token, and a
            # reasoning model cannot finish in one: its thinking is counted
            # against the cap, so AI Platform answered HTTP 400 "Could not
            # finish the message because max_tokens or model output limit was
            # reached" and a working account failed its test (GPT-5.6 Luna,
            # 2026-11-24). The answer to "ping" is a few tokens anyway, and
            # neither the runtime nor the Responses probe above sends a cap.
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": content}],
            }
            if usercase:
                payload["user"] = usercase
        choice, plan = self._egress(config or {}, connector, hostname_of(endpoint))
        return await self._provider_request(
            "ai_platform",
            model,
            endpoint,
            headers,
            payload,
            success_label="Image analysis smoke test OK" if image_data_uri else "LLM smoke test OK",
            client_kwargs=self._client_kwargs(choice, plan),
            path_text=self._path_text(choice, connector_label),
        )

    @staticmethod
    def _join_url(host: str, uri: str) -> str:
        host = host.rstrip("/")
        uri = uri.strip()
        if uri.startswith("http://") or uri.startswith("https://"):
            return uri
        if not uri.startswith("/"):
            uri = "/" + uri
        return host + uri

    @staticmethod
    def _first_auth_instance(instances: list) -> dict | None:
        return connector_http.first_auth_instance(instances)

    @staticmethod
    def _build_auth(instance: dict) -> dict:
        return connector_http.instance_auth_headers(instance)

    async def _http_json_smoke(
        self,
        method: str,
        url: str,
        headers: dict,
        payload: dict | None,
        timeout: float,
        success_message_builder,
        client_kwargs: dict | None = None,
    ):
        ok, message, data = await self._http_json_request(
            method=method,
            url=url,
            headers=headers,
            payload=payload,
            timeout=timeout,
            client_kwargs=client_kwargs,
        )
        if not ok:
            return False, message
        return True, success_message_builder(data or {})

    async def _http_json_request(
        self,
        method: str,
        url: str,
        headers: dict,
        payload: dict | None,
        timeout: float,
        client_kwargs: dict | None = None,
    ) -> tuple[bool, str, dict | None]:
        ok, message, data = await self._http_request(
            method=method,
            url=url,
            headers=headers,
            json_payload=payload,
            timeout=timeout,
            client_kwargs=client_kwargs,
        )
        return ok, message, data if isinstance(data, dict) else None

    async def _http_request(
        self,
        method: str,
        url: str,
        headers: dict,
        timeout: float,
        json_payload: dict | None = None,
        client_kwargs: dict | None = None,
    ):
        """One request; returns (ok, message, parsed JSON of any shape or None).

        Nexus answers with a JSON list rather than an object, which is why this
        sits under the dict-only helper the older tests use. The failure message
        carries the status and the server's own error text, never the request
        headers. ``client_kwargs`` is the egress (_client_kwargs): the proxy the
        runtime's tool would use, or none; without one the probe still verifies
        against the shared trust context. A certificate the Portal does not
        trust is reported in plain words (app/services/tls_trust.py) because
        the assistant, trusting its own image, often has no such problem.
        """
        kwargs = {"verify": trust_context(), **(client_kwargs or {})}
        try:
            async with httpx.AsyncClient(timeout=timeout, **kwargs) as client:
                response = await client.request(
                    method=method,
                    url=url,
                    headers=headers,
                    json=json_payload,
                )
        except Exception as exc:
            verification = describe_verification_failure(exc, host=urlparse(url).hostname or url)
            if verification:
                return False, verification, None
            return False, f"Request failed: {exc}", None

        data = None
        try:
            data = response.json()
        except Exception:
            data = None

        if response.status_code >= 400:
            detail = ""
            if isinstance(data, dict):
                detail = str(data.get("error") or data.get("message") or data.get("detail") or "")
            if not detail:
                detail = response.text[:240]
            return False, f"HTTP {response.status_code}: {detail}", data

        return True, "ok", data


def heet_token_expiry(token: str) -> datetime | None:
    """When a HEET token stops working, read from the token itself.

    A HEET token is a JWT; its ``exp`` claim is read without verifying
    anything, only to tell the member when to paste a new one. None for a
    token that is not a JWT or names no expiry.
    """
    text = str(token or "").strip()
    if text[:7].lower() == "bearer ":
        text = text[7:].strip()
    parts = text.split(".")
    if len(parts) != 3:
        return None
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
        seconds = float(claims.get("exp"))
        if seconds <= 0:
            return None
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (ValueError, TypeError, AttributeError, OverflowError, OSError):
        return None


def _hong_kong_time(moment: datetime) -> str:
    return moment.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M") + " HKT"
