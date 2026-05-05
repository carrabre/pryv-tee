from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_APP_REPO = ROOT.parent / "pryv-app"
DEFAULT_CHAT_UI_REPO = ROOT.parent / "pryv-chat-ui"
DEFAULT_API_REPO = ROOT.parent / "pryv-API"


@dataclass
class AuditCheck:
    repo: str
    status: str
    title: str
    detail: str
    path: str | None = None


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _read_optional_text(path: Path) -> str:
    try:
        return _read_text(path) if path.exists() else ""
    except OSError:
        return ""


def _add_check(results: list[AuditCheck], repo: str, status: str, title: str, detail: str, path: Path | None = None):
    results.append(
        AuditCheck(
            repo=repo,
            status=status,
            title=title,
            detail=detail,
            path=str(path) if path is not None else None,
        )
    )


def _parse_env_files(repo_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for name in (".env", ".env.local", ".env.example"):
        path = repo_path / name
        if not path.exists():
            continue
        for raw_line in _read_optional_text(path).splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and value and key not in values:
                values[key] = value
    return values


def _normalize_url(value: str | None) -> str | None:
    if not value:
        return None
    normalized = value.strip().rstrip("/")
    return normalized or None


def _redact_value(value: str | None) -> str:
    if not value:
        return "unset"
    normalized = value.strip()
    if len(normalized) <= 10:
        return "***"
    return f"{normalized[:4]}...{normalized[-4:]}"


def _audit_tee_repo(repo_path: Path, results: list[AuditCheck]) -> None:
    app_path = repo_path / "app.py"
    pinata_path = repo_path / "pinata.py"
    e2e_path = repo_path / "scripts" / "test_encrypted_chat_e2e.mjs"

    app_text = _read_optional_text(app_path)
    pinata_text = _read_optional_text(pinata_path)
    e2e_text = _read_optional_text(e2e_path)

    if not app_text:
        _add_check(results, "tee", "fail", "Backend App Missing", "Cannot verify TEE chat-history routes without app.py.", app_path)
        return

    if '@app.get("/user-hash")' in app_text and "user_hash" in app_text and "salt_wallet_address" in app_text:
        _add_check(results, "tee", "pass", "User Hash Endpoint", "The TEE derives stable wallet-backed user hashes through /user-hash.", app_path)
    else:
        _add_check(results, "tee", "fail", "User Hash Endpoint", "Could not confirm the TEE /user-hash wallet-to-userHash bootstrap.", app_path)

    if "_require_user_auth" in app_text and "salt_wallet_address(wallet_address.lower())" in app_text and "wallet_user_id != normalized_expected" in app_text and '"USER_MISMATCH"' in app_text:
        _add_check(results, "tee", "pass", "Wallet/UserHash Authorization", "Wallet auth is checked against the expected hashed user id.", app_path)
    else:
        _add_check(results, "tee", "fail", "Wallet/UserHash Authorization", "Could not confirm wallet auth rejects mismatched userHash access.", app_path)

    route_action_pairs = [
        ('@app.put("/v2/chat")', '"chat_write"'),
        ('@app.get("/v2/chat")', '"chat_read"'),
        ('@app.put("/v2/chat-history")', '"chat_history_write"'),
        ('@app.get("/v2/chat-history")', '"chat_history_read"'),
        ('@app.get("/v2/chat-export")', '"chat_export"'),
        ('@app.post("/v2/chat-mode/activate")', '"chat_history_write"'),
    ]
    missing_route_actions = [
        route for route, action in route_action_pairs if route not in app_text or action not in app_text
    ]
    if not missing_route_actions:
        _add_check(results, "tee", "pass", "Encrypted V2 Route Auth", "All encrypted-v2 storage/export/mode routes and wallet-auth actions are present.", app_path)
    else:
        _add_check(results, "tee", "fail", "Encrypted V2 Route Auth", f"Missing expected route/action wiring: {', '.join(missing_route_actions)}.", app_path)

    if "ENCRYPTED_CHAT_REQUIRES_NO_SAVE" in app_text and "PROMPT_PRIVACY_MODE_REQUIRED" in app_text and "confidential_compute" in app_text:
        _add_check(results, "tee", "pass", "Encrypted Prompt Contract", "Encrypted-v2 prompt requests require explicit confidential_compute mode and noSave.", app_path)
    else:
        _add_check(results, "tee", "fail", "Encrypted Prompt Contract", "Could not confirm encrypted-v2 prompt privacy/noSave enforcement.", app_path)

    if "ENCRYPTED_CHAT_V2_LEGACY_CHAT_READ_DISABLED" in app_text and "ENCRYPTED_CHAT_V2_LEGACY_HISTORY_READ_DISABLED" in app_text:
        _add_check(results, "tee", "pass", "Legacy Read Guard", "Legacy chat/history reads are disabled once encrypted chat v2 is active.", app_path)
    else:
        _add_check(results, "tee", "fail", "Legacy Read Guard", "Could not confirm legacy chat/history reads are blocked for encrypted-v2 users.", app_path)

    if "PNT_ENCRYPTED_CHATS_GROUP_ID" in pinata_text and "PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID" in pinata_text and "encrypted_chat_v2" in pinata_text:
        _add_check(results, "tee", "pass", "Encrypted Pinata Groups", "Encrypted chat and history documents are stored in dedicated encrypted-v2 Pinata groups.", pinata_path)
    else:
        _add_check(results, "tee", "fail", "Encrypted Pinata Groups", "Could not confirm dedicated encrypted-v2 Pinata storage groups.", pinata_path)

    if "wrongWalletGet" in e2e_text and "--skipBackend" in e2e_text and "/v2/chat-history" in e2e_text:
        _add_check(results, "tee", "pass", "Backend E2E Contract Script", "The E2E script covers fixture crypto, v2 storage, prompt contract, and wrong-wallet reads.", e2e_path)
    else:
        _add_check(results, "tee", "warn", "Backend E2E Contract Script", "The encrypted-chat E2E script was not found or does not cover the full cross-device contract.", e2e_path)


def _audit_app_repo(repo_path: Path, results: list[AuditCheck]) -> None:
    provider_path = repo_path / "providers" / "AccountProvider.tsx"
    app_chat_path = repo_path / "app" / "chat.tsx"
    use_chat_path = repo_path / "hooks" / "useChat.ts"
    history_path = repo_path / "hooks" / "useChatHistory.ts"
    encrypted_v2_path = repo_path / "lib" / "chat" / "encryptedV2.ts"
    private_key_export_path = repo_path / "lib" / "thirdweb" / "private-key-export.ts"
    pii_types_path = repo_path / "lib" / "pii" / "types.ts"
    backend_routes_path = repo_path / "backend" / "src" / "routes.ts"

    if not provider_path.exists():
        _add_check(results, "app", "fail", "Account Provider Missing", "Cannot verify wallet bootstrap without AccountProvider.tsx.", provider_path)
        return

    provider_text = _read_text(provider_path)
    app_chat_text = _read_text(app_chat_path) if app_chat_path.exists() else ""
    use_chat_text = _read_text(use_chat_path) if use_chat_path.exists() else ""
    history_text = _read_text(history_path) if history_path.exists() else ""
    encrypted_v2_text = _read_text(encrypted_v2_path) if encrypted_v2_path.exists() else ""
    pii_types_text = _read_text(pii_types_path) if pii_types_path.exists() else ""
    backend_routes_text = _read_text(backend_routes_path) if backend_routes_path.exists() else ""

    if "normalizeWalletAddress" in provider_text and ".toLowerCase()" in provider_text:
        _add_check(results, "app", "pass", "Wallet Normalization", "The mobile app normalizes wallet addresses to lowercase before caching and auth bootstrap.", provider_path)
    else:
        _add_check(results, "app", "fail", "Wallet Normalization", "Could not confirm lowercase wallet normalization in the mobile app auth bootstrap.", provider_path)

    if "buildTeeEnclaveUrl('/user-hash')" in provider_text:
        _add_check(results, "app", "pass", "User Hash Bootstrap", "The mobile app requests /user-hash during wallet authentication.", provider_path)
    else:
        _add_check(results, "app", "fail", "User Hash Bootstrap", "The mobile app does not clearly bootstrap through /user-hash.", provider_path)

    if "USER_HASH_STORAGE_KEY_PREFIX" in provider_text and "normalizeWalletAddress" in provider_text:
        _add_check(results, "app", "pass", "Wallet-Keyed Cache", "The mobile app caches user hashes per normalized wallet address.", provider_path)
    else:
        _add_check(results, "app", "warn", "Wallet-Keyed Cache", "Could not confirm wallet-keyed user-hash caching in the mobile app.", provider_path)

    if "noSave: false" in use_chat_text:
        _add_check(results, "app", "fail", "Encrypted Prompt Contract", "The mobile app still hardcodes noSave=false in the main prompt flow.", use_chat_path)
    elif "noSave: true" in use_chat_text or "encryptedChatV2" in use_chat_text:
        _add_check(results, "app", "pass", "Encrypted Prompt Contract", "The mobile app appears to support encrypted stateless prompt requests.", use_chat_path)
    else:
        _add_check(results, "app", "warn", "Encrypted Prompt Contract", "Could not confirm encrypted prompt routing in the mobile app.", use_chat_path)

    has_v2_routes = "/v2/chat" in history_text and "/v2/chat-history" in history_text
    has_legacy_routes = "/chat-history" in history_text or "/chat" in history_text
    has_migration_flow = "migrateLegacy" in history_text and "storage: 'legacy'" in history_text
    if has_v2_routes and (not has_legacy_routes or has_migration_flow):
        _add_check(results, "app", "pass", "Encrypted V2 Storage Routes", "The mobile app targets /v2 chat storage endpoints.", history_path)
    elif has_v2_routes:
        _add_check(results, "app", "warn", "Encrypted V2 Storage Routes", "The mobile app targets /v2 storage but still references legacy routes outside a clearly detected migration cleanup flow.", history_path)
    elif has_legacy_routes:
        _add_check(results, "app", "fail", "Encrypted V2 Storage Routes", "The mobile app hook still targets legacy /chat and /chat-history endpoints.", history_path)
    else:
        _add_check(results, "app", "warn", "Encrypted V2 Storage Routes", "Could not confirm which chat storage routes the mobile app uses.", history_path)

    if "encryptedChatV2" in use_chat_text or "encryptedChatV2" in history_text:
        _add_check(results, "app", "pass", "Encrypted Chat Flag", "The mobile app references encryptedChatV2 in its chat flow.", use_chat_path)
    else:
        _add_check(results, "app", "fail", "Encrypted Chat Flag", "The mobile app does not reference encryptedChatV2 in the current chat hooks.", use_chat_path)

    if "chatPiiParameters" in use_chat_text:
        _add_check(results, "app", "pass", "Client PII Continuity", "The mobile app passes chatPiiParameters through prompt requests.", use_chat_path)
    else:
        _add_check(results, "app", "fail", "Client PII Continuity", "The mobile app does not pass chatPiiParameters in the main prompt hook.", use_chat_path)

    if "privacyMode" in use_chat_text and "confidential_compute" in use_chat_text:
        _add_check(results, "app", "pass", "Prompt Privacy Mode", "The mobile app labels encrypted-v2 AI prompts as confidential_compute.", use_chat_path)
    else:
        _add_check(results, "app", "fail", "Prompt Privacy Mode", "The mobile app does not clearly send privacyMode=confidential_compute for encrypted-v2 prompt requests.", use_chat_path)

    if "privacyMode: 'confidential_compute'" in app_chat_text:
        _add_check(results, "app", "pass", "Preview Privacy Mode", "The mobile app inline PII preview/send flow preserves the confidential_compute label for encrypted-v2 prompts.", app_chat_path)
    else:
        _add_check(results, "app", "fail", "Preview Privacy Mode", "The mobile app inline PII preview/send flow does not clearly preserve privacyMode=confidential_compute.", app_chat_path)

    if "E2EE_PROMPT_UNSUPPORTED" in backend_routes_text and "PROMPT_PRIVACY_MODE_REQUIRED" in backend_routes_text:
        _add_check(results, "app", "pass", "Reference Prompt Privacy Gate", "The mobile reference backend rejects strict E2EE prompt transport and unlabeled encrypted-v2 prompt requests.", backend_routes_path)
    else:
        _add_check(results, "app", "fail", "Reference Prompt Privacy Gate", "The mobile reference backend does not enforce the encrypted-v2 prompt privacy-mode contract.", backend_routes_path)

    if "privacyMode" in pii_types_text and "e2ee_private_archive" in pii_types_text:
        _add_check(results, "app", "pass", "Privacy Mode Types", "The mobile app prompt types include the encrypted-chat privacy modes.", pii_types_path)
    else:
        _add_check(results, "app", "fail", "Privacy Mode Types", "The mobile app prompt types do not include the encrypted-chat privacy mode field.", pii_types_path)

    if "chat_export" in (history_text + use_chat_text) or "chat-export" in (history_text + use_chat_text) or "chat/export" in (history_text + use_chat_text):
        _add_check(results, "app", "pass", "Encrypted Export Client", "The mobile app references the encrypted chat export endpoint/signing action.", history_path)
    else:
        _add_check(results, "app", "warn", "Encrypted Export Client", "The mobile app stores encrypted v2 chats but has no detected chat export client/UI wiring.", history_path)

    if "text?:" in pii_types_text and "engine?: 'presidio' | 'model'" in pii_types_text:
        _add_check(results, "app", "pass", "Model Text PII Config Type", "The mobile app PII config type accepts the optional model-backed text redaction engine.", pii_types_path)
    else:
        _add_check(results, "app", "warn", "Model Text PII Config Type", "Could not confirm mobile PII config support for piiConfig.text.engine.", pii_types_path)

    if "deriveUserWrapKeyFromSignature" in encrypted_v2_text and "buildEncryptedChatKeyMessage" in encrypted_v2_text:
        _add_check(results, "app", "pass", "Wallet-Owned Wrap Key", "The mobile app derives its encrypted-chat wrap key from a wallet signature challenge.", encrypted_v2_path)
    elif private_key_export_path.exists():
        _add_check(results, "app", "pass", "Wallet Secret Export", "A wallet private-key export helper exists in the mobile app.", private_key_export_path)
    else:
        _add_check(results, "app", "fail", "Wallet-Owned Wrap Key", "No mobile-app wallet signature wrap-key derivation or private-key export helper was found.", encrypted_v2_path)


def _audit_chat_ui_repo(repo_path: Path, results: list[AuditCheck]) -> None:
    provider_path = repo_path / "components" / "account-provider.tsx"
    history_path = repo_path / "hooks" / "use-chat-history.ts"
    use_chat_path = repo_path / "hooks" / "use-chat.tsx"
    ipfs_chat_path = repo_path / "components" / "chat" / "ipfs-chat.tsx"
    user_hash_cache_path = repo_path / "lib" / "auth" / "user-hash-cache.ts"
    private_key_export_path = repo_path / "lib" / "thirdweb" / "private-key-export.ts"
    pii_types_path = repo_path / "lib" / "pii" / "types.ts"
    pii_request_config_path = repo_path / "lib" / "pii" / "request-config.ts"
    prompt_proxy_path = repo_path / "lib" / "tee" / "prompt-route-core.ts"

    if not provider_path.exists():
        _add_check(results, "chat-ui", "fail", "Account Provider Missing", "Cannot verify web wallet bootstrap without account-provider.tsx.", provider_path)
        return

    provider_text = _read_text(provider_path)
    history_text = _read_text(history_path) if history_path.exists() else ""
    use_chat_text = _read_text(use_chat_path) if use_chat_path.exists() else ""
    ipfs_chat_text = _read_text(ipfs_chat_path) if ipfs_chat_path.exists() else ""
    user_hash_cache_text = _read_text(user_hash_cache_path) if user_hash_cache_path.exists() else ""
    private_key_export_text = _read_text(private_key_export_path) if private_key_export_path.exists() else ""
    pii_types_text = _read_text(pii_types_path) if pii_types_path.exists() else ""
    pii_request_config_text = _read_text(pii_request_config_path) if pii_request_config_path.exists() else ""
    prompt_proxy_text = _read_text(prompt_proxy_path) if prompt_proxy_path.exists() else ""

    if "/api/tee/user-hash" in provider_text:
        _add_check(results, "chat-ui", "pass", "User Hash Bootstrap", "The web chat UI bootstraps user identity through /api/tee/user-hash.", provider_path)
    else:
        _add_check(results, "chat-ui", "fail", "User Hash Bootstrap", "The web chat UI does not clearly call /api/tee/user-hash.", provider_path)

    if ".toLowerCase()" in provider_text:
        _add_check(results, "chat-ui", "pass", "Wallet Normalization", "The web chat UI lowercases wallet addresses during session/user-hash checks.", provider_path)
    else:
        _add_check(results, "chat-ui", "fail", "Wallet Normalization", "Could not confirm lowercase wallet normalization in the web chat UI.", provider_path)

    if ".toLowerCase()" in user_hash_cache_text:
        _add_check(results, "chat-ui", "pass", "Wallet-Keyed Cache", "The web chat UI cache keys user hashes by normalized wallet address.", user_hash_cache_path)
    else:
        _add_check(results, "chat-ui", "warn", "Wallet-Keyed Cache", "Could not confirm wallet-keyed user-hash caching in the web chat UI.", user_hash_cache_path)

    has_v2_routes = "/api/tee/v2/chat-history" in history_text and "/api/tee/v2/chat" in history_text
    has_legacy_routes = "/api/tee/chat-history" in history_text or "/api/tee/chat" in history_text
    has_migration_flow = "migrateLegacy" in history_text and "storage: 'legacy'" in history_text
    if has_v2_routes and (not has_legacy_routes or has_migration_flow):
        _add_check(results, "chat-ui", "pass", "Encrypted V2 Storage Routes", "The web chat UI targets /v2 chat storage routes.", history_path)
    elif has_v2_routes:
        _add_check(results, "chat-ui", "warn", "Encrypted V2 Storage Routes", "The web chat UI targets /v2 storage but still references legacy routes outside a clearly detected migration cleanup flow.", history_path)
    elif has_legacy_routes:
        _add_check(results, "chat-ui", "fail", "Encrypted V2 Storage Routes", "The web chat UI still targets legacy proxied chat routes instead of /v2 storage routes.", history_path)
    else:
        _add_check(results, "chat-ui", "warn", "Encrypted V2 Storage Routes", "Could not confirm which chat storage routes the web chat UI uses.", history_path)

    if "encryptedChatV2" in use_chat_text or "encryptedChatV2" in history_text:
        _add_check(results, "chat-ui", "pass", "Encrypted Chat Flag", "The web chat UI references encryptedChatV2 in its chat flow.", use_chat_path)
    else:
        _add_check(results, "chat-ui", "fail", "Encrypted Chat Flag", "The web chat UI does not reference encryptedChatV2 in the main chat hooks.", use_chat_path)

    if "chatPiiParameters" in use_chat_text:
        _add_check(results, "chat-ui", "pass", "Client PII Continuity", "The web chat UI forwards chatPiiParameters through prompt requests.", use_chat_path)
    else:
        _add_check(results, "chat-ui", "fail", "Client PII Continuity", "The web chat UI does not pass chatPiiParameters in the main prompt hook.", use_chat_path)

    if "privacyMode" in use_chat_text and "confidential_compute" in use_chat_text:
        _add_check(results, "chat-ui", "pass", "Prompt Privacy Mode", "The web chat UI labels encrypted-v2 AI prompts as confidential_compute.", use_chat_path)
    else:
        _add_check(results, "chat-ui", "fail", "Prompt Privacy Mode", "The web chat UI does not clearly send privacyMode=confidential_compute for encrypted-v2 prompt requests.", use_chat_path)

    if "privacyMode" in ipfs_chat_text and "confidential_compute" in ipfs_chat_text:
        _add_check(results, "chat-ui", "pass", "Inline Preview Privacy Mode", "The web inline PII preview/send flow preserves the confidential_compute label for encrypted-v2 prompts.", ipfs_chat_path)
    else:
        _add_check(results, "chat-ui", "fail", "Inline Preview Privacy Mode", "The web inline PII preview/send flow does not clearly preserve privacyMode=confidential_compute.", ipfs_chat_path)

    if "PromptPrivacyMode" in pii_types_text and "e2ee_private_archive" in pii_types_text:
        _add_check(results, "chat-ui", "pass", "Privacy Mode Types", "The web chat UI prompt types include the encrypted-chat privacy modes.", pii_types_path)
    else:
        _add_check(results, "chat-ui", "fail", "Privacy Mode Types", "The web chat UI prompt types do not include the encrypted-chat privacy mode field.", pii_types_path)

    if "E2EE_PROMPT_UNSUPPORTED" in prompt_proxy_text and "PROMPT_PRIVACY_MODE_REQUIRED" in prompt_proxy_text:
        _add_check(results, "chat-ui", "pass", "Prompt Proxy Privacy Gate", "The web chat proxy rejects strict E2EE prompt transport and unlabeled encrypted-v2 prompt requests.", prompt_proxy_path)
    else:
        _add_check(results, "chat-ui", "fail", "Prompt Proxy Privacy Gate", "The web chat proxy does not enforce the encrypted-v2 prompt privacy-mode contract before forwarding.", prompt_proxy_path)

    if "chat_export" in (history_text + use_chat_text) or "chat-export" in (history_text + use_chat_text) or "chat/export" in (history_text + use_chat_text):
        _add_check(results, "chat-ui", "pass", "Encrypted Export Client", "The web chat UI references the encrypted chat export endpoint/signing action.", history_path)
    else:
        _add_check(results, "chat-ui", "warn", "Encrypted Export Client", "The web chat UI stores encrypted v2 chats but has no detected chat export client/UI wiring.", history_path)

    if "NEXT_PUBLIC_PII_TEXT_REDACTION_ENGINE" in pii_request_config_text and "engine: 'model'" in pii_request_config_text:
        _add_check(results, "chat-ui", "pass", "Model Text PII Config", "The web chat UI can opt into piiConfig.text.engine=model from a frontend env flag.", pii_request_config_path)
    else:
        _add_check(results, "chat-ui", "warn", "Model Text PII Config", "Could not confirm web chat UI support for the optional model-backed text redaction engine.", pii_request_config_path)

    if "canExportThirdwebPrivateKey" in private_key_export_text:
        _add_check(results, "chat-ui", "pass", "Wallet Secret Export", "The web chat UI has a thirdweb private-key export capability that can support local wrap-key derivation.", private_key_export_path)
    else:
        _add_check(results, "chat-ui", "fail", "Wallet Secret Export", "No web chat UI private-key export helper was found.", private_key_export_path)


def _audit_chat_ui_mobile_workspace(repo_path: Path, results: list[AuditCheck]) -> None:
    mobile_path = repo_path / "mobile"
    webview_path = mobile_path / "app" / "index.tsx"
    starter_tab_path = mobile_path / "app" / "(tabs)" / "index.tsx"

    if not mobile_path.exists():
        _add_check(results, "chat-ui-mobile", "warn", "Mobile Workspace Missing", "No chat-ui/mobile workspace found to classify.", mobile_path)
        return

    webview_text = _read_optional_text(webview_path)
    starter_text = _read_optional_text(starter_tab_path)

    if "WebView" in webview_text and "/login" in webview_text:
        _add_check(results, "chat-ui-mobile", "pass", "WebView Companion", "The chat-ui mobile entrypoint wraps the web app login/chat surface.", webview_path)
    else:
        _add_check(results, "chat-ui-mobile", "warn", "WebView Companion", "Could not confirm the chat-ui mobile entrypoint is a web-app companion.", webview_path)

    if "mobile-local" in starter_text:
        status = "pass" if "noSave: true" in starter_text else "warn"
        detail = (
            "The starter tab still uses a local dev user id, but noSave=true prevents it from writing account history."
            if status == "pass"
            else "The starter tab uses mobile-local and may write non-account history; keep production sync in pryv-app."
        )
        _add_check(results, "chat-ui-mobile", status, "Starter Tab Is Dev-Only", detail, starter_tab_path)
    else:
        _add_check(results, "chat-ui-mobile", "pass", "Starter Tab Is Dev-Only", "No hardcoded mobile-local starter prompt was detected.", starter_tab_path)


def _audit_environment_parity(app_repo: Path, chat_ui_repo: Path, results: list[AuditCheck]) -> None:
    app_env = _parse_env_files(app_repo)
    chat_ui_env = _parse_env_files(chat_ui_repo)

    mobile_tee_url = _normalize_url(app_env.get("EXPO_PUBLIC_TEE_ENCLAVE_URL"))
    web_tee_url = _normalize_url(
        chat_ui_env.get("TEE_ENCLAVE_URL")
        or chat_ui_env.get("NEXT_PUBLIC_TEE_ENCLAVE_URL")
        or chat_ui_env.get("NEXT_PUBLIC_TEE_ENDPOINT")
    )
    if mobile_tee_url and web_tee_url:
        if mobile_tee_url == web_tee_url:
            _add_check(results, "env", "pass", "TEE URL Parity", f"Mobile and web env files target the same TEE backend ({web_tee_url}).")
        else:
            _add_check(results, "env", "fail", "TEE URL Parity", f"Mobile TEE URL ({mobile_tee_url}) differs from web TEE URL ({web_tee_url}).")
    else:
        _add_check(
            results,
            "env",
            "warn",
            "TEE URL Parity",
            f"Could not compare both TEE URLs from checked-in env files; mobile={mobile_tee_url or 'unset'}, web={web_tee_url or 'unset'}. Confirm deployed envs match.",
        )

    mobile_thirdweb = app_env.get("EXPO_PUBLIC_THIRDWEB_CLIENT_ID")
    web_thirdweb = chat_ui_env.get("NEXT_PUBLIC_THIRDWEB_CLIENT_ID")
    if mobile_thirdweb and web_thirdweb:
        if mobile_thirdweb == web_thirdweb:
            _add_check(results, "env", "pass", "Thirdweb Client ID Parity", f"Mobile and web env files use the same Thirdweb client ID ({_redact_value(web_thirdweb)}).")
        else:
            _add_check(results, "env", "fail", "Thirdweb Client ID Parity", f"Mobile Thirdweb client ID ({_redact_value(mobile_thirdweb)}) differs from web ({_redact_value(web_thirdweb)}).")
    else:
        _add_check(
            results,
            "env",
            "warn",
            "Thirdweb Client ID Parity",
            f"Could not compare both Thirdweb client IDs from checked-in env files; mobile={_redact_value(mobile_thirdweb)}, web={_redact_value(web_thirdweb)}. Confirm deployed envs match.",
        )


def _audit_api_repo(repo_path: Path, results: list[AuditCheck]) -> None:
    use_chat_path = repo_path / "hooks" / "use-chat.tsx"
    ipfs_chat_path = repo_path / "components" / "chat" / "ipfs-chat.tsx"
    pii_types_path = repo_path / "lib" / "pii" / "types.ts"
    pii_text_engine_path = repo_path / "lib" / "pii" / "text-engine.ts"
    docs_path = repo_path / "app" / "(platform)" / "docs" / "page.tsx"

    use_chat_text = _read_text(use_chat_path) if use_chat_path.exists() else ""
    ipfs_chat_text = _read_text(ipfs_chat_path) if ipfs_chat_path.exists() else ""
    pii_types_text = _read_text(pii_types_path) if pii_types_path.exists() else ""
    pii_text_engine_text = _read_text(pii_text_engine_path) if pii_text_engine_path.exists() else ""
    docs_text = _read_text(docs_path) if docs_path.exists() else ""

    if "privacyMode" in use_chat_text and "legacy_plaintext" in use_chat_text:
        _add_check(results, "api", "pass", "Prompt Privacy Mode", "The API frontend labels its legacy plaintext prompt flow explicitly.", use_chat_path)
    else:
        _add_check(results, "api", "fail", "Prompt Privacy Mode", "The API frontend prompt flow does not send an explicit legacy_plaintext privacyMode.", use_chat_path)

    if "privacyMode" in ipfs_chat_text and "legacy_plaintext" in ipfs_chat_text:
        _add_check(results, "api", "pass", "PII Preview Privacy Mode", "The API frontend PII preview flow labels legacy plaintext prompt transport explicitly.", ipfs_chat_path)
    else:
        _add_check(results, "api", "fail", "PII Preview Privacy Mode", "The API frontend PII preview flow does not include privacyMode=legacy_plaintext.", ipfs_chat_path)

    if "PromptPrivacyMode" in pii_types_text and "privacyMode" in pii_types_text:
        _add_check(results, "api", "pass", "Privacy Mode Types", "The API frontend prompt request type includes privacyMode.", pii_types_path)
    else:
        _add_check(results, "api", "fail", "Privacy Mode Types", "The API frontend prompt request type does not include privacyMode.", pii_types_path)

    if "NEXT_PUBLIC_PII_TEXT_REDACTION_ENGINE" in pii_text_engine_text and 'engine: "model"' in pii_text_engine_text:
        _add_check(results, "api", "pass", "Model Text PII Config", "The API frontend can opt into piiConfig.text.engine=model from a frontend env flag.", pii_text_engine_path)
    else:
        _add_check(results, "api", "warn", "Model Text PII Config", "Could not confirm API frontend support for the optional model-backed text redaction engine.", pii_text_engine_path)

    if "privacyMode" in docs_text and "piiConfig.text.engine" in docs_text:
        _add_check(results, "api", "pass", "Platform Docs", "The API frontend docs mention privacyMode and model-backed text PII config.", docs_path)
    else:
        _add_check(results, "api", "warn", "Platform Docs", "The API frontend docs do not fully describe privacyMode and piiConfig.text.engine.", docs_path)

    if "encryptedChatV2" in use_chat_text or "encryptedChatV2" in ipfs_chat_text:
        _add_check(results, "api", "pass", "Encrypted Chat V2 Product Surface", "The API frontend has encrypted-v2 chat product wiring.", use_chat_path)
    else:
        _add_check(results, "api", "warn", "Encrypted Chat V2 Product Surface", "The API frontend appears to be a legacy plaintext/API playground surface rather than an encrypted-v2 chat product.", use_chat_path)


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit cross-device encrypted chat history wiring across Pryv repos.")
    parser.add_argument("--tee-repo", default=str(ROOT))
    parser.add_argument("--app-repo", default=str(DEFAULT_APP_REPO))
    parser.add_argument("--chat-ui-repo", default=str(DEFAULT_CHAT_UI_REPO))
    parser.add_argument("--api-repo", default=str(DEFAULT_API_REPO))
    parser.add_argument("--skip-api", action="store_true", help="Skip the legacy adjacent pryv-API frontend audit.")
    parser.add_argument("--strict", action="store_true", help="Exit 1 when any fail-level finding is present.")
    args = parser.parse_args()

    results: list[AuditCheck] = []

    tee_repo = Path(args.tee_repo).resolve()
    app_repo = Path(args.app_repo).resolve()
    chat_ui_repo = Path(args.chat_ui_repo).resolve()
    api_repo = Path(args.api_repo).resolve()

    if tee_repo.exists():
        _audit_tee_repo(tee_repo, results)
    else:
        _add_check(results, "tee", "fail", "Repo Missing", "The TEE repo could not be found.", tee_repo)

    if app_repo.exists():
        _audit_app_repo(app_repo, results)
    else:
        _add_check(results, "app", "fail", "Repo Missing", "The adjacent mobile app repo could not be found.", app_repo)

    if chat_ui_repo.exists():
        _audit_chat_ui_repo(chat_ui_repo, results)
        _audit_chat_ui_mobile_workspace(chat_ui_repo, results)
    else:
        _add_check(results, "chat-ui", "fail", "Repo Missing", "The adjacent web chat-ui repo could not be found.", chat_ui_repo)

    if app_repo.exists() and chat_ui_repo.exists():
        _audit_environment_parity(app_repo, chat_ui_repo, results)

    if args.skip_api:
        _add_check(results, "api", "warn", "API Frontend Audit Skipped", "Skipped adjacent pryv-API audit because --skip-api was set.", api_repo)
    elif api_repo.exists():
        _audit_api_repo(api_repo, results)
    else:
        _add_check(results, "api", "fail", "Repo Missing", "The adjacent API frontend repo could not be found.", api_repo)

    payload = {
        "checks": [asdict(result) for result in results],
        "summary": {
            "pass": sum(result.status == "pass" for result in results),
            "warn": sum(result.status == "warn" for result in results),
            "fail": sum(result.status == "fail" for result in results),
        },
    }
    print(json.dumps(payload, indent=2))

    if args.strict and payload["summary"]["fail"] > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
