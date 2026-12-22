from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from typing import Any, Iterator

from utils import ensure_private_db_file


def _now_s() -> int:
    return int(time.time())


def _json_dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _json_loads(value: str | None, default: Any) -> Any:
    if not isinstance(value, str) or not value:
        return default
    try:
        return json.loads(value)
    except Exception:
        return default


def refresh_token_hash(token: str) -> str:
    """What is stored of a refresh token, an authorization code or a browser session."""
    return sha256(token.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class SQLiteOAuthStore:
    path: str

    def __post_init__(self) -> None:
        ensure_private_db_file(self.path)
        os.chmod(self.path, 0o600)
        self.init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=5.0)
        conn.execute("PRAGMA busy_timeout=5000")
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(
                """
                create table if not exists oauth_clients (
                  client_id text primary key,
                  client_secret text,
                  metadata_json text not null,
                  created_at integer not null,
                  updated_at integer not null
                );
                create table if not exists oauth_browser_sessions (
                  session_id text primary key,
                  user_id text not null,
                  wallet_address text not null,
                  created_at integer not null,
                  last_seen_at integer not null,
                  expires_at integer not null
                );
                create table if not exists oauth_consent_grants (
                  grant_key text primary key,
                  user_id text not null,
                  client_id text not null,
                  scopes_json text not null,
                  created_at integer not null,
                  updated_at integer not null
                );
                create table if not exists oauth_auth_requests (
                  request_id text primary key,
                  client_id text not null,
                  redirect_uri text not null,
                  redirect_uri_provided_explicitly integer not null,
                  state text,
                  scopes_json text not null,
                  code_challenge text not null,
                  resource text,
                  created_at integer not null,
                  expires_at integer not null,
                  wallet_nonce text,
                  wallet_message text,
                  wallet_message_expires_at integer,
                  completed_at integer,
                  browser_session_id text
                );
                create table if not exists oauth_auth_codes (
                  code text primary key,
                  client_id text not null,
                  user_id text not null,
                  redirect_uri text not null,
                  redirect_uri_provided_explicitly integer not null,
                  scopes_json text not null,
                  code_challenge text not null,
                  resource text,
                  created_at integer not null,
                  expires_at integer not null,
                  used_at integer
                );
                create table if not exists oauth_grants (
                  grant_id text primary key,
                  client_id text not null,
                  user_id text not null,
                  scopes_json text not null,
                  resource text,
                  created_at integer not null,
                  updated_at integer not null,
                  revoked_at integer
                );
                create table if not exists oauth_refresh_tokens (
                  token_hash text primary key,
                  grant_id text not null,
                  client_id text not null,
                  user_id text not null,
                  scopes_json text not null,
                  resource text,
                  created_at integer not null,
                  expires_at integer,
                  rotated_to_hash text,
                  revoked_at integer
                );
                """
            )

    def save_client(self, client_info: dict[str, Any]) -> None:
        now_s = _now_s()
        with self._connect() as conn:
            conn.execute(
                """
                insert into oauth_clients (client_id, client_secret, metadata_json, created_at, updated_at)
                values (?, ?, ?, ?, ?)
                on conflict(client_id) do update set
                  client_secret = excluded.client_secret,
                  metadata_json = excluded.metadata_json,
                  updated_at = excluded.updated_at
                """,
                (
                    client_info["client_id"],
                    client_info.get("client_secret"),
                    _json_dumps(client_info),
                    now_s,
                    now_s,
                ),
            )

    def get_client(self, client_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "select metadata_json from oauth_clients where client_id = ?",
                (client_id,),
            ).fetchone()
        if row is None:
            return None
        return _json_loads(row["metadata_json"], None)

    def save_browser_session(self, *, session_id: str, user_id: str, wallet_address: str, expires_at: int) -> None:
        now_s = _now_s()
        with self._connect() as conn:
            conn.execute(
                """
                insert into oauth_browser_sessions (
                  session_id, user_id, wallet_address, created_at, last_seen_at, expires_at
                ) values (?, ?, ?, ?, ?, ?)
                on conflict(session_id) do update set
                  user_id = excluded.user_id,
                  wallet_address = excluded.wallet_address,
                  last_seen_at = excluded.last_seen_at,
                  expires_at = excluded.expires_at
                """,
                (refresh_token_hash(session_id), user_id, wallet_address, now_s, now_s, expires_at),
            )

    def get_browser_session(self, session_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "select * from oauth_browser_sessions where session_id = ?",
                (refresh_token_hash(session_id),),
            ).fetchone()
        return {**dict(row), "session_id": session_id} if row is not None else None

    def delete_browser_session(self, session_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "delete from oauth_browser_sessions where session_id = ?",
                (refresh_token_hash(session_id),),
            )

    def touch_browser_session(self, session_id: str, *, expires_at: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "update oauth_browser_sessions set last_seen_at = ?, expires_at = ? where session_id = ?",
                (_now_s(), expires_at, refresh_token_hash(session_id)),
            )

    def save_consent_grant(self, *, grant_key: str, user_id: str, client_id: str, scopes: list[str]) -> None:
        now_s = _now_s()
        with self._connect() as conn:
            conn.execute(
                """
                insert into oauth_consent_grants (grant_key, user_id, client_id, scopes_json, created_at, updated_at)
                values (?, ?, ?, ?, ?, ?)
                on conflict(grant_key) do update set
                  scopes_json = excluded.scopes_json,
                  updated_at = excluded.updated_at
                """,
                (grant_key, user_id, client_id, _json_dumps(scopes), now_s, now_s),
            )

    def get_consent_grant(self, grant_key: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "select * from oauth_consent_grants where grant_key = ?",
                (grant_key,),
            ).fetchone()
        if row is None:
            return None
        payload = dict(row)
        payload["scopes"] = _json_loads(payload.pop("scopes_json", None), [])
        return payload

    def list_connections(self, user_id: str) -> list[dict[str, Any]]:
        """The apps this user approved and has not disconnected, newest first."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                select client_id, max(created_at) as approved_at from (
                  select client_id, created_at from oauth_grants where user_id = ? and revoked_at is null
                  union all
                  select client_id, updated_at from oauth_consent_grants where user_id = ?
                ) group by client_id order by approved_at desc
                """,
                (user_id, user_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def disconnect(self, *, user_id: str, client_id: str) -> None:
        """End everything this app holds for this user. It has to ask again."""
        now_s = _now_s()
        with self._connect() as conn:
            conn.execute(
                "update oauth_grants set revoked_at = ?, updated_at = ? where user_id = ? and client_id = ? and revoked_at is null",
                (now_s, now_s, user_id, client_id),
            )
            conn.execute(
                "update oauth_auth_codes set used_at = ? where user_id = ? and client_id = ? and used_at is null",
                (now_s, user_id, client_id),
            )
            conn.execute("delete from oauth_consent_grants where user_id = ? and client_id = ?", (user_id, client_id))

    def save_auth_request(self, payload: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                insert into oauth_auth_requests (
                  request_id, client_id, redirect_uri, redirect_uri_provided_explicitly, state,
                  scopes_json, code_challenge, resource, created_at, expires_at,
                  wallet_nonce, wallet_message, wallet_message_expires_at, completed_at, browser_session_id
                ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                on conflict(request_id) do update set
                  wallet_nonce = excluded.wallet_nonce,
                  wallet_message = excluded.wallet_message,
                  wallet_message_expires_at = excluded.wallet_message_expires_at,
                  completed_at = excluded.completed_at,
                  browser_session_id = excluded.browser_session_id
                """,
                (
                    payload["request_id"],
                    payload["client_id"],
                    payload["redirect_uri"],
                    1 if payload.get("redirect_uri_provided_explicitly") else 0,
                    payload.get("state"),
                    _json_dumps(payload.get("scopes") or []),
                    payload["code_challenge"],
                    payload.get("resource"),
                    payload["created_at"],
                    payload["expires_at"],
                    payload.get("wallet_nonce"),
                    payload.get("wallet_message"),
                    payload.get("wallet_message_expires_at"),
                    payload.get("completed_at"),
                    payload.get("browser_session_id"),
                ),
            )

    def get_auth_request(self, request_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "select * from oauth_auth_requests where request_id = ?",
                (request_id,),
            ).fetchone()
        if row is None:
            return None
        payload = dict(row)
        payload["scopes"] = _json_loads(payload.pop("scopes_json", None), [])
        payload["redirect_uri_provided_explicitly"] = bool(payload.get("redirect_uri_provided_explicitly"))
        return payload

    def mark_auth_request_browser_session(self, request_id: str, browser_session_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "update oauth_auth_requests set browser_session_id = ? where request_id = ?",
                (refresh_token_hash(browser_session_id), request_id),
            )

    def complete_auth_request(self, request_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "update oauth_auth_requests set completed_at = ? where request_id = ?",
                (_now_s(), request_id),
            )

    def save_auth_code(self, payload: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                insert into oauth_auth_codes (
                  code, client_id, user_id, redirect_uri, redirect_uri_provided_explicitly,
                  scopes_json, code_challenge, resource, created_at, expires_at, used_at
                ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    refresh_token_hash(payload["code"]),
                    payload["client_id"],
                    payload["user_id"],
                    payload["redirect_uri"],
                    1 if payload.get("redirect_uri_provided_explicitly") else 0,
                    _json_dumps(payload.get("scopes") or []),
                    payload["code_challenge"],
                    payload.get("resource"),
                    payload["created_at"],
                    payload["expires_at"],
                    payload.get("used_at"),
                ),
            )

    def get_auth_code(self, code: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "select * from oauth_auth_codes where code = ?",
                (refresh_token_hash(code),),
            ).fetchone()
        if row is None:
            return None
        payload = {**dict(row), "code": code}
        payload["scopes"] = _json_loads(payload.pop("scopes_json", None), [])
        payload["redirect_uri_provided_explicitly"] = bool(payload.get("redirect_uri_provided_explicitly"))
        return payload

    def mark_auth_code_used(self, code: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "update oauth_auth_codes set used_at = ? where code = ?",
                (_now_s(), refresh_token_hash(code)),
            )

    def consume_auth_code(self, code: str) -> bool:
        now_s = _now_s()
        with self._connect() as conn:
            cur = conn.execute(
                "update oauth_auth_codes set used_at = ? where code = ? and used_at is null and expires_at > ?",
                (now_s, refresh_token_hash(code), now_s),
            )
            return cur.rowcount == 1

    def save_grant(self, *, grant_id: str, user_id: str, client_id: str, scopes: list[str], resource: str | None) -> None:
        now_s = _now_s()
        with self._connect() as conn:
            conn.execute(
                """
                insert into oauth_grants (grant_id, client_id, user_id, scopes_json, resource, created_at, updated_at, revoked_at)
                values (?, ?, ?, ?, ?, ?, ?, null)
                on conflict(grant_id) do update set
                  scopes_json = excluded.scopes_json,
                  resource = excluded.resource,
                  updated_at = excluded.updated_at
                """,
                (grant_id, client_id, user_id, _json_dumps(scopes), resource, now_s, now_s),
            )

    def get_grant(self, grant_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "select * from oauth_grants where grant_id = ?",
                (grant_id,),
            ).fetchone()
        if row is None:
            return None
        payload = dict(row)
        payload["scopes"] = _json_loads(payload.pop("scopes_json", None), [])
        return payload

    def revoke_grant(self, grant_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "update oauth_grants set revoked_at = ?, updated_at = ? where grant_id = ?",
                (_now_s(), _now_s(), grant_id),
            )

    def save_refresh_token(
        self,
        *,
        token: str,
        grant_id: str,
        client_id: str,
        user_id: str,
        scopes: list[str],
        resource: str | None,
        expires_at: int | None,
    ) -> None:
        token_hash = refresh_token_hash(token)
        with self._connect() as conn:
            conn.execute(
                """
                insert into oauth_refresh_tokens (
                  token_hash, grant_id, client_id, user_id, scopes_json, resource,
                  created_at, expires_at, rotated_to_hash, revoked_at
                ) values (?, ?, ?, ?, ?, ?, ?, ?, null, null)
                """,
                (
                    token_hash,
                    grant_id,
                    client_id,
                    user_id,
                    _json_dumps(scopes),
                    resource,
                    _now_s(),
                    expires_at,
                ),
            )

    def get_refresh_token(self, token: str) -> dict[str, Any] | None:
        token_hash = refresh_token_hash(token)
        with self._connect() as conn:
            row = conn.execute(
                "select * from oauth_refresh_tokens where token_hash = ?",
                (token_hash,),
            ).fetchone()
        if row is None:
            return None
        payload = dict(row)
        payload["token"] = token
        payload["scopes"] = _json_loads(payload.pop("scopes_json", None), [])
        return payload

    def rotate_refresh_token(self, old_token: str, new_token: str) -> bool:
        old_hash = refresh_token_hash(old_token)
        new_hash = refresh_token_hash(new_token)
        with self._connect() as conn:
            cur = conn.execute(
                "update oauth_refresh_tokens set rotated_to_hash = ? where token_hash = ? and rotated_to_hash is null and revoked_at is null",
                (new_hash, old_hash),
            )
            return cur.rowcount == 1
