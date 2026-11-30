"""Create the first administrator (there is no public way to get this role).

Usage:  ADMIN_EMAIL=a@b.c ADMIN_PASSWORD='long-password' python -m scripts.create_admin
"""
import asyncio
import os
import sys

from sqlalchemy import select

from app.core.security import hash_password
from app.db.session import AsyncSessionLocal
from app.models.user import User


async def main():
    email, password = os.getenv("ADMIN_EMAIL"), os.getenv("ADMIN_PASSWORD")
    if not email or not password or len(password) < 10:
        sys.exit("Set ADMIN_EMAIL and ADMIN_PASSWORD (min 10 chars) in the environment.")
    async with AsyncSessionLocal() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if user:
            user.role, user.is_active = "admin", True
            print(f"Existing user {email} promoted to admin.")
        else:
            db.add(User(email=email, role="admin", full_name=os.getenv("ADMIN_NAME"),
                        hashed_password=hash_password(password)))
            print(f"Admin {email} created.")
        await db.commit()


if __name__ == "__main__":
    asyncio.run(main())
