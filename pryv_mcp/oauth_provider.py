from __future__ import annotations

import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

import jwt
from pydantic import AnyUrl

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from pryv_mcp.config import DEFAULT_REQUIRED_SCOPE, OFFLINE_ACCESS_SCOPE, MCPConfig
from pryv_mcp.internal_client import InternalAPIClient
from pryv_mcp.oauth_store import SQLiteOAuthStore


MAX_CLIENT_METADATA_CHARS = 8_000


def _now_s() -> int:
    return int(time.time())


def _iso_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _normalize_scopes(scopes: list[str] | None) -> list[str]:
    ordered: list[str] = []
    for scope in scopes or []:
        if isinstance(scope, str) and scope and scope not in ordered:
            ordered.append(scope)
    if DEFAULT_REQUIRED_SCOPE not in ordered:
        ordered.insert(0, DEFAULT_REQUIRED_SCOPE)
    return ordered


def _consent_grant_key(user_id: str, client_id: str, scopes: list[str]) -> str:
    normalized = " ".join(sorted(_normalize_scopes(scopes)))
    return hashlib.sha256(f"{user_id}|{client_id}|{normalized}".encode("utf-8")).hexdigest()


def _status_allows_mcp(status: dict[str, Any] | None) -> bool:
    tier = str((status or {}).get("tier") or "free").lower()
    return bool((status or {}).get("has_subscription")) and tier in {"basic", "pro"}


class PryvAuthorizationCode(AuthorizationCode):
    user_id: str


class PryvRefreshToken(RefreshToken):
    user_id: str
    grant_id: str
    rotated_to_hash: str | None = None
    revoked_at: int | None = None


class PryvAccessToken(AccessToken):
    user_id: str
    grant_id: str
    subscription_active: bool = True


@dataclass(slots=True)
class PryvOAuthProvider(
    OAuthAuthorizationServerProvider[PryvAuthorizationCode, PryvRefreshToken, PryvAccessToken]
):
    config: MCPConfig
    store: SQLiteOAuthStore
    internal_client: InternalAPIClient

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        payload = self.store.get_client(client_id)
        if payload is None:
            return None
        return OAuthClientInformationFull.model_validate(payload)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        redirect_uris = client_info.redirect_uris or []
        if not redirect_uris:
            raise RegistrationError("invalid_redirect_uri", "At least one redirect URI is required")
        for redirect_uri in redirect_uris:
            if not self.config.is_redirect_uri_allowed(str(redirect_uri)):
                raise RegistrationError(
                    "invalid_redirect_uri",
                    f"Redirect URI is not allowed: {redirect_uri}",
                )
        scopes = (client_info.scope or "").split()
        invalid_scopes = [scope for scope in scopes if scope not in self.config.allowed_registration_scopes()]
        if invalid_scopes:
            raise RegistrationError(
                "invalid_client_metadata",
                f"Invalid scopes requested: {', '.join(sorted(invalid_scopes))}",
            )
        payload = client_info.model_dump(mode="json", by_alias=True)
        if not payload.get("scope"):
            payload["scope"] = " ".join(self.config.allowed_registration_scopes())
        if len(json.dumps(payload)) > MAX_CLIENT_METADATA_CHARS:  # anyone can register, and this is kept
            raise RegistrationError("invalid_client_metadata", f"Client metadata is limited to {MAX_CLIENT_METADATA_CHARS} characters")
        self.store.save_client(payload)

    async def authorize(
        self,
        client: OAuthClientInformationFull,
        params: AuthorizationParams,
    ) -> str:
        scopes = _normalize_scopes(params.scopes)
        invalid_scopes = [scope for scope in scopes if scope not in self.config.allowed_registration_scopes()]
        if invalid_scopes:
            raise AuthorizeError("invalid_scope", f"Unsupported scopes: {', '.join(sorted(invalid_scopes))}")
        if not self.config.is_resource_allowed(params.resource):
            raise AuthorizeError("invalid_request", "Invalid resource indicator")
        request_id = f"authreq_{uuid4().hex}"
        now_s = _now_s()
        self.store.save_auth_request(
            {
                "request_id": request_id,
                "client_id": client.client_id,
                "redirect_uri": str(params.redirect_uri),
                "redirect_uri_provided_explicitly": bool(params.redirect_uri_provided_explicitly),
                "state": params.state,
                "scopes": scopes,
                "code_challenge": params.code_challenge,
                "resource": params.resource or self.config.resource_server_url,
                "created_at": now_s,
                "expires_at": now_s + self.config.auth_request_ttl_sec,
                "wallet_nonce": None,
                "wallet_message": None,
                "wallet_message_expires_at": None,
                "completed_at": None,
                "browser_session_id": None,
            }
        )
        return f"{self.config.public_base_url}/oauth/interaction?{urlencode({'request_id': request_id})}"

    async def load_authorization_code(
        self,
        client: OAuthClientInformationFull,
        code: str,
    ) -> PryvAuthorizationCode | None:
        payload = self.store.get_auth_code(code)
        if payload is None or payload.get("used_at"):
            return None
        return PryvAuthorizationCode(
            code=payload["code"],
            scopes=_normalize_scopes(payload.get("scopes")),
            expires_at=float(payload["expires_at"]),
            client_id=payload["client_id"],
            code_challenge=payload["code_challenge"],
            redirect_uri=AnyUrl(payload["redirect_uri"]),
            redirect_uri_provided_explicitly=bool(payload.get("redirect_uri_provided_explicitly")),
            resource=payload.get("resource"),
            user_id=payload["user_id"],
        )

    async def exchange_authorization_code(
        self,
        client: OAuthClientInformationFull,
        authorization_code: PryvAuthorizationCode,
    ) -> OAuthToken:
        status = await self.internal_client.get_account_status(
            user_id=authorization_code.user_id,
            allow_live_refresh=True,
        )
        if not _status_allows_mcp(status):
            raise TokenError("invalid_grant", "Active Pryv subscription required")

        if not self.store.consume_auth_code(authorization_code.code):
            raise TokenError("invalid_grant", "Authorization code already used or expired")

        grant_id = f"grant_{uuid4().hex}"
        scopes = _normalize_scopes(authorization_code.scopes)
        resource = authorization_code.resource or self.config.resource_server_url
        self.store.save_grant(
            grant_id=grant_id,
            user_id=authorization_code.user_id,
            client_id=client.client_id,
            scopes=scopes,
            resource=resource,
        )

        access_token = self._issue_access_token(
            user_id=authorization_code.user_id,
            client_id=client.client_id,
            scopes=scopes,
            resource=resource,
            grant_id=grant_id,
        )

        refresh_token: str | None = None
        if OFFLINE_ACCESS_SCOPE in scopes:
            refresh_token = secrets.token_urlsafe(48)
            self.store.save_refresh_token(
                token=refresh_token,
                grant_id=grant_id,
                client_id=client.client_id,
                user_id=authorization_code.user_id,
                scopes=scopes,
                resource=resource,
                expires_at=_now_s() + self.config.refresh_token_ttl_sec,
            )

        return OAuthToken(
            access_token=access_token["token"],
            token_type="Bearer",
            expires_in=self.config.access_token_ttl_sec,
            scope=" ".join(scopes),
            refresh_token=refresh_token,
        )

    async def load_refresh_token(
        self,
        client: OAuthClientInformationFull,
        token: str,
    ) -> PryvRefreshToken | None:
        payload = self.store.get_refresh_token(token)
        if payload is None:
            return None
        return PryvRefreshToken(
            token=token,
            client_id=payload["client_id"],
            scopes=_normalize_scopes(payload.get("scopes")),
            expires_at=payload.get("expires_at"),
            user_id=payload["user_id"],
            grant_id=payload["grant_id"],
            rotated_to_hash=payload.get("rotated_to_hash"),
            revoked_at=payload.get("revoked_at"),
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: PryvRefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        grant = self.store.get_grant(refresh_token.grant_id)
        if grant is None or grant.get("revoked_at"):
            raise TokenError("invalid_grant", "Refresh grant is no longer active")
        if refresh_token.revoked_at:
            raise TokenError("invalid_grant", "Refresh token has been revoked")
        if refresh_token.rotated_to_hash:
            self.store.revoke_grant(refresh_token.grant_id)
            raise TokenError("invalid_grant", "Refresh token reuse detected")

        status = await self.internal_client.get_account_status(
            user_id=refresh_token.user_id,
            allow_live_refresh=True,
        )
        if not _status_allows_mcp(status):
            raise TokenError("invalid_grant", "Active Pryv subscription required")
        if int(grant["created_at"]) * 1000 <= int(status.get("accountDeletedAt") or 0):
            self.store.disconnect(user_id=refresh_token.user_id, client_id=client.client_id)
            raise TokenError("invalid_grant", "The account was deleted after this access was approved")

        normalized_scopes = _normalize_scopes(scopes)
        resource = grant.get("resource") or self.config.resource_server_url
        access_token = self._issue_access_token(
            user_id=refresh_token.user_id,
            client_id=client.client_id,
            scopes=normalized_scopes,
            resource=resource,
            grant_id=refresh_token.grant_id,
        )

        new_refresh_token: str | None = None
        if OFFLINE_ACCESS_SCOPE in normalized_scopes:
            new_refresh_token = secrets.token_urlsafe(48)
            if not self.store.rotate_refresh_token(refresh_token.token, new_refresh_token):
                self.store.revoke_grant(refresh_token.grant_id)
                raise TokenError("invalid_grant", "Refresh token reuse detected")
            self.store.save_refresh_token(
                token=new_refresh_token,
                grant_id=refresh_token.grant_id,
                client_id=client.client_id,
                user_id=refresh_token.user_id,
                scopes=normalized_scopes,
                resource=resource,
                expires_at=_now_s() + self.config.refresh_token_ttl_sec,
            )

        return OAuthToken(
            access_token=access_token["token"],
            token_type="Bearer",
            expires_in=self.config.access_token_ttl_sec,
            scope=" ".join(normalized_scopes),
            refresh_token=new_refresh_token,
        )

    async def load_access_token(self, token: str) -> PryvAccessToken | None:
        try:
            claims = jwt.decode(
                token,
                self.config.load_public_key_pem(),
                algorithms=["ES256"],
                audience=self.config.resource_server_url,
                issuer=self.config.issuer_url,
            )
        except Exception:
            return None

        grant_id = str(claims.get("gid") or "")
        user_id = str(claims.get("sub") or "")
        client_id = str(claims.get("cid") or "")
        scopes = [scope for scope in str(claims.get("scope") or "").split() if scope]
        if not grant_id or not user_id or not client_id:
            return None

        grant = self.store.get_grant(grant_id)
        if grant is None or grant.get("revoked_at"):
            return None

        try:
            status = await self.internal_client.get_account_status(
                user_id=user_id,
                allow_live_refresh=False,
            )
            subscription_active = _status_allows_mcp(status)
        except Exception:
            subscription_active = False

        return PryvAccessToken(
            token=token,
            client_id=client_id,
            scopes=_normalize_scopes(scopes),
            expires_at=int(claims.get("exp")) if claims.get("exp") is not None else None,
            resource=str(claims.get("aud") or self.config.resource_server_url),
            user_id=user_id,
            grant_id=grant_id,
            subscription_active=subscription_active,
        )

    async def revoke_token(self, token: PryvAccessToken | PryvRefreshToken) -> None:
        """An app signs out (RFC 7009): its access and refresh tokens end, and it has to ask again."""
        self.store.disconnect(user_id=token.user_id, client_id=token.client_id)

    def get_auth_request(self, request_id: str) -> dict[str, Any] | None:
        return self.store.get_auth_request(request_id)

    def get_or_create_wallet_challenge(self, request_id: str) -> dict[str, Any] | None:
        auth_request = self.store.get_auth_request(request_id)
        if auth_request is None:
            return None
        expires_at = int(auth_request.get("wallet_message_expires_at") or 0)
        if auth_request.get("wallet_message") and expires_at > _now_s():
            return auth_request

        wallet_nonce = str(uuid4())
        client = self.store.get_client(auth_request["client_id"]) or {}
        # Bounded and single-line: the whole message must stay under the 1 KiB wallet-auth cap.
        raw_name = str(client.get("client_name") or auth_request["client_id"])
        client_name = "".join(ch for ch in raw_name if ch.isprintable())[:64]
        wallet_message = "\n".join(
            [
                "Pryv MCP authorization",
                f"client={client_name}",
                f"requestId={request_id}",
                f"action=mcp_authorize nonce={wallet_nonce} ts={_iso_now()}",
            ]
        )
        auth_request["wallet_nonce"] = wallet_nonce
        auth_request["wallet_message"] = wallet_message
        auth_request["wallet_message_expires_at"] = _now_s() + min(self.config.auth_request_ttl_sec, 300)
        self.store.save_auth_request(auth_request)
        return auth_request

    def has_existing_consent(self, *, user_id: str, client_id: str, scopes: list[str]) -> bool:
        grant = self.store.get_consent_grant(_consent_grant_key(user_id, client_id, scopes))
        return grant is not None

    def record_consent(self, *, user_id: str, client_id: str, scopes: list[str]) -> None:
        self.store.save_consent_grant(
            grant_key=_consent_grant_key(user_id, client_id, scopes),
            user_id=user_id,
            client_id=client_id,
            scopes=_normalize_scopes(scopes),
        )

    def issue_authorization_code(self, *, request_id: str, user_id: str, browser_session_id: str) -> str:
        auth_request = self.store.get_auth_request(request_id)
        if auth_request is None:
            raise ValueError("Unknown authorization request")
        if auth_request.get("completed_at"):
            raise ValueError("Authorization request already completed")
        if int(auth_request.get("expires_at") or 0) <= _now_s():
            raise ValueError("Authorization request has expired")

        code = f"code_{uuid4().hex}"
        self.store.save_auth_code(
            {
                "code": code,
                "client_id": auth_request["client_id"],
                "user_id": user_id,
                "redirect_uri": auth_request["redirect_uri"],
                "redirect_uri_provided_explicitly": bool(auth_request.get("redirect_uri_provided_explicitly")),
                "scopes": _normalize_scopes(auth_request.get("scopes")),
                "code_challenge": auth_request["code_challenge"],
                "resource": auth_request.get("resource") or self.config.resource_server_url,
                "created_at": _now_s(),
                "expires_at": _now_s() + self.config.auth_request_ttl_sec,
                "used_at": None,
            }
        )
        self.store.mark_auth_request_browser_session(request_id, browser_session_id)
        self.store.complete_auth_request(request_id)
        redirect_uri = construct_redirect_uri(
            auth_request["redirect_uri"],
            code=code,
            state=auth_request.get("state"),
        )
        return redirect_uri

    def _issue_access_token(
        self,
        *,
        user_id: str,
        client_id: str,
        scopes: list[str],
        resource: str,
        grant_id: str,
    ) -> dict[str, Any]:
        now_s = _now_s()
        claims = {
            "iss": self.config.issuer_url,
            "sub": user_id,
            "aud": resource,
            "cid": client_id,
            "scope": " ".join(_normalize_scopes(scopes)),
            "iat": now_s,
            "exp": now_s + self.config.access_token_ttl_sec,
            "jti": f"atk_{uuid4().hex}",
            "gid": grant_id,
        }
        token = jwt.encode(
            claims,
            self.config.load_private_key_pem(),
            algorithm="ES256",
        )
        return {"token": token, "claims": claims}
