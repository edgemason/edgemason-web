import secrets

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User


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
        .returning(User)
    )
    result = await db.execute(stmt)
    user = result.scalar_one()
    await db.commit()
    await db.refresh(user)
    return user
