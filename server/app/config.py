import os
from dataclasses import dataclass
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCHEMA_PATH = REPO_ROOT / "contracts" / "capability-report.v1.schema.json"


@dataclass(frozen=True)
class Settings:
    database_url: str
    public_base_url: str
    schema_path: Path
    artifact_dir: Path


def _resolve_artifact_dir(raw: str | None) -> Path:
    if not raw:
        return REPO_ROOT / "artifacts"
    p = Path(raw)
    if not p.is_absolute():
        return (REPO_ROOT / p).resolve()
    return p


def get_settings() -> Settings:
    return Settings(
        database_url=os.environ.get(
            "DATABASE_URL",
            "postgresql+asyncpg://edgemason:edgemason@localhost:5433/edgemason",
        ),
        public_base_url=os.environ.get("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/"),
        schema_path=Path(os.environ.get("CAPABILITY_SCHEMA_PATH", str(DEFAULT_SCHEMA_PATH))),
        artifact_dir=_resolve_artifact_dir(os.environ.get("ARTIFACT_DIR")),
    )
