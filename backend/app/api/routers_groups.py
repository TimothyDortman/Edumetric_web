from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rbac import require_roles, require_student
from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.models.org import Group, GroupMember, Course, CourseMember
from app.models.user import User
from app.schemas.org import GroupCreate, GroupUpdate, GroupOut, JoinGroup, MemberOut
from app.services.audit import log_event
from app.services.org import (
    new_invite_code, get_group_or_404, ensure_group_manager, sync_course_members,
)

router = APIRouter(prefix="/groups", tags=["Groups"])
staff = require_roles("teacher", "admin")


@router.post("", response_model=GroupOut, status_code=201)
async def create_group(data: GroupCreate, user=Depends(require_roles("teacher")),
                       db: AsyncSession = Depends(get_db)):
    group = Group(name=data.name.strip(), specialty=data.specialty,
                  owner_id=user["id"], invite_code=await new_invite_code(db))
    db.add(group)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Group with this name already exists")
    log_event(db, user["id"], "group.create", "group", group.id)
    await db.commit()
    return group


@router.get("", response_model=list[GroupOut])
async def list_groups(user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if user["role"] == "admin":
        stmt = select(Group)
    elif user["role"] == "teacher":
        stmt = select(Group).where(Group.owner_id == user["id"], Group.is_active.is_(True))
    else:
        stmt = select(Group).join(GroupMember, GroupMember.group_id == Group.id).where(
            GroupMember.user_id == user["id"])
    groups = (await db.execute(stmt.order_by(Group.name))).scalars().all()
    out = [GroupOut.model_validate(g) for g in groups]
    if user["role"] == "student":
        for g in out:
            g.invite_code = None  # students must not see the invite code
    return out


@router.post("/join", response_model=GroupOut)
async def join_group(data: JoinGroup, user=Depends(require_student),
                     db: AsyncSession = Depends(get_db)):
    group = (await db.execute(select(Group).where(
        Group.invite_code == data.code.strip().upper(), Group.is_active.is_(True)))).scalar_one_or_none()
    if group is None:
        raise HTTPException(status_code=404, detail="Invalid invite code")
    already = (await db.execute(select(GroupMember.id).where(
        GroupMember.group_id == group.id, GroupMember.user_id == user["id"]))).first()
    if not already:
        db.add(GroupMember(group_id=group.id, user_id=user["id"]))
        courses = (await db.execute(select(Course).where(Course.group_id == group.id))).scalars().all()
        for c in courses:
            db.add(CourseMember(course_id=c.id, user_id=user["id"]))
        log_event(db, user["id"], "group.join", "group", group.id)
        await db.commit()
    out = GroupOut.model_validate(group)
    out.invite_code = None
    return out


@router.get("/{group_id}", response_model=GroupOut)
async def get_group(group_id: int, user=Depends(staff), db: AsyncSession = Depends(get_db)):
    group = await get_group_or_404(db, group_id)
    ensure_group_manager(group, user)
    return group


@router.patch("/{group_id}", response_model=GroupOut)
async def update_group(group_id: int, data: GroupUpdate, user=Depends(staff),
                       db: AsyncSession = Depends(get_db)):
    group = await get_group_or_404(db, group_id)
    ensure_group_manager(group, user)
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(group, field, value)
    log_event(db, user["id"], "group.update", "group", group.id)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Group with this name already exists")
    return group


@router.post("/{group_id}/regenerate-code", response_model=GroupOut)
async def regenerate_code(group_id: int, user=Depends(staff), db: AsyncSession = Depends(get_db)):
    group = await get_group_or_404(db, group_id)
    ensure_group_manager(group, user)
    group.invite_code = await new_invite_code(db)
    log_event(db, user["id"], "group.regenerate_code", "group", group.id)
    await db.commit()
    return group


@router.delete("/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_group(group_id: int, user=Depends(staff), db: AsyncSession = Depends(get_db)):
    group = await get_group_or_404(db, group_id)
    ensure_group_manager(group, user)
    await db.execute(delete(Group).where(Group.id == group_id))
    log_event(db, user["id"], "group.delete", "group", group_id, {"name": group.name})
    await db.commit()


@router.get("/{group_id}/members", response_model=list[MemberOut])
async def list_members(group_id: int, user=Depends(staff), db: AsyncSession = Depends(get_db)):
    group = await get_group_or_404(db, group_id)
    ensure_group_manager(group, user)
    rows = (await db.execute(
        select(User.id, User.email, User.full_name)
        .join(GroupMember, GroupMember.user_id == User.id)
        .where(GroupMember.group_id == group_id).order_by(User.full_name, User.email))).all()
    return [MemberOut(user_id=r.id, email=r.email, full_name=r.full_name) for r in rows]


@router.delete("/{group_id}/members/{user_id}", status_code=204)
async def remove_member(group_id: int, user_id: int, user=Depends(staff),
                        db: AsyncSession = Depends(get_db)):
    group = await get_group_or_404(db, group_id)
    ensure_group_manager(group, user)
    res = await db.execute(delete(GroupMember).where(
        GroupMember.group_id == group_id, GroupMember.user_id == user_id))
    if res.rowcount == 0:
        raise HTTPException(status_code=404, detail="Member not found")
    course_ids = select(Course.id).where(Course.group_id == group_id)
    await db.execute(delete(CourseMember).where(
        CourseMember.user_id == user_id, CourseMember.course_id.in_(course_ids)))
    log_event(db, user["id"], "group.remove_member", "group", group_id, {"user_id": user_id})
    await db.commit()
