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

    def _headers(self, *, method: str, path: str, body: bytes, user_id: str) -> dict[str, str]:
        ts_ms = str(int(time.time() * 1000))
        nonce = str(uuid.uuid4())
        body_sha256 = hashlib.sha256(body).hexdigest()
        canonical = "\n".join(
            [
                method.upper(),
                path,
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
        headers = self._headers(method=method, path=path, body=body, user_id=user_id)
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            response = await client.request(
                method.upper(),
                f"{self.base_url}{path}",
                params=query,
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
