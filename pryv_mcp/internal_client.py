from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from dataclasses import dataclass
from typing import Any

import httpx

from pryv_mcp.config import MCPConfig

_DEFAULT_HTTPX_ASYNC_CLIENT = httpx.AsyncClient


@dataclass(slots=True)
class InternalServiceError(Exception):
    status_code: int
    payload: Any

    def __str__(self) -> str:
        return f"Internal MCP request failed ({self.status_code}): {self.payload}"


class InternalAPIClient:
    def __init__(self, config: MCPConfig):
        self.config = config
        self.base_url = f"http://127.0.0.1:{config.parent_proxy_port}"
        self._client: httpx.AsyncClient | None = None

    def _get_pooled_client(self) -> httpx.AsyncClient | None:
        if httpx.AsyncClient is not _DEFAULT_HTTPX_ASYNC_CLIENT:
            return None
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                limits=httpx.Limits(max_connections=32, max_keepalive_connections=16)
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    def _headers(self, *, method: str, url: httpx.URL, body: bytes, user_id: str) -> dict[str, str]:
        ts_ms = str(int(time.time() * 1000))
        nonce = str(uuid.uuid4())
        body_sha256 = hashlib.sha256(body).hexdigest()
        canonical = "\n".join(
            [
                method.upper(),
                url.raw_path.decode("ascii"),  # with the query
                ts_ms,
                nonce,
                body_sha256,
                user_id,
            ]
        )
        signature = hmac.new(
            self.config.internal_shared_secret.encode("utf-8"),
            canonical.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return {
            "Content-Type": "application/json",
            "X-Request-Id": f"mcp_{uuid.uuid4().hex}",
            "X-Pryv-Mcp-Ts": ts_ms,
            "X-Pryv-Mcp-Nonce": nonce,
            "X-Pryv-Mcp-Body-Sha256": body_sha256,
            "X-Pryv-Mcp-User-Id": user_id,
            "X-Pryv-Mcp-Signature": signature,
        }

    async def request_json(
        self,
        *,
        user_id: str,
        path: str,
        method: str = "GET",
        json_body: dict[str, Any] | None = None,
        query: dict[str, str] | None = None,
        timeout_s: float = 60.0,
    ) -> Any:
        body = (
            json.dumps(json_body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            if json_body is not None
            else b""
        )
        url = httpx.URL(f"{self.base_url}{path}", params=query)
        headers = self._headers(method=method, url=url, body=body, user_id=user_id)
        pooled = self._get_pooled_client()
        req_kwargs = {
            "content": body if method.upper() not in {"GET", "HEAD"} else None,
            "headers": headers,
            "timeout": timeout_s,
        }
        if pooled is not None:
            response = await pooled.request(method.upper(), url, **req_kwargs)
        else:
            async with httpx.AsyncClient(timeout=timeout_s) as client:
                response = await client.request(
                    method.upper(),
                    url,
                    content=body if method.upper() not in {"GET", "HEAD"} else None,
                    headers=headers,
                )
        try:
            payload = response.json()
        except Exception:
            payload = response.text
        if response.status_code >= 400:
            raise InternalServiceError(response.status_code, payload)
        return payload

    async def get_models(self, *, user_id: str) -> Any:
        return await self.request_json(user_id=user_id, path="/internal/mcp/models")

    async def get_capabilities(self, *, user_id: str) -> Any:
        return await self.request_json(user_id=user_id, path="/internal/mcp/capabilities")

    async def preview(self, *, user_id: str, payload: dict[str, Any]) -> Any:
        return await self.request_json(
            user_id=user_id,
            path="/internal/mcp/preview",
            method="POST",
            json_body=payload,
        )

    async def chat(self, *, user_id: str, payload: dict[str, Any]) -> Any:
        return await self.request_json(
            user_id=user_id,
            path="/internal/mcp/chat",
            method="POST",
            json_body=payload,
            timeout_s=300.0,
        )

    async def agent_command(self, *, user_id: str, payload: dict[str, Any]) -> Any:
        return await self.request_json(
            user_id=user_id,
            path="/internal/mcp/agent-command",
            method="POST",
            json_body=payload,
            timeout_s=300.0,
        )

    async def get_account_status(self, *, user_id: str, allow_live_refresh: bool = False) -> Any:
        query = {"refresh": "live"} if allow_live_refresh else None
        return await self.request_json(
            user_id=user_id,
            path="/internal/mcp/account-status",
            query=query,
        )
