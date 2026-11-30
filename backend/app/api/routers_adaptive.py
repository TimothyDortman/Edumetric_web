from datetime import datetime, timezone
import random
import uuid
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.dependencies import get_current_user
from app.core.rbac import require_teacher, require_student, require_admin, require_roles
from app.db.session import get_db
from app.models.adaptive import (LearningTopic, TopicComponent, DiagnosticQuestion, DiagnosticAttempt,
    LearningRouteStep, AdaptiveQuestion, AdaptiveRouteState, AdaptiveSeriesAttempt, AdaptiveQuizSession,
    LearningTopicCourse)
from app.models.org import Course, CourseMember
from app.models.user import User
from app.schemas.adaptive import (TopicCreate, ComponentCreate, QuestionCreate, DiagnosticSubmit, RouteStepOut,
    TopicUpdate, RichQuestionCreate, RichQuestionUpdate, RichDiagnosticSubmit, SeriesSubmit, TeacherRouteUpdate)
from app.services.adaptive_service import (build_route, assign_bot_route, store_route_state,
    revise_state_after_series, ROUTE_INFO)
from app.services.audit import log_event

router = APIRouter(prefix="/adaptive", tags=["Adaptive learning"])

def _public_question(q: AdaptiveQuestion, route: str | None = None):
    advanced = q.advanced if route == "D" and q.advanced else None
    item = advanced or {}
    payload = {"id": q.id, "kind": q.kind, "prompt": item.get("prompt", q.prompt),
        "options": item.get("options", q.options), "explanation": item.get("explanation", q.explanation)}
    if route == "A" and q.sample: payload["support"] = {"type": "sample", "text": q.sample}
    elif route == "B" and q.algorithm: payload["support"] = {"type": "algorithm", "text": q.algorithm}
    if route in ("A", "B"):
        payload["hints_available"] = min(len(q.hints or []), 2 if route == "A" else 1)
    if route == "C" and q.why: payload["why"] = {k: v for k, v in q.why.items() if k != "correct"}
    return payload

def _randomized_question(q: AdaptiveQuestion, route: str | None = None):
    payload = _public_question(q, route)
    order = list(range(len(payload["options"])))
    random.shuffle(order)
    payload["options"] = [payload["options"][i] for i in order]
    saved = {"main": order}
    if payload.get("why"):
        why_order = list(range(len(payload["why"].get("options", []))))
        random.shuffle(why_order)
        payload["why"]["options"] = [payload["why"]["options"][i] for i in why_order]
        saved["why"] = why_order
    return payload, saved

async def _approved_questions(db, topic_id: int):
    questions = (await db.execute(select(AdaptiveQuestion).join(TopicComponent)
        .where(TopicComponent.topic_id == topic_id, AdaptiveQuestion.status == "approved")
        .order_by(TopicComponent.sort_order, AdaptiveQuestion.id))).scalars().all()
    return [q for q in questions if "[ЗАГЛУШКА]" not in (q.prompt or "")]

async def _student_topic(db, topic_id: int, user):
    topic = await db.get(LearningTopic, topic_id)
    if not topic or not topic.is_published or topic.approval_status != "approved":
        raise HTTPException(404, "Topic not found")
    enrolled = (await db.execute(select(CourseMember.id).join(LearningTopicCourse,
        LearningTopicCourse.course_id == CourseMember.course_id).join(Course,
        Course.id == CourseMember.course_id).where(
        CourseMember.user_id == int(user["sub"]), LearningTopicCourse.topic_id == topic_id,
        Course.status == "active", Course.approval_status == "approved"))).first()
    if not enrolled:
        raise HTTPException(404, "Topic not found")
    return topic

def _question_json_for_author(q: AdaptiveQuestion):
    return {"id": q.id, "component_id": q.component_id, "kind": q.kind, "difficulty": q.difficulty, "prompt": q.prompt,
        "options": q.options, "correct_option": q.correct_option, "explanation": q.explanation,
        "sample": q.sample, "algorithm": q.algorithm, "hints": q.hints,
        "why": q.why, "advanced": q.advanced, "variant_family": q.variant_family, "status": q.status,
        "moderation_note": q.moderation_note,
        "source_citation": q.source_citation}

def _choose_distinct_families(questions, count=5, route=None):
    """Shuffle questions while allowing at most one member of each variant family."""
    preferred = {"A": {"easy": 0, "standard": 1, "hard": 2},
                 "B": {"easy": 1, "standard": 0, "hard": 1},
                 "C": {"easy": 1, "standard": 0, "hard": 1},
                 "D": {"easy": 2, "standard": 1, "hard": 0}}
    shuffled = list(questions)
    random.shuffle(shuffled)
    if route in preferred:
        weights = preferred[route]
        shuffled.sort(key=lambda q: weights.get(getattr(q, "difficulty", "standard"), 1))
    chosen, seen = [], set()
    for question in shuffled:
        family = (question.variant_family or "").strip().casefold() or f"question:{question.id}"
        if family in seen:
            continue
        seen.add(family)
        chosen.append(question)
        if len(chosen) == count:
            break
    return chosen

@router.post("/components/{component_id}/question-bank", status_code=201)
async def add_rich_question(component_id: int, data: RichQuestionCreate, user=Depends(require_teacher), db: AsyncSession=Depends(get_db)):
    component = await db.get(TopicComponent, component_id)
    topic = await db.get(LearningTopic, component.topic_id) if component else None
    if not topic or topic.created_by != int(user["sub"]): raise HTTPException(404, "Component not found")
    if data.correct_option >= len(data.options): raise HTTPException(400, "correct_option is outside options")
    if data.why and (len(data.why.get("options", [])) < 2 or not 0 <= data.why.get("correct", -1) < len(data.why.get("options", []))):
        raise HTTPException(400, "why must contain options and a valid correct index")
    if data.advanced and (len(data.advanced.get("options", [])) < 2 or not 0 <= data.advanced.get("correct", -1) < len(data.advanced.get("options", []))):
        raise HTTPException(400, "advanced must contain options and a valid correct index")
    q = AdaptiveQuestion(component_id=component_id, status="pending", **data.model_dump())
    db.add(q); await db.commit(); await db.refresh(q)
    return _question_json_for_author(q)

@router.get("/components/{component_id}/question-bank")
async def list_rich_questions(component_id: int, user=Depends(require_teacher), db: AsyncSession=Depends(get_db)):
    component = await db.get(TopicComponent, component_id)
    topic = await db.get(LearningTopic, component.topic_id) if component else None
    if not topic or topic.created_by != int(user["sub"]): raise HTTPException(404, "Component not found")
    rows = (await db.execute(select(AdaptiveQuestion).where(AdaptiveQuestion.component_id == component_id)
        .order_by(AdaptiveQuestion.id))).scalars().all()
    return [_question_json_for_author(q) for q in rows]

@router.post("/question-bank/{question_id}/review")
async def review_rich_question(question_id: int, approved: bool, user=Depends(require_admin), db: AsyncSession=Depends(get_db)):
    q = await db.get(AdaptiveQuestion, question_id)
    component = await db.get(TopicComponent, q.component_id) if q else None
    topic = await db.get(LearningTopic, component.topic_id) if component else None
    if not q: raise HTTPException(404, "Question not found")
    q.status = "approved" if approved else "rejected"
    await db.commit()
    return {"id": q.id, "status": q.status}

@router.patch("/question-bank/{question_id}")
async def update_rich_question(question_id: int, data: RichQuestionUpdate, user=Depends(require_teacher), db: AsyncSession=Depends(get_db)):
    q = await db.get(AdaptiveQuestion, question_id)
    component = await db.get(TopicComponent, q.component_id) if q else None
    topic = await db.get(LearningTopic, component.topic_id) if component else None
    if not topic or topic.created_by != int(user["sub"]): raise HTTPException(404, "Question not found")
    updates = data.model_dump(exclude_unset=True, exclude_none=True)
    options = updates.get("options", q.options)
    answer = updates.get("correct_option", q.correct_option)
    if answer >= len(options): raise HTTPException(400, "correct_option is outside options")
    for key in ("why", "advanced"):
        value = updates.get(key, getattr(q, key))
        if value and (len(value.get("options", [])) < 2 or not 0 <= value.get("correct", -1) < len(value.get("options", []))):
            raise HTTPException(400, f"{key} must contain options and a valid correct index")
    for key, value in updates.items(): setattr(q, key, value)
    # Any edit returns the item to draft for teacher review.
    if updates:
        q.status = "pending"
        q.moderation_note = None
    await db.commit(); await db.refresh(q)
    return _question_json_for_author(q)

@router.delete("/question-bank/{question_id}", status_code=204)
async def delete_rich_question(question_id: int, user=Depends(require_teacher), db: AsyncSession=Depends(get_db)):
    q = await db.get(AdaptiveQuestion, question_id)
    component = await db.get(TopicComponent, q.component_id) if q else None
    topic = await db.get(LearningTopic, component.topic_id) if component else None
    if not topic or topic.created_by != int(user["sub"]): raise HTTPException(404, "Question not found")
    await db.delete(q); await db.commit()

@router.get("/topics/{topic_id}/question-bank")
async def student_question_bank(topic_id: int, user=Depends(require_student), db: AsyncSession=Depends(get_db)):
    await _student_topic(db, topic_id, user)
    return [_public_question(q) for q in await _approved_questions(db, topic_id)]

@router.get("/topics/{topic_id}/diagnostic")
async def start_rich_diagnostic(topic_id: int, user=Depends(require_student), db: AsyncSession=Depends(get_db)):
    await _student_topic(db, topic_id, user)
    questions = await _approved_questions(db, topic_id)
    theory = [q for q in questions if q.kind == "theory"]
    practice = [q for q in questions if q.kind == "practice"]
    count = min(3, len(theory), len(practice))
    if count < 2:
        if questions:
            reason = "диагностика пока недоступна (нужно не менее двух вопросов каждого типа): старт с поддержкой"
            await store_route_state(db, int(user["sub"]), topic_id, 0, 0, 0, 0, "A", reason)
            await db.commit()
            return {"available": False, "route": "A", "route_title": ROUTE_INFO["A"][0],
                "route_description": ROUTE_INFO["A"][1], "reason": reason}
        return {"available": False, "route": None, "message": "Тестов по этой теме пока нет. Обратитесь к преподавателю."}
    chosen = random.sample(theory, count) + random.sample(practice, count)
    random.shuffle(chosen)
    views = {q.id: _randomized_question(q) for q in chosen}
    session = AdaptiveQuizSession(id=str(uuid.uuid4()), student_id=int(user["sub"]), topic_id=topic_id,
        mode="diagnostic", question_ids=[q.id for q in chosen],
        option_orders={str(q.id): views[q.id][1] for q in chosen})
    db.add(session); await db.commit()
    return {"available": True, "session_id": session.id, "topic_id": topic_id, "total": len(chosen),
        "questions": [views[q.id][0] for q in chosen]}

@router.post("/topics/{topic_id}/diagnostic")
async def submit_rich_diagnostic(topic_id: int, data: RichDiagnosticSubmit, user=Depends(require_student), db: AsyncSession=Depends(get_db)):
    await _student_topic(db, topic_id, user)
    session = await db.get(AdaptiveQuizSession, data.session_id)
    if (not session or session.student_id != int(user["sub"]) or session.topic_id != topic_id
            or session.mode != "diagnostic" or session.consumed):
        raise HTTPException(409, "Диагностика уже завершена или недоступна. Начните заново.")
    if {int(k) for k in data.answers} != set(session.question_ids):
        raise HTTPException(400, "Нужно ответить на все вопросы этой диагностики")
    questions = {q.id: q for q in await _approved_questions(db, topic_id)}
    if any(qid not in questions for qid in session.question_ids):
        raise HTTPException(409, "Состав диагностики изменился. Начните заново.")
    recognized = {qid: value for qid, value in data.answers.items() if qid in questions}
    if not recognized: raise HTTPException(400, "No recognized answers provided")
    theory = practice = tmax = pmax = 0
    checked = {}
    for qid, answer in recognized.items():
        q = questions[qid]
        order = session.option_orders.get(str(qid), {}).get("main", [])
        correct = isinstance(answer, int) and 0 <= answer < len(order) and order[answer] == q.correct_option
        checked[str(qid)] = {"correct": correct, "explanation": q.explanation}
        if q.kind == "theory": tmax += 1; theory += int(correct)
        else: pmax += 1; practice += int(correct)
    route, reason = assign_bot_route(theory, practice, tmax, pmax)
    user_id = int(user["sub"])
    state = await store_route_state(db, user_id, topic_id, theory, tmax, practice, pmax, route, reason)
    attempt = DiagnosticAttempt(student_id=user_id, topic_id=topic_id,
        component_scores={"theory": round(theory / tmax * 100, 1) if tmax else 0,
                          "practice": round(practice / pmax * 100, 1) if pmax else 0},
        total_score=round((theory + practice) / (tmax + pmax) * 100, 1), answers=data.answers)
    db.add(attempt); session.consumed = True
    await db.commit(); await db.refresh(attempt)
    title, description = ROUTE_INFO[route]
    return {"attempt_id": attempt.id, "theory_score": theory, "theory_max": tmax,
        "practice_score": practice, "practice_max": pmax, "route": route, "route_title": title,
        "route_description": description, "reason": reason, "answer_feedback": checked}

@router.get("/me/route-state/{topic_id}")
async def my_route_state(topic_id: int, user=Depends(require_student), db: AsyncSession=Depends(get_db)):
    state = (await db.execute(select(AdaptiveRouteState).where(
        AdaptiveRouteState.student_id == int(user["sub"]), AdaptiveRouteState.topic_id == topic_id))).scalar_one_or_none()
    if not state: return None
    title, description = ROUTE_INFO[state.route]
    return {"route": state.route, "route_title": title, "route_description": description,
        "reason": state.reason, "theory_score": state.theory_score, "theory_max": state.theory_max,
        "practice_score": state.practice_score, "practice_max": state.practice_max}

@router.get("/me/history/{topic_id}")
async def my_learning_history(topic_id: int, user=Depends(require_student), db: AsyncSession=Depends(get_db)):
    user_id = int(user["sub"])
    diagnostics = (await db.execute(select(DiagnosticAttempt).where(
        DiagnosticAttempt.student_id == user_id, DiagnosticAttempt.topic_id == topic_id
    ).order_by(DiagnosticAttempt.created_at.desc()).limit(20))).scalars().all()
    series = (await db.execute(select(AdaptiveSeriesAttempt).where(
        AdaptiveSeriesAttempt.student_id == user_id, AdaptiveSeriesAttempt.topic_id == topic_id
    ).order_by(AdaptiveSeriesAttempt.created_at.desc()).limit(20))).scalars().all()
    return {"diagnostics": [{"id": a.id, "score": a.total_score, "component_scores": a.component_scores,
        "created_at": a.created_at} for a in diagnostics],
        "series": [{"id": a.id, "route": a.route, "correct": a.correct, "total": a.total,
        "hints_used": a.hints_used, "created_at": a.created_at} for a in series]}

@router.get("/topics/{topic_id}/series")
async def start_adaptive_series(topic_id: int, user=Depends(require_student), db: AsyncSession=Depends(get_db)):
    await _student_topic(db, topic_id, user)
    state = (await db.execute(select(AdaptiveRouteState).where(
        AdaptiveRouteState.student_id == int(user["sub"]), AdaptiveRouteState.topic_id == topic_id))).scalar_one_or_none()
    if not state: raise HTTPException(400, "Сначала пройдите диагностику")
    questions = await _approved_questions(db, topic_id)
    if not questions: raise HTTPException(400, "По этой теме пока нет одобренных вопросов")
    chosen = _choose_distinct_families(questions, route=state.route)
    views = {q.id: _randomized_question(q, state.route) for q in chosen}
    session = AdaptiveQuizSession(id=str(uuid.uuid4()), student_id=int(user["sub"]), topic_id=topic_id,
        mode="series", route=state.route, question_ids=[q.id for q in chosen],
        option_orders={str(q.id): views[q.id][1] for q in chosen})
    db.add(session); await db.commit()
    return {"session_id": session.id, "topic_id": topic_id, "route": state.route, "total": len(chosen),
        "questions": [views[q.id][0] for q in chosen]}

@router.post("/series/{session_id}/hint")
async def request_series_hint(session_id: str, question_id: int, user=Depends(require_student), db: AsyncSession=Depends(get_db)):
    session = await db.get(AdaptiveQuizSession, session_id)
    if (not session or session.student_id != int(user["sub"]) or session.mode != "series"
            or session.consumed or question_id not in session.question_ids):
        raise HTTPException(404, "Серия или вопрос недоступны")
    state = (await db.execute(select(AdaptiveRouteState).where(
        AdaptiveRouteState.student_id == int(user["sub"]), AdaptiveRouteState.topic_id == session.topic_id))).scalar_one_or_none()
    if not state or state.route != session.route:
        raise HTTPException(409, "Маршрут изменился. Начните новую серию.")
    limit = 2 if session.route == "A" else 1 if session.route == "B" else 0
    if not limit: raise HTTPException(403, "На этом маршруте подсказки не предусмотрены")
    q = await db.get(AdaptiveQuestion, question_id)
    hints = (q.hints or [])[:limit] if q and q.status == "approved" else []
    used = dict(session.hints_by_question or {})
    index = int(used.get(str(question_id), 0))
    if index >= len(hints): raise HTTPException(400, "Подсказки закончились")
    used[str(question_id)] = index + 1
    session.hints_by_question = used
    await db.commit()
    return {"hint": hints[index], "used": index + 1, "available": len(hints)}

@router.post("/topics/{topic_id}/series")
async def submit_adaptive_series(topic_id: int, data: SeriesSubmit, user=Depends(require_student), db: AsyncSession=Depends(get_db)):
    await _student_topic(db, topic_id, user)
    state = (await db.execute(select(AdaptiveRouteState).where(
        AdaptiveRouteState.student_id == int(user["sub"]), AdaptiveRouteState.topic_id == topic_id))).scalar_one_or_none()
    if not state: raise HTTPException(400, "Сначала пройдите диагностику")
    session = await db.get(AdaptiveQuizSession, data.session_id)
    if (not session or session.student_id != int(user["sub"]) or session.topic_id != topic_id
            or session.mode != "series" or session.consumed or session.route != state.route):
        raise HTTPException(409, "Серия уже завершена или маршрут изменился. Начните новую серию.")
    if {int(k) for k in data.answers} != set(session.question_ids):
        raise HTTPException(400, "Нужно ответить на все вопросы этой серии")
    questions = {q.id: q for q in await _approved_questions(db, topic_id)}
    if not data.answers or any(qid not in questions for qid in data.answers): raise HTTPException(400, "В ответах есть недоступные вопросы")
    hints_used = sum((session.hints_by_question or {}).values())
    correct = 0
    feedback = {}
    for qid, answer in data.answers.items():
        q = questions[qid]
        variant = q.advanced if state.route == "D" and q.advanced else None
        expected = (variant or {}).get("correct", q.correct_option)
        chosen = answer.get("answer") if isinstance(answer, dict) else answer
        order = session.option_orders.get(str(qid), {}).get("main", [])
        main_ok = isinstance(chosen, int) and 0 <= chosen < len(order) and order[chosen] == expected
        is_correct = main_ok
        why_ok = None
        if state.route == "C" and q.why:
            why_choice = answer.get("why") if isinstance(answer, dict) else None
            why_order = session.option_orders.get(str(qid), {}).get("why", [])
            why_ok = isinstance(why_choice, int) and 0 <= why_choice < len(why_order) and why_order[why_choice] == q.why.get("correct")
            is_correct = is_correct and why_ok
        correct += int(is_correct)
        feedback[str(qid)] = {"correct": is_correct, "main_correct": main_ok,
            "why_correct": why_ok, "explanation": (variant or {}).get("explanation", q.explanation)}
    old_route = state.route
    new_route, reason = await revise_state_after_series(db, state, correct, len(data.answers), hints_used, data.answers)
    session.consumed = True
    await db.commit()
    title, description = ROUTE_INFO[new_route]
    return {"correct": correct, "total": len(data.answers), "hints_used": hints_used,
        "previous_route": old_route, "route": new_route, "route_title": title,
        "route_description": description, "reason": reason, "changed": old_route != new_route,
        "answer_feedback": feedback}

@router.post("/topics")
async def create_topic(data: TopicCreate, user=Depends(require_roles("teacher", "admin")), db: AsyncSession=Depends(get_db)):
    payload = data.model_dump(exclude={"course_id"})
    payload["approval_status"] = "approved" if user["role"] == "admin" else "pending"
    if payload["is_published"] and data.course_id is None:
        raise HTTPException(400, "Сначала привяжите тему к курсу")
    topic = LearningTopic(**payload, created_by=int(user["sub"]))
    db.add(topic); await db.flush()
    if data.course_id is not None:
        course = await db.get(Course, data.course_id)
        if not course or (user["role"] != "admin" and course.teacher_id != int(user["sub"])):
            raise HTTPException(404, "Курс не найден")
        db.add(LearningTopicCourse(topic_id=topic.id, course_id=course.id))
    # Every new topic starts with one editable component so the teacher can
    # immediately open the question bank and use the prepared demo generator.
    db.add(TopicComponent(topic_id=topic.id, title=f"Основы темы: {topic.title}",
                          description="Автоматически созданный раздел для вопросов темы.", sort_order=0))
    await db.commit(); await db.refresh(topic)
    return {"id": topic.id, "title": topic.title, "discipline": topic.discipline,
        "approval_status": topic.approval_status, "is_published": topic.is_published}

@router.get("/topics")
async def list_topics(user=Depends(get_current_user), db: AsyncSession=Depends(get_db)):
    result = await db.execute(select(LearningTopic).join(LearningTopicCourse,
        LearningTopicCourse.topic_id == LearningTopic.id).join(Course,
        Course.id == LearningTopicCourse.course_id).join(CourseMember,
        CourseMember.course_id == LearningTopicCourse.course_id).where(
        LearningTopic.is_published.is_(True), LearningTopic.approval_status == "approved",
        Course.approval_status == "approved", CourseMember.user_id == int(user["sub"])).order_by(LearningTopic.id))
    return [{"id": t.id, "title": t.title, "discipline": t.discipline, "description": t.description} for t in result.scalars().unique().all()]

@router.get("/teacher/topics")
async def teacher_topics(user=Depends(require_teacher), db: AsyncSession=Depends(get_db)):
    result = await db.execute(select(LearningTopic).join(LearningTopicCourse,
        LearningTopicCourse.topic_id == LearningTopic.id).join(Course,
        Course.id == LearningTopicCourse.course_id).where(
        LearningTopic.created_by == int(user["sub"]), Course.status == "active")
        .order_by(LearningTopic.id))
    topics = result.scalars().unique().all()
    output = []
    for topic in topics:
        components = (await db.execute(select(TopicComponent).where(
            TopicComponent.topic_id == topic.id).order_by(TopicComponent.sort_order))).scalars().all()
        output.append({"id": topic.id, "title": topic.title, "discipline": topic.discipline,
            "description": topic.description, "is_published": topic.is_published,
            "approval_status": topic.approval_status, "moderation_note": topic.moderation_note,
            "course_id": (await db.execute(select(LearningTopicCourse.course_id).where(LearningTopicCourse.topic_id == topic.id))).scalars().first(),
            "components": [{"id": c.id, "title": c.title, "description": c.description} for c in components]})
    return output

@router.patch("/topics/{topic_id}")
async def update_topic(topic_id: int, data: TopicUpdate, user=Depends(require_teacher), db: AsyncSession=Depends(get_db)):
    topic = await db.get(LearningTopic, topic_id)
    if not topic or topic.created_by != int(user["sub"]):
        raise HTTPException(404, "Topic not found")
    changes = data.model_dump(exclude_unset=True)
    for key,value in changes.items(): setattr(topic,key,value)
    if changes:
        topic.approval_status = "pending"
        topic.moderation_note = None
        topic.is_published = False
    await db.commit()
    return {"id": topic.id, "approval_status": topic.approval_status}

@router.patch("/topics/{topic_id}/publish")
async def publish_topic(topic_id: int, published: bool, user=Depends(require_teacher), db: AsyncSession=Depends(get_db)):
    topic = await db.get(LearningTopic, topic_id)
    if not topic or topic.created_by != int(user["sub"]): raise HTTPException(404, "Topic not found")
    if published and topic.approval_status != "approved":
        raise HTTPException(409, "Тема должна пройти модерацию администратора")
    if published:
        course_id = (await db.execute(select(LearningTopicCourse.course_id)
            .where(LearningTopicCourse.topic_id == topic_id))).scalars().first()
        course = await db.get(Course, course_id) if course_id else None
        if not course or course.approval_status != "approved":
            raise HTTPException(409, "Сначала дождитесь одобрения курса администратором")
    if published and not (await db.execute(select(LearningTopicCourse.id).where(LearningTopicCourse.topic_id == topic_id))).first():
        raise HTTPException(400, "Сначала привяжите тему к курсу")
    if published:
        approved = await _approved_questions(db, topic_id)
        kinds = {kind: sum(q.kind == kind for q in approved) for kind in ("theory", "practice")}
        if kinds["theory"] < 2 or kinds["practice"] < 2:
            raise HTTPException(400, "Для публикации нужны минимум 2 проверенных вопроса теории и 2 практики без демонстрационных текстов")
    topic.is_published = published
    await db.commit()
    return {"id": topic.id, "is_published": topic.is_published}

@router.post("/topics/{topic_id}/submit-for-review")
async def submit_topic_for_review(topic_id: int, user=Depends(require_teacher), db: AsyncSession=Depends(get_db)):
    topic = await db.get(LearningTopic, topic_id)
    if not topic or topic.created_by != int(user["sub"]):
        raise HTTPException(404, "Topic not found")
    topic.approval_status = "pending"
    topic.moderation_note = None
    topic.is_published = False
    await db.commit()
    return {"id": topic.id, "approval_status": topic.approval_status}

@router.post("/topics/{topic_id}/components")
async def add_component(topic_id: int, data: ComponentCreate, user=Depends(require_teacher), db: AsyncSession=Depends(get_db)):
    topic = await db.get(LearningTopic, topic_id)
    if not topic or topic.created_by != int(user["sub"]): raise HTTPException(404, "Topic not found")
    component = TopicComponent(topic_id=topic_id, **data.model_dump())
    db.add(component); await db.commit(); await db.refresh(component)
    return {"id": component.id, "title": component.title}


@router.post("/components/{component_id}/generate-demo-questions")
async def generate_demo_questions(component_id: int, user=Depends(require_teacher), db: AsyncSession=Depends(get_db)):
    """Create a prepared, deterministic question set for the demonstration button.

    This intentionally does not call an AI provider. The generated questions are
    marked pending so the administrator can review them before publication.
    """
    component = await db.get(TopicComponent, component_id)
    topic = await db.get(LearningTopic, component.topic_id) if component else None
    if not topic or topic.created_by != int(user["sub"]):
        raise HTTPException(404, "Component not found")
    existing = (await db.execute(select(AdaptiveQuestion.variant_family).where(
        AdaptiveQuestion.component_id == component_id,
        AdaptiveQuestion.variant_family.like("demo-generated-%")
    ))).scalars().all()
    rounds = []
    for family in existing:
        try:
            rounds.append(int(str(family).split("-r", 1)[1].split("-", 1)[0]))
        except (IndexError, ValueError):
            continue
    round_no = max(rounds, default=0) + 1
    if round_no > 5:
        return {"created": 0, "round": 5,
                "message": "Все 5 подготовленных вариантов уже отправлены на проверку.", "status": "pending"}
    title = topic.title
    round_labels = ["Базовая проверка", "Ситуационный разбор", "Контроль ошибок", "Практическая проверка", "Итоговый перенос"]
    label = round_labels[round_no - 1]
    seed = [
        ("theory", f"Какую основную задачу решает тема «{title}»?", ["Объясняет ключевой принцип и порядок действий", "Заменяет проверку результата", "Отменяет требования безопасности", "Нужна только для оформления"], 0),
        ("practice", f"С чего начать практическую работу по теме «{title}»?", ["Сформулировать цель, проверить условия и подготовить рабочее место", "Сразу изменить все параметры", "Пропустить проверку оборудования", "Начать с произвольного ответа"], 0),
        ("theory", "Зачем фиксировать исходные условия перед выполнением задания?", ["Чтобы сравнить результат и найти причину ошибки", "Чтобы не выполнять работу", "Чтобы заменить объяснение", "Чтобы скрыть изменения"], 0),
        ("practice", "Что делать, если результат не совпадает с ожидаемым?", ["Остановиться безопасно и проверять причины по одной", "Увеличить нагрузку без проверки", "Удалить журнал", "Продолжить без изменений"], 0),
        ("theory", "Какой признак показывает, что решение нужно проверить повторно?", ["Нарушено условие, порядок действий или контрольное значение", "Ответ записан аккуратно", "Рабочее место убрано", "Есть название темы"], 0),
        ("practice", "Как лучше оформить результат учебной работы?", ["Указать исходные данные, шаги, наблюдение и вывод", "Оставить только итоговое число", "Не записывать замечания", "Скопировать чужой результат"], 0),
        ("theory", "Почему безопасность проверяют до включения оборудования?", ["Ошибка до запуска дешевле и безопаснее, чем неисправность во время работы", "Так быстрее пропустить этап", "Это нужно только для отчёта", "Безопасность заменяет настройку"], 0),
        ("practice", "Что следует изменить при повторной попытке, если первая завершилась ошибкой?", ["Одну проверяемую причину и записать эффект изменения", "Все настройки одновременно", "Только цвет интерфейса", "Ничего не проверять"], 0),
        ("theory", "Какой способ помогает отличить ошибку теории от ошибки исполнения?", ["Сопоставить объяснение, схему/алгоритм и фактическое наблюдение", "Оценить скорость работы", "Удалить исходные данные", "Сменить тему"], 0),
        ("practice", "Какой итог можно считать готовым для передачи преподавателю?", ["Есть проверенный результат, объяснение и указаны ограничения", "Есть только название файла", "Нет описания действий", "Результат получен случайно"], 0),
    ]
    context = f"{topic.title} {topic.discipline}".casefold()
    specific = []
    if "arduino" in context:
        specific = [
            ("theory", "Что выполняют setup() и loop() в скетче Arduino?", ["Настройку один раз и повторяемую основную логику", "Только загрузку файла", "Только измерение сопротивления", "Только питание платы"], 0),
            ("practice", "После выбора платы Arduino IDE не видит порт. Что проверить?", ["Кабель, драйвер, подключение платы и выбранный порт", "Сменить алгоритм loop()", "Замкнуть 5V и GND", "Удалить проект"], 0),
            ("theory", "Зачем нужен общий GND между Arduino и датчиком?", ["Для общего электрического ориентира сигнала", "Для увеличения тактовой частоты", "Для замены резистора", "Для удаления ошибок компиляции"], 0),
            ("practice", "Как безопасно проверить кнопку на макете?", ["Отключить питание перед изменением схемы и вывести состояние в Serial Monitor", "Подать неизвестное напряжение", "Соединить два выхода", "Пропустить проверку распиновки"], 0),
        ]
    elif "labview" in context:
        specific = [
            ("theory", "Из каких частей состоит виртуальный прибор VI?", ["Front Panel и Block Diagram", "Только окно ошибок", "Только файл отчёта", "Плата и припой"], 0),
            ("practice", "Почему узел LabVIEW не выполняется?", ["На один из входов ещё не поступили данные или есть ошибка типа", "Он расположен справа", "У него есть название", "Открыт Front Panel"], 0),
            ("theory", "Для чего нужен Shift Register?", ["Для передачи значения между итерациями цикла", "Для выбора COM-порта", "Для питания датчика", "Для печати отчёта"], 0),
            ("practice", "Что сделать при Broken Run Arrow?", ["Открыть список ошибок и проверить связи и типы данных", "Удалить все провода", "Отключить диагностику", "Запустить робота в Auto"], 0),
        ]
    elif "пайк" in context:
        specific = [
            ("theory", "Зачем горячее жало возвращают в подставку?", ["Чтобы снизить риск ожога и возгорания", "Чтобы ускорить компиляцию", "Чтобы зарядить плату", "Чтобы проверить порт"], 0),
            ("practice", "Что сделать перед удалением перемычки припоя?", ["Отключить питание и зафиксировать плату", "Увеличить ток макета", "Добавить припой", "Продолжить работу под напряжением"], 0),
            ("theory", "Как выглядит качественная пайка?", ["Ровно смачивает площадку и вывод, без трещин и перемычек", "Имеет рыхлый тусклый шарик", "Соединяет соседние площадки", "Держится только на изоляции"], 0),
            ("practice", "Почему деталь нельзя двигать при затвердевании?", ["Движение создаёт трещину и ненадёжный контакт", "Так включается вытяжка", "Так меняется порт", "Это улучшает смачивание"], 0),
        ]
    elif "электромонтаж" in context:
        specific = [
            ("theory", "Как подключают вольтметр?", ["Параллельно измеряемой нагрузке", "Последовательно вместо предохранителя", "Прямо на короткое замыкание", "Только к заземлению"], 0),
            ("practice", "Что делать при повреждённой изоляции?", ["Отключить участок и заменить или восстановить провод по инструкции", "Продолжить испытание", "Увеличить напряжение", "Закрыть повреждение рукой"], 0),
            ("theory", "Для чего нужен предохранитель?", ["Для отключения цепи при чрезмерном токе", "Для измерения температуры", "Для увеличения мощности", "Для замены выключателя всегда"], 0),
            ("practice", "Когда можно использовать омметр?", ["После отключения питания и разрядки цепи", "На включённом макете", "При замкнутом источнике", "Только во время пайки"], 0),
        ]
    elif "мдк" in context or "мехатрон" in context or "робот" in context or "плк" in context:
        specific = [
            ("theory", "Что делает обратная связь в мехатронной системе?", ["Сравнивает заданное и фактическое состояние", "Удаляет журнал событий", "Заменяет рабочий орган", "Отключает все датчики"], 0),
            ("practice", "Что сохранить перед изменением программы ПЛК?", ["Резервную копию и номер версии", "Только цвет интерфейса", "Случайный файл", "Ничего"], 0),
            ("theory", "Что входит в робототехнический комплекс?", ["Манипулятор, приводы, контроллер, датчики и безопасность", "Только монитор", "Только кабель USB", "Только корпус"], 0),
            ("practice", "С чего начать диагностику неверного положения робота?", ["Проверить питание, датчик, проводку и диагностические сообщения", "Отключить аварийную остановку", "Сразу изменить все параметры", "Удалить программу"], 0),
        ]
    if specific:
        seed = specific + seed[:len(seed) - len(specific)]
    for index, (kind, prompt, options, correct) in enumerate(seed, 1):
        prompt = f"{label}: {prompt}"
        difficulty = "easy" if index <= 4 else "standard" if index <= 8 else "hard"
        db.add(AdaptiveQuestion(
            component_id=component_id, kind=kind, difficulty=difficulty, prompt=prompt, options=options,
            correct_option=correct,
            explanation="Ответ выбран по базовому алгоритму учебной работы; преподаватель проверяет формулировку перед публикацией.",
            sample="Разберите условие, назовите известные данные и покажите один проверочный шаг.",
            algorithm="1. Определите цель. 2. Проверьте условия. 3. Выполните действие. 4. Сравните результат.",
            hints=["Сверьте вопрос с теорией темы.", "Проверьте безопасность и порядок действий."],
            why={"text": "Почему этот вариант соответствует алгоритму?", "options": ["Он учитывает условие и проверку результата.", "Он выбран без анализа."], "correct": 0},
            variant_family=f"demo-generated-{component_id}-r{round_no}-{index}",
            status="pending", source_citation=f"Заготовка демонстрационного режима · {label}"
        ))
    await db.commit()
    return {"created": len(seed), "round": round_no,
            "message": f"Вариант {round_no} из 5 отправлен администратору на проверку.", "status": "pending"}

@router.post("/components/{component_id}/questions")
async def add_question(component_id: int, data: QuestionCreate, user=Depends(require_teacher), db: AsyncSession=Depends(get_db)):
    component = await db.get(TopicComponent, component_id)
    if not component: raise HTTPException(404, "Component not found")
    topic = await db.get(LearningTopic, component.topic_id)
    if not topic or topic.created_by != int(user["sub"]): raise HTTPException(404, "Component not found")
    if data.correct_option >= len(data.options): raise HTTPException(400, "correct_option is outside options")
    q = DiagnosticQuestion(component_id=component_id, **data.model_dump())
    db.add(q); await db.commit(); await db.refresh(q)
    return {"id": q.id, "component_id": component_id}

@router.post("/topics/{topic_id}/diagnostics")
async def submit_diagnostic(topic_id: int, data: DiagnosticSubmit, user=Depends(require_student), db: AsyncSession=Depends(get_db)):
    topic = await db.get(LearningTopic, topic_id)
    await _student_topic(db, topic_id, user)
    result = await db.execute(select(DiagnosticQuestion).join(TopicComponent).where(TopicComponent.topic_id == topic_id))
    questions = result.scalars().all()
    if not questions: raise HTTPException(400, "No diagnostic questions configured")
    by_component = {}
    checked = {}
    for q in questions:
        if q.id not in data.answers: continue
        ok = data.answers[q.id] == q.correct_option
        checked[str(q.id)] = {"correct": ok, "explanation": q.explanation}
        by_component.setdefault(q.component_id, []).append(1 if ok else 0)
    if not checked: raise HTTPException(400, "No recognized answers provided")
    scores = {cid: round(sum(vals)/len(vals)*100, 1) for cid, vals in by_component.items()}
    total = round(sum(1 for x in checked.values() if x["correct"])/len(checked)*100, 1)
    attempt = DiagnosticAttempt(student_id=int(user["sub"]), topic_id=topic_id,
        component_scores={str(k): v for k,v in scores.items()}, total_score=total, answers=data.answers)
    db.add(attempt)
    await build_route(db, int(user["sub"]), topic_id, scores)
    await db.commit()
    return {"attempt_id": attempt.id, "total_score": total, "component_scores": scores,
            "answer_feedback": checked, "message": "Маршрут сформирован по результатам диагностики"}

@router.get("/me/route/{topic_id}", response_model=list[RouteStepOut])
async def my_route(topic_id: int, user=Depends(require_student), db: AsyncSession=Depends(get_db)):
    result = await db.execute(select(LearningRouteStep).where(
        LearningRouteStep.student_id == int(user["sub"]), LearningRouteStep.topic_id == topic_id
    ).order_by(LearningRouteStep.sort_order))
    return result.scalars().all()

@router.post("/steps/{step_id}/complete")
async def complete_step(step_id: int, user=Depends(require_student), db: AsyncSession=Depends(get_db)):
    step = await db.get(LearningRouteStep, step_id)
    if not step or step.student_id != int(user["sub"]): raise HTTPException(404, "Step not found")
    step.status = "completed"; step.completed_at = datetime.now(timezone.utc)
    await db.commit()
    return {"id": step.id, "status": step.status, "completed_at": step.completed_at}

@router.get("/teacher/topics/{topic_id}/analytics")
async def topic_analytics(topic_id: int, user=Depends(require_teacher), db: AsyncSession=Depends(get_db)):
    topic = await db.get(LearningTopic, topic_id)
    if not topic or topic.created_by != int(user["sub"]): raise HTTPException(404, "Topic not found")
    components = (await db.execute(select(TopicComponent).where(TopicComponent.topic_id == topic_id))).scalars().all()
    attempts = (await db.execute(select(DiagnosticAttempt).where(DiagnosticAttempt.topic_id == topic_id))).scalars().all()
    data = []
    for c in components:
        vals = [float(a.component_scores.get(str(c.id), 0)) for a in attempts if str(c.id) in a.component_scores]
        data.append({"component_id": c.id, "component": c.title, "attempts": len(vals),
                     "average_score": round(sum(vals)/len(vals), 1) if vals else None})
    states = (await db.execute(select(AdaptiveRouteState).where(
        AdaptiveRouteState.topic_id == topic_id))).scalars().all()
    theory_scores = [s.theory_score / s.theory_max * 100 for s in states if s.theory_max]
    practice_scores = [s.practice_score / s.practice_max * 100 for s in states if s.practice_max]
    route_counts = {route: sum(s.route == route for s in states) for route in ROUTE_INFO}
    return {"topic_id": topic_id, "title": topic.title, "attempts": len(attempts), "components": data,
        "students_with_route": len(states),
        "theory_average": round(sum(theory_scores) / len(theory_scores), 1) if theory_scores else None,
        "practice_average": round(sum(practice_scores) / len(practice_scores), 1) if practice_scores else None,
        "route_counts": route_counts}

@router.get("/teacher/topics/{topic_id}/students")
async def topic_students(topic_id: int, user=Depends(require_teacher), db: AsyncSession = Depends(get_db)):
    topic = await db.get(LearningTopic, topic_id)
    if not topic or topic.created_by != int(user["sub"]):
        raise HTTPException(404, "Topic not found")
    course_ids = (await db.execute(select(LearningTopicCourse.course_id).where(
        LearningTopicCourse.topic_id == topic_id))).scalars().all()
    if not course_ids:
        return {"topic_id": topic_id, "students": []}
    students = (await db.execute(select(User).join(CourseMember, CourseMember.user_id == User.id)
        .where(CourseMember.course_id.in_(course_ids), User.role == "student")
        .distinct().order_by(User.full_name, User.email))).scalars().all()
    items = []
    for student in students:
        state = (await db.execute(select(AdaptiveRouteState).where(
            AdaptiveRouteState.student_id == student.id,
            AdaptiveRouteState.topic_id == topic_id))).scalar_one_or_none()
        latest = (await db.execute(select(DiagnosticAttempt).where(
            DiagnosticAttempt.student_id == student.id,
            DiagnosticAttempt.topic_id == topic_id).order_by(DiagnosticAttempt.created_at.desc()).limit(1)
        )).scalars().first()
        series_ids = (await db.execute(select(AdaptiveSeriesAttempt.id).where(
            AdaptiveSeriesAttempt.student_id == student.id,
            AdaptiveSeriesAttempt.topic_id == topic_id))).scalars().all()
        items.append({"id": student.id, "full_name": student.full_name, "email": student.email,
            "route": state.route if state else None, "route_reason": state.reason if state else None,
            "theory_score": state.theory_score if state else None,
            "theory_max": state.theory_max if state else None,
            "practice_score": state.practice_score if state else None,
            "practice_max": state.practice_max if state else None,
            "diagnostic_score": round(latest.total_score, 1) if latest else None,
            "last_diagnostic_at": latest.created_at if latest else None,
            "series_count": len(series_ids)})
    return {"topic_id": topic_id, "students": items}

@router.patch("/teacher/topics/{topic_id}/students/{student_id}/route")
async def change_student_route(topic_id: int, student_id: int, data: TeacherRouteUpdate,
                               user=Depends(require_teacher), db: AsyncSession = Depends(get_db)):
    topic = await db.get(LearningTopic, topic_id)
    if not topic or topic.created_by != int(user["sub"]):
        raise HTTPException(404, "Topic not found")
    course_ids = (await db.execute(select(LearningTopicCourse.course_id).where(
        LearningTopicCourse.topic_id == topic_id))).scalars().all()
    enrolled = course_ids and (await db.execute(select(CourseMember.id).where(
        CourseMember.course_id.in_(course_ids), CourseMember.user_id == student_id))).first()
    student = await db.get(User, student_id)
    if not enrolled or not student or student.role != "student":
        raise HTTPException(404, "Student not found in this topic's course")
    state = (await db.execute(select(AdaptiveRouteState).where(
        AdaptiveRouteState.student_id == student_id,
        AdaptiveRouteState.topic_id == topic_id))).scalar_one_or_none()
    note = f"Решение преподавателя: {data.reason.strip()}"
    if state is None:
        state = AdaptiveRouteState(student_id=student_id, topic_id=topic_id,
            theory_score=0, theory_max=0, practice_score=0, practice_max=0,
            route=data.route, reason=note)
        db.add(state)
    else:
        state.route, state.reason = data.route, note
    log_event(db, int(user["sub"]), "route.teacher_override", "topic", topic_id,
        {"student_id": student_id, "route": data.route, "reason": data.reason.strip()})
    await db.commit()
    return {"student_id": student_id, "route": state.route, "reason": state.reason}
