from dataclasses import dataclass, field
from ipaddress import IPv4Network, IPv6Network, ip_network
import logging
import os
from pathlib import Path

from dotenv import load_dotenv

from app.logs import log_event

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCHEMA_PATH = REPO_ROOT / "contracts" / "capability-report.v1.schema.json"

# Load server/.env first, then repo-root .env without overriding already-set env vars.
load_dotenv(SERVER_ROOT / ".env", override=False)
load_dotenv(REPO_ROOT / ".env", override=False)


def _mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 7:
        return "***"
    return f"{value[:7]}..."


def _parse_csv(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    items = [part.strip() for part in raw.split(",") if part.strip()]
    return items or None


@dataclass(frozen=True)
class Settings:
    database_url: str
    public_base_url: str
    schema_path: Path
    artifact_dir: Path
    clerk_secret_key: str = field(default="", repr=False)
    clerk_publishable_key: str = ""
    clerk_frontend_api: str = ""
    clerk_authorized_parties: list[str] | None = None
    scan_workers: int | None = None
    rate_limit_enabled: bool = True
    trusted_proxies: tuple[IPv4Network | IPv6Network, ...] = ()
    rl_max_keys: int = 100_000
    rl_device_code_per_hour: int = 10
    rl_device_token_per_min: int = 60
    rl_pair_failed_per_min: int = 5
    rl_pair_failed_global_per_min: int = 100
    rl_work_per_min: int = 6
    rl_uploads_per_day: int = 15
    rl_healthz_per_min: int = 60
    quota_unused_uploads: int = 2
    quota_active_jobs: int = 2
    quota_jobs_per_day: int = 15
    log_format: str = "json"
    log_level: str = "INFO"

    def __str__(self) -> str:
        return (
            f"Settings(database_url={self.database_url!r}, "
            f"public_base_url={self.public_base_url!r}, "
            f"clerk_secret_key={_mask_secret(self.clerk_secret_key)!r}, "
            f"clerk_frontend_api={self.clerk_frontend_api!r})"
        )


def _resolve_artifact_dir(raw: str | None) -> Path:
    if not raw:
        return REPO_ROOT / "artifacts"
    p = Path(raw)
    if not p.is_absolute():
        return (REPO_ROOT / p).resolve()
    return p


def _parse_scan_workers(raw: str | None) -> int | None:
    if raw is None:
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        val = int(stripped)
    except ValueError:
        log_event(
            logger,
            logging.WARNING,
            "config_invalid",
            f"Invalid EDGEMASON_SCAN_WORKERS={raw!r}; falling back to default",
            setting="EDGEMASON_SCAN_WORKERS",
            fallback="default",
            value=str(raw)[:50],
        )
        return None
    if val < 1:
        log_event(
            logger,
            logging.WARNING,
            "config_invalid",
            f"Invalid EDGEMASON_SCAN_WORKERS={raw!r} (< 1); falling back to default",
            setting="EDGEMASON_SCAN_WORKERS",
            fallback="default",
            value=str(raw)[:50],
        )
        return None
    return val


def _parse_bool(name: str, raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    val = raw.strip().lower()
    if val in ("true", "1", "yes"):
        return True
    if val in ("false", "0", "no"):
        return False
    log_event(
        logger,
        logging.WARNING,
        "config_invalid",
        f"Invalid {name}={raw!r}; falling back to {default}",
        setting=name,
        fallback=default,
        value=str(raw)[:50],
    )
    return default


def _parse_pos_int(name: str, raw: str | None, default: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        val = int(raw.strip())
    except ValueError:
        log_event(
            logger,
            logging.WARNING,
            "config_invalid",
            f"Invalid {name}={raw!r}; falling back to {default}",
            setting=name,
            fallback=default,
            value=str(raw)[:50],
        )
        return default
    if val < 1:
        log_event(
            logger,
            logging.WARNING,
            "config_invalid",
            f"Invalid {name}={raw!r} (< 1); falling back to {default}",
            setting=name,
            fallback=default,
            value=str(raw)[:50],
        )
        return default
    return val


def _parse_trusted_proxies(raw: str | None) -> tuple[IPv4Network | IPv6Network, ...]:
    if not raw or not raw.strip():
        return ()
    nets: list[IPv4Network | IPv6Network] = []
    for part in raw.split(","):
        item = part.strip()
        if not item:
            continue
        try:
            nets.append(ip_network(item, strict=False))
        except ValueError:
            log_event(
                logger,
                logging.WARNING,
                "config_invalid",
                f"Invalid EDGEMASON_TRUSTED_PROXIES entry {item!r}; ignoring",
                setting="EDGEMASON_TRUSTED_PROXIES",
                fallback="ignore",
                value=item[:50],
            )
    return tuple(nets)


def _parse_choice(name: str, raw: str | None, valid: tuple[str, ...], default: str) -> str:
    if raw is None or not raw.strip():
        return default
    val = raw.strip().lower()
    for opt in valid:
        if val == opt.lower():
            return opt
    log_event(
        logger,
        logging.WARNING,
        "config_invalid",
        f"Invalid {name}={raw[:50]!r}; falling back to {default}",
        setting=name,
        fallback=default,
    )
    return default


def get_settings() -> Settings:
    return Settings(
        database_url=os.environ.get(
            "DATABASE_URL",
            "postgresql+asyncpg://edgemason:edgemason@localhost:5433/edgemason",
        ),
        public_base_url=os.environ.get("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/"),
        schema_path=Path(os.environ.get("CAPABILITY_SCHEMA_PATH", str(DEFAULT_SCHEMA_PATH))),
        artifact_dir=_resolve_artifact_dir(os.environ.get("ARTIFACT_DIR")),
        clerk_secret_key=os.environ.get("CLERK_SECRET_KEY", "").strip(),
        clerk_publishable_key=os.environ.get("CLERK_PUBLISHABLE_KEY", "").strip(),
        clerk_frontend_api=os.environ.get("CLERK_FRONTEND_API", "").strip().rstrip("/"),
        clerk_authorized_parties=_parse_csv(os.environ.get("CLERK_AUTHORIZED_PARTIES")),
        scan_workers=_parse_scan_workers(os.environ.get("EDGEMASON_SCAN_WORKERS")),
        rate_limit_enabled=_parse_bool(
            "EDGEMASON_RATE_LIMIT_ENABLED", os.environ.get("EDGEMASON_RATE_LIMIT_ENABLED"), True
        ),
        trusted_proxies=_parse_trusted_proxies(os.environ.get("EDGEMASON_TRUSTED_PROXIES")),
        rl_max_keys=_parse_pos_int("EDGEMASON_RL_MAX_KEYS", os.environ.get("EDGEMASON_RL_MAX_KEYS"), 100_000),
        rl_device_code_per_hour=_parse_pos_int(
            "EDGEMASON_RL_DEVICE_CODE_PER_HOUR", os.environ.get("EDGEMASON_RL_DEVICE_CODE_PER_HOUR"), 10
        ),
        rl_device_token_per_min=_parse_pos_int(
            "EDGEMASON_RL_DEVICE_TOKEN_PER_MIN", os.environ.get("EDGEMASON_RL_DEVICE_TOKEN_PER_MIN"), 60
        ),
        rl_pair_failed_per_min=_parse_pos_int(
            "EDGEMASON_RL_PAIR_FAILED_PER_MIN", os.environ.get("EDGEMASON_RL_PAIR_FAILED_PER_MIN"), 5
        ),
        rl_pair_failed_global_per_min=_parse_pos_int(
            "EDGEMASON_RL_PAIR_FAILED_GLOBAL_PER_MIN",
            os.environ.get("EDGEMASON_RL_PAIR_FAILED_GLOBAL_PER_MIN"),
            100,
        ),
        rl_work_per_min=_parse_pos_int("EDGEMASON_RL_WORK_PER_MIN", os.environ.get("EDGEMASON_RL_WORK_PER_MIN"), 6),
        rl_uploads_per_day=_parse_pos_int(
            "EDGEMASON_RL_UPLOADS_PER_DAY", os.environ.get("EDGEMASON_RL_UPLOADS_PER_DAY"), 15
        ),
        rl_healthz_per_min=_parse_pos_int(
            "EDGEMASON_RL_HEALTHZ_PER_MIN", os.environ.get("EDGEMASON_RL_HEALTHZ_PER_MIN"), 60
        ),
        quota_unused_uploads=_parse_pos_int(
            "EDGEMASON_QUOTA_UNUSED_UPLOADS", os.environ.get("EDGEMASON_QUOTA_UNUSED_UPLOADS"), 2
        ),
        quota_active_jobs=_parse_pos_int(
            "EDGEMASON_QUOTA_ACTIVE_JOBS", os.environ.get("EDGEMASON_QUOTA_ACTIVE_JOBS"), 2
        ),
        quota_jobs_per_day=_parse_pos_int(
            "EDGEMASON_QUOTA_JOBS_PER_DAY", os.environ.get("EDGEMASON_QUOTA_JOBS_PER_DAY"), 15
        ),
        log_format=_parse_choice(
            "EDGEMASON_LOG_FORMAT", os.environ.get("EDGEMASON_LOG_FORMAT"), ("json", "text"), "json"
        ),
        log_level=_parse_choice(
            "EDGEMASON_LOG_LEVEL",
            os.environ.get("EDGEMASON_LOG_LEVEL"),
            ("DEBUG", "INFO", "WARNING", "ERROR"),
            "INFO",
        ),
    )
