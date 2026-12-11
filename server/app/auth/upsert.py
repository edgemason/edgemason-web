import secrets

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User


async def upsert_user(
    db: AsyncSession,
    *,
    clerk_user_id: str,
    email: str,
    email_verified: bool,
) -> User:
    result = await db.execute(
        select(User).where(User.clerk_user_id == clerk_user_id)
    )
    user = result.scalar_one_or_none()
    if user is None:
        user = User(
            clerk_user_id=clerk_user_id,
            email=email,
            email_verified=email_verified,
            account_salt=secrets.token_bytes(32),
        )
        db.add(user)
        await db.flush()
    else:
        if user.email != email:
            user.email = email
        if user.email_verified != email_verified:
            user.email_verified = email_verified
    await db.commit()
    await db.refresh(user)
    return user
