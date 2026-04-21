from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_APP_REPO = ROOT.parent / "pryv-app"
DEFAULT_CHAT_UI_REPO = ROOT.parent / "pryv-chat-ui"


@dataclass
class AuditCheck:
    repo: str
    status: str
    title: str
    detail: str
    path: str | None = None


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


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


def _audit_app_repo(repo_path: Path, results: list[AuditCheck]) -> None:
    provider_path = repo_path / "providers" / "AccountProvider.tsx"
    use_chat_path = repo_path / "hooks" / "useChat.ts"
    history_path = repo_path / "hooks" / "useChatHistory.ts"
    private_key_export_path = repo_path / "lib" / "thirdweb" / "private-key-export.ts"

    if not provider_path.exists():
        _add_check(results, "app", "fail", "Account Provider Missing", "Cannot verify wallet bootstrap without AccountProvider.tsx.", provider_path)
        return

    provider_text = _read_text(provider_path)
    use_chat_text = _read_text(use_chat_path) if use_chat_path.exists() else ""
    history_text = _read_text(history_path) if history_path.exists() else ""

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

    if "/chat-history" in history_text or "/chat" in history_text:
        _add_check(results, "app", "fail", "Encrypted V2 Storage Routes", "The mobile app hook still targets legacy /chat and /chat-history endpoints.", history_path)
    elif "/v2/chat" in history_text and "/v2/chat-history" in history_text:
        _add_check(results, "app", "pass", "Encrypted V2 Storage Routes", "The mobile app targets /v2 chat storage endpoints.", history_path)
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

    if private_key_export_path.exists():
        _add_check(results, "app", "pass", "Wallet Secret Export", "A wallet private-key export helper exists in the mobile app.", private_key_export_path)
    else:
        _add_check(results, "app", "fail", "Wallet Secret Export", "No mobile-app wallet private-key export helper was found, so local wrap-key derivation is not verifiable here.", private_key_export_path)


def _audit_chat_ui_repo(repo_path: Path, results: list[AuditCheck]) -> None:
    provider_path = repo_path / "components" / "account-provider.tsx"
    history_path = repo_path / "hooks" / "use-chat-history.ts"
    use_chat_path = repo_path / "hooks" / "use-chat.tsx"
    user_hash_cache_path = repo_path / "lib" / "auth" / "user-hash-cache.ts"
    private_key_export_path = repo_path / "lib" / "thirdweb" / "private-key-export.ts"

    if not provider_path.exists():
        _add_check(results, "chat-ui", "fail", "Account Provider Missing", "Cannot verify web wallet bootstrap without account-provider.tsx.", provider_path)
        return

    provider_text = _read_text(provider_path)
    history_text = _read_text(history_path) if history_path.exists() else ""
    use_chat_text = _read_text(use_chat_path) if use_chat_path.exists() else ""
    user_hash_cache_text = _read_text(user_hash_cache_path) if user_hash_cache_path.exists() else ""
    private_key_export_text = _read_text(private_key_export_path) if private_key_export_path.exists() else ""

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

    if "/api/tee/chat-history" in history_text or "/api/tee/chat" in history_text:
        _add_check(results, "chat-ui", "fail", "Encrypted V2 Storage Routes", "The web chat UI still targets legacy proxied chat routes instead of /v2 storage routes.", history_path)
    elif "/api/tee/v2/chat-history" in history_text and "/api/tee/v2/chat" in history_text:
        _add_check(results, "chat-ui", "pass", "Encrypted V2 Storage Routes", "The web chat UI targets /v2 chat storage routes.", history_path)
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

    if "canExportThirdwebPrivateKey" in private_key_export_text:
        _add_check(results, "chat-ui", "pass", "Wallet Secret Export", "The web chat UI has a thirdweb private-key export capability that can support local wrap-key derivation.", private_key_export_path)
    else:
        _add_check(results, "chat-ui", "fail", "Wallet Secret Export", "No web chat UI private-key export helper was found.", private_key_export_path)


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit adjacent client repos for encrypted-chat-v2 wiring.")
    parser.add_argument("--app-repo", default=str(DEFAULT_APP_REPO))
    parser.add_argument("--chat-ui-repo", default=str(DEFAULT_CHAT_UI_REPO))
    parser.add_argument("--strict", action="store_true", help="Exit 1 when any fail-level finding is present.")
    args = parser.parse_args()

    results: list[AuditCheck] = []

    app_repo = Path(args.app_repo).resolve()
    chat_ui_repo = Path(args.chat_ui_repo).resolve()

    if app_repo.exists():
        _audit_app_repo(app_repo, results)
    else:
        _add_check(results, "app", "fail", "Repo Missing", "The adjacent mobile app repo could not be found.", app_repo)

    if chat_ui_repo.exists():
        _audit_chat_ui_repo(chat_ui_repo, results)
    else:
        _add_check(results, "chat-ui", "fail", "Repo Missing", "The adjacent web chat-ui repo could not be found.", chat_ui_repo)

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
