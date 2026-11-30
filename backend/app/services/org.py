import secrets
from fastapi import HTTPException
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.org import Group, GroupMember, Course, CourseMember


async def new_invite_code(db: AsyncSession) -> str:
    for _ in range(10):
        code = secrets.token_hex(4).upper()
        if not (await db.execute(select(Group.id).where(Group.invite_code == code))).first():
            return code
    raise HTTPException(status_code=500, detail="Could not generate invite code")


async def get_group_or_404(db: AsyncSession, group_id: int) -> Group:
    group = (await db.execute(select(Group).where(Group.id == group_id))).scalar_one_or_none()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    return group


def ensure_group_manager(group: Group, user: dict) -> None:
    """Only the owning teacher or an administrator may manage a group."""
    if user["role"] != "admin" and group.owner_id != user["id"]:
        raise HTTPException(status_code=403, detail="You do not manage this group")


async def get_course_or_404(db: AsyncSession, course_id: int) -> Course:
    course = (await db.execute(select(Course).where(Course.id == course_id))).scalar_one_or_none()
    if course is None:
        raise HTTPException(status_code=404, detail="Course not found")
    return course


def ensure_course_manager(course: Course, user: dict) -> None:
    if user["role"] != "admin" and course.teacher_id != user["id"]:
        raise HTTPException(status_code=403, detail="You do not manage this course")


async def can_view_course(db: AsyncSession, course: Course, user: dict) -> bool:
    if user["role"] == "admin" or course.teacher_id == user["id"]:
        return True
    if user["role"] != "student":
        return False
    row = await db.execute(
        select(CourseMember.id).where(
            CourseMember.course_id == course.id, CourseMember.user_id == user["id"]
        )
    )
    return row.first() is not None


async def sync_course_members(db: AsyncSession, course: Course) -> None:
    """Make course_members equal to the members of the course's group."""
    if course.group_id is None:
        return
    member_ids = set((await db.execute(
        select(GroupMember.user_id).where(GroupMember.group_id == course.group_id))).scalars())
    existing = set((await db.execute(
        select(CourseMember.user_id).where(CourseMember.course_id == course.id))).scalars())
    for uid in member_ids - existing:
        db.add(CourseMember(course_id=course.id, user_id=uid))


async def count(db: AsyncSession, stmt) -> int:
    return (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
