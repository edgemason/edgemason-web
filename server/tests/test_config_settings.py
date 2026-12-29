from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import re

from httpx import AsyncClient
import pytest

from app.config import get_settings
from app.main import create_app
from tests.conftest import pair_device

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_APP_DIR = REPO_ROOT / "server" / "app"
ENV_EXAMPLE = REPO_ROOT / ".env.example"
WEB_DIR = REPO_ROOT / "web"
WEB_ENV_EXAMPLE = WEB_DIR / ".env.example"

_NEW_VARS = (
    "EDGEMASON_MAX_MODEL_UPLOAD_MB",
    "EDGEMASON_MAX_DATASET_UPLOAD_MB",
    "EDGEMASON_MULTIPART_OVERHEAD_MB",
    "EDGEMASON_HEALTHZ_DB_TIMEOUT_S",
    "EDGEMASON_PAIR_CODE_TTL_S",
    "EDGEMASON_PAIR_POLL_INTERVAL_S",
    "EDGEMASON_MAX_REPORT_KB",
    "EDGEMASON_UNUSED_UPLOAD_TTL_HOURS",
    "WEB_BASE_URL",
    "PUBLIC_BASE_URL",
)

_ALLOWED_CLERK_WEB_ENV = {
    "NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY",
    "CLERK_SECRET_KEY",
    "NEXT_PUBLIC_CLERK_SIGN_IN_URL",
    "NEXT_PUBLIC_CLERK_SIGN_UP_URL",
    "NEXT_PUBLIC_CLERK_SIGN_IN_FALLBACK_REDIRECT_URL",
    "NEXT_PUBLIC_CLERK_SIGN_UP_FALLBACK_REDIRECT_URL",
}


def test_s1_defaults_match_original_values(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _NEW_VARS:
        monkeypatch.delenv(name, raising=False)
    cfg = get_settings()
    assert cfg.max_model_upload_bytes == 500 * 1024 * 1024
    assert cfg.multipart_overhead_bytes == 1 * 1024 * 1024
    assert cfg.healthz_db_timeout_s == 2.0
    assert cfg.pair_code_ttl_s == 600
    assert cfg.pair_poll_interval_s == 5
    assert cfg.max_report_bytes == 64 * 1024
    assert cfg.unused_upload_ttl_hours == 24
    assert cfg.web_base_url == "http://localhost:3000"


def test_s2_max_model_upload_mb_and_overhead_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EDGEMASON_MAX_MODEL_UPLOAD_MB", "1")
    monkeypatch.setenv("EDGEMASON_MULTIPART_OVERHEAD_MB", "3")
    cfg = get_settings()
    assert cfg.max_model_upload_bytes == 1 * 1024 * 1024
    assert cfg.multipart_overhead_bytes == 3 * 1024 * 1024


@pytest.mark.asyncio
async def test_s3_max_report_kb_override_rejects_oversized_report(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EDGEMASON_MAX_REPORT_KB", "1")
    cfg = get_settings()
    assert cfg.max_report_bytes == 1024
    app_instance.state.settings = replace(
        app_instance.state.settings,
        max_report_bytes=cfg.max_report_bytes,
    )

    device_id, token = await pair_device(client, "alice_s3")
    big_payload = '{"pad": "' + ("a" * 2048) + '"}'
    resp = await client.post(
        f"/api/v1/devices/{device_id}/reports",
        content=big_payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    assert resp.status_code == 413


@pytest.mark.asyncio
async def test_s4_pair_code_ttl_and_poll_interval_overrides(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EDGEMASON_PAIR_CODE_TTL_S", "60")
    monkeypatch.setenv("EDGEMASON_PAIR_POLL_INTERVAL_S", "7")
    cfg = get_settings()
    assert cfg.pair_code_ttl_s == 60
    assert cfg.pair_poll_interval_s == 7
    app_instance.state.settings = replace(
        app_instance.state.settings,
        pair_code_ttl_s=cfg.pair_code_ttl_s,
        pair_poll_interval_s=cfg.pair_poll_interval_s,
    )

    resp = await client.post("/api/v1/device/code")
    assert resp.status_code == 200
    body = resp.json()
    assert body["expires_in"] == 60
    assert body["interval"] == 7


def test_s5_invalid_values_fall_back_and_warn(
    capture_json_logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    for bad in ("abc", "0", "-5"):
        capture_json_logs.clear()
        monkeypatch.setenv("EDGEMASON_MAX_MODEL_UPLOAD_MB", bad)
        monkeypatch.setenv("EDGEMASON_HEALTHZ_DB_TIMEOUT_S", bad)
        cfg = get_settings()
        assert cfg.max_model_upload_bytes == 500 * 1024 * 1024
        assert cfg.healthz_db_timeout_s == 2.0
        settings_warned = {e.get("setting") for e in capture_json_logs.events("config_invalid")}
        assert "EDGEMASON_MAX_MODEL_UPLOAD_MB" in settings_warned
        assert "EDGEMASON_HEALTHZ_DB_TIMEOUT_S" in settings_warned

    monkeypatch.delenv("EDGEMASON_MAX_MODEL_UPLOAD_MB", raising=False)
    monkeypatch.delenv("EDGEMASON_HEALTHZ_DB_TIMEOUT_S", raising=False)

    # Poll interval below SLOW_DOWN_WINDOW_SECONDS + 1 (3) -> default 5 + warning
    capture_json_logs.clear()
    monkeypatch.setenv("EDGEMASON_PAIR_POLL_INTERVAL_S", "2")
    cfg2 = get_settings()
    assert cfg2.pair_poll_interval_s == 5
    assert any(
        e.get("setting") == "EDGEMASON_PAIR_POLL_INTERVAL_S"
        for e in capture_json_logs.events("config_invalid")
    )


@pytest.mark.asyncio
async def test_s6_web_base_url_sets_verification_uri(
    client: AsyncClient, app_instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WEB_BASE_URL", raising=False)
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    default_cfg = get_settings()
    assert default_cfg.web_base_url == "http://localhost:3000"

    app_instance.state.settings = replace(
        app_instance.state.settings,
        web_base_url="https://edgemason.example.com",
    )
    resp = await client.post("/api/v1/device/code")
    assert resp.status_code == 200
    assert resp.json()["verification_uri"] == "https://edgemason.example.com/pair"


def test_s7_public_base_url_fallback_and_deprecation_warning(
    capture_json_logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WEB_BASE_URL", raising=False)
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://legacy.local:3000/")
    capture_json_logs.clear()
    cfg1 = get_settings()
    assert cfg1.web_base_url == "http://legacy.local:3000"
    assert any(
        e.get("setting") == "PUBLIC_BASE_URL"
        and "deprecated" in (e.get("msg") or "").lower()
        for e in capture_json_logs.events("config_invalid")
    )

    monkeypatch.setenv("WEB_BASE_URL", "http://modern.local:3000/")
    capture_json_logs.clear()
    cfg2 = get_settings()
    assert cfg2.web_base_url == "http://modern.local:3000"
    assert any(
        e.get("setting") == "PUBLIC_BASE_URL"
        for e in capture_json_logs.events("config_invalid")
    )


def test_s8_every_env_var_documented_and_vice_versa() -> None:
    # 1. Server env vars
    code_vars: set[str] = set()
    env_pat = re.compile(
        r"""(?:os\.environ\.get\(\s*|os\.environ\[\s*|os\.getenv\(\s*|_parse_(?:pos_int|pos_float|bool|choice)\(\s*)["']([A-Z0-9_]+)["']"""
    )
    for py_file in SERVER_APP_DIR.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        code_vars.update(env_pat.findall(text))

    example_vars: set[str] = set()
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        example_vars.add(stripped.split("=", 1)[0].strip())

    deprecated_server_vars = {"PUBLIC_BASE_URL"}
    missing_from_example = (code_vars - deprecated_server_vars) - example_vars
    extra_in_example = example_vars - code_vars
    assert missing_from_example == set(), f"Server env vars missing from .env.example: {missing_from_example}"
    assert extra_in_example == set(), f"Unused env vars in .env.example: {extra_in_example}"

    # 2. Web env vars
    assert WEB_ENV_EXAMPLE.exists(), "web/.env.example is missing"
    web_code_vars: set[str] = set()
    web_pat = re.compile(r"process\.env\.([A-Z0-9_]+)")
    for f in [WEB_DIR / "next.config.mjs", *(WEB_DIR / "src").rglob("*")]:
        if f.is_file():
            web_code_vars.update(web_pat.findall(f.read_text(encoding="utf-8")))

    web_example_vars: set[str] = set()
    for line in WEB_ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        web_example_vars.add(stripped.split("=", 1)[0].strip())

    missing_web = web_code_vars - web_example_vars
    extra_web = web_example_vars - (web_code_vars | _ALLOWED_CLERK_WEB_ENV)
    assert missing_web == set(), f"Web env vars missing from web/.env.example: {missing_web}"
    assert extra_web == set(), f"Unknown env vars in web/.env.example: {extra_web}"


_S3_ENV = {
    "EDGEMASON_S3_ENDPOINT_URL": "http://127.0.0.1:1",
    "EDGEMASON_S3_BUCKET": "a-bucket",
    "EDGEMASON_S3_REGION": "us-east-1",
    "EDGEMASON_S3_ACCESS_KEY_ID": "made-up-key-id",
    "EDGEMASON_S3_SECRET_ACCESS_KEY": "made-up-secret",
}


def _set_s3(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_BACKEND", "s3")
    for name, value in _S3_ENV.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize("value", [None, "", "local", " Local "])
def test_job_files_are_local_unless_set_otherwise(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    if value is not None:
        monkeypatch.setenv("STORAGE_BACKEND", value)

    assert get_settings().storage_backend == "local"


def test_an_unknown_storage_backend_stops_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_BACKEND", "s4")

    with pytest.raises(ValueError, match="STORAGE_BACKEND"):
        create_app()


@pytest.mark.parametrize("missing", sorted(_S3_ENV))
def test_s3_with_a_missing_setting_stops_startup_and_names_it(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    _set_s3(monkeypatch)
    monkeypatch.setenv(missing, "  ")

    with pytest.raises(ValueError) as refusal:
        create_app()

    assert missing in str(refusal.value)
    assert "made-up-secret" not in str(refusal.value)


def test_the_s3_secret_is_not_in_the_printed_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_s3(monkeypatch)

    cfg = get_settings()

    assert cfg.s3_bucket == "a-bucket"
    for printed in (str(cfg), repr(cfg)):
        assert "made-up-secret" not in printed
