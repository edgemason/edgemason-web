"""Which database the tests may empty: the one in TEST_DATABASE_URL, and no other."""

from collections.abc import Mapping
import os
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import make_url

SERVER_DIR = Path(__file__).resolve().parents[1]
ENV_TEST_FILE = SERVER_DIR / ".env.test"
# The files the app itself reads its DATABASE_URL from.
APP_ENV_FILES = (SERVER_DIR / ".env", SERVER_DIR.parent / ".env")
# The tests point DATABASE_URL at the test database, so the app's own value is
# kept here for the test runs that they start.
APP_URL_KEPT = "EDGEMASON_APP_DATABASE_URL"
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
# Query settings that send the connection somewhere else than the host in the address.
REDIRECTING = ("host", "dsn", "service", "servicefile")
HOW_TO = (
    "The tests empty the database they are given, so name one that holds nothing\n"
    "you need, in the environment or in server/.env.test. For the local one\n"
    "(`mise run db:up` starts it):\n"
    "  TEST_DATABASE_URL=postgresql+asyncpg://edgemason:edgemason@localhost:5433/edgemason"
)


class NoTestDatabase(Exception):
    pass


def choose_test_database(environ: Mapping[str, str], env_file: Path) -> str:
    """TEST_DATABASE_URL from the environment, else from the file. Never DATABASE_URL."""
    if "TEST_DATABASE_URL" in environ:
        url = environ["TEST_DATABASE_URL"]
    else:
        url = dotenv_values(env_file).get("TEST_DATABASE_URL")
    if not url:
        raise NoTestDatabase(f"TEST_DATABASE_URL is not set.\n{HOW_TO}")
    return url


def app_database_urls() -> list[str]:
    """Every address the app is configured with, whichever of them would win."""
    own = os.environ.get(APP_URL_KEPT, os.environ.get("DATABASE_URL"))
    in_files = [dotenv_values(file).get("DATABASE_URL") for file in APP_ENV_FILES]
    return [url for url in [own, *in_files] if url]


def _server(host: str) -> str:
    # Neon reaches one database server directly and through its "-pooler" name.
    return host.lower().replace("-pooler.", ".")


def require_test_database(url: str, app_urls: list[str]) -> None:
    """Raise unless the address is clear and is not the app's remote server.

    Never shows a password. A database on this machine may be the app's own.
    """
    try:
        parsed = make_url(url)
    except Exception:
        # The parser's own message quotes the whole address.
        raise NoTestDatabase(f"TEST_DATABASE_URL cannot be read.\n{HOW_TO}") from None
    redirect = next((key for key in REDIRECTING if key in parsed.query), None)
    if redirect:
        problem = f"TEST_DATABASE_URL sets '{redirect}' in its query, which can point anywhere"
    elif not parsed.host:
        problem = "TEST_DATABASE_URL names no host"
    elif parsed.host not in LOCAL_HOSTS and _server(parsed.host) in _app_servers(app_urls):
        problem = f"TEST_DATABASE_URL is on {parsed.host}, the server the app's DATABASE_URL uses"
    else:
        return
    raise NoTestDatabase(f"{problem}.\n{HOW_TO}")


def _app_servers(app_urls: list[str]) -> set[str]:
    servers = set()
    for url in app_urls:
        try:
            host = make_url(url).host
        except Exception:
            raise NoTestDatabase("The app's DATABASE_URL cannot be read, so it cannot be compared.") from None
        if host:
            servers.add(_server(host))
    return servers
