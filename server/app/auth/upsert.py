import logging
import secrets

from sqlalchemy import literal_column
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.logs import log_event
from app.models import User

logger = logging.getLogger(__name__)


async def upsert_user(
    db: AsyncSession,
    *,
    clerk_user_id: str,
    email: str,
    email_verified: bool,
) -> User:
    stmt = (
        pg_insert(User)
        .values(
            clerk_user_id=clerk_user_id,
            email=email,
            email_verified=email_verified,
            account_salt=secrets.token_bytes(32),
        )
        .on_conflict_do_update(
            index_elements=[User.clerk_user_id],
            set_={
                "email": email,
                "email_verified": email_verified,
            },
        )
        .returning(User, literal_column("(xmax = 0)").label("inserted"))
    )
    result = await db.execute(stmt)
    row = result.one()
    user, inserted = row[0], bool(row[1])
    await db.commit()
    await db.refresh(user)
    if inserted:
        log_event(logger, logging.INFO, "user_first_signin", "First user sign-in", user_id=user.id)
    return user
