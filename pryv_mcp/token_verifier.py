from __future__ import annotations

from dataclasses import dataclass

from mcp.server.auth.provider import TokenVerifier

from pryv_mcp.oauth_provider import PryvAccessToken, PryvOAuthProvider


@dataclass(slots=True)
class PryvTokenVerifier(TokenVerifier):
    provider: PryvOAuthProvider

    async def verify_token(self, token: str) -> PryvAccessToken | None:
        return await self.provider.load_access_token(token)
