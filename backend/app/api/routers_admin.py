from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from typing import Literal
import secrets
import string
from sqlalchemy import select, func, or_, delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.db.session import get_db
from app.models.org import AuditLog, Group, GroupMember, Course, CourseMember, CourseMaterial, WorkProgramTopic
from app.models.adaptive import (AdaptiveQuestion, LearningTopic, LearningTopicCourse, TopicComponent,
    AdaptiveRouteState, AdaptiveSeriesAttempt, AdaptiveQuizSession, DiagnosticAttempt, LearningRouteStep)
from app.models.user import User
from app.schemas.org import (AdminUserCreate, AdminUserUpdate, UserOut,
    AdminGroupCreate, AdminGroupAssign, AdminCourseCreate, AdminCourseAssign)
from app.services.audit import log_event
from app.services.org import new_invite_code, sync_course_members
from app.core.rbac import require_admin

router = APIRouter(prefix="/admin", tags=["Admin"])


class ModerationDecision(BaseModel):
    status: Literal["approved", "rejected"]
    note: str | None = Field(default=None, max_length=2000)


@router.post("/reset-demo")
async def reset_demo(admin=Depends(require_admin), db: AsyncSession = Depends(get_db)):
    """Return the demo to its clean state while preserving courses and staff."""
    for model in (AdaptiveQuestion, AdaptiveQuizSession, AdaptiveSeriesAttempt,
                  AdaptiveRouteState, DiagnosticAttempt, LearningRouteStep):
        await db.execute(delete(model))
    await db.execute(delete(WorkProgramTopic))
    await db.execute(delete(LearningTopicCourse))
    await db.execute(delete(TopicComponent))
    await db.execute(delete(LearningTopic))
    await db.execute(delete(CourseMaterial))
    student_ids = list((await db.execute(select(User.id).where(User.role == "student"))).scalars().all())
    if student_ids:
        await db.execute(delete(GroupMember).where(GroupMember.user_id.in_(student_ids)))
        await db.execute(delete(CourseMember).where(CourseMember.user_id.in_(student_ids)))
        await db.execute(delete(User).where(User.id.in_(student_ids)))
    await db.commit()
    return {"status": "reset",
            "courses_kept": (await db.execute(select(func.count()).select_from(Course))).scalar_one(),
            "users_kept": (await db.execute(select(func.count()).select_from(User))).scalar_one()}


@router.get("/moderation")
async def moderation_queue(admin=Depends(require_admin), db: AsyncSession = Depends(get_db)):
    courses = (await db.execute(select(Course, User).join(User, User.id == Course.teacher_id)
        .where(Course.approval_status == "pending").order_by(Course.id))).all()
    topics = (await db.execute(select(LearningTopic, Course, User)
        .join(LearningTopicCourse, LearningTopicCourse.topic_id == LearningTopic.id)
        .join(Course, Course.id == LearningTopicCourse.course_id)
        .join(User, User.id == LearningTopic.created_by)
        .where(LearningTopic.approval_status == "pending").order_by(LearningTopic.id))).all()
    questions = (await db.execute(select(AdaptiveQuestion, TopicComponent, LearningTopic, Course, User)
        .join(TopicComponent, TopicComponent.id == AdaptiveQuestion.component_id)
        .join(LearningTopic, LearningTopic.id == TopicComponent.topic_id)
        .join(LearningTopicCourse, LearningTopicCourse.topic_id == LearningTopic.id)
        .join(Course, Course.id == LearningTopicCourse.course_id)
        .join(User, User.id == LearningTopic.created_by)
        .where(AdaptiveQuestion.status.in_(["draft", "pending"])).order_by(AdaptiveQuestion.id))).all()
    approved = (await db.execute(select(AdaptiveQuestion, TopicComponent, LearningTopic, Course, Group)
        .join(TopicComponent, TopicComponent.id == AdaptiveQuestion.component_id)
        .join(LearningTopic, LearningTopic.id == TopicComponent.topic_id)
        .join(LearningTopicCourse, LearningTopicCourse.topic_id == LearningTopic.id)
        .join(Course, Course.id == LearningTopicCourse.course_id)
        .outerjoin(Group, Group.id == Course.group_id)
        .where(AdaptiveQuestion.status == "approved")
        .order_by(LearningTopic.id, AdaptiveQuestion.id))).all()
    return {
        "courses": [{"id": c.id, "title": c.title, "discipline": c.discipline,
            "teacher": t.full_name or t.email, "group_id": c.group_id, "note": c.moderation_note} for c,t in courses],
        "topics": [{"id": topic.id, "title": topic.title, "description": topic.description,
            "course_id": course.id, "course": course.title, "teacher": teacher.full_name or teacher.email,
            "note": topic.moderation_note} for topic,course,teacher in topics],
        "questions": [{"id": q.id, "prompt": q.prompt, "kind": q.kind, "options": q.options,
            "correct_option": q.correct_option, "explanation": q.explanation, "source_citation": q.source_citation,
            "note": q.moderation_note,
            "topic_id": topic.id, "topic": topic.title, "course_id": course.id, "course": course.title,
            "teacher": teacher.full_name or teacher.email, "status": q.status} for q,component,topic,course,teacher in questions],
        "approved_questions": [{"id": q.id, "prompt": q.prompt, "kind": q.kind,
            "topic_id": topic.id, "topic": topic.title, "course": course.title,
            "course_label": " · ".join(x for x in (course.title, course.discipline) if x),
            "options": q.options, "status": q.status, "group": group.name if group else "Без группы"} for q,component,topic,course,group in approved]
    }

@router.delete("/questions/{question_id}", status_code=204)
async def delete_approved_question(question_id: int, admin=Depends(require_admin), db: AsyncSession = Depends(get_db)):
    question = await db.get(AdaptiveQuestion, question_id)
    if question is None:
        raise HTTPException(status_code=404, detail="Question not found")
    log_event(db, admin["id"], "question.delete", "question", question_id)
    await db.delete(question)
    await db.commit()


@router.patch("/moderation/{entity}/{entity_id}")
async def decide_moderation(entity: str, entity_id: int, data: ModerationDecision,
                            admin=Depends(require_admin), db: AsyncSession = Depends(get_db)):
    if entity == "course":
        item = await db.get(Course, entity_id)
    elif entity == "topic":
        item = await db.get(LearningTopic, entity_id)
    elif entity == "question":
        item = await db.get(AdaptiveQuestion, entity_id)
    else:
        raise HTTPException(404, "Unknown moderation item")
    if item is None:
        raise HTTPException(404, "Moderation item not found")
    if entity == "question":
        item.status = data.status
        item.moderation_note = data.note
    else:
        item.approval_status = data.status
        item.moderation_note = data.note
        if entity == "topic" and data.status == "rejected":
            item.is_published = False
    log_event(db, admin["id"], f"moderation.{data.status}", entity, entity_id, {"note": data.note})
    topic_ids = []
    if data.status == "approved":
        # The session factory disables autoflush; persist this decision inside
        # the transaction before counting approved questions or reading linked
        # course/topic approval states below.
        await db.flush()
        if entity == "topic":
            topic_ids = [entity_id]
        elif entity == "question":
            component = await db.get(TopicComponent, item.component_id)
            topic_ids = [component.topic_id] if component else []
        else:
            topic_ids = list((await db.execute(select(LearningTopicCourse.topic_id)
                .where(LearningTopicCourse.course_id == entity_id))).scalars().all())
        for topic_id in topic_ids:
            topic = await db.get(LearningTopic, topic_id)
            if not topic or topic.approval_status != "approved":
                continue
            course_id = (await db.execute(select(LearningTopicCourse.course_id)
                .where(LearningTopicCourse.topic_id == topic_id))).scalars().first()
            course = await db.get(Course, course_id) if course_id else None
            if not course or course.approval_status != "approved":
                continue
            kinds = (await db.execute(select(AdaptiveQuestion.kind, func.count(AdaptiveQuestion.id))
                .join(TopicComponent, TopicComponent.id == AdaptiveQuestion.component_id)
                .where(TopicComponent.topic_id == topic_id, AdaptiveQuestion.status == "approved")
                .group_by(AdaptiveQuestion.kind))).all()
            counts = dict(kinds)
            if counts.get("theory", 0) >= 2 and counts.get("practice", 0) >= 2:
                topic.is_published = True
    await db.commit()
    return {"id": entity_id, "entity": entity, "status": data.status, "note": data.note}


@router.get("/users", response_model=dict)
async def list_users(
    q: str | None = Query(default=None, max_length=100),
    role: str | None = Query(default=None, pattern="^(admin|teacher|student)$"),
    limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
    admin=Depends(require_admin), db: AsyncSession = Depends(get_db),
):
    stmt = select(User)
    if role:
        stmt = stmt.where(User.role == role)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(User.email.ilike(like), User.full_name.ilike(like)))
    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows = (await db.execute(stmt.order_by(User.id).limit(limit).offset(offset))).scalars().all()
    return {"items": [UserOut.model_validate(u) for u in rows], "total": total}


@router.post("/users", status_code=201)
async def create_user(data: AdminUserCreate, admin=Depends(require_admin),
                      db: AsyncSession = Depends(get_db)):
    if (await db.execute(select(User.id).where(User.email == data.email))).first():
        raise HTTPException(status_code=409, detail="Email already registered")
    group = None
    if data.role == "student":
        if data.group_id is None:
            raise HTTPException(status_code=400, detail="Для аккаунта студента выберите учебную группу")
        group = await db.get(Group, data.group_id)
        if not group or not group.is_active:
            raise HTTPException(status_code=404, detail="Активная учебная группа не найдена")
    elif data.group_id is not None:
        raise HTTPException(status_code=400, detail="Группу можно назначить только аккаунту студента")

    # A demo admin creates the account and gets the one-time credential to pass
    # to its owner. Ensure every password has upper/lowercase, a digit and symbol.
    alphabet = string.ascii_letters + string.digits + "!@#$%*-_"
    generated_password = (
        secrets.choice(string.ascii_lowercase)
        + secrets.choice(string.ascii_uppercase)
        + secrets.choice(string.digits)
        + secrets.choice("!@#$%*-_")
        + "".join(secrets.choice(alphabet) for _ in range(12))
    )
    generated_password = "".join(secrets.SystemRandom().sample(generated_password, len(generated_password)))
    user = User(email=data.email, full_name=data.full_name, role=data.role,
                hashed_password=hash_password(generated_password),
                demo_password=generated_password)
    db.add(user)
    await db.flush()
    if group:
        db.add(GroupMember(group_id=group.id, user_id=user.id))
        courses = (await db.execute(select(Course).where(Course.group_id == group.id))).scalars().all()
        for course in courses:
            db.add(CourseMember(course_id=course.id, user_id=user.id))
    log_event(db, admin["id"], "user.create", "user", user.id,
              {"role": data.role, "group_id": group.id if group else None})
    await db.commit()
    return {"user": UserOut.model_validate(user), "generated_password": generated_password}


@router.patch("/users/{user_id}", response_model=UserOut)
async def update_user(user_id: int, data: AdminUserUpdate, admin=Depends(require_admin),
                      db: AsyncSession = Depends(get_db)):
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    changes = data.model_dump(exclude_unset=True)
    if user.id == admin["id"] and (changes.get("is_active") is False
                                   or ("role" in changes and changes["role"] != "admin")):
        raise HTTPException(status_code=400, detail="You cannot block or demote yourself")
    for k, v in changes.items():
        setattr(user, k, v)
    log_event(db, admin["id"], "user.update", "user", user.id, changes)
    await db.commit()
    return user

@router.delete("/users/{user_id}", status_code=204)
async def delete_user(user_id: int, admin=Depends(require_admin), db: AsyncSession = Depends(get_db)):
    if user_id == admin["id"]:
        raise HTTPException(status_code=400, detail="Нельзя удалить текущий аккаунт")
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    await db.execute(delete(GroupMember).where(GroupMember.user_id == user_id))
    await db.execute(delete(CourseMember).where(CourseMember.user_id == user_id))
    for model in (AdaptiveRouteState, AdaptiveSeriesAttempt, AdaptiveQuizSession,
                  DiagnosticAttempt, LearningRouteStep):
        await db.execute(delete(model).where(model.student_id == user_id))
    log_event(db, admin["id"], "user.delete", "user", user_id, {"email": user.email})
    await db.delete(user)
    try:
        await db.commit()
    except Exception as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Аккаунт нельзя удалить: сначала удалите связанные материалы или группы") from exc


@router.get("/audit-logs", response_model=dict)
async def audit_logs(action: str | None = Query(default=None, max_length=80),
                     limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                     admin=Depends(require_admin), db: AsyncSession = Depends(get_db)):
    stmt = select(AuditLog)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows = (await db.execute(stmt.order_by(AuditLog.id.desc()).limit(limit).offset(offset))).scalars().all()
    return {"total": total, "items": [
        {"id": r.id, "actor_id": r.actor_id, "action": r.action, "entity": r.entity,
         "entity_id": r.entity_id, "details": r.details, "created_at": r.created_at} for r in rows]}


@router.get("/stats")
async def stats(admin=Depends(require_admin), db: AsyncSession = Depends(get_db)):
    async def n(model, *where):
        return (await db.execute(select(func.count()).select_from(model).where(*where))).scalar_one()
    return {
        "users_total": await n(User),
        "teachers": await n(User, User.role == "teacher"),
        "students": await n(User, User.role == "student"),
        "blocked": await n(User, User.is_active.is_(False)),
        "groups": await n(Group),
        "courses": await n(Course),
    }

async def _teacher_or_404(db: AsyncSession, teacher_id: int) -> User:
    teacher = await db.get(User, teacher_id)
    if not teacher or teacher.role != "teacher" or not teacher.is_active:
        raise HTTPException(status_code=404, detail="Active teacher not found")
    return teacher

@router.get("/assignments")
async def assignment_data(admin=Depends(require_admin), db: AsyncSession = Depends(get_db)):
    teachers = (await db.execute(select(User).where(User.role == "teacher", User.is_active.is_(True))
        .order_by(User.full_name, User.email))).scalars().all()
    groups = (await db.execute(select(Group).where(Group.is_active.is_(True)).order_by(Group.name))).scalars().all()
    courses = (await db.execute(select(Course).where(Course.status == "active").order_by(Course.title))).scalars().all()
    return {"teachers": [{"id": t.id, "name": t.full_name or t.email, "email": t.email} for t in teachers],
        "groups": [{"id": g.id, "name": g.name, "teacher_id": g.owner_id, "invite_code": g.invite_code,
                    "is_active": g.is_active} for g in groups],
        "courses": [{"id": c.id, "title": c.title, "discipline": c.discipline,
                     "teacher_id": c.teacher_id, "group_id": c.group_id, "status": c.status,
                     "approval_status": c.approval_status} for c in courses]}

@router.post("/groups", status_code=201)
async def admin_create_group(data: AdminGroupCreate, admin=Depends(require_admin), db: AsyncSession = Depends(get_db)):
    await _teacher_or_404(db, data.teacher_id)
    group = Group(name=data.name.strip(), specialty=data.specialty, owner_id=data.teacher_id,
                  invite_code=await new_invite_code(db))
    db.add(group)
    await db.flush()
    log_event(db, admin["id"], "group.assign", "group", group.id,
        {"teacher_id": data.teacher_id, "name": group.name})
    await db.commit()
    return {"id": group.id, "name": group.name, "specialty": group.specialty,
            "teacher_id": group.owner_id, "invite_code": group.invite_code, "is_active": group.is_active}

@router.patch("/groups/{group_id}/teacher")
async def admin_assign_group(group_id: int, data: AdminGroupAssign,
                             admin=Depends(require_admin), db: AsyncSession = Depends(get_db)):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    await _teacher_or_404(db, data.teacher_id)
    group.owner_id = data.teacher_id
    related = (await db.execute(select(Course).where(Course.group_id == group_id))).scalars().all()
    for course in related:
        course.teacher_id = data.teacher_id
    log_event(db, admin["id"], "group.reassign", "group", group.id,
        {"teacher_id": data.teacher_id, "courses_updated": len(related)})
    await db.commit()
    return {"id": group.id, "name": group.name, "teacher_id": group.owner_id,
            "courses_updated": len(related)}

@router.post("/courses", status_code=201)
async def admin_create_course(data: AdminCourseCreate, admin=Depends(require_admin), db: AsyncSession = Depends(get_db)):
    await _teacher_or_404(db, data.teacher_id)
    if data.group_id is not None:
        group = await db.get(Group, data.group_id)
        if not group:
            raise HTTPException(status_code=404, detail="Group not found")
        if group.owner_id != data.teacher_id:
            raise HTTPException(status_code=400, detail="Group must be assigned to the selected teacher")
    course = Course(title=data.title.strip(), discipline=data.discipline, description=data.description,
        group_id=data.group_id, teacher_id=data.teacher_id, status="active", approval_status="approved")
    db.add(course)
    await db.flush()
    await sync_course_members(db, course)
    log_event(db, admin["id"], "course.assign", "course", course.id,
        {"teacher_id": data.teacher_id, "group_id": data.group_id})
    await db.commit()
    return {"id": course.id, "title": course.title, "discipline": course.discipline,
        "teacher_id": course.teacher_id, "group_id": course.group_id, "status": course.status}

@router.patch("/courses/{course_id}/assignment")
async def admin_assign_course(course_id: int, data: AdminCourseAssign,
                              admin=Depends(require_admin), db: AsyncSession = Depends(get_db)):
    course = await db.get(Course, course_id)
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")
    await _teacher_or_404(db, data.teacher_id)
    if data.group_id is not None:
        group = await db.get(Group, data.group_id)
        if not group:
            raise HTTPException(status_code=404, detail="Group not found")
        if group.owner_id != data.teacher_id:
            raise HTTPException(status_code=400, detail="Group must be assigned to the selected teacher")
    course.teacher_id, course.group_id = data.teacher_id, data.group_id
    await db.flush()
    await sync_course_members(db, course)
    log_event(db, admin["id"], "course.reassign", "course", course.id,
        {"teacher_id": data.teacher_id, "group_id": data.group_id})
    await db.commit()
    return {"id": course.id, "title": course.title, "teacher_id": course.teacher_id,
            "group_id": course.group_id, "status": course.status}
