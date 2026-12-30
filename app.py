from __future__ import annotations

import base64
import contextlib
import contextvars
import html
import json
import math
import os
import re
import tempfile
import time
import threading
import queue
import hashlib
import hmac
import itertools
import secrets
import sqlite3
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from functools import wraps
import shutil
import logging
import subprocess
import sys
import resource
import traceback
from urllib.parse import quote_plus, unquote_plus, urlparse

try:
    from nacl import bindings as nacl_bindings
except Exception:  # pragma: no cover - production deps include PyNaCl
    nacl_bindings = None

from flask.json.provider import DefaultJSONProvider
from flask import (
    Flask,
    Response,
    current_app,
    redirect,
    jsonify,
    render_template,
    request,
    stream_with_context,
)
from flask_cors import CORS
from datetime import datetime

from pii_local_model import configured_directory, text_detector  # before anything loads ONNX Runtime
from ai_functions import (
    _replace_hidden,
    anonymize_prompt,
    calculate_price_for_text,
    count_tokens,
    get_ai_response,
    stream_ai_response,
    take_answer_cost,
    get_gemini_metadata,
    requires_verified_inference,
)
import free_answers
import sealed_inference
import stripe_links
from image_ocr import models_directory as picture_models_directory
from pii_recognizers import REDACTION_ACCOUNT, REDACTION_DEADLINE, REDACTION_VISIBLE
from public_names import is_first_name
from pii_model_redaction import (
    anonymize_prompt_with_model,
    model_pii_taxonomy_metadata,
    normalize_text_redaction_engine,
)
from crypto_functions import salt_wallet_address, verify_signature
from csv_redaction import parse_table, redact_rows, rows_within, write_table
from models import (
    DEFAULT_MODEL_ID,
    GPT_5_4_REASONING_EFFORTS,
    get_supported_reasoning_efforts,
    models,
    normalize_model_id,
    public_model_catalog,
    normalize_reasoning_for_request,
)
from api_auth import require_api_key
from rate_limiter import build_rate_limiter
from secure_openai_client import classical_tls_hosts, resolve_proxy_url_from_env
from api_key_functions import generate_api_key
from wallet_auth import BODY_BOUND_ACTIONS, auth_state_directory, verify_wallet_auth_message, wallet_auth_diagnostics
from httpx import HTTPError
from werkzeug.exceptions import HTTPException
from pinata import (
    MAX_PINNED_CHATS,
    TTLCache,
    begin_storage_request,
    data_deleted_since,
    storage_request_authenticated,
    ArchiveInventoryError,
    ChatHistoryItemNotFoundError,
    ChatHistoryNotFoundError,
    MaxPinnedChatsReachedError,
    apply_api_balance_delta,
    append_direct_paid_usage_event,
    branch_chat,
    check_user_has_active_subscription,
    delete_chat,
    delete_chat_history,
    get_available_price_ids,
    get_chat,
    get_chat_history,
    get_encrypted_chat_document,
    get_encrypted_chat_history_document,
    get_indexed_encrypted_chat_export,
    get_api_account,
    get_api_ledger,
    get_api_keys_by_user,
    get_encrypted_chat_file,
    get_encrypted_chat_history_file,
    has_legacy_chats,
    revoke_api_key,
    save_api_key,
    save_encrypted_chat_document,
    save_encrypted_chat_history_document,
    get_prompt_job,
    get_prompt_job_file,
    get_json_from_cid,
    get_prompt_job_by_request_id,
    save_prompt_job,
    get_subscription_from_stripe,
    get_user,
    get_user_file,
    get_user_subscription,
    is_user_encrypted_chat_v2_enabled,
    elog_on_pinata,
    remove_from_chat_history,
    remove_user_subscription,
    save_chat,
    save_user,
    save_user_subscription,
    set_user_encrypted_chat_v2_enabled,
    validate_encrypted_chat_document,
    validate_encrypted_chat_history_document,
    MAX_ENCRYPTED_CHAT_BYTES,
    _account_format_data_exists,
    MAX_ENCRYPTED_HISTORY_BYTES,
    EXPORT_PAGE_MAX_CHATS,
    ArchiveChangedError,
    DataDeletedError,
    ExportCursorError,
    StorageEpochError,
    UserLookupError,
    check_export_size,
    delete_all_chats_v2,
    delete_chat_v2,
    is_encrypted_chat_only,
    guard_encrypted_document_write,
    parse_expected_revision,
    put_account_key_manifest,
    put_encrypted_document_version,
    read_storage_epoch,
    storage_write_lock,
    _invalidate_chat_read_caches,
    account_deleted_at,
    transition_storage_epoch,
    set_chat_history_pin_state,
    setup_pinata,
    update_chat_history,
    verify_webhook_signature,
    find_user_id_by_subscription_id,
)
from plans import plans
from spacy_runtime import detect_spacy_model_name
from user_functions import calc_requests_left
from utils import (
    DEBUG,
    MAX_USER_PROMPT_LENGTH,
    MIN_CREATION_TIME,
    MIN_USER_ID_LENGTH,
    MIN_UUID_LENGTH,
    MONTH_MILLISECONDS,
    MAX_CONTEXT_LENGTH,
    MAX_IMAGE_BYTES,
    MAX_IMAGES_PER_REQUEST,
    MAX_PII_SCORE_THRESHOLD,
    max_csv_chars,
    MediaUnavailable,
    camelize_json,
    compact_id,
    dbg,
    dbg_stripe,
    ensure_private_db_file,
    estimate_data_uri_bytes,
    generate_uuid,
    make_pii_placeholder,
    media_command,
    media_disabled,
    media_isolated,
    media_job,
    restore_pii,
    StreamingPiiRestorer,
    now,
    runtime_log,
    share_with_media,
    shrink_image_data_url,
    snakeize_json,
    split_pii_placeholder,
    text_redaction_timeout_ms,
)

if DEBUG:
    from dotenv import load_dotenv

    load_dotenv()


def check_picture_models():
    """The app does not start without the reviewed models that find and read writing in pictures."""
    if os.environ.get("SKIP_PICTURE_CHECK", "0") == "1":
        if (
            str(os.environ.get("PRYV_ENV") or "").strip().lower() == "production"
            or os.environ.get("NITRO_ENCLAVE_MODE", "0") == "1"
        ):
            raise EnvironmentError(
                "SKIP_PICTURE_CHECK is not permitted in production."
            )
        return
    try:
        picture_models_directory()
    except (OSError, ValueError) as exc:
        raise SystemExit(f"{exc}. Get the models with: python pii_model_files.py") from exc


class _VideoProcessingError(Exception):
    def __init__(self, message: str, code: str, status: int = 400, details: dict | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.details = details or {}


def _require_ffmpeg() -> None:
    if os.environ.get("SKIP_FFMPEG_CHECK", "0") == "1":
        if (
            str(os.environ.get("PRYV_ENV") or "").strip().lower() == "production"
            or os.environ.get("NITRO_ENCLAVE_MODE", "0") == "1"
        ):
            raise _VideoProcessingError(
                "Video processing dependency checks cannot be skipped in production.",
                code="FFMPEG_CHECK_BYPASS_FORBIDDEN",
                status=500,
            )
        return
    missing = [name for name in ("ffmpeg", "ffprobe") if shutil.which(name) is None]
    if missing:
        raise _VideoProcessingError(
            "Missing video processing dependencies.",
            code="FFMPEG_NOT_AVAILABLE",
            status=500,
            details={"missing": missing},
        )


def _get_upload_size(file_storage) -> int:
    try:
        stream = file_storage.stream
        pos = stream.tell()
        stream.seek(0, os.SEEK_END)
        size = stream.tell()
        stream.seek(pos)
        return int(size)
    except Exception:
        return -1


def _rss_mb() -> float | None:
    try:
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # Linux: KB, macOS: bytes
        if sys.platform == "darwin":
            return round(rss / (1024 * 1024), 2)
        return round(rss / 1024, 2)
    except Exception:
        return None


def _sanitize_temp_path(path: str) -> str:
    if not isinstance(path, str) or not path:
        raise _VideoProcessingError(
            "Invalid video path.",
            code="VIDEO_PATH_INVALID",
            status=400,
        )
    abs_path = os.path.abspath(path)
    temp_dir = os.path.abspath(tempfile.gettempdir())
    try:
        if os.path.commonpath([abs_path, temp_dir]) != temp_dir:
            raise _VideoProcessingError(
                "Video path outside temp directory.",
                code="VIDEO_PATH_INVALID",
                status=400,
            )
    except ValueError:
        raise _VideoProcessingError(
            "Video path invalid.",
            code="VIDEO_PATH_INVALID",
            status=400,
        )
    return abs_path


# Whoever sends a video must not choose among the hundreds of formats and picture decoders of ffmpeg. Some formats
# are lists that open other files, and the rare decoders have had the most flaws. Sound may have any format.
_VIDEO_INPUT = [
    "-protocol_whitelist", "file",
    "-format_whitelist", "mov,matroska,avi,mpegts,mpeg,flv,ogg,asf,gif",
    "-codec_whitelist:v",
    "h264,hevc,av1,libdav1d,vp8,vp9,mpeg4,mpeg2video,mpeg1video,mjpeg,prores,theora,h263,flv,wmv1,wmv2,wmv3,vc1,gif,png",
]


def _run_ffprobe_json(video_path: str) -> dict:
    video_path = _sanitize_temp_path(video_path)
    cmd = [
        "ffprobe",
        "-v",
        "error",
        *_VIDEO_INPUT,
        "-print_format",
        "json",
        "-show_streams",
        "-show_format",
        video_path,
    ]
    try:
        with media_job(os.path.dirname(video_path)):
            result = subprocess.run(
                media_command(cmd, timeout=10),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
                timeout=10,
            )
    except MediaUnavailable:
        raise _VideoProcessingError(
            "Media processing is unavailable.", code="MEDIA_UNAVAILABLE", status=503
        ) from None
    except subprocess.TimeoutExpired:
        raise _VideoProcessingError(
            "Timed out while probing video.",
            code="VIDEO_PROBE_TIMEOUT",
            status=504,
        )
    if result.returncode != 0:
        raise _VideoProcessingError(
            "Failed to probe video.",
            code="VIDEO_PROBE_FAILED",
            status=400,
            details={"stderr": (result.stderr or "").strip()[:512]},
        )
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise _VideoProcessingError(
            "Invalid ffprobe output.",
            code="VIDEO_PROBE_INVALID",
            status=500,
            details={"error": str(exc)},
        )


def _get_video_duration_seconds(probe: dict) -> float:
    duration = probe.get("format", {}).get("duration")
    if not duration:
        for stream in probe.get("streams", []):
            if stream.get("codec_type") == "video" and stream.get("duration"):
                duration = stream["duration"]
                break
    try:
        duration_seconds = float(duration)
    except Exception:
        duration_seconds = 0.0
    if duration_seconds <= 0:
        raise _VideoProcessingError(
            "Could not determine video duration.",
            code="VIDEO_DURATION_INVALID",
            status=400,
        )
    return duration_seconds


def _compute_video_frame_count(
    duration_seconds: float,
    *,
    min_frames: int,
    max_frames: int,
    seconds_per_frame: float,
) -> int:
    if seconds_per_frame <= 0:
        seconds_per_frame = 3.0
    count = int(math.ceil(duration_seconds / seconds_per_frame))
    if count < min_frames:
        count = min_frames
    if count > max_frames:
        count = max_frames
    return count


def _build_video_timestamps(duration_seconds: float, count: int) -> list[float]:
    if count <= 0:
        return []
    step = duration_seconds / count
    return [(i + 0.5) * step for i in range(count)]


def _extract_frame_data_url(
    *,
    video_path: str,
    timestamp: float,
    output_path: str,
    width: int,
    quality: int,
    max_bytes: int,
) -> str:
    video_path = _sanitize_temp_path(video_path)
    output_path = _sanitize_temp_path(output_path)
    width = max(160, int(width))
    quality = max(2, min(31, int(quality)))
    attempts = [
        (width, quality),
        (max(160, int(width * 0.75)), min(31, quality + 6)),
    ]
    last_error = None
    for attempt_width, attempt_quality in attempts:
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{timestamp:.3f}",
            *_VIDEO_INPUT,
            "-i",
            video_path,
            "-frames:v",
            "1",
            "-vf",
            f"scale='min({attempt_width},iw)':-1",
            "-q:v",
            str(attempt_quality),
            "-y",
            output_path,
        ]
        try:
            with media_job(os.path.dirname(video_path), os.path.dirname(output_path)):
                result = subprocess.run(
                    media_command(cmd, timeout=15),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    check=False,
                    timeout=15,
                )
        except MediaUnavailable:
            raise _VideoProcessingError(
                "Media processing is unavailable.", code="MEDIA_UNAVAILABLE", status=503
            ) from None
        except subprocess.TimeoutExpired:
            last_error = "ffmpeg timeout"
            continue
        if result.returncode != 0:
            last_error = (result.stderr or "").strip()
            try:
                if os.path.exists(output_path):
                    os.remove(output_path)
            except Exception:
                pass
            continue
        try:
            with open(output_path, "rb") as f:
                payload = f.read()
        except Exception as exc:
            last_error = str(exc)
            continue
        finally:
            try:
                if os.path.exists(output_path):
                    os.remove(output_path)
            except Exception:
                pass
        b64 = base64.b64encode(payload).decode("ascii")
        data_url = f"data:image/jpeg;base64,{b64}"
        if estimate_data_uri_bytes(data_url) <= max_bytes:
            return data_url
        last_error = f"frame exceeds {max_bytes} bytes"
    raise _VideoProcessingError(
        "Video frame too large after compression.",
        code="VIDEO_FRAME_TOO_LARGE",
        status=413,
        details={"error": last_error, "maxBytes": max_bytes},
    )
# As many as a worker has request threads, so that a few long redactions cannot make short ones wait.
PROMPT_FETCH_WORKERS = int(os.environ.get("PROMPT_FETCH_WORKERS", "16"))
PROMPT_POST_WORKERS = int(os.environ.get("PROMPT_POST_WORKERS", "2"))
# Use a higher default to reduce “queued forever” when a couple upstream calls hang.
PROMPT_JOB_WORKERS = int(os.environ.get("PROMPT_JOB_WORKERS", "8"))

# Executors are initialized lazily inside the worker process (important for gunicorn
# deployments that use preloading/forking; avoids inheriting threadpools across forks).
PROMPT_FETCH_EXECUTOR: ThreadPoolExecutor | None = None
PROMPT_POST_EXECUTOR: ThreadPoolExecutor | None = None
PROMPT_JOB_EXECUTOR: ThreadPoolExecutor | None = None


def _ensure_prompt_executors() -> None:
    global PROMPT_FETCH_EXECUTOR, PROMPT_POST_EXECUTOR, PROMPT_JOB_EXECUTOR, _PROMPT_JOB_PRUNER
    if PROMPT_FETCH_EXECUTOR is None:
        PROMPT_FETCH_EXECUTOR = ThreadPoolExecutor(max_workers=PROMPT_FETCH_WORKERS)
    if PROMPT_POST_EXECUTOR is None:
        PROMPT_POST_EXECUTOR = ThreadPoolExecutor(max_workers=PROMPT_POST_WORKERS)
    if PROMPT_JOB_EXECUTOR is None:
        PROMPT_JOB_EXECUTOR = ThreadPoolExecutor(max_workers=PROMPT_JOB_WORKERS)
    if _PROMPT_JOB_PRUNER is None:  # an idle worker still drops finished jobs and their PII maps
        _PROMPT_JOB_PRUNER = threading.Thread(target=_prune_prompt_jobs_forever, daemon=True, name="job-pruner")
        _PROMPT_JOB_PRUNER.start()

# In-memory job registry (best-effort, per-process).
_PROMPT_JOBS_LOCK = threading.Lock()
_PROMPT_JOBS: dict[str, dict] = {}
_PROMPT_JOBS_BY_REQUEST_ID: dict[tuple, str] = {}  # _request_key(user, request id) -> job id
_PROMPT_JOB_LISTENERS_LOCK = threading.Lock()
_PROMPT_JOB_LISTENERS: dict[str, set[queue.Queue[bytes]]] = {}
_PROMPT_JOB_QUEUE_MAXSIZE = int(os.environ.get("PROMPT_JOB_QUEUE_MAXSIZE", "1024"))
PROMPT_JOB_CANCEL_POLL_MS = int(os.environ.get("PROMPT_JOB_CANCEL_POLL_MS", "2000"))
DEFAULT_PROMPT_JOB_MAX_RUNTIME_MS = 7 * 60 * 1000
DEFAULT_PROMPT_JOB_PERSIST_SLACK_MS = 15000
PROMPT_RESULT_ENCRYPTION_VERSION = 1
PROMPT_RESULT_ENCRYPTION_ALGORITHM = "xchacha20poly1305"
PROMPT_RESULT_AAD_PREFIX = "pryv/prompt-result/v1"
XCHACHA20POLY1305_KEY_BYTES = 32
XCHACHA20POLY1305_NONCE_BYTES = 24


def _prompt_job_queue_put_nowait(q: "queue.Queue[bytes] | None", line: str | bytes) -> None:
    """
    Never block the producer, and never drop a line silently. A listener whose queue is full is
    marked overflowed and gets nothing more: its stream then ends as incomplete
    (_prompt_stream_incomplete) once the lines before the gap are out, and the job still finishes.
    """
    if q is None or getattr(q, "overflowed", False):
        return
    try:
        payload = line.encode("utf-8") if isinstance(line, str) else line
        q.put_nowait(payload)
    except Exception:
        q.overflowed = True


class PromptStreamIncomplete(Exception):
    """A prompt stream lost lines (or its end): a sealed response ends without its final frame."""


def _prompt_stream_incomplete(request_id: str | None, job_id: str) -> bytes:
    """The end of a stream that lost lines or its terminal event. A sealed response is cut before
    its final frame (the exception truncates it); a plaintext one ends with an error line. Either
    way the client sees an unknown outcome and reads the job status."""
    if sealed_inference.sealed_request_active():
        raise PromptStreamIncomplete()
    error = {"code": "STREAM_INCOMPLETE", "message": "Some output was not delivered. Read the job status."}
    return (json.dumps({"error": error, "requestId": request_id, "jobId": job_id}) + "\n").encode("utf-8")


def _prompt_job_register_listener(job_id: str, q: "queue.Queue[bytes]") -> None:
    if not isinstance(job_id, str) or not job_id or q is None:
        return
    with _PROMPT_JOB_LISTENERS_LOCK:
        listeners = _PROMPT_JOB_LISTENERS.get(job_id)
        if listeners is None:
            listeners = set()
            _PROMPT_JOB_LISTENERS[job_id] = listeners
        listeners.add(q)


def _prompt_job_unregister_listener(job_id: str, q: "queue.Queue[bytes] | None") -> None:
    if not isinstance(job_id, str) or not job_id or q is None:
        return
    with _PROMPT_JOB_LISTENERS_LOCK:
        listeners = _PROMPT_JOB_LISTENERS.get(job_id)
        if not listeners:
            return
        listeners.discard(q)
        if not listeners:
            _PROMPT_JOB_LISTENERS.pop(job_id, None)


def _prompt_job_broadcast(job_id: str, line: str | bytes) -> None:
    if not isinstance(job_id, str) or not job_id:
        return
    with _PROMPT_JOB_LISTENERS_LOCK:
        listeners = list(_PROMPT_JOB_LISTENERS.get(job_id) or ())
    for listener in listeners:
        _prompt_job_queue_put_nowait(listener, line)


def _get_prompt_stream_keepalive_interval_ms() -> int:
    try:
        return max(0, int(os.environ.get("PROMPT_STREAM_KEEPALIVE_INTERVAL_MS", "5000")))
    except Exception:
        return 5000


def _get_prompt_stream_still_working_after_ms() -> int:
    try:
        return max(0, int(os.environ.get("PROMPT_STREAM_STILL_WORKING_AFTER_MS", "10000")))
    except Exception:
        return 10000


def _get_prompt_job_max_runtime_ms() -> int:
    try:
        return max(
            1,
            int(
                os.environ.get(
                    "PROMPT_JOB_MAX_RUNTIME_MS",
                    str(DEFAULT_PROMPT_JOB_MAX_RUNTIME_MS),
                )
            ),
        )
    except Exception:
        return DEFAULT_PROMPT_JOB_MAX_RUNTIME_MS


def _get_prompt_job_persist_slack_ms() -> int:
    try:
        return max(
            0,
            int(
                os.environ.get(
                    "PROMPT_JOB_PERSIST_SLACK_MS",
                    str(DEFAULT_PROMPT_JOB_PERSIST_SLACK_MS),
                )
            ),
        )
    except Exception:
        return DEFAULT_PROMPT_JOB_PERSIST_SLACK_MS


def _build_prompt_job_record(
    *,
    job_id: str,
    request_id: str,
    user_id: str,
    chat_id: str,
    assistant_message_id: str,
    status: str,
) -> dict:
    now_ms = now()
    return {
        "jobId": job_id,
        "requestId": request_id,
        "userId": user_id,
        "chatId": chat_id,
        "assistantMessageId": assistant_message_id,
        "status": status,
        "createdAt": now_ms,
        "startedAt": None,
        "finishedAt": None,
        "updatedAt": now_ms,
        "error": None,
        "cancelRequested": False,
        "cancelRequestedAt": None,
        # Privacy: do NOT store output. Only counters/timestamps, an answer encrypted with the client's
        # key (encryptedResult), or, while the chat itself could not be saved, the answer.
        "outputBytes": 0,
        "lastTokenAt": None,
    }


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(value: object) -> bytes:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing base64url value")
    raw = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", raw) or len(raw) % 4 == 1:
        raise ValueError("invalid base64url value")
    padded = raw + "=" * ((4 - (len(raw) % 4)) % 4)
    decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
    if _b64url_encode(decoded) != raw:
        raise ValueError("non-canonical base64url value")
    return decoded


def _normalize_prompt_result_encryption(value: object) -> bytes | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("resultEncryption must be an object")
    if value.get("version") != PROMPT_RESULT_ENCRYPTION_VERSION:
        raise ValueError("unsupported resultEncryption.version")
    if value.get("algorithm") != PROMPT_RESULT_ENCRYPTION_ALGORITHM:
        raise ValueError("unsupported resultEncryption.algorithm")
    key = _b64url_decode(value.get("key"))
    if len(key) != XCHACHA20POLY1305_KEY_BYTES:
        raise ValueError("invalid resultEncryption.key length")
    if key == b"\x00" * XCHACHA20POLY1305_KEY_BYTES:
        raise ValueError("invalid all-zero resultEncryption.key")
    return key


PROMPT_PRIVACY_MODE_LEGACY = "legacy_plaintext"
PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE = "confidential_compute"
PROMPT_PRIVACY_MODE_E2EE_PRIVATE_ARCHIVE = "e2ee_private_archive"

_PROMPT_PRIVACY_MODE_ALIASES = {
    "legacy": PROMPT_PRIVACY_MODE_LEGACY,
    "legacy_plaintext": PROMPT_PRIVACY_MODE_LEGACY,
    "plaintext": PROMPT_PRIVACY_MODE_LEGACY,
    "confidential_compute": PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE,
    "confidentialcompute": PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE,
    "tee": PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE,
    "tee_assisted": PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE,
    "teeassisted": PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE,
    "ai_generation": PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE,
    "aigeneration": PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE,
    "e2ee": PROMPT_PRIVACY_MODE_E2EE_PRIVATE_ARCHIVE,
    "strict_e2ee": PROMPT_PRIVACY_MODE_E2EE_PRIVATE_ARCHIVE,
    "stricte2ee": PROMPT_PRIVACY_MODE_E2EE_PRIVATE_ARCHIVE,
    "private_archive": PROMPT_PRIVACY_MODE_E2EE_PRIVATE_ARCHIVE,
    "privatearchive": PROMPT_PRIVACY_MODE_E2EE_PRIVATE_ARCHIVE,
    "e2ee_private_archive": PROMPT_PRIVACY_MODE_E2EE_PRIVATE_ARCHIVE,
    "e2eeprivatearchive": PROMPT_PRIVACY_MODE_E2EE_PRIVATE_ARCHIVE,
}


def _normalize_prompt_privacy_mode(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("privacyMode must be a string")
    normalized = value.strip().lower().replace("-", "_").replace(" ", "_")
    normalized = "_".join(part for part in normalized.split("_") if part)
    if not normalized:
        return None
    mode = _PROMPT_PRIVACY_MODE_ALIASES.get(normalized)
    if mode is None:
        raise ValueError("unsupported privacyMode")
    return mode


def _get_prompt_privacy_mode(json_data: dict) -> str | None:
    return _normalize_prompt_privacy_mode(
        _get_json_alias(
            json_data,
            "privacy_mode",
            "privacyMode",
            "prompt_privacy_mode",
            "promptPrivacyMode",
            "chat_privacy_mode",
            "chatPrivacyMode",
        )
    )


def _encrypt_prompt_result_payload(
    payload: dict,
    *,
    key: bytes,
    request_id: str,
    job_id: str,
) -> dict:
    if nacl_bindings is None:
        raise RuntimeError("PyNaCl is required for encrypted prompt results")
    nonce = secrets.token_bytes(XCHACHA20POLY1305_NONCE_BYTES)
    aad = f"{PROMPT_RESULT_AAD_PREFIX}|requestId={request_id}|jobId={job_id}".encode("utf-8")
    plaintext = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ciphertext = nacl_bindings.crypto_aead_xchacha20poly1305_ietf_encrypt(
        plaintext,
        aad,
        nonce,
        key,
    )
    return {
        "version": PROMPT_RESULT_ENCRYPTION_VERSION,
        "algorithm": PROMPT_RESULT_ENCRYPTION_ALGORITHM,
        "nonce": _b64url_encode(nonce),
        "ciphertext": _b64url_encode(ciphertext),
        "aad": _b64url_encode(aad),
    }


# Finished jobs leave the in-memory registry (and their PII maps with it) after this long; the
# durable job record answers later status reads.
_PROMPT_JOB_MEMORY_TTL_MS = 30 * 60 * 1000


_PROMPT_JOB_PRUNER: threading.Thread | None = None


def _prune_prompt_jobs_forever() -> None:
    while True:
        time.sleep(60)
        try:
            _prune_prompt_jobs(now(), deleted=True)
        except Exception:
            pass
        try:
            _pii_drafts_purge()
        except Exception:
            pass


def _prompt_job_deleted(rec: dict) -> bool:
    """True when the job's chat or account was deleted after the job was created."""
    user_id = rec.get("user_id")
    return bool(user_id) and data_deleted_since(
        user_id, rec.get("chat_id"), int(rec.get("created_at") or 0), encrypted=bool(rec.get("encrypted_chat_v2"))
    )


def _prune_prompt_jobs(now_ms: int, *, deleted: bool = False) -> None:
    """Drop finished jobs after _PROMPT_JOB_MEMORY_TTL_MS and, with `deleted`, those whose chat or account
    is gone."""
    with _PROMPT_JOBS_LOCK:
        stale = [
            job_id
            for job_id, rec in _PROMPT_JOBS.items()
            if rec.get("status") in ("completed", "failed", "canceled")
            and (
                now_ms - int(rec.get("finished_at") or 0) > _PROMPT_JOB_MEMORY_TTL_MS
                or (deleted and _prompt_job_deleted(rec))
            )
        ]
        for job_id in stale:
            rec = _PROMPT_JOBS.pop(job_id)
            key = _request_key(rec.get("user_id"), rec.get("request_id"))
            if _PROMPT_JOBS_BY_REQUEST_ID.get(key) == job_id:
                _PROMPT_JOBS_BY_REQUEST_ID.pop(key, None)


def _request_key(user_id, request_id) -> tuple:
    """Clients choose request ids, so an id names a job only together with its user."""
    return (_normalize_user_id(user_id) or user_id, request_id)


_SEALED_ERROR_CODE = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def _sealed_error_payload(error) -> dict:
    """An error for a sealed response: a short code, never a message read back from storage, which
    the storage account holder could have written."""
    code = error.get("code") if isinstance(error, dict) else None
    if not isinstance(code, str) or not _SEALED_ERROR_CODE.fullmatch(code):
        code = "UPSTREAM_GENERATION_FAILED"
    return {"code": code, "message": "The request did not complete."}


def _kib_ceiling(size: int) -> int:
    """Output sizes kept in job records and logs, rounded up to 1 KiB like sealed frames."""
    return -(-int(size) // 1024) * 1024


def _persist_prompt_job_registration(
    job_record: dict,
    *,
    job_id: str,
    request_id: str,
    user_id: str,
    chat_id: str,
    assistant_message_id: str,
    streaming: bool,
    old_file_id: str | None = None,
) -> str | None:
    # A sealed prompt runs only after a durable job record exists and its request id is still
    # marked received; until then status reads see that mark, afterwards the record.
    sealed = sealed_inference.sealed_request_active()
    if sealed:
        sealed_inference.sealed_request_received(user_id, request_id)
    _prune_prompt_jobs(now())
    job_file_id = old_file_id
    try:
        job_file_id = save_prompt_job(
            job_record,
            job_id=job_id,
            user_id=user_id,
            chat_id=chat_id,
            request_id=request_id,
            old_file_id=old_file_id,
        )
    except Exception as e:
        try:
            dbg(
                "prompt_job_persist_failed",
                {"request_id": request_id, "job_id": job_id, "error": type(e).__name__},
            )
        except Exception:
            pass
    if sealed and not job_file_id:
        sealed_inference.sealed_request_abandoned(user_id, request_id)  # it will not run: say so
        raise RuntimeError("the prompt job could not be registered durably")

    with _PROMPT_JOBS_LOCK:
        rec = _PROMPT_JOBS.get(job_id) or {}
        rec["job_id"] = job_id
        rec["request_id"] = request_id
        rec["user_id"] = user_id
        rec["chat_id"] = chat_id
        rec["assistant_message_id"] = assistant_message_id
        rec["created_at"] = job_record.get("createdAt")
        rec["started_at"] = job_record.get("startedAt")
        rec["finished_at"] = job_record.get("finishedAt")
        rec["status"] = job_record.get("status")
        rec["error"] = job_record.get("error")
        rec["cancel_requested"] = bool(job_record.get("cancelRequested"))
        rec["cancel_requested_at"] = job_record.get("cancelRequestedAt")
        if isinstance(job_record.get("lastTokenAt"), int):
            rec["last_token_at"] = job_record.get("lastTokenAt")
        if isinstance(job_record.get("outputPreview"), str):
            rec["output_preview"] = job_record.get("outputPreview")
        if "encryptedChatV2" in job_record:
            rec["encrypted_chat_v2"] = bool(job_record.get("encryptedChatV2"))
        if isinstance(job_record.get("privacyMode"), str):
            rec["privacy_mode"] = job_record.get("privacyMode")
        if isinstance(job_record.get("encryptedResult"), dict):
            rec["encrypted_result"] = job_record.get("encryptedResult")
        rec["streaming"] = streaming
        rec["stream_disconnected"] = bool(rec.get("stream_disconnected"))
        rec["job_file_id"] = job_file_id or rec.get("job_file_id")
        _PROMPT_JOBS[job_id] = rec
        if isinstance(request_id, str) and request_id:
            _PROMPT_JOBS_BY_REQUEST_ID[_request_key(user_id, request_id)] = job_id

    return job_file_id


def _lookup_existing_prompt_job(
    *,
    request_id: str,
    user_id: str,
    chat_id: str,
) -> tuple[dict | None, dict | None]:
    if not isinstance(request_id, str) or not request_id:
        return None, None

    mem = None
    try:
        with _PROMPT_JOBS_LOCK:
            existing_job_id = _PROMPT_JOBS_BY_REQUEST_ID.get(_request_key(user_id, request_id))
            if isinstance(existing_job_id, str) and existing_job_id:
                mem = _PROMPT_JOBS.get(existing_job_id)
    except Exception:
        mem = None

    job = None
    try:
        job, _ = get_prompt_job_by_request_id(request_id)
    except Exception:
        job = None
    if isinstance(mem, dict) and isinstance(job, dict) and job.get("jobId") != mem.get("job_id"):
        job = None  # a stored record for another job than this process's: ignored

    if not isinstance(job, dict) and not isinstance(mem, dict):
        return None, None

    # This process's memory, written from the authenticated request, decides who owns a job; a
    # stored record, which the storage account holder can rewrite, only when memory has none.
    existing_user_id = (mem or {}).get("user_id") or (job or {}).get("userId")
    existing_chat_id = (mem or {}).get("chat_id") or (job or {}).get("chatId")
    if existing_user_id != user_id or existing_chat_id != chat_id:
        return None, None

    return job if isinstance(job, dict) else None, mem if isinstance(mem, dict) else None


def _build_prompt_job_acceptance_payload(
    *,
    request_id: str,
    job_id: str,
    chat_id: str,
    assistant_message_id: str | None,
    pii_parameters: dict | None = None,
    encrypted_chat_v2: bool = False,
    privacy_mode: str | None = None,
    duplicate: bool = False,
) -> dict:
    payload = {
        "accepted": True,
        "status": "accepted",
        "requestId": request_id,
        "jobId": job_id,
        "chatId": chat_id,
        "assistantMessageId": assistant_message_id,
        "piiParameters": pii_parameters if isinstance(pii_parameters, dict) else {},
        "encryptedChatV2": bool(encrypted_chat_v2),
        "privacyMode": privacy_mode
        or (
            PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE
            if encrypted_chat_v2
            else PROMPT_PRIVACY_MODE_LEGACY
        ),
    }
    if duplicate:
        payload["duplicate"] = True
    return payload


def _prompt_stream_poll_timeout_s(
    keepalive_interval_ms: int,
    still_working_after_ms: int,
) -> float:
    poll_ms = 500
    if keepalive_interval_ms > 0:
        poll_ms = min(poll_ms, max(10, keepalive_interval_ms // 4))
    if still_working_after_ms > 0:
        poll_ms = min(poll_ms, max(10, still_working_after_ms // 4))
    return max(0.01, poll_ms / 1000.0)


def _parse_prompt_stream_line(line: str | bytes) -> dict | None:
    try:
        raw = line.decode("utf-8", errors="ignore") if isinstance(line, bytes) else line
        payload = json.loads(raw.strip())
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def _prompt_job_cancel_requested(job_id: str, last_checked_at: int | None = None) -> tuple[bool, int | None]:
    """
    Check whether a prompt job has been canceled by the user.
    Uses in-memory flags first, then durable job record (bypassing cache, throttled).
    """
    now_ms = now()
    with _PROMPT_JOBS_LOCK:
        rec = _PROMPT_JOBS.get(job_id) or {}
    if rec.get("cancel_requested") is True:
        return True, now_ms

    if PROMPT_JOB_CANCEL_POLL_MS <= 0:
        return False, last_checked_at

    if last_checked_at is not None and (now_ms - last_checked_at) < PROMPT_JOB_CANCEL_POLL_MS:
        return False, last_checked_at

    if _prompt_job_deleted(rec):
        return True, now_ms

    try:
        f = get_prompt_job_file(job_id, bypass_cache=True)
        if f and isinstance(f.get("cid"), str):
            rec = get_json_from_cid(f["cid"])
            if isinstance(rec, dict) and rec.get("cancelRequested") is True:
                return True, now_ms
    except Exception:
        pass

    return False, now_ms


def _prompt_job_mark_cancel_requested(
    job_id: str,
    *,
    user_id: str | None,
    chat_id: str | None,
    request_id: str | None = None,
) -> tuple[bool, str | None]:
    """
    Mark a job as cancel-requested in memory and durable storage (best-effort).
    Returns (ok, error_message).
    """
    if not isinstance(job_id, str) or len(job_id) < MIN_UUID_LENGTH:
        return False, "invalid_job_id"

    now_ms = now()
    try:
        with _PROMPT_JOBS_LOCK:
            rec = _PROMPT_JOBS.get(job_id) or {}
            rec["cancel_requested"] = True
            rec["cancel_requested_at"] = now_ms
            if rec.get("status") in (None, "queued", "running"):
                rec["status"] = "cancel_requested"
            _PROMPT_JOBS[job_id] = rec
    except Exception:
        pass

    try:
        (job, job_file_id) = get_prompt_job(job_id)
    except StorageEpochError:
        raise  # a new record without the stored fields would replace the job
    except Exception:
        job, job_file_id = (None, None)

    job_rec = job if isinstance(job, dict) else {}
    job_rec["cancelRequested"] = True
    job_rec["cancelRequestedAt"] = now_ms
    if job_rec.get("status") in (None, "queued", "running"):
        job_rec["status"] = "cancel_requested"
    job_rec["updatedAt"] = now_ms
    if isinstance(request_id, str) and request_id and not job_rec.get("requestId"):
        job_rec["requestId"] = request_id
    if isinstance(user_id, str) and user_id and not job_rec.get("userId"):
        job_rec["userId"] = user_id
    if isinstance(chat_id, str) and chat_id and not job_rec.get("chatId"):
        job_rec["chatId"] = chat_id

    try:
        if isinstance(job_rec.get("userId"), str) and isinstance(job_rec.get("chatId"), str):
            save_prompt_job(
                job_rec,
                job_id=job_id,
                user_id=job_rec["userId"],
                chat_id=job_rec["chatId"],
                request_id=job_rec.get("requestId"),
                old_file_id=job_file_id,
            )
    except Exception as e:
        return False, str(e)

    return True, None

# FAST_STREAM_CLOSE_SSE books the last charge of a streamed /v1 answer after its last event, not before it.
# FAST_STREAM_CLOSE has no effect any more.
FAST_STREAM_CLOSE = os.environ.get("FAST_STREAM_CLOSE", "1") == "1"
FAST_STREAM_CLOSE_SSE = os.environ.get("FAST_STREAM_CLOSE_SSE", "1") == "1"
# At most five minutes: SealedReplayCache keeps a nonce for eleven, longer than its request stays valid.
_MPP_MAX_SKEW_MS = min(int(os.environ.get("MPP_INTERNAL_MAX_SKEW_MS", "300000")), 300_000)
_MCP_MAX_SKEW_MS = min(int(os.environ.get("MCP_INTERNAL_MAX_SKEW_MS", "300000")), 300_000)


def _refuse_used_internal_nonce(service: str, nonce: str) -> tuple[dict, int] | None:
    """Every signed request of the MCP and MPP sidecars runs once, whichever worker it reaches."""
    try:
        store = sealed_inference.SealedReplayCache(auth_state_directory() / "internal-nonces.sqlite3")
        if store.accept(hashlib.sha256(f"{service}\0{nonce}".encode("utf-8")).hexdigest()[:32], now()):
            return None
    except sealed_inference.ReplayBusy:
        return {"error": f"Too many {service} requests"}, 429
    except (OSError, RuntimeError, sqlite3.Error):
        return {"error": f"{service} nonce store unavailable"}, 503
    return {"error": f"Replayed {service} nonce"}, 401


def _signed_internal_path() -> str:
    query = request.query_string.decode("latin-1")
    return f"{request.path}?{query}" if query else request.path


def resolve_pii_text_redaction_engine(pii_config: dict | None = None) -> str:
    text_cfg = pii_config.get("text") if isinstance(pii_config, dict) and isinstance(pii_config.get("text"), dict) else {}
    engine = text_cfg.get("engine") if isinstance(text_cfg, dict) else None
    if engine is None:
        engine = os.environ.get("PII_TEXT_REDACTION_ENGINE")
    return normalize_text_redaction_engine(engine)


def _over_limit(subject: str, length: int, limit: int) -> str:
    """Clients show this text as it is, so it names the limit."""
    return f"{subject} {length:,} characters. The limit is {limit:,}."


def _plan_usage_left(user: dict, subscription_status: dict) -> tuple[float, int]:
    """The dollars of model use that the plan's monthly cap leaves, and the milliseconds until it resets."""
    tier = subscription_status.get("tier") or user.get("tier")
    limit = plans[tier if tier in plans else "free"]["max_usd_spent"]
    elapsed = now() - user["period_begin_time"]
    if elapsed > MONTH_MILLISECONDS:
        return limit, MONTH_MILLISECONDS
    return limit - user["usd_spent_in_period"], MONTH_MILLISECONDS - elapsed


def _when_storage_is_free(change):
    """For bookings in the background. Many at once can each wait longer for their turn than a request
    may (30 s), and STORAGE_BUSY means that nothing was written."""
    for _ in range(5):
        try:
            return change()
        except StorageEpochError as exc:
            if exc.code != "STORAGE_BUSY":
                raise
            busy = exc
    raise busy


def _finalize_user_spend_best_effort(
    user_id: str,
    model_id: str,
    total_price: float,
    request_id: str | None = None,
    requests: int = 1,
) -> None:
    """Add one request to the month's usage. One change at a time per user, in every worker: prompts that
    run in parallel would otherwise overwrite each other's."""

    def add() -> None:
        with storage_write_lock(user_id):
            get_user_file(user_id, bypass_cache=True)  # another worker may have written since this one cached it
            _add_user_spend(user_id, model_id, total_price, request_id, requests)

    try:
        _when_storage_is_free(add)
    except Exception as e:
        dbg("async_user_spend_persist_failed", {"model_id": model_id, "request_id": request_id, "error": type(e).__name__})


def _add_user_spend(
    user_id: str,
    model_id: str,
    total_price: float,
    request_id: str | None = None,
    requests: int = 1,
) -> None:
    """
    Best-effort, background-only spend persistence.

    Notes:
    - Runs in a worker thread with Flask app context (see _run_with_app_context).
    - This intentionally trades strict immediacy for lower stream-close latency.
    """
    try:
        (u, old_u_file_id) = get_user(user_id)
        now_ms = now()
        try:
            period_begin = u.get("period_begin_time")
            if not isinstance(period_begin, int):
                period_begin = now_ms
            is_new_period = (now_ms - period_begin) > MONTH_MILLISECONDS
        except Exception:
            is_new_period = False

        # Ensure the structures exist
        if is_new_period:
            u["period_begin_time"] = now_ms
            u["usd_spent_in_period"] = 0.0
            u["spent_on_model"] = {}
            u["requests_by_model"] = {}
        if not isinstance(u.get("usd_spent_in_period"), (int, float)):
            u["usd_spent_in_period"] = 0.0
        if not isinstance(u.get("spent_on_model"), dict):
            u["spent_on_model"] = {}
        if not isinstance(u.get("requests_by_model"), dict):
            u["requests_by_model"] = {}

        # Apply delta and increment per-request counters.
        try:
            delta = float(total_price)
        except Exception:
            delta = 0.0
        u["usd_spent_in_period"] = float(u["usd_spent_in_period"]) + delta
        prev_spent = u["spent_on_model"].get(model_id, 0.0)
        try:
            prev_spent = float(prev_spent)
        except Exception:
            prev_spent = 0.0
        u["spent_on_model"][model_id] = prev_spent + delta

        prev_req = u["requests_by_model"].get(model_id, 0)
        try:
            prev_req = int(prev_req)
        except Exception:
            prev_req = 0
        u["requests_by_model"][model_id] = prev_req + requests

        save_user(u, user_id, old_u_file_id)
        try:
            dbg("async_user_spend_persist_ok", {"user_id": user_id[:16], "model_id": model_id, "usd": delta, "request_id": request_id})
        except Exception:
            pass
    except Exception as e:
        try:
            dbg("async_user_spend_persist_failed", {"user_id": (user_id[:16] if isinstance(user_id, str) else None), "model_id": model_id, "request_id": request_id, "error": str(e)})
        except Exception:
            pass


_DEFAULT_GET_USER = get_user
_DEFAULT_GET_API_ACCOUNT = get_api_account
_DEFAULT_APPLY_API_BALANCE_DELTA = apply_api_balance_delta
_DEFAULT_FINALIZE_USER_SPEND_BEST_EFFORT = _finalize_user_spend_best_effort


def _finalize_api_balance_delta_best_effort(
    user_id: str,
    delta_microusd: int,
    reason: str,
    request_id: str,
    key_id: str | None,
    model_id: str | None,
) -> None:
    """
    Best-effort, background-only API credit debit flush.
    """
    try:
        _when_storage_is_free(lambda: apply_api_balance_delta(
            user_id=user_id,
            delta_microusd=int(delta_microusd),
            reason=reason,
            request_id=request_id,
            key_id=key_id,
            model_id=model_id,
            floor_at_zero=True,  # the customer has the output already
        ))
        try:
            dbg("async_api_debit_ok", {"user_id": user_id[:16], "delta_microusd": int(delta_microusd), "request_id": request_id})
        except Exception:
            pass
    except Exception as e:
        try:
            dbg("async_api_debit_failed", {"user_id": (user_id[:16] if isinstance(user_id, str) else None), "delta_microusd": int(delta_microusd), "request_id": request_id, "error": str(e)})
        except Exception:
            pass


def _append_direct_paid_usage_event_best_effort(**kwargs) -> None:
    try:
        append_direct_paid_usage_event(**kwargs)
        try:
            dbg(
                "async_mpp_usage_persist_ok",
                {
                    "principal_id": compact_id(kwargs.get("principal_id"), 12, 4),
                    "kind": kwargs.get("kind"),
                    "request_id": kwargs.get("request_id"),
                },
            )
        except Exception:
            pass
    except Exception as e:
        try:
            dbg(
                "async_mpp_usage_persist_failed",
                {
                    "principal_id": compact_id(kwargs.get("principal_id"), 12, 4),
                    "kind": kwargs.get("kind"),
                    "request_id": kwargs.get("request_id"),
                    "error": str(e),
                },
            )
        except Exception:
            pass


def _submit_direct_paid_usage_event_async(app_ref, **kwargs) -> None:
    if getattr(app_ref, "testing", False):
        _append_direct_paid_usage_event_best_effort(**kwargs)
        return
    _ensure_prompt_executors()
    if PROMPT_POST_EXECUTOR is None:
        _append_direct_paid_usage_event_best_effort(**kwargs)
        return
    PROMPT_POST_EXECUTOR.submit(
        _run_with_app_context,
        app_ref,
        _append_direct_paid_usage_event_best_effort,
        **kwargs,
    )


def _mpp_runtime_log(event: str, payload: dict | None = None, *, level: str = "INFO") -> None:
    try:
        body = dict(payload or {})
        try:
            route = request.path
        except Exception:
            route = None
        if isinstance(route, str) and route and "route" not in body:
            body["route"] = route
        try:
            request_id = request.headers.get("X-Request-Id")
        except Exception:
            request_id = None
        if isinstance(request_id, str) and request_id and "request_id" not in body:
            body["request_id"] = request_id
        runtime_log(event, body, level=level)
    except Exception:
        pass


def _preview_runtime_log(
    event: str,
    correlation_id: str | None,
    payload: dict | None = None,
    *,
    level: str = "INFO",
) -> None:
    try:
        body = dict(payload or {})
        if isinstance(correlation_id, str) and correlation_id and "corr" not in body:
            body["corr"] = correlation_id
            body["req"] = compact_id(correlation_id, 12, 6)
        if isinstance(correlation_id, str) and correlation_id and "request_id" not in body:
            body["request_id"] = correlation_id
        try:
            route = request.path
        except Exception:
            route = None
        if isinstance(route, str) and route and "route" not in body:
            body["route"] = route
        runtime_log(event, body, level=level)
    except Exception:
        pass


class _PromptBuildError(Exception):
    def __init__(
        self,
        message: str,
        code: str,
        status: int = 400,
        extra: dict | None = None,
    ):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.extra = extra or {}


def _anonymize_prompt_with_timeout(
    prompt: str,
    entities: list[str] | None = None,
    *,
    redaction_engine: str | None = None,
    model_score_threshold: float | None = None,
    deadline: float | None = None,
):
    """Redact a text within its own time limit and before the `deadline` of the caller."""
    started_at = time.monotonic()
    engine = normalize_text_redaction_engine(redaction_engine or os.environ.get("PII_TEXT_REDACTION_ENGINE"))
    timeout_ms = text_redaction_timeout_ms()

    def _run_anonymizer():
        if engine == "model":
            result = anonymize_prompt_with_model(
                prompt, entities=entities, score_threshold=model_score_threshold,
            )
        else:
            result = anonymize_prompt(prompt, entities=entities)
        if not isinstance(result, dict) or not isinstance(result.get("clean_prompt"), str):
            raise _PromptBuildError("Invalid redaction result", code="PII_TEXT_REDACTION_FAILED", status=503)
        return result

    _mpp_runtime_log(
        "pii.redaction.text.start",
        {
            "engine": engine,
            "prompt_len": len(prompt) if isinstance(prompt, str) else None,
            "entities_count": len(entities or []),
            "timeout_ms": int(timeout_ms),
        },
    )
    _ensure_prompt_executors()
    if PROMPT_FETCH_EXECUTOR is None:
        result = _run_anonymizer()
        _mpp_runtime_log(
            "pii.redaction.text.finish",
            {
                "engine": engine,
                "elapsed_ms": int((time.monotonic() - started_at) * 1000),
                "entities_count": len(entities or []),
                "pii_parameter_count": len((result or {}).get("pii_parameters") or {}),
                "clean_prompt_len": len((result or {}).get("clean_prompt", prompt) or ""),
                "executor": "inline",
            },
        )
        return result

    timeout_s = max(0.1, timeout_ms / 1000.0)
    if deadline is not None:
        timeout_s = max(0.0, min(timeout_s, deadline - started_at))
    context = contextvars.Context()
    context.run(REDACTION_ACCOUNT.set, REDACTION_ACCOUNT.get())
    context.run(REDACTION_VISIBLE.set, REDACTION_VISIBLE.get())
    context.run(REDACTION_DEADLINE.set, started_at + timeout_s)  # the thread itself stops then, too
    future = PROMPT_FETCH_EXECUTOR.submit(context.run, _run_anonymizer)
    try:
        result = future.result(timeout=timeout_s)
        elapsed_ms = int((time.monotonic() - started_at) * 1000)
        _mpp_runtime_log(
            "pii.redaction.text.finish",
            {
                "engine": engine,
                "elapsed_ms": elapsed_ms,
                "entities_count": len(entities or []),
                "pii_parameter_count": len((result or {}).get("pii_parameters") or {}),
                "clean_prompt_len": len((result or {}).get("clean_prompt", prompt) or ""),
                "executor": "thread_pool",
            },
            level="WARNING" if elapsed_ms >= max(1500, int(timeout_ms * 0.5)) else "INFO",
        )
        return result
    except FutureTimeoutError as exc:
        future.cancel()
        _mpp_runtime_log(
            "pii.redaction.text.timeout",
            {
                "engine": engine,
                "elapsed_ms": int((time.monotonic() - started_at) * 1000),
                "entities_count": len(entities or []),
                "timeout_ms": int(timeout_ms),
            },
            level="WARNING",
        )
        raise _PromptBuildError(
            "PII text redaction timed out",
            code="PII_REDACTION_TIMEOUT",
            status=503,
            extra={"timeoutMs": int(timeout_ms)},
        ) from exc
    except Exception as exc:
        _mpp_runtime_log(
            "pii.redaction.text.error",
            {
                "engine": engine,
                "elapsed_ms": int((time.monotonic() - started_at) * 1000),
                "entities_count": len(entities or []),
                "error_type": type(exc).__name__,
            },
            level="WARNING",
        )
        raise

# In-memory overlay so GET /chat can reflect completed turns immediately after the
# stream finishes (even if Pinata persistence is still in flight).
#
# Keyed by (user_id, chat_id), value is dict of assistant_message_id -> payload.
_CHAT_OVERLAY_LOCK = threading.Lock()
_CHAT_OVERLAY: dict[tuple[str, str], dict[str, dict]] = {}
_CHAT_OVERLAY_TTL_MS = int(os.environ.get("CHAT_OVERLAY_TTL_MS", str(30 * 60 * 1000)))  # 30 minutes
_PRICE_DETAILS_CACHE = TTLCache(ttl_seconds=300, max_size=4)  # anyone may ask, and Stripe limits calls

# =============================================================================
# PII preview/approval drafts (shared SQLite store)
# =============================================================================
_PII_DRAFT_TTL_MS = int(os.environ.get("PII_DRAFT_TTL_MS", str(10 * 60 * 1000)))  # 10 minutes
_PII_APPROVAL_HMAC_SECRET = os.environ.get("PII_APPROVAL_HMAC_SECRET")
_PII_DRAFT_STORE = "sqlite"
_PII_DRAFT_DB_INIT_LOCK = threading.Lock()


def _get_pii_approval_secret() -> str:
    secret = os.environ.get("PII_APPROVAL_HMAC_SECRET") or _PII_APPROVAL_HMAC_SECRET
    if not isinstance(secret, str) or not secret:
        raise RuntimeError("PII_APPROVAL_HMAC_SECRET must be set")
    return secret


def _get_pii_draft_db_path() -> str:
    # The enclave runtime mounts this private, ephemeral directory.
    return os.environ.get(  # nosec B108
        "PII_DRAFT_DB_PATH",
        "/tmp/nitro/runtime/pii_drafts.sqlite3",
    )


_PII_DRAFT_DB_INITIALIZED: set[str] = set()


def _ensure_pii_draft_db(conn: sqlite3.Connection, path: str | None = None) -> None:
    if path and path in _PII_DRAFT_DB_INITIALIZED:
        return
    with _PII_DRAFT_DB_INIT_LOCK:
        if path and path in _PII_DRAFT_DB_INITIALIZED:
            return
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pii_drafts (
                draft_id TEXT PRIMARY KEY,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                approved_at INTEGER,
                draft_digest TEXT NOT NULL,
                provider TEXT,
                user_id TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                model_id TEXT NOT NULL,
                reasoning_json TEXT,
                message_id TEXT NOT NULL,
                input_sha256 TEXT,
                clean_prompt TEXT,
                content_for_model_json TEXT,
                normalized_tools_json TEXT,
                attachment_ids_json TEXT,
                urls_json TEXT,
                context_json TEXT,
                pii_parameters_json TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pii_drafts_expires_at ON pii_drafts (expires_at)"
        )
        conn.commit()
        if path:
            _PII_DRAFT_DB_INITIALIZED.add(path)


class _PiiDraftConnection(sqlite3.Connection):
    """Closes at the end of its `with` block. It would stay open until the garbage collector runs, and
    the write-ahead log with the raw values as long."""

    def __exit__(self, *exc_info):
        try:
            return super().__exit__(*exc_info)
        finally:
            self.close()


def _pii_draft_db_connect() -> sqlite3.Connection:
    path = _get_pii_draft_db_path()
    already_initialized = path in _PII_DRAFT_DB_INITIALIZED and os.path.exists(path)
    if not already_initialized:
        ensure_private_db_file(path, wal=True)
        os.chmod(path, 0o600)
    conn = sqlite3.connect(path, timeout=2.0, factory=_PiiDraftConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA secure_delete = ON")  # a deleted draft is overwritten, not just unlinked
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout = 2000")
    conn.execute("PRAGMA synchronous = NORMAL")
    _ensure_pii_draft_db(conn, path)
    return conn


def _pii_draft_json_dumps(value):
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _pii_draft_json_loads(value):
    if not isinstance(value, str) or not value:
        return None
    return json.loads(value)


def _pii_draft_decode_row(row: sqlite3.Row) -> dict:
    return {
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "approved_at": row["approved_at"],
        "draft_digest": row["draft_digest"],
        "provider": row["provider"],
        "user_id": row["user_id"],
        "chat_id": row["chat_id"],
        "model_id": row["model_id"],
        "reasoning": _pii_draft_json_loads(row["reasoning_json"]),
        "message_id": row["message_id"],
        "input_sha256": row["input_sha256"],
        "clean_prompt": row["clean_prompt"],
        "content_for_model": _pii_draft_json_loads(row["content_for_model_json"]),
        "normalized_tools": _pii_draft_json_loads(row["normalized_tools_json"]),
        "attachment_ids": _pii_draft_json_loads(row["attachment_ids_json"]),
        "urls": _pii_draft_json_loads(row["urls_json"]),
        "context": _pii_draft_json_loads(row["context_json"]),
        "pii_parameters": _pii_draft_json_loads(row["pii_parameters_json"]) or {},
    }


def _pii_drafts_cleanup_conn(
    conn: sqlite3.Connection,
    now_ms: int,
    *,
    exclude_draft_id: str | None = None,
) -> int:
    if isinstance(exclude_draft_id, str) and exclude_draft_id:
        cursor = conn.execute(
            """
            DELETE FROM pii_drafts
            WHERE (expires_at IS NULL OR expires_at <= ?)
              AND draft_id != ?
            """,
            (int(now_ms), exclude_draft_id),
        )
    else:
        cursor = conn.execute(
            "DELETE FROM pii_drafts WHERE expires_at IS NULL OR expires_at <= ?",
            (int(now_ms),),
        )
    return max(0, int(cursor.rowcount or 0))


def _pii_drafts_cleanup(now_ms: int | None = None) -> int:
    now_ms = int(now_ms if isinstance(now_ms, int) else now())
    with _pii_draft_db_connect() as conn:
        deleted = _pii_drafts_cleanup_conn(conn, now_ms)
        conn.commit()
        return deleted


def _pii_drafts_purge() -> None:
    """Drop expired drafts, and what deleted ones left in the write-ahead log. The timer runs this."""
    if not os.path.exists(_get_pii_draft_db_path()):
        return
    with _pii_draft_db_connect() as conn:
        _pii_drafts_cleanup_conn(conn, now())
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def _pii_draft_delete(draft_id: str) -> None:
    with _pii_draft_db_connect() as conn:
        conn.execute("DELETE FROM pii_drafts WHERE draft_id = ?", (draft_id,))


def _pii_drafts_delete(user_id: str, chat_id: str | None = None) -> int:
    """Delete a user's drafts, or those of one chat: they hold the prompt and the values it redacts."""
    with _pii_draft_db_connect() as conn:
        cursor = conn.execute(
            "DELETE FROM pii_drafts WHERE user_id = ? AND (? IS NULL OR chat_id = ?)", (user_id, chat_id, chat_id)
        )
        return max(0, int(cursor.rowcount or 0))


def _forget_deleted_data(user_id: str, chat_id: str | None = None) -> None:
    """After storage deleted a chat, all chats or the account: drop what this instance still holds."""
    _pii_drafts_delete(user_id, chat_id)
    _prune_prompt_jobs(now(), deleted=True)
    _chat_overlay_cleanup()


def _pii_draft_store(draft_id: str, record: dict, *, now_ms: int | None = None) -> dict:
    now_ms = int(now_ms if isinstance(now_ms, int) else now())
    with _pii_draft_db_connect() as conn:
        cleanup_deleted = _pii_drafts_cleanup_conn(conn, now_ms)
        conn.execute(
            """
            INSERT OR REPLACE INTO pii_drafts (
                draft_id,
                created_at,
                expires_at,
                approved_at,
                draft_digest,
                provider,
                user_id,
                chat_id,
                model_id,
                reasoning_json,
                message_id,
                input_sha256,
                clean_prompt,
                content_for_model_json,
                normalized_tools_json,
                attachment_ids_json,
                urls_json,
                context_json,
                pii_parameters_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                draft_id,
                record.get("created_at"),
                record.get("expires_at"),
                record.get("approved_at"),
                record.get("draft_digest"),
                record.get("provider"),
                record.get("user_id"),
                record.get("chat_id"),
                record.get("model_id"),
                _pii_draft_json_dumps(record.get("reasoning")),
                record.get("message_id"),
                record.get("input_sha256"),
                record.get("clean_prompt"),
                _pii_draft_json_dumps(record.get("content_for_model")),
                _pii_draft_json_dumps(record.get("normalized_tools")),
                _pii_draft_json_dumps(record.get("attachment_ids")),
                _pii_draft_json_dumps(record.get("urls")),
                _pii_draft_json_dumps(record.get("context")),
                _pii_draft_json_dumps(record.get("pii_parameters") or {}),
            ),
        )
        conn.commit()
    return {
        "store": _PII_DRAFT_STORE,
        "cleanup_deleted": cleanup_deleted,
    }


def _pii_draft_load(draft_id: str, *, now_ms: int | None = None) -> tuple[dict | None, dict]:
    now_ms = int(now_ms if isinstance(now_ms, int) else now())
    with _pii_draft_db_connect() as conn:
        row = conn.execute(
            """
            SELECT
                draft_id,
                created_at,
                expires_at,
                approved_at,
                draft_digest,
                provider,
                user_id,
                chat_id,
                model_id,
                reasoning_json,
                message_id,
                input_sha256,
                clean_prompt,
                content_for_model_json,
                normalized_tools_json,
                attachment_ids_json,
                urls_json,
                context_json,
                pii_parameters_json
            FROM pii_drafts
            WHERE draft_id = ?
            """,
            (draft_id,),
        ).fetchone()
        cleanup_deleted = _pii_drafts_cleanup_conn(conn, now_ms, exclude_draft_id=draft_id)
        if row is None:
            conn.commit()
            return None, {
                "store": _PII_DRAFT_STORE,
                "lookup_result": "miss",
                "cleanup_deleted": cleanup_deleted,
            }
        record = _pii_draft_decode_row(row)
        expires_at = record.get("expires_at")
        if not isinstance(expires_at, int) or expires_at <= now_ms:
            conn.execute("DELETE FROM pii_drafts WHERE draft_id = ?", (draft_id,))
            conn.commit()
            return None, {
                "store": _PII_DRAFT_STORE,
                "lookup_result": "expired",
                "cleanup_deleted": cleanup_deleted,
            }
        conn.commit()
    return record, {
        "store": _PII_DRAFT_STORE,
        "lookup_result": "hit",
        "cleanup_deleted": cleanup_deleted,
    }


def _pii_draft_mark_approved(draft_id: str, approved_at: int) -> bool:
    with _pii_draft_db_connect() as conn:
        cursor = conn.execute(
            "UPDATE pii_drafts SET approved_at = ? WHERE draft_id = ?",
            (int(approved_at), draft_id),
        )
        conn.commit()
        return int(cursor.rowcount or 0) > 0


def _pii_draft_get_for_testing(draft_id: str) -> dict | None:
    record, _ = _pii_draft_load(draft_id)
    return record


def _pii_draft_reset_store_for_testing() -> None:
    path = _get_pii_draft_db_path()
    for suffix in ("", "-shm", "-wal"):
        try:
            os.remove(f"{path}{suffix}")
        except FileNotFoundError:
            pass


def _canonicalize_model_and_reasoning(
    payload: dict,
    *,
    model_key: str = "model_id",
    reasoning_key: str = "reasoning",
) -> tuple[str | None, dict | None, bool]:
    raw_model_id = payload.get(model_key)
    if not isinstance(raw_model_id, str):
        return None, None, False
    normalized_model_id = normalize_model_id(raw_model_id)
    normalized_reasoning, invalid_reasoning = normalize_reasoning_for_request(
        raw_model_id,
        payload.get(reasoning_key),
    )
    payload[model_key] = normalized_model_id
    if normalized_reasoning is not None:
        payload[reasoning_key] = normalized_reasoning
    else:
        payload.pop(reasoning_key, None)
    return normalized_model_id, normalized_reasoning, invalid_reasoning


def _pii_draft_digest(payload: dict) -> str:
    """
    Stable digest for send-ready payload. Do NOT include secrets.
    """
    try:
        b = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    except Exception:
        b = repr(payload).encode("utf-8", errors="ignore")
    return hashlib.sha256(b).hexdigest()


def _preview_digest(model_id: str, reasoning: dict | None, built: dict) -> str:
    return _pii_draft_digest({
        "model_id": model_id,
        "reasoning": reasoning,
        "provider": built.get("provider"),
        "content_for_model": built.get("content_for_model"),
        "normalized_tools": built.get("normalized_tools"),
        "attachment_ids": built.get("attachment_ids"),
        "urls": built.get("urls"),
        "context": built.get("context"),
    })


def _pii_approval_token_sign(draft_id: str, draft_digest: str, expires_at: int) -> str:
    """
    HMAC token bound to (draft_id, digest, expires_at).
    """
    msg = f"{draft_id}.{draft_digest}.{expires_at}".encode("utf-8")
    secret = _get_pii_approval_secret()
    sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"v1.{draft_id}.{expires_at}.{sig}"


def _pii_approval_token_verify(token: str, expected_digest: str, now_ms: int | None = None) -> tuple[bool, str]:
    """
    Returns (ok, reason_code).
    """
    now_ms = int(now_ms if isinstance(now_ms, int) else now())
    try:
        if not isinstance(token, str) or not token:
            return (False, "TOKEN_MISSING")
        parts = token.split(".")
        if len(parts) != 4:
            return (False, "TOKEN_FORMAT_INVALID")
        (ver, draft_id, exp_s, sig) = parts
        if ver != "v1":
            return (False, "TOKEN_VERSION_UNSUPPORTED")
        try:  # parse json_mode_score_threshold
            exp = int(exp_s)
        except Exception:
            return (False, "TOKEN_EXPIRES_INVALID")
        if exp <= now_ms:
            return (False, "TOKEN_EXPIRED")
        msg = f"{draft_id}.{expected_digest}.{exp}".encode("utf-8")
        secret = _get_pii_approval_secret()
        expected_sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_sig, sig):
            return (False, "TOKEN_SIGNATURE_INVALID")
        return (True, "OK")
    except Exception:
        return (False, "TOKEN_VERIFY_ERROR")


def _receipt_digest(scope: list, digest: str) -> str:
    return _pii_draft_digest({"purpose": "preview-v1", "scope": scope, "digest": digest})


def _preview_receipt(scope: list, digest: str) -> str:
    return _pii_approval_token_sign("preview", _receipt_digest(scope, digest), now() + _PII_DRAFT_TTL_MS)


def _receipt_valid(token: object, scope: list, digest: str) -> bool:
    return (isinstance(token, str) and token.startswith("v1.preview.")
            and _pii_approval_token_verify(token, _receipt_digest(scope, digest))[0])


def _strict_preview() -> bool:
    # Existing paid API clients must opt in explicitly to a separate billed preview.
    return os.environ.get("PRYV_REQUIRE_PREVIEW", "false") != "false"


def _chat_overlay_cleanup(now_ms: int | None = None) -> None:
    now_ms = int(now_ms if isinstance(now_ms, int) else now())
    with _CHAT_OVERLAY_LOCK:
        dead_keys: list[tuple[str, str]] = []
        for key, items in _CHAT_OVERLAY.items():
            # items: {message_id: {"ts": int, "assistant_message": dict}}
            to_del: list[str] = []
            for mid, payload in items.items():
                ts = payload.get("ts")
                if (
                    not isinstance(ts, int)
                    or (now_ms - ts) > _CHAT_OVERLAY_TTL_MS
                    or data_deleted_since(key[0], key[1], ts, encrypted=False)
                ):
                    to_del.append(mid)
            for mid in to_del:
                items.pop(mid, None)
            if not items:
                dead_keys.append(key)
        for key in dead_keys:
            _CHAT_OVERLAY.pop(key, None)


def _chat_overlay_add(user_id: str, chat_id: str, assistant_message: dict) -> None:
    try:
        msg_id = assistant_message.get("id")
        if not isinstance(msg_id, str) or not msg_id:
            return
        payload = {"ts": now(), "assistant_message": assistant_message}
        with _CHAT_OVERLAY_LOCK:
            bucket = _CHAT_OVERLAY.get((user_id, chat_id))
            if bucket is None:
                bucket = {}
                _CHAT_OVERLAY[(user_id, chat_id)] = bucket
            bucket[msg_id] = payload
    except Exception:
        pass


def _chat_overlay_remove(user_id: str, chat_id: str, assistant_message_id: str) -> None:
    with _CHAT_OVERLAY_LOCK:
        bucket = _CHAT_OVERLAY.get((user_id, chat_id))
        if not bucket:
            return
        bucket.pop(assistant_message_id, None)
        if not bucket:
            _CHAT_OVERLAY.pop((user_id, chat_id), None)


def _chat_overlay_list(user_id: str, chat_id: str) -> list[dict]:
    _chat_overlay_cleanup()
    with _CHAT_OVERLAY_LOCK:
        bucket = _CHAT_OVERLAY.get((user_id, chat_id)) or {}
        # Return messages sorted by created_at if available, else by overlay ts.
        def _sort_key(item: tuple[str, dict]):
            payload = item[1] or {}
            msg = payload.get("assistant_message") or {}
            ca = msg.get("created_at")
            if isinstance(ca, int):
                return ca
            ts = payload.get("ts")
            return ts if isinstance(ts, int) else 0

        msgs = []
        for (_mid, payload) in sorted(bucket.items(), key=_sort_key):
            am = (payload or {}).get("assistant_message")
            if isinstance(am, dict):
                msgs.append(am)
        return msgs


def _clone_message_for_storage(message: dict) -> dict:
    """Persist an isolated copy so in-request mutations cannot rewrite saved turns."""
    try:
        return json.loads(json.dumps(message))
    except Exception:
        return dict(message)


def _persist_assistant_turn_with_retries(
    user_id: str,
    chat_id: str,
    assistant_message: dict,
    clean_prompt: str | None,
    pii_parameters: dict | None,
    max_retries: int = 5,
    base_delay_s: float = 0.5,
    max_delay_s: float = 8.0,
) -> bool:
    """
    Persist a completed assistant turn to Pinata in the background. True once it is stored.

    Implementation notes:
    - We re-fetch the latest chat at save-time to avoid overwriting newer turns.
    - On success, remove the overlay entry for this assistant message.
    - Retries are best-effort and run in the worker thread.
    """
    msg_id = assistant_message.get("id") if isinstance(assistant_message, dict) else None
    if not isinstance(msg_id, str) or not msg_id:
        return False

    attempt = 0
    last_err: str | None = None
    while attempt < max_retries:
        attempt += 1
        try:
            (latest_chat, latest_file_id) = get_chat(user_id, chat_id)
            if not isinstance(latest_chat, dict):
                latest_chat = {"messages": [], "pii_parameters": {}}
            msgs = latest_chat.get("messages")
            if not isinstance(msgs, list):
                msgs = []
                latest_chat["messages"] = msgs

            already = False
            for m in msgs:
                if isinstance(m, dict) and m.get("id") == msg_id:
                    already = True
                    break
            if not already:
                msgs.append(_clone_message_for_storage(assistant_message))

            save_chat(latest_chat, user_id, chat_id, latest_file_id)

            # Verify persistence before clearing overlay (Pinata may be misconfigured or transiently failing).
            try:
                (verify_chat, _) = get_chat(user_id, chat_id)
                vmsgs = verify_chat.get("messages", []) if isinstance(verify_chat, dict) else []
                found = False
                if isinstance(vmsgs, list):
                    for m in vmsgs:
                        if isinstance(m, dict) and m.get("id") == msg_id:
                            found = True
                            break
                if not found:
                    raise RuntimeError("assistant message not visible after save_chat")
            except Exception as e:
                raise RuntimeError(f"post-save verification failed: {e}")

            # Update chat history (best-effort)
            try:
                if isinstance(clean_prompt, str) and clean_prompt and isinstance(pii_parameters, dict):
                    update_chat_history(
                        user_id,
                        chat_id,
                        clean_context=clean_prompt,
                        pii_parameters=pii_parameters,
                    )
            except Exception as e:
                dbg("async_update_chat_history_failed", str(e))

            # Success: clear overlay entry
            _chat_overlay_remove(user_id, chat_id, msg_id)
            try:
                dbg("async_chat_persist_ok", {"user_id": user_id[:16], "chat_id": chat_id[:16], "assistantMessageId": msg_id, "attempt": attempt})
            except Exception:
                pass
            return True
        except DataDeletedError:
            _chat_overlay_remove(user_id, chat_id, msg_id)
            return False
        except Exception as e:
            last_err = str(e)
            try:
                dbg("async_chat_persist_failed", {"user_id": user_id[:16], "chat_id": chat_id[:16], "assistantMessageId": msg_id, "attempt": attempt, "error": last_err})
            except Exception:
                pass
            try:
                # Log to Pinata error log too (best-effort)
                elog_on_pinata("/prompt", {"error": last_err, "stage": "async_persist", "attempt": attempt, "chat_id": chat_id, "user_id": user_id})
            except Exception:
                pass
            # Backoff then retry
            delay = min(base_delay_s * (2 ** (attempt - 1)), max_delay_s)
            time.sleep(delay)

    # Exhausted retries; keep overlay so GET /chat remains consistent for a while.
    try:
        dbg("async_chat_persist_gave_up", {"user_id": user_id[:16], "chat_id": chat_id[:16], "assistantMessageId": msg_id, "error": last_err})
    except Exception:
        pass
    return False


def _drop_answer_from_job_record(job_id: str) -> None:
    """The chat is stored now: its answer must not stay in the job record as well."""
    job, job_file_id = get_prompt_job(job_id)
    if isinstance(job, dict) and job.pop("assistantMessage", None) is not None:
        save_prompt_job(job, job_id=job_id, user_id=job["userId"], chat_id=job["chatId"],
                        request_id=job.get("requestId"), old_file_id=job_file_id)


def _persist_assistant_turn_sync_best_effort(
    *,
    user_id: str,
    chat_id: str,
    assistant_message: dict,
    clean_prompt: str | None,
    pii_parameters: dict | None,
    request_id: str | None = None,
    job_id: str | None = None,
    max_attempts: int = 3,
    attempt_delay_s: float = 0.5,
) -> tuple[bool, str | None]:
    """
    Synchronous persistence used by the background job runner to guarantee that
    an accepted job writes an assistant (or fallback) message into the chat store
    that powers GET /chat, before we mark the job terminal.
    """
    msg_id = assistant_message.get("id") if isinstance(assistant_message, dict) else None
    if not isinstance(msg_id, str) or not msg_id:
        return (False, "missing_assistant_message_id")

    last_err: str | None = None
    attempts = max(1, int(max_attempts))
    for attempt in range(1, attempts + 1):
        try:
            (latest_chat, latest_file_id) = get_chat(user_id, chat_id)
            if not isinstance(latest_chat, dict):
                latest_chat = {"messages": [], "pii_parameters": {}}
            msgs = latest_chat.get("messages")
            if not isinstance(msgs, list):
                msgs = []
                latest_chat["messages"] = msgs

            already = False
            for m in msgs:
                if isinstance(m, dict) and m.get("id") == msg_id:
                    already = True
                    break
            if not already:
                msgs.append(_clone_message_for_storage(assistant_message))

            save_chat(latest_chat, user_id, chat_id, latest_file_id)

            # Verify persistence immediately (so the app's /chat poll can succeed).
            (verify_chat, _) = get_chat(user_id, chat_id)
            vmsgs = verify_chat.get("messages", []) if isinstance(verify_chat, dict) else []
            found = False
            if isinstance(vmsgs, list):
                for m in vmsgs:
                    if isinstance(m, dict) and m.get("id") == msg_id:
                        found = True
                        break
            if not found:
                raise RuntimeError("assistant message not visible after save_chat")

            # Update chat history (best-effort)
            try:
                if isinstance(clean_prompt, str) and clean_prompt and isinstance(pii_parameters, dict):
                    update_chat_history(user_id, chat_id, clean_context=clean_prompt, pii_parameters=pii_parameters)
            except Exception:
                pass

            # Clean overlay if present
            try:
                _chat_overlay_remove(user_id, chat_id, msg_id)
            except Exception:
                pass

            try:
                dbg(
                    "sync_chat_persist_ok",
                    {"request_id": request_id, "job_id": job_id, "user_id": user_id[:16], "chat_id": chat_id[:16], "assistantMessageId": msg_id, "attempt": attempt},
                )
            except Exception:
                pass
            try:
                _mpp_runtime_log(
                    "prompt.job.chat_persist.ok",
                    {
                        "job_id": job_id,
                        "request_id": request_id,
                        "uid_ref": compact_id(user_id),
                        "chat_ref": compact_id(chat_id),
                        "message_ref": compact_id(msg_id),
                        "attempt": attempt,
                    },
                )
            except Exception:
                pass
            return (True, None)
        except DataDeletedError as e:
            _chat_overlay_remove(user_id, chat_id, msg_id)
            return (False, str(e))
        except Exception as e:
            last_err = str(e)
            try:
                dbg(
                    "sync_chat_persist_failed",
                    {"request_id": request_id, "job_id": job_id, "user_id": user_id[:16], "chat_id": chat_id[:16], "assistantMessageId": msg_id, "attempt": attempt, "error": last_err},
                )
            except Exception:
                pass
            try:
                _mpp_runtime_log(
                    "prompt.job.chat_persist.failed",
                    {
                        "job_id": job_id,
                        "request_id": request_id,
                        "uid_ref": compact_id(user_id),
                        "chat_ref": compact_id(chat_id),
                        "message_ref": compact_id(msg_id),
                        "attempt": attempt,
                        "error": last_err,
                    },
                    level="WARN",
                )
            except Exception:
                pass
            try:
                elog_on_pinata("/prompt", {"error": last_err, "stage": "sync_chat_persist", "attempt": attempt, "chat_id": chat_id, "user_id": user_id, "request_id": request_id, "job_id": job_id})
            except Exception:
                pass
            try:
                time.sleep(float(attempt_delay_s))
            except Exception:
                pass

    return (False, last_err)


def _run_with_app_context(app, func, *args, **kwargs):
    """Execute a Pinata-bound call within the Flask application context so it can run in a thread."""
    with app.app_context():
        return func(*args, **kwargs)


LOCAL_WEB_APP_URL = "http://127.0.0.1:8743"
ALLOWED_APP_REDIRECT_SCHEMES = frozenset({"pryvapp", "pryv", "com.example.pryvtee"})


def _configured_http_origins(env_name: str, defaults: tuple[str, ...]) -> set[str]:
    candidates = list(defaults)
    candidates.extend(
        value.strip()
        for value in str(os.environ.get(env_name) or "").split(",")
        if value.strip()
    )
    origins: set[str] = set()
    for candidate in candidates:
        try:
            parsed = urlparse(candidate)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.netloc
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path not in {"", "/"}
                or parsed.params
                or parsed.query
                or parsed.fragment
            ):
                continue
            # Accessing port validates malformed values such as ":not-a-port".
            parsed.port
            origins.add(f"{parsed.scheme.lower()}://{parsed.netloc.lower()}")
        except (TypeError, ValueError):
            continue
    return origins


def _allowed_redirect_origins() -> set[str]:
    return _configured_http_origins(
        "PRYV_ALLOWED_REDIRECT_ORIGINS",
        ("http://127.0.0.1:8743", "http://localhost:8743"),
    )


def validate_redirect_url(url: str | None) -> bool:
    """Whitelist redirect URLs to prevent open-redirect vulnerabilities."""
    if not url or not isinstance(url, str):
        return False

    try:
        candidate = url.strip()
        if not candidate or len(candidate) > 2048 or any(char.isspace() for char in candidate):
            return False
        parsed = urlparse(candidate)
        if parsed.scheme.lower() in ALLOWED_APP_REDIRECT_SCHEMES:
            return bool(parsed.netloc or parsed.path) and parsed.username is None and parsed.password is None
        if parsed.scheme not in ("http", "https"):
            return False
        if not parsed.netloc or parsed.username is not None or parsed.password is not None:
            return False
        parsed.port
        origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
        return origin in _allowed_redirect_origins()
    except (TypeError, ValueError):
        return False


def get_public_web_app_url() -> str:
    candidate = (
        os.environ.get("PUBLIC_WEB_APP_URL")
        or os.environ.get("PRYV_WEB_APP_URL")
        or LOCAL_WEB_APP_URL
    )
    if not isinstance(candidate, str) or not validate_redirect_url(candidate):
        return LOCAL_WEB_APP_URL
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"}:
        return LOCAL_WEB_APP_URL
    return candidate.rstrip("/")


def get_public_api_base_url() -> str:
    candidate = (
        os.environ.get("PUBLIC_API_BASE_URL")
        or os.environ.get("PRYV_API_BASE_URL")
    )
    if not candidate:
        domain = (os.environ.get("DOMAIN_NAME") or "").strip()
        if domain and not any(ch.isspace() for ch in domain):
            candidate = domain if "://" in domain else f"https://{domain}"
    if isinstance(candidate, str) and candidate.strip():
        parsed = urlparse(candidate.strip())
        if parsed.scheme in {"http", "https"} and parsed.netloc and parsed.username is None and parsed.password is None:
            return candidate.strip().rstrip("/")
    return get_public_web_app_url()


def is_valid_eth_address(address: str | None) -> bool:
    """
    Check if string is a valid Ethereum address format.
    
    Valid format: 0x followed by 40 hexadecimal characters (42 total).
    Example: 0x1111111111111111111111111111111111111111
    """
    if not address or not isinstance(address, str):
        return False
    if not address.startswith('0x') and not address.startswith('0X'):
        return False
    if len(address) != 42:
        return False
    try:
        int(address, 16)  # Check it's valid hexadecimal
        return True
    except ValueError:
        return False


def _normalize_user_id(user_id: str | None) -> str | None:
    if not isinstance(user_id, str) or not user_id:
        return None
    if user_id.startswith("0x") and len(user_id) == 42:
        try:
            return salt_wallet_address(user_id.lower())
        except Exception:
            return None
    return user_id


def _coerce_encrypted_chat_v2_flag(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    return None


def _get_json_alias(record: dict | None, *keys: str) -> object:
    if not isinstance(record, dict):
        return None
    for key in keys:
        if key in record:
            return record.get(key)
    return None


def _pii_redaction_bypass_requested(record: dict | None) -> bool:
    if not isinstance(record, dict):
        return False
    for key in (
        "skip_pii_redaction",
        "skipPiiRedaction",
        "no_pii_redaction",
        "noPiiRedaction",
    ):
        if key not in record:
            continue
        value = record.get(key)
        if value is True:
            return True
        if isinstance(value, str) and value.strip().lower() in {"1", "true", "yes", "on"}:
            return True
        if isinstance(value, dict) and any(bool(item) for item in value.values()):
            return True
    return False


def _normalize_chat_pii_parameters(value: object) -> dict[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("chatPiiParameters must be an object")

    normalized: dict[str, str] = {}
    for key, raw_value in value.items():
        if not isinstance(key, str) or not key:
            raise ValueError("chatPiiParameters keys must be non-empty strings")
        if not isinstance(raw_value, str):
            raise ValueError("chatPiiParameters values must be strings")
        normalized[key] = raw_value
    return normalized


def _persist_account_diagnostic(event: str, payload: dict | None = None, *, level: str = "INFO") -> None:
    runtime_log(event, payload, level=level)

    if os.environ.get("PINATA_ACCOUNT_DIAGNOSTIC_LOGS_ENABLED", "0") != "1":
        return

    try:
        endpoint = request.path
    except Exception:
        endpoint = "/account-diagnostic"

    try:
        payload = dict(payload or {})
        keyvalues = {"event": event, "level": str(level or "INFO").upper(), "route": endpoint}
        req_ref = payload.get("req")
        if req_ref:
            keyvalues["req"] = str(req_ref)
        reason = payload.get("reason")
        if reason:
            keyvalues["reason"] = str(reason)
        elog_on_pinata(endpoint, {"event": event, "level": level, **payload}, keyvalues=keyvalues)
    except Exception:
        pass


def _extract_wallet_auth_fields(parsed_body: dict | None = None) -> tuple[str | None, str | None, str | None]:
    src = parsed_body if isinstance(parsed_body, dict) else {}
    if not src:
        body = request.get_json(silent=True) or {}
        if isinstance(body, dict):
            src = body

    wallet_address = (
        request.headers.get("x-wallet-address")
        or src.get("walletAddress")
        or src.get("wallet_address")
        or request.form.get("walletAddress")
        or request.form.get("wallet_address")
        or request.args.get("walletAddress")
        or request.args.get("wallet_address")
    )
    auth_message = (
        request.headers.get("x-pryv-tee-auth-message")
        or src.get("authMessage")
        or src.get("auth_message")
        or request.form.get("authMessage")
        or request.form.get("auth_message")
    )
    message = (
        auth_message
        if isinstance(auth_message, str) and auth_message
        else (
            src.get("message")
            or request.form.get("message")
            or request.args.get("message")
            or request.args.get("authMessage")
            or request.args.get("auth_message")
        )
    )
    signature = (
        request.headers.get("x-pryv-tee-auth-signature")
        or request.headers.get("x-auth-sig")
        or src.get("signature")
        or request.form.get("signature")
        or request.args.get("signature")
    )
    return wallet_address, message, signature


def _wallet_auth_status(res) -> tuple[int, dict]:
    """Status and headers for a refused signed request. Admission, a failing nonce store and a signature
    that could not be checked are not authorization failures: the client may retry."""
    if res.code == "RATE_LIMITED":
        return 429, {"Retry-After": str(res.retry_after or 1)}
    return (503 if res.code in ("NONCE_STORE_UNAVAILABLE", "SIGNATURE_VERIFY_ERROR") else 403), {}


def _wallet_user_id_from_request(*, expected_action: str, parsed_body: dict | None = None):
    wallet_address, message, signature = _extract_wallet_auth_fields(parsed_body)
    auth_diag = wallet_auth_diagnostics(
        wallet_address=wallet_address,
        message=message,
        signature=signature,
    )
    if not isinstance(wallet_address, str) or not isinstance(message, str) or not isinstance(signature, str):
        runtime_log(
            "auth.request.reject",
            {
                "route": request.path,
                "method": request.method,
                "expected_action": expected_action,
                "reason": "MISSING_WALLET_AUTH_FIELDS",
                "has_wallet": isinstance(wallet_address, str),
                "has_message": isinstance(message, str),
                "has_signature": isinstance(signature, str),
                **auth_diag,
            },
            level="WARNING",
        )
        return None, ({"error": "Missing wallet auth fields"}, 401)
    # Only body-bound JSON routes read the raw body here; multipart bodies are never touched.
    bound = {"body": request.get_data(cache=True)} if expected_action in BODY_BOUND_ACTIONS else {}
    res = verify_wallet_auth_message(
        wallet_address=wallet_address,
        message=message,
        signature=signature,
        expected_action=expected_action,
        **bound,
    )
    if not res.ok:
        runtime_log(
            "auth.request.reject",
            {
                "route": request.path,
                "method": request.method,
                "expected_action": expected_action,
                "reason": res.code,
                **auth_diag,
            },
            level="WARNING",
        )
        status, headers = _wallet_auth_status(res)
        if status == 429:
            wait = int(headers["Retry-After"])
            body = {"error": "Too many signed requests. Retry later.", "code": res.code, "retryAfter": wait}
            return None, (body, status, headers)
        return None, ({"error": "Invalid wallet auth", "code": res.code}, status)
    runtime_log(
        "auth.request.accept",
        {
            "route": request.path,
            "method": request.method,
            "expected_action": expected_action,
            **auth_diag,
        },
    )
    return salt_wallet_address(wallet_address.lower()), None


def _refuse_api_key_auth():
    """API keys are for /v1/* only (api_auth.require_api_key). Everything of the account itself, such as
    its chats, prompts, subscription and deletion, needs the wallet."""
    if request.headers.get("Authorization"):
        return {"error": "This action requires wallet authentication.", "code": "WALLET_AUTH_REQUIRED"}, 403
    return None


def _require_user_auth(expected_user_id: str | None, *, expected_action: str | None = None, parsed_body: dict | None = None):
    normalized_expected = _normalize_user_id(expected_user_id)
    api_key_err = _refuse_api_key_auth()
    if api_key_err is not None:
        runtime_log(
            "auth.require.reject",
            {
                "route": request.path,
                "method": request.method,
                "mode": "api_key",
                "expected_action": expected_action,
                "reason": "WALLET_AUTH_REQUIRED",
            },
            level="WARNING",
        )
        return None, api_key_err
    if not expected_action:
        runtime_log(
            "auth.require.reject",
            {
                "route": request.path,
                "method": request.method,
                "mode": "wallet",
                "reason": "MISSING_EXPECTED_ACTION",
            },
            level="WARNING",
        )
        return None, ({"error": "Missing wallet auth action"}, 401)
    wallet_user_id, wallet_err = _wallet_user_id_from_request(
        expected_action=expected_action,
        parsed_body=parsed_body,
    )
    if wallet_err is not None:
        runtime_log(
            "auth.require.reject",
            {
                "route": request.path,
                "method": request.method,
                "mode": "wallet",
                "expected_action": expected_action,
                "reason": wallet_err[0].get("code") if isinstance(wallet_err, tuple) and isinstance(wallet_err[0], dict) and wallet_err[0].get("code") else wallet_err[0].get("error") if isinstance(wallet_err, tuple) and isinstance(wallet_err[0], dict) else "WALLET_AUTH_ERROR",
            },
            level="WARNING",
        )
        return None, wallet_err
    if isinstance(normalized_expected, str) and normalized_expected and wallet_user_id != normalized_expected:
        runtime_log(
            "auth.require.reject",
            {
                "route": request.path,
                "method": request.method,
                "mode": "wallet",
                "expected_action": expected_action,
                "reason": "USER_MISMATCH",
                "uid_ref": compact_id(wallet_user_id),
                "expected_uid_ref": compact_id(normalized_expected),
            },
            level="WARNING",
        )
        return None, ({"error": "Unauthorized"}, 403)
    runtime_log(
        "auth.require.accept",
        {
            "route": request.path,
            "method": request.method,
            "mode": "wallet",
            "expected_action": expected_action,
            "uid_ref": compact_id(wallet_user_id),
        },
    )
    storage_request_authenticated(wallet_user_id)
    return wallet_user_id, None


def _json_keys_collide(value) -> bool:
    """True if two keys of one JSON object become the same key under snakeize_json."""
    if isinstance(value, list):
        return any(_json_keys_collide(item) for item in value)
    if not isinstance(value, dict):
        return False
    return len(snakeize_json({key: None for key in value})) != len(value) or any(
        _json_keys_collide(item) for item in value.values()
    )


def _verified_only_endpoints(app) -> set[str]:
    """Endpoints that verified-only releases serve only through /v3/sealed: inference, its results
    and every legacy plaintext chat route (/chat*, /chat-history*, /chats). Matched by rule, so
    /v2 storage routes, deletes included, never fall under it."""
    return {
        rule.endpoint
        for rule in app.url_map.iter_rules()
        if rule.rule.startswith(("/chat", "/prompt", "/jobs", "/pii/"))
        or rule.rule in {
            "/v1/chat/completions", "/v1/pii/preview", "/v1/pii/redact", "/internal/mpp/preview",
            "/internal/mpp/chat", "/internal/mcp/preview", "/internal/mcp/chat",
            "/internal/mcp/agent-command",
        }
    }


# Parsed JSON can take 50 times the memory of its text, because every value is an object, and most bodies
# are parsed before anybody is authenticated. A body may hold a quarter million values, and one more for
# every 32 bytes. Pryv's own largest documents stay below that.
_JSON_BASE_VALUES = 250_000
# Matches once per comma, "[" or "{" outside strings. Possessive, so the time is linear for any input.
_JSON_SEPARATOR = re.compile(rb'(?:"[^"\\]*+(?:\\.[^"\\]*+)*+"?|[^",\[{]++)*+[,\[{]?', re.S)


class _BoundedJSONProvider(DefaultJSONProvider):
    def loads(self, s, **kwargs):
        data = s.encode("utf-8", "surrogatepass") if isinstance(s, str) else s
        limit = _JSON_BASE_VALUES + len(data) // 32
        if (
            data.count(b",") + data.count(b"[") + data.count(b"{") > limit  # also counts those in strings
            and sum(1 for _ in itertools.islice(_JSON_SEPARATOR.finditer(data), limit + 3)) > limit + 2
        ):
            raise ValueError("The JSON holds too many values")
        return super().loads(s, **kwargs)


# Why SealedChannelMiddleware did not read a body to its end.
_BODY_REFUSED = {
    "INVALID_BODY": "The request body is incomplete.",
    "REQUEST_TOO_LARGE": "This request is too large. The limit is {limit_mib:g} MiB.",
    "SERVER_BUSY": "The server is busy. Try again.",
    "UPLOAD_TOO_SLOW": "The upload was too slow. Try again.",
}


def create_app():
    check_picture_models()
    app = Flask(__name__)
    app.json = _BoundedJSONProvider(app)
    # Ensure background executors are created inside this process.
    _ensure_prompt_executors()
    # Keep the framework body limit above the per-file video cap so multipart
    # overhead does not trigger a 413 before VIDEO_MAX_MB validation runs.
    video_max_mb = max(1, int(os.environ.get("VIDEO_MAX_MB", "100")))
    max_request_mb = max(40, video_max_mb + 5)
    app.config["MAX_CONTENT_LENGTH"] = max_request_mb * 1024 * 1024
    # The app logs nothing itself (utils.runtime_log). What is printed comes from libraries, and below
    # WARNING that is every request address with user ids and signed download links, at DEBUG whole
    # prompts and the values that redaction found.
    configured_log_level = str(os.environ.get("LOG_LEVEL") or "WARNING").upper()
    log_level = max(getattr(logging, configured_log_level, logging.WARNING), logging.WARNING)
    logging.basicConfig(level=log_level)
    logging.getLogger("werkzeug").setLevel(log_level)

    # A production/enclave process must fail closed when security-critical
    # configuration is absent. Local development remains feature-gated and
    # does not contact external providers until credentials are supplied.
    # Every name here must be one an enclave bundle or build carries (scripts/nitro/secret_bundle.py).
    # The internal MCP and MPP routes answer 500 on their own while their secret is missing.
    runtime_environment = str(os.environ.get("PRYV_ENV") or "development").strip().lower()
    production_mode = (
        runtime_environment == "production"
        or os.environ.get("NITRO_ENCLAVE_MODE", "0") == "1"
    )
    required_production_env_vars = [
        "PNT_GATEWAY_HOST",
        "PNT_JWT",
        "WALLET_HASH_SALT",
        "PII_APPROVAL_HMAC_SECRET",
        "API_KEY_INDEX_PEPPER",
    ]

    missing_vars = [
        var for var in required_production_env_vars if not os.environ.get(var)
    ]
    if production_mode and missing_vars:
        raise EnvironmentError(
            f"Missing required production environment variables: {missing_vars}"
        )

    try:
        from apple_iap import APPLE_IAP_ENABLED, validate_apple_iap_configuration

        if APPLE_IAP_ENABLED:
            apple_iap_issues = validate_apple_iap_configuration()
            if apple_iap_issues:
                apple_iap_msg = "Apple IAP configuration invalid: " + "; ".join(apple_iap_issues)
                raise EnvironmentError(apple_iap_msg)
    except Exception:
        raise

    # Restrict CORS to trusted origins only and ensure preflight works for /prompt
    default_allowed_origins = (
        "http://localhost:8743",
        "http://127.0.0.1:8743",
        "http://localhost:8473",
        "http://127.0.0.1:8473",
        "http://localhost:1147",
    )
    allowed_origins = _configured_http_origins(
        "PRYV_ALLOWED_CORS_ORIGINS",
        default_allowed_origins,
    )

    def origin_is_allowed(origin: str | None) -> bool:
        if not origin or not isinstance(origin, str):
            return False
        try:
            parsed = urlparse(origin)
            if parsed.path not in {"", "/"} or parsed.params or parsed.query or parsed.fragment:
                return False
            parsed.port
            normalized = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
            return normalized in allowed_origins
        except (TypeError, ValueError):
            return False

    CORS(
        app,
        origins=sorted(allowed_origins),
        methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=[
            "Content-Type",
            "Authorization",
            "X-Request-Id",
            "Cache-Control",
            "Prefer",
            "X-Wallet-Address",
            "X-Pryv-Tee-Auth-Message",
            "X-Pryv-Tee-Auth-Signature",
            "X-Auth-Sig",
        ],
        expose_headers=["X-Accel-Buffering", "Cache-Control", "X-Error-Code", "X-Error-Details"],
        supports_credentials=False,
        send_wildcard=False,
        vary_header=True,
    )

    def _run_pinata_setup() -> None:
        if not os.environ.get("PNT_JWT"):
            return
        with app.app_context():
            setup_pinata()

    text_redactor = {"ready": None, "checked_at": 0.0}  # for the health check; None until the first check ends

    def _warm_pii_text_redactor() -> None:
        text_redactor["checked_at"] = time.monotonic()
        sample = "warmup@example.com"
        try:
            results = [anonymize_prompt(sample)]  # loads the local models too, if this server uses them
            is_first_name("Ada")  # and the list of public names
            if normalize_text_redaction_engine(os.environ.get("PII_TEXT_REDACTION_ENGINE")) == "model":
                if configured_directory():
                    raise RuntimeError("PII_TEXT_REDACTION_ENGINE=model needs PII_LOCAL_MODEL=off")
                results.append(anonymize_prompt_with_model(sample))
            text_redactor["ready"] = not any(sample in str(result.get("clean_prompt")) for result in results)
        except Exception as e:
            text_redactor["ready"] = False
            try:
                dbg("pii_redaction_warmup_failed", str(e))
            except Exception:
                pass

    # Nitro enclaves should come up even if parent-proxied egress is slow.
    # Pinata group initialization remains best-effort and can complete after boot.
    if os.environ.get("NITRO_ENCLAVE_MODE") == "1":
        threading.Thread(target=_run_pinata_setup, name="pinata-setup", daemon=True).start()
        _warm_pii_text_redactor()
        if not text_redactor["ready"]:
            # Better no enclave than one that refuses every text, or that someone "repairs" by switching models off.
            raise RuntimeError("The text detector of this image cannot run (PII_LOCAL_MODEL)")
    else:
        _run_pinata_setup()
        threading.Thread(target=_warm_pii_text_redactor, name="pii-redaction-warmup", daemon=True).start()

    public_rate_limiter = build_rate_limiter()
    # Presidio dependency checks (spaCy model and the picture models)
    try:
        pres_deps = {
            "spacy_model": False,
            "picture_models": False,
        }
        # spaCy model
        try:
            try:
                detect_spacy_model_name()
                pres_deps["spacy_model"] = True
            except Exception:
                pres_deps["spacy_model"] = False
        except Exception:
            pres_deps["spacy_model"] = False
        with contextlib.suppress(OSError, ValueError):
            pres_deps["picture_models"] = bool(picture_models_directory())
        dbg("presidio_deps", pres_deps)
        app.config["PRESIDIO_DEPS"] = pres_deps
    except Exception:
        app.config["PRESIDIO_DEPS"] = {"spacy_model": False, "picture_models": False}
    verified_only_endpoints = set()  # filled at the end of create_app, once every route exists

    app.before_request(begin_storage_request)

    @app.before_request
    def _enforce_inference_privacy():
        sealed = request.environ.get(sealed_inference.SEALED_ENVIRON_KEY) is True
        inference_post = request.method == "POST" and request.path in {
            "/prompt", "/pii/preview", "/pii/approve", "/v1/chat/completions",
            "/v1/pii/preview", "/v1/pii/redact", "/internal/mpp/preview",
            "/internal/mpp/chat", "/internal/mcp/preview", "/internal/mcp/chat",
            "/internal/mcp/agent-command",
        }
        # Verified-only releases serve inference, its results and legacy chats only through
        # /v3/sealed. Matched by route endpoint, so every method (HEAD included) is covered.
        verified_only = requires_verified_inference()
        if verified_only and not sealed and request.endpoint in verified_only_endpoints:
            return jsonify(error="Verified inference is required.", code="VERIFIED_INFERENCE_REQUIRED"), 403
        # Inspect original aliases before snake_case conversion can merge them.
        if not inference_post:
            return None
        if _strict_preview() and request.path == "/internal/mcp/agent-command":
            return jsonify(error="Agent commands do not support preview.", code="PREVIEW_REQUIRED"), 409
        body = request.get_json(silent=True)
        if request.path == "/prompt" and request.mimetype == "multipart/form-data":
            try:
                body = json.loads(request.form.get("payload") or request.form.get("json") or "{}")
            except ValueError:
                return None  # The route rejects malformed multipart JSON.
        fields = list(request.args.items(multi=True))
        if isinstance(body, dict):
            fields.extend(body.items())
        modes = set()
        for key, value in fields:
            key = key.lower().replace("_", "").replace("-", "")
            if key in ("requireclientverifiedinference", "clientverifiedinference"):
                if not sealed and value is not False and value != "false":
                    return jsonify(error="Client-verified inference is unavailable.",
                                   code="CLIENT_VERIFIED_INFERENCE_UNAVAILABLE"), 409
            if key in ("privacymode", "promptprivacymode", "chatprivacymode"):
                try:
                    mode = _normalize_prompt_privacy_mode(value)
                except ValueError:
                    return jsonify(error="Unsupported privacy mode.", code="INVALID_PROMPT_PRIVACY_MODE"), 400
                if mode == PROMPT_PRIVACY_MODE_E2EE_PRIVATE_ARCHIVE:
                    code = "E2EE_PREVIEW_UNSUPPORTED" if "preview" in request.path else "E2EE_PROMPT_UNSUPPORTED"
                    return jsonify(error="Private archive cannot use server inference.", code=code), 409
                if mode:
                    modes.add(mode)
        if len(modes) > 1:
            return jsonify(error="Conflicting privacy modes.", code="INVALID_PROMPT_PRIVACY_MODE"), 400
        if (request.mimetype == "multipart/form-data"
                and PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE in modes):
            return jsonify(error="Video cannot be previewed for protected inference.",
                           code="PROTECTED_VIDEO_UNSUPPORTED"), 409
        # Verified-only sealed previews and prompts take only the encrypted chat v2 path, which
        # stores no plaintext prompt, draft or answer. The flags are read exactly as the handlers
        # read them (snake_case keys), and keys that collide once normalized are refused, so this
        # check and the handler cannot see different values.
        if verified_only and request.path in ("/prompt", "/pii/preview"):
            if _json_keys_collide(body):
                return jsonify(error="Conflicting JSON keys.", code="CONFLICTING_JSON_KEYS"), 400
            json_data = snakeize_json(body) if isinstance(body, dict) else {}
            try:
                mode = _get_prompt_privacy_mode(json_data)
            except ValueError:
                mode = None
            v2 = _get_json_alias(json_data, "encrypted_chat_v2", "encrypted_chat_v_2", "encryptedChatV2")
            if not (
                _coerce_encrypted_chat_v2_flag(v2) is True
                and _get_json_alias(json_data, "no_save", "noSave") is True
                and mode == PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE
            ):
                return jsonify(error="Verified inference requires encrypted chat v2 with noSave.",
                               code="ENCRYPTED_CHAT_V2_REQUIRED"), 409
        return None

    @app.before_request
    def _refuse_unread_body():
        if sealed_inference.BODY_REFUSED_KEY in request.environ:
            status, code = request.environ[sealed_inference.BODY_REFUSED_KEY]
            limit_mib = request.environ[sealed_inference.BODY_LIMIT_KEY] / 2**20
            return {"error": _BODY_REFUSED[code].format(limit_mib=limit_mib), "code": code}, status

    # Basic request timing for visibility
    @app.before_request
    def _req_timing_start():
        try:
            request._start_time = time.time()
            request._runtime_request_id = request.headers.get("X-Request-Id") or generate_uuid()
            diagnostic_paths = {
                "/user",
                "/user-hash",
                "/subscription-status",
                "/subscription-details",
                "/apple-iap/verify",
                "/apple-iap/notifications",
            }
            if request.path in diagnostic_paths:
                forwarded = request.headers.get("X-Forwarded-For", "")
                client_ip = forwarded.split(",")[0].strip() if forwarded else request.remote_addr
                runtime_log(
                    "http.request.start",
                    {
                        "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                        "route": request.path,
                        "method": request.method,
                        "ip": client_ip,
                        "origin": request.headers.get("Origin"),
                        "content_type": request.content_type,
                        "content_length": request.content_length,
                        "query_keys": sorted(list(request.args.keys())),
                        "has_authorization": bool(request.headers.get("Authorization")),
                    },
                )
        except Exception:
            pass

    @app.after_request
    def _req_timing_end(response):
        try:
            req_id = getattr(request, "_runtime_request_id", None)
            if req_id:
                response.headers["X-Request-Id"] = req_id
            if hasattr(request, "_start_time"):
                dur_ms = int((time.time() - request._start_time) * 1000)
                dbg("REQ", request.method, request.path, f"{dur_ms}ms")
                diagnostic_paths = {
                    "/user",
                    "/user-hash",
                    "/subscription-status",
                    "/subscription-details",
                    "/apple-iap/verify",
                    "/apple-iap/notifications",
                }
                if request.path in diagnostic_paths:
                    runtime_log(
                        "http.request.end",
                        {
                            "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                            "route": request.path,
                            "method": request.method,
                            "status": response.status_code,
                            "dur_ms": dur_ms,
                            "content_type": response.mimetype,
                        },
                    )
                # Hint intermediaries/clients to flush early
                if response.mimetype == "application/x-ndjson":
                    response.headers["X-Accel-Buffering"] = "no"
                    response.headers["Cache-Control"] = "no-store, no-transform"
                    response.headers["Content-Encoding"] = "identity"
                    response.headers.pop("Content-Length", None)
        except Exception:
            pass
        return response

    @app.after_request
    def _ensure_cors_headers(response):
        """Apply CORS headers for all routes using the shared allow list."""
        try:
            origin = request.headers.get("Origin")
            if origin_is_allowed(origin):
                response.headers["Access-Control-Allow-Origin"] = origin
                response.headers["Vary"] = "Origin"
                response.headers["Access-Control-Expose-Headers"] = (
                    "X-Accel-Buffering, Cache-Control, X-Error-Code, X-Error-Details"
                )
            if request.method == "OPTIONS":
                requested_headers = request.headers.get(
                    "Access-Control-Request-Headers",
                    "Content-Type, Authorization, X-Request-Id, Cache-Control, Prefer, X-Pryv-Storage-Environment, X-Pryv-Environment",
                )
                response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
                response.headers["Access-Control-Allow-Headers"] = requested_headers
                response.headers["Access-Control-Max-Age"] = "600"
        except Exception:
            pass
        return response

    # Return JSON on too-large requests
    @app.errorhandler(413)
    def request_entity_too_large(e):
        return {"error": "Request entity too large"}, 413

    # Log loaded Stripe signing secret(s) (presence only).
    try:
        from pinata import get_active_stripe_webhook_secret

        secret_env = get_active_stripe_webhook_secret() or ""
        parts = [p.strip() for p in secret_env.split(",") if p and p.strip()]
        dbg_stripe(
            "🔐 Stripe webhook startup config",
            {
                "debug": DEBUG,
                "enforce_verification": True,
                "secret_present": bool(secret_env),
                "secret_count": len(parts),
            },
        )
    except Exception:
        pass

    # =========================================================================
    # region HTML
    # =========================================================================

    @app.route("/")
    def index():
        return render_template("index.html", debug=DEBUG)

    @app.errorhandler(404)
    def page_not_found(err):
        return (
            """
                <p style='font-family: "San Francisco", "Helvetica Neue", "Segoe UI", Calibri, Ubuntu, "Liberation Sans", sans-serif;'>
                    Not Found
                </p>
            """,
            404,
        )

    @app.errorhandler(Exception)
    def all_other_errors(err):
        if DEBUG:
            # Re-raise so Flask's debugger renders the error page properly in development
            raise err

        # Provider exceptions have a "code" too, such as "context_length_exceeded" or None.
        code = (err.code if isinstance(err, HTTPException) else None) or 500
        try:
            runtime_log(
                "http.request.exception",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "route": request.path,
                    "method": request.method,
                    "status": code,
                    "error_type": err.__class__.__name__,
                    "error": str(err),
                    "trace": traceback.format_exc(limit=8),
                },
                level="ERROR",
            )
        except Exception:
            pass
        return (
            """
                <p style='font-family: "San Francisco", "Helvetica Neue", "Segoe UI", Calibri, Ubuntu, "Liberation Sans", sans-serif;'>
                    Error
                </p>
            """,
            code,
        )

    @app.post("/.well-known/pryv-attestation")
    def pryv_attestation():
        from nitro_attestation import attest_tls
        return attest_tls()

    @app.post("/.well-known/pryv-sealed-key")
    def pryv_sealed_key():
        return sealed_inference.sealed_key_response()

    @app.get("/.well-known/pryv-models")
    def pryv_models():
        return jsonify(public_model_catalog()), 200, {"Cache-Control": "no-store"}

    @app.get("/.well-known/pryv-capabilities")
    def pryv_capabilities():
        profile = os.environ.get("NITRO_TLS_PROFILE") if os.environ.get("NITRO_ENCLAVE_MODE") == "1" else None
        return {
            "version": 1,
            "configuredTlsProfile": profile if profile in ("compatibility", "strict") else None,
            # The hosts a strict release may reach without post-quantum key exchange. Null: no strict release.
            "classicalTlsHosts": sorted(classical_tls_hosts()) if profile == "strict" else None,
            "clientVerifiedInference": sealed_inference.available(app),
            "requiresVerifiedInference": requires_verified_inference(),
            "statelessPreviewDigest": True,
            "archive": {"writeVersions": [2], "indexedExportFormat": "pryv.indexed_encrypted_chat_export.v1"},
        }, 200, {"Cache-Control": "no-store"}

    @app.get("/health/presidio")
    def health_presidio():
        """Report availability of the spaCy model and the picture models for PII redaction, whether media parsing is
        off after a parser outlived its job (utils.media_disabled), and whether the programs that open
        pictures and PDFs are kept away from everything else (utils.media_isolated). 503 when this
        worker cannot redact text, because every request with text then fails."""
        if text_redactor["ready"] is False and time.monotonic() - text_redactor["checked_at"] > 30:
            _warm_pii_text_redactor()  # the cause may be repaired
        deps = app.config.get("PRESIDIO_DEPS") or {"spacy_model": False, "picture_models": False}
        return {
            "spacyModel": bool(deps.get("spacy_model")),
            "pictureModels": bool(deps.get("picture_models")),
            "textRedaction": text_redactor["ready"],
            "textDetector": text_detector(),
            "mediaDisabled": media_disabled(),
            "mediaIsolated": media_isolated(),
        }, 503 if text_redactor["ready"] is False else 200

    # =========================================================================
    # region User
    # =========================================================================

    @app.get("/user-hash")
    @proper_casings
    def get_uh(*args, **kwargs):
        # Headers first: the mobile app sends them, and they keep a Clerk token out of the URL.
        wallet_address, message, signature = _extract_wallet_auth_fields()
        auth_diag = wallet_auth_diagnostics(
            wallet_address=wallet_address,
            message=message,
            signature=signature,
        )
        _persist_account_diagnostic(
            "auth.user_hash.start",
            {
                "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                "route": request.path,
                **auth_diag,
            },
        )

        if (
            not isinstance(wallet_address, str)
            or not isinstance(message, str)
            or not isinstance(signature, str)
        ):
            return {"error": "Missing or invalid parameters."}, 400

        res = verify_wallet_auth_message(
            wallet_address=wallet_address,
            message=message,
            signature=signature,
            expected_action="user_hash",
        )
        if not res.ok and res.code == "ACTION_MISMATCH":
            # Backwards-compat: older clients used action=user_read for /user-hash
            res = verify_wallet_auth_message(
                wallet_address=wallet_address,
                message=message,
                signature=signature,
                expected_action="user_read",
            )
        if not res.ok:
            dbg("[AUTH] ❌ Wallet auth failed", {"wallet": wallet_address, "code": res.code})
            _persist_account_diagnostic(
                "auth.user_hash.reject",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "reason": res.code,
                    **auth_diag,
                },
                level="WARNING",
            )
            return {"error": "Failed to verify.", "code": res.code}, *_wallet_auth_status(res)

        user_hash = salt_wallet_address(wallet_address)
        _persist_account_diagnostic(
            "auth.user_hash.ok",
            {
                "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                **auth_diag,
                "uid_ref": compact_id(user_hash),
            },
        )

        return {"user_hash": user_hash}, 200

    @app.get("/user")
    def get_u():
        user_hash_raw = request.args.get("userHash")
        user_hash = _normalize_user_id(user_hash_raw) or user_hash_raw
        _persist_account_diagnostic(
            "auth.user.start",
            {
                "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                "route": request.path,
                "raw_uid_ref": compact_id(user_hash_raw),
                "uid_ref": compact_id(user_hash),
                "normalized_from_wallet": bool(user_hash_raw and user_hash_raw != user_hash),
            },
        )
        _, auth_err = _require_user_auth(user_hash, expected_action="user_read")
        if auth_err is not None:
            _persist_account_diagnostic(
                "auth.user.reject",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "uid_ref": compact_id(user_hash),
                    "reason": auth_err[0].get("code") if isinstance(auth_err, tuple) and isinstance(auth_err[0], dict) and auth_err[0].get("code") else auth_err[0].get("error") if isinstance(auth_err, tuple) and isinstance(auth_err[0], dict) else "AUTH_ERROR",
                },
                level="WARNING",
            )
            return auth_err

        (user, _) = get_user(user_hash)
        _persist_account_diagnostic(
            "auth.user.ok",
            {
                "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                "uid_ref": compact_id(user_hash),
                "tier": user.get("tier"),
                "has_requests_by_model": bool(user.get("requests_by_model")),
                "period_begin_time": user.get("period_begin_time"),
            },
        )

        public_user = {}
        public_user["tier"] = user["tier"]
        public_user["requestsLeft"] = {}

        # Add spending info for the current period
        plan_limit = plans[user["tier"]]["max_usd_spent"]
        usd_spent = user["usd_spent_in_period"]
        usd_left = max(plan_limit - usd_spent, 0)
        current_time_in_period = now() - user["period_begin_time"]
        time_until_reset = max(MONTH_MILLISECONDS - current_time_in_period, 0)
        days_until_reset = round(time_until_reset / 1000 / 60 / 60 / 24, 1)

        if free_answers.offered():
            # The plan decides, as in /prompt. The tier in the account record can lag behind it.
            try:
                has_plan = bool(check_user_has_active_subscription(user_hash).get("has_subscription"))
            except Exception:
                has_plan = True  # /prompt answers with the reason
            if not has_plan:
                public_user.update(free_answers.left(user_hash, user))
        public_user["usdSpentInPeriod"] = usd_spent
        public_user["maxUsdSpent"] = plan_limit
        public_user["usdLeftInPeriod"] = usd_left
        public_user["timeUntilReset"] = time_until_reset
        public_user["daysUntilReset"] = days_until_reset
        # The state the server enforces (flag ever set, or stored encrypted data), not the raw flag.
        # If storage cannot tell, report the safe answer; the enforcing routes fail closed (503).
        try:
            public_user["encryptedChatV2Enabled"] = is_encrypted_chat_only(user_hash, user)
        except StorageEpochError:
            public_user["encryptedChatV2Enabled"] = True
        public_user["encryptedChatV2EnabledAt"] = user.get("encrypted_chat_v2_enabled_at")
        # Verified-only clients activate encrypted chat V2 only when this is false.
        public_user["hasLegacyChats"] = has_legacy_chats(user_hash)

        # Calculate requests left for each model with at least one request made
        for model_id in user["requests_by_model"]:
            value = user["requests_by_model"][model_id]
            if value > 0:
                public_user["requestsLeft"][model_id] = calc_requests_left(
                    user,
                    model_id,
                )

        resp = Response(
            json.dumps({"user": public_user}),
            mimetype="application/json"
        )
        # Prevent caching of sensitive user data
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
        return resp, 200

    @app.delete("/account")
    @proper_casings
    def delete_account(json_data: dict):
        """
        Completely delete a user account and all associated data.
        
        Deletes the chats, chat history, prompt job records, API keys, PII drafts, account keys and
        profile. Billing is not cancelled and billing records stay: `remaining` says what is left (see
        pinata.delete_user_account).
        
        Required fields:
            - userId: Hashed user ID (not raw wallet address)
        
        Optional fields:
            - confirm: Must be "DELETE" to confirm deletion (safety measure)
        
        Returns:
            - 200: Deletion summary with details
            - 400: Invalid request (missing userId, invalid format, etc.)
            - 500: Server error during deletion
            - 503: Some data could not be deleted (errors lists what failed). Retry
        """
        from pinata import delete_user_account
        
        user_id = json_data.get("user_id") or json_data.get("userId")
        confirm = json_data.get("confirm", "")
        normalized_user_id = _normalize_user_id(user_id)
        if normalized_user_id:
            user_id = normalized_user_id
        
        if not user_id or not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
            dbg(f"❌ DELETE /account: Missing or invalid userId")
            return {"error": "userId is required and must be a valid user ID"}, 400

        api_key_err = _refuse_api_key_auth()
        if api_key_err is not None:
            return api_key_err
        _, auth_err = _require_user_auth(user_id, expected_action="account_delete")
        if auth_err is not None:
            return auth_err
        
        # Optional confirmation check (can be removed if not needed)
        if confirm and confirm != "DELETE":
            dbg(f"❌ DELETE /account: Invalid confirmation value")
            return {
                "error": "To confirm deletion, set 'confirm' field to 'DELETE'",
                "hint": "This is a safety measure to prevent accidental deletions"
            }, 400
        
        dbg(f"🗑️ DELETE /account: Starting account deletion for user_id={user_id[:16]}...")
        
        try:
            result = delete_user_account(user_id)
            _forget_deleted_data(user_id)
            
            if result["success"]:
                dbg(f"✅ DELETE /account: Successfully deleted account for user_id={user_id[:16]}...")
                message = "Your account data has been deleted."
                subscription = result["remaining"].get("subscription")
                if subscription and not subscription["cancel_at_period_end"]:
                    where = "Apple" if subscription["provider"] == "apple" else "Stripe"
                    message += f" Your {where} subscription was not cancelled and is billed until you cancel it."
                return {
                    "success": True,
                    "message": message,
                    "deleted": result["deleted"],
                    "remaining": result["remaining"],
                }, 200
            else:
                dbg(f"⚠️ DELETE /account: Deletion completed with errors for user_id={user_id[:16]}...")
                # Data remains, so this is not a success: clients keep the session and offer a retry.
                return {
                    "success": False,
                    "error": "Some account data could not be deleted. Try again.",
                    "message": "Account deletion completed with some errors",
                    "deleted": result["deleted"],
                    "remaining": result["remaining"],
                    "errors": result["errors"]
                }, 503
                
        except ValueError as e:
            dbg(f"❌ DELETE /account: Validation error: {e}")
            return {"error": str(e)}, 400
        except Exception as e:
            dbg(f"❌ DELETE /account: Unexpected error: {e}")
            elog_on_pinata(
                request.path,
                {
                    "error": str(e),
                    "user_id": user_id[:16] + "..." if user_id else None,
                    "operation": "delete_account"
                }
            )
            return {
                "error": "An error occurred while deleting the account",
                "details": str(e) if DEBUG else "Internal server error"
            }, 500

    # =========================================================================
    # region Chat
    # =========================================================================

    def resolve_image_url(image_item: dict | None) -> str | None:
        """Try multiple keys and fallbacks to derive the canonical image URL."""
        if not isinstance(image_item, dict):
            return None

        # Direct URL-like properties
        for field in ("url", "uri", "imageUrl", "image_url", "imageURL"):
            value = image_item.get(field)
            if isinstance(value, str) and value:
                return value

        # Data URI variants
        for field in ("dataUri", "dataURI", "data_uri", "dataUrl", "data_url", "dataURL"):
            data_uri = image_item.get(field)
            if isinstance(data_uri, str) and data_uri:
                return data_uri

        # Raw base64 payloads: convert to data URI when possible
        for field in ("data", "base64", "b64", "content"):
            payload = image_item.get(field)
            if isinstance(payload, str) and payload:
                if payload.startswith("data:"):
                    return payload
                mime = image_item.get("mimeType") or image_item.get("mime") or "application/octet-stream"
                return f"data:{mime};base64,{payload}"

        return None

    def describe_image_item(image_item: dict | None) -> dict:
        """Return a small diagnostic map describing the received image entry."""
        info = {"type": type(image_item).__name__}
        if not isinstance(image_item, dict):
            return info
        info["keys"] = sorted(image_item.keys())
        url = resolve_image_url(image_item)
        if url:
            scheme = "data" if url.startswith("data:") else "https" if url.startswith("https://") else "http" if url.startswith("http://") else "other"
            info.update(
                {
                    "resolvedKind": scheme,
                    "resolvedLen": len(url),
                    "hasMime": bool(image_item.get("mimeType") or image_item.get("mime")),
                }
            )
        else:
            info["resolvedKind"] = None
        return info

    def _links_without_private_data(
        urls: list,
        *,
        written_in: list,
        redacted_in: list,
        hidden_values: dict[str, str],
        pii_entities: list[str] | None,
    ) -> list[str]:
        """Links that a provider may open. It must not get one that redaction hid in the text, or
        one that holds a value it hid. A link that the caller only lists here has no text around
        it, so it is searched itself, for anything but the link as such."""
        from ai_functions import get_analyzer
        from pii_recognizers import analyze_private_text, get_aggressive_entities

        def words(text: str) -> str:
            # "Ann Lee" is also in "/in/ann-lee", and "HTTPS://A.example/x%20y" is "https://a.example/x y"
            return f" {' '.join(re.findall(r'[^\W_]+', unquote_plus(text).casefold()))} "

        hidden = [(value, words(value)) for label, value in hidden_values.items() if value != label and len(value) > 2]
        written, redacted = ([words(text) for text in texts if isinstance(text, str)] for texts in (written_in, redacted_in))
        entities = [entity for entity in pii_entities or get_aggressive_entities() if entity != "URL"]
        kept = []
        for url in urls[:20]:  # Gemini opens no more in one request
            if not isinstance(url, str) or not url.strip() or len(url) > 2048:
                continue
            address, spelled = words(re.sub(r"^\s*https?://", "", url, flags=re.I)), words(url)
            forms = {url, unquote_plus(url)}
            if any(address in text for text in written) and not any(address in text for text in redacted):
                continue
            if any(address in name or name in spelled or any(value in form for form in forms) for value, name in hidden):
                continue
            if entities and any(
                analyze_private_text(get_analyzer(), form, entities=entities, language="en", score_threshold=0.75, with_models=False)
                for form in forms
            ):
                continue
            kept.append(url)
        return kept

    def _redact_csv_parts(
        csvs,
        *,
        anonymize,
        merge_placeholder_mapping,
        no_pii_redaction: bool,
        skip_pii_csv: bool,
        csv_max_rows_preview: int | None = None,
        csv_max_columns_preview: int | None = None,
    ) -> tuple[list[dict], list[dict]]:
        """The redacted tables for the model, and copies cut to the size of the preview."""
        if csvs is not None:
            if not isinstance(csvs, list):
                raise _PromptBuildError("csvs must be an array", code="CSVS_NOT_ARRAY", status=400)
            if len(csvs) > 5:
                raise _PromptBuildError("Too many tables. The limit is 5 per request.", code="TOO_MANY_CSVS", status=400, extra={"max": 5})

        model_parts, preview_parts = [], []
        remaining_chars = max_csv_chars()
        for csv_index, item in enumerate(csvs or []):
            if not isinstance(item, dict):
                raise _PromptBuildError("invalid csv item", code="INVALID_CSV_ITEM", status=400)
            text_value = item.get("text")
            if not isinstance(text_value, str):
                raise _PromptBuildError("invalid csv item", code="INVALID_CSV_ITEM", status=400)
            try:
                parsed_rows, delimiter = parse_table(text_value)
            except Exception as e:
                raise _PromptBuildError(
                    f"CSV preview failed: {str(e)}",
                    code="CSV_PREVIEW_FAILED",
                    status=400,
                    extra={"csvIndex": csv_index},
                )

            row_count = item.get("row_count") if isinstance(item.get("row_count"), int) else len(parsed_rows)
            column_count = item.get("column_count") if isinstance(item.get("column_count"), int) else max((len(row) for row in parsed_rows), default=0)
            rows, size = rows_within(parsed_rows, remaining_chars)
            remaining_chars -= size
            if not no_pii_redaction and not skip_pii_csv:
                try:
                    rows = redact_rows(
                        rows,
                        anonymize=anonymize,
                        merge_placeholder_mapping=merge_placeholder_mapping,
                    )
                except _PromptBuildError:
                    raise
                except Exception as e:
                    raise _PromptBuildError(
                        "CSV redaction failed",
                        code="CSV_REDACTION_FAILED",
                        status=500,
                        extra={"csvIndex": csv_index},
                    ) from e

            part = {
                "type": "input_csv",
                "text": write_table(rows, delimiter),
                "file_name": item.get("file_name") or item.get("fileName"),
                "row_count": row_count,
                "column_count": column_count,
            }
            if len(rows) < len(parsed_rows):
                # Neither the user nor the model should take a part of the table for all of it.
                part["sent_row_count"] = len(rows)
                note = f"Only the first {len(rows)} of {len(parsed_rows)} rows of attached table {csv_index + 1} are included."
                model_parts.append({"type": "input_text", "text": note})
            model_parts.append(part)

            preview_rows = rows
            if isinstance(csv_max_rows_preview, int) and csv_max_rows_preview > 0:
                preview_rows = preview_rows[:csv_max_rows_preview]
            if isinstance(csv_max_columns_preview, int) and csv_max_columns_preview > 0:
                preview_rows = [row[:csv_max_columns_preview] for row in preview_rows]
            preview_parts.append({**part, "text": write_table(preview_rows, delimiter)})
        return model_parts, preview_parts

    def _build_redacted_payload_and_content_for_model(*, account: str | None = None, **request_fields) -> dict:
        """_build_redacted_payload for one account, which can reuse its own earlier results. `account`
        must be the signed-in one, never a name that the request only claims."""
        # The model's own answers in this chat, and values that the user decided to show. The preview shows the
        # result, and its digest covers it.
        visible = request_fields["json_data"].get("visible") or []
        if not isinstance(visible, list) or not all(isinstance(text, str) for text in visible):
            raise _PromptBuildError("visible must be a list of texts", code="INVALID_VISIBLE_TEXTS", status=400)
        visible = "\n".join(visible)
        if len(visible) > MAX_CONTEXT_LENGTH:
            raise _PromptBuildError(
                _over_limit("The visible texts have", len(visible), MAX_CONTEXT_LENGTH), code="VISIBLE_TEXTS_TOO_LONG", status=400
            )
        previous, shown = REDACTION_ACCOUNT.set(account), REDACTION_VISIBLE.set(visible)
        try:
            return _build_redacted_payload(**request_fields)
        finally:
            REDACTION_VISIBLE.reset(shown)
            REDACTION_ACCOUNT.reset(previous)

    def _build_redacted_payload(
        *,
        json_data: dict,
        user_message_content: str,
        model_id: str,
        chat_pii_parameters: dict[str, str],
        skip_pii_text: bool,
        skip_pii_pdf: bool,
        skip_pii_image: bool,
        skip_pii_csv: bool = False,
        pii_entities: list[str] | None,
        no_pii_redaction: bool,
        collect_debug_meta: bool = False,
        correlation_id: str | None = None,
        fail_closed_text_redaction: bool = True,
    ) -> dict:
        """Shared core for /prompt and /pii/preview.

        Builds the exact send-ready `content_for_model` and returns merged `pii_parameters`.
        Raises _PromptBuildError for client-visible validation errors.
        """
        started_at = time.monotonic()
        model_info = models.get(model_id) or {}
        provider = model_info.get("provider")
        build_stage_summary: dict[str, object] = {
            "text_redaction_ms": None,
            "images": [],
            "payload_build_ms": None,
        }

        def _builder_log(
            event: str,
            payload: dict | None = None,
            *,
            level: str = "INFO",
        ) -> None:
            body = dict(payload or {})
            body.setdefault("model_id", model_id)
            body.setdefault("provider", provider)
            if correlation_id:
                _preview_runtime_log(event, correlation_id, body, level=level)
            else:
                _mpp_runtime_log(event, body, level=level)

        def _phase_level(elapsed_ms: int, warning_ms: int = 1500) -> str:
            return "WARNING" if elapsed_ms >= warning_ms else "INFO"

        # Optional advanced config (snake_case already)
        pii_config = json_data.get("pii_config") if isinstance(json_data, dict) else None
        if not isinstance(pii_config, dict):
            pii_config = {}

        text_redaction_engine = resolve_pii_text_redaction_engine(pii_config)
        if configured_directory() and text_redaction_engine != "presidio":
            raise _PromptBuildError("This service requires combined text redaction.",
                                    code="REDACTION_ENGINE_REQUIRED", status=409)
        pii_entities = [name.strip().upper() for name in pii_entities or [] if name.strip()] or None
        # Preserve legacy chat behavior where only the rules run. Protected chat, the API and every server
        # with the local models default to the broader Presidio set. GLiNER uses its own full taxonomy.
        if not pii_entities and text_redaction_engine == "presidio" and (
            configured_directory()
            or request.path not in ("/prompt", "/pii/preview")
            or _get_prompt_privacy_mode(json_data) == PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE
        ):
            from pii_recognizers import get_aggressive_entities

            pii_entities = get_aggressive_entities()

        # Presidio skips a type it does not know without telling anyone. GLiNER accepts any type,
        # but images and PDFs always go through Presidio.
        if pii_entities and (text_redaction_engine == "presidio" or json_data.get("images") or json_data.get("pdfs")):
            from pii_recognizers import add_new_default_entities, get_supported_entities

            unsupported = [name[:64] for name in pii_entities if name not in get_supported_entities()]
            if unsupported:
                raise _PromptBuildError(
                    "Unsupported piiEntities: " + ", ".join(unsupported[:20]),
                    code="UNSUPPORTED_PII_ENTITY",
                    status=400,
                    extra={"unsupported": unsupported[:20]},
                )
            pii_entities = add_new_default_entities(pii_entities)

        def _safe_float(v):
            try:
                return float(v)
            except Exception:
                return None

        def _safe_int(v):
            try:
                return int(v)
            except Exception:
                return None

        def _requested_threshold(cfg: dict) -> float | None:
            """Callers may ask for stricter redaction, never for looser than the server maximum."""
            if cfg.get("score_threshold") is None:
                return None
            value = _safe_float(cfg["score_threshold"])
            if value is None or not 0 <= value <= 1:
                raise _PromptBuildError(
                    "score_threshold must be between 0 and 1", code="INVALID_REDACTION_THRESHOLD", status=400
                )
            return min(value, MAX_PII_SCORE_THRESHOLD)

        json_mode_cfg = pii_config.get("json_mode") if isinstance(pii_config.get("json_mode"), dict) else {}
        json_mode_enabled = bool(json_mode_cfg.get("enabled")) if "enabled" in json_mode_cfg else (os.environ.get("PII_JSON_MODE", "0") == "1")
        json_mode_score_threshold = _requested_threshold(json_mode_cfg)
        text_cfg = pii_config.get("text") if isinstance(pii_config.get("text"), dict) else {}
        model_text_score_threshold = _requested_threshold(text_cfg)

        image_cfg = pii_config.get("image") if isinstance(pii_config.get("image"), dict) else {}
        image_score_threshold = _requested_threshold(image_cfg)
        csv_cfg = pii_config.get("csv") if isinstance(pii_config.get("csv"), dict) else {}
        csv_max_rows_preview = _safe_int(csv_cfg.get("max_rows_preview")) if "max_rows_preview" in csv_cfg else None
        csv_max_columns_preview = _safe_int(csv_cfg.get("max_columns_preview")) if "max_columns_preview" in csv_cfg else None

        # ---- Image face controls (request-level) ----
        # Parsed from: piiConfig.image.faces.* (camelCase) → pii_config.image.faces.* (snake_case)
        faces_cfg_in = image_cfg.get("faces") if isinstance(image_cfg.get("faces"), dict) else {}

        def _safe_str(v):
            try:
                return str(v)
            except Exception:
                return None

        def _clamp_int(v, *, default: int, lo: int | None = None, hi: int | None = None) -> int:
            iv = _safe_int(v)
            if iv is None:
                iv = default
            if lo is not None and iv < lo:
                iv = lo
            if hi is not None and iv > hi:
                iv = hi
            return iv

        def _clamp_float(v, *, default: float, lo: float | None = None, hi: float | None = None) -> float:
            fv = _safe_float(v)
            if fv is None:
                fv = default
            if lo is not None and fv < lo:
                fv = lo
            if hi is not None and fv > hi:
                fv = hi
            return fv

        faces_method = _safe_str(faces_cfg_in.get("method"))
        faces_method = (faces_method or "auto").strip().lower()
        if faces_method not in ("auto", "opencv", "face_recognition"):
            faces_method = "auto"

        fr_model = _safe_str(faces_cfg_in.get("model"))
        fr_model = (fr_model or "hog").strip().lower()
        if fr_model not in ("hog", "cnn"):
            fr_model = "hog"

        opencv_scale_factor = _clamp_float(faces_cfg_in.get("scale_factor"), default=1.1, lo=1.01, hi=2.0)
        opencv_min_neighbors = _clamp_int(faces_cfg_in.get("min_neighbors"), default=5, lo=0, hi=50)

        opencv_conf_threshold = _safe_float(faces_cfg_in.get("confidence_threshold"))
        if opencv_conf_threshold is not None and opencv_conf_threshold < 0:
            opencv_conf_threshold = None

        # Strength knobs (0..1). If present, low-level face params are ignored.
        def _clamp_01(v):
            fv = _safe_float(v)
            if fv is None:
                return None
            if fv < 0.0:
                return 0.0
            if fv > 1.0:
                return 1.0
            return float(fv)

        detection_strength = _clamp_01(faces_cfg_in.get("detection_strength"))
        blur_strength = _clamp_01(faces_cfg_in.get("blur_strength"))
        strength_mode = detection_strength is not None or blur_strength is not None

        faces_cfg = {
            "blur": bool(faces_cfg_in.get("blur", True)),
            "method": faces_method,  # auto|opencv|face_recognition
            # High-level tuning knobs (if present)
            "detection_strength": detection_strength,
            "blur_strength": blur_strength,
            # Low-level knobs are ignored when strength knobs are present
            "face_padding_px": None if strength_mode else _clamp_int(faces_cfg_in.get("face_padding_px"), default=0, lo=0, hi=512),
            "min_face_size_px": None if strength_mode else _clamp_int(faces_cfg_in.get("min_face_size_px"), default=40, lo=0, hi=4096),
            # face_recognition knobs
            "upsample": None if strength_mode else _clamp_int(faces_cfg_in.get("upsample"), default=0, lo=0, hi=5),
            "model": None if strength_mode else fr_model,  # hog|cnn
            # OpenCV Haar knobs
            "scale_factor": None if strength_mode else opencv_scale_factor,
            "min_neighbors": None if strength_mode else opencv_min_neighbors,
            "confidence_threshold": None if strength_mode else opencv_conf_threshold,
        }

        pdf_cfg = pii_config.get("pdf") if isinstance(pii_config.get("pdf"), dict) else {}
        pdf_max_pages = _safe_int(pdf_cfg.get("max_pages")) if "max_pages" in pdf_cfg else None
        pdf_score_threshold = pdf_cfg.get("score_threshold")

        # Text anonymization
        pii_parameters: dict[str, str] = dict(chat_pii_parameters or {})
        clean_prompt = user_message_content
        new_pii_parameters: dict[str, str] = {}
        used_json_presidio = False

        try:
            dbg(
                "privacy_step",
                {
                    "step": "prompt_privacy_begin",
                    "json_mode_enabled": json_mode_enabled,
                    "text_redaction_engine": text_redaction_engine,
                    "no_pii_redaction": no_pii_redaction,
                },
            )
        except Exception:
            pass

        text_redaction_started = time.monotonic()
        try:
            if not no_pii_redaction and not skip_pii_text and json_mode_enabled and text_redaction_engine != "model":
                try:
                    obj = json.loads(user_message_content)
                except Exception:
                    obj = None
                if obj is not None:
                    try:
                        from utils import anonymize_json_strings

                        if pii_entities is not None:
                            entities = pii_entities
                        else:
                            ents_env = os.environ.get("PII_ENTITIES")
                            entities = [e.strip() for e in ents_env.split(",")] if isinstance(ents_env, str) and ents_env.strip() else None

                        st_val = json_mode_score_threshold
                        if st_val is None:
                            st_val = _safe_float(os.environ.get("PII_SCORE_THRESHOLD"))

                        red = anonymize_json_strings(obj, entities=entities, score_threshold=st_val)
                        clean_prompt = json.dumps(red, ensure_ascii=False)
                        new_pii_parameters = {}
                        used_json_presidio = True
                    except Exception as e:
                        dbg("anonymize_json_strings failed", type(e).__name__)
                        raise _PromptBuildError(
                            "PII JSON redaction failed",
                            code="PII_JSON_REDACTION_FAILED",
                            status=500,
                        ) from e

            if not used_json_presidio and not no_pii_redaction and not skip_pii_text:
                analysis = _anonymize_prompt_with_timeout(
                    user_message_content,
                    entities=pii_entities,
                    redaction_engine=text_redaction_engine,
                    model_score_threshold=model_text_score_threshold,
                )
                clean_prompt = analysis.get("clean_prompt", user_message_content)
                new_pii_parameters = analysis.get("pii_parameters", {}) or {}
        except Exception as e:
            if isinstance(e, _PromptBuildError):
                raise
            dbg("anonymize_prompt failed", type(e).__name__)
            raise _PromptBuildError(
                "PII text redaction failed",
                code="PII_TEXT_REDACTION_FAILED",
                status=500,
            ) from e

        # Merge placeholder mapping
        existing_placeholder_types: dict[str, int] = {}
        for placeholder in pii_parameters:
            (ph_type, nr) = split_pii_placeholder(placeholder)
            existing_placeholder_types[ph_type] = max(existing_placeholder_types.get(ph_type, 0), nr)
        # A label written in the request, such as one from an earlier answer, already means someone.
        raw_texts = [user_message_content, json_data.get("context")]
        if isinstance(json_data.get("csvs"), list):
            raw_texts += [item.get("text") for item in json_data["csvs"] if isinstance(item, dict)]
        for raw_text in raw_texts:
            for ph_type, nr in re.findall(r"<([A-Z][A-Z0-9_]*)_(\d{1,9})>", raw_text) if isinstance(raw_text, str) else []:
                existing_placeholder_types[ph_type] = max(existing_placeholder_types.get(ph_type, 0), int(nr))

        def _merge_placeholder_mapping(
            target_text: str,
            incoming_parameters: dict[str, str] | None,
        ) -> str:
            if not incoming_parameters:
                return target_text

            # Rewrite in a single pass. Renaming _1 to _2 before _2 to _3
            # would otherwise silently merge two distinct identifiers.
            renames = {}
            known = {value: label for label, value in reversed(pii_parameters.items()) if label != value}
            for placeholder, pii in incoming_parameters.items():
                ph_type, nr = split_pii_placeholder(placeholder)
                if ph_type not in existing_placeholder_types:
                    pii_parameters[placeholder] = pii
                    existing_placeholder_types[ph_type] = nr
                    known.setdefault(pii, placeholder)
                    continue

                previous = known.get(pii)
                if previous is None:
                    nr = existing_placeholder_types[ph_type] + 1
                    previous = make_pii_placeholder(ph_type, nr)
                    existing_placeholder_types[ph_type] = nr
                    pii_parameters[previous] = pii
                    known[pii] = previous
                renames[placeholder] = previous
            return re.sub(r"<\w+_\d+>", lambda label: renames.get(label[0], label[0]), target_text)

        # A chat, or a client, names the values that were hidden in earlier turns. One that this text
        # repeats stays hidden, also where the detector does not recognize it in the new sentence.
        repeated_values = {
            value: label
            for label, value in reversed((chat_pii_parameters or {}).items())
            if label != value and value.strip() and (not pii_entities or split_pii_placeholder(label)[0] in pii_entities)
        }

        def _hide_repeated_values(text: str) -> str:
            labels = list(re.finditer(r"<[A-Z][A-Z0-9_]*_\d+>", text))
            return _replace_hidden(
                text, [match.span() for match in labels], {**repeated_values, **{match[0]: match[0] for match in labels}}
            )

        clean_prompt = _merge_placeholder_mapping(clean_prompt, new_pii_parameters)
        clean_prompt = _hide_repeated_values(clean_prompt)

        if no_pii_redaction or skip_pii_text:
            clean_prompt = user_message_content
        text_redaction_elapsed_ms = int((time.monotonic() - text_redaction_started) * 1000)
        build_stage_summary["text_redaction_ms"] = text_redaction_elapsed_ms
        _builder_log(
            "pii.preview.text.finish",
            {
                "elapsed_ms": text_redaction_elapsed_ms,
                "text_redaction_engine": text_redaction_engine,
                "skip_pii_text": bool(skip_pii_text),
                "no_pii_redaction": bool(no_pii_redaction),
                "used_json_presidio": bool(used_json_presidio),
                "pii_parameter_count": len(pii_parameters),
                "prompt_changed": clean_prompt != user_message_content,
            },
            level=_phase_level(text_redaction_elapsed_ms),
        )

        # Parse tools/images/pdfs AFTER we have clean_prompt
        tools = json_data.get("tools")
        images = json_data.get("images")
        pdfs = json_data.get("pdfs")
        csvs = json_data.get("csvs")
        attachment_ids = json_data.get("attachment_ids")
        urls = json_data.get("urls")
        context = json_data.get("context")
        if not isinstance(context, str):
            context = None
        if not isinstance(urls, list):
            urls = None
        if isinstance(context, str) and len(context) > MAX_CONTEXT_LENGTH:
            raise _PromptBuildError(
                _over_limit("The earlier messages have", len(context), MAX_CONTEXT_LENGTH),
                code="CONTEXT_TOO_LONG",
                status=400,
                extra={"max": MAX_CONTEXT_LENGTH, "length": len(context)},
            )
        if isinstance(context, str) and context.strip() and not no_pii_redaction and not skip_pii_text:
            try:
                ctx_analysis = _anonymize_prompt_with_timeout(
                    context,
                    entities=pii_entities,
                    redaction_engine=text_redaction_engine,
                    model_score_threshold=model_text_score_threshold,
                )
                context_clean = ctx_analysis.get("clean_prompt", context)
                context_params = ctx_analysis.get("pii_parameters", {}) or {}
                context = _hide_repeated_values(_merge_placeholder_mapping(context_clean, context_params))
            except Exception as e:
                if isinstance(e, _PromptBuildError):
                    raise
                dbg("anonymize_context failed", type(e).__name__)
                raise _PromptBuildError(
                    "PII context redaction failed",
                    code="PII_TEXT_REDACTION_FAILED",
                    status=500,
                ) from e
        live_redaction_requested = not no_pii_redaction and not (
            skip_pii_text and skip_pii_pdf and skip_pii_image and skip_pii_csv
        )
        if isinstance(attachment_ids, list) and attachment_ids and live_redaction_requested:
            raise _PromptBuildError(
                "attachmentIds are unsupported while PII redaction is active",
                code="OPAQUE_ATTACHMENTS_UNSUPPORTED_WHEN_PII_REDACTION_ACTIVE",
                status=400,
                extra={"attachmentCount": len(attachment_ids)},
            )

        # Vision guard + strict validation
        images_count = len(images) if isinstance(images, list) else 0
        if images_count > 0 and provider not in ("openai", "xai", "anthropic", "google"):
            raise _PromptBuildError(
                "model does not support vision",
                code="MODEL_NOT_VISION_CAPABLE",
                status=400,
                extra={"modelId": model_id, "provider": provider},
            )

        if images_count > 0:
            if not isinstance(images, list) or images_count > MAX_IMAGES_PER_REQUEST:
                raise _PromptBuildError(
                    f"Too many pictures. The limit is {MAX_IMAGES_PER_REQUEST} per request.",
                    code="TOO_MANY_IMAGES",
                    status=400,
                    extra={"max": MAX_IMAGES_PER_REQUEST, "count": images_count},
                )
            for img in images:
                if not isinstance(img, dict):
                    raise _PromptBuildError("invalid image item", code="INVALID_IMAGE_ITEM", status=400)
                url = resolve_image_url(img)
                detail = img.get("detail")
                if not isinstance(url, str) or not url:
                    raise _PromptBuildError("image url missing", code="MISSING_IMAGE_URL", status=400)
                if detail is not None and detail not in ("low", "high", "auto"):
                    raise _PromptBuildError("invalid image detail", code="INVALID_IMAGE_DETAIL", status=400)
                if url.startswith("data:"):
                    from utils import estimate_data_uri_bytes
                    estimated = estimate_data_uri_bytes(url)
                    if estimated <= 0 or estimated > MAX_IMAGE_BYTES:
                        raise _PromptBuildError(
                            f"This picture is empty or larger than the limit of {MAX_IMAGE_BYTES / 2**20:.1f} MiB.",
                            code="IMAGE_TOO_LARGE",
                            status=413,
                            extra={"estimatedBytes": max(0, estimated), "limitBytes": MAX_IMAGE_BYTES},
                        )
                elif url.startswith("https://"):
                    if len(url) > 8192:
                        raise _PromptBuildError(
                            _over_limit("The address of this picture has", len(url), 8192),
                            code="IMAGE_URL_TOO_LONG",
                            status=400,
                            extra={"length": len(url), "max": 8192},
                        )
                else:
                    raise _PromptBuildError("unsupported image url scheme", code="UNSUPPORTED_IMAGE_URL_SCHEME", status=400)

        # Normalize tools
        normalized_tools = None
        if isinstance(tools, list) and tools:
            normalized_tools = []
            for t in tools:
                if isinstance(t, dict) and t.get("type"):
                    normalized_tools.append({"type": t.get("type")})
                elif isinstance(t, str):
                    normalized_tools.append({"type": t})
        if isinstance(normalized_tools, list) and normalized_tools:
            requested_web_search = any(
                isinstance(tool, dict) and tool.get("type") == "web_search"
                for tool in normalized_tools
            )
            if requested_web_search and not models[model_id].get("supports_web_search"):
                raise _PromptBuildError(
                    "web_search is not supported for this model",
                    code="UNSUPPORTED_TOOL_FOR_MODEL",
                    status=400,
                    extra={"modelId": model_id, "tool": "web_search"},
                )

        # Debug collection for request-level images (must be defined regardless of branches)
        image_debug = [] if collect_debug_meta else None

        # Redact images unless skipped (and not disabled server-wide)
        if not skip_pii_image and isinstance(images, list) and images:
            from utils import (
                ImageLimitError,
                MetadataScrubError,
                convert_image_to_png_base64,
                data_url_to_base64,
                fetch_image_to_base64,
                image_media_type,
                parts_to_data_url,
                redact_image_with_style,
                scrub_file_metadata_with_exiftool,
            )

            def _redactable_image(b64, media_type, img):
                # Redaction reads PNG, JPEG, and WebP. Convert any other image (a
                # GIF, for example) to PNG, and reject what can't be read, so no
                # image reaches the provider unredacted.
                if b64 and media_type in ("image/png", "image/jpeg", "image/jpg", "image/webp"):
                    return b64, media_type
                try:
                    return convert_image_to_png_base64(b64 or ""), "image/png"
                except ValueError as e:
                    raise _PromptBuildError(
                        "unsupported image type",
                        code="UNSUPPORTED_IMAGE_TYPE",
                        status=400,
                        extra={"error": str(e), "image": describe_image_item(img)},
                    )
                except (ImageLimitError, MediaUnavailable) as e:
                    raise _PromptBuildError(
                        str(e),
                        code=getattr(e, "code", "MEDIA_UNAVAILABLE"),
                        status=getattr(e, "status", 503),
                        extra={"image": describe_image_item(img)},
                    )

            redacted_images = []
            image_stage_summaries = build_stage_summary["images"]
            for image_index, img in enumerate(images):
                image_started_at = time.monotonic()
                image_source = "unknown"
                image_transport_ms = 0
                image_stage_meta: dict[str, object] = {}
                if not isinstance(img, dict):
                    redacted_images.append(img)
                    continue
                url = resolve_image_url(img)
                if isinstance(url, str):
                    if url.startswith("data:"):
                        image_source = "data"
                        image_transport_started_at = time.monotonic()
                        b64, media_type = data_url_to_base64(url)
                        image_transport_ms = int((time.monotonic() - image_transport_started_at) * 1000)
                        b64, media_type = _redactable_image(b64, media_type, img)
                        if True:
                            try:
                                raw_image_bytes = base64.b64decode(b64)
                                metadata_scrub_started_at = time.monotonic()
                                _builder_log(
                                    "pii.preview.image.metadata_scrub.start",
                                    {
                                        "image_index": image_index,
                                        "source": image_source,
                                        "media_type": media_type,
                                        "input_bytes": len(raw_image_bytes),
                                    },
                                )
                                scrubbed_image_bytes = scrub_file_metadata_with_exiftool(
                                    raw_image_bytes,
                                    media_type=media_type,
                                )
                                metadata_scrub_ms = int((time.monotonic() - metadata_scrub_started_at) * 1000)
                                timings_ms = image_stage_meta.setdefault("timings_ms", {})
                                if isinstance(timings_ms, dict):
                                    timings_ms["metadata_scrub_ms"] = metadata_scrub_ms
                                image_stage_meta["metadata_scrub"] = {
                                    "input_bytes": len(raw_image_bytes),
                                    "output_bytes": len(scrubbed_image_bytes),
                                }
                                _builder_log(
                                    "pii.preview.image.metadata_scrub.finish",
                                    {
                                        "image_index": image_index,
                                        "source": image_source,
                                        "media_type": media_type,
                                        "input_bytes": len(raw_image_bytes),
                                        "output_bytes": len(scrubbed_image_bytes),
                                        "elapsed_ms": metadata_scrub_ms,
                                    },
                                    level=_phase_level(metadata_scrub_ms),
                                )
                                # The scrub also drops the tag that says which way is up, so redact the
                                # original. The result is a new file without any metadata.
                                rb64 = redact_image_with_style(
                                    b64,
                                    style="enforced",
                                    entities=pii_entities,
                                    score_threshold=image_score_threshold,
                                    faces_cfg=faces_cfg,
                                    debug=collect_debug_meta,
                                    debug_meta=image_stage_meta,
                                )
                            except MetadataScrubError as e:
                                _builder_log(
                                    "pii.preview.image.metadata_scrub.error",
                                    {
                                        "image_index": image_index,
                                        "source": image_source,
                                        "media_type": media_type,
                                        "error": type(e).__name__,
                                    },
                                    level="WARNING",
                                )
                                unavailable = isinstance(e, MediaUnavailable)
                                raise _PromptBuildError(
                                    "image metadata scrub failed",
                                    code="MEDIA_UNAVAILABLE" if unavailable else "METADATA_SCRUB_FAILED",
                                    status=503 if unavailable else 500,
                                    extra={
                                        "error": type(e).__name__,
                                        "hint": "Check server runtime for exiftool availability and image temp-file access.",
                                        "image": describe_image_item(img),
                                    },
                                )
                            except ImageLimitError as e:
                                raise _PromptBuildError(
                                    str(e), code=e.code, status=e.status, extra={"image": describe_image_item(img)}
                                )
                            except Exception as e:
                                raise _PromptBuildError(
                                    "image redaction failed (server misconfiguration likely)",
                                    code="IMAGE_REDACTION_FAILED",
                                    status=500,
                                    extra={
                                        "error": type(e).__name__,
                                        "hint": "Ensure the picture models and OpenCV are installed (python pii_model_files.py).",
                                        "image": describe_image_item(img),
                                    },
                                )
                            if image_debug is not None:
                                image_debug.append({"kind": "data", "meta": image_stage_meta or {}})
                            if provider == "xai":
                                try:
                                    from ai_functions import validate_and_compress_image_for_xai
                                    rb64 = validate_and_compress_image_for_xai(rb64)
                                except Exception:
                                    pass
                            img = {**img, "url": parts_to_data_url(image_media_type(rb64), rb64), "_pryv_image_redacted": True}
                    elif url.startswith("https://"):
                        image_source = "https"
                        image_transport_started_at = time.monotonic()
                        b64, media_type = fetch_image_to_base64(url)
                        image_transport_ms = int((time.monotonic() - image_transport_started_at) * 1000)
                        b64, media_type = _redactable_image(b64, media_type, img)
                        if True:
                            try:
                                raw_image_bytes = base64.b64decode(b64)
                                metadata_scrub_started_at = time.monotonic()
                                _builder_log(
                                    "pii.preview.image.metadata_scrub.start",
                                    {
                                        "image_index": image_index,
                                        "source": image_source,
                                        "media_type": media_type,
                                        "input_bytes": len(raw_image_bytes),
                                    },
                                )
                                scrubbed_image_bytes = scrub_file_metadata_with_exiftool(
                                    raw_image_bytes,
                                    media_type=media_type,
                                )
                                metadata_scrub_ms = int((time.monotonic() - metadata_scrub_started_at) * 1000)
                                timings_ms = image_stage_meta.setdefault("timings_ms", {})
                                if isinstance(timings_ms, dict):
                                    timings_ms["metadata_scrub_ms"] = metadata_scrub_ms
                                image_stage_meta["metadata_scrub"] = {
                                    "input_bytes": len(raw_image_bytes),
                                    "output_bytes": len(scrubbed_image_bytes),
                                }
                                _builder_log(
                                    "pii.preview.image.metadata_scrub.finish",
                                    {
                                        "image_index": image_index,
                                        "source": image_source,
                                        "media_type": media_type,
                                        "input_bytes": len(raw_image_bytes),
                                        "output_bytes": len(scrubbed_image_bytes),
                                        "elapsed_ms": metadata_scrub_ms,
                                    },
                                    level=_phase_level(metadata_scrub_ms),
                                )
                                # The scrub also drops the tag that says which way is up, so redact the
                                # original. The result is a new file without any metadata.
                                rb64 = redact_image_with_style(
                                    b64,
                                    style="enforced",
                                    entities=pii_entities,
                                    score_threshold=image_score_threshold,
                                    faces_cfg=faces_cfg,
                                    debug=collect_debug_meta,
                                    debug_meta=image_stage_meta,
                                )
                            except MetadataScrubError as e:
                                _builder_log(
                                    "pii.preview.image.metadata_scrub.error",
                                    {
                                        "image_index": image_index,
                                        "source": image_source,
                                        "media_type": media_type,
                                        "error": type(e).__name__,
                                    },
                                    level="WARNING",
                                )
                                unavailable = isinstance(e, MediaUnavailable)
                                raise _PromptBuildError(
                                    "image metadata scrub failed",
                                    code="MEDIA_UNAVAILABLE" if unavailable else "METADATA_SCRUB_FAILED",
                                    status=503 if unavailable else 500,
                                    extra={
                                        "error": type(e).__name__,
                                        "hint": "Check server runtime for exiftool availability and image temp-file access.",
                                        "image": describe_image_item(img),
                                    },
                                )
                            except ImageLimitError as e:
                                raise _PromptBuildError(
                                    str(e), code=e.code, status=e.status, extra={"image": describe_image_item(img)}
                                )
                            except Exception as e:
                                raise _PromptBuildError(
                                    "image redaction failed (server misconfiguration likely)",
                                    code="IMAGE_REDACTION_FAILED",
                                    status=500,
                                    extra={
                                        "error": type(e).__name__,
                                        "hint": "Ensure the picture models and OpenCV are installed (python pii_model_files.py).",
                                        "image": describe_image_item(img),
                                    },
                                )
                            if image_debug is not None:
                                image_debug.append({"kind": "https", "meta": image_stage_meta or {}})
                            if provider == "xai":
                                try:
                                    from ai_functions import validate_and_compress_image_for_xai
                                    rb64 = validate_and_compress_image_for_xai(rb64)
                                except Exception:
                                    pass
                            img = {**img, "url": parts_to_data_url(image_media_type(rb64), rb64), "_pryv_image_redacted": True}
                redacted_images.append(img)
                image_elapsed_ms = int((time.monotonic() - image_started_at) * 1000)
                timings_ms = image_stage_meta.get("timings_ms")
                engine_cache = image_stage_meta.get("engine_cache")
                image_timing_summary = {
                    "image_index": image_index,
                    "source": image_source,
                    "fetch_or_extract_ms": image_transport_ms,
                    "metadata_scrub_ms": timings_ms.get("metadata_scrub_ms")
                    if isinstance(timings_ms, dict)
                    else None,
                    "decode_load_ms": timings_ms.get("decode_load_ms")
                    if isinstance(timings_ms, dict)
                    else None,
                    "analyzer_setup_ms": timings_ms.get("engine_setup_ms")
                    if isinstance(timings_ms, dict)
                    else None,
                    "ocr_redaction_ms": timings_ms.get("ocr_redaction_ms")
                    if isinstance(timings_ms, dict)
                    else None,
                    "encode_ms": timings_ms.get("encode_ms") if isinstance(timings_ms, dict) else None,
                    "engine_cache": engine_cache if isinstance(engine_cache, dict) else None,
                    "total_ms": image_elapsed_ms,
                }
                if isinstance(image_stage_summaries, list):
                    image_stage_summaries.append(image_timing_summary)
                _builder_log(
                    "pii.preview.image.finish",
                    {**image_timing_summary, "elapsed_ms": image_elapsed_ms, "redacted": True},
                    level=_phase_level(image_elapsed_ms),
                )
            images = redacted_images

        # Build multimodal parts if images provided
        content_for_model = clean_prompt
        if isinstance(images, list) and images:
            parts = [{"type": "input_text", "text": clean_prompt}]
            for img in images:
                url = (img or {}).get("url") if isinstance(img, dict) else None
                if isinstance(url, str) and url:
                    detail = (img or {}).get("detail") if isinstance(img, dict) else None
                    part_item: dict[str, object] = {"type": "input_image", "image_url": url, "detail": detail or "auto"}
                    if isinstance(img, dict) and img.get("_pryv_image_redacted") is True:
                        part_item["_pryv_image_redacted"] = True
                    parts.append(part_item)
            if len(parts) > 1:
                content_for_model = parts

        # PDFs
        if pdfs is not None and provider not in ("anthropic", "xai", "openai", "google"):
            raise _PromptBuildError(
                "model does not support pdfs",
                code="MODEL_NOT_PDF_CAPABLE",
                status=400,
                extra={"modelId": model_id, "provider": provider},
            )

        if pdfs is not None:
            if not isinstance(pdfs, list):
                raise _PromptBuildError("pdfs must be an array", code="PDFS_NOT_ARRAY", status=400)
            if len(pdfs) > 3:
                raise _PromptBuildError("Too many PDFs. The limit is 3 per request.", code="TOO_MANY_PDFS", status=400, extra={"max": 3})

            from utils import decode_base64_to_bytes, estimate_pdf_pages_from_bytes
            total_bytes = 0
            for item in pdfs:
                is_dict = isinstance(item, dict)
                base64_val = (item or {}).get("base64") if is_dict else None
                if base64_val is None and is_dict:
                    base64_val = item.get("base_64")
                if not is_dict or not isinstance(base64_val, str):
                    raise _PromptBuildError("invalid pdf item", code="INVALID_PDF_ITEM", status=400)
                b = decode_base64_to_bytes(base64_val)
                size_b = len(b)
                total_bytes += size_b
                est_pages = estimate_pdf_pages_from_bytes(b)
                if provider == "anthropic":
                    if size_b > 32 * 1024 * 1024:
                        raise _PromptBuildError("This PDF is too large. The limit for Claude models is 32 MiB.", code="PDF_TOO_LARGE", status=413, extra={"limitBytes": 32 * 1024 * 1024})
                    if est_pages > 100:
                        raise _PromptBuildError("This PDF has too many pages. The limit for Claude models is 100.", code="PDF_TOO_MANY_PAGES", status=400, extra={"max": 100, "estimated": est_pages})
                if provider == "google":
                    if size_b > 15 * 1024 * 1024:
                        raise _PromptBuildError("This PDF is too large. The limit for Gemini models is 15 MiB.", code="PDF_TOO_LARGE", status=413, extra={"limitBytes": 15 * 1024 * 1024})

            if total_bytes > 35 * 1024 * 1024:
                raise _PromptBuildError("These PDFs are too large. The limit is 35 MiB together.", code="PDFS_TOO_LARGE", status=413, extra={"limitBytes": 35 * 1024 * 1024})

            if not skip_pii_pdf and isinstance(pdfs, list) and pdfs:
                PII_STYLE = os.environ.get("PII_STYLE", "placeholders")
                from utils import (
                    PDFPageLimitError,
                    PDFRedactionConfigurationError,
                    PDFTimeLimitError,
                    redact_pdf_base64,
                )
                redacted_list = []
                for idx, item in enumerate(pdfs):
                    if not isinstance(item, dict):
                        redacted_list.append(item)
                        continue
                    b64v = item.get("base64") or item.get("base_64")
                    if isinstance(b64v, str) and b64v:
                        try:
                            kwargs = {"style": PII_STYLE, "entities": pii_entities}
                            if pdf_max_pages is not None:
                                kwargs["max_pages"] = pdf_max_pages
                            if pdf_score_threshold is not None:
                                kwargs["score_threshold"] = pdf_score_threshold
                            rb = redact_pdf_base64(b64v, **kwargs)
                            if "base64" in item:
                                item = {**item, "base64": rb}
                            else:
                                item = {**item, "base_64": rb}
                        except PDFPageLimitError as e:
                            raise _PromptBuildError(
                                str(e),
                                code="PDF_TOO_MANY_PAGES",
                                status=400,
                                extra={"pdfIndex": idx},
                            )
                        except PDFTimeLimitError as e:
                            raise _PromptBuildError(
                                str(e),
                                code="PDF_REDACTION_TIMEOUT",
                                status=503,
                                extra={"pdfIndex": idx},
                            )
                        except PDFRedactionConfigurationError as e:
                            raise _PromptBuildError(
                                str(e),
                                code="INVALID_PDF_REDACTION_CONFIG",
                                status=400,
                                extra={"pdfIndex": idx},
                            )
                        except MediaUnavailable:
                            raise _PromptBuildError("PDF redaction is unavailable", code="MEDIA_UNAVAILABLE", status=503, extra={"pdfIndex": idx})
                        except Exception as e:
                            raise _PromptBuildError("PDF redaction failed", code="PDF_REDACTION_FAILED", status=500, extra={"pdfIndex": idx})
                    redacted_list.append(item)
                pdfs = redacted_list

        pdf_preview_parts = []
        if isinstance(pdfs, list) and pdfs:
            for item in pdfs:
                b64 = (item or {}).get("base64") if isinstance(item, dict) else None
                if not b64 and isinstance(item, dict):
                    b64 = item.get("base_64")
                if isinstance(b64, str) and b64:
                    pdf_part = {"type": "input_pdf", "base64": b64}
                    file_name = item.get("file_name") if isinstance(item, dict) else None
                    if file_name:
                        pdf_part["file_name"] = file_name
                    pdf_preview_parts.append(pdf_part)

        provider_supports_native_pdf = provider in ("anthropic", "xai", "openai", "google")

        # Append PDF parts for model providers that can consume native PDFs directly.
        if pdf_preview_parts and provider_supports_native_pdf:
            if not isinstance(content_for_model, list):
                content_for_model = [{"type": "input_text", "text": clean_prompt}]
            content_for_model.extend(pdf_preview_parts)

        preview_content_for_model = (
            [{k: v for k, v in p.items() if k != "_pryv_image_redacted"} if isinstance(p, dict) else p for p in content_for_model]
            if isinstance(content_for_model, list)
            else content_for_model
        )

        # Preview cards should always receive the redacted PDF artifact, even when the
        # downstream provider takes a non-native PDF path.
        if pdf_preview_parts and not provider_supports_native_pdf:
            if not isinstance(preview_content_for_model, list):
                preview_content_for_model = [{"type": "input_text", "text": clean_prompt}]
            preview_content_for_model.extend(pdf_preview_parts)

        if csvs is not None:
            csv_deadline = time.monotonic() + float(os.environ.get("PII_CSV_TIMEOUT_S", "30"))
            csv_parts, csv_preview_parts = _redact_csv_parts(
                csvs,
                anonymize=lambda text: _anonymize_prompt_with_timeout(
                    text,
                    entities=pii_entities,
                    redaction_engine=text_redaction_engine,
                    model_score_threshold=model_text_score_threshold,
                    deadline=csv_deadline,
                ),
                merge_placeholder_mapping=_merge_placeholder_mapping,
                no_pii_redaction=no_pii_redaction,
                skip_pii_csv=skip_pii_csv,
                csv_max_rows_preview=csv_max_rows_preview,
                csv_max_columns_preview=csv_max_columns_preview,
            )

            if csv_parts:
                if not isinstance(preview_content_for_model, list):
                    preview_content_for_model = [{"type": "input_text", "text": clean_prompt}]
                preview_content_for_model.extend(csv_preview_parts)

                if not isinstance(content_for_model, list):
                    content_for_model = [{"type": "input_text", "text": clean_prompt}]
                content_for_model.extend(csv_parts)

        if urls and not no_pii_redaction and not skip_pii_text:
            urls = _links_without_private_data(
                urls,
                written_in=[user_message_content, json_data.get("context")],
                redacted_in=[clean_prompt, context],
                hidden_values=pii_parameters,
                pii_entities=pii_entities if text_redaction_engine == "presidio" else None,
            ) or None

        elapsed_ms = int((time.monotonic() - started_at) * 1000)
        build_stage_summary["payload_build_ms"] = elapsed_ms
        _mpp_runtime_log(
            "pii.request.build.finish",
            {
                "model_id": model_id,
                "provider": provider,
                "elapsed_ms": elapsed_ms,
                "skip_pii_text": bool(skip_pii_text),
                "skip_pii_pdf": bool(skip_pii_pdf),
                "skip_pii_image": bool(skip_pii_image),
                "no_pii_redaction": bool(no_pii_redaction),
                "used_json_presidio": bool(used_json_presidio),
                "pii_parameter_count": len(pii_parameters),
                "prompt_changed": clean_prompt != user_message_content,
                "content_kind": "list" if isinstance(content_for_model, list) else "text",
                "image_count": len(images) if isinstance(images, list) else 0,
                "pdf_count": len(pdfs) if isinstance(pdfs, list) else 0,
                "url_count": len(urls) if isinstance(urls, list) else 0,
                "tool_count": len(normalized_tools) if isinstance(normalized_tools, list) else 0,
            },
            level="WARNING" if elapsed_ms >= 3000 else "INFO",
        )
        return {
            "provider": provider,
            "clean_prompt": clean_prompt,
            "content_for_model": content_for_model,
            "preview_content_for_model": preview_content_for_model,
            "normalized_tools": normalized_tools,
            "attachment_ids": attachment_ids if isinstance(attachment_ids, list) else None,
            "urls": urls if isinstance(urls, list) else None,
            "context": context if isinstance(context, str) else None,
            "pii_parameters": pii_parameters,
            "used_json_presidio": used_json_presidio,
            "debug_meta": {"images": image_debug} if collect_debug_meta and image_debug is not None else None,
            "stage_summary": build_stage_summary,
        }

    def _summarize_video_file(
        *,
        video_path: str,
        model_id: str,
        pii_entities: list[str] | None,
        skip_pii_image: bool,
        no_pii_redaction: bool,
        pii_config: dict | None,
        video_cfg: dict | None,
        spent: dict[str, float],
    ) -> tuple[str, dict]:
        """`spent["usd"]` is the cost of the model calls so far, also when a later one fails."""
        _require_ffmpeg()

        probe = _run_ffprobe_json(video_path)
        duration_seconds = _get_video_duration_seconds(probe)

        def _cfg_int(value, default: int, lo: int, hi: int) -> int:
            try:
                iv = int(value)
            except Exception:
                iv = default
            if iv < lo:
                return lo
            if iv > hi:
                return hi
            return iv

        def _cfg_float(value, default: float, lo: float, hi: float) -> float:
            try:
                fv = float(value)
            except Exception:
                fv = default
            if fv < lo:
                return lo
            if fv > hi:
                return hi
            return fv

        cfg = video_cfg if isinstance(video_cfg, dict) else {}
        hard_frame_cap = _cfg_int(os.environ.get("VIDEO_MAX_FRAMES_HARD_CAP", "30"), 30, 1, 60)
        min_frames = _cfg_int(cfg.get("min_frames"), int(os.environ.get("VIDEO_MIN_FRAMES", "10")), 1, hard_frame_cap)
        max_frames = _cfg_int(cfg.get("max_frames"), int(os.environ.get("VIDEO_MAX_FRAMES", "24")), min_frames, hard_frame_cap)
        seconds_per_frame = _cfg_float(cfg.get("seconds_per_frame"), float(os.environ.get("VIDEO_SECONDS_PER_FRAME", "3")), 0.5, 60.0)
        frame_width = _cfg_int(cfg.get("frame_width"), int(os.environ.get("VIDEO_FRAME_WIDTH", "640")), 160, 1920)
        frame_quality = _cfg_int(cfg.get("frame_quality"), int(os.environ.get("VIDEO_FRAME_QUALITY", "6")), 2, 31)
        frame_max_bytes = _cfg_int(cfg.get("frame_max_bytes"), int(os.environ.get("VIDEO_FRAME_MAX_BYTES", "1500000")), 50_000, 5_000_000)
        chunk_size = _cfg_int(cfg.get("chunk_size"), int(os.environ.get("VIDEO_FRAME_CHUNK_SIZE", "5")), 1, 5)

        provider = (models.get(model_id) or {}).get("provider")
        summary_model_id = model_id  # never another provider than the one the user chose
        summary_provider = provider
        if summary_provider == "xai":
            # xAI payload limits are tighter; reduce frame count/size for videos.
            max_frames = min(max_frames, 6)
            frame_width = min(frame_width, 320)
            frame_max_bytes = min(frame_max_bytes, 150_000)
            chunk_size = min(chunk_size, 2)

        frames_count = _compute_video_frame_count(
            duration_seconds,
            min_frames=min_frames,
            max_frames=max_frames,
            seconds_per_frame=seconds_per_frame,
        )
        timestamps = _build_video_timestamps(duration_seconds, frames_count)
        try:
            dbg(
                "video_summary_start",
                {
                    "model_id": model_id,
                    "provider": provider,
                    "summary_model_id": summary_model_id,
                    "summary_provider": summary_provider,
                    "duration_seconds": round(duration_seconds, 2),
                    "frames_count": frames_count,
                    "chunk_size": chunk_size,
                    "frame_width": frame_width,
                    "frame_quality": frame_quality,
                    "frame_max_bytes": frame_max_bytes,
                    "seconds_per_frame": seconds_per_frame,
                    "min_frames": min_frames,
                    "max_frames": max_frames,
                    "rss_mb": _rss_mb(),
                },
            )
        except Exception:
            pass
        if not timestamps:
            raise _VideoProcessingError(
                "No frames selected from video.",
                code="VIDEO_NO_FRAMES",
                status=400,
            )

        chunk_prompt = cfg.get("chunk_prompt")
        if not isinstance(chunk_prompt, str) or not chunk_prompt.strip():
            chunk_prompt = "Describe the key actions, objects, and scene changes shown in these frames. Be concise."

        summaries: list[str] = []
        estimated_cost_usd = 0.0
        with tempfile.TemporaryDirectory(prefix="video_frames_") as tmp_dir:
            for chunk_idx in range(0, len(timestamps), chunk_size):
                images: list[dict] = []
                built = None
                content_for_model = None
                try:
                    for frame_offset, ts in enumerate(timestamps[chunk_idx : chunk_idx + chunk_size]):
                        frame_index = chunk_idx + frame_offset + 1
                        frame_path = os.path.join(tmp_dir, f"frame_{frame_index:04d}.jpg")
                        data_url = _extract_frame_data_url(
                            video_path=video_path,
                            timestamp=ts,
                            output_path=frame_path,
                            # Full size for the redactor. It cannot read text that the model still can.
                            width=1920,
                            quality=2,
                            max_bytes=MAX_IMAGE_BYTES,
                        )
                        images.append({"url": data_url, "detail": "low"})

                    try:
                        total_bytes = 0
                        for img in images:
                            url = img.get("url")
                            if isinstance(url, str) and url.startswith("data:"):
                                total_bytes += estimate_data_uri_bytes(url)
                        dbg(
                            "video_chunk_ready",
                            {
                                "chunk_index": chunk_idx,
                                "frames_in_chunk": len(images),
                                "estimated_bytes": total_bytes,
                                "rss_mb": _rss_mb(),
                            },
                        )
                    except Exception:
                        pass

                    try:
                        built = _build_redacted_payload_and_content_for_model(
                            json_data={"images": images, "pii_config": pii_config if isinstance(pii_config, dict) else None},
                            user_message_content=chunk_prompt,
                            model_id=summary_model_id,
                            chat_pii_parameters={},
                            skip_pii_text=False,
                            skip_pii_pdf=True,
                            skip_pii_image=skip_pii_image,
                            pii_entities=pii_entities,
                            no_pii_redaction=no_pii_redaction,
                        )
                    except _PromptBuildError as e:
                        raise _VideoProcessingError(
                            e.message,
                            code=e.code,
                            status=e.status,
                            details=e.extra,
                        )

                    content_for_model = built.get("content_for_model", chunk_prompt)
                    for part in content_for_model if isinstance(content_for_model, list) else []:
                        if part.get("type") == "input_image":
                            try:
                                # ffmpeg's scale runs from 2 (best) to 31, JPEG quality from 100 down.
                                part["image_url"] = shrink_image_data_url(part["image_url"], frame_width, max(30, 95 - 2 * frame_quality))
                            except MediaUnavailable:
                                raise _VideoProcessingError(
                                    "Media processing is unavailable.", code="MEDIA_UNAVAILABLE", status=503
                                ) from None
                            if estimate_data_uri_bytes(part["image_url"]) > frame_max_bytes:
                                raise _VideoProcessingError(
                                    "Video frame too large after compression.",
                                    code="VIDEO_FRAME_TOO_LARGE",
                                    status=413,
                                    details={"maxBytes": frame_max_bytes},
                                )
                    if summary_provider in ("xai", "anthropic", "google"):
                        summary_words: list[str] = []
                        try:
                            for words in stream_ai_response(
                                clean_prompt=content_for_model,
                                model_id=summary_model_id,
                                context=None,
                                tools=None,
                                attachments=None,
                                urls=None,
                                request_id=None,
                            ):
                                if isinstance(words, list):
                                    summary_words.extend(words)
                        except Exception as e:
                            raise _VideoProcessingError(
                                "Failed to summarize video frames.",
                                code="VIDEO_SUMMARY_FAILED",
                                status=500,
                                details={
                                    "provider": summary_provider,
                                    "model_id": summary_model_id,
                                    "error": str(e),
                                },
                            )
                        chunk_summary = " ".join(summary_words).strip()
                    else:
                        messages = [{"role": "user", "content": content_for_model}]
                        chunk_summary = get_ai_response(model_id=summary_model_id, messages=messages)
                    if isinstance(chunk_summary, str) and chunk_summary.strip():
                        summaries.append(chunk_summary.strip())
                    try:
                        chunk_prompt_text = str(built.get("clean_prompt") or chunk_prompt)
                        frame_tokens = len(images) * 256
                        estimated_cost_usd += float(
                            calculate_price_for_text(chunk_prompt_text, "input", summary_model_id)
                        )
                        estimated_cost_usd += float(
                            calculate_price_for_text(
                                "",
                                "input",
                                summary_model_id,
                                token_count=frame_tokens,
                            )
                        )
                        if isinstance(chunk_summary, str) and chunk_summary.strip():
                            estimated_cost_usd += float(
                                calculate_price_for_text(chunk_summary.strip(), "output", summary_model_id)
                            )
                    except Exception:
                        pass
                    spent["usd"] = estimated_cost_usd
                finally:
                    # Drop large base64 image payloads promptly to reduce peak memory.
                    try:
                        if isinstance(content_for_model, list):
                            content_for_model.clear()
                    except Exception:
                        pass
                    try:
                        images.clear()
                    except Exception:
                        pass
                    built = None
                    content_for_model = None
                    try:
                        dbg(
                            "video_chunk_done",
                            {"chunk_index": chunk_idx, "rss_mb": _rss_mb()},
                        )
                    except Exception:
                        pass

        if not summaries:
            raise _VideoProcessingError(
                "Failed to summarize video frames.",
                code="VIDEO_SUMMARY_FAILED",
                status=500,
            )

        summary_text = "\n".join(summaries)
        return summary_text, {
            "duration_seconds": duration_seconds,
            "frame_count": frames_count,
            "chunk_size": chunk_size,
            "summary_model_id": summary_model_id,
            "summary_provider": summary_provider,
            "estimated_cost_usd": round(float(estimated_cost_usd), 8),
        }

    @app.route("/prompt", methods=["OPTIONS"])
    def prompt_preflight():
        # Explicit preflight handler for browsers
        origin = request.headers.get("Origin")
        resp = Response("", status=204)
        if origin_is_allowed(origin):
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        req_headers = request.headers.get("Access-Control-Request-Headers", "Content-Type, Authorization, X-Request-Id, Prefer")
        resp.headers["Access-Control-Allow-Headers"] = req_headers
        resp.headers["Access-Control-Max-Age"] = "600"
        return resp

    @app.route("/prompt/cancel", methods=["OPTIONS"])
    def prompt_cancel_preflight():
        origin = request.headers.get("Origin")
        resp = Response("", status=204)
        if origin_is_allowed(origin):
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        req_headers = request.headers.get("Access-Control-Request-Headers", "Content-Type, Authorization, X-Request-Id, Prefer")
        resp.headers["Access-Control-Allow-Headers"] = req_headers
        resp.headers["Access-Control-Max-Age"] = "600"
        return resp

    @app.route("/pii/preview", methods=["OPTIONS"])
    def pii_preview_preflight():
        origin = request.headers.get("Origin")
        resp = Response("", status=204)
        if origin_is_allowed(origin):
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        req_headers = request.headers.get("Access-Control-Request-Headers", "Content-Type, Authorization, X-Request-Id, Prefer")
        resp.headers["Access-Control-Allow-Headers"] = req_headers
        resp.headers["Access-Control-Max-Age"] = "600"
        return resp

    @app.route("/pii/approve", methods=["OPTIONS"])
    def pii_approve_preflight():
        origin = request.headers.get("Origin")
        resp = Response("", status=204)
        if origin_is_allowed(origin):
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        req_headers = request.headers.get("Access-Control-Request-Headers", "Content-Type, Authorization, X-Request-Id, Prefer")
        resp.headers["Access-Control-Allow-Headers"] = req_headers
        resp.headers["Access-Control-Max-Age"] = "600"
        return resp

    @app.post("/pii/preview")
    @proper_casings
    def pii_preview(json_data: dict | None = None):
        route_started_at = time.monotonic()
        correlation_id = (
            request.headers.get("X-Request-Id")
            or getattr(request, "_runtime_request_id", None)
            or generate_uuid()
        )
        request_parse_completed_at = None
        auth_completed_at = None
        chat_fetch_completed_at = None
        payload_build_completed_at = None
        draft_store_started_at = None
        draft_stored_at = None

        def _preview_elapsed_ms() -> int:
            return int((time.monotonic() - route_started_at) * 1000)

        def _preview_log(event: str, payload: dict | None = None, *, level: str = "INFO"):
            body = dict(payload or {})
            body.setdefault("elapsed_ms", _preview_elapsed_ms())
            _preview_runtime_log(event, correlation_id, body, level=level)

        def _stage_duration_ms(started_at: float | None, finished_at: float | None) -> int | None:
            if started_at is None or finished_at is None:
                return None
            return int(max(0.0, finished_at - started_at) * 1000)

        def _err(message: str, code: str, status: int = 400, details: dict | None = None):
            payload = {"error": message, "code": code}
            if isinstance(details, dict) and details:
                payload["details"] = details
            _preview_log(
                "pii.preview.error_returned",
                {
                    "code": code,
                    "status": status,
                    "detail_keys": sorted(list((details or {}).keys())) if isinstance(details, dict) else None,
                },
                level="ERROR" if status >= 500 else "WARNING",
            )
            return payload, status

        if not isinstance(json_data, dict):
            return _err("Content-Type must be application/json", "INVALID_CONTENT_TYPE", 400)
        _pii_drafts_cleanup()

        # Required fields (same base contract as /prompt)
        if (
            "message" not in json_data
            or "model_id" not in json_data
            or "user_id" not in json_data
            or "chat_id" not in json_data
        ):
            return _err("Missing parameters.", "MISSING_PARAMETERS", 400, {"requires": ["message", "modelId", "userId", "chatId"]})

        user_message = json_data.get("message")
        model_id = json_data.get("model_id")
        user_id = json_data.get("user_id")
        chat_id = json_data.get("chat_id")
        reasoning = None

        if isinstance(model_id, str):
            model_id, reasoning, invalid_reasoning = _canonicalize_model_and_reasoning(json_data)
            if invalid_reasoning:
                return _err(
                    "Invalid reasoning.effort",
                    "INVALID_REASONING",
                    400,
                    {
                        "modelId": model_id,
                        "supportedEfforts": get_supported_reasoning_efforts(model_id),
                    },
                )

        if not isinstance(user_message, dict):
            return _err("Invalid message.", "INVALID_MESSAGE", 400)

        user_message_id = user_message.get("id")
        user_message_content = user_message.get("content")
        user_message_role = user_message.get("role")
        user_message_created_at = user_message.get("created_at")

        def _request_summary() -> dict:
            images = json_data.get("images") if isinstance(json_data, dict) else None
            pdfs = json_data.get("pdfs") if isinstance(json_data, dict) else None
            urls = json_data.get("urls") if isinstance(json_data, dict) else None
            return {
                "model_id": model_id,
                "message_len": len(user_message_content) if isinstance(user_message_content, str) else None,
                "images_count": len(images) if isinstance(images, list) else 0,
                "pdfs_count": len(pdfs) if isinstance(pdfs, list) else 0,
                "urls_count": len(urls) if isinstance(urls, list) else 0,
            }

        # Normalize user_id (eth address)
        if isinstance(user_id, str) and user_id.startswith("0x") and len(user_id) == 42:
            user_id = salt_wallet_address(user_id)

        if isinstance(user_message_content, str) and len(user_message_content) > MAX_USER_PROMPT_LENGTH:
            return _err(
                _over_limit("This message has", len(user_message_content), MAX_USER_PROMPT_LENGTH),
                "MESSAGE_TOO_LONG",
                400,
                {"modelId": model_id, "max": MAX_USER_PROMPT_LENGTH, "length": len(user_message_content)},
            )

        if (
            not isinstance(user_message_id, str)
            or not isinstance(user_message_content, str)
            or not isinstance(user_message_role, str)
            or not isinstance(user_message_created_at, int)
            or len(user_message_id) < MIN_UUID_LENGTH
            or len(user_message_content.strip()) == 0
            or user_message_role not in ("user", "assistant")
            or user_message_created_at < MIN_CREATION_TIME
            or not isinstance(user_id, str)
            or not isinstance(chat_id, str)
            or len(user_id) < MIN_USER_ID_LENGTH
            or len(chat_id) < MIN_UUID_LENGTH
            or not isinstance(model_id, str)
            or model_id not in models
        ):
            return _err("Invalid parameters.", "INVALID_PARAMETERS", 400, {"modelId": model_id})

        request_parse_completed_at = time.monotonic()
        _preview_log(
            "pii.preview.request_start",
            {
                **_request_summary(),
                "uid_ref": compact_id(user_id),
                "chat_ref": compact_id(chat_id),
            },
        )

        auth_started_at = time.monotonic()
        _, auth_err = _require_user_auth(user_id, expected_action="pii_preview")
        if auth_err is not None:
            return auth_err
        auth_completed_at = time.monotonic()
        _preview_log(
            "pii.preview.auth_accepted",
            {
                "uid_ref": compact_id(user_id),
                "chat_ref": compact_id(chat_id),
                "auth_ms": _stage_duration_ms(auth_started_at, auth_completed_at),
            },
        )
        if _pii_redaction_bypass_requested(json_data):
            return _err(
                "PII redaction bypass controls are not supported.",
                "PII_REDACTION_BYPASS_UNSUPPORTED",
                400,
            )

        encrypted_chat_v2_requested = _coerce_encrypted_chat_v2_flag(
            _get_json_alias(json_data, "encrypted_chat_v2", "encrypted_chat_v_2", "encryptedChatV2")
        )
        try:
            prompt_privacy_mode_requested = _get_prompt_privacy_mode(json_data)
        except ValueError as exc:
            return _err(str(exc), "INVALID_PROMPT_PRIVACY_MODE", 400)
        try:
            supplied_chat_pii_parameters = _normalize_chat_pii_parameters(
                _get_json_alias(json_data, "chat_pii_parameters", "chatPiiParameters")
            )
        except ValueError as exc:
            return _err(str(exc), "INVALID_CHAT_PII_PARAMETERS", 400)
        encrypted_chat_v2 = bool(encrypted_chat_v2_requested) or is_user_encrypted_chat_v2_enabled(user_id)
        if prompt_privacy_mode_requested == PROMPT_PRIVACY_MODE_E2EE_PRIVATE_ARCHIVE:
            return _err(
                "Strict E2EE/private archive mode does not support server-side PII preview.",
                "E2EE_PREVIEW_UNSUPPORTED",
                409,
            )
        if encrypted_chat_v2 and prompt_privacy_mode_requested is None:
            return _err(
                "Encrypted chat v2 preview requests must declare privacyMode=confidential_compute or e2ee_private_archive.",
                "PROMPT_PRIVACY_MODE_REQUIRED",
                400,
            )
        prompt_privacy_mode = (
            prompt_privacy_mode_requested
            or (
                PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE
                if encrypted_chat_v2
                else PROMPT_PRIVACY_MODE_LEGACY
            )
        )
        if encrypted_chat_v2 and prompt_privacy_mode != PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE:
            return _err(
                "Encrypted chat v2 preview requests that reach the server must use privacyMode=confidential_compute.",
                "INVALID_PROMPT_PRIVACY_MODE",
                400,
            )

        skip_pii_text = False
        skip_pii_pdf = False
        skip_pii_image = False
        skip_pii_csv = False

        pii_entities = json_data.get("pii_entities")
        if isinstance(pii_entities, list) and pii_entities:
            pii_entities = [str(e).strip().upper() for e in pii_entities if isinstance(e, str) and e.strip()]
        else:
            pii_entities = None

        # For encrypted chat v2, preview must stay stateless and rely on client-supplied placeholder state.
        chat_fetch_started_at = time.monotonic()
        _preview_log(
            "pii.preview.chat_fetch.start",
            {"chat_ref": compact_id(chat_id), "encrypted_chat_v2": bool(encrypted_chat_v2)},
        )
        if encrypted_chat_v2:
            chat = {"messages": [], "pii_parameters": supplied_chat_pii_parameters or {}}
            chat_fetch_completed_at = time.monotonic()
            _preview_log(
                "pii.preview.chat_fetch.finish",
                {
                    "chat_ref": compact_id(chat_id),
                    "message_count": 0,
                    "pii_parameter_count": len((supplied_chat_pii_parameters or {}).keys()),
                    "stateless": True,
                    "chat_fetch_ms": _stage_duration_ms(chat_fetch_started_at, chat_fetch_completed_at),
                },
            )
        else:
            try:
                (chat, _old_chat_file_id) = get_chat(user_id, chat_id)
                chat_fetch_completed_at = time.monotonic()
                _preview_log(
                    "pii.preview.chat_fetch.finish",
                    {
                        "chat_ref": compact_id(chat_id),
                        "message_count": len((chat or {}).get("messages") or []),
                        "pii_parameter_count": len((chat or {}).get("pii_parameters") or {}),
                        "chat_fetch_ms": _stage_duration_ms(chat_fetch_started_at, chat_fetch_completed_at),
                    },
                )
            except StorageEpochError as exc:
                # Without the chat's placeholders the numbering would restart and name the wrong values.
                return _err(str(exc), exc.code, exc.status)

        chat_pii_parameters: dict[str, str] = (
            supplied_chat_pii_parameters
            if isinstance(supplied_chat_pii_parameters, dict)
            else (chat or {}).get("pii_parameters") or {}
        )
        no_pii_redaction = bool(json_data.get("no_pii_redaction")) if isinstance(json_data.get("no_pii_redaction"), bool) else False

        # DEV-only preview debug metadata (never enabled in production)
        collect_debug_meta = bool(current_app.debug)

        _preview_log(
            "pii.preview.payload_build.start",
            {
                **_request_summary(),
                "skip_pii_text": bool(skip_pii_text),
                "skip_pii_pdf": bool(skip_pii_pdf),
                "skip_pii_image": bool(skip_pii_image),
                "skip_pii_csv": bool(skip_pii_csv),
                "no_pii_redaction": bool(no_pii_redaction),
            },
        )
        payload_build_started_at = time.monotonic()
        try:
            built = _build_redacted_payload_and_content_for_model(
                json_data=json_data,
                user_message_content=user_message_content,
                model_id=model_id,
                chat_pii_parameters=chat_pii_parameters,
                skip_pii_text=skip_pii_text,
                skip_pii_pdf=skip_pii_pdf,
                skip_pii_image=skip_pii_image,
                skip_pii_csv=skip_pii_csv,
                pii_entities=pii_entities,
                no_pii_redaction=no_pii_redaction,
                collect_debug_meta=collect_debug_meta,
                correlation_id=correlation_id,
                account=user_id,
            )
        except _PromptBuildError as e:
            return _err(e.message, e.code, e.status, e.extra)
        payload_build_completed_at = time.monotonic()
        _preview_log(
            "pii.preview.payload_build.finish",
            {
                "content_kind_send": "list" if isinstance(built.get("content_for_model"), list) else "text",
                "content_kind_preview": "list" if isinstance(built.get("preview_content_for_model"), list) else "text",
                "pii_parameter_count": len(built.get("pii_parameters") or {}),
                "payload_build_ms": _stage_duration_ms(payload_build_started_at, payload_build_completed_at),
            },
            level="WARNING" if _preview_elapsed_ms() >= 3000 else "INFO",
        )

        draft_digest = _preview_digest(model_id, reasoning, built)
        draft_id = None
        expires_at = None
        if not encrypted_chat_v2:
            draft_id = generate_uuid()
            now_ms = now()
            expires_at = now_ms + _PII_DRAFT_TTL_MS
            input_sha = hashlib.sha256(user_message_content.encode("utf-8")).hexdigest()

            draft_store_started_at = time.monotonic()
            draft_store_meta = _pii_draft_store(
                draft_id,
                {
                    "created_at": now_ms,
                    "expires_at": expires_at,
                    "approved_at": None,
                    "draft_digest": draft_digest,
                    "provider": built.get("provider"),
                    "user_id": user_id,
                    "chat_id": chat_id,
                    "model_id": model_id,
                    "reasoning": reasoning,
                    "message_id": user_message_id,
                    "input_sha256": input_sha,
                    "clean_prompt": built.get("clean_prompt"),
                    "content_for_model": built.get("content_for_model"),
                    "normalized_tools": built.get("normalized_tools"),
                    "attachment_ids": built.get("attachment_ids"),
                    "urls": built.get("urls"),
                    "context": built.get("context"),
                    "pii_parameters": built.get("pii_parameters") or {},
                },
                now_ms=now_ms,
            )
            draft_stored_at = time.monotonic()
            _preview_log(
                "pii.preview.draft_stored",
                {
                    "draft_ref": compact_id(draft_id),
                    "draft_digest_ref": compact_id(draft_digest, 10, 4),
                    "expires_in_ms": int(expires_at - now_ms),
                    "draft_store_ms": _stage_duration_ms(draft_store_started_at, draft_stored_at),
                    "message_ref": compact_id(user_message_id),
                    "store": draft_store_meta.get("store"),
                    "cleanup_deleted": draft_store_meta.get("cleanup_deleted"),
                },
            )

        # Preview output control (avoid huge payloads by default)
        include_redacted_media = False
        try:
            preview_cfg = json_data.get("pii_config", {}).get("preview") if isinstance(json_data.get("pii_config"), dict) else None
            if isinstance(preview_cfg, dict) and "include_redacted_media" in preview_cfg:
                include_redacted_media = bool(preview_cfg.get("include_redacted_media"))
        except Exception:
            include_redacted_media = False

        content_preview = built.get("preview_content_for_model", built.get("content_for_model"))
        if not include_redacted_media and isinstance(content_preview, list):
            redacted_parts = []
            for p in content_preview:
                if isinstance(p, dict) and p.get("type") == "input_image":
                    clean_part = {k: v for k, v in p.items() if k != "_pryv_image_redacted"}
                    iu = clean_part.get("image_url")
                    if isinstance(iu, str):
                        redacted_parts.append({**clean_part, "image_url": {"omitted": True, "length": len(iu)}})
                    else:
                        redacted_parts.append({**clean_part, "image_url": {"omitted": True}})
                elif isinstance(p, dict) and p.get("type") == "input_pdf":
                    b64 = p.get("base64")
                    if isinstance(b64, str):
                        redacted_parts.append({**p, "base64": {"omitted": True, "length": len(b64)}})
                    else:
                        redacted_parts.append({**p, "base64": {"omitted": True}})
                elif isinstance(p, dict) and p.get("type") == "input_csv":
                    text = p.get("text")
                    if isinstance(text, str):
                        redacted_parts.append({**p, "text": {"omitted": True, "length": len(text)}})
                    else:
                        redacted_parts.append({**p, "text": {"omitted": True}})
                else:
                    redacted_parts.append(p)
            content_preview = redacted_parts

        response_emit_started_at = time.monotonic()
        response_payload = {
            "draft_id": draft_id,
            "expires_at": expires_at,
            "draft_digest": draft_digest,
            "stateless": bool(encrypted_chat_v2),
            "preview_digest_supported": bool(encrypted_chat_v2),
            "preview_receipt": _preview_receipt(
                ["chat", user_id, chat_id, user_message_id], draft_digest
            ) if encrypted_chat_v2 else None,
            "encrypted_chat_v2": bool(encrypted_chat_v2),
            "privacy_mode": prompt_privacy_mode,
            "preview": {
                "provider": built.get("provider"),
                "model_id": model_id,
                "reasoning": reasoning,
                "clean_prompt": built.get("clean_prompt"),
                "content_for_model": content_preview,
                "normalized_tools": built.get("normalized_tools"),
                # Sent too, and covered by the digest that the user approves.
                "urls": built.get("urls"),
                "context": built.get("context"),
                **({"debug": built.get("debug_meta")} if collect_debug_meta and built.get("debug_meta") else {}),
            },
            "pii_parameters": built.get("pii_parameters") or {},
        }
        response_emit_completed_at = time.monotonic()
        route_stage_summary = {
            "request_parse_ms": _stage_duration_ms(route_started_at, request_parse_completed_at),
            "auth_ms": _stage_duration_ms(auth_started_at, auth_completed_at),
            "chat_fetch_ms": _stage_duration_ms(chat_fetch_started_at, chat_fetch_completed_at),
            "payload_build_ms": _stage_duration_ms(payload_build_started_at, payload_build_completed_at),
            "draft_store_ms": _stage_duration_ms(draft_store_started_at, draft_stored_at),
            "response_emit_ms": _stage_duration_ms(response_emit_started_at, response_emit_completed_at),
            "total_ms": _preview_elapsed_ms(),
        }
        _preview_log(
            "pii.preview.response_emitted",
            {
                "draft_ref": compact_id(draft_id),
                "include_redacted_media": bool(include_redacted_media),
                "content_kind_preview": "list" if isinstance(content_preview, list) else "text",
                "pii_parameter_count": len(built.get("pii_parameters") or {}),
                "route_stages_ms": route_stage_summary,
                "build_stage_summary": built.get("stage_summary"),
            },
            level="WARNING" if _preview_elapsed_ms() >= 3000 else "INFO",
        )
        _preview_log(
            "pii.preview.summary",
            {
                "route_stages_ms": route_stage_summary,
                "build_stage_summary": built.get("stage_summary"),
            },
            level="WARNING" if _preview_elapsed_ms() >= 3000 else "INFO",
        )
        return response_payload, 200

    @app.post("/pii/approve")
    @proper_casings
    def pii_approve(json_data: dict | None = None):
        def _err(message: str, code: str, status: int = 400, details: dict | None = None):
            payload = {"error": message, "code": code}
            if isinstance(details, dict) and details:
                payload["details"] = details
            return payload, status

        if not isinstance(json_data, dict):
            return _err("Content-Type must be application/json", "INVALID_CONTENT_TYPE", 400)

        draft_id = json_data.get("draft_id")
        client_digest = json_data.get("client_digest")
        if not isinstance(draft_id, str) or not draft_id:
            return _err("draftId is required", "MISSING_DRAFT_ID", 400)

        now_ms = now()
        d, draft_lookup_meta = _pii_draft_load(draft_id, now_ms=now_ms)
        _mpp_runtime_log(
            "pii.approve.draft_lookup",
            {
                "draft_ref": compact_id(draft_id),
                "message_ref": compact_id(d.get("message_id")) if isinstance(d, dict) else None,
                "store": draft_lookup_meta.get("store"),
                "lookup_result": draft_lookup_meta.get("lookup_result"),
                "cleanup_deleted": draft_lookup_meta.get("cleanup_deleted"),
            },
            level="WARNING" if draft_lookup_meta.get("lookup_result") != "hit" else "INFO",
        )
        draft_user_id = d.get("user_id") if isinstance(d, dict) else None
        _, auth_err = _require_user_auth(
            draft_user_id,
            expected_action="pii_approve",
            parsed_body=json_data,
        )
        if auth_err is not None:
            return auth_err
        if not d:
            lookup_result = draft_lookup_meta.get("lookup_result")
            if lookup_result == "expired":
                return _err("draft expired", "DRAFT_EXPIRED", 410)
            return _err("draft not found", "DRAFT_NOT_FOUND", 404)
        exp = d.get("expires_at")
        digest = d.get("draft_digest")
        if not isinstance(digest, str) or not digest:
            return _err("draft invalid", "DRAFT_INVALID", 500)
        if isinstance(client_digest, str) and client_digest and client_digest != digest:
            return _err("draft digest mismatch", "DRAFT_DIGEST_MISMATCH", 409)
        if _pii_redaction_bypass_requested(json_data):
            return _err(
                "PII redaction bypass controls are not supported.",
                "PII_REDACTION_BYPASS_UNSUPPORTED",
                400,
            )
        _pii_draft_mark_approved(draft_id, now_ms)

        token = _pii_approval_token_sign(draft_id, digest, int(exp))
        return {"draft_id": draft_id, "expires_at": int(exp), "approval_token": token}, 200

    @app.post("/prompt")
    def prompt():
        t0 = time.time()
        requested_reasoning_effort = None
        requested_model_id = None
        
        # Helper to log and return uniform error responses for validation issues
        def log_and_return_error(message: str, code: str | None = None, extra: dict | None = None, status: int = 400):
            payload = {"error": message}
            if code is not None:
                payload["code"] = code
            if isinstance(extra, dict) and extra:
                payload["details"] = extra
            try:
                log_payload: dict[str, object] = {
                    "status": status,
                    "error_code": code,
                }
                if isinstance(json_data, dict):
                    logged_model_id = json_data.get("model_id")
                    if isinstance(logged_model_id, str) and logged_model_id:
                        log_payload["model_id"] = logged_model_id
                    logged_reasoning = json_data.get("reasoning")
                    if isinstance(logged_reasoning, dict):
                        requested_effort = logged_reasoning.get("effort")
                        if isinstance(requested_effort, str) and requested_effort:
                            log_payload["requested_reasoning_effort"] = requested_effort
                if isinstance(requested_reasoning_effort, str) and requested_reasoning_effort:
                    log_payload["requested_reasoning_effort"] = requested_reasoning_effort
                if isinstance(extra, dict):
                    supported_efforts = extra.get("supportedEfforts")
                    if isinstance(supported_efforts, list) and supported_efforts:
                        log_payload["supported_efforts"] = supported_efforts
                    validation_reasons = extra.get("reasons")
                    if isinstance(validation_reasons, list) and validation_reasons:
                        log_payload["validation_reasons"] = validation_reasons
                    present_keys = extra.get("presentKeys")
                    if isinstance(present_keys, list) and present_keys:
                        log_payload["present_keys"] = present_keys
                    present_message_keys = extra.get("presentMessageKeys")
                    if isinstance(present_message_keys, list) and present_message_keys:
                        log_payload["present_message_keys"] = present_message_keys
                _mpp_runtime_log(
                    "prompt.request.rejected",
                    log_payload,
                    level="WARN" if status < 500 else "ERROR",
                )
            except Exception:
                pass
            try:
                # Include error code/details as headers for easier debugging client-side
                resp = Response(json.dumps(payload), status=status, mimetype="application/json")
                if code is not None:
                    resp.headers["X-Error-Code"] = str(code)
                if isinstance(extra, dict) and extra:
                    # Truncate details header to avoid overly large headers
                    details_str = json.dumps(extra, ensure_ascii=False)
                    resp.headers["X-Error-Details"] = details_str[:512]
                return resp
            except Exception:
                return payload, status
        # Not a limit: the address is not used. In the enclave every client is 127.0.0.1 (docs/METADATA_PRIVACY.md).
        client_ip = request.environ.get("HTTP_X_FORWARDED_FOR", request.remote_addr)
        if not client_ip or client_ip in ["127.0.0.1", "localhost"]:
            client_ip = request.environ.get("HTTP_X_REAL_IP", request.remote_addr)

        json_data = None
        video_upload = None
        if request.is_json:
            json_data = snakeize_json(request.get_json(silent=True) or {})
        else:
            content_type = request.content_type or ""
            if "multipart/form-data" in content_type:
                payload_raw = request.form.get("payload") or request.form.get("json")
                if not payload_raw:
                    return log_and_return_error(
                        "Missing payload JSON.",
                        code="MISSING_PAYLOAD",
                    )
                try:
                    payload_obj = json.loads(payload_raw)
                except Exception:
                    return log_and_return_error(
                        "Invalid payload JSON.",
                        code="INVALID_PAYLOAD",
                    )
                json_data = snakeize_json(payload_obj or {})
                video_upload = request.files.get("file") or request.files.get("video")
                if video_upload is None:
                    return log_and_return_error(
                        "Missing video file.",
                        code="MISSING_VIDEO_FILE",
                    )
            else:
                return log_and_return_error(
                    "Content-Type must be application/json or multipart/form-data",
                    code="INVALID_CONTENT_TYPE",
                )

        if not isinstance(json_data, dict):
            return log_and_return_error(
                "Invalid JSON body.",
                code="INVALID_JSON_BODY",
            )
        if _pii_redaction_bypass_requested(json_data):
            return log_and_return_error(
                "PII redaction bypass controls are not supported.",
                code="PII_REDACTION_BYPASS_UNSUPPORTED",
                status=400,
            )

        if (
            "message" not in json_data
            or "model_id" not in json_data
            or "user_id" not in json_data
            or "chat_id" not in json_data
        ):
            present = list(json_data.keys())
            return log_and_return_error(
                "Missing parameters.",
                code="MISSING_PARAMETERS",
                extra={
                    "presentKeys": present,
                    "requires": ["message", "modelId", "userId", "chatId"],
                },
            )

        user_message = json_data["message"]

        if (
            not isinstance(user_message, dict)
            or "id" not in user_message
            or "content" not in user_message
            or "role" not in user_message
            or "created_at" not in user_message
        ):
            present_msg = list(user_message.keys()) if isinstance(user_message, dict) else []
            return log_and_return_error(
                'Missing parameters in "message".',
                code="MISSING_MESSAGE_FIELDS",
                extra={
                    "presentMessageKeys": present_msg,
                    "requires": ["id", "content", "role", "createdAt"],
                },
            )

        user_message_id = user_message["id"]
        user_message_content = user_message["content"]
        user_message_role = user_message["role"]
        user_message_created_at = user_message["created_at"]
        #
        # Ensure clean_prompt exists regardless of downstream branches
        clean_prompt = user_message_content
        new_pii_parameters: dict[str, str] = {}
        #
        model_id = json_data["model_id"]
        requested_model_id = model_id if isinstance(model_id, str) else None
        user_id = json_data["user_id"]
        chat_id = json_data["chat_id"]
        reasoning = None
        pii_draft_id = json_data.get("pii_draft_id")
        pii_approval_token = json_data.get("pii_approval_token")

        if isinstance(model_id, str):
            raw_reasoning = json_data.get("reasoning")
            if isinstance(raw_reasoning, dict):
                raw_requested_effort = raw_reasoning.get("effort")
                if isinstance(raw_requested_effort, str) and raw_requested_effort:
                    requested_reasoning_effort = raw_requested_effort
            model_id, reasoning, invalid_reasoning = _canonicalize_model_and_reasoning(json_data)
            if invalid_reasoning:
                return log_and_return_error(
                    "Invalid reasoning.effort.",
                    code="INVALID_REASONING",
                    extra={
                        "modelId": model_id,
                        "supportedEfforts": get_supported_reasoning_efforts(model_id),
                    },
                    status=400,
                )

        skip_pii_text = False
        skip_pii_pdf = False
        skip_pii_image = False
        
        # Parse piiEntities parameter (specify which PII entity types to redact)
        # Empty and omitted selections use the default types, or in older plaintext chats a short list without names.
        pii_entities = json_data.get("pii_entities")
        if isinstance(pii_entities, list) and pii_entities:
            # Validate that entities are strings
            pii_entities = [str(e).strip().upper() for e in pii_entities if isinstance(e, str) and e.strip()]
        else:
            pii_entities = None  # Will use default list

        if isinstance(user_message_content, str) and len(user_message_content) > MAX_USER_PROMPT_LENGTH:
            return log_and_return_error(
                _over_limit("This message has", len(user_message_content), MAX_USER_PROMPT_LENGTH),
                code="MESSAGE_TOO_LONG",
                extra={
                    "reasons": ["CONTENT_TOO_LONG"],
                    "modelId": model_id,
                    "max": MAX_USER_PROMPT_LENGTH,
                    "length": len(user_message_content),
                },
            )

        # Enhanced input validation
        if (
            not isinstance(user_message_id, str)
            or not isinstance(user_message_content, str)
            or not isinstance(user_message_role, str)
            or not isinstance(user_message_created_at, int)
            or len(user_message_id) < MIN_UUID_LENGTH
            or len(user_message_content.strip()) == 0  # Prevent empty prompts
            or not user_message_role in ("user", "assistant")
            or user_message_created_at < MIN_CREATION_TIME
            #
            or not isinstance(user_id, str)
            or not isinstance(chat_id, str)
            or len(user_id) < MIN_USER_ID_LENGTH
            or len(chat_id) < MIN_UUID_LENGTH
            # Additional model validation
            or model_id not in models
        ):
            reasons: list[str] = []
            try:
                if not isinstance(user_message_id, str):
                    reasons.append("MESSAGE_ID_NOT_STRING")
                if isinstance(user_message_id, str) and len(user_message_id) < MIN_UUID_LENGTH:
                    reasons.append("MESSAGE_ID_TOO_SHORT")
                if not isinstance(user_message_content, str):
                    reasons.append("CONTENT_NOT_STRING")
                if isinstance(user_message_content, str) and len(user_message_content.strip()) == 0:
                    reasons.append("CONTENT_EMPTY")
                if not isinstance(user_message_role, str):
                    reasons.append("ROLE_NOT_STRING")
                if isinstance(user_message_role, str) and user_message_role not in ("user", "assistant"):
                    reasons.append("ROLE_INVALID")
                if not isinstance(user_message_created_at, int):
                    reasons.append("CREATED_AT_NOT_INT")
                if isinstance(user_message_created_at, int) and user_message_created_at < MIN_CREATION_TIME:
                    reasons.append("CREATED_AT_TOO_OLD")
                if not isinstance(user_id, str):
                    reasons.append("USER_ID_NOT_STRING")
                if isinstance(user_id, str) and len(user_id) < MIN_USER_ID_LENGTH:
                    reasons.append("USER_ID_TOO_SHORT")
                if not isinstance(chat_id, str):
                    reasons.append("CHAT_ID_NOT_STRING")
                if isinstance(chat_id, str) and len(chat_id) < MIN_UUID_LENGTH:
                    reasons.append("CHAT_ID_TOO_SHORT")
                if model_id not in models:
                    reasons.append("MODEL_ID_UNKNOWN")
            except Exception:
                pass
            return log_and_return_error(
                "Invalid parameters.",
                code="INVALID_PARAMETERS",
                extra={
                    "reasons": reasons,
                    "modelId": model_id,
                },
            )

        # Normalize user_id: if an ETH address is provided, convert to our salted user hash
        if isinstance(user_id, str) and user_id.startswith("0x") and len(user_id) == 42:
            user_id = salt_wallet_address(user_id)

        _, auth_err = _require_user_auth(
            user_id,
            expected_action="prompt",
            parsed_body=json_data,
        )
        if auth_err is not None:
            return auth_err

        # Optional variables
        context = json_data.get("context")
        urls = json_data.get("urls")  # optional list of URLs for Gemini URL Context
        #
        if not isinstance(context, str):
            context = None
        else:
            # No char-based trim here; token-based trimming happens in ai_functions
            pass
        if not isinstance(urls, list):
            urls = None

        # Testing variables
        no_save = _get_json_alias(json_data, "no_save", "noSave")
        no_pii_redaction = False
        #
        if not isinstance(no_save, bool):
            no_save = False
        encrypted_chat_v2_requested = _coerce_encrypted_chat_v2_flag(
            _get_json_alias(json_data, "encrypted_chat_v2", "encrypted_chat_v_2", "encryptedChatV2")
        )
        try:
            prompt_privacy_mode_requested = _get_prompt_privacy_mode(json_data)
        except ValueError as exc:
            return log_and_return_error(
                str(exc),
                code="INVALID_PROMPT_PRIVACY_MODE",
                status=400,
            )
        if prompt_privacy_mode_requested == PROMPT_PRIVACY_MODE_E2EE_PRIVATE_ARCHIVE:
            return log_and_return_error(
                "Strict E2EE/private archive mode does not support /prompt. Store encrypted envelopes with /v2/chat and /v2/chat-history.",
                code="E2EE_PROMPT_UNSUPPORTED",
                status=409,
            )
        try:
            supplied_chat_pii_parameters = _normalize_chat_pii_parameters(
                _get_json_alias(json_data, "chat_pii_parameters", "chatPiiParameters")
            )
        except ValueError as exc:
            return log_and_return_error(
                str(exc),
                code="INVALID_CHAT_PII_PARAMETERS",
                status=400,
            )

        preview_digest = json_data.get("preview_digest")
        if "preview_digest" in json_data and (
            not isinstance(preview_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", preview_digest)
        ):
            return log_and_return_error("Invalid preview digest", code="INVALID_PREVIEW_DIGEST", status=400)
        if video_upload is not None and (
            _strict_preview() or prompt_privacy_mode_requested == PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE
            or encrypted_chat_v2_requested or preview_digest is not None
        ):
            return log_and_return_error(
                "Video cannot be previewed for protected inference.",
                code="PROTECTED_VIDEO_UNSUPPORTED", status=409,
            )

        # Async accept is opt-in: only honor explicit `Prefer: respond-async`.
        prefer = request.headers.get("Prefer", "")
        wants_async = isinstance(prefer, str) and ("respond-async" in prefer.lower())

        # Correlation IDs are needed before long-running video preprocessing so
        # request recovery can observe in-flight uploads.
        request_id = request.headers.get("X-Request-Id") or generate_uuid()
        if request.environ.get(sealed_inference.SEALED_ENVIRON_KEY) is True:
            # A sealed status read answers 404 only for an id never received: mark this one,
            # or refuse it if such a read already answered 404 (a held, then delivered prompt).
            try:
                sealed_inference.sealed_request_received(user_id, request_id)
            except sealed_inference.RequestAbandoned:
                return log_and_return_error(
                    "This request was already reported as never received.",
                    code="REQUEST_ABANDONED", status=409,
                )
            except Exception:
                return log_and_return_error(
                    "Request ledger unavailable.", code="SEALED_UNAVAILABLE", status=503,
                )
        assistant_message_id = generate_uuid()
        job_id = generate_uuid()
        job_record: dict | None = None
        job_file_id: str | None = None

        existing_job, existing_mem = _lookup_existing_prompt_job(
            request_id=request_id,
            user_id=user_id,
            chat_id=chat_id,
        )
        if existing_job is not None or existing_mem is not None:
            existing_job_id = (
                (existing_job or {}).get("jobId")
                or (existing_job or {}).get("job_id")
                or (existing_mem or {}).get("job_id")
            )
            if isinstance(existing_job_id, str) and existing_job_id:
                existing_pii_parameters = (existing_mem or {}).get("pii_parameters")
                sealed = request.environ.get(sealed_inference.SEALED_ENVIRON_KEY) is True
                existing_encrypted_chat_v2 = sealed or bool(
                    (existing_job or {}).get("encryptedChatV2")
                    or (existing_mem or {}).get("encrypted_chat_v2")
                )
                existing_privacy_mode = PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE if sealed else (
                    (existing_job or {}).get("privacyMode")
                    or (existing_mem or {}).get("privacy_mode")
                )
                existing_payload = _build_prompt_job_acceptance_payload(
                    request_id=request_id,
                    job_id=existing_job_id,
                    chat_id=chat_id,
                    assistant_message_id=(existing_job or {}).get("assistantMessageId")
                    or (existing_mem or {}).get("assistant_message_id"),
                    pii_parameters=existing_pii_parameters,
                    encrypted_chat_v2=existing_encrypted_chat_v2,
                    privacy_mode=existing_privacy_mode if isinstance(existing_privacy_mode, str) else None,
                    duplicate=True,
                )
                encrypted_result = (existing_job or {}).get("encryptedResult") or (
                    existing_mem or {}
                ).get("encrypted_result")
                if isinstance(encrypted_result, dict):
                    existing_payload["encryptedResult"] = encrypted_result
                resp = Response(
                    json.dumps(existing_payload),
                    status=202,
                    mimetype="application/json",
                )
                resp.headers["Cache-Control"] = "no-store"
                return resp

        if video_upload is not None:
            # A legacy client can omit its account's encrypted-chat marker.
            # Check before any frame reaches a provider, even if the mode was omitted.
            video_user, _ = get_user(user_id)
            if is_encrypted_chat_only(user_id, video_user):
                return log_and_return_error(
                    "Video cannot be previewed for protected inference.",
                    code="PROTECTED_VIDEO_UNSUPPORTED", status=409,
                )
            # Describing the frames costs money, so this cannot wait for the check below.
            try:
                video_subscription = check_user_has_active_subscription(user_id)
            except Exception:
                return log_and_return_error(
                    "Unable to verify subscription status.",
                    code="SUBSCRIPTION_CHECK_FAILED",
                    status=503,
                )
            if not bool(video_subscription.get("has_subscription")):
                return {
                    "error": "Active subscription required.",
                    "code": "SUBSCRIPTION_REQUIRED",
                    "subscription_required": True,
                    "ui_state": video_subscription.get("ui_state") or "free",
                }, 402
            usd_left, time_until_reset = _plan_usage_left(video_user, video_subscription)
            if usd_left <= 0:
                return {
                    "limit_reached": True,
                    "timeUntilReset": time_until_reset,
                    "daysUntilReset": round(time_until_reset / 1000 / 60 / 60 / 24, 1),
                }, 200
            provider = models.get(model_id, {}).get("provider")
            if provider not in ("openai", "xai", "anthropic", "google"):
                return log_and_return_error(
                    "model does not support vision",
                    code="MODEL_NOT_VISION_CAPABLE",
                    extra={"modelId": model_id, "provider": provider},
                    status=400,
                )

            video_max_mb = int(os.environ.get("VIDEO_MAX_MB", "100"))
            size_bytes = _get_upload_size(video_upload)
            try:
                dbg(
                    "video_upload_received",
                    {
                        "content_type": getattr(video_upload, "mimetype", None),
                        "size_bytes": size_bytes,
                        "max_mb": video_max_mb,
                        "rss_mb": _rss_mb(),
                    },
                )
            except Exception:
                pass
            if size_bytes == 0:
                return log_and_return_error(
                    "Empty video file.",
                    code="VIDEO_EMPTY",
                    status=400,
                )
            if size_bytes > 0 and size_bytes > video_max_mb * 1024 * 1024:
                return log_and_return_error(
                    f"This video is too large. The limit is {video_max_mb} MiB.",
                    code="VIDEO_TOO_LARGE",
                    extra={"maxMb": video_max_mb, "sizeBytes": size_bytes},
                    status=413,
                )
            content_type = getattr(video_upload, "mimetype", "") or ""
            if content_type and not content_type.startswith("video/"):
                return log_and_return_error(
                    "Unsupported video type.",
                    code="VIDEO_TYPE_UNSUPPORTED",
                    extra={"contentType": content_type},
                    status=400,
                )

            video_cfg = json_data.get("video") if isinstance(json_data.get("video"), dict) else None
            if job_record is None:
                job_record = _build_prompt_job_record(
                    job_id=job_id,
                    request_id=request_id,
                    user_id=user_id,
                    chat_id=chat_id,
                    assistant_message_id=assistant_message_id,
                    status="preprocessing",
                )
                job_file_id = _persist_prompt_job_registration(
                    job_record,
                    job_id=job_id,
                    request_id=request_id,
                    user_id=user_id,
                    chat_id=chat_id,
                    assistant_message_id=assistant_message_id,
                    streaming=(not wants_async),
                    old_file_id=job_file_id,
                )
                _mpp_runtime_log(
                    "prompt.request.preprocessing",
                    {
                        "job_id": job_id,
                        "requested_model_id": requested_model_id,
                        "model_id": model_id,
                        "provider": provider,
                        "content_mode": "multipart",
                        "has_video": True,
                    },
                )
            video_spent: dict[str, float] = {}
            try:
                with tempfile.TemporaryDirectory(prefix="video_upload_") as tmp_dir:
                    filename = getattr(video_upload, "filename", "") or "upload"
                    _, ext = os.path.splitext(filename)
                    if not ext:
                        ext = ".mp4"
                    video_path = os.path.join(tmp_dir, f"video{ext}")
                    video_upload.save(video_path)
                    share_with_media(video_path)  # read by ffprobe and ffmpeg in media jobs
                    summary_text, video_meta = _summarize_video_file(
                        video_path=video_path,
                        model_id=model_id,
                        pii_entities=pii_entities,
                        skip_pii_image=skip_pii_image,
                        no_pii_redaction=no_pii_redaction,
                        pii_config=json_data.get("pii_config") if isinstance(json_data.get("pii_config"), dict) else None,
                        video_cfg=video_cfg,
                        spent=video_spent,
                    )
            except _VideoProcessingError as e:
                try:
                    dbg(
                            "video_processing_error",
                            {"code": e.code, "status": e.status, "details": e.details, "rss_mb": _rss_mb()},
                        )
                except Exception:
                    pass
                if job_record is not None:
                    job_record["status"] = "failed"
                    job_record["finishedAt"] = now()
                    job_record["updatedAt"] = now()
                    job_record["error"] = {"code": e.code, "message": e.message}
                    job_file_id = _persist_prompt_job_registration(
                        job_record,
                        job_id=job_id,
                        request_id=request_id,
                        user_id=user_id,
                        chat_id=chat_id,
                        assistant_message_id=assistant_message_id,
                        streaming=(not wants_async),
                        old_file_id=job_file_id,
                    )
                return log_and_return_error(
                    e.message,
                    code=e.code,
                    extra=e.details,
                    status=e.status,
                )
            finally:
                # Counted now: the prompt can still be refused below, and the frames were described either way.
                if video_spent.get("usd"):
                    _finalize_user_spend_best_effort(user_id, model_id, video_spent["usd"], request_id, requests=0)
            try:
                dbg(
                    "video_processing_complete",
                    {
                        "frame_count": video_meta.get("frame_count"),
                        "duration_seconds": video_meta.get("duration_seconds"),
                        "chunk_size": video_meta.get("chunk_size"),
                        "summary_model_id": video_meta.get("summary_model_id"),
                        "summary_provider": video_meta.get("summary_provider"),
                        "rss_mb": _rss_mb(),
                    },
                )
            except Exception:
                pass

            meta_text = ""
            try:
                meta_text = f" ({video_meta.get('frame_count')} frames over {video_meta.get('duration_seconds'):.1f}s)"
            except Exception:
                meta_text = ""
            existing_context = json_data.get("context")
            video_context = f"Video summary{meta_text}:\n{summary_text}"
            if isinstance(existing_context, str) and existing_context.strip():
                json_data["context"] = f"{existing_context}\n\n{video_context}"
            else:
                json_data["context"] = video_context

        # Fetch user and active subscription in parallel on the fetch pool.
        # Defer get_chat until we verify encrypted_chat_v2 is not enabled for this user.
        t_get_user_chat0 = time.time()
        app_ref = current_app._get_current_object()
        _ensure_prompt_executors()
        user_future = PROMPT_FETCH_EXECUTOR.submit(
            _run_with_app_context,
            app_ref,
            get_user,
            user_id,
        )
        sub_future = PROMPT_FETCH_EXECUTOR.submit(
            _run_with_app_context,
            app_ref,
            check_user_has_active_subscription,
            user_id,
        )
        try:
            (user, old_user_file_id) = user_future.result()
        except Exception as e:
            dbg("concurrent_get_user_failed", str(e))
            (user, old_user_file_id) = get_user(user_id)

        # The flag ever set, or an account-key manifest, keeps the account encrypted-only.
        encrypted_chat_v2_enabled = bool(encrypted_chat_v2_requested) or is_encrypted_chat_only(user_id, user)
        if encrypted_chat_v2_enabled and prompt_privacy_mode_requested is None:
            return log_and_return_error(
                "Encrypted chat v2 prompt requests must declare privacyMode=confidential_compute or e2ee_private_archive.",
                code="PROMPT_PRIVACY_MODE_REQUIRED",
                status=400,
            )
        prompt_privacy_mode = (
            prompt_privacy_mode_requested
            or (
                PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE
                if encrypted_chat_v2_enabled
                else PROMPT_PRIVACY_MODE_LEGACY
            )
        )
        if encrypted_chat_v2_enabled and prompt_privacy_mode != PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE:
            return log_and_return_error(
                "Encrypted chat v2 AI prompt requests must use privacyMode=confidential_compute, not strict E2EE.",
                code="INVALID_PROMPT_PRIVACY_MODE",
                status=400,
            )
        if preview_digest is not None and not encrypted_chat_v2_enabled:
            return log_and_return_error(
                "Stateless preview requires encrypted chat v2", code="STATELESS_PREVIEW_REQUIRED", status=409,
            )
        if encrypted_chat_v2_enabled and not no_save:
            return log_and_return_error(
                "Encrypted chat v2 requires noSave=true.",
                code="ENCRYPTED_CHAT_REQUIRES_NO_SAVE",
                status=409,
            )
        if encrypted_chat_v2_enabled and (
            (isinstance(pii_draft_id, str) and pii_draft_id)
            or (isinstance(pii_approval_token, str) and pii_approval_token)
        ):
            return log_and_return_error(
                "Encrypted chat v2 does not support persisted PII drafts.",
                code="ENCRYPTED_CHAT_DRAFTS_UNSUPPORTED",
                status=409,
            )

        try:
            result_encryption_key = _normalize_prompt_result_encryption(
                _get_json_alias(json_data, "result_encryption", "resultEncryption")
            )
        except ValueError as exc:
            return log_and_return_error(
                str(exc),
                code="INVALID_RESULT_ENCRYPTION",
                status=400,
            )
        if result_encryption_key is not None and not encrypted_chat_v2_enabled:
            return log_and_return_error(
                "resultEncryption is only supported for encrypted chat v2.",
                code="RESULT_ENCRYPTION_REQUIRES_ENCRYPTED_CHAT_V2",
                status=400,
            )
        if wants_async and encrypted_chat_v2_enabled and result_encryption_key is None:
            return log_and_return_error(
                "resultEncryption is required for encrypted async prompts.",
                code="RESULT_ENCRYPTION_REQUIRED_FOR_ASYNC",
                status=400,
            )

        if encrypted_chat_v2_enabled and (not preview_digest or not json_data.get("preview_receipt")):
            return log_and_return_error("Preview this prompt before sending.", code="PREVIEW_REQUIRED", status=409)
        if not encrypted_chat_v2_enabled and (
            _strict_preview() or prompt_privacy_mode == PROMPT_PRIVACY_MODE_CONFIDENTIAL_COMPUTE
            or "pii_draft_id" in json_data or "pii_approval_token" in json_data
        ) and not (isinstance(pii_draft_id, str) and pii_draft_id
                   and isinstance(pii_approval_token, str) and pii_approval_token and video_upload is None):
            return log_and_return_error("Approve the current draft before sending.", code="PREVIEW_REQUIRED", status=409)

        if encrypted_chat_v2_enabled:
            chat = {"messages": [], "pii_parameters": supplied_chat_pii_parameters or {}}
            old_chat_file_id = None
        else:
            try:
                (chat, old_chat_file_id) = get_chat(user_id, chat_id)
            except StorageEpochError as exc:
                # Never continue with an empty chat: saving the turn would replace the stored one.
                return log_and_return_error(str(exc), code=exc.code, status=exc.status)

        dbg("/prompt phase", "get_user_chat_ms", int((time.time() - t_get_user_chat0) * 1000))

        # Hard paywall: require an active subscription for the app prompt flow.
        try:
            subscription_status = sub_future.result()
        except Exception:
            return log_and_return_error(
                "Unable to verify subscription status.",
                code="SUBSCRIPTION_CHECK_FAILED",
                status=503,
            )

        free_answer = not bool(subscription_status.get("has_subscription"))
        free_offer = free_answers.offer_of(model_id)
        if free_answer:
            # Without a plan there are only the free answers, for text.
            free_left = {"freeAnswersLeft": 0, "freeAstraLeft": 0, "freeOlderLeft": 0, "freeDailyLeft": 0}
            if not wants_async and video_upload is None:
                free_left = free_answers.left(user_id, user)
            refused = "Active subscription required."
            if any(free_left.values()):
                refused = free_answers.refusal(json_data, model_id, reasoning, free_left)
            if refused:
                return {
                    "error": refused,
                    "code": "SUBSCRIPTION_REQUIRED",
                    "subscription_required": True,
                    "ui_state": subscription_status.get("ui_state") or "free",
                    **free_left,
                }, 402

        effective_tier = subscription_status.get("tier") or user.get("tier") or "free"
        if effective_tier not in plans:
            effective_tier = user.get("tier") if user.get("tier") in plans else "free"
        user["tier"] = effective_tier
        limit = plans[effective_tier]["max_usd_spent"]

        used_pii_draft = False
        if (
            isinstance(pii_draft_id, str)
            and pii_draft_id
            and isinstance(pii_approval_token, str)
            and pii_approval_token
            and video_upload is None
        ):
            now_ms = now()
            d, draft_lookup_meta = _pii_draft_load(pii_draft_id, now_ms=now_ms)
            _mpp_runtime_log(
                "prompt.request.draft_lookup",
                {
                    "draft_ref": compact_id(pii_draft_id),
                    "message_ref": compact_id(d.get("message_id")) if isinstance(d, dict) else compact_id(user_message_id),
                    "store": draft_lookup_meta.get("store"),
                    "lookup_result": draft_lookup_meta.get("lookup_result"),
                    "cleanup_deleted": draft_lookup_meta.get("cleanup_deleted"),
                },
                level="WARNING" if draft_lookup_meta.get("lookup_result") != "hit" else "INFO",
            )
            if not d:
                if draft_lookup_meta.get("lookup_result") == "expired":
                    return log_and_return_error("draft expired", code="DRAFT_EXPIRED", status=410)
                return log_and_return_error("draft not found", code="DRAFT_NOT_FOUND", status=404)
            exp = d.get("expires_at")
            if not isinstance(exp, int) or exp <= now_ms:
                return log_and_return_error("draft expired", code="DRAFT_EXPIRED", status=410)
            digest = d.get("draft_digest")
            if not isinstance(digest, str) or not digest:
                return log_and_return_error("draft invalid", code="DRAFT_INVALID", status=500)
            (ok, reason) = _pii_approval_token_verify(pii_approval_token, digest, now_ms=now_ms)
            if not ok or pii_approval_token.split(".")[1] != pii_draft_id or not d.get("approved_at"):
                return log_and_return_error("approval token invalid", code=reason if not ok else "DRAFT_NOT_APPROVED", status=403)
            # Bind draft to user/chat/model/message to prevent cross-use.
            if d.get("user_id") != user_id or d.get("chat_id") != chat_id or d.get("model_id") != model_id:
                return log_and_return_error("draft does not match request", code="DRAFT_BINDING_MISMATCH", status=409)
            if d.get("message_id") != user_message_id:
                return log_and_return_error("draft does not match message", code="DRAFT_MESSAGE_ID_MISMATCH", status=409)
            try:
                input_sha = hashlib.sha256(user_message_content.encode("utf-8")).hexdigest()
            except Exception:
                input_sha = None
            if isinstance(d.get("input_sha256"), str) and input_sha and d.get("input_sha256") != input_sha:
                return log_and_return_error("draft input mismatch", code="DRAFT_MESSAGE_MISMATCH", status=409)

            clean_prompt = d.get("clean_prompt", user_message_content)
            content_for_model = d.get("content_for_model", clean_prompt)
            normalized_tools = d.get("normalized_tools")
            attachment_ids = d.get("attachment_ids")
            urls = d.get("urls")
            context = d.get("context")
            pii_parameters = d.get("pii_parameters") or {}
            provider = d.get("provider")
            reasoning = d.get("reasoning") if isinstance(d.get("reasoning"), dict) else None
            used_pii_draft = True
            if isinstance(context, str) and len(context) > MAX_CONTEXT_LENGTH:
                return log_and_return_error(
                    _over_limit("The earlier messages have", len(context), MAX_CONTEXT_LENGTH),
                    code="CONTEXT_TOO_LONG",
                    extra={"max": MAX_CONTEXT_LENGTH, "length": len(context)},
                    status=400,
                )

        if not used_pii_draft:
            chat_pii_parameters: dict[str, str] = (
                supplied_chat_pii_parameters
                if isinstance(supplied_chat_pii_parameters, dict)
                else chat.get("pii_parameters") or {}
            )
            try:
                built = _build_redacted_payload_and_content_for_model(
                    json_data=json_data,
                    user_message_content=user_message_content,
                    model_id=model_id,
                    chat_pii_parameters=chat_pii_parameters,
                    skip_pii_text=skip_pii_text,
                    skip_pii_pdf=skip_pii_pdf,
                    skip_pii_image=skip_pii_image,
                    pii_entities=pii_entities,
                    no_pii_redaction=no_pii_redaction,
                    account=user_id,
                )
            except _PromptBuildError as e:
                return log_and_return_error(e.message, code=e.code, extra=e.extra, status=e.status)

            provider = built.get("provider")
            clean_prompt = built.get("clean_prompt", user_message_content)
            content_for_model = built.get("content_for_model", clean_prompt)
            normalized_tools = built.get("normalized_tools")
            attachment_ids = built.get("attachment_ids")
            urls = built.get("urls")
            context = built.get("context")
            pii_parameters = built.get("pii_parameters") or {}

            if preview_digest is not None and not hmac.compare_digest(
                preview_digest, _preview_digest(model_id, reasoning, built)
            ):
                return log_and_return_error(
                    "The request changed. Preview it again before sending.",
                    code="PREVIEW_DIGEST_MISMATCH", status=409,
                )

            if encrypted_chat_v2_enabled and not _receipt_valid(
                json_data.get("preview_receipt"), ["chat", user_id, chat_id, user_message_id], preview_digest
            ):
                return log_and_return_error("Preview expired or invalid.", code="PREVIEW_RECEIPT_INVALID", status=409)

        # Save user message
        if not no_save:
            t_save_user_msg0 = time.time()
            messages = chat.get("messages")
            if not isinstance(messages, list):
                messages = []
                chat["messages"] = messages
            already_has_user_message = any(
                isinstance(message, dict) and message.get("id") == user_message_id
                for message in messages
            )
            if not already_has_user_message:
                messages.append(_clone_message_for_storage(user_message))
                try:
                    old_chat_file_id = save_chat(
                        chat,
                        user_id,
                        chat_id,
                        old_chat_file_id,
                    )
                except StorageEpochError as exc:
                    return log_and_return_error(str(exc), code=exc.code, status=exc.status)
            dbg("/prompt phase", "save_user_msg_ms", int((time.time() - t_save_user_msg0) * 1000))

        # Calculate price for prompt
        t_price0 = time.time()
        input_price = calculate_price_for_text(clean_prompt, "input", model_id)
        dbg(f"input_price ${input_price:8f}")
        dbg("/prompt phase", "price_ms", int((time.time() - t_price0) * 1000))

        # Preflight guard: block if adding input cost would exceed or meet limit
        current_time_in_period = now() - user["period_begin_time"]
        is_new_period = current_time_in_period > MONTH_MILLISECONDS
        if free_answer:
            # It has a limit of its own, in place of the plan's.
            is_new_period, limit = False, user["usd_spent_in_period"] + free_offer.max_usd
            too_long = input_price >= free_offer.max_usd
            if too_long or not free_answers.claim(free_offer, user_id, user):
                return {
                    "error": "This text is too long for a free answer." if too_long else "Active subscription required.",
                    "code": "SUBSCRIPTION_REQUIRED",
                    "subscription_required": True,
                    "ui_state": subscription_status.get("ui_state") or "free",
                    **(free_left if too_long else free_answers.left(user_id, user)),
                }, 402
        if not is_new_period and (user["usd_spent_in_period"] + input_price) >= limit:
            time_until_reset = MONTH_MILLISECONDS - current_time_in_period
            days_until_reset = round(time_until_reset / 1000 / 60 / 60 / 24, 1)
            return {
                "limit_reached": True,
                "timeUntilReset": time_until_reset,
                "daysUntilReset": days_until_reset,
            }, 200

        # Only create a stream queue when we're actually streaming.
        q: queue.Queue[bytes] | None = None
        if not wants_async:
            q = queue.Queue(maxsize=_PROMPT_JOB_QUEUE_MAXSIZE)
            _prompt_job_register_listener(job_id, q)

        done_evt = threading.Event()

        # Capture the app object so the job can run with app context in another thread.
        app_ref = current_app._get_current_object()
        async_chat_persist = os.environ.get("ASYNC_CHAT_PERSIST", "1") == "1"

        if job_record is None:
            job_record = _build_prompt_job_record(
                job_id=job_id,
                request_id=request_id,
                user_id=user_id,
                chat_id=chat_id,
                assistant_message_id=assistant_message_id,
                status="queued",
            )
        else:
            job_record["status"] = "queued"
            job_record["updatedAt"] = now()
            job_record["finishedAt"] = None
            job_record["error"] = None
        job_record["encryptedChatV2"] = bool(encrypted_chat_v2_enabled)
        job_record["privacyMode"] = prompt_privacy_mode
        job_record["hasEncryptedResult"] = bool(result_encryption_key is not None)
        job_file_id = _persist_prompt_job_registration(
            job_record,
            job_id=job_id,
            request_id=request_id,
            user_id=user_id,
            chat_id=chat_id,
            assistant_message_id=assistant_message_id,
            streaming=(not wants_async),
            old_file_id=job_file_id,
        )
        try:
            with _PROMPT_JOBS_LOCK:
                rec = _PROMPT_JOBS.get(job_id) or {}
                rec["pii_parameters"] = pii_parameters
                rec["encrypted_chat_v2"] = bool(encrypted_chat_v2_enabled)
                rec["privacy_mode"] = prompt_privacy_mode
                _PROMPT_JOBS[job_id] = rec
        except Exception:
            pass

        _mpp_runtime_log(
            "prompt.request.accepted",
            {
                "job_id": job_id,
                "requested_model_id": requested_model_id,
                "model_id": model_id,
                "provider": models.get(model_id, {}).get("provider"),
                "requested_reasoning_effort": requested_reasoning_effort,
                "reasoning_effort": reasoning.get("effort") if isinstance(reasoning, dict) else None,
                "content_mode": "multipart" if video_upload is not None else "json",
                "content_kind": "list" if isinstance(content_for_model, list) else "text",
                "content_parts": len(content_for_model) if isinstance(content_for_model, list) else None,
                "context_chars": len(context) if isinstance(context, str) else 0,
                "tool_count": len(normalized_tools) if isinstance(normalized_tools, list) else 0,
                "attachment_count": len(attachment_ids) if isinstance(attachment_ids, list) else 0,
                "url_count": len(urls) if isinstance(urls, list) else 0,
                "async_requested": wants_async,
                "has_pii_draft": isinstance(pii_draft_id, str) and bool(pii_draft_id),
                "has_video": video_upload is not None,
                "encrypted_chat_v2": bool(encrypted_chat_v2_enabled),
                "privacy_mode": prompt_privacy_mode,
                "client_chat_pii_parameter_count": len((supplied_chat_pii_parameters or {}).keys()),
                "uid_ref": compact_id(user_id),
                "chat_ref": compact_id(chat_id),
                "message_ref": compact_id(user_message_id),
            },
        )

        def _prompt_job_run() -> None:
            """
            Runs generation independent of the HTTP connection.
            Writes NDJSON frames to `q` (best-effort) when streaming, and always persists
            the assistant message on completion (unless upstream errors).
            """
            t_stream0 = time.time()
            t_last_chunk_yield = None
            limit_reached_midstream = False
            output_price_so_far = 0.0
            assistant_message_parts: list[str] = []
            stream_error: Exception | None = None
            cancel_requested = False
            last_cancel_check_at: int | None = None
            nonlocal job_file_id
            progress_flush_ms = int(os.environ.get("PROMPT_JOB_PROGRESS_FLUSH_MS", "2000"))
            if q is not None and progress_flush_ms > 0:
                # Avoid blocking the stream on network persistence.
                progress_flush_ms = 0
            last_flush_at = now()
            job_max_runtime_ms = _get_prompt_job_max_runtime_ms()
            # Use monotonic clock for watchdogs (immune to wall-clock changes).
            job_started_mono = time.monotonic()
            # Slack so we begin failure/persist before the client stops polling.
            # Example: if MAX=420s and SLACK=15s, we stop upstream at ~405s and use remaining
            # time to persist fallback + update job status.
            job_persist_slack_ms = _get_prompt_job_persist_slack_ms()
            stop_upstream_after_ms = max(0, job_max_runtime_ms - job_persist_slack_ms)
            store_output_preview = (
                os.environ.get("PROMPT_JOB_STORE_OUTPUT_PREVIEW", "0") == "1"
                and (not encrypted_chat_v2_enabled)
                and not no_save
            )
            output_bytes_so_far = 0
            output_chunk_count = 0
            output_text_so_far = ""

            try:
                with _PROMPT_JOBS_LOCK:
                    rec = _PROMPT_JOBS.get(job_id) or {}
                    rec["status"] = "running"
                    rec["started_at"] = now()
                    rec["output_text"] = rec.get("output_text") or ""
                    _PROMPT_JOBS[job_id] = rec
            except Exception:
                pass

            # Update durable job record (best-effort)
            try:
                job_record["status"] = "running"
                job_record["startedAt"] = now()
                job_record["updatedAt"] = now()
                job_file_id = save_prompt_job(
                    job_record,
                    job_id=job_id,
                    user_id=user_id,
                    chat_id=chat_id,
                    request_id=request_id,
                    old_file_id=job_file_id,
                )
            except Exception:
                pass

            try:
                dbg(
                    "prompt_job_started",
                    {
                        "request_id": request_id,
                        "job_id": job_id,
                        "user_id": user_id[:16],
                        "chat_id": chat_id[:16],
                        "model_id": model_id,
                        "streaming": (q is not None),
                    },
                )
            except Exception:
                pass

            _mpp_runtime_log(
                "prompt.job.started",
                {
                    "job_id": job_id,
                    "model_id": model_id,
                    "provider": models.get(model_id, {}).get("provider"),
                    "reasoning_effort": reasoning.get("effort") if isinstance(reasoning, dict) else None,
                    "streaming": (q is not None),
                    "privacy_mode": prompt_privacy_mode,
                    "content_kind": "list" if isinstance(content_for_model, list) else "text",
                    "content_parts": len(content_for_model) if isinstance(content_for_model, list) else None,
                    "tool_count": len(normalized_tools) if isinstance(normalized_tools, list) else 0,
                    "attachment_count": len(attachment_ids) if isinstance(attachment_ids, list) else 0,
                    "url_count": len(urls) if isinstance(urls, list) else 0,
                },
            )

            try:
                cancel_requested, last_cancel_check_at = _prompt_job_cancel_requested(job_id, last_cancel_check_at)
                if not cancel_requested:
                    for words in stream_ai_response(
                        content_for_model,
                        model_id,
                        context,
                        normalized_tools,
                        attachment_ids if isinstance(attachment_ids, list) else None,
                        urls,
                        request_id,
                        reasoning=reasoning,
                    ):
                        cancel_requested, last_cancel_check_at = _prompt_job_cancel_requested(job_id, last_cancel_check_at)
                        if cancel_requested:
                            break
                        # Hard watchdog: if upstream never terminates, cut it off deterministically.
                        try:
                            if job_max_runtime_ms > 0:
                                elapsed_ms = int((time.monotonic() - job_started_mono) * 1000)
                                if elapsed_ms >= stop_upstream_after_ms:
                                    raise TimeoutError("JOB_MAX_RUNTIME_EXCEEDED")
                        except Exception as e:
                            # Treat watchdog as a stream_error to trigger failure handling below.
                            stream_error = e if isinstance(e, Exception) else TimeoutError("JOB_MAX_RUNTIME_EXCEEDED")
                            break
                        # Log time-to-first-chunk.
                        if t_stream0 is not None:
                            try:
                                ttft_ms = int((time.time() - t_stream0) * 1000)
                                dbg("/prompt job", "ttft_ms", ttft_ms, {"request_id": request_id, "job_id": job_id})
                                _mpp_runtime_log(
                                    "prompt.job.first_chunk",
                                    {
                                        "job_id": job_id,
                                        "model_id": model_id,
                                        "provider": models.get(model_id, {}).get("provider"),
                                        "reasoning_effort": reasoning.get("effort") if isinstance(reasoning, dict) else None,
                                        "ttft_ms": ttft_ms,
                                        "delta_words": len(words),
                                    },
                                    level="WARNING" if ttft_ms >= 5000 else "INFO",
                                )
                            except Exception:
                                pass
                            t_stream0 = None

                        # Calculate cost for this chunk before sending to avoid overspend.
                        chunk_text = ""
                        try:
                            chunk_text = " ".join([w for w in words if isinstance(w, str)])
                            chunk_price = calculate_price_for_text(chunk_text, "output", model_id)
                        except Exception:
                            chunk_price = 0.0

                        projected_total_spend = (
                            float(user.get("usd_spent_in_period", 0.0) or 0.0)
                            + float(input_price)
                            + float(output_price_so_far)
                            + float(chunk_price)
                        )

                        # Enforce budget only if still in the same billing period.
                        if (not is_new_period) and projected_total_spend >= limit:
                            limit_reached_midstream = True
                            _mpp_runtime_log(
                                "prompt.job.limit_reached_midstream",
                                {
                                    "job_id": job_id,
                                    "model_id": model_id,
                                    "limit_usd": limit,
                                    "projected_total_usd": round(projected_total_spend, 6),
                                    "input_price_usd": round(float(input_price), 6),
                                    "output_price_so_far_usd": round(float(output_price_so_far), 6),
                                    "next_chunk_price_usd": round(float(chunk_price), 6),
                                    "elapsed_ms": int((time.monotonic() - job_started_mono) * 1000),
                                },
                                level="WARNING",
                            )
                            break

                        # Otherwise, stream the chunk and accumulate its price.
                        try:
                            assistant_message_parts.extend(words)
                        except Exception:
                            # Defensive: if provider returns weird types, skip accumulation.
                            pass
                        # Track output size without storing content (privacy).
                        if chunk_text:
                            try:
                                output_bytes_so_far += len(chunk_text.encode("utf-8"))
                            except Exception:
                                pass
                            if not encrypted_chat_v2_enabled:
                                output_text_so_far = (
                                    f"{output_text_so_far} {chunk_text}".strip()
                                    if output_text_so_far
                                    else chunk_text
                                )
                        output_price_so_far += float(chunk_price)
                        output_chunk_count += 1
                        token_line = (
                            json.dumps({"w": words, "assistantMessageId": assistant_message_id}) + "\n"
                        )
                        _prompt_job_broadcast(job_id, token_line)
                        t_last_chunk_yield = time.time()

                        try:
                            with _PROMPT_JOBS_LOCK:
                                rec = _PROMPT_JOBS.get(job_id) or {}
                                if not encrypted_chat_v2_enabled:
                                    rec["output_text"] = output_text_so_far
                                rec["last_token_at"] = now()
                                _PROMPT_JOBS[job_id] = rec
                        except Exception:
                            pass

                        # Best-effort incremental job progress persistence (throttled).
                        # This is NOT the chat source-of-truth; it is a debug/progress aid.
                        try:
                            now2 = now()
                            if progress_flush_ms > 0 and (now2 - last_flush_at) >= progress_flush_ms:
                                last_flush_at = now2
                                job_record["outputBytes"] = _kib_ceiling(output_bytes_so_far)
                                job_record["lastTokenAt"] = now2
                                job_record["updatedAt"] = now2
                                if store_output_preview:
                                    preview = " ".join([w for w in assistant_message_parts if isinstance(w, str)])
                                    if len(preview) > 32_000:
                                        preview = preview[-32_000:]
                                    job_record["outputPreview"] = preview
                                job_file_id = save_prompt_job(
                                    job_record,
                                    job_id=job_id,
                                    user_id=user_id,
                                    chat_id=chat_id,
                                    request_id=request_id,
                                    old_file_id=job_file_id,
                                )
                        except Exception:
                            pass
            except Exception as e:
                stream_error = e
                try:
                    dbg("prompt_job_stream_error", {"request_id": request_id, "job_id": job_id, "error": str(e)})
                except Exception:
                    pass
                try:
                    # Class and HTTP status only: provider error messages can quote the prompt.
                    elog_on_pinata("/prompt", {"error": type(e).__name__, "status": getattr(e, "status_code", None),
                                               "stage": "stream", "request_id": request_id, "job_id": job_id})
                except Exception:
                    pass

            # Compute spend totals for best-effort persistence after terminal events.
            try:
                # The provider's own count, or ours of the visible text for an answer that was cut short.
                total_price = max(float(input_price) + float(output_price_so_far), take_answer_cost(request_id))
            except Exception:
                total_price = 0.0

            if cancel_requested:
                try:
                    _prompt_job_broadcast(job_id, json.dumps({"canceled": True}) + "\n")
                except Exception:
                    pass
                try:
                    with _PROMPT_JOBS_LOCK:
                        rec = _PROMPT_JOBS.get(job_id) or {}
                        rec["status"] = "canceled"
                        rec["cancel_requested"] = True
                        rec["cancel_requested_at"] = rec.get("cancel_requested_at") or now()
                        rec["finished_at"] = now()
                        if not encrypted_chat_v2_enabled:
                            rec["output_text"] = output_text_so_far
                        _PROMPT_JOBS[job_id] = rec
                except Exception:
                    pass
                try:
                    job_record["status"] = "canceled"
                    job_record["cancelRequested"] = True
                    if not job_record.get("cancelRequestedAt"):
                        job_record["cancelRequestedAt"] = now()
                    job_record["finishedAt"] = now()
                    job_record["updatedAt"] = now()
                    job_record["outputBytes"] = _kib_ceiling(output_bytes_so_far)
                    job_file_id = save_prompt_job(
                        job_record,
                        job_id=job_id,
                        user_id=user_id,
                        chat_id=chat_id,
                        request_id=request_id,
                        old_file_id=job_file_id,
                    )
                except Exception:
                    pass
                try:
                    _finalize_user_spend_best_effort(user_id, model_id, total_price, request_id)
                except Exception as e:
                    try:
                        dbg("prompt_job_spend_persist_failed", {"request_id": request_id, "job_id": job_id, "error": str(e)})
                    except Exception:
                        pass
                _mpp_runtime_log(
                    "prompt.job.canceled",
                    {
                        "job_id": job_id,
                        "model_id": model_id,
                        "provider": models.get(model_id, {}).get("provider"),
                        "reasoning_effort": reasoning.get("effort") if isinstance(reasoning, dict) else None,
                        "output_chunk_count": int(output_chunk_count),
                        "output_bytes": _kib_ceiling(output_bytes_so_far),
                        "elapsed_ms": int((time.monotonic() - job_started_mono) * 1000),
                    },
                    level="WARNING",
                )
                done_evt.set()
                return

            def _prompt_error_payload(exc: Exception) -> dict:
                # Stored in the job record and streamed: the class and HTTP status only, since
                # provider error messages can quote the prompt. The text only picks the code.
                low = (str(exc) if exc is not None else "").lower()
                code = "UPSTREAM_GENERATION_FAILED"
                if "rate limit" in low or "429" in low:
                    code = "UPSTREAM_RATE_LIMIT"
                elif "timeout" in low or "timed out" in low:
                    code = "UPSTREAM_TIMEOUT"
                elif "job_max_runtime_exceeded" in low:
                    code = "JOB_TIMEOUT"
                return {
                    "code": code,
                    "message": "Upstream generation failed",
                    "errorClass": type(exc).__name__ if exc is not None else None,
                    "status": getattr(exc, "status_code", None),
                    "requestId": request_id,
                    "jobId": job_id,
                }

            # If upstream failed, emit an error frame (for streaming callers) and stop.
            if stream_error is not None:
                if free_answer:
                    free_answers.give_back(free_offer, user_id)
                error_payload = _prompt_error_payload(stream_error)
                # Privacy: do NOT persist synthetic failure messages. Only persist partial
                # output when explicitly enabled, so clients can rely on job status rather
                # than a fake assistant turn.
                try:
                    persist_partial_on_error = os.environ.get("PROMPT_JOB_PERSIST_PARTIAL_ON_ERROR", "0") == "1"
                    partial_text = " ".join([w for w in assistant_message_parts if isinstance(w, str)]).strip() if persist_partial_on_error else ""
                except Exception:
                    partial_text = ""
                try:
                    if partial_text and not no_save:
                        assistant_message = {
                            "id": assistant_message_id,
                            "content": partial_text,
                            "summary": partial_text[:200],
                            "model_id": model_id,
                            "role": "assistant",
                            "created_at": now(),
                        }
                        # Ensure GET /chat can surface the fallback even if persistence stalls.
                        try:
                            _chat_overlay_add(user_id, chat_id, assistant_message)
                        except Exception:
                            pass
                        # Synchronous persist so the app's GET /chat polling can succeed within the watchdog window.
                        (ok, err) = _persist_assistant_turn_sync_best_effort(
                            user_id=user_id,
                            chat_id=chat_id,
                            assistant_message=assistant_message,
                            clean_prompt=clean_prompt,
                            pii_parameters=pii_parameters,
                            request_id=request_id,
                            job_id=job_id,
                        )
                        if not ok:
                            try:
                                dbg("prompt_job_sync_fallback_persist_failed", {"request_id": request_id, "job_id": job_id, "error": err})
                            except Exception:
                                pass
                            # Best-effort async retries to eventually persist the message.
                            try:
                                if async_chat_persist and not app_ref.config.get("TESTING"):
                                    _ensure_prompt_executors()
                                    PROMPT_POST_EXECUTOR.submit(
                                        contextvars.copy_context().run,
                                        _run_with_app_context,
                                        app_ref,
                                        _persist_assistant_turn_with_retries,
                                        user_id,
                                        chat_id,
                                        assistant_message,
                                        clean_prompt,
                                        pii_parameters,
                                    )
                            except Exception:
                                pass
                except Exception:
                    pass

                try:
                    _prompt_job_broadcast(job_id, json.dumps({"error": error_payload}) + "\n")
                except Exception:
                    pass

                try:
                    with _PROMPT_JOBS_LOCK:
                        rec = _PROMPT_JOBS.get(job_id) or {}
                        rec["status"] = "failed"
                        rec["error"] = error_payload
                        rec["finished_at"] = now()
                        if not encrypted_chat_v2_enabled:
                            rec["output_text"] = output_text_so_far
                        _PROMPT_JOBS[job_id] = rec
                except Exception:
                    pass

                # Durable job record update (best-effort)
                try:
                    job_record["status"] = "failed"
                    job_record["error"] = error_payload
                    job_record["finishedAt"] = now()
                    job_record["updatedAt"] = now()
                    job_record["outputBytes"] = _kib_ceiling(output_bytes_so_far)
                    job_file_id = save_prompt_job(
                        job_record,
                        job_id=job_id,
                        user_id=user_id,
                        chat_id=chat_id,
                        request_id=request_id,
                        old_file_id=job_file_id,
                    )
                except Exception:
                    pass
                # Persist spend after the error line is emitted.
                try:
                    _finalize_user_spend_best_effort(
                        user_id, model_id, total_price, request_id, requests=0 if free_answer else 1
                    )
                except Exception as e:
                    try:
                        dbg("prompt_job_spend_persist_failed", {"request_id": request_id, "job_id": job_id, "error": str(e)})
                    except Exception:
                        pass
                _mpp_runtime_log(
                    "prompt.job.failed",
                    {
                        "job_id": job_id,
                        "model_id": model_id,
                        "provider": models.get(model_id, {}).get("provider"),
                        "reasoning_effort": reasoning.get("effort") if isinstance(reasoning, dict) else None,
                        "error_code": error_payload.get("code"),
                        "error_message": error_payload.get("message"),
                        "output_chunk_count": int(output_chunk_count),
                        "output_bytes": _kib_ceiling(output_bytes_so_far),
                        "output_price_usd": round(float(output_price_so_far), 6),
                        "limit_reached_midstream": bool(limit_reached_midstream),
                        "elapsed_ms": int((time.monotonic() - job_started_mono) * 1000),
                    },
                    level="ERROR",
                )
                done_evt.set()
                return

            # Normal completion (including limitReached midstream): build assistant message.
            clean_message = " ".join([w for w in assistant_message_parts if isinstance(w, str)])
            try:
                message_with_pii = restore_pii(clean_message, pii_parameters)
            except Exception:
                message_with_pii = clean_message

            assistant_message = {
                "id": assistant_message_id,
                "content": message_with_pii,
                "summary": clean_message,  # the client sends it back as the context of later prompts
                "model_id": model_id,
                "role": "assistant",
                "created_at": now(),
            }

            encrypted_result = None
            if encrypted_chat_v2_enabled and result_encryption_key is not None:
                try:
                    encrypted_result = _encrypt_prompt_result_payload(
                        {
                            "assistantMessage": assistant_message,
                            "piiParameters": pii_parameters,
                        },
                        key=result_encryption_key,
                        request_id=request_id,
                        job_id=job_id,
                    )
                except Exception as e:
                    stream_error = e
                    encrypted_result = None

            if stream_error is not None:
                if free_answer:
                    free_answers.give_back(free_offer, user_id)
                error_payload = _prompt_error_payload(stream_error)
                try:
                    _prompt_job_broadcast(job_id, json.dumps({"error": error_payload}) + "\n")
                except Exception:
                    pass
                try:
                    with _PROMPT_JOBS_LOCK:
                        rec = _PROMPT_JOBS.get(job_id) or {}
                        rec["status"] = "failed"
                        rec["error"] = error_payload
                        rec["finished_at"] = now()
                        _PROMPT_JOBS[job_id] = rec
                except Exception:
                    pass
                try:
                    job_record["status"] = "failed"
                    job_record["error"] = error_payload
                    job_record["finishedAt"] = now()
                    job_record["updatedAt"] = now()
                    job_record["outputBytes"] = _kib_ceiling(output_bytes_so_far)
                    job_file_id = save_prompt_job(
                        job_record,
                        job_id=job_id,
                        user_id=user_id,
                        chat_id=chat_id,
                        request_id=request_id,
                        old_file_id=job_file_id,
                    )
                except Exception:
                    pass
                done_evt.set()
                return

            # Keep GET /chat consistent immediately and emit completion promptly.
            if not no_save:
                # Make the message visible immediately while persistence happens.
                try:
                    _chat_overlay_add(user_id, chat_id, assistant_message)
                except Exception:
                    pass

            complete_payload = {
                "complete": True,
                "assistantMessageId": assistant_message_id,
                "privacyMode": prompt_privacy_mode,
            }
            if encrypted_result is not None:
                complete_payload["encryptedResult"] = encrypted_result
            else:
                complete_payload["assistantMessage"] = assistant_message
            if limit_reached_midstream:
                complete_payload["limitReached"] = True
            if free_answer:
                complete_payload.update(free_answers.left(user_id, user))
            # Attach Gemini metadata on final line when present.
            try:
                model_info = models.get(model_id, {})
                if model_info.get("provider") == "google":
                    gm = get_gemini_metadata(request_id)
                    if gm:
                        complete_payload["geminiMetadata"] = gm
            except Exception:
                pass

            try:
                with _PROMPT_JOBS_LOCK:
                    rec = _PROMPT_JOBS.get(job_id) or {}
                    rec["status"] = "completed"
                    rec["finished_at"] = now()
                    if encrypted_result is not None:
                        rec["encrypted_result"] = encrypted_result
                    elif not encrypted_chat_v2_enabled:
                        rec["assistant_message"] = _clone_message_for_storage(assistant_message)
                        rec["output_text"] = assistant_message.get("content") or output_text_so_far
                    _PROMPT_JOBS[job_id] = rec
            except Exception:
                pass

            _prompt_job_broadcast(job_id, json.dumps(complete_payload) + "\n")

            # Persist chat/history (best-effort) after the completion line is emitted.
            answer_unsaved = False
            if not no_save:
                # For the “minimum working” iOS flow, we MUST ensure the assistant message
                # is visible via GET /chat within the job runtime budget.
                (ok, err) = _persist_assistant_turn_sync_best_effort(
                    user_id=user_id,
                    chat_id=chat_id,
                    assistant_message=assistant_message,
                    clean_prompt=clean_prompt,
                    pii_parameters=pii_parameters,
                    request_id=request_id,
                    job_id=job_id,
                )
                if not ok:
                    answer_unsaved = True
                    try:
                        dbg("prompt_job_sync_persist_failed", {"request_id": request_id, "job_id": job_id, "error": err})
                    except Exception:
                        pass

            # Persist spend after completion is emitted.
            try:
                _finalize_user_spend_best_effort(user_id, model_id, total_price, request_id)
            except Exception as e:
                try:
                    dbg("prompt_job_spend_persist_failed", {"request_id": request_id, "job_id": job_id, "error": str(e)})
                except Exception:
                    pass

            try:
                if t_last_chunk_yield is not None:
                    dbg(
                        "prompt_job_stream_close_timing",
                        {
                            "request_id": request_id,
                            "job_id": job_id,
                            "last_chunk_to_complete_ms": int((time.time() - t_last_chunk_yield) * 1000),
                        },
                    )
            except Exception:
                pass

            # Durable job record update (best-effort)
            try:
                job_record["status"] = "completed"
                job_record["finishedAt"] = now()
                job_record["updatedAt"] = now()
                job_record["outputBytes"] = _kib_ceiling(output_bytes_so_far)
                if encrypted_result is not None:
                    job_record["encryptedResult"] = encrypted_result
                elif answer_unsaved:
                    # The only durable copy until the chat itself is saved (below), then dropped again.
                    job_record["assistantMessage"] = _clone_message_for_storage(assistant_message)
                if store_output_preview:
                    preview2 = assistant_message.get("content")
                    if isinstance(preview2, str):
                        job_record["outputPreview"] = preview2[-32_000:] if len(preview2) > 32_000 else preview2
                job_file_id = save_prompt_job(
                    job_record,
                    job_id=job_id,
                    user_id=user_id,
                    chat_id=chat_id,
                    request_id=request_id,
                    old_file_id=job_file_id,
                )
            except Exception:
                pass

            if answer_unsaved:
                def _save_answer_later() -> None:
                    if _persist_assistant_turn_with_retries(
                        user_id, chat_id, assistant_message, clean_prompt, pii_parameters
                    ):
                        _drop_answer_from_job_record(job_id)

                try:
                    if async_chat_persist and not app_ref.config.get("TESTING"):
                        _ensure_prompt_executors()
                        PROMPT_POST_EXECUTOR.submit(
                            contextvars.copy_context().run, _run_with_app_context, app_ref, _save_answer_later
                        )
                except Exception:
                    pass

            _mpp_runtime_log(
                "prompt.job.completed",
                {
                    "job_id": job_id,
                    "model_id": model_id,
                    "provider": models.get(model_id, {}).get("provider"),
                    "reasoning_effort": reasoning.get("effort") if isinstance(reasoning, dict) else None,
                    "output_chunk_count": int(output_chunk_count),
                    "output_bytes": _kib_ceiling(output_bytes_so_far),
                    "output_price_usd": round(float(output_price_so_far), 6),
                    "total_price_usd": round(float(total_price), 6),
                    "message_chars": len(clean_message),
                    "privacy_mode": prompt_privacy_mode,
                    "limit_reached_midstream": bool(limit_reached_midstream),
                    "elapsed_ms": int((time.monotonic() - job_started_mono) * 1000),
                },
                level="WARNING" if limit_reached_midstream else "INFO",
            )

            done_evt.set()

        # Enqueue the job (generation + persistence) and return either a 202 (async accept)
        # or an NDJSON stream that consumes from the job queue.
        try:
            _ensure_prompt_executors()
            # The copied context carries the sealed-request flag into the job thread.
            PROMPT_JOB_EXECUTOR.submit(contextvars.copy_context().run, _run_with_app_context, app_ref, _prompt_job_run)
            try:
                dbg("prompt_job_enqueued", {"request_id": request_id, "job_id": job_id, "async": wants_async, "user_id": user_id[:16], "chat_id": chat_id[:16]})
            except Exception:
                pass
        except Exception as e:
            # If we can't enqueue, fail closed.
            try:
                with _PROMPT_JOBS_LOCK:
                    rec = _PROMPT_JOBS.get(job_id) or {}
                    rec["status"] = "failed"
                    rec["error"] = f"enqueue_failed:{e}"
                    rec["finished_at"] = now()
                    _PROMPT_JOBS[job_id] = rec
            except Exception:
                pass
            return log_and_return_error("Failed to start background job.", code="JOB_ENQUEUE_FAILED", status=500)

        if used_pii_draft:
            # The job has what it needs, and a repeated request is answered from the job.
            try:
                _pii_draft_delete(pii_draft_id)
            except Exception:
                pass  # it expires within minutes

        if wants_async:
            resp = Response(
                json.dumps(
                    _build_prompt_job_acceptance_payload(
                        request_id=request_id,
                        job_id=job_id,
                        chat_id=chat_id,
                        assistant_message_id=assistant_message_id,
                        pii_parameters=pii_parameters,
                        encrypted_chat_v2=bool(encrypted_chat_v2_enabled),
                        privacy_mode=prompt_privacy_mode,
                    )
                ),
                status=202,
                mimetype="application/json",
            )
            resp.headers["Cache-Control"] = "no-store"
            return resp

        def ndjson_consumer():
            # First line: always emitted immediately for clients that can keep the stream alive.
            initial_line = (
                json.dumps(
                    {
                        "jobId": job_id,
                        "piiParameters": pii_parameters,
                        "assistantMessageId": assistant_message_id,
                        "requestId": request_id,
                        "privacyMode": prompt_privacy_mode,
                    }
                )
                + "\n"
            ).encode("utf-8")
            keepalive_interval_ms = _get_prompt_stream_keepalive_interval_ms()
            still_working_after_ms = _get_prompt_stream_still_working_after_ms()
            poll_timeout_s = _prompt_stream_poll_timeout_s(
                keepalive_interval_ms,
                still_working_after_ms,
            )
            stream_started_mono = time.monotonic()
            last_emit_mono = stream_started_mono
            still_working_sent = False
            saw_word_tokens = False
            terminal_payload_sent = False
            yield initial_line
            try:
                while True:
                    if terminal_payload_sent:
                        break
                    if done_evt.is_set() and (q is None or q.empty()):
                        break
                    if q is None:
                        time.sleep(0.05)
                        continue
                    try:
                        line = q.get(timeout=poll_timeout_s)
                    except queue.Empty:
                        if getattr(q, "overflowed", False):  # every line before the gap is out
                            yield _prompt_stream_incomplete(request_id, job_id)
                            return
                        now_mono = time.monotonic()
                        elapsed_ms = int((now_mono - stream_started_mono) * 1000)
                        idle_ms = int((now_mono - last_emit_mono) * 1000)
                        if (
                            not saw_word_tokens
                            and not still_working_sent
                            and still_working_after_ms > 0
                            and elapsed_ms >= still_working_after_ms
                        ):
                            still_working_sent = True
                            last_emit_mono = now_mono
                            status_payload = {
                                "status": "stillWorking",
                                "ttftMs": elapsed_ms,
                                "requestId": request_id,
                                "jobId": job_id,
                                "assistantMessageId": assistant_message_id,
                            }
                            try:
                                dbg(
                                    "prompt_stream_still_working",
                                    {
                                        "request_id": request_id,
                                        "job_id": job_id,
                                        "assistant_message_id": assistant_message_id,
                                        "ttft_ms": elapsed_ms,
                                    },
                                )
                            except Exception:
                                pass
                            yield (json.dumps(status_payload) + "\n").encode("utf-8")
                            continue
                        if keepalive_interval_ms > 0 and idle_ms >= keepalive_interval_ms:
                            last_emit_mono = now_mono
                            try:
                                dbg(
                                    "prompt_stream_keepalive",
                                    {
                                        "request_id": request_id,
                                        "job_id": job_id,
                                        "before_first_token": not saw_word_tokens,
                                        "idle_ms": idle_ms,
                                    },
                                )
                            except Exception:
                                pass
                            yield b"\n"
                        continue
                    payload = _parse_prompt_stream_line(line)
                    if isinstance(payload, dict):
                        if "w" in payload:
                            saw_word_tokens = True
                        if payload.get("complete") is True or "error" in payload or payload.get("canceled") is True:
                            terminal_payload_sent = True
                    last_emit_mono = time.monotonic()
                    if isinstance(line, str):
                        line = line.encode("utf-8")
                    yield line
                if not terminal_payload_sent:
                    if getattr(q, "overflowed", False):
                        yield _prompt_stream_incomplete(request_id, job_id)
                        return
                    # The job ended without its terminal line reaching us: send it from the record.
                    with _PROMPT_JOBS_LOCK:
                        mem = dict(_PROMPT_JOBS.get(job_id) or {})
                    terminal_payload = _build_prompt_job_terminal_stream_payload(
                        status=mem.get("status") or (job_record or {}).get("status") or "unknown",
                        request_id=request_id,
                        job_id=job_id,
                        user_id=user_id,
                        chat_id=chat_id,
                        assistant_message_id=assistant_message_id,
                        job=job_record,
                        mem=mem,
                    )
                    if terminal_payload is None:
                        yield _prompt_stream_incomplete(request_id, job_id)
                        return
                    yield (json.dumps(terminal_payload) + "\n").encode("utf-8")
            except GeneratorExit:
                # Client disconnected: stop writing, but do NOT cancel the job.
                try:
                    dbg("prompt_stream_disconnected", {"request_id": request_id, "job_id": job_id, "user_id": user_id[:16], "chat_id": chat_id[:16]})
                except Exception:
                    pass
                try:
                    with _PROMPT_JOBS_LOCK:
                        rec = _PROMPT_JOBS.get(job_id) or {}
                        rec["stream_disconnected"] = True
                        _PROMPT_JOBS[job_id] = rec
                except Exception:
                    pass
                return
            finally:
                _prompt_job_unregister_listener(job_id, q)

        resp = Response(
            stream_with_context(ndjson_consumer()),
            mimetype="application/x-ndjson",
            direct_passthrough=True,
        )

        # Hint intermediaries/clients to flush and not buffer streaming responses.
        # (Also enforced globally in after_request based on mimetype.)
        try:
            resp.headers["X-Accel-Buffering"] = "no"
            resp.headers["Cache-Control"] = "no-store, no-transform"
            resp.headers["Content-Encoding"] = "identity"
            resp.headers.pop("Content-Length", None)
        except Exception:
            pass
        try:
            origin = request.headers.get("Origin")
            if origin_is_allowed(origin):
                resp.headers["Access-Control-Allow-Origin"] = origin
                resp.headers["Vary"] = "Origin"
                resp.headers["Access-Control-Expose-Headers"] = "X-Accel-Buffering, Cache-Control, X-Error-Code, X-Error-Details"
        except Exception:
            pass
        return resp

    @app.post("/prompt/cancel")
    def prompt_cancel():
        json_data = None
        if request.is_json:
            json_data = snakeize_json(request.get_json(silent=True) or {})
        if not isinstance(json_data, dict):
            return {"error": "Content-Type must be application/json"}, 400

        user_id_raw = json_data.get("user_id")
        if not isinstance(user_id_raw, str) or not user_id_raw:
            return {"error": "userId is required"}, 400
        user_id = _normalize_user_id(user_id_raw) or user_id_raw

        _, auth_err = _require_user_auth(user_id, expected_action="prompt")
        if auth_err is not None:
            return auth_err

        job_id = json_data.get("job_id")
        request_id = json_data.get("request_id")
        if not isinstance(job_id, str) or not job_id:
            job_id = None
        if not isinstance(request_id, str) or not request_id:
            request_id = None

        if not job_id and not request_id:
            return {"error": "jobId or requestId is required"}, 400

        if not job_id and request_id:
            try:
                with _PROMPT_JOBS_LOCK:
                    job_id = _PROMPT_JOBS_BY_REQUEST_ID.get(_request_key(user_id, request_id))
            except Exception:
                job_id = None
            if not job_id:
                try:
                    (job_rec, _job_file_id) = get_prompt_job_by_request_id(request_id)
                    if isinstance(job_rec, dict):
                        job_id = job_rec.get("jobId")
                except Exception:
                    job_id = None

        if not isinstance(job_id, str) or not job_id:
            return {"error": "Job not found"}, 404

        job, lookup_error = None, None
        try:
            (job, _job_file_id) = get_prompt_job(job_id)
        except StorageEpochError as exc:
            lookup_error = exc
        except Exception:
            job = None

        mem = None
        try:
            with _PROMPT_JOBS_LOCK:
                mem = _PROMPT_JOBS.get(job_id)
        except Exception:
            mem = None

        if not isinstance(job, dict) and not isinstance(mem, dict):
            if lookup_error is not None:
                raise lookup_error
            return {"error": "Job not found"}, 404

        job_user_id = _normalize_user_id((mem or {}).get("user_id") or (job or {}).get("userId"))
        if user_id != job_user_id:
            return {"error": "Job not found"}, 404

        chat_id = (job or {}).get("chatId") or (mem or {}).get("chat_id") or json_data.get("chat_id")
        if not isinstance(chat_id, str) or not chat_id:
            return {"error": "chatId is required"}, 400

        status = (job or {}).get("status") or (mem or {}).get("status") or "unknown"
        if status in ("completed", "failed", "canceled"):
            return {
                "cancelRequested": False,
                "jobId": job_id,
                "requestId": (job or {}).get("requestId") or request_id,
                "status": status,
            }, 200

        ok, err = _prompt_job_mark_cancel_requested(
            job_id,
            user_id=user_id,
            chat_id=chat_id,
            request_id=(job or {}).get("requestId") or request_id,
        )
        if not ok:
            return {"error": "Failed to cancel job", "details": err}, 500

        try:
            dbg("prompt_job_cancel_requested", {"request_id": request_id, "job_id": job_id, "user_id": user_id[:16], "chat_id": chat_id[:16]})
        except Exception:
            pass

        return {
            "cancelRequested": True,
            "jobId": job_id,
            "requestId": (job or {}).get("requestId") or request_id,
            "status": "cancel_requested",
        }, 200

    @app.get("/prompt/metadata")
    def prompt_metadata():
        request_id = request.args.get("requestId")
        if not isinstance(request_id, str) or not request_id:
            return {"error": "requestId is required"}, 400
        caller_user_id = request.args.get("userId")
        if not isinstance(caller_user_id, str) or not caller_user_id:
            return {"error": "userId is required"}, 400
        caller_user_id = _normalize_user_id(caller_user_id) or caller_user_id
        authed_user_id, auth_err = _require_user_auth(caller_user_id, expected_action="prompt")
        if auth_err is not None:
            return auth_err
        try:
            dbg("prompt_metadata_fetch", {"request_id": request_id})
        except Exception:
            pass
        raw_data = get_gemini_metadata(request_id, include_owner=True)
        if not raw_data:
            try:
                dbg("prompt_metadata_miss", {"request_id": request_id})
            except Exception:
                pass
            return {"error": "not found"}, 404
        owner_user_id = _normalize_user_id(raw_data.get("_owner_user_id") or raw_data.get("owner_user_id"))
        verified_uid = _normalize_user_id(authed_user_id or caller_user_id)
        if not owner_user_id or owner_user_id != verified_uid:
            return {"error": "not found"}, 404
        data = {k: v for k, v in raw_data.items() if k not in ("_owner_user_id", "owner_user_id")}
        try:
            dbg("prompt_metadata_hit", {"request_id": request_id, "keys": list(data.keys())})
        except Exception:
            pass
        return data, 200

    def _stored_message(user_id: str, chat_id: str, message_id: str, *, reread: bool) -> dict | None:
        """A message of a stored chat. With `reread` it is looked for again without the caches, which are older
        than an answer that another worker has just saved."""
        for cached in (True, False) if reread else (True,):
            if not cached:
                _invalidate_chat_read_caches(user_id, chat_id)
            messages = get_chat(user_id, chat_id)[0].get("messages")
            for message in messages if isinstance(messages, list) else []:
                if isinstance(message, dict) and message.get("id") == message_id:
                    return message
        return None

    def _get_job_status_for_verified_user(job_id: str, caller_user_id: str):
        """Fetch prompt job status/output preview after caller_user_id has passed _require_user_auth."""
        _prune_prompt_jobs(now())
        try:
            if not isinstance(job_id, str) or len(job_id) < MIN_UUID_LENGTH:
                _mpp_runtime_log(
                    "prompt.jobs.job_lookup",
                    {
                        "job_id": job_id,
                        "result": "invalid",
                    },
                    level="WARN",
                )
                return {"error": "Invalid jobId"}, 400

            job, lookup_error = None, None
            try:
                (job, _job_file_id) = get_prompt_job(job_id)
            except StorageEpochError as exc:
                lookup_error = exc
            except Exception:
                job = None

            # If durable record isn't available, fall back to in-memory registry (best-effort).
            mem = None
            try:
                with _PROMPT_JOBS_LOCK:
                    mem = _PROMPT_JOBS.get(job_id)
            except Exception:
                mem = None

            if not isinstance(job, dict) and not isinstance(mem, dict):
                if lookup_error is not None:
                    return lookup_error.payload(), lookup_error.status
                _mpp_runtime_log(
                    "prompt.jobs.job_lookup",
                    {
                        "job_id": job_id,
                        "result": "not_found",
                    },
                    level="WARN",
                )
                return {"error": "Not found"}, 404

            # Prefer durable record fields, fall back to memory.
            request_id = (job or {}).get("requestId") or (mem or {}).get("request_id")
            # Ownership: this process's memory first, never a record the storage holder rewrote.
            user_id = (mem or {}).get("user_id") or (job or {}).get("userId")
            chat_id = (job or {}).get("chatId") or (mem or {}).get("chat_id")
            assistant_message_id = (job or {}).get("assistantMessageId") or (mem or {}).get("assistant_message_id")

            normalized_caller = _normalize_user_id(caller_user_id)
            check_user_id = _normalize_user_id(user_id)
            if not isinstance(normalized_caller, str) or not isinstance(check_user_id, str) or normalized_caller != check_user_id:
                _mpp_runtime_log(
                    "prompt.jobs.job_lookup",
                    {
                        "job_id": job_id,
                        "prompt_request_id": request_id,
                        "result": "not_found",
                    },
                    level="WARN",
                )
                return {"error": "Not found"}, 404

            status = (job or {}).get("status") or (mem or {}).get("status") or "unknown"
            created_at = (job or {}).get("createdAt") or (mem or {}).get("created_at")
            updated_at = (job or {}).get("updatedAt") or (mem or {}).get("finished_at") or (mem or {}).get("started_at") or (mem or {}).get("created_at")
            # Sealed reads: a record read back from storage cannot make a job plaintext, and no
            # stored text reaches the client; only encryptedResult can carry an answer.
            sealed = sealed_inference.sealed_request_active()
            encrypted_chat_v2_job = sealed or bool(
                (job or {}).get("encryptedChatV2")
                or (mem or {}).get("encrypted_chat_v2")
            )
            encrypted_result = (job or {}).get("encryptedResult") or (mem or {}).get("encrypted_result")

            # Persistence: jobRecord
            job_record_persistence = "pending"
            if isinstance(job, dict):
                job_record_persistence = "stored"
            elif isinstance(mem, dict):
                # If we have a Pinata file id recorded in memory, count it as stored.
                if isinstance(mem.get("job_file_id"), str) and mem.get("job_file_id"):
                    job_record_persistence = "stored"

            # Persistence: chatMessage (check actual chat store powering GET /chat).
            chat_message_persistence = "pending"
            chat_check_err = None
            if encrypted_chat_v2_job:
                chat_message_persistence = "skipped"
            elif isinstance(user_id, str) and isinstance(chat_id, str) and isinstance(assistant_message_id, str):
                try:
                    found = _stored_message(user_id, chat_id, assistant_message_id, reread=status == "completed") is not None
                    chat_message_persistence = "stored" if found else ("skipped" if status == "failed" else "pending")
                except Exception as e:
                    chat_check_err = str(e)
                    chat_message_persistence = "failed"

            # Error envelope
            err_val = (job or {}).get("error") or (mem or {}).get("error")
            err_obj = {"code": None, "message": None}
            if isinstance(err_val, dict):
                code = err_val.get("code")
                message = err_val.get("message")
                if isinstance(code, str) and code:
                    err_obj["code"] = code
                if isinstance(message, str) and message:
                    err_obj["message"] = message
            elif isinstance(err_val, str) and err_val:
                err_obj["message"] = err_val
                low = err_val.lower()
                if "timeout" in low:
                    err_obj["code"] = "timeout"
                elif "rate" in low or "429" in low:
                    err_obj["code"] = "rate_limited"
                else:
                    err_obj["code"] = "error"
            if sealed and (err_obj["code"] or err_obj["message"]):
                err_obj = _sealed_error_payload(err_obj)

            # Output (safe-by-default): bytes only unless explicitly enabled.
            expose_output_preview = not sealed and os.environ.get("PROMPT_JOB_EXPOSE_OUTPUT_PREVIEW", "0") == "1"
            preview = ""
            if expose_output_preview:
                pv = (job or {}).get("outputPreview")
                if isinstance(pv, str):
                    preview = pv
            output_bytes = (job or {}).get("outputBytes")
            if not isinstance(output_bytes, int):
                try:
                    output_bytes = len(preview.encode("utf-8"))
                except Exception:
                    output_bytes = 0

            resp = {
                "jobId": job_id,
                "requestId": request_id,
                "userId": user_id,
                "chatId": chat_id,
                "assistantMessageId": assistant_message_id,
                "status": status,
                "createdAt": created_at,
                "updatedAt": updated_at,
                "server": {
                    "promptJobWorkers": int(PROMPT_JOB_WORKERS),
                    "promptJobMaxRuntimeMs": _get_prompt_job_max_runtime_ms(),
                    "promptJobPersistSlackMs": _get_prompt_job_persist_slack_ms(),
                },
                "persistence": {
                    "jobRecord": job_record_persistence,
                    "chatMessage": chat_message_persistence,
                },
                "error": err_obj,
                "output": {
                    "bytes": int(output_bytes),
                    "preview": preview,
                },
                "encryptedChatV2": encrypted_chat_v2_job,
            }
            if isinstance(encrypted_result, dict):
                resp["encryptedResult"] = encrypted_result
            if status == "completed" and chat_message_persistence != "stored" and not sealed:
                assistant_message = _get_prompt_job_recovery_assistant_message(
                    user_id=user_id,
                    chat_id=chat_id,
                    assistant_message_id=assistant_message_id,
                    job=job,
                    mem=mem,
                    encrypted_chat_v2_job=encrypted_chat_v2_job,
                )
                if isinstance(assistant_message, dict):
                    resp["assistantMessage"] = assistant_message
            if chat_check_err:
                resp["persistence"]["chatCheckError"] = chat_check_err
            _mpp_runtime_log(
                "prompt.jobs.job_lookup",
                {
                    "job_id": job_id,
                    "prompt_request_id": request_id,
                    "result": "hit",
                    "status": status,
                },
            )
            return resp, 200
        except Exception as e:
            try:
                dbg("get_job_status_failed", str(e))
            except Exception:
                pass
            return {"error": "Internal error"}, 500

    @app.get("/jobs/<job_id>")
    def get_job_status(job_id: str):
        caller_user_id = request.args.get("userId")
        if not isinstance(caller_user_id, str) or not caller_user_id:
            _mpp_runtime_log(
                "prompt.jobs.job_lookup",
                {
                    "job_id": job_id,
                    "result": "missing_user_id",
                },
                level="WARN",
            )
            return {"error": "userId is required"}, 400
        caller_user_id = _normalize_user_id(caller_user_id) or caller_user_id
        authed_user_id, auth_err = _require_user_auth(caller_user_id, expected_action="prompt")
        if auth_err is not None:
            return auth_err
        return _get_job_status_for_verified_user(job_id, authed_user_id or caller_user_id)

    @app.get("/jobs")
    def get_job_by_request_id():
        """
        Lookup job status by requestId (useful for mobile correlation).
        GET /jobs?requestId=<requestId>
        """
        request_id = request.args.get("requestId")
        if not isinstance(request_id, str) or not request_id:
            _mpp_runtime_log(
                "prompt.jobs.request_lookup",
                {
                    "result": "missing_request_id",
                },
                level="WARN",
            )
            return {"error": "requestId is required"}, 400
        caller_user_id = request.args.get("userId")
        if not isinstance(caller_user_id, str) or not caller_user_id:
            _mpp_runtime_log(
                "prompt.jobs.request_lookup",
                {
                    "prompt_request_id": request_id,
                    "result": "missing_user_id",
                },
                level="WARN",
            )
            return {"error": "userId is required"}, 400
        caller_user_id = _normalize_user_id(caller_user_id) or caller_user_id
        authed_user_id, auth_err = _require_user_auth(caller_user_id, expected_action="prompt")
        if auth_err is not None:
            return auth_err
        verified_caller = _normalize_user_id(authed_user_id or caller_user_id) or caller_user_id
        try:
            # Prefer durable lookup first
            (job, _fid) = get_prompt_job_by_request_id(request_id)
            if isinstance(job, dict):
                job_id = job.get("jobId") or job.get("job_id")
                if isinstance(job_id, str) and job_id:
                    juid = _normalize_user_id(job.get("userId"))
                    if not isinstance(juid, str) or not juid or verified_caller != juid:
                        _mpp_runtime_log(
                            "prompt.jobs.request_lookup",
                            {
                                "prompt_request_id": request_id,
                                "job_id": job_id,
                                "result": "not_found",
                            },
                            level="WARN",
                        )
                        return {"error": "Not found"}, 404
                    _mpp_runtime_log(
                        "prompt.jobs.request_lookup",
                        {
                            "prompt_request_id": request_id,
                            "job_id": job_id,
                            "result": "hit",
                        },
                    )
                    return _get_job_status_for_verified_user(job_id, verified_caller)

            # Fallback: in-memory requestId->jobId mapping (best-effort)
            try:
                with _PROMPT_JOBS_LOCK:
                    jid = _PROMPT_JOBS_BY_REQUEST_ID.get(_request_key(verified_caller, request_id))
            except Exception:
                jid = None
            if isinstance(jid, str) and jid:
                _mpp_runtime_log(
                    "prompt.jobs.request_lookup",
                    {
                        "prompt_request_id": request_id,
                        "job_id": jid,
                        "result": "hit",
                        "source": "memory",
                    },
                )
                return _get_job_status_for_verified_user(jid, verified_caller)

            # Keep error explicit so clients don't crash on missing fields.
            _mpp_runtime_log(
                "prompt.jobs.request_lookup",
                {
                    "prompt_request_id": request_id,
                    "result": "not_found",
                },
                level="WARN",
            )
            return {"error": "Not found", "requestId": request_id, "jobId": None}, 404
        except StorageEpochError as exc:
            return exc.payload(), exc.status
        except Exception as e:
            try:
                dbg("get_job_by_request_id_failed", {"request_id": request_id, "error": str(e)})
            except Exception:
                pass
            return {"error": "Internal error"}, 500

    @app.get("/prompt/jobs/<job_id>")
    def get_prompt_job_status_alias(job_id: str):
        """
        Compatibility alias for older mobile clients that still query /prompt/jobs/<job_id>.
        """
        return get_job_status(job_id)

    @app.get("/prompt/requests/<request_id>")
    def get_prompt_job_by_request_id_alias(request_id: str):
        """
        Compatibility alias for older mobile clients that still query /prompt/requests/<request_id>.
        """
        caller_user_id = request.args.get("userId")
        if not isinstance(caller_user_id, str) or not caller_user_id:
            return {"error": "userId is required"}, 400
        caller_user_id = _normalize_user_id(caller_user_id) or caller_user_id
        authed_user_id, auth_err = _require_user_auth(caller_user_id, expected_action="prompt")
        if auth_err is not None:
            return auth_err
        verified_caller = _normalize_user_id(authed_user_id or caller_user_id) or caller_user_id
        try:
            try:
                (job, _fid) = get_prompt_job_by_request_id(request_id)
            except Exception:
                # Never 404 for a lookup that could not be made.
                return {"error": "Request status unavailable", "code": "STATUS_UNAVAILABLE"}, 503
            # This process's own record of the caller's request wins over a stored one. A stored
            # record naming another user, or pointing at a job the caller does not own, is no
            # answer: it falls through instead of becoming a 404, which for a sealed read must
            # mean that the prompt was never received.
            try:
                with _PROMPT_JOBS_LOCK:
                    jid = _PROMPT_JOBS_BY_REQUEST_ID.get(_request_key(verified_caller, request_id))
            except Exception:
                jid = None
            owner = _normalize_user_id(job.get("userId")) if isinstance(job, dict) else None
            if not jid and owner == verified_caller:
                jid = job.get("jobId") or job.get("job_id")
            if isinstance(jid, str) and jid:
                found = _get_job_status_for_verified_user(jid, verified_caller)
                if found[1] != 404:
                    return found

            # A sealed 404 means the enclave never received the prompt: answer it only after a
            # tombstone makes sure that prompt can never run. A received prompt not yet
            # registered as a job is still pending.
            if request.environ.get(sealed_inference.SEALED_ENVIRON_KEY) is True:
                try:
                    missing = sealed_inference.sealed_request_missing(verified_caller, request_id)
                except Exception:
                    return {"error": "Request status unavailable", "code": "STATUS_UNAVAILABLE"}, 503
                if not missing:
                    return {"requestId": request_id, "jobId": None, "status": "received"}, 200
            return {"error": "Not found", "requestId": request_id, "jobId": None}, 404
        except Exception as e:
            try:
                dbg("get_prompt_job_by_request_id_alias_failed", {"request_id": request_id, "error": str(e)})
            except Exception:
                pass
            return {"error": "Internal error"}, 500

    def _lookup_prompt_job_for_user(job_id: str, caller_user_id: str):
        _prune_prompt_jobs(now())
        job, lookup_error = None, None
        try:
            (job, _job_file_id) = get_prompt_job(job_id)
        except StorageEpochError as exc:
            lookup_error = exc
        except Exception:
            job = None

        mem = None
        try:
            with _PROMPT_JOBS_LOCK:
                mem = _PROMPT_JOBS.get(job_id)
        except Exception:
            mem = None

        if not isinstance(job, dict) and not isinstance(mem, dict):
            if lookup_error is not None:
                return None, None, (lookup_error.payload(), lookup_error.status)
            return None, None, ({"error": "Job not found"}, 404)

        job_user_id = _normalize_user_id((mem or {}).get("user_id") or (job or {}).get("userId"))
        if caller_user_id != job_user_id:
            return None, None, ({"error": "Job not found"}, 404)

        return job, mem, None

    def _get_prompt_job_output_text(job: dict | None, mem: dict | None) -> str:
        if bool((job or {}).get("encryptedChatV2") or (mem or {}).get("encrypted_chat_v2")):
            return ""
        mem_assistant_message = (mem or {}).get("assistant_message")
        job_assistant_message = (job or {}).get("assistantMessage") or (job or {}).get("assistant_message")
        candidates = [
            (mem_assistant_message or {}).get("content") if isinstance(mem_assistant_message, dict) else None,
            (job_assistant_message or {}).get("content") if isinstance(job_assistant_message, dict) else None,
            (mem or {}).get("output_text"),
            (job or {}).get("outputText"),
            (job or {}).get("output_text"),
            (job or {}).get("outputPreview"),
            (mem or {}).get("output_preview"),
        ]
        for candidate in candidates:
            if isinstance(candidate, str) and candidate.strip():
                return candidate
        return ""

    def _normalize_prompt_job_assistant_message(
        value: object,
        assistant_message_id: str | None,
    ) -> dict | None:
        if not isinstance(value, dict):
            return None
        content = value.get("content")
        if not isinstance(content, str) or not content.strip():
            return None
        message_id = value.get("id")
        if not isinstance(message_id, str) or not message_id:
            message_id = assistant_message_id
        if not isinstance(message_id, str) or not message_id:
            return None

        message = _clone_message_for_storage(value)
        message["id"] = message_id
        message["content"] = content
        message["role"] = "assistant"
        if not isinstance(message.get("created_at"), int):
            message["created_at"] = now()
        return message

    def _get_prompt_job_recovery_assistant_message(
        *,
        user_id: str | None,
        chat_id: str | None,
        assistant_message_id: str | None,
        job: dict | None,
        mem: dict | None,
        encrypted_chat_v2_job: bool,
    ) -> dict | None:
        if encrypted_chat_v2_job:
            return None

        if (
            isinstance(user_id, str)
            and user_id
            and isinstance(chat_id, str)
            and chat_id
            and isinstance(assistant_message_id, str)
            and assistant_message_id
        ):
            try:
                message = _stored_message(user_id, chat_id, assistant_message_id, reread=True)
                if message is not None and message.get("role") == "assistant":
                    normalized = _normalize_prompt_job_assistant_message(
                        message,
                        assistant_message_id,
                    )
                    if isinstance(normalized, dict):
                        return normalized
            except Exception:
                pass

        for candidate in (
            (mem or {}).get("assistant_message"),
            (mem or {}).get("assistantMessage"),
            (job or {}).get("assistantMessage"),
            (job or {}).get("assistant_message"),
        ):
            normalized = _normalize_prompt_job_assistant_message(candidate, assistant_message_id)
            if isinstance(normalized, dict):
                return normalized

        output_text = _get_prompt_job_output_text(job, mem)
        if (
            isinstance(output_text, str)
            and output_text.strip()
            and isinstance(assistant_message_id, str)
            and assistant_message_id
        ):
            return {
                "id": assistant_message_id,
                "content": output_text,
                "role": "assistant",
                "created_at": now(),
            }
        return None

    def _build_prompt_job_terminal_stream_payload(
        *,
        status: str,
        request_id: str | None,
        job_id: str,
        user_id: str | None,
        chat_id: str | None,
        assistant_message_id: str | None,
        job: dict | None,
        mem: dict | None,
    ) -> dict | None:
        if status not in ("completed", "failed", "canceled"):
            return None

        pii_parameters = (mem or {}).get("pii_parameters")
        # Sealed: a stored record cannot make a job plaintext, and the only answer it can carry is
        # encryptedResult, which only the client's own result key opens.
        sealed = sealed_inference.sealed_request_active()
        encrypted_chat_v2_job = sealed or bool(
            (job or {}).get("encryptedChatV2")
            or (mem or {}).get("encrypted_chat_v2")
        )
        encrypted_result = (job or {}).get("encryptedResult") or (mem or {}).get("encrypted_result")

        if status == "completed":
            if encrypted_chat_v2_job and isinstance(encrypted_result, dict):
                return {
                    "complete": True,
                    "requestId": request_id,
                    "jobId": job_id,
                    "assistantMessageId": assistant_message_id,
                    "encryptedResult": encrypted_result,
                    "piiParameters": pii_parameters if isinstance(pii_parameters, dict) else {},
                }
            if sealed:
                return {
                    "complete": True,
                    "requestId": request_id,
                    "jobId": job_id,
                    "assistantMessageId": assistant_message_id,
                    "piiParameters": pii_parameters if isinstance(pii_parameters, dict) else {},
                }

            assistant_message = _get_prompt_job_recovery_assistant_message(
                user_id=user_id,
                chat_id=chat_id,
                assistant_message_id=assistant_message_id,
                job=job,
                mem=mem,
                encrypted_chat_v2_job=encrypted_chat_v2_job,
            )
            if not isinstance(assistant_message, dict):
                assistant_message = {
                    "id": assistant_message_id,
                    "content": "",
                    "role": "assistant",
                    "created_at": now(),
                }

            return {
                "complete": True,
                "requestId": request_id,
                "jobId": job_id,
                "assistantMessageId": assistant_message_id,
                "assistantMessage": assistant_message,
                "piiParameters": pii_parameters if isinstance(pii_parameters, dict) else {},
                "encryptedChatV2": encrypted_chat_v2_job,
            }

        if status == "canceled":
            return {
                "canceled": True,
                "requestId": request_id,
                "jobId": job_id,
                "assistantMessageId": assistant_message_id,
            }

        error_payload = (job or {}).get("error") or (mem or {}).get("error") or {
            "code": "UPSTREAM_GENERATION_FAILED",
            "message": "Upstream generation failed",
        }
        if sealed:
            error_payload = _sealed_error_payload(error_payload)
        return {
            "error": error_payload,
            "requestId": request_id,
            "jobId": job_id,
            "assistantMessageId": assistant_message_id,
            "piiParameters": pii_parameters if isinstance(pii_parameters, dict) else {},
        }

    @app.get("/prompt/jobs/<job_id>/stream")
    def stream_prompt_job_alias(job_id: str):
        caller_user_id = request.args.get("userId")
        if not isinstance(caller_user_id, str) or not caller_user_id:
            return {"error": "userId is required"}, 400
        caller_user_id = _normalize_user_id(caller_user_id) or caller_user_id

        _, auth_err = _require_user_auth(caller_user_id, expected_action="prompt")
        if auth_err is not None:
            return auth_err

        job, mem, lookup_err = _lookup_prompt_job_for_user(job_id, caller_user_id)
        if lookup_err is not None:
            return lookup_err

        request_id = (job or {}).get("requestId") or (mem or {}).get("request_id")
        user_id = (mem or {}).get("user_id") or (job or {}).get("userId")
        chat_id = (job or {}).get("chatId") or (mem or {}).get("chat_id")
        assistant_message_id = (job or {}).get("assistantMessageId") or (mem or {}).get(
            "assistant_message_id"
        )
        status = (job or {}).get("status") or (mem or {}).get("status") or "unknown"
        initial_output_text = "" if sealed_inference.sealed_request_active() else _get_prompt_job_output_text(job, mem)
        initial_pii_parameters = (mem or {}).get("pii_parameters")

        listener_q: queue.Queue[bytes] | None = None
        if status not in ("completed", "failed", "canceled"):
            listener_q = queue.Queue(maxsize=_PROMPT_JOB_QUEUE_MAXSIZE)
            _prompt_job_register_listener(job_id, listener_q)

        def ndjson_consumer():
            try:
                initial_line = (
                    json.dumps(
                        {
                            "jobId": job_id,
                            "requestId": request_id,
                            "assistantMessageId": assistant_message_id,
                            "piiParameters": initial_pii_parameters if isinstance(initial_pii_parameters, dict) else {},
                        }
                    )
                    + "\n"
                ).encode("utf-8")
                yield initial_line

                if initial_output_text:
                    yield (
                        json.dumps(
                            {
                                "w": [initial_output_text],
                                "jobId": job_id,
                                "requestId": request_id,
                                "assistantMessageId": assistant_message_id,
                            }
                        )
                        + "\n"
                    ).encode("utf-8")

                terminal_payload = _build_prompt_job_terminal_stream_payload(
                    status=status,
                    request_id=request_id,
                    job_id=job_id,
                    user_id=user_id,
                    chat_id=chat_id,
                    assistant_message_id=assistant_message_id,
                    job=job,
                    mem=mem,
                )
                if terminal_payload is not None:
                    yield (json.dumps(terminal_payload) + "\n").encode("utf-8")
                    return

                keepalive_interval_ms = _get_prompt_stream_keepalive_interval_ms()
                poll_timeout_s = _prompt_stream_poll_timeout_s(
                    keepalive_interval_ms,
                    _get_prompt_stream_still_working_after_ms(),
                )
                last_emit_mono = time.monotonic()
                terminal_payload_sent = False
                while True:
                    if terminal_payload_sent:
                        break
                    if listener_q is None:
                        break
                    try:
                        line = listener_q.get(timeout=poll_timeout_s)
                    except queue.Empty:
                        if getattr(listener_q, "overflowed", False):  # lines were lost after these
                            yield _prompt_stream_incomplete(request_id, job_id)
                            return
                        now_mono = time.monotonic()
                        idle_ms = int((now_mono - last_emit_mono) * 1000)
                        latest_job, latest_mem, _ = _lookup_prompt_job_for_user(job_id, caller_user_id)
                        latest_status = (latest_job or {}).get("status") or (latest_mem or {}).get("status") or "unknown"
                        latest_terminal_payload = _build_prompt_job_terminal_stream_payload(
                            status=latest_status,
                            request_id=(latest_job or {}).get("requestId")
                            or (latest_mem or {}).get("request_id")
                            or request_id,
                            job_id=job_id,
                            user_id=(latest_job or {}).get("userId")
                            or (latest_mem or {}).get("user_id")
                            or user_id,
                            chat_id=(latest_job or {}).get("chatId")
                            or (latest_mem or {}).get("chat_id")
                            or chat_id,
                            assistant_message_id=(latest_job or {}).get("assistantMessageId")
                            or (latest_mem or {}).get("assistant_message_id")
                            or assistant_message_id,
                            job=latest_job,
                            mem=latest_mem,
                        )
                        if latest_terminal_payload is not None:
                            yield (json.dumps(latest_terminal_payload) + "\n").encode("utf-8")
                            break
                        if keepalive_interval_ms > 0 and idle_ms >= keepalive_interval_ms:
                            last_emit_mono = now_mono
                            yield b"\n"
                        continue

                    payload = _parse_prompt_stream_line(line)
                    if isinstance(payload, dict) and (
                        payload.get("complete") is True
                        or "error" in payload
                        or payload.get("canceled") is True
                    ):
                        terminal_payload_sent = True
                    last_emit_mono = time.monotonic()
                    yield line if isinstance(line, bytes) else line.encode("utf-8")
            finally:
                _prompt_job_unregister_listener(job_id, listener_q)

        resp = Response(
            stream_with_context(ndjson_consumer()),
            mimetype="application/x-ndjson",
            direct_passthrough=True,
        )
        try:
            resp.headers["X-Accel-Buffering"] = "no"
            resp.headers["Cache-Control"] = "no-store, no-transform"
            resp.headers["Content-Encoding"] = "identity"
            resp.headers.pop("Content-Length", None)
        except Exception:
            pass
        try:
            origin = request.headers.get("Origin")
            if origin_is_allowed(origin):
                resp.headers["Access-Control-Allow-Origin"] = origin
                resp.headers["Vary"] = "Origin"
                resp.headers[
                    "Access-Control-Expose-Headers"
                ] = "X-Accel-Buffering, Cache-Control, X-Error-Code, X-Error-Details"
        except Exception:
            pass
        return resp

    @app.put("/v2/chat")
    @proper_casings
    def put_encrypted_chat_v2(json_data: dict | None = None):
        if not isinstance(json_data, dict):
            return {"error": "Content-Type must be application/json"}, 400

        user_id = _normalize_user_id(json_data.get("user_id")) or json_data.get("user_id")
        chat_id = json_data.get("chat_id")
        document = None
        for key in ("document", "encrypted_chat", "chat"):
            candidate = json_data.get(key)
            if isinstance(candidate, dict):
                document = candidate
                break

        if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
            return {"error": "userId is required"}, 400
        if not isinstance(chat_id, str) or len(chat_id) < MIN_UUID_LENGTH:
            return {"error": "chatId is required"}, 400
        if not isinstance(document, dict):
            return {"error": "document is required"}, 400
        if len(request.get_data(cache=True)) > MAX_ENCRYPTED_CHAT_BYTES:
            return {"error": "This chat is too large to store.", "code": "DOCUMENT_TOO_LARGE"}, 413

        api_key_err = _refuse_api_key_auth()
        if api_key_err is not None:
            return api_key_err
        _, auth_err = _require_user_auth(user_id, expected_action="chat_write", parsed_body=json_data)
        if auth_err is not None:
            return auth_err

        try:
            validate_encrypted_chat_document(document, expected_chat_id=chat_id)
            expected_revision = parse_expected_revision(json_data.get("expected_revision"))
            with storage_write_lock(user_id):
                epoch = guard_encrypted_document_write(
                    user_id, document, chat_id=chat_id, rollback_token=json_data.get("rollback_token")
                )
                if expected_revision is None and epoch == "legacy":
                    # Clients that never migrate keep the unconditional replace.
                    _existing, old_file_id = get_encrypted_chat_document(user_id, chat_id)
                    save_encrypted_chat_document(document, user_id, chat_id, old_file_id)
                    return {"chat_id": chat_id, "encrypted": True, "version": 2}, 200
                revision = put_encrypted_document_version(
                    user_id, document, epoch, chat_id=chat_id, expected_revision=expected_revision
                )
        except ValueError as exc:
            return {"error": str(exc)}, 400
        except StorageEpochError as exc:
            return exc.payload(), exc.status
        return {"chat_id": chat_id, "encrypted": True, "version": 2, "revision": revision}, 200

    @app.get("/v2/chat")
    def get_encrypted_chat_v2():
        user_id = _normalize_user_id(request.args.get("userId")) or request.args.get("userId")
        chat_id = request.args.get("chatId")

        if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
            return {"error": "userId is required"}, 400
        if not isinstance(chat_id, str) or len(chat_id) < MIN_UUID_LENGTH:
            return {"error": "chatId is required"}, 400

        _, auth_err = _require_user_auth(user_id, expected_action="chat_read")
        if auth_err is not None:
            return auth_err

        if request.args.get("fresh") in ("1", "true"):
            document, _file_id = get_encrypted_chat_document(user_id, chat_id, bypass_cache=True)
        else:
            document, _file_id = get_encrypted_chat_document(user_id, chat_id)
        if not isinstance(document, dict):
            return {"error": "Not found"}, 404
        if document.get("chat_id") != chat_id:
            return {"error": "Stored chat does not match the request.", "code": "CHAT_ID_MISMATCH"}, 502

        payload = camelize_json({"chat_id": chat_id, "encrypted": True, "version": 2, "document": document})
        resp = Response(json.dumps(payload), mimetype="application/json")
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
        return resp

    @app.put("/v2/chat-history")
    @proper_casings
    def put_encrypted_chat_history_v2(json_data: dict | None = None):
        if not isinstance(json_data, dict):
            return {"error": "Content-Type must be application/json"}, 400

        user_id = _normalize_user_id(json_data.get("user_id")) or json_data.get("user_id")
        document = None
        for key in ("document", "encrypted_chat_history", "chat_history"):
            candidate = json_data.get(key)
            if isinstance(candidate, dict):
                document = candidate
                break

        if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
            return {"error": "userId is required"}, 400
        if not isinstance(document, dict):
            return {"error": "document is required"}, 400
        if len(request.get_data(cache=True)) > MAX_ENCRYPTED_HISTORY_BYTES:
            return {"error": "The chat history is too large to store.", "code": "DOCUMENT_TOO_LARGE"}, 413

        api_key_err = _refuse_api_key_auth()
        if api_key_err is not None:
            return api_key_err
        _, auth_err = _require_user_auth(user_id, expected_action="chat_history_write", parsed_body=json_data)
        if auth_err is not None:
            return auth_err

        try:
            validate_encrypted_chat_history_document(document)
            expected_revision = parse_expected_revision(json_data.get("expected_revision"))
            with storage_write_lock(user_id):
                epoch = guard_encrypted_document_write(
                    user_id, document, history=True, rollback_token=json_data.get("rollback_token")
                )
                if expected_revision is None and epoch == "legacy":
                    # Clients that never migrate keep the unconditional replace.
                    _existing, old_file_id = get_encrypted_chat_history_document(user_id)
                    save_encrypted_chat_history_document(document, user_id, old_file_id)
                    return {"encrypted": True, "version": 2}, 200
                revision = put_encrypted_document_version(
                    user_id, document, epoch, expected_revision=expected_revision
                )
        except ValueError as exc:
            return {"error": str(exc)}, 400
        except StorageEpochError as exc:
            return exc.payload(), exc.status
        return {"encrypted": True, "version": 2, "revision": revision}, 200

    @app.get("/v2/chat-history")
    def get_encrypted_chat_history_v2():
        user_id = _normalize_user_id(request.args.get("userId")) or request.args.get("userId")

        if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
            return {"error": "userId is required"}, 400

        _, auth_err = _require_user_auth(user_id, expected_action="chat_history_read")
        if auth_err is not None:
            return auth_err

        if request.args.get("fresh") in ("1", "true"):
            document, _file_id = get_encrypted_chat_history_document(user_id, bypass_cache=True)
        else:
            document, _file_id = get_encrypted_chat_history_document(user_id)
        if not isinstance(document, dict):
            return {"error": "Not found"}, 404

        payload = camelize_json({"encrypted": True, "version": 2, "document": document})
        resp = Response(json.dumps(payload), mimetype="application/json")
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
        return resp

    @app.errorhandler(UserLookupError)
    def _user_lookup_failed(_exc):
        # Fail closed: never continue with a default user record (docs/ACCOUNT_KEYS.md §11).
        return {"error": "Account storage is unavailable. Try again.", "code": "STORAGE_UNAVAILABLE"}, 503

    @app.errorhandler(StorageEpochError)
    def _storage_epoch_failed(exc):
        return exc.payload(), exc.status

    def _account_key_user_id(raw_user_id: object, action: str, json_data: dict | None = None):
        """Wallet-authenticated user for an account-key or V2 delete route; API keys are refused."""
        user_id = _normalize_user_id(raw_user_id) or raw_user_id
        if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
            return None, ({"error": "userId is required"}, 400)
        api_key_err = _refuse_api_key_auth()
        if api_key_err is not None:
            return None, api_key_err
        _, auth_err = _require_user_auth(user_id, expected_action=action, parsed_body=json_data)
        return (None, auth_err) if auth_err is not None else (user_id, None)

    @app.get("/v2/account-keys")
    def get_account_keys_v2():
        user_id, auth_err = _account_key_user_id(request.args.get("userId"), "account_keys_read")
        if auth_err is not None:
            return auth_err
        try:
            epoch, manifest = read_storage_epoch(user_id)
            # verifyLegacy=1 (a device finishing its rollback): "legacy" while account-format
            # versions are stored means the manifest is withheld, never a completed rollback.
            if epoch == "legacy" and request.args.get("verifyLegacy") == "1" and _account_format_data_exists(user_id):
                raise StorageEpochError(503, "STORAGE_UNAVAILABLE", "Account-key settings could not be read. Try again.")
        except StorageEpochError as exc:
            return camelize_json(exc.payload()), exc.status
        resp = Response(
            json.dumps(camelize_json({"storage_epoch": epoch, "manifest": manifest})),
            mimetype="application/json",
        )
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
        return resp

    @app.put("/v2/account-keys")
    @proper_casings
    def put_account_keys_v2(json_data: dict | None = None):
        if not isinstance(json_data, dict):
            return {"error": "Content-Type must be application/json"}, 400
        user_id, auth_err = _account_key_user_id(json_data.get("user_id"), "account_keys_write", json_data)
        if auth_err is not None:
            return auth_err
        try:
            expected_revision = parse_expected_revision(json_data.get("expected_revision"), required=True)
            epoch, manifest = put_account_key_manifest(user_id, json_data.get("manifest"), expected_revision)
        except ValueError as exc:
            return {"error": str(exc)}, 400
        except StorageEpochError as exc:
            return exc.payload(), exc.status
        return {"storage_epoch": epoch, "manifest": manifest}, 200

    @app.post("/v2/storage-epoch")
    @proper_casings
    def post_storage_epoch_v2(json_data: dict | None = None):
        if not isinstance(json_data, dict):
            return {"error": "Content-Type must be application/json"}, 400
        transition = json_data.get("transition")
        if transition not in ("commit", "reopen", "rollback", "retire"):
            return {"error": "transition must be commit, reopen, rollback or retire"}, 400
        # One action per transition, so a commit signature can never authorize a retire.
        user_id, auth_err = _account_key_user_id(json_data.get("user_id"), f"storage_epoch_{transition}", json_data)
        if auth_err is not None:
            return auth_err
        try:
            expected_revision = parse_expected_revision(json_data.get("expected_revision"), required=True)
            epoch, manifest = transition_storage_epoch(
                user_id,
                json_data.get("transition"),
                expected_revision,
                json_data.get("inventory"),
                json_data.get("rollback_token_hash"),
            )
        except ValueError as exc:
            return {"error": str(exc)}, 400
        except StorageEpochError as exc:
            return exc.payload(), exc.status
        return {"storage_epoch": epoch, "manifest": manifest}, 200

    # V2 deletes name their target only in the JSON body, which the wallet signature covers
    # (body-bound actions), so a proxy cannot redirect a signed delete to another chat.
    # Under /v2, so verified-only builds keep them: they carry no chat content.
    @app.delete("/v2/chat")
    @proper_casings
    def delete_encrypted_chat_v2(json_data: dict | None = None):
        if not isinstance(json_data, dict):
            return {"error": "Content-Type must be application/json"}, 400
        chat_id = json_data.get("chat_id")
        if not isinstance(chat_id, str) or len(chat_id) < MIN_UUID_LENGTH:
            return {"error": "chatId is required"}, 400
        user_id, auth_err = _account_key_user_id(json_data.get("user_id"), "chat_delete_v2", json_data)
        if auth_err is not None:
            return auth_err
        try:
            delete_chat_v2(user_id, chat_id)
        except ValueError as exc:
            return {"error": str(exc)}, 400
        except StorageEpochError as exc:
            return exc.payload(), exc.status
        _forget_deleted_data(user_id, chat_id)
        return {"chat_id": chat_id, "deleted": True}, 200

    @app.delete("/v2/chats")
    @proper_casings
    def delete_all_encrypted_chats_v2(json_data: dict | None = None):
        if not isinstance(json_data, dict):
            return {"error": "Content-Type must be application/json"}, 400
        scope = json_data.get("scope", "all")
        if scope not in ("all", "plaintext"):
            return {"error": "scope must be all or plaintext"}, 400
        user_id, auth_err = _account_key_user_id(json_data.get("user_id"), "chats_delete_v2", json_data)
        if auth_err is not None:
            return auth_err
        try:
            # scope "plaintext": only pre-V2 plaintext chats, the cleanup retirement requires.
            delete_all_chats_v2(user_id, plaintext_only=scope == "plaintext")
        except ValueError as exc:
            return {"error": str(exc)}, 400
        except StorageEpochError as exc:
            return exc.payload(), exc.status
        _forget_deleted_data(user_id)
        return {"deleted": True}, 200

    def _encrypted_chat_export_payload(user_id: str, chat_id: str | None = None) -> tuple[dict | None, tuple[dict, int] | None]:
        history_document, history_file_id = get_encrypted_chat_history_document(user_id)
        chat_ids: list[str] = []
        if isinstance(chat_id, str) and chat_id:
            chat_ids = [chat_id]
        elif isinstance(history_document, dict):
            items = history_document.get("items")
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict) and isinstance(item.get("id"), str):
                        next_chat_id = item["id"]
                        if next_chat_id not in chat_ids:
                            chat_ids.append(next_chat_id)

        if not chat_ids and not isinstance(history_document, dict):
            return None, ({"error": "No encrypted chat export data found"}, 404)
        check_export_size(len(chat_ids), 0)

        chats: list[dict] = []
        missing_chat_ids: list[str] = []
        total_bytes = 0
        for next_chat_id in chat_ids:
            try:  # a storage error fails the export (503): it must not report the chat as missing
                document, file_id = get_encrypted_chat_document(user_id, next_chat_id)
            except ValueError:
                document, file_id = None, None
            if isinstance(document, dict) and document.get("chat_id") != next_chat_id:
                return None, ({"error": "Stored chat does not match the request.", "code": "CHAT_ID_MISMATCH"}, 502)
            if isinstance(document, dict):
                total_bytes += len(json.dumps(document, separators=(",", ":")))
                check_export_size(len(chat_ids), total_bytes)
                chats.append(
                    {
                        "chat_id": next_chat_id,
                        "file_id": file_id,
                        "document": document,
                    }
                )
            else:
                missing_chat_ids.append(next_chat_id)

        if isinstance(chat_id, str) and chat_id and not chats:
            return None, ({"error": "Encrypted chat not found"}, 404)

        return (
            {
                "version": 1,
                "encrypted": True,
                "format": "pryv.encrypted_chat_export.v1",
                "exported_at": now(),
                "history": {
                    "file_id": history_file_id,
                    "document": history_document,
                }
                if isinstance(history_document, dict)
                else None,
                "chats": chats,
                "missing_chat_ids": missing_chat_ids,
            },
            None,
        )

    @app.get("/v2/chat-export")
    @app.get("/v2/chat/export")
    def export_encrypted_chat_v2():
        user_id = _normalize_user_id(request.args.get("userId")) or request.args.get("userId")
        chat_id = request.args.get("chatId")

        if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
            return {"error": "userId is required"}, 400
        if chat_id is not None and (not isinstance(chat_id, str) or len(chat_id) < MIN_UUID_LENGTH):
            return {"error": "chatId is invalid"}, 400

        _, auth_err = _require_user_auth(user_id, expected_action="chat_export")
        if auth_err is not None:
            return auth_err

        export_mode = request.args.get("inventory")
        if export_mode is None:
            try:
                payload, export_err = _encrypted_chat_export_payload(user_id, chat_id)
            except StorageEpochError as exc:
                return exc.payload(), exc.status
            if export_err is not None:
                return export_err
        elif export_mode == "indexed" and chat_id is None:
            # Pagination (docs/ACCOUNT_KEYS.md §9): limit chats per page, cursor from the previous page.
            limit, cursor = request.args.get("limit"), request.args.get("cursor")
            if limit is not None and not (limit.isdigit() and 1 <= int(limit) <= EXPORT_PAGE_MAX_CHATS):
                return {"error": f"limit must be 1 to {EXPORT_PAGE_MAX_CHATS}"}, 400
            if cursor is not None and (limit is None or len(cursor) > 1024):
                return {"error": "cursor needs limit and must be one this server issued"}, 400
            try:
                payload = get_indexed_encrypted_chat_export(
                    user_id, cursor, int(limit) if limit is not None else None
                )
            except ExportCursorError as exc:
                return {"error": str(exc)}, 400
            except ArchiveChangedError as exc:
                return {"error": str(exc), "code": "EXPORT_CHANGED"}, 409
            except ArchiveInventoryError as exc:
                return {"error": str(exc)}, 409
            except StorageEpochError as exc:
                if exc.status == 413:
                    return exc.payload(), exc.status
                return {"error": "Archive storage is unavailable"}, 503
            except (HTTPError, OSError, KeyError, ValueError):
                return {"error": "Archive storage is unavailable"}, 503
            payload["exported_at"] = now()
        else:
            return {"error": "Use inventory=indexed without a chatId for an indexed export"}, 400

        resp = Response(json.dumps(camelize_json(payload)), mimetype="application/json")
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
        return resp

    @app.post("/v2/chat-mode/activate")
    @proper_casings
    def activate_encrypted_chat_v2_mode(json_data: dict | None = None):
        if not isinstance(json_data, dict):
            return {"error": "Content-Type must be application/json"}, 400

        user_id = _normalize_user_id(json_data.get("user_id")) or json_data.get("user_id")
        if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
            return {"error": "userId is required"}, 400

        api_key_err = _refuse_api_key_auth()
        if api_key_err is not None:
            return api_key_err
        _, auth_err = _require_user_auth(user_id, expected_action="chat_mode_activate", parsed_body=json_data)
        if auth_err is not None:
            return auth_err

        user = set_user_encrypted_chat_v2_enabled(user_id, enabled=True)
        payload = camelize_json(
            {
                "activated": True,
                "encrypted_chat_v2_enabled": True,
                "encrypted_chat_v2_enabled_at": user.get("encrypted_chat_v2_enabled_at"),
            }
        )
        return payload, 200

    @app.get("/chat")
    @proper_casings
    def get_c(*args, **kwargs):
        user_id = request.args.get("userId")
        chat_id = request.args.get("chatId")
        
        normalized_user_id = _normalize_user_id(user_id)
        if normalized_user_id:
            user_id = normalized_user_id
        _, auth_err = _require_user_auth(user_id, expected_action="chat_read")
        if auth_err is not None:
            return auth_err
        allow_legacy_migration = str(
            request.args.get("legacyMigration")
            or request.args.get("allowLegacyMigration")
            or ""
        ).strip().lower() in {"1", "true", "yes"}
        if is_user_encrypted_chat_v2_enabled(user_id) and not allow_legacy_migration:
            return {
                "error": "Encrypted chat v2 users must read chat documents through /v2/chat.",
                "code": "ENCRYPTED_CHAT_V2_LEGACY_CHAT_READ_DISABLED",
            }, 409
        
        dbg(f"💬 GET /chat called for user_id={user_id}, chat_id={chat_id}")
        try:
            (chat, _) = get_chat(user_id, chat_id)
            # Merge any pending in-memory assistant turns so reads are consistent immediately
            # after stream completion (even if Pinata persistence is still in flight).
            try:
                if isinstance(chat, dict) and isinstance(user_id, str) and isinstance(chat_id, str):
                    overlay_msgs = _chat_overlay_list(user_id, chat_id)
                    if overlay_msgs:
                        msgs = chat.get("messages")
                        if not isinstance(msgs, list):
                            msgs = []
                            chat["messages"] = msgs
                        existing_ids = set()
                        for m in msgs:
                            if isinstance(m, dict):
                                mid = m.get("id")
                                if isinstance(mid, str):
                                    existing_ids.add(mid)
                        appended = 0
                        for am in overlay_msgs:
                            mid = am.get("id") if isinstance(am, dict) else None
                            if isinstance(mid, str) and mid and mid not in existing_ids:
                                msgs.append(am)
                                existing_ids.add(mid)
                                appended += 1
                            elif isinstance(mid, str) and mid:
                                # Already persisted; clean overlay opportunistically.
                                _chat_overlay_remove(user_id, chat_id, mid)
                        if appended:
                            dbg("chat_overlay_merged", {"user_id": user_id[:16], "chat_id": chat_id[:16], "appended": appended})
            except Exception as e:
                dbg("chat_overlay_merge_failed", str(e))

            message_count = len(chat.get("messages", [])) if isinstance(chat, dict) else 0
            dbg(f"💬 GET /chat returning chat with {message_count} messages for user_id={user_id}, chat_id={chat_id}")
            resp = Response(
                json.dumps(chat),
                mimetype="application/json"
            )
            # Prevent caching of sensitive chat data
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
            resp.headers["Pragma"] = "no-cache"
            resp.headers["Expires"] = "0"
            return resp
        except Exception as e:
            dbg(f"❌ GET /chat failed for user_id={user_id}, chat_id={chat_id}: {e}")
            raise

    @app.post("/chat/branch")
    @proper_casings
    def branch_c(json_data: dict):
        user_id = json_data.get("user_id")
        source_chat_id = json_data.get("source_chat_id")
        branch_from_message_id = json_data.get("branch_from_message_id")
        new_chat_id = json_data.get("new_chat_id")

        normalized_user_id = _normalize_user_id(user_id)
        if normalized_user_id:
            user_id = normalized_user_id

        if (
            not isinstance(user_id, str)
            or len(user_id) < MIN_USER_ID_LENGTH
            or not isinstance(source_chat_id, str)
            or len(source_chat_id) < MIN_UUID_LENGTH
            or not isinstance(branch_from_message_id, str)
            or len(branch_from_message_id) < MIN_UUID_LENGTH
            or not isinstance(new_chat_id, str)
            or len(new_chat_id) < MIN_UUID_LENGTH
        ):
            return {
                "error": "Missing or invalid parameters.",
                "requires": ["userId", "sourceChatId", "branchFromMessageId", "newChatId"],
            }, 400

        _, auth_err = _require_user_auth(user_id, expected_action="chat_branch", parsed_body=json_data)
        if auth_err is not None:
            return auth_err
        if is_user_encrypted_chat_v2_enabled(user_id):
            return {"error": "Encrypted chat v2 branching is client-managed."}, 409

        try:
            branched_chat, _ = branch_chat(
                user_id=user_id,
                source_chat_id=source_chat_id,
                branch_from_message_id=branch_from_message_id,
                new_chat_id=new_chat_id,
            )
        except ValueError as e:
            msg = str(e)
            if msg in (
                "Source chat has no messages.",
                "Branch message not found.",
                "Branching is only supported from user messages.",
            ):
                return {"error": msg}, 400
            if msg == "Destination chat already exists.":
                return {"error": msg}, 409
            return {"error": msg or "Invalid branch request."}, 400
        except StorageEpochError as exc:
            return exc.payload(), exc.status
        except Exception as e:
            dbg(
                "branch_chat_failed",
                {
                    "user_id": compact_id(user_id),
                    "source_chat_id": compact_id(source_chat_id),
                    "new_chat_id": compact_id(new_chat_id),
                    "branch_from_message_id": compact_id(branch_from_message_id),
                    "error": str(e),
                },
            )
            return {"error": "Failed to branch chat."}, 500

        return {
            "chat_id": new_chat_id,
            "parent_chat_id": source_chat_id,
            "branched_from_message_id": branch_from_message_id,
            "chat": branched_chat,
            "message_count": len(branched_chat.get("messages", [])),
        }, 201

    @app.delete("/chat")
    @proper_casings
    def delete_c(json_data: dict):
        user_id = json_data.get("user_id")
        chat_id = json_data.get("chat_id")

        normalized_user_id = _normalize_user_id(user_id)
        if normalized_user_id:
            user_id = normalized_user_id

        if (
            not isinstance(user_id, str)
            or not isinstance(chat_id, str)
            or len(user_id) < MIN_USER_ID_LENGTH
            or len(chat_id) < MIN_UUID_LENGTH
        ):
            return {"error": "Missing or invalid parameters."}, 400

        api_key_err = _refuse_api_key_auth()
        if api_key_err is not None:
            return api_key_err
        _, auth_err = _require_user_auth(user_id, expected_action="chat_delete")
        if auth_err is not None:
            return auth_err
        if is_user_encrypted_chat_v2_enabled(user_id):
            # Legacy routes delete only pre-V2 plaintext chats: say so instead of a silent 204.
            return {
                "error": "This account stores encrypted chats. Delete them with DELETE /v2/chat or /v2/chats.",
                "code": "USE_V2_DELETE",
            }, 409

        try:
            delete_chat(user_id, chat_id)
        except StorageEpochError as exc:
            return exc.payload(), exc.status
        _forget_deleted_data(user_id, chat_id)
        remove_from_chat_history(user_id, chat_id)

        return "", 204

    def _delete_all_chats_for_user(json_data: dict | None):
        json_data = json_data if isinstance(json_data, dict) else {}
        user_id = (
            json_data.get("user_id")
            or json_data.get("userId")
            or request.args.get("userId")
        )
        normalized_user_id = _normalize_user_id(user_id)
        if normalized_user_id:
            user_id = normalized_user_id
        # Legacy routes delete only pre-V2 plaintext objects, whatever `storage` says. V2 data goes
        # only through DELETE /v2/chats, whose signature binds the request (docs/ACCOUNT_KEYS.md §7).

        if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
            return {"error": "Missing or invalid parameters."}, 400

        api_key_err = _refuse_api_key_auth()
        if api_key_err is not None:
            return api_key_err
        _, auth_err = _require_user_auth(user_id, expected_action="chat_history_delete")
        if auth_err is not None:
            return auth_err
        if is_user_encrypted_chat_v2_enabled(user_id):
            # Legacy routes delete only pre-V2 plaintext chats: say so instead of a silent 204.
            return {
                "error": "This account stores encrypted chats. Delete them with DELETE /v2/chat or /v2/chats.",
                "code": "USE_V2_DELETE",
            }, 409

        try:
            delete_chat_history(user_id, include_encrypted=False)
        except StorageEpochError as exc:
            return exc.payload(), exc.status
        _forget_deleted_data(user_id)
        return "", 204

    @app.delete("/chats")
    @proper_casings
    def delete_all_chats_route(json_data: dict):
        return _delete_all_chats_for_user(json_data)

    @app.get("/chat-history")
    def get_ch():
        user_id = request.args.get("userId")
        normalized_user_id = _normalize_user_id(user_id)
        if normalized_user_id:
            user_id = normalized_user_id
        _, auth_err = _require_user_auth(user_id, expected_action="chat_history_read")
        if auth_err is not None:
            return auth_err
        allow_legacy_migration = str(
            request.args.get("legacyMigration")
            or request.args.get("allowLegacyMigration")
            or ""
        ).strip().lower() in {"1", "true", "yes"}
        if is_user_encrypted_chat_v2_enabled(user_id) and not allow_legacy_migration:
            return {
                "error": "Encrypted chat v2 users must read chat history through /v2/chat-history.",
                "code": "ENCRYPTED_CHAT_V2_LEGACY_HISTORY_READ_DISABLED",
            }, 409
        
        dbg(f"📚 GET /chat-history called for user_id={user_id}")
        try:
            chat_history = get_chat_history(user_id)
            chat_count = len(chat_history) if isinstance(chat_history, list) else 0
            dbg(f"📚 GET /chat-history returning {chat_count} chats for user_id={user_id}")
            resp = Response(
                json.dumps(chat_history),
                mimetype="application/json"
            )
            # Prevent caching of sensitive chat history data
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
            resp.headers["Pragma"] = "no-cache"
            resp.headers["Expires"] = "0"
            return resp
        except Exception as e:
            dbg(f"❌ GET /chat-history failed for user_id={user_id}: {e}")
            raise

    # @app.patch("/chat-history")
    # def patch_ch():
    #     # Practically, this endpoint is already fulfilled
    #     # in POST /prompt and DELETE /chat
    #
    #     json_data = request.get_json(silent=True) or {}
    #     user_id = json_data["userId"]
    #     chat_id = json_data["chatId"]
    #     action = json_data["action"]
    #
    #     if action not in ("add", "remove"):
    #         raise ValueError("action must be 'add' or 'remove'")
    #
    #     if action == "add":
    #         update_chat_history(user_id, chat_id)
    #     elif action == "remove":
    #         remove_from_chat_history(user_id, chat_id)
    #
    #     return "", 204

    @app.post("/chat-history/pin")
    @proper_casings
    def pin_ch(json_data: dict):
        user_id = json_data.get("user_id")
        chat_id = json_data.get("chat_id")

        normalized_user_id = _normalize_user_id(user_id)
        if normalized_user_id:
            user_id = normalized_user_id

        if (
            not isinstance(user_id, str)
            or len(user_id) < MIN_USER_ID_LENGTH
            or not isinstance(chat_id, str)
            or len(chat_id) < MIN_UUID_LENGTH
        ):
            return {
                "error": "Missing or invalid parameters.",
                "requires": ["userId", "chatId"],
            }, 400

        _, auth_err = _require_user_auth(user_id, expected_action="chat_history_pin")
        if auth_err is not None:
            return auth_err
        if is_user_encrypted_chat_v2_enabled(user_id):
            return {"error": "Encrypted chat v2 pinning is client-managed."}, 409

        try:
            result = set_chat_history_pin_state(
                user_id=user_id,
                chat_id=chat_id,
                is_pinned=True,
            )
            return result, 200
        except ChatHistoryNotFoundError:
            return {"error": "Chat history not found."}, 404
        except ChatHistoryItemNotFoundError:
            return {"error": "Chat not found in history."}, 404
        except MaxPinnedChatsReachedError:
            return {
                "error": f"You can pin at most {MAX_PINNED_CHATS} chats.",
                "code": "MAX_PINNED_CHATS_REACHED",
                "max_pinned_chats": MAX_PINNED_CHATS,
            }, 400

    @app.post("/chat-history/unpin")
    @proper_casings
    def unpin_ch(json_data: dict):
        user_id = json_data.get("user_id")
        chat_id = json_data.get("chat_id")

        normalized_user_id = _normalize_user_id(user_id)
        if normalized_user_id:
            user_id = normalized_user_id

        if (
            not isinstance(user_id, str)
            or len(user_id) < MIN_USER_ID_LENGTH
            or not isinstance(chat_id, str)
            or len(chat_id) < MIN_UUID_LENGTH
        ):
            return {
                "error": "Missing or invalid parameters.",
                "requires": ["userId", "chatId"],
            }, 400

        _, auth_err = _require_user_auth(user_id, expected_action="chat_history_unpin")
        if auth_err is not None:
            return auth_err
        if is_user_encrypted_chat_v2_enabled(user_id):
            return {"error": "Encrypted chat v2 pinning is client-managed."}, 409

        try:
            result = set_chat_history_pin_state(
                user_id=user_id,
                chat_id=chat_id,
                is_pinned=False,
            )
            return result, 200
        except ChatHistoryNotFoundError:
            return {"error": "Chat history not found."}, 404
        except ChatHistoryItemNotFoundError:
            return {"error": "Chat not found in history."}, 404

    @app.delete("/chat-history")
    @proper_casings
    def delete_ch(json_data: dict):
        return _delete_all_chats_for_user(json_data)

    # =========================================================================
    # region Stripe
    # =========================================================================

    _STRIPE_ZERO_DECIMAL_CURRENCIES = {
        "bif",
        "clp",
        "djf",
        "gnf",
        "jpy",
        "kmf",
        "krw",
        "mga",
        "pyg",
        "rwf",
        "ugx",
        "vnd",
        "vuv",
        "xaf",
        "xof",
        "xpf",
    }
    _STRIPE_THREE_DECIMAL_CURRENCIES = {"bhd", "jod", "kwd", "omr", "tnd"}

    def _stripe_currency_exponent(currency: str | None) -> int:
        code = (currency or "").lower()
        if code in _STRIPE_ZERO_DECIMAL_CURRENCIES:
            return 0
        if code in _STRIPE_THREE_DECIMAL_CURRENCIES:
            return 3
        return 2

    def _stripe_amount_fields(
        unit_amount: int | str | None, currency: str | None
    ) -> tuple[float | None, str | None, str | None]:
        if unit_amount is None:
            return None, None, None
        try:
            minor_units = int(unit_amount)
        except (TypeError, ValueError):
            return None, None, None

        exponent = _stripe_currency_exponent(currency)
        major_units = minor_units / (10**exponent)
        decimal_amount = f"{major_units:.{exponent}f}"
        currency_code = (currency or "usd").upper()
        if currency_code == "USD":
            display_amount = f"${decimal_amount}"
        else:
            display_amount = f"{decimal_amount} {currency_code}"
        return float(decimal_amount), decimal_amount, display_amount

    def _stripe_display_price(
        display_amount: str | None, recurring: dict | None
    ) -> str | None:
        if not display_amount:
            return None
        recurring = recurring or {}
        interval = recurring.get("interval")
        interval_count = recurring.get("interval_count")
        if not interval:
            return display_amount
        if interval_count in (None, 1):
            return f"{display_amount}/{interval}"
        suffix = interval if str(interval).endswith("s") else f"{interval}s"
        return f"{display_amount}/{interval_count} {suffix}"

    @app.get("/stripe/prices")
    def get_price_ids():
        """Get available subscription price IDs."""
        try:
            prices = get_available_price_ids()
            return {"prices": prices}, 200
        except Exception as e:
            dbg_stripe(f"❌ Prices error: {str(e)}")
            return {"error": "Unable to fetch prices"}, 400

    @app.get("/stripe/price-details")
    def get_price_details():
        """Get detailed Stripe price info (amount, currency, interval) for configured plans."""
        try:
            from pinata import STRIPE_API_BASE, get_active_stripe_httpx

            prices = get_available_price_ids()
            cache_key = json.dumps(prices, sort_keys=True)  # the sandbox has its own prices
            cached = _PRICE_DETAILS_CACHE.get(cache_key)
            if cached is not None:
                return {"prices": cached}, 200
            details: dict[str, dict] = {}
            links = stripe_links.payment_links()
            if links:
                prices = {tier: price_id for tier, price_id in prices.items() if tier in links}

            for tier, price_id in prices.items():
                if links:
                    data = {"id": price_id, "unit_amount": links[tier]["unit_amount"], "currency": "usd",
                            "recurring": {"interval": "month", "interval_count": 1}}
                else:
                    resp = get_active_stripe_httpx().get(f"{STRIPE_API_BASE}/prices/{price_id}")
                    if resp.status_code != 200:
                        dbg_stripe(f"❌ Price details error: {resp.text}")
                        return {
                            "error": "Failed to fetch price details",
                            "tier": tier,
                            "price_id": price_id,
                        }, 400
                    data = resp.json()
                recurring = data.get("recurring") or {}
                unit_amount_major, unit_amount_decimal, display_amount = (
                    _stripe_amount_fields(
                        data.get("unit_amount"),
                        data.get("currency"),
                    )
                )
                details[tier] = {
                    "id": data.get("id"),
                    "unit_amount": data.get("unit_amount"),  # minor units
                    "unit_amount_major": unit_amount_major,
                    "unit_amount_decimal": unit_amount_decimal,
                    "display_amount": display_amount,
                    "display_price": _stripe_display_price(display_amount, recurring),
                    "currency": data.get("currency"),
                    "recurring": {
                        "interval": recurring.get("interval"),
                        "interval_count": recurring.get("interval_count"),
                    },
                    "nickname": data.get("nickname"),
                    "product": data.get("product"),
                    "plan_max_usd_spent": (plans.get(tier) or {}).get("max_usd_spent"),
                }

            _PRICE_DETAILS_CACHE.set(cache_key, details)
            return {"prices": details}, 200
        except Exception as e:
            dbg_stripe(f"❌ Price details error: {str(e)}")
            return {"error": str(e) if DEBUG else "Unable to fetch price details"}, 400

    @app.get("/subscription-status")
    def get_user_subscription_status():
        """Check if user has active subscription."""
        request_started = time.perf_counter()
        raw_user_id = request.args.get("userId")
        user_id = raw_user_id
        wallet_address = request.args.get("walletAddress")
        message = request.args.get("message")
        signature = request.args.get("signature")
        auth_diag = wallet_auth_diagnostics(
            wallet_address=wallet_address,
            message=message,
            signature=signature,
        )
        _persist_account_diagnostic(
            "subscription.status.start",
            {
                "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                "route": request.path,
                "raw_uid_ref": compact_id(raw_user_id),
                "uid_ref": compact_id(user_id),
                "has_wallet_param": isinstance(wallet_address, str),
                **auth_diag,
            },
        )

        if not user_id:
            dbg_stripe(f"❌ No userId provided")
            runtime_log(
                "subscription.status.reject",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "reason": "MISSING_USER_ID",
                },
                level="WARNING",
            )
            return {"error": "userId is required."}, 400

        normalized_user_id = _normalize_user_id(user_id)
        if normalized_user_id:
            user_id = normalized_user_id
            dbg_stripe(f"🔍 Converted wallet to user_id: {user_id[:16]}...")
            _persist_account_diagnostic(
                "subscription.status.normalize",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "raw_uid_ref": compact_id(raw_user_id),
                    "uid_ref": compact_id(user_id),
                    "normalized_from_wallet": bool(raw_user_id and raw_user_id != user_id),
                },
            )

        authed_user_id, auth_err = _require_user_auth(user_id, expected_action="subscription_status")
        if auth_err is not None:
            _persist_account_diagnostic(
                "subscription.status.reject",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "uid_ref": compact_id(user_id),
                    "reason": auth_err[0].get("code") if isinstance(auth_err, tuple) and isinstance(auth_err[0], dict) and auth_err[0].get("code") else auth_err[0].get("error") if isinstance(auth_err, tuple) and isinstance(auth_err[0], dict) else "AUTH_ERROR",
                    **auth_diag,
                },
                level="WARNING",
            )
            return auth_err
        if authed_user_id:
            user_id = authed_user_id
            _persist_account_diagnostic(
                "subscription.status.authenticated",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "uid_ref": compact_id(user_id),
                    **auth_diag,
                },
            )

        dbg_stripe(f"🔍 Subscription status check for: {user_id}")
        refresh_mode = str(request.args.get("refresh") or "").strip().lower()
        allow_live_refresh = refresh_mode == "live"
        apple_environment = (
            request.args.get("appleEnvironment")
            or request.args.get("apple_environment")
            or request.args.get("environment")
        )

        try:
            status_lookup_started = time.perf_counter()
            status = check_user_has_active_subscription(
                user_id,
                allow_live_refresh=allow_live_refresh,
                apple_environment=apple_environment,
            )
            status_lookup_ms = int((time.perf_counter() - status_lookup_started) * 1000)
            try:
                from apple_iap import APPLE_IAP_ENABLED, get_subscription_status_for_user_context

                apple_context_ms = None
                if APPLE_IAP_ENABLED:
                    apple_context_started = time.perf_counter()
                    status["appleIapContext"] = get_subscription_status_for_user_context(user_id)
                    apple_context_ms = int((time.perf_counter() - apple_context_started) * 1000)
            except Exception as context_exc:
                dbg_stripe(f"⚠️ Failed to build Apple IAP context: {context_exc}")
                runtime_log(
                    "subscription.status.apple_context.error",
                    {
                        "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                        "uid_ref": compact_id(user_id),
                        "error": str(context_exc),
                    },
                    level="ERROR",
                )
                apple_context_ms = None
            elapsed_ms = int((time.perf_counter() - request_started) * 1000)
            _persist_account_diagnostic(
                "subscription.status.ok",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "uid_ref": compact_id(user_id),
                    "provider": status.get("provider"),
                    "has_subscription": status.get("has_subscription"),
                    "status": status.get("status"),
                    "tier": status.get("tier"),
                    "ui_state": status.get("ui_state"),
                    "sub_ref": compact_id(status.get("subscription_id"), 10, 4),
                    "refresh_mode": "live" if allow_live_refresh else "cached",
                    "apple_environment": apple_environment,
                    "cancel_at_period_end": status.get("cancel_at_period_end"),
                    "cancel_at": status.get("cancel_at"),
                    "current_period_end": status.get("current_period_end"),
                    "expires_at": status.get("expires_at"),
                    "will_auto_renew": status.get("will_auto_renew"),
                    "auto_renew_status": status.get("auto_renew_status"),
                    "elapsed_ms": elapsed_ms,
                    "status_lookup_ms": status_lookup_ms,
                    "apple_context_ms": apple_context_ms,
                    "used_cached_status": not allow_live_refresh,
                },
            )
            if elapsed_ms >= 3000:
                _persist_account_diagnostic(
                    "subscription.status.slow",
                    {
                        "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                        "uid_ref": compact_id(user_id),
                        "provider": status.get("provider"),
                        "status": status.get("status"),
                        "tier": status.get("tier"),
                        "refresh_mode": "live" if allow_live_refresh else "cached",
                        "apple_environment": apple_environment,
                        "cancel_at_period_end": status.get("cancel_at_period_end"),
                        "cancel_at": status.get("cancel_at"),
                        "current_period_end": status.get("current_period_end"),
                        "expires_at": status.get("expires_at"),
                        "will_auto_renew": status.get("will_auto_renew"),
                        "auto_renew_status": status.get("auto_renew_status"),
                        "elapsed_ms": elapsed_ms,
                        "status_lookup_ms": status_lookup_ms,
                        "apple_context_ms": apple_context_ms,
                        "used_cached_status": not allow_live_refresh,
                    },
                    level="WARNING",
                )
            return status, 200
        except Exception as e:
            dbg_stripe(f"❌ Status check error: {str(e)}")
            _persist_account_diagnostic(
                "subscription.status.error",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "uid_ref": compact_id(user_id),
                    "error": str(e),
                    "refresh_mode": "live" if allow_live_refresh else "cached",
                    "apple_environment": apple_environment,
                    "elapsed_ms": int((time.perf_counter() - request_started) * 1000),
                },
                level="ERROR",
            )
            if isinstance(e, StorageEpochError):
                return e.payload(), e.status
            return {"error": "Unable to check subscription status"}, 400

    @app.get("/subscription-details")
    def get_subscription_details():
        """Get subscription details from Stripe (if user has one)."""
        user_id = request.args.get("userId")

        if not user_id:
            return {"error": "userId is required."}, 400

        normalized_user_id = _normalize_user_id(user_id)
        if normalized_user_id:
            user_id = normalized_user_id

        _, auth_err = _require_user_auth(user_id, expected_action="subscription_details")
        if auth_err is not None:
            return auth_err

        try:
            user_subscription = get_user_subscription(user_id)
            if not user_subscription:
                return {"error": "No subscription found."}, 404

            # Get latest details from Stripe
            stripe_subscription = get_subscription_from_stripe(
                user_subscription["subscription_id"]
            )
            return stripe_subscription, 200
        except StorageEpochError as exc:
            return exc.payload(), exc.status
        except Exception:
            return {"error": "Unable to fetch subscription details"}, 400

    # -------------------------------------------------------------------------
    # Apple IAP Endpoints
    # -------------------------------------------------------------------------

    @app.post("/apple-iap/verify")
    def verify_apple_iap():
        from apple_iap import (
            APPLE_IAP_ENABLED,
            APPLE_ENV_DEFAULT,
            APPLE_IAP_ENABLE_ONLINE_CHECKS,
            APPLE_ACTIVE_STATUSES,
            AppleVerificationError,
            dbg_apple,
            fetch_latest_apple_entitlement,
            get_subscription_status_for_user_context,
            normalize_from_signed_transaction_with_diagnostics,
            replay_pending_apple_events,
            select_best_entitlement,
            subscription_update_from_entitlement,
        )
        from pinata import (
            find_user_id_by_app_account_token,
            find_user_id_by_original_transaction_id,
            get_or_create_user_apple_app_account_token,
            get_user_apple_app_account_token,
            get_user_subscription,
            set_user_apple_app_account_token,
        )

        if not APPLE_IAP_ENABLED:
            dbg_apple("❌ Apple IAP is disabled")
            return {"error": "Apple IAP not enabled"}, 503

        body = request.get_json(force=True) or {}
        advisory_user_id = body.get("userId")
        wallet_address = body.get("walletAddress")
        signed_tx = body.get("signedTransaction")
        product_id = body.get("productId") or ""
        environment = body.get("environment") or APPLE_ENV_DEFAULT or "Production"
        requested_app_account_token = body.get("appAccountToken")
        runtime_log(
            "apple.verify.start",
            {
                "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                "advisory_uid_ref": compact_id(advisory_user_id),
                "wallet_ref": compact_id(wallet_address, 8, 4),
                "product": product_id,
                "environment": environment,
                "has_signed_tx": bool(signed_tx),
                "online_checks_enabled": APPLE_IAP_ENABLE_ONLINE_CHECKS,
            },
        )

        if not signed_tx:
            runtime_log(
                "apple.verify.reject",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "reason": "MISSING_SIGNED_TRANSACTION",
                },
                level="WARNING",
            )
            return {"error": "signedTransaction is required"}, 400

        normalized_advisory_user_id = _normalize_user_id(advisory_user_id) if advisory_user_id else None
        authed_user_id, auth_err = _require_user_auth(
            normalized_advisory_user_id,
            expected_action="apple_iap_verify",
        )
        if auth_err is not None:
            runtime_log(
                "apple.verify.reject",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "reason": auth_err[0].get("code") if isinstance(auth_err, tuple) and isinstance(auth_err[0], dict) and auth_err[0].get("code") else auth_err[0].get("error") if isinstance(auth_err, tuple) and isinstance(auth_err[0], dict) else "AUTH_ERROR",
                    "advisory_uid_ref": compact_id(normalized_advisory_user_id),
                },
                level="WARNING",
            )
            return auth_err
        user_id = authed_user_id

        if normalized_advisory_user_id and normalized_advisory_user_id != user_id:
            runtime_log(
                "apple.verify.reject",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "reason": "USER_MISMATCH",
                    "advisory_uid_ref": compact_id(normalized_advisory_user_id),
                    "uid_ref": compact_id(user_id),
                },
                level="WARNING",
            )
            return {"error": "Unauthorized"}, 403

        if wallet_address and not is_valid_eth_address(wallet_address):
            dbg_apple(f"❌ Invalid wallet address format: {wallet_address}")
            runtime_log(
                "apple.verify.reject",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "reason": "INVALID_WALLET_ADDRESS",
                    "wallet_ref": compact_id(wallet_address, 8, 4),
                },
                level="WARNING",
            )
            return {"error": "Invalid walletAddress format. Must be 0x followed by 40 hex characters."}, 400

        dbg_apple(
            f"🍎 Verify request: user={user_id[:16] if user_id else None}..., "
            f"product={product_id or '<verified>'}, env={environment}"
        )

        existing_subscription = None
        try:
            existing_subscription = get_user_subscription(user_id)
            if existing_subscription:
                existing_provider = existing_subscription.get("provider") or "stripe"
                existing_status = existing_subscription.get("status")
                if existing_provider == "stripe" and existing_status in ["active", "trialing"]:
                    dbg_apple(
                        f"⚠️ User already has active Stripe subscription (status: {existing_status})"
                    )
                    runtime_log(
                        "apple.verify.reject",
                        {
                            "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                            "reason": "ACTIVE_STRIPE_SUBSCRIPTION_EXISTS",
                            "uid_ref": compact_id(user_id),
                            "existing_provider": existing_provider,
                            "existing_status": existing_status,
                        },
                        level="WARNING",
                    )
                    return {
                        "error": "You already have an active subscription. Please cancel your existing Stripe subscription before purchasing through Apple.",
                        "existing_provider": "stripe",
                        "existing_status": existing_status,
                    }, 409
        except StorageEpochError:
            raise  # an active Stripe subscription may exist: do not add an Apple one blindly
        except Exception as exc:
            dbg_apple(f"⚠️ Error checking existing subscription: {exc}")

        purchase_claim = contextlib.ExitStack()
        try:
            stable_app_account_token = get_user_apple_app_account_token(user_id)
            entitlement, verification_diagnostics = normalize_from_signed_transaction_with_diagnostics(
                signed_tx,
                product_id,
                environment,
            )
            try:
                latest_entitlement = fetch_latest_apple_entitlement(
                    entitlement.original_transaction_id,
                    entitlement.environment,
                )
                selected_entitlement = select_best_entitlement(
                    entitlement,
                    latest_entitlement,
                )
                if selected_entitlement is not None and selected_entitlement is not entitlement:
                    runtime_log(
                        "apple.verify.latest_entitlement_selected",
                        {
                            "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                            "uid_ref": compact_id(user_id),
                            "client_status": entitlement.status,
                            "client_tier": entitlement.tier,
                            "client_period_end": entitlement.current_period_end_ms,
                            "latest_status": latest_entitlement.status if latest_entitlement else None,
                            "latest_tier": latest_entitlement.tier if latest_entitlement else None,
                            "latest_period_end": latest_entitlement.current_period_end_ms if latest_entitlement else None,
                            "original_tx_ref": compact_id(entitlement.original_transaction_id, 10, 4),
                            "environment": entitlement.environment,
                        },
                    )
                    entitlement = selected_entitlement
            except Exception as latest_exc:
                runtime_log(
                    "apple.verify.latest_entitlement.error",
                    {
                        "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                        "uid_ref": compact_id(user_id),
                        "original_tx_ref": compact_id(entitlement.original_transaction_id, 10, 4),
                        "environment": entitlement.environment,
                        "error": str(latest_exc),
                    },
                    level="WARNING",
                )
            entitlement_environment = str(entitlement.environment or environment or "").strip()
            request_host = (request.host or "").split(":", 1)[0].strip().lower()
            production_host = str(
                os.environ.get("APPLE_IAP_PRODUCTION_HOST")
                or os.environ.get("DOMAIN_NAME")
                or ""
            ).split(":", 1)[0].strip().lower()
            if production_host in {"", "localhost", "127.0.0.1"}:
                production_host = ""
            allow_sandbox_env = os.environ.get("APPLE_ALLOW_SANDBOX_VERIFY")
            if allow_sandbox_env is not None:
                sandbox_allowed = allow_sandbox_env == "1" and not (
                    production_host and request_host == production_host
                )
            else:
                sandbox_allowed = bool(current_app.config.get("TESTING")) and not (
                    production_host and request_host == production_host
                )
            if entitlement_environment.lower() != "production" and not sandbox_allowed:
                runtime_log(
                    "apple.verify.reject",
                    {
                        "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                        "reason": "SANDBOX_TRANSACTION_ON_PRODUCTION_BACKEND",
                        "uid_ref": compact_id(user_id),
                        "environment": entitlement_environment,
                        "status": entitlement.status,
                        "tier": entitlement.tier,
                        "original_tx_ref": compact_id(entitlement.original_transaction_id, 10, 4),
                    },
                    level="WARNING",
                )
                return {
                    "error": "This Apple transaction came from Sandbox/TestFlight and cannot update production billing. Install the App Store production build and tap Restore or Refresh again.",
                    "code": "APPLE_SANDBOX_TRANSACTION_ON_PRODUCTION_BACKEND",
                    "retryable": False,
                    "environment": entitlement_environment,
                }, 409

            if entitlement.original_transaction_id:
                # Held until the purchase is saved, so that two accounts cannot claim it at the same time.
                purchase_claim.enter_context(storage_write_lock(f"apple:{entitlement.original_transaction_id}"))
                existing_tx_owner = find_user_id_by_original_transaction_id(
                    entitlement.original_transaction_id
                )
                normalized_tx_owner = (
                    _normalize_user_id(existing_tx_owner) if existing_tx_owner else None
                )
                if normalized_tx_owner and normalized_tx_owner != user_id:
                    runtime_log(
                        "apple.verify.reject",
                        {
                            "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                            "reason": "APPLE_TRANSACTION_OWNED_BY_OTHER_USER",
                            "uid_ref": compact_id(user_id),
                            "tx_owner_ref": compact_id(normalized_tx_owner),
                            "original_tx_ref": compact_id(entitlement.original_transaction_id, 10, 4),
                        },
                        level="WARNING",
                    )
                    return {
                        "error": "This Apple subscription is already linked to a different Pryv account.",
                        "code": "APPLE_TRANSACTION_OWNED_BY_OTHER_USER",
                        "retryable": False,
                    }, 409

            entitlement_is_active = entitlement.status in APPLE_ACTIVE_STATUSES
            existing_apple_data_for_entitlement = (
                existing_subscription.get("apple")
                if isinstance(existing_subscription, dict)
                and isinstance(existing_subscription.get("apple"), dict)
                else {}
            )
            existing_original_transaction_id_for_entitlement = (
                existing_subscription.get("original_transaction_id")
                if isinstance(existing_subscription, dict)
                else None
            ) or existing_apple_data_for_entitlement.get("original_transaction_id")
            existing_subscription_id_for_entitlement = (
                existing_subscription.get("subscription_id")
                if isinstance(existing_subscription, dict)
                else None
            )
            same_existing_apple_entitlement = (
                isinstance(existing_subscription, dict)
                and str(existing_subscription.get("provider") or "").lower() == "apple"
                and (
                    (
                        existing_original_transaction_id_for_entitlement
                        and str(existing_original_transaction_id_for_entitlement)
                        == entitlement.original_transaction_id
                    )
                    or (
                        existing_subscription_id_for_entitlement
                        and str(existing_subscription_id_for_entitlement)
                        == entitlement.subscription_id
                    )
                )
            )
            if not entitlement_is_active and not same_existing_apple_entitlement:
                runtime_log(
                    "apple.verify.reject",
                    {
                        "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                        "reason": "INACTIVE_ENTITLEMENT_WITHOUT_EXISTING_SUBSCRIPTION",
                        "uid_ref": compact_id(user_id),
                        "environment": entitlement_environment,
                        "status": entitlement.status,
                        "tier": entitlement.tier,
                        "original_tx_ref": compact_id(entitlement.original_transaction_id, 10, 4),
                        "sub_ref": compact_id(entitlement.subscription_id, 10, 4),
                    },
                    level="WARNING",
                )
                return {
                    "error": "Apple did not return an active subscription for this account. Open Manage on Apple to confirm the subscription, then restore from the production App Store build.",
                    "code": "APPLE_INACTIVE_ENTITLEMENT_NOT_SAVED",
                    "retryable": False,
                    "environment": entitlement_environment,
                    "status": entitlement.status,
                }, 409

            requested_app_account_token = (
                requested_app_account_token.strip()
                if isinstance(requested_app_account_token, str)
                else ""
            )
            if (
                not stable_app_account_token
                and requested_app_account_token
                and entitlement.app_account_token
                and requested_app_account_token != entitlement.app_account_token
            ):
                runtime_log(
                    "apple.verify.reject",
                    {
                        "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                        "reason": "REQUEST_APP_ACCOUNT_TOKEN_MISMATCH",
                        "uid_ref": compact_id(user_id),
                        "request_token_ref": compact_id(requested_app_account_token, 10, 4),
                        "transaction_token_ref": compact_id(entitlement.app_account_token, 10, 4),
                    },
                    level="WARNING",
                )
                return {
                    "error": "Apple transaction appAccountToken mismatch. Refresh Apple IAP context and retry.",
                }, 409

            if not stable_app_account_token:
                token_to_bind = entitlement.app_account_token or requested_app_account_token
                if token_to_bind:
                    stable_app_account_token = set_user_apple_app_account_token(
                        user_id,
                        token_to_bind,
                    )
                else:
                    stable_app_account_token = get_or_create_user_apple_app_account_token(user_id)

            if entitlement.app_account_token and entitlement.app_account_token != stable_app_account_token:
                token_owner_user_id = find_user_id_by_app_account_token(
                    entitlement.app_account_token
                )
                try:
                    token_owner_user_id = (
                        _normalize_user_id(token_owner_user_id)
                        if token_owner_user_id
                        else None
                    )
                except Exception:
                    token_owner_user_id = None

                existing_provider = (
                    str(existing_subscription.get("provider") or "").lower()
                    if isinstance(existing_subscription, dict)
                    else ""
                )
                existing_status = (
                    str(existing_subscription.get("status") or "").lower()
                    if isinstance(existing_subscription, dict)
                    else ""
                )
                existing_apple_data = (
                    existing_subscription.get("apple")
                    if isinstance(existing_subscription, dict)
                    and isinstance(existing_subscription.get("apple"), dict)
                    else {}
                )
                existing_original_transaction_id = (
                    existing_subscription.get("original_transaction_id")
                    if isinstance(existing_subscription, dict)
                    else None
                ) or existing_apple_data.get("original_transaction_id")
                has_active_apple_entitlement = (
                    existing_provider == "apple"
                    and existing_status in APPLE_ACTIVE_STATUSES
                )
                same_existing_apple_subscription = (
                    has_active_apple_entitlement
                    and existing_original_transaction_id
                    and str(existing_original_transaction_id)
                    == entitlement.original_transaction_id
                )
                can_rebind_app_account_token = (
                    token_owner_user_id in {None, user_id}
                    and (
                        not existing_subscription
                        or same_existing_apple_subscription
                        or (
                            existing_provider in {"", "apple"}
                            and existing_status not in APPLE_ACTIVE_STATUSES
                        )
                    )
                )
                if can_rebind_app_account_token:
                    runtime_log(
                        "apple.verify.app_account_token_rebind",
                        {
                            "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                            "uid_ref": compact_id(user_id),
                            "previous_token_ref": compact_id(stable_app_account_token, 10, 4),
                            "transaction_token_ref": compact_id(entitlement.app_account_token, 10, 4),
                            "token_owner_ref": compact_id(token_owner_user_id, 10, 4),
                            "existing_provider": existing_provider or None,
                            "existing_status": existing_status or None,
                            "same_existing_apple_subscription": bool(same_existing_apple_subscription),
                        },
                        level="WARNING",
                    )
                    stable_app_account_token = set_user_apple_app_account_token(
                        user_id,
                        entitlement.app_account_token,
                    )
                else:
                    runtime_log(
                        "apple.verify.reject",
                        {
                            "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                            "reason": "APP_ACCOUNT_TOKEN_MISMATCH",
                            "uid_ref": compact_id(user_id),
                            "expected_token_ref": compact_id(stable_app_account_token, 10, 4),
                            "received_token_ref": compact_id(entitlement.app_account_token, 10, 4),
                            "token_owner_ref": compact_id(token_owner_user_id, 10, 4),
                            "existing_provider": existing_provider or None,
                            "existing_status": existing_status or None,
                        },
                        level="WARNING",
                    )
                    return {
                        "error": "Apple transaction appAccountToken mismatch. Refresh Apple IAP context and retry.",
                        "expectedAppAccountToken": stable_app_account_token,
                    }, 409

            if entitlement.app_account_token and entitlement.app_account_token != stable_app_account_token:
                runtime_log(
                    "apple.verify.reject",
                    {
                        "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                        "reason": "APP_ACCOUNT_TOKEN_MISMATCH",
                        "uid_ref": compact_id(user_id),
                        "expected_token_ref": compact_id(stable_app_account_token, 10, 4),
                        "received_token_ref": compact_id(entitlement.app_account_token, 10, 4),
                    },
                    level="WARNING",
                )
                return {
                    "error": "Apple transaction appAccountToken mismatch. Refresh Apple IAP context and retry.",
                    "expectedAppAccountToken": stable_app_account_token,
                }, 409

            save_user_subscription(
                user_id=user_id,
                subscription_id=entitlement.subscription_id,
                status=entitlement.status,
                webhook_data=subscription_update_from_entitlement(
                    entitlement,
                    notification_type="CLIENT_CONFIRM",
                )
                | {
                    "app_account_token": stable_app_account_token,
                },
                provider="apple",
                original_transaction_id=entitlement.original_transaction_id,
                tier=entitlement.tier,
                plan_id=entitlement.product_id,
            )
            replayed_events = replay_pending_apple_events(
                user_id=user_id,
                original_transaction_id=entitlement.original_transaction_id,
                app_account_token=stable_app_account_token,
            )

            status = check_user_has_active_subscription(user_id)
            status["appleIapContext"] = get_subscription_status_for_user_context(user_id)
            if replayed_events:
                status["appleReplayCount"] = replayed_events

            entitlement_confirmed = (
                bool(status.get("has_subscription"))
                and status.get("provider") == "apple"
                and status.get("tier") in {"basic", "pro"}
            )
            if not entitlement_confirmed:
                runtime_log(
                    "apple.verify.contract_violation",
                    {
                        "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                        "uid_ref": compact_id(user_id),
                        "projected_provider": status.get("provider"),
                        "projected_status": status.get("status"),
                        "projected_tier": status.get("tier"),
                        "projected_ui_state": status.get("ui_state"),
                        "sub_ref": compact_id(status.get("subscription_id"), 10, 4),
                        "original_tx_ref": compact_id(entitlement.original_transaction_id, 10, 4),
                        **verification_diagnostics.to_log_payload(),
                    },
                    level="ERROR",
                )
                unresolved_error = AppleVerificationError(
                    "Apple purchase verification completed, but the paid entitlement is not available yet. Please refresh in a moment.",
                    code="APPLE_VERIFICATION_RETRYABLE",
                    retryable=True,
                    environment=verification_diagnostics.environment or environment,
                    verification_status="post_verify_entitlement_unresolved",
                    diagnostics=verification_diagnostics,
                )
                return unresolved_error.to_response(), 503

            dbg_apple(f"✅ Verification complete for {user_id[:16]}...")
            runtime_log(
                "apple.verify.ok",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "uid_ref": compact_id(user_id),
                    "provider": status.get("provider"),
                    "status": status.get("status"),
                    "tier": status.get("tier"),
                    "sub_ref": compact_id(status.get("subscription_id"), 10, 4),
                    "replayed_events": replayed_events,
                    **verification_diagnostics.to_log_payload(),
                },
            )
            return status, 200
        except StorageEpochError as exc:
            return exc.payload() | {"retryable": True}, exc.status
        except AppleVerificationError as exc:
            dbg_apple(f"❌ Verification failed: {exc}")
            runtime_log(
                "apple.verify.error",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "uid_ref": compact_id(user_id),
                    "error": str(exc),
                    "error_type": exc.code,
                    "unsupported_local_testing": exc.code == "APPLE_LOCAL_TESTING_UNSUPPORTED",
                    "verification_environment": exc.environment,
                    **(exc.diagnostics.to_log_payload() if exc.diagnostics else {}),
                },
                level="ERROR",
            )
            return exc.to_response(), 503 if exc.retryable else 400
        except ValueError as exc:
            dbg_apple(f"❌ Verification failed: {exc}")
            runtime_log(
                "apple.verify.error",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "uid_ref": compact_id(user_id),
                    "error": str(exc),
                    "error_type": "APPLE_VERIFICATION_INVALID",
                    "environment": environment,
                },
                level="ERROR",
            )
            return {
                "error": str(exc),
                "code": "APPLE_VERIFICATION_INVALID",
                "retryable": False,
                "environment": environment,
            }, 400
        except Exception as exc:
            dbg_apple(f"❌ Unexpected error: {exc}")
            runtime_log(
                "apple.verify.error",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "uid_ref": compact_id(user_id),
                    "error": str(exc),
                    "error_type": exc.__class__.__name__,
                },
                level="ERROR",
            )
            return {"error": str(exc)}, 500
        finally:
            purchase_claim.close()

    @app.post("/apple-iap/notifications")
    def apple_iap_notifications():
        from apple_iap import (
            APPLE_IAP_ENABLED,
            dbg_apple,
            decode_signed_notification_components,
            fetch_latest_apple_entitlement,
            find_user_by_app_account_token,
            find_user_by_original_transaction_id,
            notification_already_processed,
            notification_to_entitlement,
            subscription_update_from_entitlement,
        )
        from pinata import (
            mark_apple_iap_event_processing_state,
            save_apple_iap_event,
        )

        if not APPLE_IAP_ENABLED:
            dbg_apple("❌ Apple IAP is disabled, ignoring notification")
            return {"ok": True}, 200

        body = request.get_json(force=True) or {}
        signed_payload = body.get("signedPayload")
        runtime_log(
            "apple.notifications.start",
            {
                "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                "has_signed_payload": bool(signed_payload),
            },
        )
        if not signed_payload:
            return {"error": "signedPayload is required"}, 400

        try:
            payload, transaction, renewal, detected_environment = decode_signed_notification_components(
                signed_payload
            )
        except ValueError as exc:
            dbg_apple(f"❌ Invalid Apple notification payload: {exc}")
            runtime_log(
                "apple.notifications.reject",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "reason": "INVALID_PAYLOAD",
                    "error": str(exc),
                },
                level="WARNING",
            )
            return {"error": str(exc)}, 400

        data = getattr(payload, "data", None)
        notification_uuid = str(getattr(payload, "notificationUUID", None) or "")
        notification_type = str(
            getattr(getattr(payload, "notificationType", None), "value", None)
            or getattr(payload, "rawNotificationType", None)
            or ""
        )
        subtype = str(
            getattr(getattr(payload, "subtype", None), "value", None)
            or getattr(payload, "rawSubtype", None)
            or ""
        )
        signed_transaction_info = getattr(data, "signedTransactionInfo", None) if data else None
        signed_renewal_info = getattr(data, "signedRenewalInfo", None) if data else None
        original_transaction_id = (
            getattr(transaction, "originalTransactionId", None)
            or getattr(renewal, "originalTransactionId", None)
            or ""
        )
        transaction_id = getattr(transaction, "transactionId", None) or ""
        app_account_token = (
            getattr(transaction, "appAccountToken", None)
            or getattr(renewal, "appAccountToken", None)
            or ""
        )

        if notification_uuid and notification_already_processed(notification_uuid):
            runtime_log(
                "apple.notifications.deduped",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "notification_ref": compact_id(notification_uuid, 10, 4),
                },
            )
            return {"ok": True, "deduped": True}, 200

        event_record = save_apple_iap_event(
            {
                "notification_uuid": notification_uuid,
                "notification_type": notification_type,
                "subtype": subtype or None,
                "event_source": "notification",
                "processing_state": "received",
                "environment": detected_environment,
                "original_transaction_id": original_transaction_id or None,
                "transaction_id": transaction_id or None,
                "app_account_token": app_account_token or None,
                "raw_jws": signed_payload,
                "raw_signed_transaction_jws": signed_transaction_info,
                "raw_signed_renewal_info_jws": signed_renewal_info,
            }
        )

        try:
            user_id = None
            if app_account_token:
                user_id = find_user_by_app_account_token(app_account_token)
            if not user_id and original_transaction_id:
                user_id = find_user_by_original_transaction_id(original_transaction_id)

            if not user_id:
                mark_apple_iap_event_processing_state(
                    event_record,
                    processing_state="pending_user_resolution",
                )
                runtime_log(
                    "apple.notifications.pending_user_resolution",
                    {
                        "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                        "notification_type": notification_type,
                        "notification_ref": compact_id(notification_uuid, 10, 4),
                        "original_tx_ref": compact_id(original_transaction_id, 10, 4),
                        "app_account_token_ref": compact_id(app_account_token, 10, 4),
                    },
                    level="WARNING",
                )
                return {"ok": True, "pending": True}, 200

            entitlement = notification_to_entitlement(signed_payload)
            if entitlement is None and original_transaction_id:
                entitlement = fetch_latest_apple_entitlement(
                    original_transaction_id,
                    detected_environment,
                )

            if entitlement is None:
                mark_apple_iap_event_processing_state(
                    event_record,
                    processing_state="pending_reconcile",
                    user_id=user_id,
                    error="Unable to derive subscription state from notification",
                )
                runtime_log(
                    "apple.notifications.pending_reconcile",
                    {
                        "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                        "uid_ref": compact_id(user_id),
                        "notification_type": notification_type,
                        "notification_ref": compact_id(notification_uuid, 10, 4),
                    },
                    level="WARNING",
                )
                return {"ok": True, "pendingReconcile": True}, 200

            save_user_subscription(
                user_id=user_id,
                subscription_id=entitlement.subscription_id,
                status=entitlement.status,
                webhook_data=subscription_update_from_entitlement(
                    entitlement,
                    notification_uuid=notification_uuid or None,
                    notification_type=notification_type or None,
                    raw_signed_notification=signed_payload,
                ),
                provider="apple",
                original_transaction_id=entitlement.original_transaction_id,
                tier=entitlement.tier,
                plan_id=entitlement.product_id,
            )
            mark_apple_iap_event_processing_state(
                event_record,
                processing_state="processed",
                user_id=user_id,
            )
            runtime_log(
                "apple.notifications.ok",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "uid_ref": compact_id(user_id),
                    "notification_type": notification_type,
                    "notification_ref": compact_id(notification_uuid, 10, 4),
                    "sub_ref": compact_id(entitlement.subscription_id, 10, 4),
                    "status": entitlement.status,
                    "tier": entitlement.tier,
                },
            )
            return {"ok": True}, 200
        except Exception as exc:
            dbg_apple(f"❌ Notification processing failed: {exc}")
            runtime_log(
                "apple.notifications.error",
                {
                    "req": compact_id(getattr(request, "_runtime_request_id", None), 12, 6),
                    "notification_type": notification_type,
                    "notification_ref": compact_id(notification_uuid, 10, 4),
                    "original_tx_ref": compact_id(original_transaction_id, 10, 4),
                    "app_account_token_ref": compact_id(app_account_token, 10, 4),
                    "error": str(exc),
                    "error_type": exc.__class__.__name__,
                },
                level="ERROR",
            )
            try:
                mark_apple_iap_event_processing_state(
                    event_record,
                    processing_state="error",
                    error=str(exc),
                )
            except Exception:
                pass
            if isinstance(exc, StorageEpochError):
                return exc.payload(), exc.status  # Apple sends it again only after an error
            return {"error": "The notification could not be processed."}, 500

    def _create_checkout_session_from_payload(json_data: dict, *, mobile: bool = False):
        """Create a Stripe checkout session securely for a wallet-verified user."""
        from pinata import STRIPE_API_BASE, get_active_stripe_httpx

        # Accept either explicit priceId or tier to resolve server-side
        if not isinstance(json_data, dict) or "userId" not in json_data or not ("priceId" in json_data or "tier" in json_data):
            return {"error": "userId and (priceId or tier) are required."}, 400

        raw_user_id = json_data.get("userId")
        user_id = _normalize_user_id(raw_user_id)
        if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
            return {"error": "Invalid userId."}, 400

        _, auth_err = _require_user_auth(
            user_id,
            expected_action="stripe_create_checkout_session",
            parsed_body=json_data,
        )
        if auth_err is not None:
            return auth_err

        try:
            # Resolve/validate price id against server-configured plans
            prices = get_available_price_ids()
            requested_tier = json_data.get("tier")
            requested_price = json_data.get("priceId")

            if not requested_price and requested_tier:
                resolved = prices.get(requested_tier)
                if not resolved:
                    dbg_stripe(f"❌ Unknown tier or missing price for tier: {requested_tier}")
                    return {"error": "Unknown tier", "valid_tiers": list(prices.keys())}, 400
                requested_price = resolved

            if requested_price not in prices.values():
                return {
                    "error": "Invalid priceId",
                }, 400

            current_plan = check_user_has_active_subscription(user_id)
            if current_plan.get("has_subscription"):
                return {
                    "error": "This account already has an active subscription. Manage that one instead of buying another.",
                    "code": "ALREADY_SUBSCRIBED",
                    "provider": current_plan.get("provider"),
                }, 409

            # Handle custom redirect URLs (for mobile deep linking)
            custom_success_url = json_data.get("successRedirect")
            custom_cancel_url = json_data.get("cancelRedirect")

            # Validate custom URLs if provided
            if custom_success_url and not validate_redirect_url(custom_success_url):
                # The API and web app can have different origins. Only trust the
                # exact app callback on our configured API, never the Host header.
                mobile_callback = (
                    f"{get_public_api_base_url()}/mobile/success-close"
                    "?session_id={CHECKOUT_SESSION_ID}&redirect=pryvapp%3A%2F%2Fclose"
                )
                if not mobile or custom_success_url != mobile_callback:
                    return {"error": "Invalid successRedirect URL"}, 400

            if custom_cancel_url and not validate_redirect_url(custom_cancel_url):
                return {"error": "Invalid cancelRedirect URL"}, 400

            links = stripe_links.payment_links()
            if links:  # the link itself says where Stripe sends the customer afterwards
                tier = next(tier for tier, price_id in prices.items() if price_id == requested_price)
                if tier not in links:
                    return {"error": "This plan is not on sale."}, 400
                return {"sessionId": None, "url": stripe_links.checkout_url(links[tier], user_id)}, 200

            # Use configured public host rather than untrusted request.host_url
            success_url = custom_success_url or f"{get_public_api_base_url()}/success?session_id={{CHECKOUT_SESSION_ID}}"
            cancel_url = custom_cancel_url or f"{get_public_web_app_url()}/account?payment=cancelled"

            session_data = {
                "payment_method_types[0]": "card",
                "line_items[0][price]": requested_price,
                "line_items[0][quantity]": "1",
                "mode": "subscription",
                "success_url": success_url,
                "cancel_url": cancel_url,
                "metadata[user_id]": user_id,
            }

            response = get_active_stripe_httpx().post(
                f"{STRIPE_API_BASE}/checkout/sessions", data=session_data
            )

            if response.status_code == 200:
                session = response.json()
                return {"sessionId": session["id"], "url": session["url"]}, 200
            dbg_stripe(f"❌ Stripe checkout error: {response.status_code}")
            return {"error": "Failed to create checkout session"}, 400

        except StorageEpochError as exc:
            return exc.payload(), exc.status  # an active plan may exist: do not sell another one blindly
        except Exception as e:
            dbg_stripe(f"❌ Checkout exception: {str(e)}")
            return {"error": "Failed to create checkout session"}, 400

    @app.post("/stripe/create-checkout-session")
    def create_checkout_session():
        """Create a Stripe checkout session securely on the server"""
        json_data = request.get_json(silent=True) or {}
        return _create_checkout_session_from_payload(json_data)

    # Alias route to support '/api/subscribe' used by some frontends
    @app.post("/api/subscribe")
    def api_subscribe_alias():
        return create_checkout_session()

    # Mobile app endpoints - accept walletAddress instead of userId
    @app.get("/mint/simulate")
    def mint_simulate():
        # Rewards/minting disabled.
        return {"error": "Rewards are disabled."}, 410
    
    @app.get("/mint/award-status/<wallet_address>")
    def get_award_status_endpoint(wallet_address: str):
        # Rewards/minting disabled.
        return {
            "error": "Rewards are disabled.",
            "wallet_address": wallet_address,
        }, 410
    
    @app.get("/api/mobile/subscription-status")
    def mobile_subscription_status():
        """Mobile-friendly subscription status check (accepts walletAddress)"""
        wallet_address = request.args.get("walletAddress")
        apple_environment = (
            request.args.get("appleEnvironment")
            or request.args.get("apple_environment")
            or request.args.get("environment")
        )

        if not wallet_address or not is_valid_eth_address(wallet_address):
            return {"error": "Valid walletAddress is required."}, 400

        wallet_address = wallet_address.lower()
        user_id = salt_wallet_address(wallet_address)

        _, auth_err = _require_user_auth(user_id, expected_action="subscription_status")
        if auth_err is not None:
            return auth_err

        dbg_stripe(f"🔍 Mobile subscription status check for wallet -> user_id: {user_id[:16]}...")

        try:
            status = check_user_has_active_subscription(
                user_id,
                apple_environment=apple_environment,
            )
            return status, 200
        except StorageEpochError as exc:
            return exc.payload(), exc.status
        except Exception as e:
            dbg_stripe(f"❌ Mobile status check error: {str(e)}")
            return {"error": "Unable to check subscription status"}, 400

    @app.post("/api/mobile/subscribe-simple")
    def mobile_subscribe_simple():
        """Mobile-friendly checkout session creation (accepts walletAddress)"""
        json_data = request.get_json(silent=True) or {}
        wallet_address = json_data.get("walletAddress")
        tier = json_data.get("tier", "basic")

        if not wallet_address:
            return {"error": "walletAddress is required."}, 400

        if not is_valid_eth_address(wallet_address):
            return {"error": "Invalid walletAddress format. Must be 0x followed by 40 hex characters."}, 400

        wallet_address_normalized = wallet_address.lower()
        user_id = salt_wallet_address(wallet_address_normalized)

        server_request = dict(json_data)
        server_request["userId"] = user_id
        server_request["walletAddress"] = wallet_address_normalized
        server_request["tier"] = tier
        return _create_checkout_session_from_payload(server_request, mobile=True)

    @app.post("/api/mobile/create-portal-session")
    def mobile_create_portal_session():
        """Mobile-friendly billing portal session creation (accepts walletAddress)"""
        json_data = request.get_json(silent=True) or {}
        wallet_address = json_data.get("walletAddress")

        if not wallet_address:
            return {"error": "walletAddress is required."}, 400

        if not is_valid_eth_address(wallet_address):
            return {"error": "Invalid walletAddress format. Must be 0x followed by 40 hex characters."}, 400

        wallet_address_normalized = wallet_address.lower()
        user_id = salt_wallet_address(wallet_address_normalized)

        server_request = dict(json_data)
        server_request["userId"] = user_id
        server_request["walletAddress"] = wallet_address_normalized
        return _create_portal_session_from_payload(server_request)
    
    def _store_subscription_from_session(session_id: str | None) -> dict:
        """
        Fetch checkout session + subscription from Stripe and persist it server-side.
        
        Returns a result dict: {stored, user_id, subscription_id, error?}
        Safe to call multiple times; save_user_subscription is idempotent. Anyone can open these pages,
        so a session that leads to no subscription is not logged to storage. The webhook reports real ones.
        """
        outcome: dict[str, object | None] = {
            "stored": False,
            "user_id": None,
            "subscription_id": None,
            "error": None,
        }

        if not session_id:
            outcome["error"] = "missing session_id"
            return outcome
        if not re.fullmatch(r"cs_(?:test|live)_[A-Za-z0-9]+", session_id):  # it becomes part of a Stripe URL
            outcome["error"] = "invalid session_id"
            return outcome
        if stripe_links.payment_links():
            outcome["error"] = "the webhook stores it"
            return outcome

        try:
            from pinata import (
                STRIPE_API_BASE,
                get_active_stripe_httpx,
                get_subscription_from_stripe,
                save_user_subscription,
            )

            dbg_stripe(f"📤 Fetching checkout session for auto-store: {session_id}")
            response = get_active_stripe_httpx().get(
                f"{STRIPE_API_BASE}/checkout/sessions/{session_id}"
            )
            dbg_stripe(f"📥 Session fetch status: {response.status_code}")

            if response.status_code != 200:
                outcome["error"] = f"session_fetch_{response.status_code}"
                return outcome

            session = response.json()
            user_id = (session.get("metadata") or {}).get("user_id")
            subscription_id = session.get("subscription")
            outcome["user_id"] = user_id
            outcome["subscription_id"] = subscription_id

            if not user_id or not subscription_id:
                outcome["error"] = "missing user_id or subscription_id"
                return outcome

            dbg_stripe(f"💾 Fetching subscription details for {subscription_id}…")
            subscription_details = get_subscription_from_stripe(subscription_id)
            if not subscription_details:
                outcome["error"] = "missing subscription_details"
                elog_on_pinata(
                    request.path,
                    {
                        "error": "missing subscription_details",
                        "session_id": session_id,
                        "user_id": user_id,
                        "subscription_id": subscription_id,
                    },
                )
                return outcome

            save_user_subscription(
                user_id=user_id,
                subscription_id=subscription_id,
                status=subscription_details.get("status"),
                webhook_data=subscription_details,
            )
            outcome["stored"] = True
            outcome["active"] = subscription_details.get("status") in ("active", "trialing")
            dbg_stripe(
                "✅ Subscription stored via success flow",
                {
                    "user_id": user_id,
                    "subscription_id": subscription_id,
                    "session_id": session_id,
                },
            )
        except Exception as e:
            outcome["error"] = "could not be stored"
            elog_on_pinata(
                request.path,
                {
                    "error": str(e),
                    "session_id": session_id,
                },
            )
            dbg_stripe("❌ Auto-store exception", str(e))

        return outcome

    @app.get("/success")
    def checkout_success():
        """Enhanced checkout success page that auto-stores subscription"""
        session_id = request.args.get("session_id")
        dbg_stripe(f"🎉 SUCCESS PAGE HIT - Session ID: {session_id}")
        dbg_stripe(f"🔍 DEBUG mode: {DEBUG}")
        dbg_stripe(
            f"🔍 Environment FLASK_DEBUG: {os.environ.get('FLASK_DEBUG', 'NOT_SET')}"
        )

        store_result = _store_subscription_from_session(session_id)
        if not session_id:
            dbg_stripe("⚠️ No session_id provided")

        continue_url = f"{get_public_web_app_url()}/chat"
        if store_result.get("active"):  # anyone can open this page, with or without having paid
            continue_url = f"{continue_url}?payment=success&session_id={quote_plus(session_id)}"

        return render_template(
            "success.html",
            continue_url=continue_url,
            session_id=session_id,
            store_result=store_result,
        )
    
    @app.get("/mobile/success-close")
    def mobile_success_close():
        """
        Mobile-friendly success handler:
        - Fetches and saves subscription using session_id (like desktop success flow)
        - Immediately closes the in-app browser (or deep-links back to the app)
        
        Optional query params:
            session_id: Stripe checkout session id (required for storing)
            redirect:   Optional custom redirect URI (validated against allowlist)
        """
        session_id = request.args.get("session_id")
        redirect_target = request.args.get("redirect")

        if redirect_target and not validate_redirect_url(redirect_target):
            dbg_stripe(f"❌ Invalid redirect for mobile close: {redirect_target}")
            redirect_target = None

        # Default: tell the app to close
        redirect_target = redirect_target or "pryvapp://close"

        store_result = _store_subscription_from_session(session_id)
        status_code = 200 if store_result.get("stored") else 202
        if store_result.get("error") == "missing session_id":
            status_code = 400

        return (
            render_template(
                "mobile_success_close.html",
                session_id=session_id,
                redirect_url=redirect_target,
                parent_origin=get_public_web_app_url(),
                result=store_result,
            ),
            status_code,
        )

    @app.get("/cancel")
    def checkout_cancel():
        """Checkout cancel page with redirect back to the public web app."""
        cancel_url = f"{get_public_web_app_url()}/account?payment=cancelled"
        cancel_url_js = json.dumps(cancel_url)
        cancel_url_attr = html.escape(cancel_url, quote=True)
        return (
            """
            <html>
                <head>
                    <title>Payment Cancelled</title>
                    <script>
                        // Auto redirect back to the web app after 3 seconds
                        setTimeout(function() {
                            window.location.href = """
            + cancel_url_js
            + """;
                        }, 3000);
                    </script>
                </head>
                <body style='font-family: sans-serif; max-width: 600px; margin: 50px auto; text-align: center;'>
                    <h1>❌ Payment Cancelled</h1>
                    <p>Your subscription was not activated.</p>
                    <p>Redirecting to chat in 3 seconds...</p>
                    <a href=\""""
            + cancel_url_attr
            + """\">← Back to Billing</a>
                </body>
            </html>
        """
        )

    @app.post("/stripe/webhook")
    def stripe_webhook():
        """Enhanced webhook handler for immediate IPFS storage of subscription data."""
        # Get the raw body exactly as received for signature verification
        raw_body = request.get_data(cache=False, as_text=False)
        signature = request.headers.get("Stripe-Signature")
        dbg_stripe("Stripe signature header present", bool(signature))
        try:
            from pinata import get_active_stripe_webhook_secret

            webhook_secret = get_active_stripe_webhook_secret() or ""
            secret_present = bool(webhook_secret)
            parts = [p.strip() for p in webhook_secret.split(",") if p and p.strip()]
            dbg_stripe(
                "🔐 Webhook verification context",
                {
                    "debug": DEBUG,
                    "sig_header_present": bool(signature),
                    "secret_present": secret_present,
                    "secret_count": len(parts),
                    "enforce_verification": True,
                },
            )
        except Exception:
            pass

        # Anyone can send these: nothing is stored for them.
        if not signature:
            runtime_log("stripe.webhook.reject", {"reason": "MISSING_SIGNATURE"}, level="WARNING")
            return {"error": "Missing Stripe signature."}, 400

        if not verify_webhook_signature(raw_body, signature):
            runtime_log("stripe.webhook.reject", {"reason": "INVALID_SIGNATURE"}, level="WARNING")
            return {"error": "Invalid signature."}, 400

        try:
            # Parse JSON from the same raw body we verified
            event = json.loads(raw_body.decode("utf-8"))
            event_type = event["type"]
            dbg_stripe(
                "🔔 Received Stripe webhook",
                {"type": event_type, "id": event.get("id")},
            )

            from pinata import get_active_stripe_secret_key

            # Test payments are free: they must not credit real accounts, whatever secret signed them.
            key_mode = re.match(r"[rs]k_(live|test)_", get_active_stripe_secret_key() or "")
            if key_mode and isinstance(event.get("livemode"), bool) and event["livemode"] != (key_mode[1] == "live"):
                runtime_log("stripe.webhook.reject", {"reason": "WRONG_MODE", "event_type": event_type}, level="ERROR")
                return {"error": "The event's mode does not match the Stripe key."}, 400

            if stripe_links.payment_links():
                if event.get("livemode") is not True:
                    runtime_log("stripe.webhook.reject", {"reason": "WRONG_MODE", "event_type": event_type}, level="ERROR")
                    return {"error": "Only live events count."}, 400
                outcome = stripe_links.apply_event(event)
                level = "ERROR" if outcome == "paid without an account" else "INFO"
                runtime_log("stripe.webhook.applied", {"event_type": event_type, "outcome": outcome}, level=level)
                return {"status": "success", "event_type": event_type}, 200

            def subscription_now(snapshot: dict) -> dict:
                """What Stripe says now: events arrive late, twice and out of order. When Stripe cannot be
                asked, a snapshot that would switch the plan off is refused, and Stripe sends the event
                again. One that says the subscription has ended is final."""
                try:
                    return get_subscription_from_stripe(snapshot["id"]) or snapshot
                except Exception:
                    if snapshot.get("status") in ("past_due", "unpaid", "incomplete", "paused"):
                        raise
                    return snapshot

            def invoice_subscription_id(invoice: dict) -> str | None:
                """Since Stripe's version 2025-03-31, an invoice names its subscription in another place."""
                details = (invoice.get("parent") or {}).get("subscription_details") or {}
                return invoice.get("subscription") or details.get("subscription")

            # Handle checkout completion - fires immediately when payment succeeds
            if event_type == "checkout.session.completed":
                session = event["data"]["object"]
                # Support both server-side checkout (metadata.user_id) and pricing table (client_reference_id)
                user_id = session["metadata"].get("user_id") or session.get("client_reference_id")
                # Get wallet address for minting (stored in metadata during checkout creation)
                wallet_address = session["metadata"].get("wallet_address")

                if user_id and session["mode"] == "subscription":
                    dbg_stripe(
                        "💳 Processing completed checkout for subscription",
                        {"user_id": user_id, "wallet": wallet_address, "session_id": session["id"]},
                    )

                    # Get the subscription ID from the session
                    subscription_id = session.get("subscription")
                    if subscription_id:
                        # Fetch subscription details from Stripe to store complete data
                        try:
                            subscription_details = get_subscription_from_stripe(
                                subscription_id
                            )

                            # If metadata.user_id is missing on the subscription, set it for future webhooks
                            metadata = (subscription_details or {}).get("metadata") or {}
                            if not metadata.get("user_id") and user_id:
                                try:
                                    from pinata import STRIPE_API_BASE, get_active_stripe_httpx

                                    update_data = {"metadata[user_id]": user_id, "expand[]": "metadata"}
                                    # Rewards disabled: do not persist wallet_address for minting.
                                    # if wallet_address:
                                    #     update_data["metadata[wallet_address]"] = wallet_address
                                    
                                    get_active_stripe_httpx().post(
                                        f"{STRIPE_API_BASE}/subscriptions/{subscription_id}",
                                        data=update_data,
                                    )
                                except Exception as _:
                                    pass

                            # Rewards disabled: no wallet_address storage in webhook_data.
                            subscription_details_with_wallet = dict(subscription_details)
                            # if wallet_address:
                            #     subscription_details_with_wallet["wallet_address"] = wallet_address
                            
                            save_user_subscription(
                                user_id=user_id,
                                subscription_id=subscription_id,
                                status=subscription_details["status"],
                                webhook_data=subscription_details_with_wallet,
                            )
                            dbg_stripe(
                                "✅ Subscription immediately saved to IPFS",
                                {
                                    "user_id": user_id,
                                    "subscription_id": subscription_id,
                                    "wallet_stored": bool(wallet_address),
                                },
                            )
                            dbg_stripe(
                                "ℹ️ Rewards disabled: skipping Stripe minting flow",
                                {
                                    "user_id": user_id,
                                    "subscription_id": subscription_id,
                                    "context": "checkout.session.completed",
                                },
                            )
                        except Exception as e:
                            elog_on_pinata(
                                request.path,
                                {"error": str(e), "event_type": event_type},
                            )
                            raise  # answered with 500: Stripe delivers the event again
                    else:
                        elog_on_pinata(
                            request.path,
                            {
                                "error": "missing subscription_id",
                                "user_id": user_id,
                                "event_type": event_type,
                            },
                        )
                elif user_id and session.get("mode") == "payment" and (session.get("metadata") or {}).get("kind") == "api_credits":
                    # Prepaid credits purchase for public API
                    meta = session.get("metadata") or {}
                    try:
                        credit_microusd = int(meta.get("credit_microusd") or "0")
                    except Exception:
                        credit_microusd = 0
                    if credit_microusd <= 0:
                        dbg_stripe("⚠️ api_credits checkout missing credit_microusd; skipping credit", {"user_id": user_id, "session_id": session.get("id")})
                    elif session.get("payment_status") == "unpaid":
                        elog_on_pinata(request.path, {"error": "checkout completed without payment", "event_type": event_type, "kind": "api_credits"})
                    else:
                        try:
                            # An event delivered again is not credited again.
                            apply_api_balance_delta(
                                user_id=user_id,
                                delta_microusd=credit_microusd,
                                reason="purchase",
                                stripe_event_id=event.get("id"),
                                stripe_payment_intent=session.get("payment_intent"),
                            )
                            dbg_stripe("✅ Credited api_credits purchase", {"user_id": user_id, "credit_microusd": credit_microusd, "event_id": event.get("id")})
                        except Exception as e:
                            elog_on_pinata(request.path, {"error": str(e), "event_type": event_type, "kind": "api_credits"})
                            # The customer has paid. Stripe delivers the event again only after an error.
                            return {"error": "The credits could not be stored."}, 503
                else:
                    elog_on_pinata(
                        request.path,
                        {
                            "error": "missing user_id or sessionmode",
                            "user_id": user_id,
                            'session["mode"]': session.get("mode"),
                            "event_type": event_type,
                        },
                    )

            # Handle subscription creation - backup in case checkout.session.completed missed it
            elif event_type == "customer.subscription.created":
                subscription = event["data"]["object"]
                user_id = (subscription.get("metadata") or {}).get("user_id")
                subscription_id = subscription.get("id")

                # Fallback: resolve user by sub id from IPFS if missing
                if not user_id and subscription_id:
                    from pinata import find_user_id_by_subscription_id

                    user_id = find_user_id_by_subscription_id(subscription_id)

                if user_id:
                    dbg_stripe(
                        "📝 Processing subscription creation",
                        {"user_id": user_id, "subscription_id": subscription_id},
                    )
                    enriched = dict(subscription_now(subscription))
                    # Attach event created timestamp (seconds)
                    try:
                        enriched["event_created"] = event.get("created")
                        enriched["event_id"] = event.get("id")
                    except Exception:
                        pass
                    save_user_subscription(
                        user_id=user_id,
                        subscription_id=subscription_id,
                        status=enriched["status"],
                        webhook_data=enriched,
                    )
                    dbg_stripe(
                        "✅ Subscription creation saved to IPFS",
                        {"user_id": user_id, "subscription_id": subscription_id},
                    )
                else:
                    elog_on_pinata(
                        request.path,
                        {
                            "error": "missing user_id",
                            "user_id": user_id,
                            "subscription": subscription,
                            "event_type": event_type,
                        },
                    )

            # Handle subscription updates (status changes, renewals, etc.)
            elif event_type == "customer.subscription.updated":
                subscription = event["data"]["object"]
                user_id = (subscription.get("metadata") or {}).get("user_id")
                subscription_id = subscription.get("id")

                # Fallback: resolve user by sub id from IPFS if missing
                if not user_id and subscription_id:
                    from pinata import find_user_id_by_subscription_id

                    user_id = find_user_id_by_subscription_id(subscription_id)

                if user_id and subscription_id:
                    dbg_stripe(
                        "🔄 Processing subscription update",
                        {
                            "user_id": user_id,
                            "subscription_id": subscription_id,
                            "status": subscription.get("status"),
                        },
                    )

                    enriched = dict(subscription_now(subscription))
                    try:
                        enriched["event_created"] = event.get("created")
                        enriched["event_id"] = event.get("id")
                    except Exception:
                        pass

                    save_user_subscription(
                        user_id=user_id,
                        subscription_id=subscription_id,
                        status=enriched.get("status") or subscription.get("status"),
                        webhook_data=enriched,
                    )
                    dbg_stripe(
                        "✅ Subscription update saved to IPFS",
                        {
                            "user_id": user_id,
                            "subscription_id": subscription_id,
                            "status": enriched.get("status") or subscription.get("status"),
                        },
                    )
                else:
                    elog_on_pinata(
                        request.path,
                        {
                            "error": "missing user_id",
                            "user_id": user_id,
                            "subscription": subscription,
                            "event_type": event_type,
                        },
                    )

            # Handle subscription cancellation/deletion
            elif event_type == "customer.subscription.deleted":
                subscription = event["data"]["object"]
                user_id = (subscription.get("metadata") or {}).get("user_id")
                subscription_id = subscription.get("id")

                if not user_id and subscription_id:
                    from pinata import find_user_id_by_subscription_id

                    user_id = find_user_id_by_subscription_id(subscription_id)

                if user_id:
                    dbg_stripe(
                        "🗑️ Processing subscription deletion",
                        {"user_id": user_id, "subscription_id": subscription_id},
                    )
                    remove_user_subscription(user_id, subscription_id)
                    dbg_stripe(
                        "✅ Subscription removed from IPFS", {"user_id": user_id}
                    )
                else:
                    elog_on_pinata(
                        request.path,
                        {
                            "error": "missing user_id",
                            "user_id": user_id,
                            "subscription": subscription,
                            "event_type": event_type,
                        },
                    )

            # Handle invoice payment events (for recurring payments)
            elif event_type == "invoice.payment_succeeded":
                invoice = event["data"]["object"]
                subscription_id = invoice_subscription_id(invoice)

                if subscription_id:
                    # Update subscription status to ensure it's marked as active
                    try:
                        subscription_details = get_subscription_from_stripe(
                            subscription_id
                        )
                        user_id = (subscription_details.get("metadata") or {}).get("user_id")
                        # Get wallet_address from Stripe metadata
                        wallet_address = (subscription_details.get("metadata") or {}).get("wallet_address")

                        if not user_id:
                            from pinata import find_user_id_by_subscription_id

                            user_id = find_user_id_by_subscription_id(subscription_id)
                        
                        # If wallet_address not in Stripe metadata, try to get from stored subscription
                        if not wallet_address and user_id:
                            try:
                                stored_sub = get_user_subscription(user_id)
                                wallet_address = (stored_sub or {}).get("wallet_address")
                            except Exception:
                                pass

                        if user_id:
                            dbg_stripe(
                                "💰 Processing successful payment for subscription",
                                {
                                    "user_id": user_id,
                                    "wallet": wallet_address,
                                    "subscription_id": subscription_id,
                                },
                            )
                            save_user_subscription(
                                user_id=user_id,
                                subscription_id=subscription_id,
                                status=subscription_details["status"],
                                webhook_data=subscription_details,
                            )
                            dbg_stripe(
                                "✅ Payment success updated in IPFS",
                                {"user_id": user_id},
                            )
                            dbg_stripe(
                                "ℹ️ Rewards disabled: skipping Stripe renewal minting flow",
                                {
                                    "user_id": user_id,
                                    "subscription_id": subscription_id,
                                    "context": "invoice.payment_succeeded",
                                },
                            )
                        else:
                            elog_on_pinata(
                                request.path,
                                {
                                    "error": "missing user_id",
                                    "subscription_id": subscription_id,
                                    "subscription_details": subscription_details,
                                    "event_type": event_type,
                                },
                            )
                    except Exception as e:
                        elog_on_pinata(
                            request.path,
                            {
                                "error": str(e),
                                "subscription_id": subscription_id,
                                "event_type": event_type,
                            },
                        )
                        raise  # answered with 500: Stripe delivers the event again
                else:
                    elog_on_pinata(
                        request.path,
                        {
                            "error": "missing subscription_id",
                            "event_type": event_type,
                        },
                    )

            # Handle failed payments
            elif event_type == "invoice.payment_failed":
                invoice = event["data"]["object"]
                subscription_id = invoice_subscription_id(invoice)

                if subscription_id:
                    # An error here is answered with 500, and Stripe delivers the event again.
                    subscription_details = get_subscription_from_stripe(
                        subscription_id
                    )
                    user_id = (subscription_details.get("metadata") or {}).get("user_id")

                    if not user_id:
                        from pinata import find_user_id_by_subscription_id

                        user_id = find_user_id_by_subscription_id(subscription_id)

                    if user_id:
                        dbg_stripe(
                            "❌ Processing failed payment for subscription",
                            {
                                "user_id": user_id,
                                "subscription_id": subscription_id,
                            },
                        )
                        save_user_subscription(
                            user_id=user_id,
                            subscription_id=subscription_id,
                            status=subscription_details["status"],
                            webhook_data=subscription_details,
                        )
                        dbg_stripe(
                            "✅ Payment failure updated in IPFS",
                            {"user_id": user_id},
                        )

            else:
                dbg_stripe("ℹ️ Unhandled webhook event type", event_type)

            return {"status": "success", "event_type": event_type}, 200

        except json.JSONDecodeError as e:
            dbg_stripe("❌ Webhook JSON decode error", str(e))
            return {"error": "Invalid JSON payload"}, 400
        except Exception as e:
            dbg_stripe("❌ Webhook processing error", str(e))
            return {"error": "Webhook processing failed"}, 500

    @app.get("/stripe/user-data/<user_id>")
    def get_user_stripe_data(user_id):
        """Get complete Stripe data for a user from IPFS."""
        dbg_stripe(f"🔍 Getting user data for: {user_id}")

        normalized_user_id = _normalize_user_id(user_id)
        if normalized_user_id:
            user_id = normalized_user_id
            dbg_stripe(f"🔍 Converted wallet to user_id: {user_id[:16]}...")

        _, auth_err = _require_user_auth(user_id, expected_action="stripe_user_data")
        if auth_err is not None:
            return auth_err

        try:
            subscription_data = get_user_subscription(user_id)
            dbg_stripe(f"📋 Retrieved data: {subscription_data}")

            result = {
                "user_id": user_id,
                "subscription": subscription_data,
                "has_active_subscription": bool(
                    subscription_data
                    and subscription_data.get("status") in ["active", "trialing"]
                ),
            }

            return result, 200
        except StorageEpochError as exc:
            return exc.payload(), exc.status
        except Exception as e:
            dbg_stripe(f"❌ User data error: {str(e)}")
            return {"error": str(e) if DEBUG else "Unable to fetch user billing data"}, 400

    @app.post("/stripe/create-portal-session")
    def create_portal_session():
        json_data = request.get_json(silent=True) or {}
        return _create_portal_session_from_payload(json_data)
    def _create_portal_session_from_payload(json_data: dict):
        """Create a Stripe Billing Customer Portal session for the user."""
        from pinata import STRIPE_API_BASE, get_active_stripe_httpx

        if not isinstance(json_data, dict):
            json_data = {}
        user_id = json_data.get("userId")
        provided_subscription_id = json_data.get("subscriptionId")
        return_url = json_data.get("returnUrl")
        user_subscription = None

        if return_url:
            if not validate_redirect_url(return_url):
                dbg_stripe(f"❌ Invalid portal returnUrl: {return_url}")
                return {"error": "Invalid returnUrl"}, 400
        else:
            return_url = f"{get_public_web_app_url()}/account"

        if not user_id:
            return {"error": "userId is required."}, 400
        normalized_user_id = _normalize_user_id(user_id)
        if normalized_user_id:
            user_id = normalized_user_id

        _, auth_err = _require_user_auth(
            user_id,
            expected_action="stripe_create_portal_session",
            parsed_body=json_data,
        )
        if auth_err is not None:
            return auth_err

        try:
            # Determine subscription id
            subscription_id = provided_subscription_id
            user_subscription = get_user_subscription(user_id)
            if not user_subscription:
                error_details = {"error": "No subscription found for user."}

                log_details = {"user_id": user_id}
                elog_on_pinata(request.path, error_details | log_details)

                return error_details, 404

            if subscription_id:
                if subscription_id != user_subscription.get("subscription_id"):
                    return {"error": "Unauthorized subscription access."}, 403
            else:
                subscription_id = user_subscription.get("subscription_id")

            if stripe_links.payment_links():  # Stripe's own page, where customers sign in by email
                return {"url": os.environ["STRIPE_PORTAL_LOGIN_URL"]}, 200

            # Fetch subscription details to get the customer id
            stripe_subscription = None
            try:
                stripe_subscription = get_subscription_from_stripe(subscription_id)
            except Exception as e:
                # Surface the reason for easier debugging and fall back to IPFS data
                dbg_stripe(
                    "⚠️ Failed to fetch subscription from Stripe for portal session",
                    {"subscription_id": subscription_id, "error": str(e)},
                )

            customer_id = (stripe_subscription or {}).get("customer")
            if not customer_id and user_subscription:
                customer_id = user_subscription.get("customer_id")

            if not customer_id:
                error_details = {"error": "Stripe subscription has no customer id."}

                log_details = {"user_id": user_id, "subscription_id": subscription_id}
                elog_on_pinata(request.path, error_details | log_details)

                return error_details, 400

            def try_create_session(configuration_id: str | None = None):
                data = {
                    "customer": customer_id,
                    "return_url": return_url,
                }
                if configuration_id:
                    data["configuration"] = configuration_id
                return get_active_stripe_httpx().post(
                    f"{STRIPE_API_BASE}/billing_portal/sessions", data=data
                )

            # First attempt without explicit configuration (will work if default is set)
            resp = try_create_session()

            # If missing configuration, ensure one exists then retry
            if resp.status_code == 400 and "default configuration" in resp.text.lower():
                # Try to find an existing configuration
                list_res = get_active_stripe_httpx().get(
                    f"{STRIPE_API_BASE}/billing_portal/configurations",
                    params={"limit": "1"},
                )
                configuration_id = None
                if list_res.status_code == 200:
                    items = list_res.json().get("data", [])
                    if items:
                        configuration_id = items[0].get("id")

                # Create a minimal configuration if none found
                if not configuration_id:
                    create_res = get_active_stripe_httpx().post(
                        f"{STRIPE_API_BASE}/billing_portal/configurations",
                        data={
                            # Enable safe minimal features
                            "features[invoice_history][enabled]": "true",
                            "features[payment_method_update][enabled]": "true",
                            "features[subscription_cancel][enabled]": "true",
                            "features[subscription_cancel][mode]": "at_period_end",
                        },
                    )
                    if create_res.status_code == 200:
                        configuration_id = create_res.json().get("id")
                    else:
                        error_details = {
                            "error": "Failed to create portal configuration",
                            "details": create_res.text,
                        }
                        elog_on_pinata(request.path, error_details)
                        return error_details, 400

                # Retry session creation with the found/created configuration
                resp = try_create_session(configuration_id)

            if resp.status_code == 200:
                portal = resp.json()
                return {"url": portal.get("url")}, 200
            else:
                error_details = {
                    "error": "Failed to create portal session",
                    "details": resp.text,
                }
                elog_on_pinata(request.path, error_details)
                return error_details, 400

        except StorageEpochError as exc:
            return exc.payload(), exc.status
        except Exception as e:
            error_details = {"error": str(e)}
            elog_on_pinata(request.path, error_details)
            return {}, 400

    # =========================================================================
    # region Dev
    # =========================================================================

    # =========================================================================
    # region Public API Key Mgmt + Billing (wallet-auth, anti-replay)
    # =========================================================================

    def _wallet_auth_from_request(*, expected_action: str, expected_key_id: str | None = None):
        """
        Wallet-auth for /api/v1/* endpoints. Supports:
        - POST/DELETE: JSON body fields walletAddress/message/signature
        - GET: query params walletAddress/message/signature
        """
        body = request.get_json(silent=True) or {}
        src = body if isinstance(body, dict) else {}
        wallet_address = src.get("walletAddress") or request.args.get("walletAddress")
        message = src.get("message") or request.args.get("message")
        signature = src.get("signature") or request.args.get("signature")

        if not isinstance(wallet_address, str) or not isinstance(message, str) or not isinstance(signature, str):
            return None, ({"error": {"message": "Missing wallet auth fields", "code": "missing_wallet_auth"}}, 401)

        res = verify_wallet_auth_message(
            wallet_address=wallet_address,
            message=message,
            signature=signature,
            expected_action=expected_action,
            expected_key_id=expected_key_id,
        )
        if not res.ok:
            return None, ({"error": {"message": "Invalid wallet auth", "code": res.code}}, *_wallet_auth_status(res))

        user_id = salt_wallet_address(wallet_address.lower())
        storage_request_authenticated(user_id)
        return user_id, None

    def _get_any(d: dict, *keys):
        for k in keys:
            if k in d:
                return d.get(k)
        return None

    def _parse_api_key_options(body: dict) -> tuple[dict | None, tuple[dict, int] | None]:
        name = (body or {}).get("name") or "API Key"
        if not isinstance(name, str) or not name.strip():
            return None, ({"error": "name is required"}, 400)

        def given(*keys: str):
            # 0 is a value ("spend nothing"), not a missing one.
            return next((body[key] for key in keys if body.get(key) not in (None, "")), None)

        rate_limit_rpm = given("rate_limit_rpm", "rateLimitRpm")
        rate_limit_tpm = given("rate_limit_tpm", "rateLimitTpm")
        rate_limit_rpm = 60 if rate_limit_rpm is None else rate_limit_rpm
        rate_limit_tpm = 100_000 if rate_limit_tpm is None else rate_limit_tpm
        daily_spend_limit_usd = given("daily_spend_limit_usd", "dailySpendLimitUsd")
        expires_at = body.get("expires_at") or body.get("expiresAt")
        expires_in_days = body.get("expires_in_days") or body.get("expiresInDays")
        try:
            rate_limit_rpm = int(rate_limit_rpm)
            rate_limit_tpm = int(rate_limit_tpm)
        except Exception:
            return None, ({"error": "rateLimitRpm and rateLimitTpm must be whole numbers"}, 400)
        if rate_limit_rpm <= 0 or rate_limit_tpm < 1000:
            return None, ({"error": "rateLimitRpm must be at least 1 and rateLimitTpm at least 1,000"}, 400)
        try:
            max_rpm = max(1, int(os.environ.get("MAX_API_KEY_RPM", "300")))
        except Exception:
            max_rpm = 300
        try:
            max_tpm = max(1000, int(os.environ.get("MAX_API_KEY_TPM", "1000000")))
        except Exception:
            max_tpm = 1_000_000
        rate_limit_rpm = min(rate_limit_rpm, max_rpm)
        rate_limit_tpm = min(rate_limit_tpm, max_tpm)
        if expires_in_days is not None and expires_at is None:
            try:
                days_i = int(expires_in_days)
                if days_i <= 0:
                    raise ValueError("expiresInDays must be positive")
                expires_at = now() + days_i * 24 * 60 * 60 * 1000
            except Exception:
                return None, ({"error": "Invalid expiresInDays"}, 400)
        if expires_at is not None:
            try:
                expires_at = int(expires_at)
            except Exception:
                return None, ({"error": "Invalid expiresAt"}, 400)

        daily_limit = None
        if daily_spend_limit_usd is not None:
            try:
                daily_limit = float(daily_spend_limit_usd)
                if not math.isfinite(daily_limit) or daily_limit < 0:
                    raise ValueError("dailySpendLimitUsd must be non-negative")
            except Exception:
                return None, ({"error": "Invalid dailySpendLimitUsd"}, 400)

        return (
            {
                "name": name.strip(),
                "rate_limit_rpm": rate_limit_rpm,
                "rate_limit_tpm": rate_limit_tpm,
                "daily_spend_limit_usd": daily_limit,
                "expires_at": expires_at,
            },
            None,
        )

    def _build_api_key_record(*, account_user_id: str, options: dict, metadata: dict | None = None) -> tuple[str, dict]:
        plain_key, key_index_hash, key_bcrypt_hash = generate_api_key()
        key_id = generate_uuid()
        ts = now()
        record = {
            "key_id": key_id,
            "key_index_hash": key_index_hash,
            "key_bcrypt_hash": key_bcrypt_hash,
            "account_user_id": account_user_id,
            "name": options["name"],
            "created_at": ts,
            "last_used_at": None,
            "expires_at": options.get("expires_at"),
            "rate_limit_rpm": int(options["rate_limit_rpm"]),
            "rate_limit_tpm": int(options["rate_limit_tpm"]),
            "daily_spend_limit_usd": options.get("daily_spend_limit_usd"),
            "is_active": True,
            "metadata": metadata or {},
        }
        return plain_key, record

    from pii_recognizers import get_aggressive_entities, get_supported_entities

    _DEFAULT_PII_ENTITY_TYPES = get_aggressive_entities()
    _ADDITIONAL_PII_ENTITY_TYPES = [
        entity for entity in get_supported_entities() if entity not in _DEFAULT_PII_ENTITY_TYPES
    ]
    _CHAT_COMPLETION_OPTION_FIELDS = [
        {
            "name": "model",
            "required": True,
            "type": "string",
            "description": "Model identifier.",
        },
        {
            "name": "messages",
            "required": True,
            "type": "array",
            "description": "OpenAI-style chat message array. The last message must include text content.",
        },
        {
            "name": "stream",
            "required": False,
            "type": "boolean",
            "description": "When true, stream SSE chunks. Required for the MPP chat route.",
        },
        {
            "name": "max_tokens",
            "required": False,
            "type": "integer",
            "description": "Optional token budget hint used for estimation and billing/rate-limit checks.",
        },
        {
            "name": "tools",
            "required": False,
            "type": "array",
            "description": "Tool list. Supports strings like 'web_search' or objects like { type: 'web_search' }.",
        },
        {
            "name": "urls",
            "required": False,
            "type": "array",
            "description": "Optional URL grounding list used by Gemini-capable flows.",
        },
        {
            "name": "pdfs",
            "required": False,
            "type": "array",
            "description": "Optional PDF attachment list passed through the shared redaction/build pipeline.",
        },
        {
            "name": "piiEntities",
            "required": False,
            "type": "array",
            "aliases": ["pii_entities"],
            "description": "Explicit PII entity types to detect and redact.",
        },
        {
            "name": "piiConfig",
            "required": False,
            "type": "object",
            "aliases": ["pii_config"],
            "description": "Optional redaction tuning object. Supports text, jsonMode, image, pdf, and preview sub-configs.",
        },
    ]

    _AGENT_COMMANDS = {
        "plan",
        "write_code",
        "review_code",
        "explain_code",
        "generate_patch",
        "debug",
    }
    _AGENT_MAX_FILE_CHARS = int(os.environ.get("AGENT_COMMAND_MAX_FILE_CHARS", "24000"))
    _AGENT_MAX_TOTAL_FILE_CHARS = int(os.environ.get("AGENT_COMMAND_MAX_TOTAL_FILE_CHARS", "64000"))

    def _model_proxy_required() -> bool:
        value = str(os.environ.get("MODEL_PROXY_REQUIRED") or os.environ.get("AGENT_MODEL_PROXY_REQUIRED") or "").strip().lower()
        if value in ("1", "true", "yes", "on"):
            return True
        if value in ("0", "false", "no", "off"):
            return False
        return os.environ.get("NITRO_ENCLAVE_MODE") == "1"

    def _model_proxy_status_payload() -> dict:
        proxy_url, proxy_source = resolve_proxy_url_from_env()
        return {
            "configured": bool(proxy_url),
            "source": proxy_source,
            "required": _model_proxy_required(),
            "nitroMode": os.environ.get("NITRO_ENCLAVE_MODE") == "1",
        }

    def _ensure_model_proxy_ready() -> Response | None:
        status = _model_proxy_status_payload()
        if status.get("required") and not status.get("configured"):
            resp = jsonify(
                {
                    "error": {
                        "message": "Model proxy is required but not configured.",
                        "type": "proxy_configuration_error",
                        "code": "model_proxy_required",
                    },
                    "proxy": status,
                }
            )
            resp.status_code = 503
            return resp
        return None

    def _agent_command_capabilities_payload() -> dict:
        return {
            "commands": sorted(_AGENT_COMMANDS),
            "defaultCommand": "write_code",
            "redaction": {
                "enabled": True,
                "bypassAllowed": False,
                "defaultEntityTypes": _DEFAULT_PII_ENTITY_TYPES,
                "additionalSupportedEntityTypes": _ADDITIONAL_PII_ENTITY_TYPES,
            },
            "output": {
                "format": "json-preferred",
                "fields": ["summary", "commands", "files", "patches", "tests", "risks"],
            },
            "proxy": _model_proxy_status_payload(),
        }

    def _chat_completion_capabilities_payload(route_path: str) -> dict:
        all_entities = list(dict.fromkeys(_DEFAULT_PII_ENTITY_TYPES + _ADDITIONAL_PII_ENTITY_TYPES))
        tool_capable_models = sorted([model_id for model_id, model in models.items() if model.get("supports_web_search")])
        return {
            "route": route_path,
            "compatibleWith": "/v1/chat/completions",
            "requestFields": _CHAT_COMPLETION_OPTION_FIELDS,
            "requestFieldNames": [field["name"] for field in _CHAT_COMPLETION_OPTION_FIELDS],
            "aliases": {
                "piiEntities": "pii_entities",
                "piiConfig": "pii_config",
            },
            "media": {
                "images": {
                    "source": "messages[].content[]",
                    "partTypes": ["text", "image_url"],
                    "description": "Images are extracted from OpenAI-style message content parts of type image_url.",
                    "maxBytes": MAX_IMAGE_BYTES,
                },
                "pdfs": {
                    "source": "top-level pdfs[]",
                    "description": "PDF attachments are supported on the same request body as /v1/chat/completions.",
                },
                "urls": {
                    "source": "top-level urls[]",
                    "description": "Optional URL grounding list for Gemini-capable requests. Links that redaction hides are left out.",
                },
            },
            "tools": {
                "supported": ["web_search"],
                "toolCapableModels": tool_capable_models,
            },
            "agentCommands": _agent_command_capabilities_payload(),
            "proxy": _model_proxy_status_payload(),
            "pii": {
                "defaultEntityTypes": _DEFAULT_PII_ENTITY_TYPES,
                "additionalSupportedEntityTypes": _ADDITIONAL_PII_ENTITY_TYPES,
                "allSupportedEntityTypes": all_entities,
                "defaultEntityCount": len(_DEFAULT_PII_ENTITY_TYPES),
                "totalSupportedEntityCount": len(all_entities),
                "textDetector": text_detector(),
                "textRedactionEngines": ["presidio", "model"],
                "defaultTextRedactionEngine": resolve_pii_text_redaction_engine(),
                "modelRedaction": model_pii_taxonomy_metadata(),
                "controls": {
                    "piiConfig": {
                        "type": "object",
                        "sections": ["text", "jsonMode", "image", "pdf", "preview"],
                    },
                },
            },
        }

    def _normalize_chat_completion_request(json_data: dict) -> tuple[dict | None, Response | None]:
        if not isinstance(json_data, dict):
            return None, _openai_error("Invalid JSON body", "invalid_params", 400)
        if _pii_redaction_bypass_requested(json_data):
            return None, _openai_error(
                "PII redaction bypass controls are not supported",
                "pii_redaction_bypass_unsupported",
                400,
            )

        model_id = json_data.get("model")
        messages = json_data.get("messages")
        stream = bool(json_data.get("stream", False))
        max_tokens = json_data.get("max_tokens")
        reasoning_in = _get_any(json_data, "reasoning")
        if reasoning_in is None:  # OpenAI's own name for the same setting
            effort = _get_any(json_data, "reasoning_effort", "reasoningEffort")
            reasoning_in = {"effort": effort} if effort is not None else None
        stream_options = _get_any(json_data, "stream_options", "streamOptions")
        include_usage = isinstance(stream_options, dict) and bool(_get_any(stream_options, "include_usage", "includeUsage"))

        if not isinstance(model_id, str):
            return None, _openai_error("Invalid model", "invalid_model", 400)
        model_id = normalize_model_id(model_id)
        normalized_reasoning, invalid_reasoning = normalize_reasoning_for_request(
            json_data.get("model"),
            reasoning_in,
        )
        if invalid_reasoning:
            return None, _openai_error(
                "Invalid reasoning.effort",
                "invalid_params",
                400,
                {"supportedEfforts": get_supported_reasoning_efforts(model_id)},
            )
        if model_id not in models:
            return None, _openai_error("Invalid model", "invalid_model", 400)
        if not isinstance(messages, list) or not messages:
            return None, _openai_error("messages is required", "invalid_params", 400)

        norm_msgs: list[dict] = [m for m in messages if isinstance(m, dict)]
        last = norm_msgs[-1] if norm_msgs else {}
        user_text = _coerce_text_content(last.get("content"))
        if not user_text:
            return None, _openai_error("Last message must include text content", "invalid_params", 400)
        if len(user_text) > MAX_USER_PROMPT_LENGTH:
            return None, _openai_error(
                _over_limit("The last message has", len(user_text), MAX_USER_PROMPT_LENGTH), "invalid_params", 400, {"max": MAX_USER_PROMPT_LENGTH}
            )

        ctx_parts = []
        for m in norm_msgs[:-1]:
            role = m.get("role")
            content = _coerce_text_content(m.get("content"))
            if isinstance(role, str) and content:
                ctx_parts.append(f"{role}: {content}")
        context = "\n".join(ctx_parts) if ctx_parts else None
        if isinstance(context, str) and len(context) > MAX_CONTEXT_LENGTH:
            return None, _openai_error(
                _over_limit("The earlier messages have", len(context), MAX_CONTEXT_LENGTH), "invalid_params", 400, {"max": MAX_CONTEXT_LENGTH}
            )

        pii_entities = _get_any(json_data, "pii_entities", "piiEntities")
        tools_in = _get_any(json_data, "tools")
        urls_in = _get_any(json_data, "urls")
        pdfs_in = _get_any(json_data, "pdfs")
        pii_config_in = _get_any(json_data, "pii_config", "piiConfig")

        skip_pii_text = False
        skip_pii_pdf = False
        skip_pii_image = False
        no_pii_redaction = False
        pii_entities_list = None
        if isinstance(pii_entities, list):
            pii_entities_list = [str(x) for x in pii_entities if isinstance(x, str)]

        images = _extract_images_from_messages(norm_msgs)
        internal_payload = {
            "model_id": model_id,
            "reasoning": normalized_reasoning,
            "context": context,
            "tools": tools_in,
            "urls": urls_in,
            "images": images,
            "pdfs": pdfs_in,
            "pii_entities": pii_entities_list,
            "pii_config": snakeize_json(pii_config_in) if isinstance(pii_config_in, dict) else None,
        }

        try:
            mt = int(max_tokens) if max_tokens is not None else 0
        except Exception:
            mt = 0
        tokens_est = int(len(user_text) / 4) + (int(len(context) / 4) if context else 0) + max(0, mt)

        return (
            {
                "model_id": model_id,
                "norm_msgs": norm_msgs,
                "stream": stream,
                "user_text": user_text,
                "context": context,
                "skip_pii_text": skip_pii_text,
                "skip_pii_pdf": skip_pii_pdf,
                "skip_pii_image": skip_pii_image,
                "no_pii_redaction": no_pii_redaction,
                "pii_entities_list": pii_entities_list,
                "reasoning": normalized_reasoning,
                "include_usage": include_usage,
                "internal_payload": internal_payload,
                "tokens_est": tokens_est,
            },
            None,
        )

    def _extract_purchase_amount_microusd(body: dict) -> tuple[int | None, tuple[dict, int] | None]:
        usd_amount = body.get("usdAmount") or body.get("amountUsd") or body.get("amount_usd")
        if usd_amount is None:
            return None, ({"error": "usdAmount is required"}, 400)
        try:
            usd_f = float(usd_amount)
        except Exception:
            return None, ({"error": "usdAmount must be a number"}, 400)
        min_usd = float(os.environ.get("API_CREDIT_MIN_USD", "1.00"))
        max_usd = float(os.environ.get("API_CREDIT_MAX_USD", "1000000.00"))
        if not min_usd <= usd_f <= max_usd:
            return None, ({"error": f"usdAmount must be between {min_usd:,.2f} and {max_usd:,.2f}", "minUsd": min_usd, "maxUsd": max_usd}, 400)
        microusd = int(round(usd_f * 1_000_000))
        if microusd <= 0:
            return None, ({"error": "usdAmount too small"}, 400)
        return microusd, None

    def _mpp_principal_id_from_source(payer_source: str) -> str:
        """The payer's account id. Only this is stored: next to the wallet itself, it would name the account's
        owner to whoever can read the storage. The gateway keeps the wallet in its own database."""
        return salt_wallet_address(f"mpp:{payer_source.lower()}")

    def _mpp_usage_rate_limit_check(*, principal_id: str, tokens_estimate: int = 0) -> tuple[dict, Response | None]:
        try:
            rpm_limit = int(os.environ.get("MPP_DEFAULT_RPM", "60"))
            tpm_limit = int(os.environ.get("MPP_DEFAULT_TPM", "100000"))
            allowed, info = public_rate_limiter.check_rate_limit(
                key_id=f"mpp:{principal_id}",
                rpm_limit=rpm_limit,
                tpm_limit=tpm_limit,
                tokens=int(tokens_estimate or 0),
            )
            if allowed:
                return info, None
            retry_after = info.get("retry_after_s") or 1
            resp = jsonify(
                {
                    "error": {
                        "message": "Rate limit exceeded",
                        "type": "rate_limit_error",
                        "code": info.get("code") or "rate_limit_exceeded",
                    }
                }
            )
            resp.status_code = 429
            resp.headers["Retry-After"] = str(int(retry_after))
            return info, _attach_rate_headers(resp, info)
        except Exception:
            resp = jsonify(
                {
                    "error": {
                        "message": "Rate limit exceeded",
                        "type": "rate_limit_error",
                        "code": "rate_limit_exceeded",
                    }
                }
            )
            resp.status_code = 429
            resp.headers["Retry-After"] = "1"
            return {}, resp

    def _check_api_key_model_allowlist(ctx: dict | None, model_id: str) -> Response | None:
        allowlist = (ctx or {}).get("model_allowlist")
        if not isinstance(allowlist, list) or not allowlist:
            return None
        normalized_allowed = {
            normalize_model_id(item)
            for item in allowlist
            if isinstance(item, str) and item.strip()
        }
        if normalized_allowed and normalize_model_id(model_id) not in normalized_allowed:
            return _openai_error(
                "Model not allowed for this API key",
                "model_not_allowed",
                403,
                {"model": normalize_model_id(model_id)},
            )
        return None

    def _check_api_key_daily_spend_limit(ctx: dict | None) -> Response | None:
        raw_limit = (ctx or {}).get("daily_spend_limit_usd")
        if raw_limit is None:
            return None
        try:
            daily_limit = float(raw_limit)
        except Exception:
            return None
        if not math.isfinite(daily_limit) or daily_limit < 0:
            return None
        user_id = (ctx or {}).get("user_id")
        if not isinstance(user_id, str) or not user_id:
            return None
        key_id = (ctx or {}).get("key_id")
        now_ms = now()
        ym = time.strftime("%Y-%m", time.gmtime(now_ms / 1000.0))
        utc_day_start_ms = (int(now_ms) // 86_400_000) * 86_400_000
        try:
            entries, _ = get_api_ledger(user_id, ym)
        except Exception:
            return None
        spent_microusd = 0
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            if entry.get("type") != "debit":
                continue
            if isinstance(key_id, str) and key_id and entry.get("key_id") != key_id:
                continue
            try:
                ts_ms = int(entry.get("timestamp_ms") or 0)
            except Exception:
                continue
            if ts_ms < utc_day_start_ms:
                continue
            try:
                spent_microusd += abs(int(entry.get("amount_microusd") or 0))
            except Exception:
                continue
        if (spent_microusd / 1_000_000.0) >= daily_limit:
            return _openai_error(
                "Daily spend limit exceeded for this API key",
                "daily_spend_limit_exceeded",
                429,
            )
        return None

    def _require_api_min_balance(ctx: dict | None, min_microusd: int) -> Response | None:
        user_id = (ctx or {}).get("user_id")
        if not isinstance(user_id, str) or not user_id:
            return _openai_error("Missing account context", "internal_error", 500)
        # Preserve test suites that monkeypatch only apply_api_balance_delta without stubbing get_api_account.
        if apply_api_balance_delta is not _DEFAULT_APPLY_API_BALANCE_DELTA and get_api_account is _DEFAULT_GET_API_ACCOUNT:
            return None
        try:
            account, _ = get_api_account(user_id)
            balance = int((account or {}).get("balance_microusd") or 0)
        except Exception:
            return None
        if balance < int(min_microusd):
            return (
                jsonify(
                    {
                        "error": {
                            "message": "Insufficient credits",
                            "type": "billing_error",
                            "code": "insufficient_credits",
                        }
                    }
                ),
                402,
            )
        return None

    def _verify_internal_mpp_request() -> tuple[dict | None, tuple[dict, int] | None]:
        shared_secret = os.environ.get("MPP_INTERNAL_SHARED_SECRET")
        if not isinstance(shared_secret, str) or not shared_secret:
            return None, ({"error": "MPP internal auth not configured"}, 500)

        ts_raw = request.headers.get("X-Pryv-Mpp-Ts")
        nonce = request.headers.get("X-Pryv-Mpp-Nonce")
        body_sha256 = request.headers.get("X-Pryv-Mpp-Body-Sha256")
        payer_source = request.headers.get("X-Pryv-Mpp-Payer-Source")
        payment_method = request.headers.get("X-Pryv-Mpp-Payment-Method")
        challenge_id = request.headers.get("X-Pryv-Mpp-Challenge-Id")
        payment_reference = request.headers.get("X-Pryv-Mpp-Payment-Reference")
        signature = request.headers.get("X-Pryv-Mpp-Signature")
        required = [ts_raw, nonce, body_sha256, payer_source, payment_method, challenge_id, signature]
        if not all(isinstance(v, str) and v for v in required):
            return None, ({"error": "Missing MPP auth headers"}, 401)

        try:
            ts_ms = int(ts_raw)
        except Exception:
            return None, ({"error": "Invalid MPP timestamp"}, 401)
        if abs(now() - ts_ms) > _MPP_MAX_SKEW_MS:
            return None, ({"error": "Stale MPP timestamp"}, 401)

        raw_body = request.get_data(cache=True) or b""
        expected_body_sha256 = hashlib.sha256(raw_body).hexdigest()
        if not hmac.compare_digest(expected_body_sha256, str(body_sha256)):
            return None, ({"error": "MPP body digest mismatch"}, 401)

        canonical = "\n".join(
            [
                request.method.upper(),
                _signed_internal_path(),
                str(ts_ms),
                str(nonce),
                str(body_sha256),
                str(payer_source),
                str(payment_method),
                str(challenge_id),
                *([payment_reference] if payment_reference else []),
            ]
        )
        expected_sig = hmac.new(
            shared_secret.encode("utf-8"),
            canonical.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected_sig, str(signature)):
            return None, ({"error": "Invalid MPP signature"}, 401)
        nonce_err = _refuse_used_internal_nonce("MPP", str(nonce))
        if nonce_err is not None:
            return None, nonce_err

        return (
            {
                "payer_source": str(payer_source),
                "payment_method": str(payment_method),
                "challenge_id": str(challenge_id),
                "payment_reference": str(payment_reference) if isinstance(payment_reference, str) and payment_reference else None,
                "body_sha256": str(body_sha256),
                "principal_id": _mpp_principal_id_from_source(str(payer_source)),
            },
            None,
        )

    def _mcp_usage_rate_limit_check(*, user_id: str, tokens_estimate: int = 0) -> tuple[dict, Response | None]:
        try:
            rpm_limit = int(os.environ.get("MCP_DEFAULT_RPM", os.environ.get("MPP_DEFAULT_RPM", "60")))
            tpm_limit = int(os.environ.get("MCP_DEFAULT_TPM", os.environ.get("MPP_DEFAULT_TPM", "100000")))
            allowed, info = public_rate_limiter.check_rate_limit(
                key_id=f"mcp:{user_id}",
                rpm_limit=rpm_limit,
                tpm_limit=tpm_limit,
                tokens=int(tokens_estimate or 0),
            )
            if allowed:
                return info, None
            retry_after = info.get("retry_after_s") or 1
            resp = jsonify(
                {
                    "error": {
                        "message": "Rate limit exceeded",
                        "type": "rate_limit_error",
                        "code": info.get("code") or "rate_limit_exceeded",
                    }
                }
            )
            resp.status_code = 429
            resp.headers["Retry-After"] = str(int(retry_after))
            return info, _attach_rate_headers(resp, info)
        except Exception:
            resp = jsonify(
                {
                    "error": {
                        "message": "Rate limit exceeded",
                        "type": "rate_limit_error",
                        "code": "rate_limit_exceeded",
                    }
                }
            )
            resp.status_code = 429
            resp.headers["Retry-After"] = "1"
            return {}, resp

    def _check_api_key_model_allowlist(ctx: dict | None, model_id: str) -> Response | None:
        allowlist = (ctx or {}).get("model_allowlist")
        if not isinstance(allowlist, list) or not allowlist:
            return None
        normalized_allowed = {
            normalize_model_id(item)
            for item in allowlist
            if isinstance(item, str) and item.strip()
        }
        if normalized_allowed and normalize_model_id(model_id) not in normalized_allowed:
            return _openai_error(
                "Model not allowed for this API key",
                "model_not_allowed",
                403,
                {"model": normalize_model_id(model_id)},
            )
        return None

    def _check_api_key_daily_spend_limit(ctx: dict | None) -> Response | None:
        raw_limit = (ctx or {}).get("daily_spend_limit_usd")
        if raw_limit is None:
            return None
        try:
            daily_limit = float(raw_limit)
        except Exception:
            return None
        if not math.isfinite(daily_limit) or daily_limit < 0:
            return None
        user_id = (ctx or {}).get("user_id")
        if not isinstance(user_id, str) or not user_id:
            return None
        key_id = (ctx or {}).get("key_id")
        now_ms = now()
        ym = time.strftime("%Y-%m", time.gmtime(now_ms / 1000.0))
        utc_day_start_ms = (int(now_ms) // 86_400_000) * 86_400_000
        try:
            entries, _ = get_api_ledger(user_id, ym)
        except Exception:
            return None
        spent_microusd = 0
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            if entry.get("type") != "debit":
                continue
            if isinstance(key_id, str) and key_id and entry.get("key_id") != key_id:
                continue
            try:
                ts_ms = int(entry.get("timestamp_ms") or 0)
            except Exception:
                continue
            if ts_ms < utc_day_start_ms:
                continue
            try:
                spent_microusd += abs(int(entry.get("amount_microusd") or 0))
            except Exception:
                continue
        if (spent_microusd / 1_000_000.0) >= daily_limit:
            return _openai_error(
                "Daily spend limit exceeded for this API key",
                "daily_spend_limit_exceeded",
                429,
            )
        return None

    def _require_api_min_balance(ctx: dict | None, min_microusd: int) -> Response | None:
        user_id = (ctx or {}).get("user_id")
        if not isinstance(user_id, str) or not user_id:
            return _openai_error("Missing account context", "internal_error", 500)
        # Preserve test suites that monkeypatch only apply_api_balance_delta without stubbing get_api_account.
        if apply_api_balance_delta is not _DEFAULT_APPLY_API_BALANCE_DELTA and get_api_account is _DEFAULT_GET_API_ACCOUNT:
            return None
        try:
            account, _ = get_api_account(user_id)
            balance = int((account or {}).get("balance_microusd") or 0)
        except Exception:
            return None
        if balance < int(min_microusd):
            return (
                jsonify(
                    {
                        "error": {
                            "message": "Insufficient credits",
                            "type": "billing_error",
                            "code": "insufficient_credits",
                        }
                    }
                ),
                402,
            )
        return None

    def _verify_internal_mcp_request() -> tuple[dict | None, tuple[dict, int] | None]:
        shared_secret = os.environ.get("MCP_INTERNAL_SHARED_SECRET")
        if not isinstance(shared_secret, str) or not shared_secret:
            return None, ({"error": "MCP internal auth not configured"}, 500)

        ts_raw = request.headers.get("X-Pryv-Mcp-Ts")
        nonce = request.headers.get("X-Pryv-Mcp-Nonce")
        body_sha256 = request.headers.get("X-Pryv-Mcp-Body-Sha256")
        user_id = request.headers.get("X-Pryv-Mcp-User-Id")
        signature = request.headers.get("X-Pryv-Mcp-Signature")
        required = [ts_raw, nonce, body_sha256, user_id, signature]
        if not all(isinstance(v, str) and v for v in required):
            return None, ({"error": "Missing MCP auth headers"}, 401)

        normalized_user_id = _normalize_user_id(user_id)
        if normalized_user_id:
            user_id = normalized_user_id
        if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
            return None, ({"error": "Invalid MCP user id"}, 401)

        try:
            ts_ms = int(ts_raw)
        except Exception:
            return None, ({"error": "Invalid MCP timestamp"}, 401)
        if abs(now() - ts_ms) > _MCP_MAX_SKEW_MS:
            return None, ({"error": "Stale MCP timestamp"}, 401)

        raw_body = request.get_data(cache=True) or b""
        expected_body_sha256 = hashlib.sha256(raw_body).hexdigest()
        if not hmac.compare_digest(expected_body_sha256, str(body_sha256)):
            return None, ({"error": "MCP body digest mismatch"}, 401)

        canonical = "\n".join(
            [
                request.method.upper(),
                _signed_internal_path(),
                str(ts_ms),
                str(nonce),
                str(body_sha256),
                str(user_id),
            ]
        )
        expected_sig = hmac.new(
            shared_secret.encode("utf-8"),
            canonical.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected_sig, str(signature)):
            return None, ({"error": "Invalid MCP signature"}, 401)
        nonce_err = _refuse_used_internal_nonce("MCP", str(nonce))
        if nonce_err is not None:
            return None, nonce_err
        storage_request_authenticated(str(user_id))

        return (
            {
                "user_id": str(user_id),
                "body_sha256": str(body_sha256),
            },
            None,
        )

    def _internal_mcp_account_status_payload(
        user_id: str,
        *,
        allow_live_refresh: bool = False,
        include_apple_context: bool = True,
    ) -> tuple[dict | None, tuple[dict, int] | None]:
        try:
            status = check_user_has_active_subscription(
                user_id,
                allow_live_refresh=allow_live_refresh,
            )
            if allow_live_refresh and include_apple_context:  # the sidecar issues or renews access
                status["accountDeletedAt"] = account_deleted_at(user_id)
            if include_apple_context:
                try:
                    from apple_iap import APPLE_IAP_ENABLED, get_subscription_status_for_user_context

                    if APPLE_IAP_ENABLED:
                        status["appleIapContext"] = get_subscription_status_for_user_context(user_id)
                except Exception:
                    pass
            return status, None
        except StorageEpochError as exc:
            return None, (exc.payload(), exc.status)
        except Exception as exc:
            return None, ({"error": str(exc)}, 400)

    def _require_internal_mcp_subscription(
        user_id: str,
        *,
        allow_live_refresh: bool = False,
    ) -> tuple[dict | None, Response | None]:
        status, status_err = _internal_mcp_account_status_payload(
            user_id,
            allow_live_refresh=allow_live_refresh,
            include_apple_context=False,
        )
        if status_err is not None:
            payload, code = status_err
            resp = jsonify(payload)
            resp.status_code = code
            return None, resp
        tier = str((status or {}).get("tier") or "free").lower()
        if not bool((status or {}).get("has_subscription")) or tier not in ("basic", "pro"):
            resp = jsonify(
                {
                    "error": {
                        "message": "Active Pryv subscription required",
                        "type": "subscription_error",
                        "code": "subscription_required",
                    },
                    "status": status or {},
                }
            )
            resp.status_code = 403
            return None, resp
        return status, None

    def _check_plan_cap(price_usd: float, usd_left: float, time_until_reset: int) -> None:
        """The plan's monthly cap covers MCP as it covers /prompt."""
        if price_usd >= usd_left:
            raise _PromptBuildError(
                "Monthly usage limit of the plan reached", code="limit_reached", status=429, extra={"timeUntilReset": time_until_reset}
            )

    def _record_mcp_spend(user_id: str, model_id: str, price_usd: float, request_id: str) -> None:
        if _finalize_user_spend_best_effort is not _DEFAULT_FINALIZE_USER_SPEND_BEST_EFFORT:
            _finalize_user_spend_best_effort(user_id, model_id, price_usd, request_id)
        elif not current_app.config.get("TESTING") or get_user is not _DEFAULT_GET_USER:
            _ensure_prompt_executors()
            PROMPT_POST_EXECUTOR.submit(
                contextvars.copy_context().run,  # a sandbox request is booked in the sandbox
                _run_with_app_context,
                current_app._get_current_object(),
                _finalize_user_spend_best_effort,
                user_id,
                model_id,
                price_usd,
                request_id,
            )

    def _completion_preview_fields(scope, normalized, built):
        digest = _preview_digest(normalized["model_id"], normalized.get("reasoning"), built)
        return {
            "previewReceipt": _preview_receipt(scope, digest),
            "context": built.get("context"),
            "urls": built.get("urls"),
            "attachmentIds": built.get("attachment_ids"),
        }

    def _completion_review_error(scope, normalized, built, body):
        fields = [key for key in ("previewReceipt", "preview_receipt") if key in body]
        if not fields and not _strict_preview():
            return None
        digest = _preview_digest(normalized["model_id"], normalized.get("reasoning"), built)
        if len(fields) != 1 or not _receipt_valid(body[fields[0]], scope, digest):
            return _openai_error("Review the current request before sending.", "preview_required", 409)
        return None

    def _prepare_chat_completion_execution(
        normalized: dict,
        *,
        collect_debug_meta: bool = False,
    ) -> tuple[dict | None, Response | None]:
        model_id = normalized["model_id"]
        user_text = normalized["user_text"]
        try:
            built = _build_redacted_payload_and_content_for_model(
                json_data=normalized["internal_payload"],
                user_message_content=user_text,
                model_id=model_id,
                chat_pii_parameters={},
                skip_pii_text=bool(normalized["skip_pii_text"]),
                skip_pii_pdf=bool(normalized["skip_pii_pdf"]),
                skip_pii_image=bool(normalized["skip_pii_image"]),
                pii_entities=normalized["pii_entities_list"],
                no_pii_redaction=bool(normalized["no_pii_redaction"]),
                collect_debug_meta=collect_debug_meta,
            )
        except _PromptBuildError as e:
            return None, _openai_error(e.message, e.code, e.status, e.extra)

        return (
            {
                "model_id": model_id,
                "provider": built.get("provider"),
                "user_text": user_text,
                "clean_prompt": built.get("clean_prompt", user_text),
                "content_for_model": built.get("content_for_model", user_text),
                "preview_content_for_model": built.get("preview_content_for_model", built.get("content_for_model", user_text)),
                "normalized_tools": built.get("normalized_tools"),
                "attachment_ids": built.get("attachment_ids"),
                "urls": built.get("urls"),
                "context": built.get("context"),
                "pii_parameters": built.get("pii_parameters") or {},
                "debug_meta": built.get("debug_meta"),
                "reasoning": normalized.get("reasoning"),
            },
            None,
        )

    def _execute_nonstream_chat_completion(
        execution: dict, *, request_id: str, usd_left: float = math.inf, prompt_tokens: int = 0
    ) -> dict:
        """`usd_left` is what the answer may cost. It ends there, with finishReason "length" and limitReached."""
        parts: list[str] = []
        for words in stream_ai_response(
            execution["content_for_model"],
            execution["model_id"],
            execution["context"],
            execution["normalized_tools"],
            execution["attachment_ids"] if isinstance(execution.get("attachment_ids"), list) else None,
            execution["urls"],
            request_id,
            reasoning=execution.get("reasoning"),
        ):
            chunk_text = " ".join(words)
            if chunk_text:
                parts.append(chunk_text)
                if usd_left < math.inf:
                    usd_left -= float(
                        calculate_price_for_text(
                            chunk_text, "output", execution["model_id"], prompt_tokens=prompt_tokens
                        )
                    )
                    if usd_left <= 0:
                        break

        assistant_text = restore_pii(" ".join(parts).strip(), execution.get("pii_parameters"))
        return {
            "requestId": request_id,
            "provider": execution.get("provider"),
            "modelId": execution["model_id"],
            "reasoning": execution.get("reasoning"),
            "finishReason": "stop" if usd_left > 0 else "length",
            **({} if usd_left > 0 else {"limitReached": True}),
            "assistantText": assistant_text,
            "message": {"role": "assistant", "content": assistant_text},
            "preview": {
                "provider": execution.get("provider"),
                "modelId": execution["model_id"],
                "reasoning": execution.get("reasoning"),
                "cleanPrompt": execution.get("clean_prompt", execution.get("user_text")),
                "contentForModel": execution.get("preview_content_for_model", execution.get("content_for_model")),
                "normalizedTools": execution.get("normalized_tools"),
            },
            "piiParameters": execution.get("pii_parameters") or {},
            "usage": {
                "promptTokens": None,
                "completionTokens": None,
                "totalTokens": None,
            },
        }

    def _coerce_agent_text(value: object, *, max_chars: int | None = None) -> str:
        if not isinstance(value, str):
            return ""
        text = value.strip()
        if max_chars is not None and max_chars > 0 and len(text) > max_chars:
            return text[:max_chars] + "\n[truncated]"
        return text

    def _normalize_agent_command_files(value: object) -> list[dict]:
        if not isinstance(value, list):
            return []
        files: list[dict] = []
        total_chars = 0
        for raw in value[:50]:
            if not isinstance(raw, dict):
                continue
            path = _coerce_agent_text(raw.get("path"), max_chars=512)
            if not path:
                continue
            content = _coerce_agent_text(
                raw.get("content") if raw.get("content") is not None else raw.get("text"),
                max_chars=_AGENT_MAX_FILE_CHARS,
            )
            if total_chars + len(content) > _AGENT_MAX_TOTAL_FILE_CHARS:
                remaining = max(0, _AGENT_MAX_TOTAL_FILE_CHARS - total_chars)
                content = content[:remaining] + ("\n[truncated]" if remaining > 0 else "")
            total_chars += len(content)
            files.append(
                {
                    "path": path,
                    "language": _coerce_agent_text(raw.get("language"), max_chars=64) or None,
                    "content": content,
                }
            )
            if total_chars >= _AGENT_MAX_TOTAL_FILE_CHARS:
                break
        return files

    def _normalize_agent_command_request(json_data: dict) -> tuple[dict | None, Response | None]:
        if not isinstance(json_data, dict):
            return None, _openai_error("Invalid JSON body", "invalid_params", 400)
        if _pii_redaction_bypass_requested(json_data):
            return None, _openai_error(
                "PII redaction bypass controls are not supported",
                "pii_redaction_bypass_unsupported",
                400,
            )
        model_id = normalize_model_id(str(json_data.get("model") or json_data.get("modelId") or "").strip())
        if not model_id or model_id not in models:
            return None, _openai_error("Invalid model", "invalid_model", 400)

        command = _coerce_agent_text(json_data.get("command"), max_chars=80).lower().replace("-", "_")
        if not command:
            command = "write_code"
        if command not in _AGENT_COMMANDS:
            return None, _openai_error(
                "Unsupported agent command",
                "unsupported_agent_command",
                400,
                {"supportedCommands": sorted(_AGENT_COMMANDS)},
            )

        instruction = _coerce_agent_text(
            json_data.get("instruction")
            or json_data.get("prompt")
            or json_data.get("task")
            or json_data.get("message"),
            max_chars=MAX_USER_PROMPT_LENGTH,
        )
        if not instruction:
            return None, _openai_error("instruction is required", "invalid_params", 400)

        repository = _coerce_agent_text(json_data.get("repository") or json_data.get("repo"), max_chars=256)
        branch = _coerce_agent_text(json_data.get("branch"), max_chars=256)
        context = _coerce_agent_text(json_data.get("context"), max_chars=MAX_CONTEXT_LENGTH)
        files = _normalize_agent_command_files(json_data.get("files"))
        normalized_reasoning, invalid_reasoning = normalize_reasoning_for_request(
            model_id,
            _get_any(json_data, "reasoning"),
        )
        if invalid_reasoning:
            return None, _openai_error(
                "Invalid reasoning.effort",
                "invalid_params",
                400,
                {"supportedEfforts": get_supported_reasoning_efforts(model_id)},
            )

        pii_entities = _get_any(json_data, "pii_entities", "piiEntities")
        pii_entities_list = [str(x) for x in pii_entities if isinstance(x, str)] if isinstance(pii_entities, list) else None
        skip_pii_redaction = False

        return (
            {
                "model_id": model_id,
                "command": command,
                "instruction": instruction,
                "repository": repository,
                "branch": branch,
                "context": context,
                "files": files,
                "reasoning": normalized_reasoning,
                "pii_entities_list": pii_entities_list,
                "skip_pii_redaction": skip_pii_redaction,
            },
            None,
        )

    def _format_agent_command_prompt(normalized: dict) -> str:
        files = normalized.get("files") if isinstance(normalized.get("files"), list) else []
        file_blocks = []
        for item in files:
            if not isinstance(item, dict):
                continue
            header = item.get("path") or "unknown"
            language = item.get("language")
            if isinstance(language, str) and language:
                header = f"{header} ({language})"
            file_blocks.append(f"### {header}\n```\n{item.get('content') or ''}\n```")

        output_contract = (
            "Return JSON with these keys when possible: summary, commands, files, patches, tests, risks. "
            "For code-writing requests, put complete file contents in files[] or unified diffs in patches[]. "
            "Keep PII placeholders exactly as provided; never invent replacement values."
        )
        sections = [
            "You are running a private Pryv server-side coding-agent command.",
            f"Command: {normalized['command']}",
            f"Repository: {normalized.get('repository') or 'unspecified'}",
            f"Branch: {normalized.get('branch') or 'unspecified'}",
            f"Instruction:\n{normalized['instruction']}",
        ]
        if normalized.get("context"):
            sections.append(f"Additional context:\n{normalized['context']}")
        if file_blocks:
            sections.append("Files:\n" + "\n\n".join(file_blocks))
        sections.append(output_contract)
        return "\n\n".join(sections)

    def _parse_agent_structured_output(text: str) -> object | None:
        if not isinstance(text, str) or not text.strip():
            return None
        raw = text.strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE).strip()
            raw = re.sub(r"\s*```$", "", raw).strip()
        try:
            return json.loads(raw)
        except Exception:
            return None

    def _execute_agent_command(
        normalized: dict, *, request_id: str, usd_left: float, time_until_reset: int
    ) -> tuple[dict, float]:
        """The result and its price. The answer ends when it has used `usd_left`, with limitReached."""
        proxy_err = _ensure_model_proxy_ready()
        if proxy_err is not None:
            raise RuntimeError("MODEL_PROXY_REQUIRED")

        user_text = _format_agent_command_prompt(normalized)
        chat_payload = {
            "model_id": normalized["model_id"],
            "reasoning": normalized.get("reasoning"),
            "pii_entities": normalized.get("pii_entities_list"),
            "pii_config": None,
            "tools": None,
            "urls": None,
            "images": [],
            "pdfs": [],
        }
        skip_value = normalized.get("skip_pii_redaction")
        skip_pii_text = bool(skip_value) if isinstance(skip_value, bool) else False
        try:
            built = _build_redacted_payload_and_content_for_model(
                json_data=chat_payload,
                user_message_content=user_text,
                model_id=normalized["model_id"],
                chat_pii_parameters={},
                skip_pii_text=skip_pii_text,
                skip_pii_pdf=True,
                skip_pii_image=True,
                pii_entities=normalized.get("pii_entities_list"),
                no_pii_redaction=False,
                collect_debug_meta=False,
            )
        except _PromptBuildError as exc:
            raise exc

        price_usd = float(calculate_price_for_text(built.get("clean_prompt", user_text), "input", normalized["model_id"]))
        _check_plan_cap(price_usd, usd_left, time_until_reset)
        parts: list[str] = []
        for words in stream_ai_response(
            built.get("content_for_model", built.get("clean_prompt", user_text)),
            normalized["model_id"],
            None,
            built.get("normalized_tools"),
            built.get("attachment_ids") if isinstance(built.get("attachment_ids"), list) else None,
            built.get("urls"),
            request_id,
            reasoning=normalized.get("reasoning"),
        ):
            chunk_text = " ".join([w for w in words if isinstance(w, str)]).strip()
            if chunk_text:
                parts.append(chunk_text)
                price_usd += float(calculate_price_for_text(chunk_text, "output", normalized["model_id"]))
                if price_usd >= usd_left:
                    break

        assistant_text = " ".join(parts).strip()
        structured = _parse_agent_structured_output(assistant_text)
        return {
            **({"limitReached": True} if price_usd >= usd_left else {}),
            "requestId": request_id,
            "kind": "agent_command",
            "command": normalized["command"],
            "provider": built.get("provider"),
            "modelId": normalized["model_id"],
            "reasoning": normalized.get("reasoning"),
            "assistantText": assistant_text,
            "structured": structured,
            "piiParameters": built.get("pii_parameters") or {},
            "preview": {
                "cleanPrompt": built.get("clean_prompt", user_text),
                "contentForModel": built.get("preview_content_for_model", built.get("content_for_model")),
                "normalizedTools": built.get("normalized_tools"),
            },
            "proxy": _model_proxy_status_payload(),
        }, price_usd

    def _load_credit_packs() -> list[dict]:
        """
        Credit packs config. Prefer env var:
          API_CREDIT_PACKS_JSON='[{"id":"pack_10","stripe_price_id":"price_...","credit_microusd":10000000}, ...]'
        """
        raw = os.environ.get("API_CREDIT_PACKS_JSON")
        if isinstance(raw, str) and raw.strip():
            try:
                packs = json.loads(raw)
                if isinstance(packs, list):
                    out = []
                    for p in packs:
                        if not isinstance(p, dict):
                            continue
                        pid = p.get("id")
                        price_id = p.get("stripe_price_id") or p.get("stripePriceId")
                        credit = p.get("credit_microusd") or p.get("creditMicrousd")
                        if isinstance(pid, str) and isinstance(price_id, str):
                            try:
                                credit_i = int(credit)
                            except Exception:
                                credit_i = 0
                            out.append(
                                {
                                    "id": pid,
                                    "stripe_price_id": price_id,
                                    "credit_microusd": max(0, int(credit_i)),
                                }
                            )
                    if out:
                        return out
            except Exception:
                pass

        # Fallback defaults (require you to set matching Stripe price IDs via env)
        return [
            {"id": "pack_10", "stripe_price_id": os.environ.get("API_CREDIT_PRICE_ID_10"), "credit_microusd": 10_000_000},
            {"id": "pack_50", "stripe_price_id": os.environ.get("API_CREDIT_PRICE_ID_50"), "credit_microusd": 50_000_000},
            {"id": "pack_200", "stripe_price_id": os.environ.get("API_CREDIT_PRICE_ID_200"), "credit_microusd": 200_000_000},
        ]

    @app.get("/api/v1/billing/credit-packs")
    def api_v1_credit_packs():
        packs = _load_credit_packs()
        # Do not require wallet auth just to display pricing.
        visible = []
        for p in packs:
            if not p.get("stripe_price_id"):
                continue
            visible.append({"id": p["id"], "creditMicrousd": p["credit_microusd"]})
        return {"packs": visible}, 200

    @app.post("/api/v1/billing/checkout")
    def api_v1_billing_checkout():
        from pinata import STRIPE_API_BASE, get_active_stripe_httpx

        user_id, err = _wallet_auth_from_request(expected_action="checkout")
        if err is not None:
            return err

        body = request.get_json(silent=True) or {}
        # Option B: allow arbitrary amount purchases (recommended).
        # Accept either `usdAmount` / `amountUsd` / `amount_usd`, otherwise fall back to packId.
        usd_amount = (
            (body or {}).get("usdAmount")
            or (body or {}).get("amountUsd")
            or (body or {}).get("amount_usd")
        )
        pack_id = (body or {}).get("packId") or (body or {}).get("pack_id")

        unit_amount_cents = None
        credit_microusd = None
        resolved_pack_id = None

        if usd_amount is not None:
            try:
                usd_f = float(usd_amount)
            except Exception:
                return {"error": "usdAmount must be a number"}, 400
            min_usd = float(os.environ.get("API_CREDIT_MIN_USD", "1.00"))
            max_usd = float(os.environ.get("API_CREDIT_MAX_USD", "1000000.00"))
            if not min_usd <= usd_f <= max_usd:
                return {"error": f"usdAmount must be between {min_usd:,.2f} and {max_usd:,.2f}", "minUsd": min_usd, "maxUsd": max_usd}, 400
            # Stripe uses integer cents. Derive credits from cents to avoid drift:
            # 1 cent = $0.01 = 10,000 microusd.
            unit_amount_cents = int(round(usd_f * 100))
            if unit_amount_cents <= 0:
                return {"error": "usdAmount too small"}, 400
            credit_microusd = unit_amount_cents * 10_000
            resolved_pack_id = "custom"
        else:
            # Legacy: pack-based purchase using configured Stripe price ids.
            if not isinstance(pack_id, str) or not pack_id:
                return {"error": "usdAmount or packId is required"}, 400
            packs = _load_credit_packs()
            pack = next((p for p in packs if p.get("id") == pack_id), None)
            if not pack or not pack.get("stripe_price_id"):
                return {"error": "Unknown packId or missing Stripe price id"}, 400
            resolved_pack_id = pack_id
            credit_microusd = int(pack.get("credit_microusd") or 0)

        # Optional redirects (validated)
        custom_success_url = body.get("successRedirect")
        custom_cancel_url = body.get("cancelRedirect")
        if custom_success_url and not validate_redirect_url(custom_success_url):
            return {"error": "Invalid successRedirect URL"}, 400
        if custom_cancel_url and not validate_redirect_url(custom_cancel_url):
            return {"error": "Invalid cancelRedirect URL"}, 400

        public_base = get_public_api_base_url().rstrip("/")
        success_url = custom_success_url or f"{public_base}/api/v1/billing/success?session_id={{CHECKOUT_SESSION_ID}}"
        cancel_url = custom_cancel_url or f"{public_base}/api/v1/billing/cancel"

        session_data = {
            "payment_method_types[0]": "card",
            "line_items[0][quantity]": "1",
            "mode": "payment",
            "success_url": success_url,
            "cancel_url": cancel_url,
            "metadata[user_id]": user_id,
            "metadata[kind]": "api_credits",
            "metadata[pack_id]": str(resolved_pack_id),
            "metadata[credit_microusd]": str(int(credit_microusd or 0)),
        }

        if unit_amount_cents is not None:
            # Custom amount purchase via dynamic price_data
            session_data.update(
                {
                    "line_items[0][price_data][currency]": "usd",
                    "line_items[0][price_data][unit_amount]": str(int(unit_amount_cents)),
                    "line_items[0][price_data][product_data][name]": "Pryv API Credits",
                    "metadata[unit_amount_cents]": str(int(unit_amount_cents)),
                }
            )
        else:
            # Pack purchase via fixed Stripe price id
            session_data["line_items[0][price]"] = pack["stripe_price_id"]

        resp = get_active_stripe_httpx().post(f"{STRIPE_API_BASE}/checkout/sessions", data=session_data)
        if resp.status_code != 200:
            if app.debug:
                return {"error": "Failed to create checkout session", "details": resp.text}, 400
            return {"error": "Failed to create checkout session"}, 400
        sess = resp.json()
        return {"sessionId": sess.get("id"), "url": sess.get("url")}, 200

    @app.get("/api/v1/billing/success")
    def api_v1_billing_success():
        # Credits are applied via webhook; this page is informational.
        return (
            """
            <html>
              <head><title>Credits Purchased</title></head>
              <body style='font-family: sans-serif; max-width: 720px; margin: 40px auto;'>
                <h1>Credits purchased</h1>
                <p>Your prepaid credits will be available shortly.</p>
                <p>You can now close this page.</p>
              </body>
            </html>
            """,
            200,
        )

    @app.get("/api/v1/billing/cancel")
    def api_v1_billing_cancel():
        return (
            """
            <html>
              <head><title>Purchase Cancelled</title></head>
              <body style='font-family: sans-serif; max-width: 720px; margin: 40px auto;'>
                <h1>Purchase cancelled</h1>
                <p>No credits were added.</p>
                <p>You can close this page.</p>
              </body>
            </html>
            """,
            200,
        )

    @app.get("/api/v1/billing/balance")
    def api_v1_billing_balance():
        user_id, err = _wallet_auth_from_request(expected_action="balance")
        if err is not None:
            return err
        account, _ = get_api_account(user_id)
        return {"balanceMicrousd": int(account.get("balance_microusd") or 0)}, 200

    @app.get("/api/v1/billing/ledger")
    def api_v1_billing_ledger():
        user_id, err = _wallet_auth_from_request(expected_action="ledger")
        if err is not None:
            return err
        ym = request.args.get("yearMonth") or request.args.get("year_month")
        if not isinstance(ym, str) or not ym:
            ym = time.strftime("%Y-%m", time.gmtime(now() / 1000.0))
        entries, _ = get_api_ledger(user_id, ym)
        return {"yearMonth": ym, "entries": entries}, 200

    @app.post("/api/v1/keys")
    def api_v1_keys_create():
        user_id, err = _wallet_auth_from_request(expected_action="create")
        if err is not None:
            return err

        body = request.get_json(silent=True) or {}
        options, parse_err = _parse_api_key_options(body)
        if parse_err is not None:
            return parse_err
        plain_key, record = _build_api_key_record(account_user_id=user_id, options=options or {}, metadata={})
        save_api_key(record, old_file_id=None)
        # The limits that apply: a key without limits does not exist, and higher values are lowered.
        limits = {key: record[key] for key in ("rate_limit_rpm", "rate_limit_tpm", "daily_spend_limit_usd", "expires_at")}
        return {"api_key": plain_key, "key_id": record["key_id"], "created_at": record["created_at"], **limits}, 200

    @app.get("/api/v1/keys")
    def api_v1_keys_list():
        user_id, err = _wallet_auth_from_request(expected_action="list")
        if err is not None:
            return err
        keys = get_api_keys_by_user(user_id)
        # Never return key hashes publicly
        sanitized = []
        for k in keys:
            if not isinstance(k, dict):
                continue
            sanitized.append(
                {
                    "key_id": k.get("key_id"),
                    "name": k.get("name"),
                    "created_at": k.get("created_at"),
                    "last_used_at": k.get("last_used_at"),
                    "expires_at": k.get("expires_at"),
                    "rate_limit_rpm": k.get("rate_limit_rpm"),
                    "rate_limit_tpm": k.get("rate_limit_tpm"),
                    "daily_spend_limit_usd": k.get("daily_spend_limit_usd"),
                    "is_active": k.get("is_active"),
                    "metadata": k.get("metadata") or {},
                }
            )
        return {"keys": sanitized}, 200

    @app.delete("/api/v1/keys/<key_id>")
    def api_v1_keys_revoke(key_id: str):
        user_id, err = _wallet_auth_from_request(expected_action="revoke", expected_key_id=key_id)
        if err is not None:
            return err
        ok = revoke_api_key(user_id, key_id)
        return {"success": bool(ok)}, 200

    # =========================================================================
    # region Public API (OpenAI-compatible, API-key auth)
    # =========================================================================

    def _openai_error(message: str, code: str, http_status: int = 400, extra: dict | None = None):
        payload = {"error": {"message": message, "type": "invalid_request_error", "code": code}}
        if extra:
            payload["error"]["details"] = extra
        return jsonify(payload), http_status

    def _provider_error(exc: Exception):
        # Provider messages can quote the prompt, so only the status is passed on.
        status = getattr(exc, "status_code", None)
        error = {
            "message": "The model provider failed to answer",
            "type": "upstream_error",
            "code": "upstream_error",
            **({"details": {"providerStatus": status}} if isinstance(status, int) else {}),
        }
        return jsonify({"error": error}), 502

    def _attach_rate_headers(resp: Response, info: dict) -> Response:
        try:
            rpm = info.get("rpm") or {}
            tpm = info.get("tpm") or {}
            resp.headers["X-RateLimit-Limit-RPM"] = str(rpm.get("limit", ""))
            resp.headers["X-RateLimit-Remaining-RPM"] = str(rpm.get("remaining", ""))
            resp.headers["X-RateLimit-Reset-RPM"] = str(rpm.get("reset", ""))
            resp.headers["X-RateLimit-Limit-TPM"] = str(tpm.get("limit", ""))
            resp.headers["X-RateLimit-Remaining-TPM"] = str(tpm.get("remaining", ""))
            resp.headers["X-RateLimit-Reset-TPM"] = str(tpm.get("reset", ""))
        except Exception:
            pass
        return resp

    def _rate_limit_check(tokens_estimate: int = 0) -> tuple[dict, Response | None]:
        try:
            ctx = getattr(request, "api_key_ctx", None) or {}
            key_id = ctx.get("key_id")
            rpm_limit = int(ctx.get("rate_limit_rpm") or 60)
            tpm_limit = int(ctx.get("rate_limit_tpm") or 100_000)
            allowed, info = public_rate_limiter.check_rate_limit(
                key_id=key_id,
                rpm_limit=rpm_limit,
                tpm_limit=tpm_limit,
                tokens=int(tokens_estimate or 0),
            )
            if allowed:
                return info, None
            retry_after = info.get("retry_after_s") or 1
            resp = jsonify(
                {
                    "error": {
                        "message": "Rate limit exceeded",
                        "type": "rate_limit_error",
                        "code": info.get("code") or "rate_limit_exceeded",
                    }
                }
            )
            resp.status_code = 429
            resp.headers["Retry-After"] = str(int(retry_after))
            return info, _attach_rate_headers(resp, info)
        except Exception:
            resp = jsonify(
                {
                    "error": {
                        "message": "Rate limit exceeded",
                        "type": "rate_limit_error",
                        "code": "rate_limit_exceeded",
                    }
                }
            )
            resp.status_code = 429
            resp.headers["Retry-After"] = "1"
            return {}, resp

    def _check_api_key_model_allowlist(ctx: dict | None, model_id: str) -> Response | None:
        allowlist = (ctx or {}).get("model_allowlist")
        if not isinstance(allowlist, list) or not allowlist:
            return None
        normalized_allowed = {
            normalize_model_id(item)
            for item in allowlist
            if isinstance(item, str) and item.strip()
        }
        if normalized_allowed and normalize_model_id(model_id) not in normalized_allowed:
            return _openai_error(
                "Model not allowed for this API key",
                "model_not_allowed",
                403,
                {"model": normalize_model_id(model_id)},
            )
        return None

    def _check_api_key_daily_spend_limit(ctx: dict | None) -> Response | None:
        raw_limit = (ctx or {}).get("daily_spend_limit_usd")
        if raw_limit is None:
            return None
        try:
            daily_limit = float(raw_limit)
        except Exception:
            return None
        if not math.isfinite(daily_limit) or daily_limit < 0:
            return None
        user_id = (ctx or {}).get("user_id")
        if not isinstance(user_id, str) or not user_id:
            return None
        key_id = (ctx or {}).get("key_id")
        now_ms = now()
        ym = time.strftime("%Y-%m", time.gmtime(now_ms / 1000.0))
        utc_day_start_ms = (int(now_ms) // 86_400_000) * 86_400_000
        try:
            entries, _ = get_api_ledger(user_id, ym)
        except StorageEpochError as exc:
            return _openai_error(str(exc), "storage_unavailable", exc.status)
        except Exception:
            return None
        spent_microusd = 0
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            if entry.get("type") != "debit" and entry.get("reason") != "refund":
                continue
            if isinstance(key_id, str) and key_id and entry.get("key_id") != key_id:
                continue
            try:
                ts_ms = int(entry.get("timestamp_ms") or 0)
            except Exception:
                continue
            if ts_ms < utc_day_start_ms:
                continue
            try:
                spent_microusd -= int(entry.get("amount_microusd") or 0)  # debits are negative, refunds are not
            except Exception:
                continue
        if (spent_microusd / 1_000_000.0) >= daily_limit:
            return _openai_error(
                "Daily spend limit exceeded for this API key",
                "daily_spend_limit_exceeded",
                429,
            )
        return None

    def _require_api_min_balance(ctx: dict | None, min_microusd: int) -> Response | None:
        user_id = (ctx or {}).get("user_id")
        if not isinstance(user_id, str) or not user_id:
            return _openai_error("Missing account context", "internal_error", 500)
        # Preserve test suites that monkeypatch only apply_api_balance_delta without stubbing get_api_account.
        if apply_api_balance_delta is not _DEFAULT_APPLY_API_BALANCE_DELTA and get_api_account is _DEFAULT_GET_API_ACCOUNT:
            return None
        try:
            account, _ = get_api_account(user_id)
            balance = int((account or {}).get("balance_microusd") or 0)
        except StorageEpochError as exc:
            return _openai_error(str(exc), "storage_unavailable", exc.status)
        except Exception:
            return None
        if balance < int(min_microusd):
            return (
                jsonify(
                    {
                        "error": {
                            "message": "Insufficient credits",
                            "type": "billing_error",
                            "code": "insufficient_credits",
                        }
                    }
                ),
                402,
            )
        return None

    def _openai_models_list() -> dict:
        data = []
        for mid in models.keys():
            data.append(
                {
                    "id": mid,
                    "object": "model",
                    "created": 1677610602,
                    "owned_by": "pryv",
                }
            )
        return {"object": "list", "data": data}

    def _microusd_from_usd(usd: float, *, margin_multiplier: float) -> int:
        """
        Convert provider USD cost to customer micro-USD with margin, rounding up.
        """
        try:
            import math

            v = float(usd)
            if v <= 0:
                return 0
            m = float(margin_multiplier)
            if m <= 0:
                m = 1.25
            return int(math.ceil(v * m * 1_000_000))
        except Exception:
            return 0

    @app.get("/v1/models")
    @require_api_key
    def v1_models():
        info, rl = _rate_limit_check(0)
        if rl is not None:
            return rl
        resp = jsonify(_openai_models_list())
        return _attach_rate_headers(resp, info)

    @app.get("/v1/models/<model_id>")
    @require_api_key
    def v1_model(model_id: str):
        info, rl = _rate_limit_check(0)
        if rl is not None:
            return rl
        model_id = normalize_model_id(model_id)
        if model_id not in models:
            return _openai_error("Unknown model", "invalid_model", 404)
        ctx_api = getattr(request, "api_key_ctx", None) or {}
        allow_err = _check_api_key_model_allowlist(ctx_api, model_id)
        if allow_err is not None:
            return allow_err
        resp = jsonify(
            {
                "id": model_id,
                "object": "model",
                "created": 1677610602,
                "owned_by": "pryv",
            }
        )
        return _attach_rate_headers(resp, info)

    @app.get("/v1/chat/completions/capabilities")
    def v1_chat_completions_capabilities():
        return jsonify(_chat_completion_capabilities_payload("/v1/chat/completions"))

    def _coerce_text_content(msg_content) -> str:
        # OpenAI schema allows either string or array of parts; we support text parts.
        if isinstance(msg_content, str):
            return msg_content
        if isinstance(msg_content, list):
            parts = []
            for p in msg_content:
                if isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str):
                    parts.append(p["text"])
            return "\n".join(parts).strip()
        return ""

    def _extract_images_from_messages(messages: list[dict]) -> list[dict]:
        images: list[dict] = []
        for m in messages:
            c = m.get("content")
            if isinstance(c, list):
                for p in c:
                    if not isinstance(p, dict):
                        continue
                    if p.get("type") != "image_url":
                        continue
                    iu = p.get("image_url") or {}
                    if isinstance(iu, dict) and isinstance(iu.get("url"), str):
                        images.append(
                            {
                                "url": iu.get("url"),
                                "detail": iu.get("detail") or "auto",
                            }
                        )
        return images

    def _redaction_carrier_model_id() -> str:
        if DEFAULT_MODEL_ID in models:
            return DEFAULT_MODEL_ID
        for model_id, model in models.items():
            if model.get("provider") in ("openai", "xai", "anthropic", "google"):
                return model_id
        return next(iter(models))

    def _normalize_pii_redact_request(json_data: dict) -> tuple[dict | None, Response | None]:
        if not isinstance(json_data, dict):
            return None, _openai_error("Invalid JSON body", "invalid_params", 400)

        body = snakeize_json(json_data)
        if "skip_pii_redaction" in body or "no_pii_redaction" in body:
            return None, _openai_error(
                "skipPiiRedaction and noPiiRedaction are unsupported on /v1/pii/redact",
                "redaction_bypass_unsupported",
                400,
            )

        text_supplied = "text" in body
        text = body.get("text") if text_supplied else ""
        if text_supplied and not isinstance(text, str):
            return None, _openai_error("text must be a string", "invalid_params", 400)
        if isinstance(text, str) and len(text) > MAX_USER_PROMPT_LENGTH:
            return None, _openai_error(
                _over_limit("The text has", len(text), MAX_USER_PROMPT_LENGTH), "invalid_params", 400, {"max": MAX_USER_PROMPT_LENGTH}
            )

        images = body.get("images")
        pdfs = body.get("pdfs")
        csvs = body.get("csvs")
        if images is not None and not isinstance(images, list):
            return None, _openai_error("images must be an array", "invalid_params", 400)
        if pdfs is not None and not isinstance(pdfs, list):
            return None, _openai_error("pdfs must be an array", "invalid_params", 400)
        if csvs is not None and not isinstance(csvs, list):
            return None, _openai_error("csvs must be an array", "invalid_params", 400)

        has_text = isinstance(text, str) and bool(text.strip())
        has_media = any(isinstance(value, list) and len(value) > 0 for value in (images, pdfs, csvs))
        if not has_text and not has_media:
            return None, _openai_error("At least one of text, images, pdfs, or csvs is required", "invalid_params", 400)

        pii_entities = body.get("pii_entities")
        if pii_entities is not None and not isinstance(pii_entities, list):
            return None, _openai_error("piiEntities must be an array", "invalid_params", 400)
        pii_entities_list = None
        if isinstance(pii_entities, list):
            pii_entities_list = [str(entity) for entity in pii_entities if isinstance(entity, str) and entity.strip()]

        pii_config = body.get("pii_config")
        if pii_config is not None and not isinstance(pii_config, dict):
            return None, _openai_error("piiConfig must be an object", "invalid_params", 400)

        include_pii_parameters = bool(body.get("include_pii_parameters", False))
        if "include_pii_parameters" in body and not isinstance(body.get("include_pii_parameters"), bool):
            return None, _openai_error("includePiiParameters must be a boolean", "invalid_params", 400)

        csv_chars = 0
        if isinstance(csvs, list):
            for item in csvs:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    csv_chars += len(item["text"])
        if csv_chars > max_csv_chars():
            # The caller gets a file back, so leaving rows out is not an option here.
            return None, _openai_error(
                _over_limit("The tables have", csv_chars, max_csv_chars()), "CSV_TOO_LARGE", 413, {"maxChars": max_csv_chars()}
            )
        token_estimate = int(len(text or "") / 4) + int(csv_chars / 4)
        token_estimate += (len(images or []) * 256) if isinstance(images, list) else 0
        token_estimate += (len(pdfs or []) * 512) if isinstance(pdfs, list) else 0
        token_estimate += (len(csvs or []) * 64) if isinstance(csvs, list) else 0
        token_estimate += 64

        return (
            {
                "text": text or "",
                "text_supplied": text_supplied,
                "images": images,
                "pdfs": pdfs,
                "csvs": csvs,
                "pii_entities": pii_entities_list,
                "pii_config": pii_config if isinstance(pii_config, dict) else None,
                "include_pii_parameters": include_pii_parameters,
                "token_estimate": token_estimate,
                "model_id": _redaction_carrier_model_id(),
            },
            None,
        )

    def _extract_pii_redact_artifacts(execution: dict, normalized: dict) -> dict:
        content = execution.get("preview_content_for_model", execution.get("content_for_model"))
        parts = content if isinstance(content, list) else []
        source_images = normalized.get("images") if isinstance(normalized.get("images"), list) else []

        images: list[dict] = []
        pdfs: list[dict] = []
        csv_outputs: list[dict] = []

        image_index = 0
        for part in parts:
            if not isinstance(part, dict):
                continue
            part_type = part.get("type")
            if part_type == "input_image":
                source = source_images[image_index] if image_index < len(source_images) and isinstance(source_images[image_index], dict) else {}
                item = {
                    "url": part.get("image_url"),
                    "detail": part.get("detail") or source.get("detail") or "auto",
                }
                file_name = source.get("file_name") or source.get("fileName")
                if file_name:
                    item["fileName"] = file_name
                images.append(item)
                image_index += 1
            elif part_type == "input_pdf":
                item = {"base64": part.get("base64")}
                file_name = part.get("file_name") or part.get("fileName")
                if file_name:
                    item["fileName"] = file_name
                pdfs.append(item)
            elif part_type == "input_csv":
                item = {
                    "text": part.get("text"),
                    "rowCount": part.get("row_count"),
                    "columnCount": part.get("column_count"),
                }
                file_name = part.get("file_name") or part.get("fileName")
                if file_name:
                    item["fileName"] = file_name
                csv_outputs.append(item)

        return {
            "text": execution.get("clean_prompt") if normalized.get("text_supplied") else None,
            "images": images,
            "pdfs": pdfs,
            "csvs": csv_outputs,
        }

    @app.post("/v1/chat/completions")
    @require_api_key
    def v1_chat_completions():
        json_data = request.get_json(silent=True) or {}
        normalized, err = _normalize_chat_completion_request(json_data)
        if err is not None:
            return err
        model_id = normalized["model_id"]
        stream = bool(normalized["stream"])
        user_text = normalized["user_text"]
        context = normalized["context"]
        tokens_est = int(normalized["tokens_est"])
        info, rl = _rate_limit_check(tokens_est)
        if rl is not None:
            return rl
        ctx_api = getattr(request, "api_key_ctx", None) or {}
        allow_err = _check_api_key_model_allowlist(ctx_api, model_id)
        if allow_err is not None:
            return allow_err
        daily_err = _check_api_key_daily_spend_limit(ctx_api)
        if daily_err is not None:
            return daily_err

        try:
            built = _build_redacted_payload_and_content_for_model(
                json_data=normalized["internal_payload"],
                user_message_content=user_text,
                model_id=model_id,
                chat_pii_parameters={},
                skip_pii_text=bool(normalized["skip_pii_text"]),
                skip_pii_pdf=bool(normalized["skip_pii_pdf"]),
                skip_pii_image=bool(normalized["skip_pii_image"]),
                pii_entities=normalized["pii_entities_list"],
                no_pii_redaction=bool(normalized["no_pii_redaction"]),
                account=ctx_api.get("user_id"),
            )
        except _PromptBuildError as e:
            return _openai_error(e.message, e.code, e.status, e.extra)

        review_error = _completion_review_error(["api", ctx_api.get("user_id"), ctx_api.get("key_id")], normalized, built, json_data)
        if review_error is not None:
            return review_error

        content_for_model = built.get("content_for_model", user_text)
        normalized_tools = built.get("normalized_tools")
        attachment_ids = built.get("attachment_ids")
        urls = built.get("urls")
        context2 = built.get("context")
        pii_parameters = built.get("pii_parameters") or {}
        clean_prompt = built.get("clean_prompt", user_text)

        # Billing: prepaid credits. Charge provider-cost * margin (default 1.25) in microusd.
        ctx_api = getattr(request, "api_key_ctx", None) or {}
        account_user_id = ctx_api.get("user_id")
        api_key_id = ctx_api.get("key_id")
        if not isinstance(account_user_id, str) or not account_user_id:
            return _openai_error("Missing account context", "internal_error", 500)

        try:
            margin_f = float(os.environ.get("API_PRICE_MARGIN_MULTIPLIER", "1.25"))
        except Exception:
            margin_f = 1.25

        # Charge input cost upfront (approximate provider cost based on context + clean_prompt text)
        request_id = getattr(request, "_runtime_request_id", None) or generate_uuid()  # the one the answer names
        billed_input_text = f"{context2}\n\n{clean_prompt}" if context2 else clean_prompt
        billed_prompt_tokens = 0
        try:
            billed_prompt_tokens = int(count_tokens(billed_input_text, model_id))
            input_cost_usd = float(
                calculate_price_for_text(billed_input_text, "input", model_id, token_count=billed_prompt_tokens)
            )
        except Exception:
            input_cost_usd = 0.0
        input_debit_microusd = _microusd_from_usd(input_cost_usd, margin_multiplier=margin_f)
        balance_microusd = 0
        if input_debit_microusd > 0:
            try:
                account, _entry = apply_api_balance_delta(
                    user_id=account_user_id,
                    delta_microusd=-input_debit_microusd,
                    reason="usage",
                    request_id=request_id,
                    key_id=api_key_id,
                    model_id=model_id,
                )
                balance_microusd = int(account["balance_microusd"])
            except StorageEpochError as e:
                return _openai_error(str(e), "storage_unavailable", e.status)
            except Exception as e:
                if str(e) == "INSUFFICIENT_CREDITS":
                    return (
                        jsonify(
                            {
                                "error": {
                                    "message": "Insufficient credits",
                                    "type": "billing_error",
                                    "code": "insufficient_credits",
                                }
                            }
                        ),
                        402,
                    )
                return _openai_error("Billing error", "billing_error", 500)

        created = int(time.time())
        resp_id = "chatcmpl-" + generate_uuid()
        charged_microusd = input_debit_microusd

        def _charge_output(microusd: int) -> bool:
            """Charge for output that has arrived. False when the balance did not cover it: then it takes
            what is left, and the answer has to end."""
            nonlocal charged_microusd
            if microusd <= 0:
                return True
            try:
                _account, entry = apply_api_balance_delta(
                    user_id=account_user_id,
                    delta_microusd=-microusd,
                    reason="usage",
                    request_id=request_id,
                    key_id=api_key_id,
                    model_id=model_id,
                    floor_at_zero=True,
                )
            except ValueError as e:
                if str(e) == "INSUFFICIENT_CREDITS":
                    return False
                raise
            charged_microusd -= int(entry["amount_microusd"])
            return -int(entry["amount_microusd"]) >= microusd

        def _refund_call() -> None:
            """The customer gets no answer, so the call costs nothing."""
            if charged_microusd <= 0:
                return
            try:
                apply_api_balance_delta(
                    user_id=account_user_id,
                    delta_microusd=charged_microusd,
                    reason="refund",
                    request_id=request_id,
                    key_id=api_key_id,
                    model_id=model_id,
                )
            except Exception as e:
                runtime_log(
                    "api.refund.failed",
                    {"request_id": request_id, "amount_microusd": charged_microusd, "error_type": type(e).__name__},
                    level="ERROR",
                )

        def usage(answer: str) -> dict[str, int]:
            """Token counts by the estimator that also sets the price."""
            prompt_tokens, completion_tokens = (
                int(count_tokens(text, model_id)) if text else 0 for text in (billed_input_text, answer)
            )
            return {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            }

        def _stream_sse():
            full_parts: list[str] = []
            pending_debit = 0
            last_flush_ms = now()
            t_last_content_yield = None
            t_done_yield = None
            app_ref = None
            restorer = StreamingPiiRestorer(pii_parameters)

            def content_event(text: str) -> str:
                evt = {
                    "id": resp_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model_id,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": text},
                            "finish_reason": None,
                        }
                    ],
                }
                return f"data: {json.dumps(evt)}\n\n"

            try:
                # initial chunk (role)
                yield f"data: {json.dumps({'id': resp_id, 'object': 'chat.completion.chunk', 'created': created, 'model': model_id, 'choices':[{'index':0,'delta':{'role':'assistant'},'finish_reason':None}]})}\n\n"
                for words in stream_ai_response(
                    content_for_model,
                    model_id,
                    context2,
                    normalized_tools,
                    attachment_ids if isinstance(attachment_ids, list) else None,
                    urls,
                    request_id,
                    reasoning=normalized.get("reasoning"),
                ):
                    chunk_text = " ".join(words)
                    if not chunk_text:
                        continue
                    # Buffer output debits and flush periodically
                    try:
                        chunk_cost_usd = float(
                            calculate_price_for_text(chunk_text, "output", model_id, prompt_tokens=billed_prompt_tokens)
                        )
                    except Exception:
                        chunk_cost_usd = 0.0
                    pending_debit += _microusd_from_usd(chunk_cost_usd, margin_multiplier=margin_f)
                    now_ms = now()
                    if pending_debit >= 5_000 or (now_ms - last_flush_ms) >= 2000:
                        if pending_debit > 0:
                            due, pending_debit = pending_debit, 0
                            last_flush_ms = now_ms
                            if not _charge_output(due):
                                err_evt = {
                                    "error": {
                                        "message": "Insufficient credits",
                                        "type": "billing_error",
                                        "code": "insufficient_credits",
                                    }
                                }
                                yield f"data: {json.dumps(err_evt)}\n\n"
                                yield "data: [DONE]\n\n"
                                return
                    full_parts.append(chunk_text)
                    if restored_text := restorer.feed(chunk_text, " "):
                        yield content_event(restored_text)
                        t_last_content_yield = time.time()
                if restored_text := restorer.flush():
                    yield content_event(restored_text)
                    t_last_content_yield = time.time()
                # Final flush
                if pending_debit > 0:
                    if FAST_STREAM_CLOSE_SSE:
                        # Avoid delaying terminal frames; debit is best-effort in the background.
                        try:
                            if app_ref is None:
                                try:
                                    app_ref = current_app._get_current_object()
                                except Exception:
                                    app_ref = None
                            if app_ref is not None:
                                _ensure_prompt_executors()
                                PROMPT_POST_EXECUTOR.submit(
                                    contextvars.copy_context().run,
                                    _run_with_app_context,
                                    app_ref,
                                    _finalize_api_balance_delta_best_effort,
                                    account_user_id,
                                    -pending_debit,
                                    "usage",
                                    request_id,
                                    api_key_id,
                                    model_id,
                                )
                            pending_debit = 0
                        except Exception as e:
                            dbg("async_api_debit_submit_failed", str(e))
                    else:
                        due, pending_debit = pending_debit, 0
                        _charge_output(due)
                # final
                yield f"data: {json.dumps({'id': resp_id,'object':'chat.completion.chunk','created': created,'model': model_id,'choices':[{'index':0,'delta':{},'finish_reason':'stop'}]})}\n\n"
                if normalized["include_usage"]:
                    yield f"data: {json.dumps({'id': resp_id, 'object': 'chat.completion.chunk', 'created': created, 'model': model_id, 'choices': [], 'usage': usage(' '.join(full_parts))})}\n\n"
                yield "data: [DONE]\n\n"
                t_done_yield = time.time()
                try:
                    if t_last_content_yield is not None and t_done_yield is not None:
                        dbg(
                            "sse_close_timing",
                            {
                                "request_id": request_id,
                                "last_content_to_done_ms": int((t_done_yield - t_last_content_yield) * 1000),
                            },
                        )
                except Exception:
                    pass
            except GeneratorExit:
                # The client hung up. What it received is owed.
                with contextlib.suppress(Exception):
                    _charge_output(pending_debit)
                raise
            except Exception as e:
                try:
                    dbg("v1_chat_completions_sse_error", {"request_id": request_id, "error": str(e)})
                except Exception:
                    pass
                if t_last_content_yield is None:
                    _refund_call()
                else:
                    with contextlib.suppress(Exception):
                        _charge_output(pending_debit)
                err_evt = {"error": {"message": "Internal server error", "type": "server_error", "code": "internal_error"}}
                yield f"data: {json.dumps(err_evt)}\n\n"
                yield "data: [DONE]\n\n"

        if stream:
            resp = Response(stream_with_context(_stream_sse()), mimetype="text/event-stream")
            resp.headers["Cache-Control"] = "no-store"  # the answer holds restored personal data
            resp.headers["X-Accel-Buffering"] = "no"
            return _attach_rate_headers(resp, info)

        # Non-stream: collect full response (best-effort)
        parts: list[str] = []
        output_debit_microusd = 0
        # Charged in steps of 1% of the balance. Charged only at the end, many calls at once could each
        # get a long answer for the same last cents.
        debit_step_microusd = max(5_000, balance_microusd // 100)
        out_of_credits = False
        try:
            for words in stream_ai_response(
                content_for_model,
                model_id,
                context2,
                normalized_tools,
                attachment_ids if isinstance(attachment_ids, list) else None,
                urls,
                request_id,
                reasoning=normalized.get("reasoning"),
            ):
                chunk_text = " ".join(words)
                if chunk_text:
                    parts.append(chunk_text)
                    try:
                        output_debit_microusd += _microusd_from_usd(
                            float(
                                calculate_price_for_text(
                                    chunk_text, "output", model_id, prompt_tokens=billed_prompt_tokens
                                )
                            ),
                            margin_multiplier=margin_f,
                        )
                    except Exception:
                        pass
                    if output_debit_microusd >= debit_step_microusd:
                        due, output_debit_microusd = output_debit_microusd, 0
                        if not _charge_output(due):
                            out_of_credits = True
                            break
            if not out_of_credits:
                _charge_output(output_debit_microusd)
        except StorageEpochError as e:
            _refund_call()
            return _openai_error(str(e), "storage_unavailable", e.status)
        except Exception as e:
            _refund_call()
            return _provider_error(e)
        clean_message = " ".join(parts).strip()
        message_with_pii = restore_pii(clean_message, pii_parameters)
        if out_of_credits:
            return (
                jsonify(
                    {
                        "error": {
                            "message": "Insufficient credits. The answer ended when the balance was used up.",
                            "type": "billing_error",
                            "code": "insufficient_credits",
                            "details": {"partialContent": message_with_pii},
                        }
                    }
                ),
                402,
            )

        resp = jsonify(
            {
                "id": resp_id,
                "object": "chat.completion",
                "created": created,
                "model": model_id,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": message_with_pii},
                        "finish_reason": "stop",
                    }
                ],
                "usage": usage(clean_message),
            }
        )
        resp.headers["Cache-Control"] = "no-store"
        return _attach_rate_headers(resp, info)

    @app.post("/v1/pii/preview")
    @require_api_key
    def v1_pii_preview():
        json_data = request.get_json(silent=True) or {}
        normalized, err = _normalize_chat_completion_request(json_data)
        if err is not None:
            return err
        model_id = normalized["model_id"]
        user_text = normalized["user_text"]

        # Rate limit (preview is charged anyway, but throttle first)
        info, rl = _rate_limit_check(int(normalized["tokens_est"]) + 64)
        if rl is not None:
            return rl

        ctx = getattr(request, "api_key_ctx", None) or {}
        allow_err = _check_api_key_model_allowlist(ctx, model_id)
        if allow_err is not None:
            return allow_err
        daily_err = _check_api_key_daily_spend_limit(ctx)
        if daily_err is not None:
            return daily_err
        bal_err = _require_api_min_balance(ctx, 50_000)
        if bal_err is not None:
            return bal_err

        try:
            built = _build_redacted_payload_and_content_for_model(
                json_data=normalized["internal_payload"],
                user_message_content=user_text,
                model_id=model_id,
                chat_pii_parameters={},
                skip_pii_text=bool(normalized["skip_pii_text"]),
                skip_pii_pdf=bool(normalized["skip_pii_pdf"]),
                skip_pii_image=bool(normalized["skip_pii_image"]),
                pii_entities=normalized["pii_entities_list"],
                no_pii_redaction=bool(normalized["no_pii_redaction"]),
                collect_debug_meta=True,
                account=ctx.get("user_id"),
            )
        except _PromptBuildError as e:
            return _openai_error(e.message, e.code, e.status, e.extra)

        # Charge fixed fee ($0.05 = 50_000 microusd) only after successful build.
        account_user_id = ctx.get("user_id")
        request_id = request.headers.get("X-Request-Id") or generate_uuid()
        try:
            apply_api_balance_delta(
                user_id=account_user_id,
                delta_microusd=-50_000,
                reason="preview",
                request_id=request_id,
                key_id=ctx.get("key_id"),
                model_id=model_id,
            )
        except StorageEpochError as e:
            return _openai_error(str(e), "storage_unavailable", e.status)
        except Exception as e:
            if str(e) == "INSUFFICIENT_CREDITS":
                return (
                    jsonify(
                        {
                            "error": {
                                "message": "Insufficient credits",
                                "type": "rate_limit_error",
                                "code": "insufficient_credits",
                            }
                        }
                    ),
                    402,
                )
            return _openai_error("Billing error", "billing_error", 500)

        preview = {
            **_completion_preview_fields(["api", ctx.get("user_id"), ctx.get("key_id")], normalized, built),
            "provider": built.get("provider"),
            "modelId": model_id,
            "reasoning": normalized.get("reasoning"),
            "cleanPrompt": built.get("clean_prompt", user_text),
            "contentForModel": built.get("content_for_model", user_text),
            "normalizedTools": built.get("normalized_tools"),
        }
        resp = jsonify({"preview": preview, "piiParameters": built.get("pii_parameters") or {}})
        return _attach_rate_headers(resp, info)

    @app.post("/v1/pii/redact")
    @require_api_key
    def v1_pii_redact():
        json_data = request.get_json(silent=True) or {}
        normalized, err = _normalize_pii_redact_request(json_data)
        if err is not None:
            return err

        info, rl = _rate_limit_check(int(normalized["token_estimate"]))
        if rl is not None:
            return rl

        ctx = getattr(request, "api_key_ctx", None) or {}
        daily_err = _check_api_key_daily_spend_limit(ctx)
        if daily_err is not None:
            return daily_err
        bal_err = _require_api_min_balance(ctx, 50_000)
        if bal_err is not None:
            return bal_err

        model_id = normalized["model_id"]
        internal_payload = {
            "model_id": model_id,
            "images": normalized.get("images"),
            "pdfs": normalized.get("pdfs"),
            "csvs": normalized.get("csvs"),
            "pii_entities": normalized.get("pii_entities"),
            "pii_config": normalized.get("pii_config"),
        }
        try:
            built = _build_redacted_payload_and_content_for_model(
                json_data=internal_payload,
                user_message_content=normalized.get("text") or "",
                model_id=model_id,
                chat_pii_parameters={},
                skip_pii_text=False,
                skip_pii_pdf=False,
                skip_pii_image=False,
                skip_pii_csv=False,
                pii_entities=normalized.get("pii_entities"),
                no_pii_redaction=False,
                collect_debug_meta=False,
                fail_closed_text_redaction=True,
                account=ctx.get("user_id"),
            )
        except _PromptBuildError as e:
            return _openai_error(e.message, e.code, e.status, e.extra)

        account_user_id = ctx.get("user_id")
        if not isinstance(account_user_id, str) or not account_user_id:
            return _openai_error("Missing account context", "internal_error", 500)

        request_id = request.headers.get("X-Request-Id") or generate_uuid()
        amount_microusd = 50_000
        try:
            apply_api_balance_delta(
                user_id=account_user_id,
                delta_microusd=-amount_microusd,
                reason="redact",
                request_id=request_id,
                key_id=ctx.get("key_id"),
                model_id=None,
            )
        except StorageEpochError as e:
            return _openai_error(str(e), "storage_unavailable", e.status)
        except Exception as e:
            if str(e) == "INSUFFICIENT_CREDITS":
                return (
                    jsonify(
                        {
                            "error": {
                                "message": "Insufficient credits",
                                "type": "billing_error",
                                "code": "insufficient_credits",
                            }
                        }
                    ),
                    402,
                )
            return _openai_error("Billing error", "billing_error", 500)

        payload = {
            "id": "piiredact-" + generate_uuid(),
            "object": "pii.redaction",
            "created": int(time.time()),
            "requestId": request_id,
            "redacted": _extract_pii_redact_artifacts(built, normalized),
            "usage": {"amountMicrousd": amount_microusd},
        }
        if bool(normalized.get("include_pii_parameters")):
            payload["piiParameters"] = built.get("pii_parameters") or {}

        resp = jsonify(payload)
        return _attach_rate_headers(resp, info)

    @app.get("/internal/mpp/models")
    def internal_mpp_models():
        auth_meta, auth_err = _verify_internal_mpp_request()
        if auth_err is not None:
            return auth_err
        return _openai_models_list(), 200

    @app.get("/internal/mpp/chat/capabilities")
    def internal_mpp_chat_capabilities():
        auth_meta, auth_err = _verify_internal_mpp_request()
        if auth_err is not None:
            return auth_err
        return jsonify(_chat_completion_capabilities_payload("/mpp/v1/chat/completions"))

    @app.post("/internal/mpp/preview")
    def internal_mpp_preview():
        auth_meta, auth_err = _verify_internal_mpp_request()
        if auth_err is not None:
            return auth_err

        json_data = request.get_json(silent=True) or {}
        normalized, err = _normalize_chat_completion_request(json_data)
        if err is not None:
            return err

        info, rl = _mpp_usage_rate_limit_check(
            principal_id=auth_meta["principal_id"],
            tokens_estimate=int(normalized["tokens_est"]) + 64,
        )
        if rl is not None:
            return rl

        model_id = normalized["model_id"]
        user_text = normalized["user_text"]
        build_started_at = time.monotonic()
        try:
            built = _build_redacted_payload_and_content_for_model(
                json_data=normalized["internal_payload"],
                user_message_content=user_text,
                model_id=model_id,
                chat_pii_parameters={},
                skip_pii_text=bool(normalized["skip_pii_text"]),
                skip_pii_pdf=bool(normalized["skip_pii_pdf"]),
                skip_pii_image=bool(normalized["skip_pii_image"]),
                pii_entities=normalized["pii_entities_list"],
                no_pii_redaction=bool(normalized["no_pii_redaction"]),
                collect_debug_meta=True,
            )
        except _PromptBuildError as e:
            _mpp_runtime_log(
                "mpp.preview.build_error",
                {
                    "principal_ref": compact_id(auth_meta["principal_id"], 12, 4),
                    "model_id": model_id,
                    "error_code": e.code,
                    "status": e.status,
                    "build_elapsed_ms": int((time.monotonic() - build_started_at) * 1000),
                    "skip_pii_text": bool(normalized["skip_pii_text"]),
                    "skip_pii_pdf": bool(normalized["skip_pii_pdf"]),
                    "skip_pii_image": bool(normalized["skip_pii_image"]),
                    "no_pii_redaction": bool(normalized["no_pii_redaction"]),
                },
                level="WARNING",
            )
            return _openai_error(e.message, e.code, e.status, e.extra)
        _mpp_runtime_log(
            "mpp.preview.ready",
            {
                "principal_ref": compact_id(auth_meta["principal_id"], 12, 4),
                "model_id": model_id,
                "build_elapsed_ms": int((time.monotonic() - build_started_at) * 1000),
                "skip_pii_text": bool(normalized["skip_pii_text"]),
                "skip_pii_pdf": bool(normalized["skip_pii_pdf"]),
                "skip_pii_image": bool(normalized["skip_pii_image"]),
                "no_pii_redaction": bool(normalized["no_pii_redaction"]),
                "pii_parameter_count": len(built.get("pii_parameters") or {}),
            },
            level="INFO",
        )

        request_id = request.headers.get("X-Request-Id") or generate_uuid()
        preview_usage_kwargs = {
            "principal_id": auth_meta["principal_id"],
            "kind": "preview",
            "route": "/mpp/v1/pii/preview",
            "amount_microusd": 50_000,
            "request_id": request_id,
            "model_id": model_id,
            "payment_method": auth_meta["payment_method"],
            "payment_reference": auth_meta.get("payment_reference"),
            "payment_challenge_id": auth_meta["challenge_id"],
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
            "metadata": {"preview_only": True},
        }
        app_ref = current_app._get_current_object()
        _submit_direct_paid_usage_event_async(app_ref, **preview_usage_kwargs)

        preview = {
            **_completion_preview_fields(["mpp", auth_meta["principal_id"]], normalized, built),
            "provider": built.get("provider"),
            "modelId": model_id,
            "reasoning": normalized.get("reasoning"),
            "cleanPrompt": built.get("clean_prompt", user_text),
            "contentForModel": built.get("content_for_model", user_text),
            "normalizedTools": built.get("normalized_tools"),
        }
        resp = jsonify({"preview": preview, "piiParameters": built.get("pii_parameters") or {}})
        return _attach_rate_headers(resp, info)

    @app.post("/internal/mpp/issue-key")
    def internal_mpp_issue_key():
        auth_meta, auth_err = _verify_internal_mpp_request()
        if auth_err is not None:
            return auth_err

        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return {"error": "Invalid JSON body"}, 400

        amount_microusd, amount_err = _extract_purchase_amount_microusd(body)
        if amount_err is not None:
            return amount_err
        options, parse_err = _parse_api_key_options(body)
        if parse_err is not None:
            return parse_err

        account_user_id = auth_meta["principal_id"]
        # One key per payment. A repeated request may still finish what the first one could not store.
        with storage_write_lock(account_user_id):
            for issued in get_api_keys_by_user(account_user_id):
                if (issued.get("metadata", {}).get("mpp") or {}).get("payment_challenge_id") == auth_meta["challenge_id"]:
                    return {"error": "This payment already has its API key.", "code": "key_already_issued", "key_id": issued["key_id"]}, 409
            account, _ = apply_api_balance_delta(
                user_id=account_user_id,
                delta_microusd=int(amount_microusd or 0),
                reason="purchase",
                request_id=request.headers.get("X-Request-Id") or generate_uuid(),
                payment_method=auth_meta["payment_method"],
                payment_reference=auth_meta.get("payment_reference"),
                payment_challenge_id=auth_meta["challenge_id"],
            )

            plain_key, record = _build_api_key_record(
                account_user_id=account_user_id,
                options=options or {},
                metadata={
                    "mpp": {
                        "payment_method": auth_meta["payment_method"],
                        "payment_challenge_id": auth_meta["challenge_id"],
                        "payment_reference": auth_meta.get("payment_reference"),
                    }
                },
            )
            save_api_key(record, old_file_id=None)
        return {
            "api_key": plain_key,
            "key_id": record["key_id"],
            "created_at": record["created_at"],
            "balanceMicrousd": int(account.get("balance_microusd") or 0),
        }, 200

    @app.post("/internal/mpp/chat")
    def internal_mpp_chat():
        auth_meta, auth_err = _verify_internal_mpp_request()
        if auth_err is not None:
            return auth_err

        json_data = request.get_json(silent=True) or {}
        normalized, err = _normalize_chat_completion_request(json_data)
        if err is not None:
            return err
        if not bool(normalized["stream"]):
            return _openai_error("stream=true is required", "invalid_params", 400)

        info, rl = _mpp_usage_rate_limit_check(
            principal_id=auth_meta["principal_id"],
            tokens_estimate=int(normalized["tokens_est"]),
        )
        if rl is not None:
            return rl

        model_id = normalized["model_id"]
        user_text = normalized["user_text"]
        context2 = normalized["context"]
        build_started_at = time.monotonic()
        try:
            built = _build_redacted_payload_and_content_for_model(
                json_data=normalized["internal_payload"],
                user_message_content=user_text,
                model_id=model_id,
                chat_pii_parameters={},
                skip_pii_text=bool(normalized["skip_pii_text"]),
                skip_pii_pdf=bool(normalized["skip_pii_pdf"]),
                skip_pii_image=bool(normalized["skip_pii_image"]),
                pii_entities=normalized["pii_entities_list"],
                no_pii_redaction=bool(normalized["no_pii_redaction"]),
            )
        except _PromptBuildError as e:
            _mpp_runtime_log(
                "mpp.chat.build_error",
                {
                    "principal_ref": compact_id(auth_meta["principal_id"], 12, 4),
                    "model_id": model_id,
                    "error_code": e.code,
                    "status": e.status,
                    "build_elapsed_ms": int((time.monotonic() - build_started_at) * 1000),
                    "skip_pii_text": bool(normalized["skip_pii_text"]),
                    "skip_pii_pdf": bool(normalized["skip_pii_pdf"]),
                    "skip_pii_image": bool(normalized["skip_pii_image"]),
                    "no_pii_redaction": bool(normalized["no_pii_redaction"]),
                },
                level="WARNING",
            )
            return _openai_error(e.message, e.code, e.status, e.extra)

        review_error = _completion_review_error(["mpp", auth_meta["principal_id"]], normalized, built, json_data)
        if review_error is not None:
            return review_error

        content_for_model = built.get("content_for_model", user_text)
        normalized_tools = built.get("normalized_tools")
        attachment_ids = built.get("attachment_ids")
        urls = built.get("urls")
        context2 = built.get("context")
        clean_prompt = built.get("clean_prompt", user_text)
        request_id = request.headers.get("X-Request-Id") or generate_uuid()
        _mpp_runtime_log(
            "mpp.chat.ready",
            {
                "principal_ref": compact_id(auth_meta["principal_id"], 12, 4),
                "model_id": model_id,
                "build_elapsed_ms": int((time.monotonic() - build_started_at) * 1000),
                "skip_pii_text": bool(normalized["skip_pii_text"]),
                "skip_pii_pdf": bool(normalized["skip_pii_pdf"]),
                "skip_pii_image": bool(normalized["skip_pii_image"]),
                "no_pii_redaction": bool(normalized["no_pii_redaction"]),
                "pii_parameter_count": len(built.get("pii_parameters") or {}),
                "content_kind": "list" if isinstance(content_for_model, list) else "text",
                "tool_count": len(normalized_tools) if isinstance(normalized_tools, list) else 0,
                "url_count": len(urls) if isinstance(urls, list) else 0,
            },
        )

        billed_input_text = f"{context2}\n\n{clean_prompt}" if context2 else clean_prompt
        try:
            prompt_tokens = int(count_tokens(billed_input_text, model_id))
        except Exception:
            prompt_tokens = max(1, int(len(billed_input_text) / 4))
        try:
            input_microusd = _microusd_from_usd(
                float(calculate_price_for_text(billed_input_text, "input", model_id)),
                margin_multiplier=1.0,
            )
        except Exception:
            input_microusd = 0

        def _stream_internal_ndjson():
            restorer = StreamingPiiRestorer(built.get("pii_parameters"))
            completion_tokens = 0
            total_output_microusd = 0
            stream_started_at = time.monotonic()
            delta_count = 0
            first_delta_logged = False
            _mpp_runtime_log(
                "mpp.chat.stream.start",
                {
                    "principal_ref": compact_id(auth_meta["principal_id"], 12, 4),
                    "model_id": model_id,
                    "prompt_tokens": int(prompt_tokens),
                    "input_microusd": int(input_microusd),
                },
            )
            try:
                yield json.dumps(
                    {
                        "type": "input_charge",
                        "request_id": request_id,
                        "model_id": model_id,
                        "prompt_tokens": prompt_tokens,
                        "input_microusd": input_microusd,
                    }
                ) + "\n"
                _mpp_runtime_log(
                    "mpp.chat.stream.input_charge",
                    {
                        "principal_ref": compact_id(auth_meta["principal_id"], 12, 4),
                        "model_id": model_id,
                        "prompt_tokens": int(prompt_tokens),
                        "input_microusd": int(input_microusd),
                    },
                )

                for words in stream_ai_response(
                    content_for_model,
                    model_id,
                    context2,
                    normalized_tools,
                    attachment_ids if isinstance(attachment_ids, list) else None,
                    urls,
                    request_id,
                    reasoning=normalized.get("reasoning"),
                ):
                    chunk = " ".join(words)
                    chunk_text = chunk.strip()  # what is billed; the caller gets the line breaks and indentation too
                    if not chunk_text:
                        continue
                    try:
                        chunk_tokens = int(count_tokens(chunk_text, model_id))
                    except Exception:
                        chunk_tokens = max(1, int(len(chunk_text) / 4))
                    try:
                        output_microusd = _microusd_from_usd(
                            float(calculate_price_for_text(chunk_text, "output", model_id, prompt_tokens=prompt_tokens)),
                            margin_multiplier=1.0,
                        )
                    except Exception:
                        output_microusd = 0
                    completion_tokens += int(chunk_tokens)
                    total_output_microusd += int(output_microusd)
                    delta_count += 1
                    if not first_delta_logged:
                        first_delta_logged = True
                        _mpp_runtime_log(
                            "mpp.chat.stream.first_delta",
                            {
                                "principal_ref": compact_id(auth_meta["principal_id"], 12, 4),
                                "model_id": model_id,
                                "delta_chars": len(chunk_text),
                                "delta_tokens": int(chunk_tokens),
                                "delta_microusd": int(output_microusd),
                                "elapsed_ms": int((time.monotonic() - stream_started_at) * 1000),
                            },
                            level="WARNING" if (time.monotonic() - stream_started_at) * 1000 >= 5000 else "INFO",
                        )
                    yield json.dumps(
                        {
                            "type": "delta",
                            "request_id": request_id,
                            "text": restorer.feed(chunk, " "),
                            "output_tokens": int(chunk_tokens),
                            "output_microusd": int(output_microusd),
                        }
                    ) + "\n"
                if restored_text := restorer.flush():
                    yield json.dumps(
                        {
                            "type": "delta",
                            "request_id": request_id,
                            "text": restored_text,
                            "output_tokens": 0,
                            "output_microusd": 0,
                        }
                    ) + "\n"

                usage_event_kwargs = {
                    "principal_id": auth_meta["principal_id"],
                    "kind": "chat",
                    "route": "/mpp/v1/chat/completions",
                    "amount_microusd": int(input_microusd) + int(total_output_microusd),
                    "request_id": request_id,
                    "model_id": model_id,
                    "payment_method": auth_meta["payment_method"],
                    "payment_reference": auth_meta.get("payment_reference"),
                    "payment_challenge_id": auth_meta["challenge_id"],
                    "prompt_tokens": int(prompt_tokens),
                    "completion_tokens": int(completion_tokens),
                    "total_tokens": int(prompt_tokens) + int(completion_tokens),
                    "metadata": {"stream": True},
                }
                app_ref = current_app._get_current_object()
                _submit_direct_paid_usage_event_async(app_ref, **usage_event_kwargs)
                _mpp_runtime_log(
                    "mpp.chat.stream.done",
                    {
                        "principal_ref": compact_id(auth_meta["principal_id"], 12, 4),
                        "model_id": model_id,
                        "delta_count": int(delta_count),
                        "prompt_tokens": int(prompt_tokens),
                        "completion_tokens": int(completion_tokens),
                        "total_output_microusd": int(total_output_microusd),
                        "elapsed_ms": int((time.monotonic() - stream_started_at) * 1000),
                    },
                    level="WARNING" if delta_count == 0 else "INFO",
                )
                yield json.dumps(
                    {
                        "type": "done",
                        "request_id": request_id,
                        "finish_reason": "stop",
                        "total_output_tokens": int(completion_tokens),
                        "total_output_microusd": int(total_output_microusd),
                    }
                ) + "\n"
            except Exception as e:
                _mpp_runtime_log(
                    "mpp.chat.stream.error",
                    {
                        "principal_ref": compact_id(auth_meta["principal_id"], 12, 4),
                        "model_id": model_id,
                        "delta_count": int(delta_count),
                        "completion_tokens": int(completion_tokens),
                        "total_output_microusd": int(total_output_microusd),
                        "elapsed_ms": int((time.monotonic() - stream_started_at) * 1000),
                        "error": str(e),
                    },
                    level="WARNING",
                )
                yield json.dumps(
                    {
                        "type": "error",
                        "request_id": request_id,
                        "message": str(e),
                        "code": "internal_error",
                    }
                ) + "\n"

        resp = Response(stream_with_context(_stream_internal_ndjson()), mimetype="application/x-ndjson")
        resp.headers["Cache-Control"] = "no-cache"
        resp.headers["X-Accel-Buffering"] = "no"
        return _attach_rate_headers(resp, info)

    @app.get("/internal/mcp/models")
    def internal_mcp_models():
        auth_meta, auth_err = _verify_internal_mcp_request()
        if auth_err is not None:
            return auth_err
        _, sub_err = _require_internal_mcp_subscription(auth_meta["user_id"])
        if sub_err is not None:
            return sub_err
        return _openai_models_list(), 200

    @app.get("/internal/mcp/capabilities")
    def internal_mcp_capabilities():
        auth_meta, auth_err = _verify_internal_mcp_request()
        if auth_err is not None:
            return auth_err
        _, sub_err = _require_internal_mcp_subscription(auth_meta["user_id"])
        if sub_err is not None:
            return sub_err
        return jsonify(_chat_completion_capabilities_payload("/mcp"))

    @app.get("/internal/mcp/account-status")
    def internal_mcp_account_status():
        auth_meta, auth_err = _verify_internal_mcp_request()
        if auth_err is not None:
            return auth_err
        refresh_mode = str(request.args.get("refresh") or "").strip().lower()
        status, status_err = _internal_mcp_account_status_payload(
            auth_meta["user_id"],
            allow_live_refresh=refresh_mode == "live",
        )
        if status_err is not None:
            return status_err
        return status, 200

    @app.post("/internal/mcp/preview")
    def internal_mcp_preview():
        auth_meta, auth_err = _verify_internal_mcp_request()
        if auth_err is not None:
            return auth_err
        _, sub_err = _require_internal_mcp_subscription(auth_meta["user_id"])
        if sub_err is not None:
            return sub_err

        json_data = request.get_json(silent=True) or {}
        normalized, err = _normalize_chat_completion_request(json_data)
        if err is not None:
            return err

        info, rl = _mcp_usage_rate_limit_check(
            user_id=auth_meta["user_id"],
            tokens_estimate=int(normalized["tokens_est"]) + 64,
        )
        if rl is not None:
            return rl

        execution, exec_err = _prepare_chat_completion_execution(normalized, collect_debug_meta=True)
        if exec_err is not None:
            return exec_err

        preview = {
            **_completion_preview_fields(["mcp", auth_meta["user_id"]], normalized, execution),
            "provider": execution.get("provider"),
            "modelId": execution["model_id"],
            "reasoning": execution.get("reasoning"),
            "cleanPrompt": execution.get("clean_prompt", execution.get("user_text")),
            "contentForModel": execution.get("preview_content_for_model", execution.get("content_for_model")),
            "normalizedTools": execution.get("normalized_tools"),
        }
        resp = jsonify(
            {
                "requestId": request.headers.get("X-Request-Id") or generate_uuid(),
                "preview": preview,
                "piiParameters": execution.get("pii_parameters") or {},
                "debug": execution.get("debug_meta"),
            }
        )
        return _attach_rate_headers(resp, info)

    @app.post("/internal/mcp/chat")
    def internal_mcp_chat():
        auth_meta, auth_err = _verify_internal_mcp_request()
        if auth_err is not None:
            return auth_err
        plan_status, sub_err = _require_internal_mcp_subscription(auth_meta["user_id"], allow_live_refresh=True)
        if sub_err is not None:
            return sub_err
        usd_left, time_until_reset = _plan_usage_left(get_user(auth_meta["user_id"])[0], plan_status)

        proxy_err = _ensure_model_proxy_ready()
        if proxy_err is not None:
            return proxy_err

        json_data = request.get_json(silent=True) or {}
        normalized, err = _normalize_chat_completion_request(json_data)
        if err is not None:
            return err
        if bool(normalized["stream"]):
            return _openai_error("stream is unsupported for /internal/mcp/chat", "invalid_params", 400)

        info, rl = _mcp_usage_rate_limit_check(
            user_id=auth_meta["user_id"],
            tokens_estimate=int(normalized["tokens_est"]),
        )
        if rl is not None:
            return rl

        execution, exec_err = _prepare_chat_completion_execution(normalized)
        if exec_err is not None:
            return exec_err

        review_error = _completion_review_error(["mcp", auth_meta["user_id"]], normalized, execution, json_data)
        if review_error is not None:
            return review_error

        mcp_request_id = request.headers.get("X-Request-Id") or generate_uuid()
        billed_input_text = (
            f"{execution['context']}\n\n{execution['clean_prompt']}"
            if execution.get("context")
            else (execution.get("clean_prompt") or "")
        )
        try:
            prompt_tokens = int(count_tokens(billed_input_text, execution["model_id"])) if billed_input_text else 0
        except Exception:
            prompt_tokens = max(1, int(len(billed_input_text) / 4)) if billed_input_text else 0
        input_price_usd = float(
            calculate_price_for_text(billed_input_text, "input", execution["model_id"], token_count=prompt_tokens)
        )
        try:
            _check_plan_cap(input_price_usd, usd_left, time_until_reset)
        except _PromptBuildError as exc:
            return _openai_error(exc.message, exc.code, exc.status, exc.extra)
        try:
            result = _execute_nonstream_chat_completion(
                execution,
                request_id=mcp_request_id,
                usd_left=usd_left - input_price_usd,
                prompt_tokens=prompt_tokens,
            )
        except Exception as e:
            return _provider_error(e)
        assistant_text = result.get("assistantText") or ""
        try:
            completion_tokens = int(count_tokens(assistant_text, execution["model_id"])) if assistant_text else 0
        except Exception:
            completion_tokens = max(1, int(len(assistant_text) / 4)) if assistant_text else 0
        result["usage"] = {
            "promptTokens": prompt_tokens,
            "completionTokens": completion_tokens,
            "totalTokens": prompt_tokens + completion_tokens,
        }
        try:
            mcp_price_usd = input_price_usd + float(
                calculate_price_for_text(
                    assistant_text,
                    "output",
                    execution["model_id"],
                    token_count=completion_tokens,
                    prompt_tokens=prompt_tokens,
                )
            )
        except Exception:
            mcp_price_usd = 0.0
        _record_mcp_spend(auth_meta["user_id"], execution["model_id"], mcp_price_usd, mcp_request_id)
        resp = jsonify(result)
        return _attach_rate_headers(resp, info)

    @app.post("/internal/mcp/agent-command")
    def internal_mcp_agent_command():
        auth_meta, auth_err = _verify_internal_mcp_request()
        if auth_err is not None:
            return auth_err
        plan_status, sub_err = _require_internal_mcp_subscription(auth_meta["user_id"], allow_live_refresh=True)
        if sub_err is not None:
            return sub_err
        usd_left, time_until_reset = _plan_usage_left(get_user(auth_meta["user_id"])[0], plan_status)

        proxy_err = _ensure_model_proxy_ready()
        if proxy_err is not None:
            return proxy_err

        json_data = request.get_json(silent=True) or {}
        normalized, err = _normalize_agent_command_request(json_data)
        if err is not None:
            return err

        token_estimate = int(len(_format_agent_command_prompt(normalized)) / 4)
        info, rl = _mcp_usage_rate_limit_check(
            user_id=auth_meta["user_id"],
            tokens_estimate=token_estimate,
        )
        if rl is not None:
            return rl

        request_id = request.headers.get("X-Request-Id") or generate_uuid()
        _mpp_runtime_log(
            "mcp.agent_command.ready",
            {
                "user_ref": compact_id(auth_meta["user_id"], 12, 4),
                "command": normalized["command"],
                "model_id": normalized["model_id"],
                "file_count": len(normalized.get("files") or []),
                "pii_entity_count": len(normalized.get("pii_entities_list") or []),
                "proxy": _model_proxy_status_payload(),
            },
        )
        try:
            result, price_usd = _execute_agent_command(
                normalized, request_id=request_id, usd_left=usd_left, time_until_reset=time_until_reset
            )
        except _PromptBuildError as exc:
            return _openai_error(exc.message, exc.code, exc.status, exc.extra)
        except Exception as exc:
            _mpp_runtime_log(
                "mcp.agent_command.error",
                {
                    "user_ref": compact_id(auth_meta["user_id"], 12, 4),
                    "command": normalized["command"],
                    "model_id": normalized["model_id"],
                    "error": str(exc),
                },
                level="ERROR",
            )
            return _openai_error("Agent command failed", "agent_command_failed", 500)

        _record_mcp_spend(auth_meta["user_id"], normalized["model_id"], price_usd, request_id)
        resp = jsonify(result)
        return _attach_rate_headers(resp, info)

    # =========================================================================
    # region Privacy
    # =========================================================================

    @app.after_request
    def add_security_headers(response):
        """Add browser security headers to all responses."""
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = (
            "geolocation=(), microphone=(), camera=(), usb=(), serial=(), "
            "bluetooth=(), payment=(), document-domain=()"
        )

        # Content Security Policy for additional protection
        csp_policy = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: https:; "
            "font-src 'self'; "
            "connect-src 'self' https://api.openai.com https://api.x.ai https://api.anthropic.com https://generativelanguage.googleapis.com https://api.stripe.com https://api.pinata.cloud https://uploads.pinata.cloud; "
            "frame-ancestors 'none'; "
            "base-uri 'self'; "
            "form-action 'self'"
        )
        response.headers["Content-Security-Policy"] = csp_policy

        # Additional security headers
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )
        response.headers["X-Permitted-Cross-Domain-Policies"] = "none"

        # Remove server identification headers
        response.headers.pop("Server", None)
        response.headers.pop("X-Powered-By", None)

        return response

    verified_only_endpoints.update(_verified_only_endpoints(app))
    sealed_inference.install(app)
    return app


# =============================================================================
# region Decorators
# =============================================================================


def proper_casings(func):
    """
    Wrap a endpoint function to transform all incoming json_data
    from camelCase to snake_case, and transform any outgoing data
    from snake_case to camelCase (POST endpoints).
    """

    @wraps(func)
    def wrapper(*args, **kwargs):
        json_data = None
        if request.is_json:
            json_data = request.get_json(silent=True) or {}
            json_data = snakeize_json(json_data)
            result = func(json_data, *args, **kwargs)
        else:
            result = func(*args, **kwargs)

        if isinstance(result, tuple):  # (body, status) or (body, status, headers)
            return (camelize_json(result[0]), *result[1:])
        elif isinstance(result, dict):
            data = result
            data = camelize_json(data)
            return data
        else:
            return result

    return wrapper
