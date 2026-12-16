from dataclasses import dataclass, field
import logging
import os
from pathlib import Path

from dotenv import load_dotenv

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
        logger.warning("Invalid EDGEMASON_SCAN_WORKERS=%r; falling back to default", raw)
        return None
    if val < 1:
        logger.warning("Invalid EDGEMASON_SCAN_WORKERS=%r (< 1); falling back to default", raw)
        return None
    return val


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
    )
