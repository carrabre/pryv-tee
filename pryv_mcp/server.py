from __future__ import annotations

import html
import json
import logging
import time
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from crypto_functions import salt_wallet_address
from wallet_auth import verify_wallet_auth_message

from mcp.server.auth.middleware.auth_context import AuthContextMiddleware, get_access_token
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser, BearerAuthBackend
from mcp.server.auth.routes import (
    build_resource_metadata_url,
    create_auth_routes,
    create_protected_resource_routes,
)
from mcp.server.auth.provider import construct_redirect_uri
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.server import StreamableHTTPASGIApp
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.experimental.tasks.in_memory_task_store import InMemoryTaskStore
from mcp.types import CallToolResult, CreateTaskResult, TextContent, ToolExecution
from pydantic import BaseModel, ConfigDict
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route

from pryv_mcp.config import MCPConfig
from pryv_mcp.internal_client import InternalAPIClient
from pryv_mcp.oauth_provider import PryvAccessToken, PryvOAuthProvider
from pryv_mcp.oauth_store import SQLiteOAuthStore
from pryv_mcp.shared_web_auth import PRYV_AUTH_COOKIE_NAME, verify_pryv_auth_cookie
from pryv_mcp.token_verifier import PryvTokenVerifier


logger = logging.getLogger(__name__)

# chat.run and agent.command take pictures, PDFs and files in the request. The library allows 4 MiB.
MAX_REQUEST_BODY_BYTES = 20 * 1024 * 1024


def _now_s() -> int:
    return int(time.time())


def _status_allows_mcp(status: dict[str, Any] | None) -> bool:
    tier = str((status or {}).get("tier") or "free").lower()
    return bool((status or {}).get("has_subscription")) and tier in {"basic", "pro"}


def _id_ref(value: str | None) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    if len(value) <= 12:
        return value
    return f"{value[:8]}...{value[-6:]}"


def _subscription_log_state(status: dict[str, Any] | None) -> str | None:
    if status is None:
        return None
    tier = str(status.get("tier") or "free").lower()
    state = str(status.get("ui_state") or status.get("status") or "").lower()
    if _status_allows_mcp(status):
        return f"active:{tier}"
    if state:
        return f"inactive:{tier}:{state}"
    return f"inactive:{tier}"


def _html_page(*, title: str, body: str) -> HTMLResponse:
    markup = f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>{html.escape(title)}</title>
    <style>
      :root {{
        color-scheme: light;
        --page-ambient:
          radial-gradient(circle at top left, rgba(160, 220, 255, 0.22), transparent 28%),
          radial-gradient(circle at top right, rgba(120, 194, 255, 0.18), transparent 34%),
          linear-gradient(180deg, rgba(250, 253, 255, 0.98) 0%, rgba(241, 248, 255, 0.98) 45%, rgba(248, 251, 255, 0.98) 100%);
        --ink: #0f1010;
        --muted: #5c6674;
        --line: rgba(15, 16, 16, 0.08);
        --line-strong: rgba(160, 205, 242, 0.44);
        --panel: rgba(255, 255, 255, 0.94);
        --panel-soft: rgba(245, 250, 255, 0.78);
        --accent: #5cbefe;
        --accent-strong: #1f93ff;
        --accent-shadow: rgba(87, 188, 255, 0.24);
        --success-bg: #edf9f0;
        --success-line: #b6e2c2;
        --warn-bg: #fff7ea;
        --warn-line: #f6d09a;
        --warn-ink: #8a5a14;
      }}
      * {{ box-sizing: border-box; }}
      body {{
        margin: 0;
        min-height: 100vh;
        font-family: Inter, "Inter Tight", ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
        color: var(--ink);
        background-image: var(--page-ambient);
        background-attachment: fixed;
        text-rendering: optimizeLegibility;
      }}
      main {{
        min-height: 100vh;
        display: flex;
        align-items: center;
        justify-content: center;
        padding: 2rem 1rem;
      }}
      .shell {{
        width: 100%;
        max-width: 32rem;
      }}
      .brand {{
        display: flex;
        align-items: center;
        gap: 0.9rem;
        margin: 0 auto 1rem;
        padding: 0 0.5rem;
      }}
      .brand-orb {{
        width: 3.5rem;
        height: 3.5rem;
        border-radius: 999px;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        color: #fff;
        font-size: 1.2rem;
        font-weight: 700;
        letter-spacing: -0.04em;
        background: linear-gradient(91deg, #d3effc 18%, #57bcff 48%, #96d5ff 100%);
        box-shadow: 0 18px 44px var(--accent-shadow);
      }}
      .brand-copy {{
        display: grid;
        gap: 0.16rem;
      }}
      .brand-kicker {{
        font-size: 0.78rem;
        font-weight: 700;
        letter-spacing: 0.12em;
        text-transform: uppercase;
        color: rgba(15, 16, 16, 0.58);
      }}
      .brand-title {{
        font-size: 1rem;
        font-weight: 700;
        letter-spacing: -0.03em;
        color: var(--ink);
      }}
      .panel {{
        background: var(--panel);
        border: 1px solid var(--line);
        border-radius: 1.75rem;
        padding: 1.4rem;
        box-shadow: 0 28px 80px rgba(102, 149, 196, 0.18);
        backdrop-filter: blur(24px);
      }}
      .panel-inner {{
        border-radius: 1.25rem;
        background: linear-gradient(180deg, rgba(255, 255, 255, 0.72) 0%, rgba(255, 255, 255, 0.52) 100%);
        border: 1px solid rgba(255, 255, 255, 0.7);
        padding: 1.15rem;
      }}
      h1 {{
        margin: 0 0 0.7rem;
        font-size: clamp(1.65rem, 5vw, 2rem);
        line-height: 1.04;
        letter-spacing: -0.05em;
      }}
      h2 {{
        margin: 1.4rem 0 0.5rem;
        font-size: 0.92rem;
        font-weight: 700;
        letter-spacing: 0.08em;
        text-transform: uppercase;
        color: rgba(15, 16, 16, 0.56);
      }}
      p, li, label {{ color: var(--muted); line-height: 1.6; }}
      strong {{ color: var(--ink); }}
      code, textarea, input {{
        font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      }}
      textarea, input {{
        width: 100%;
        padding: 0.85rem 0.95rem;
        border-radius: 1rem;
        border: 1px solid var(--line-strong);
        background: var(--panel-soft);
        color: var(--ink);
        box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.32);
      }}
      textarea {{ min-height: 8rem; resize: vertical; }}
      .actions {{ display: flex; gap: 0.75rem; flex-wrap: wrap; margin-top: 1rem; }}
      button {{
        border: 0;
        border-radius: 999px;
        min-height: 2.9rem;
        padding: 0.85rem 1.15rem;
        font: inherit;
        font-weight: 600;
        letter-spacing: -0.02em;
        cursor: pointer;
        transition: transform 160ms ease, opacity 160ms ease, box-shadow 160ms ease;
      }}
      button:hover {{
        transform: translateY(-1px);
      }}
      .primary {{
        color: #fff;
        background: linear-gradient(90deg, var(--accent-strong) 0%, #39bbff 52%, #85dbff 100%);
        box-shadow: 0 18px 44px var(--accent-shadow);
      }}
      .secondary {{
        color: var(--ink);
        background: rgba(250, 250, 250, 0.96);
        border: 1px solid var(--line);
        box-shadow: 0 12px 28px rgba(15, 16, 16, 0.04);
      }}
      .action-link {{
        display: inline-flex;
        align-items: center;
        justify-content: center;
        text-decoration: none;
      }}
      .warn {{
        margin: 0 0 1rem;
        padding: 0.9rem 1rem;
        border-radius: 1.1rem;
        background: var(--warn-bg);
        color: var(--warn-ink);
        border: 1px solid var(--warn-line);
      }}
      ul {{
        margin: 0;
        padding: 0;
        list-style: none;
        display: grid;
        gap: 0.55rem;
      }}
      li {{
        padding: 0.8rem 0.9rem;
        border-radius: 1rem;
        background: rgba(243, 248, 255, 0.82);
        border: 1px solid rgba(205, 219, 248, 0.92);
      }}
      li code {{
        color: #2f5b9a;
        font-size: 0.92rem;
      }}
      a {{
        color: #2f5b9a;
      }}
      .status-card {{
        display: grid;
        gap: 0.45rem;
        margin: 0 0 1rem;
        padding: 0.95rem 1rem;
        border-radius: 1.1rem;
        background: var(--success-bg);
        border: 1px solid var(--success-line);
      }}
      .status-row {{
        display: flex;
        align-items: center;
        gap: 0.6rem;
        flex-wrap: wrap;
      }}
      .status-dot {{
        width: 0.65rem;
        height: 0.65rem;
        border-radius: 999px;
        background: #15653a;
        box-shadow: 0 0 0 0.25rem rgba(21, 101, 58, 0.12);
      }}
      .status-title {{
        font-size: 0.95rem;
        font-weight: 700;
        color: #15653a;
      }}
      .status-meta {{
        font-size: 0.9rem;
        color: #15653a;
      }}
      .status-meta code {{
        color: #15653a;
        font-size: 0.88rem;
      }}
      .status-actions {{
        margin-top: 0.15rem;
      }}
      .mono {{ white-space: pre-wrap; word-break: break-word; }}
      .small {{ font-size: 0.95rem; }}
      .hidden {{ display: none; }}
      @media (max-width: 640px) {{
        main {{
          padding: 1rem 0.85rem;
        }}
        .panel {{
          padding: 1rem;
          border-radius: 1.5rem;
        }}
        .panel-inner {{
          padding: 1rem;
        }}
      }}
    </style>
  </head>
  <body>
    <main>
      <section class="shell">
        <div class="brand">
          <div class="brand-orb" aria-hidden="true">P</div>
          <div class="brand-copy">
            <div class="brand-kicker">Pryv</div>
            <div class="brand-title">Secure MCP authorization</div>
          </div>
        </div>
        <div class="panel">
          <div class="panel-inner">
            {body}
          </div>
        </div>
      </section>
    </main>
  </body>
</html>"""
    # The approve and disconnect buttons must not be shown inside another site. With "no-referrer" a browser
    # would send their forms with "Origin: null", which /oauth/connections refuses.
    return HTMLResponse(markup, headers={
        "Cache-Control": "no-store", "Content-Security-Policy": "frame-ancestors 'none'", "Referrer-Policy": "same-origin",
        "X-Frame-Options": "DENY",
    })


def _mask_wallet_address(wallet_address: str | None) -> str | None:
    if not wallet_address:
        return None
    value = str(wallet_address).strip()
    if len(value) <= 12:
        return value
    return f"{value[:6]}...{value[-4:]}"


def _redirect_host(redirect_uri: str) -> str:
    """Where an approved app receives its access."""
    target = urlparse(redirect_uri)
    return "this computer" if target.hostname in {"localhost", "127.0.0.1", "::1"} else target.netloc or redirect_uri


class ChatRunInput(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str
    messages: list[dict[str, Any]]
    reasoning: dict[str, Any] | None = None
    tools: list[Any] | None = None
    urls: list[Any] | None = None
    pdfs: list[Any] | None = None
    piiEntities: list[str] | None = None
    piiConfig: dict[str, Any] | None = None
    previewReceipt: str | None = None
    stream: bool = False

    def to_internal_payload(self) -> dict[str, Any]:
        payload = self.model_dump(exclude_none=True)
        payload["stream"] = False
        return payload


class PreviewInput(ChatRunInput):
    pass


class AgentCommandInput(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str
    command: str = "write_code"
    instruction: str
    repository: str | None = None
    branch: str | None = None
    context: str | None = None
    files: list[dict[str, Any]] | None = None
    reasoning: dict[str, Any] | None = None
    piiEntities: list[str] | None = None

    def to_internal_payload(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class AccountStatusInput(BaseModel):
    model_config = ConfigDict(extra="allow")

    liveRefresh: bool = False


class PryvRequireAuthMiddleware:
    def __init__(self, app: Any, required_scopes: list[str], resource_metadata_url: str | None = None):
        self.app = app
        self.required_scopes = required_scopes
        self.resource_metadata_url = resource_metadata_url

    async def __call__(self, scope, receive, send) -> None:
        auth_user = scope.get("user")
        if not isinstance(auth_user, AuthenticatedUser):
            await self._send_error(send, 401, "invalid_token", "Authentication required")
            return

        access_token = getattr(auth_user, "access_token", None)
        auth_credentials = scope.get("auth")
        for required_scope in self.required_scopes:
            if auth_credentials is None or required_scope not in auth_credentials.scopes:
                await self._send_error(send, 403, "insufficient_scope", f"Required scope: {required_scope}")
                return

        if isinstance(access_token, PryvAccessToken) and not access_token.subscription_active:
            await self._send_error(send, 403, "subscription_required", "Active Pryv subscription required")
            return

        await self.app(scope, receive, send)

    async def _send_error(self, send, status_code: int, error: str, description: str) -> None:
        body = json.dumps({"error": error, "error_description": description}).encode("utf-8")
        header_parts = [f'error="{error}"', f'error_description="{description}"']
        if self.resource_metadata_url:
            header_parts.append(f'resource_metadata="{self.resource_metadata_url}"')
        await send(
            {
                "type": "http.response.start",
                "status": status_code,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("utf-8")),
                    (b"www-authenticate", f"Bearer {', '.join(header_parts)}".encode("utf-8")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


class OwnTasksStore(InMemoryTaskStore):
    """Background tasks, each visible only to the subscriber who started it."""

    def __init__(self) -> None:
        super().__init__()
        self._owners: dict[str, str] = {}

    @staticmethod
    def _user() -> str | None:
        token = get_access_token()
        return token.user_id if isinstance(token, PryvAccessToken) else None

    def _is_own(self, task_id: str) -> bool:
        return self._owners.get(task_id) == self._user()

    async def create_task(self, *args: Any, **kwargs: Any):
        task = await super().create_task(*args, **kwargs)
        self._owners = {task_id: owner for task_id, owner in self._owners.items() if task_id in self._tasks}
        self._owners[task.taskId] = self._user()
        return task

    async def get_task(self, task_id: str):
        return await super().get_task(task_id) if self._is_own(task_id) else None

    async def get_result(self, task_id: str):
        return await super().get_result(task_id) if self._is_own(task_id) else None

    async def list_tasks(self, cursor: str | None = None):
        tasks, next_cursor = await super().list_tasks(cursor)
        return [task for task in tasks if self._is_own(task.taskId)], next_cursor


class PryvFastMCP(FastMCP):
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        context = self.get_context()
        tool = self._tool_manager.get_tool(name)
        if not tool:
            raise ValueError(f"Unknown tool: {name}")
        result = await tool.run(arguments, context=context, convert_result=False)
        if isinstance(result, (CallToolResult, CreateTaskResult)):
            return result
        return tool.fn_metadata.convert_result(result)

    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            if tool.name in {"chat.run", "agent.command"}:
                tool.execution = ToolExecution(taskSupport="optional")
        return tools

    def streamable_http_app(self) -> Starlette:
        if self._session_manager is None:
            self._session_manager = StreamableHTTPSessionManager(
                app=self._mcp_server,
                event_store=self._event_store,
                retry_interval=self._retry_interval,
                json_response=self.settings.json_response,
                stateless=self.settings.stateless_http,
                security_settings=self.settings.transport_security,
                max_request_body_size=self.settings.max_request_body_size,
            )

        streamable_http_app = StreamableHTTPASGIApp(self._session_manager)
        routes: list[Route | Mount] = []
        middleware: list[Middleware] = []
        required_scopes: list[str] = []

        if self.settings.auth:
            required_scopes = self.settings.auth.required_scopes or []
            if self._token_verifier:
                middleware = [
                    Middleware(AuthenticationMiddleware, backend=BearerAuthBackend(self._token_verifier)),
                    Middleware(AuthContextMiddleware),
                ]
            if self._auth_server_provider:
                routes.extend(
                    create_auth_routes(
                        provider=self._auth_server_provider,
                        issuer_url=self.settings.auth.issuer_url,
                        service_documentation_url=self.settings.auth.service_documentation_url,
                        client_registration_options=self.settings.auth.client_registration_options,
                        revocation_options=self.settings.auth.revocation_options,
                    )
                )

        if self._token_verifier:
            resource_metadata_url = None
            if self.settings.auth and self.settings.auth.resource_server_url:
                resource_metadata_url = str(build_resource_metadata_url(self.settings.auth.resource_server_url))
            routes.append(
                Route(
                    self.settings.streamable_http_path,
                    endpoint=PryvRequireAuthMiddleware(
                        streamable_http_app,
                        required_scopes,
                        resource_metadata_url,
                    ),
                )
            )
        else:
            routes.append(Route(self.settings.streamable_http_path, endpoint=streamable_http_app))

        if self.settings.auth and self.settings.auth.resource_server_url:
            routes.extend(
                create_protected_resource_routes(
                    resource_url=self.settings.auth.resource_server_url,
                    authorization_servers=[self.settings.auth.issuer_url],
                    scopes_supported=self.settings.auth.required_scopes,
                )
            )

        routes.extend(self._custom_starlette_routes)
        return Starlette(
            debug=self.settings.debug,
            routes=routes,
            middleware=middleware,
            lifespan=lambda app: self.session_manager.run(),
        )


def build_server(
    *,
    config: MCPConfig | None = None,
    internal_client: InternalAPIClient | None = None,
    store: SQLiteOAuthStore | None = None,
) -> PryvFastMCP:
    config = config or MCPConfig.from_env()
    if not config.internal_shared_secret:
        raise ValueError("MCP_INTERNAL_SHARED_SECRET must be configured")
    store = store or SQLiteOAuthStore(config.sqlite_path)
    internal_client = internal_client or InternalAPIClient(config)
    provider = PryvOAuthProvider(config=config, store=store, internal_client=internal_client)
    token_verifier = PryvTokenVerifier(provider)

    server = PryvFastMCP(
        name="Pryv MCP",
        instructions="Secure Pryv MCP server for chat execution, PII preview, and account status.",
        auth_server_provider=provider,
        stateless_http=True,
        json_response=True,
        streamable_http_path="/mcp",
        max_request_body_size=MAX_REQUEST_BODY_BYTES,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=config.transport_allowed_hosts(),
            allowed_origins=config.transport_allowed_origins(),
        ),
        auth=AuthSettings(
            issuer_url=config.issuer_url,
            resource_server_url=config.resource_server_url,
            service_documentation_url=config.service_documentation_url,
            required_scopes=[config.required_scope],
            validate_token_resource=True,
            client_registration_options=ClientRegistrationOptions(
                enabled=True,
                valid_scopes=config.allowed_registration_scopes(),
                default_scopes=config.allowed_registration_scopes(),
            ),
            revocation_options=RevocationOptions(enabled=True),
        ),
    )
    server._token_verifier = token_verifier
    server._mcp_server.experimental.enable_tasks(store=OwnTasksStore())
    server.pryv_config = config
    server.pryv_provider = provider
    server.pryv_internal_client = internal_client
    server.pryv_store = store

    def _current_access_token() -> PryvAccessToken:
        token = get_access_token()
        if not isinstance(token, PryvAccessToken):
            raise ValueError("Missing Pryv access token context")
        return token

    async def _render_login_page(request_id: str, error_message: str | None = None) -> HTMLResponse:
        auth_request = provider.get_or_create_wallet_challenge(request_id)
        if auth_request is None:
            return _html_page(
                title="Authorization expired",
                body="<h1>Authorization expired</h1><p>Please return to your client and start again.</p>",
            )
        client = await provider.get_client(auth_request["client_id"])
        client_name = html.escape((client.client_name if client else None) or auth_request["client_id"])
        wallet_message = html.escape(auth_request["wallet_message"])
        error_block = (
            f'<p class="warn">{html.escape(error_message)}</p>'
            if error_message
            else ""
        )
        body = f"""
        <h1>Authorize Pryv MCP</h1>
        <p>Sign in with the wallet tied to your Pryv subscription to continue for <strong>{client_name}</strong>.</p>
        {error_block}
        <form id="wallet-form" method="post" action="/oauth/interaction">
          <input type="hidden" name="step" value="login" />
          <input type="hidden" name="request_id" value="{html.escape(request_id)}" />
          <label>Wallet address</label>
          <input id="wallet-address" name="wallet_address" autocomplete="off" />
          <label>Message to sign</label>
          <textarea id="wallet-message" name="message" readonly>{wallet_message}</textarea>
          <label>Signature</label>
          <textarea id="wallet-signature" name="signature" placeholder="Paste a wallet signature here if your browser cannot sign directly."></textarea>
          <div class="actions">
            <button class="primary" type="button" id="wallet-sign">Sign With Browser Wallet</button>
            <button class="secondary" type="submit">Submit Signature</button>
          </div>
        </form>
        <p class="small">If your browser has an injected wallet, the sign button will request a signature automatically.</p>
        <script>
          const signButton = document.getElementById('wallet-sign');
          signButton?.addEventListener('click', async () => {{
            if (!window.ethereum) {{
              alert('No browser wallet was detected. Please sign manually and paste the signature.');
              return;
            }}
            const form = document.getElementById('wallet-form');
            const messageEl = document.getElementById('wallet-message');
            const addressEl = document.getElementById('wallet-address');
            const signatureEl = document.getElementById('wallet-signature');
            const accounts = await window.ethereum.request({{ method: 'eth_requestAccounts' }});
            const address = accounts && accounts[0];
            if (!address) {{
              alert('No wallet account was selected.');
              return;
            }}
            addressEl.value = address;
            const signature = await window.ethereum.request({{
              method: 'personal_sign',
              params: [messageEl.value, address],
            }});
            signatureEl.value = signature;
            form.submit();
          }});
        </script>
        """
        return _html_page(title="Authorize Pryv MCP", body=body)

    async def _render_consent_page(
        *,
        request_id: str,
        user_id: str,
        browser_session_id: str,
        wallet_address: str | None = None,
        error_message: str | None = None,
    ) -> Response:
        auth_request = provider.get_auth_request(request_id)
        if auth_request is None:
            return _html_page(
                title="Authorization expired",
                body="<h1>Authorization expired</h1><p>Please return to your client and start again.</p>",
            )
        if provider.has_existing_consent(
            user_id=user_id,
            client_id=auth_request["client_id"],
            scopes=auth_request.get("scopes") or [],
        ):
            return RedirectResponse(
                provider.issue_authorization_code(
                    request_id=request_id,
                    user_id=user_id,
                    browser_session_id=browser_session_id,
                ),
                status_code=302,
            )
        client = await provider.get_client(auth_request["client_id"])
        client_name = html.escape((client.client_name if client else None) or auth_request["client_id"])
        access_goes_to = html.escape(_redirect_host(auth_request["redirect_uri"]))
        scope_items = "".join(
            f"<li><code>{html.escape(scope)}</code></li>"
            for scope in (auth_request.get("scopes") or [])
        )
        error_block = (
            f'<p class="warn">{html.escape(error_message)}</p>'
            if error_message
            else ""
        )
        signed_in_identity = _mask_wallet_address(wallet_address)
        switch_account_url = f"/oauth/switch-account?request_id={html.escape(request_id)}"
        signed_in_block = f"""
        <div class="status-card">
          <div class="status-row">
            <span class="status-dot" aria-hidden="true"></span>
            <span class="status-title">Already signed in to Pryv</span>
          </div>
          <p class="status-meta">You can approve MCP access with your existing Pryv session.</p>
          <div class="actions status-actions">
            <a class="secondary action-link" href="{switch_account_url}">Sign out and switch wallet</a>
          </div>
        </div>
        """
        if signed_in_identity:
            signed_in_block = f"""
            <div class="status-card">
              <div class="status-row">
                <span class="status-dot" aria-hidden="true"></span>
                <span class="status-title">Already signed in to Pryv</span>
              </div>
              <p class="status-meta">Connected wallet: <code>{html.escape(signed_in_identity)}</code></p>
              <div class="actions status-actions">
                <a class="secondary action-link" href="{switch_account_url}">Sign out and switch wallet</a>
              </div>
            </div>
            """
        body = f"""
        <h1>Approve Pryv MCP access</h1>
        {signed_in_block}
        <p>An app that calls itself <strong>{client_name}</strong> wants to run prompts on your Pryv plan and read your plan status, until you <a href="/oauth/connections">disconnect it</a>.</p>
        <p>Access goes to <strong><code>{access_goes_to}</code></strong>. Approve only if you started this yourself and know that address. Anyone can choose the name above.</p>
        {error_block}
        <h2>Requested scopes</h2>
        <ul>{scope_items}</ul>
        <form method="post" action="/oauth/interaction">
          <input type="hidden" name="step" value="consent" />
          <input type="hidden" name="request_id" value="{html.escape(request_id)}" />
          <div class="actions">
            <button class="primary" type="submit" name="decision" value="approve">Approve</button>
            <button class="secondary" type="submit" name="decision" value="deny">Cancel</button>
          </div>
        </form>
        """
        return _html_page(title="Approve Pryv MCP access", body=body)

    def _log_oauth_interaction_decision(
        *,
        request_id: str,
        reason: str,
        has_mcp_session: bool,
        has_shared_cookie: bool,
        shared_cookie_validity: str | None = None,
        subscription_state: str | None = None,
        redirect_target: str | None = None,
    ) -> None:
        payload = {
            "request_id_ref": _id_ref(request_id),
            "route": "/oauth/interaction",
            "reason": reason,
            "has_mcp_session": has_mcp_session,
            "has_shared_cookie": has_shared_cookie,
            "shared_cookie_validity": shared_cookie_validity,
            "subscription_state": subscription_state,
            "redirect_target": redirect_target,
        }
        logger.info("mcp.oauth.redirect_decision %s", json.dumps(payload, sort_keys=True))

    def _browser_session_from_request(request: Request) -> tuple[dict[str, Any] | None, str | None]:
        session_id = request.cookies.get(config.cookie_name)
        if not isinstance(session_id, str) or not session_id:
            return None, None
        session = store.get_browser_session(session_id)
        if session is None:
            return None, "missing_mcp_browser_session"
        if int(session.get("expires_at") or 0) <= _now_s():
            store.delete_browser_session(session_id)
            return None, "expired_mcp_browser_session"
        store.touch_browser_session(
            session_id,
            expires_at=_now_s() + config.browser_session_ttl_sec,
        )
        return session, None

    def _shared_web_auth_state_from_request(request: Request) -> dict[str, Any]:
        raw_cookie_value = request.cookies.get(PRYV_AUTH_COOKIE_NAME)
        state: dict[str, Any] = {
            "has_cookie": isinstance(raw_cookie_value, str) and bool(raw_cookie_value),
            "validity": "missing",
            "wallet_address": None,
        }
        if not state["has_cookie"]:
            return state
        if not config.pryv_auth_shared_secret:
            state["validity"] = "missing_secret"
            return state
        verified = verify_pryv_auth_cookie(
            raw_cookie_value,
            config.pryv_auth_shared_secret,
        )
        if verified is None:
            state["validity"] = "invalid"
            return state
        if int(verified.expires_at) <= _now_s():
            state["validity"] = "expired"
            return state
        state["validity"] = "valid"
        state["wallet_address"] = verified.wallet_address
        return state

    def _create_browser_session(*, user_id: str, wallet_address: str) -> dict[str, Any]:
        browser_session_id = f"bs_{uuid4().hex}"
        expires_at = _now_s() + config.browser_session_ttl_sec
        store.save_browser_session(
            session_id=browser_session_id,
            user_id=user_id,
            wallet_address=wallet_address,
            expires_at=expires_at,
        )
        return {
            "session_id": browser_session_id,
            "user_id": user_id,
            "wallet_address": wallet_address,
            "expires_at": expires_at,
        }

    async def _browser_session_from_shared_web_auth(
        request: Request,
        *,
        request_id: str,
    ) -> tuple[dict[str, Any] | None, Response | None, dict[str, Any]]:
        shared_auth_state = _shared_web_auth_state_from_request(request)
        wallet_address = shared_auth_state.get("wallet_address")
        if not wallet_address:
            return None, None, shared_auth_state

        user_id = salt_wallet_address(wallet_address.lower())
        status = await internal_client.get_account_status(
            user_id=user_id,
            allow_live_refresh=True,
        )
        shared_auth_state["subscription_state"] = _subscription_log_state(status)
        if not _status_allows_mcp(status):
            redirect_target = config.web_account_subscription_url(request_id)
            _log_oauth_interaction_decision(
                request_id=request_id,
                reason="subscription_required",
                has_mcp_session=False,
                has_shared_cookie=bool(shared_auth_state.get("has_cookie")),
                shared_cookie_validity=str(shared_auth_state.get("validity") or ""),
                subscription_state=str(shared_auth_state.get("subscription_state") or ""),
                redirect_target=redirect_target,
            )
            return None, RedirectResponse(
                redirect_target,
                status_code=302,
            ), shared_auth_state

        return _create_browser_session(
            user_id=user_id,
            wallet_address=wallet_address,
        ), None, shared_auth_state

    async def _render_unauthenticated_response(
        request_id: str,
        *,
        shared_auth_state: dict[str, Any] | None = None,
    ) -> Response:
        if config.shared_web_auth_enabled() and not config.enable_wallet_login_fallback:
            redirect_target = config.web_login_url(request_id)
            _log_oauth_interaction_decision(
                request_id=request_id,
                reason="web_login_required",
                has_mcp_session=False,
                has_shared_cookie=bool((shared_auth_state or {}).get("has_cookie")),
                shared_cookie_validity=(
                    str((shared_auth_state or {}).get("validity") or "")
                    if shared_auth_state is not None
                    else None
                ),
                redirect_target=redirect_target,
            )
            return RedirectResponse(redirect_target, status_code=302)
        return await _render_login_page(request_id)

    def _render_web_login_bridge_error(
        request_id: str,
        *,
        stale_session_reason: str | None,
        shared_auth_state: dict[str, Any] | None,
    ) -> HTMLResponse:
        detail = "Pryv could not find the short-lived web sign-in cookie that MCP needs."
        validity = str((shared_auth_state or {}).get("validity") or "")
        if validity == "expired":
            detail = "The short-lived Pryv web sign-in cookie expired before MCP could use it."
        elif validity == "invalid":
            detail = "The Pryv web sign-in cookie could not be verified by MCP."
        elif validity == "missing_secret":
            detail = "MCP is missing the shared web authentication secret."
        if stale_session_reason:
            detail += " A stale MCP browser session was cleared."
        body = f"""
        <h1>Unable to continue MCP login</h1>
        <p>{html.escape(detail)}</p>
        <p>Please return to your client and start the Pryv MCP login again.</p>
        <p class="small">Request: <code>{html.escape(_id_ref(request_id) or request_id)}</code></p>
        """
        _log_oauth_interaction_decision(
            request_id=request_id,
            reason="web_login_returned_without_auth",
            has_mcp_session=False,
            has_shared_cookie=bool((shared_auth_state or {}).get("has_cookie")),
            shared_cookie_validity=validity or None,
            subscription_state=str((shared_auth_state or {}).get("subscription_state") or "") or None,
            redirect_target=None,
        )
        return _html_page(title="Unable to continue MCP login", body=body)

    def _set_browser_cookie(response: Response, session_id: str) -> None:
        response.set_cookie(
            key=config.cookie_name,
            value=session_id,
            max_age=config.browser_session_ttl_sec,
            httponly=True,
            secure=config.cookie_secure,
            samesite="lax",
            path="/",
        )

    def _clear_browser_cookie(response: Response) -> None:
        response.delete_cookie(
            key=config.cookie_name,
            path="/",
            secure=config.cookie_secure,
            httponly=True,
            samesite="lax",
        )

    def _clear_browser_session(request: Request) -> None:
        session_id = request.cookies.get(config.cookie_name)
        if not isinstance(session_id, str) or not session_id:
            return
        store.delete_browser_session(session_id)

    @server.custom_route("/health", methods=["GET"])
    async def health(_: Request) -> Response:
        return JSONResponse({"ok": True})

    @server.custom_route("/oauth/connections", methods=["GET", "POST"])
    async def oauth_connections(request: Request) -> Response:
        """The apps with access to the signed-in account, and a button for each that ends it."""
        browser_session, _ = _browser_session_from_request(request)
        wallet_address = _shared_web_auth_state_from_request(request).get("wallet_address")
        if browser_session is not None:
            user_id = browser_session["user_id"]
        elif wallet_address:
            user_id = salt_wallet_address(wallet_address.lower())
        else:
            return _html_page(
                title="Connected apps",
                body="<h1>Connected apps</h1><p>Sign in to Pryv in this browser, then open this page again.</p>",
            )
        if request.method == "POST":
            if urlparse(request.headers.get("origin") or "").netloc != urlparse(config.public_base_url).netloc:
                return JSONResponse({"error": "Cross-site request"}, status_code=403)
            store.disconnect(user_id=user_id, client_id=str((await request.form()).get("client_id") or ""))
            return RedirectResponse("/oauth/connections", status_code=303)
        items = []
        for connection in store.list_connections(user_id):
            client = await provider.get_client(connection["client_id"])
            name = html.escape((client.client_name if client else None) or connection["client_id"])
            hosts = html.escape(", ".join(sorted({_redirect_host(str(uri)) for uri in (client.redirect_uris if client else None) or []})))
            approved = time.strftime("%Y-%m-%d", time.gmtime(connection["approved_at"]))
            items.append(f"""
            <li><strong>{name}</strong> (<code>{hosts}</code>), approved on {approved}
              <form method="post" action="/oauth/connections">
                <input type="hidden" name="client_id" value="{html.escape(connection["client_id"])}" />
                <button class="secondary" type="submit">Disconnect</button>
              </form>
            </li>""")
        listing = f"<ul>{''.join(items)}</ul>" if items else "<p>No app has access to your plan.</p>"
        return _html_page(
            title="Connected apps",
            body=f"<h1>Connected apps</h1><p>These apps can run prompts on your Pryv plan. A disconnected app has to ask you again.</p>{listing}",
        )

    @server.custom_route("/oauth/switch-account", methods=["GET"])
    async def oauth_switch_account(request: Request) -> Response:
        request_id = str(request.query_params.get("request_id") or "")
        if not request_id:
            return JSONResponse({"error": "request_id is required"}, status_code=400)
        auth_request = provider.get_auth_request(request_id)
        if auth_request is None or int(auth_request.get("expires_at") or 0) <= _now_s():
            return _html_page(
                title="Authorization expired",
                body="<h1>Authorization expired</h1><p>Please return to your client and start again.</p>",
            )
        _clear_browser_session(request)
        response = RedirectResponse(config.web_logout_url(request_id), status_code=302)
        _clear_browser_cookie(response)
        return response

    @server.custom_route("/oauth/interaction", methods=["GET", "POST"])
    async def oauth_interaction(request: Request) -> Response:
        if request.method == "GET":
            request_id = str(request.query_params.get("request_id") or "")
            if not request_id:
                return JSONResponse({"error": "request_id is required"}, status_code=400)
            auth_request = provider.get_auth_request(request_id)
            if auth_request is None or int(auth_request.get("expires_at") or 0) <= _now_s():
                return _html_page(
                    title="Authorization expired",
                    body="<h1>Authorization expired</h1><p>Please return to your client and start again.</p>",
                )
            from_web = str(request.query_params.get("from_web") or "") == "1"
            browser_session, stale_session_reason = _browser_session_from_request(request)
            should_set_browser_cookie = False
            shared_auth_state: dict[str, Any] | None = None
            if browser_session is None:
                (
                    browser_session,
                    redirect_response,
                    shared_auth_state,
                ) = await _browser_session_from_shared_web_auth(
                    request,
                    request_id=request_id,
                )
                if redirect_response is not None:
                    if stale_session_reason:
                        _clear_browser_cookie(redirect_response)
                    return redirect_response
                if browser_session is None:
                    if from_web:
                        response = _render_web_login_bridge_error(
                            request_id,
                            stale_session_reason=stale_session_reason,
                            shared_auth_state=shared_auth_state,
                        )
                    else:
                        response = await _render_unauthenticated_response(
                            request_id,
                            shared_auth_state=shared_auth_state,
                        )
                    if stale_session_reason:
                        _clear_browser_cookie(response)
                    return response
                should_set_browser_cookie = True
            response = await _render_consent_page(
                request_id=request_id,
                user_id=browser_session["user_id"],
                browser_session_id=browser_session["session_id"],
                wallet_address=browser_session.get("wallet_address"),
            )
            if should_set_browser_cookie:
                _set_browser_cookie(response, browser_session["session_id"])
            elif stale_session_reason:
                _clear_browser_cookie(response)
            return response

        form = await request.form()
        step = str(form.get("step") or "")
        request_id = str(form.get("request_id") or "")
        auth_request = provider.get_auth_request(request_id)
        if auth_request is None:
            return _html_page(
                title="Authorization expired",
                body="<h1>Authorization expired</h1><p>Please return to your client and start again.</p>",
            )

        if step == "login":
            auth_request = provider.get_or_create_wallet_challenge(request_id)
            wallet_address = str(form.get("wallet_address") or "")
            message = str(form.get("message") or "")
            signature = str(form.get("signature") or "")
            if message != auth_request["wallet_message"]:
                return await _render_login_page(request_id, "The signed message did not match the active authorization request.")
            verification = verify_wallet_auth_message(
                wallet_address=wallet_address,
                message=message,
                signature=signature,
                expected_action="mcp_authorize",
            )
            if not verification.ok:
                return await _render_login_page(request_id, f"Wallet signature rejected: {verification.code}")

            user_id = salt_wallet_address(wallet_address.lower())
            status = await internal_client.get_account_status(user_id=user_id, allow_live_refresh=True)
            if not _status_allows_mcp(status):
                if config.shared_web_auth_enabled():
                    redirect_target = config.web_account_subscription_url(request_id)
                    _log_oauth_interaction_decision(
                        request_id=request_id,
                        reason="subscription_required",
                        has_mcp_session=False,
                        has_shared_cookie=False,
                        shared_cookie_validity=None,
                        subscription_state=_subscription_log_state(status),
                        redirect_target=redirect_target,
                    )
                    return RedirectResponse(
                        redirect_target,
                        status_code=302,
                    )
                subscription_body = """
                <h1>Subscription required</h1>
                <p>Your wallet signed successfully, but this Pryv account does not have an active Basic or Pro subscription.</p>
                """
                if config.subscription_url:
                    subscription_body += f'<p><a href="{html.escape(config.subscription_url)}">Manage your subscription</a></p>'
                return _html_page(title="Subscription required", body=subscription_body)

            browser_session = _create_browser_session(
                user_id=user_id,
                wallet_address=wallet_address,
            )
            response = await _render_consent_page(
                request_id=request_id,
                user_id=user_id,
                browser_session_id=browser_session["session_id"],
                wallet_address=browser_session.get("wallet_address"),
            )
            _set_browser_cookie(response, browser_session["session_id"])
            return response

        if step == "consent":
            browser_session, stale_session_reason = _browser_session_from_request(request)
            if browser_session is None:
                (
                    browser_session,
                    redirect_response,
                    shared_auth_state,
                ) = await _browser_session_from_shared_web_auth(
                    request,
                    request_id=request_id,
                )
                if redirect_response is not None:
                    if stale_session_reason:
                        _clear_browser_cookie(redirect_response)
                    return redirect_response
                if browser_session is None:
                    if config.shared_web_auth_enabled() and not config.enable_wallet_login_fallback:
                        redirect_target = config.web_login_url(request_id)
                        _log_oauth_interaction_decision(
                            request_id=request_id,
                            reason="consent_session_expired",
                            has_mcp_session=False,
                            has_shared_cookie=bool(shared_auth_state.get("has_cookie")),
                            shared_cookie_validity=str(shared_auth_state.get("validity") or ""),
                            redirect_target=redirect_target,
                        )
                        response = RedirectResponse(redirect_target, status_code=302)
                        if stale_session_reason:
                            _clear_browser_cookie(response)
                        return response
                    response = await _render_login_page(
                        request_id,
                        "Your browser session expired. Please sign in again.",
                    )
                    if stale_session_reason:
                        _clear_browser_cookie(response)
                    return response
            decision = str(form.get("decision") or "")
            if decision != "approve":
                redirect_target = construct_redirect_uri(
                    auth_request["redirect_uri"],
                    error="access_denied",
                    error_description="The authorization request was cancelled by the user",
                    state=auth_request.get("state"),
                )
                return RedirectResponse(redirect_target, status_code=302)

            status = await internal_client.get_account_status(
                user_id=browser_session["user_id"],
                allow_live_refresh=True,
            )
            if not _status_allows_mcp(status):
                if config.shared_web_auth_enabled():
                    redirect_target = config.web_account_subscription_url(request_id)
                    _log_oauth_interaction_decision(
                        request_id=request_id,
                        reason="subscription_required",
                        has_mcp_session=True,
                        has_shared_cookie=False,
                        shared_cookie_validity=None,
                        subscription_state=_subscription_log_state(status),
                        redirect_target=redirect_target,
                    )
                    return RedirectResponse(
                        redirect_target,
                        status_code=302,
                    )
                return await _render_consent_page(
                    request_id=request_id,
                    user_id=browser_session["user_id"],
                    browser_session_id=browser_session["session_id"],
                    wallet_address=browser_session.get("wallet_address"),
                    error_message="An active Basic or Pro subscription is required before authorization can be completed.",
                )

            provider.record_consent(
                user_id=browser_session["user_id"],
                client_id=auth_request["client_id"],
                scopes=auth_request.get("scopes") or [],
            )
            redirect_target = provider.issue_authorization_code(
                request_id=request_id,
                user_id=browser_session["user_id"],
                browser_session_id=browser_session["session_id"],
            )
            response = RedirectResponse(redirect_target, status_code=302)
            _set_browser_cookie(response, browser_session["session_id"])
            return response

        return JSONResponse({"error": "Unsupported interaction step"}, status_code=400)

    @server.resource("pryv://models", mime_type="application/json")
    async def models_resource() -> str:
        token = _current_access_token()
        payload = await internal_client.get_models(user_id=token.user_id)
        return json.dumps(payload, indent=2, ensure_ascii=False)

    @server.resource("pryv://capabilities", mime_type="application/json")
    async def capabilities_resource() -> str:
        token = _current_access_token()
        payload = await internal_client.get_capabilities(user_id=token.user_id)
        return json.dumps(payload, indent=2, ensure_ascii=False)

    @server.tool(name="chat.run", description="Run a Pryv chat completion", structured_output=True)
    async def chat_run(request: ChatRunInput, ctx: Context) -> dict[str, Any]:
        token = _current_access_token()
        payload = request.to_internal_payload()
        if ctx.request_context.experimental.is_task:
            async def work(task) -> CallToolResult:
                await task.update_status("Submitting Pryv chat request")
                result = await internal_client.chat(user_id=token.user_id, payload=payload)
                return CallToolResult(
                    content=[TextContent(type="text", text=json.dumps(result, indent=2, ensure_ascii=False))],
                    structuredContent=result,
                    isError=False,
                )

            return await ctx.request_context.experimental.run_task(
                work,
                model_immediate_response="Pryv chat request started",
            )
        return await internal_client.chat(user_id=token.user_id, payload=payload)

    @server.tool(name="pii.preview", description="Preview Pryv PII redaction", structured_output=True)
    async def pii_preview(request: PreviewInput) -> dict[str, Any]:
        token = _current_access_token()
        return await internal_client.preview(user_id=token.user_id, payload=request.to_internal_payload())

    @server.tool(name="agent.command", description="Run a private server-side coding agent command with PII redaction", structured_output=True)
    async def agent_command(request: AgentCommandInput, ctx: Context) -> dict[str, Any]:
        token = _current_access_token()
        payload = request.to_internal_payload()
        if ctx.request_context.experimental.is_task:
            async def work(task) -> CallToolResult:
                await task.update_status("Submitting Pryv agent command")
                result = await internal_client.agent_command(user_id=token.user_id, payload=payload)
                return CallToolResult(
                    content=[TextContent(type="text", text=json.dumps(result, indent=2, ensure_ascii=False))],
                    structuredContent=result,
                    isError=False,
                )

            return await ctx.request_context.experimental.run_task(
                work,
                model_immediate_response="Pryv agent command started",
            )
        return await internal_client.agent_command(user_id=token.user_id, payload=payload)

    @server.tool(name="account.status", description="Get Pryv subscription status", structured_output=True)
    async def account_status(liveRefresh: bool = False) -> dict[str, Any]:
        token = _current_access_token()
        return await internal_client.get_account_status(
            user_id=token.user_id,
            allow_live_refresh=bool(liveRefresh),
        )

    return server
