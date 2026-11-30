from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.core.rbac import require_roles
from app.db.session import get_db
from app.models.org import Course, CourseSection, CourseMember, Group
from app.schemas.org import (
    CourseCreate, CourseUpdate, CourseOut, SectionCreate, SectionUpdate, SectionOut,
)
from app.services.audit import log_event
from app.services.org import (
    get_course_or_404, ensure_course_manager, can_view_course, sync_course_members,
    get_group_or_404, ensure_group_manager,
)

router = APIRouter(prefix="/courses", tags=["Courses"])
staff = require_roles("teacher", "admin")


async def _check_group(db, group_id, user):
    if group_id is not None:
        ensure_group_manager(await get_group_or_404(db, group_id), user)


@router.post("", response_model=CourseOut, status_code=201)
async def create_course(data: CourseCreate, user=Depends(require_roles("teacher", "admin")),
                        db: AsyncSession = Depends(get_db)):
    await _check_group(db, data.group_id, user)
    course = Course(**data.model_dump(), teacher_id=user["id"], status="active",
                    approval_status="approved" if user["role"] == "admin" else "pending")
    db.add(course)
    await db.flush()
    await sync_course_members(db, course)
    log_event(db, user["id"], "course.create", "course", course.id)
    await db.commit()
    return course


@router.get("", response_model=dict)
async def list_courses(
    status: str | None = Query(default=None, pattern="^(active|archived)$"),
    q: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user=Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    stmt = select(Course)
    if user["role"] == "teacher":
        stmt = stmt.where(Course.teacher_id == user["id"])
    elif user["role"] == "student":
        stmt = stmt.join(CourseMember, CourseMember.course_id == Course.id).where(
            CourseMember.user_id == user["id"], Course.status == "active")
    if status and user["role"] != "student":
        stmt = stmt.where(Course.status == status)
    if q:
        stmt = stmt.where(Course.title.ilike(f"%{q}%"))
    from sqlalchemy import func
    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows = (await db.execute(stmt.order_by(Course.created_at.desc()).limit(limit).offset(offset))).scalars().all()
    return {"items": [CourseOut.model_validate(c) for c in rows], "total": total}


@router.get("/{course_id}", response_model=CourseOut)
async def get_course(course_id: int, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    course = await get_course_or_404(db, course_id)
    if not await can_view_course(db, course, user):
        raise HTTPException(status_code=404, detail="Course not found")  # do not reveal existence
    return course


@router.patch("/{course_id}", response_model=CourseOut)
async def update_course(course_id: int, data: CourseUpdate, user=Depends(staff),
                        db: AsyncSession = Depends(get_db)):
    course = await get_course_or_404(db, course_id)
    ensure_course_manager(course, user)
    changes = data.model_dump(exclude_unset=True)
    if "group_id" in changes:
        await _check_group(db, changes["group_id"], user)
    for k, v in changes.items():
        setattr(course, k, v)
    if changes and user["role"] == "teacher":
        course.approval_status = "pending"
        course.moderation_note = None
    await db.flush()
    if "group_id" in changes:
        await db.execute(delete(CourseMember).where(CourseMember.course_id == course.id))
        await sync_course_members(db, course)
    log_event(db, user["id"], "course.update", "course", course.id)
    await db.commit()
    return course


@router.post("/{course_id}/submit-for-review")
async def submit_course_for_review(course_id: int, user=Depends(require_roles("teacher")),
                                   db: AsyncSession = Depends(get_db)):
    course = await get_course_or_404(db, course_id)
    ensure_course_manager(course, user)
    course.approval_status = "pending"
    course.moderation_note = None
    await db.commit()
    return {"id": course.id, "approval_status": course.approval_status}


@router.post("/{course_id}/archive", response_model=CourseOut)
async def archive_course(course_id: int, restore: bool = False, user=Depends(staff),
                         db: AsyncSession = Depends(get_db)):
    course = await get_course_or_404(db, course_id)
    ensure_course_manager(course, user)
    course.status = "active" if restore else "archived"
    log_event(db, user["id"], "course.restore" if restore else "course.archive", "course", course.id)
    await db.commit()
    return course


@router.delete("/{course_id}", status_code=204)
async def delete_course(course_id: int, user=Depends(staff), db: AsyncSession = Depends(get_db)):
    course = await get_course_or_404(db, course_id)
    ensure_course_manager(course, user)
    await db.execute(delete(Course).where(Course.id == course_id))
    log_event(db, user["id"], "course.delete", "course", course_id, {"title": course.title})
    await db.commit()


# ---------- sections ----------

@router.get("/{course_id}/sections", response_model=list[SectionOut])
async def list_sections(course_id: int, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    course = await get_course_or_404(db, course_id)
    if not await can_view_course(db, course, user):
        raise HTTPException(status_code=404, detail="Course not found")
    return (await db.execute(select(CourseSection).where(CourseSection.course_id == course_id)
                             .order_by(CourseSection.position, CourseSection.id))).scalars().all()


@router.post("/{course_id}/sections", response_model=SectionOut, status_code=201)
async def add_section(course_id: int, data: SectionCreate, user=Depends(staff),
                      db: AsyncSession = Depends(get_db)):
    course = await get_course_or_404(db, course_id)
    ensure_course_manager(course, user)
    section = CourseSection(course_id=course_id, title=data.title, position=data.position)
    db.add(section)
    log_event(db, user["id"], "section.create", "course", course_id)
    await db.commit()
    return section


async def _section(db, course_id, section_id, user):
    course = await get_course_or_404(db, course_id)
    ensure_course_manager(course, user)
    s = (await db.execute(select(CourseSection).where(
        CourseSection.id == section_id, CourseSection.course_id == course_id))).scalar_one_or_none()
    if s is None:
        raise HTTPException(status_code=404, detail="Section not found")
    return s


@router.patch("/{course_id}/sections/{section_id}", response_model=SectionOut)
async def update_section(course_id: int, section_id: int, data: SectionUpdate,
                         user=Depends(staff), db: AsyncSession = Depends(get_db)):
    s = await _section(db, course_id, section_id, user)
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(s, k, v)
    await db.commit()
    return s


@router.delete("/{course_id}/sections/{section_id}", status_code=204)
async def delete_section(course_id: int, section_id: int, user=Depends(staff),
                         db: AsyncSession = Depends(get_db)):
    s = await _section(db, course_id, section_id, user)
    await db.delete(s)
    await db.commit()
