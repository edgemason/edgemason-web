"""The guard against emptying a real database (spec P11 D8)."""

from sqlalchemy import make_url

LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
# Query settings that send the connection somewhere else than the host in the address.
REDIRECTING = ("host", "dsn", "service", "servicefile")
HOW_TO = (
    "The tests empty the database they are given. Set a local one, for example:\n"
    "  DATABASE_URL=postgresql+asyncpg://edgemason:edgemason@localhost:5433/edgemason\n"
    "It overrides the value in server/.env. `mise run db:up` starts that database."
)


class NotLocalDatabase(Exception):
    pass


def require_local_database(database_url: str) -> None:
    """Raise unless the address names this machine. Never shows the password."""
    try:
        url = make_url(database_url)
    except Exception:
        # The parser's own message quotes the whole address.
        raise NotLocalDatabase(f"DATABASE_URL cannot be read.\n{HOW_TO}") from None
    redirect = next((key for key in REDIRECTING if key in url.query), None)
    if redirect:
        problem = f"DATABASE_URL sets '{redirect}' in its query, which can point anywhere"
    elif url.host not in LOCAL_HOSTS:
        problem = f"The database host {url.host or '(none)'} is not on this machine"
    else:
        return
    raise NotLocalDatabase(f"{problem}.\n{HOW_TO}")
