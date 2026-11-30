from fastapi import APIRouter, Depends, HTTPException, status
import secrets
import string
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.models.org import Group, GroupMember, Course, CourseMember
from sqlalchemy import select
from app.schemas.auth import (
    RegisterRequest,
    RegisterResponse,
    LoginRequest,
    TokenResponse,
)
from app.core.security import (
    hash_password,
    verify_password,
    create_access_token,
)


router = APIRouter(prefix="/auth", tags=["Auth"])


# ---------------- REGISTER ----------------

@router.post("/register/{role}", response_model=RegisterResponse)
async def register_user(
    role: str,
    data: RegisterRequest,
    db: AsyncSession = Depends(get_db),
):
    if role not in ["teacher", "student"]:
        raise HTTPException(status_code=400, detail="Invalid role")
    if role == "teacher":
        raise HTTPException(status_code=403, detail="Преподавательские аккаунты создаются администратором")

    result = await db.execute(select(User).where(User.email == data.email))
    existing_user = result.scalar_one_or_none()

    if existing_user:
        raise HTTPException(status_code=400, detail="Email already registered")

    generated_password = data.password or (
        secrets.choice(string.ascii_lowercase) + secrets.choice(string.ascii_uppercase)
        + secrets.choice(string.digits) + secrets.choice("!@#$%*-_")
        + ''.join(secrets.choice(string.ascii_letters + string.digits + '!@#$%*-_') for _ in range(12))
    )
    user = User(
        email=data.email,
        hashed_password=hash_password(generated_password),
        role=role,
        full_name=(data.full_name or "").strip() or None,
        demo_password=generated_password if not data.password else None,
    )

    db.add(user)
    await db.commit()
    await db.refresh(user)

    if data.invite_code:
        group = (await db.execute(select(Group).where(
            Group.invite_code == data.invite_code.strip().upper(), Group.is_active.is_(True)))).scalar_one_or_none()
        if group is None:
            await db.delete(user)
            await db.commit()
            raise HTTPException(status_code=404, detail="Код группы не найден")
        db.add(GroupMember(group_id=group.id, user_id=user.id))
        courses = (await db.execute(select(Course).where(Course.group_id == group.id))).scalars().all()
        for course in courses:
            db.add(CourseMember(course_id=course.id, user_id=user.id))
        await db.commit()

    return RegisterResponse(
        id=str(user.id),
        email=user.email,
        role=user.role,
        full_name=user.full_name,
        generated_password=generated_password if not data.password else None,
    )


# ---------------- LOGIN ----------------

@router.post("/login", response_model=TokenResponse)
async def login_user(
    data: LoginRequest,
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(User).where(User.email == data.email))
    user = result.scalar_one_or_none()

    if not user or not user.is_active or not verify_password(data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    access_token = create_access_token(
        data={"sub": str(user.id), "role": user.role}
    )

    return TokenResponse(
        access_token=access_token,
    )


# ---------------- PROTECTED TEST ----------------

@router.get("/me")
async def get_me(current_user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    user = await db.get(User, int(current_user["sub"]))
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="Account is unavailable")
    return {**current_user, "id": user.id, "email": user.email, "full_name": user.full_name, "role": user.role}
