"""Teacher tools for importing work programs and rights-cleared course materials."""
import io
import re
import zipfile
import csv
from xml.etree import ElementTree

import pdfplumber
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rbac import require_teacher
from app.db.session import get_db
from app.models.adaptive import (LearningTopic, LearningTopicCourse, TopicComponent, AdaptiveQuestion,
    DiagnosticAttempt, AdaptiveRouteState, AdaptiveSeriesAttempt)
from app.models.org import CourseMaterial, WorkProgramTopic, CourseMember
from app.models.user import User
from app.services.org import get_course_or_404, ensure_course_manager
from app.schemas.adaptive import RichQuestionCreate

router = APIRouter(prefix="/courses", tags=["Course content"])
MAX_BYTES = 15 * 1024 * 1024
MAX_TEXT = 600_000


def _parse_topics(text: str):
    lines = [" ".join(x.replace("\u00a0", " ").split()) for x in text.splitlines()]
    lines = [x for x in lines if x]
    rows, seen, section = [], set(), ""
    for line in lines:
        sec = re.match(r"^(?:раздел|модуль|часть)\s+(\d+)\s*[.):\-–—]*\s*(.*)$", line, re.I)
        if sec:
            name = sec.group(2).strip(" .;:,–—-")
            section = f"Раздел {sec.group(1)}" + (f". {name}" if name else "")
            continue
        topic = re.match(r"^тема\s+(\d+(?:\.\d+)*)\s*[.):\-–—]*\s*(.*)$", line, re.I)
        if not topic:
            topic = re.match(r"^(\d+(?:\.\d+)+)\.?\s+(.+)$", line)
        if topic:
            code, title = topic.group(1), topic.group(2).strip(" .;:,–—-")
            if code not in seen and title:
                rows.append({"section": section, "code": code, "title": title[:200]})
                seen.add(code)
    if not rows and 2 <= len(lines) <= 40 and all(3 <= len(line) <= 150 for line in lines):
        for line in lines:
            match = re.match(r"^(\d+(?:\.\d+)+)\.?\s+(.+)$", line)
            rows.append({"section": "", "code": match.group(1) if match else "",
                         "title": (match.group(2) if match else re.sub(r"^\s*(?:\d+[.)]|[-•*–—·])\s+", "", line))[:200]})
    rows = rows[:60]
    if not rows:
        raise HTTPException(400, "Не удалось найти темы в программе. Нужны строки вида «Тема 1.1. Название».")
    return rows


async def _extract(file: UploadFile):
    name = (file.filename or "").strip()
    raw = await file.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise HTTPException(413, "Файл должен быть не больше 15 МБ")
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    try:
        if ext in ("txt", "md"):
            text = raw.decode("utf-8-sig")
        elif ext == "pdf":
            with pdfplumber.open(io.BytesIO(raw)) as pdf:
                text = "\n".join(p.extract_text() or "" for p in pdf.pages)
        elif ext == "docx":
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                root = ElementTree.fromstring(archive.read("word/document.xml"))
            ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            text = "\n".join("".join(t.text or "" for t in p.findall(".//w:t", ns)) for p in root.findall(".//w:p", ns))
        else:
            raise HTTPException(400, "Поддерживаются файлы DOCX, PDF, TXT и MD")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, "Не получилось прочитать файл. Проверьте формат и содержимое.") from exc
    text = text.strip()
    if not text:
        raise HTTPException(400, "В файле не найден текст (сканированные PDF не распознаются)")
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT]
    return name[:255] or "Без названия", text


class ProgramTopicIn(BaseModel):
    section: str = Field(default="", max_length=255)
    code: str = Field(default="", max_length=40)
    title: str = Field(min_length=2, max_length=200)


class ProgramImport(BaseModel):
    topics: list[ProgramTopicIn] = Field(min_length=1, max_length=60)
    replace_existing: bool = False


class QuestionBankImportRow(RichQuestionCreate):
    topic: str = Field(min_length=2, max_length=255)
    component: str = Field(default="", max_length=255)
    source_citation: str | None = Field(default=None, max_length=500)


class QuestionBankImport(BaseModel):
    questions: list[QuestionBankImportRow] = Field(min_length=1, max_length=2000)


@router.post("/{course_id}/program/parse")
async def parse_work_program(course_id: int, file: UploadFile = File(...),
                             user=Depends(require_teacher), db: AsyncSession = Depends(get_db)):
    course = await get_course_or_404(db, course_id)
    ensure_course_manager(course, user)
    _, text = await _extract(file)
    return {"topics": _parse_topics(text)}


@router.post("/{course_id}/program/import")
async def import_work_program(course_id: int, data: ProgramImport,
                              user=Depends(require_teacher), db: AsyncSession = Depends(get_db)):
    course = await get_course_or_404(db, course_id)
    ensure_course_manager(course, user)
    existing = (await db.execute(select(WorkProgramTopic).where(WorkProgramTopic.course_id == course_id))).scalars().all()
    if existing and not data.replace_existing:
        raise HTTPException(409, "В курсе уже есть программа. Подтвердите замену или добавьте темы вручную.")
    if existing:
        old_topic_ids = [item.topic_id for item in existing]
        for item in existing:
            await db.delete(item)
        for topic_id in old_topic_ids:
            topic = await db.get(LearningTopic, topic_id)
            if topic:
                await db.delete(topic)
    for position, item in enumerate(data.topics):
        topic = LearningTopic(title=item.title, discipline=course.discipline or "Электротехника",
            description=f"Тема {item.code}" if item.code else None, created_by=int(user["sub"]), is_published=False)
        db.add(topic)
        await db.flush()
        db.add(LearningTopicCourse(topic_id=topic.id, course_id=course_id))
        db.add(WorkProgramTopic(course_id=course_id, topic_id=topic.id,
            code=item.code or None, section=item.section or None, position=position))
        db.add(TopicComponent(topic_id=topic.id, title=item.title, description="", sort_order=0))
    await db.commit()
    return {"created": len(data.topics), "published": False}


@router.post("/{course_id}/question-bank/import")
async def import_question_bank(course_id: int, file: UploadFile = File(...),
                               user=Depends(require_teacher), db: AsyncSession = Depends(get_db)):
    course = await get_course_or_404(db, course_id)
    ensure_course_manager(course, user)
    if not (file.filename or "").lower().endswith(".json"):
        raise HTTPException(400, "Загрузите файл банка вопросов в формате JSON")
    raw = await file.read(10 * 1024 * 1024 + 1)
    if len(raw) > 10 * 1024 * 1024:
        raise HTTPException(413, "Файл банка должен быть не больше 10 МБ")
    try:
        payload = QuestionBankImport.model_validate_json(raw)
    except Exception as exc:
        raise HTTPException(400, "Проверьте JSON-файл: используйте шаблон загрузки") from exc

    linked_topics = (await db.execute(select(LearningTopic).join(LearningTopicCourse,
        LearningTopicCourse.topic_id == LearningTopic.id).where(
        LearningTopicCourse.course_id == course_id, LearningTopic.created_by == int(user["sub"])
    ))).scalars().unique().all()
    topic_map = {}
    for topic in linked_topics:
        topic_map.setdefault(topic.title.strip().casefold(), []).append(topic)
    prepared = []
    for index, row in enumerate(payload.questions, start=1):
        matches = topic_map.get(row.topic.strip().casefold(), [])
        if len(matches) != 1:
            reason = "тема не найдена в этом курсе" if not matches else "название темы неоднозначно"
            raise HTTPException(400, f"Вопрос {index}: {reason}: «{row.topic}»")
        if row.correct_option >= len(row.options):
            raise HTTPException(400, f"Вопрос {index}: correct_option выходит за список options")
        for key, value in (("why", row.why), ("advanced", row.advanced)):
            if value and (not isinstance(value.get("options"), list) or len(value["options"]) < 2
                          or not isinstance(value.get("correct"), int)
                          or not 0 <= value["correct"] < len(value["options"])):
                raise HTTPException(400, f"Вопрос {index}: проверьте варианты и верный ответ в поле {key}")
        prepared.append((index, row, matches[0]))

    components_by_topic = {}
    for _, row, topic in prepared:
        title = row.component.strip() or topic.title
        key = (topic.id, title.casefold())
        if key not in components_by_topic:
            component = (await db.execute(select(TopicComponent).where(
                TopicComponent.topic_id == topic.id
            ))).scalars().all()
            components_by_topic[key] = next((item for item in component
                if item.title.strip().casefold() == title.casefold()), None)
            if components_by_topic[key] is None:
                components_by_topic[key] = TopicComponent(topic_id=topic.id, title=title, sort_order=len(component))
                db.add(components_by_topic[key])
                await db.flush()

    for _, row, topic in prepared:
        component_title = row.component.strip() or topic.title
        component = components_by_topic[(topic.id, component_title.casefold())]
        data = row.model_dump(exclude={"topic", "component", "source_citation"})
        db.add(AdaptiveQuestion(component_id=component.id, **data,
            source_citation=row.source_citation, status="pending"))
    await db.commit()
    return {"created": len(prepared), "status": "draft_review_required"}


@router.post("/{course_id}/materials", status_code=201)
async def upload_material(course_id: int, file: UploadFile = File(...), source: str = Form(default=""),
                          rights_confirmed: bool = Form(...), user=Depends(require_teacher),
                          db: AsyncSession = Depends(get_db)):
    course = await get_course_or_404(db, course_id)
    ensure_course_manager(course, user)
    if not rights_confirmed:
        raise HTTPException(400, "Подтвердите право использовать материал в учебном курсе")
    # Источник — необязательная подпись. Для демонстрации достаточно имени файла.
    source = (source or "").strip() or (file.filename or "Материал курса")
    if len(source) > 500:
        source = source[:500]
    name, text = await _extract(file)
    item = CourseMaterial(course_id=course_id, name=name, source=source, extracted_text=text,
        rights_confirmed=True, uploaded_by=int(user["sub"]))
    db.add(item)
    # Demo theory files carry a «ТЕМА:» header. Create the linked topic and
    # its first component so the upload immediately appears in moderation.
    topic_match = re.search(r"^ТЕМА\s*:\s*(.+)$", text, re.I | re.M)
    discipline_match = re.search(r"^ДИСЦИПЛИНА\s*:\s*(.+)$", text, re.I | re.M)
    created_topic = None
    if topic_match:
        topic_title = topic_match.group(1).strip()[:255]
        discipline = (discipline_match.group(1).strip() if discipline_match else course.discipline or "Учебная практика")[:255]
        existing = (await db.execute(select(LearningTopic).join(
            LearningTopicCourse, LearningTopicCourse.topic_id == LearningTopic.id
        ).where(LearningTopicCourse.course_id == course_id,
                LearningTopic.title == topic_title))).scalars().first()
        if not existing:
            created_topic = LearningTopic(title=topic_title, discipline=discipline,
                description=text, created_by=int(user["sub"]), is_published=False,
                approval_status="approved" if user["role"] == "admin" else "pending")
            db.add(created_topic)
            await db.flush()
            db.add(LearningTopicCourse(topic_id=created_topic.id, course_id=course_id))
            db.add(TopicComponent(topic_id=created_topic.id, title=f"Основы темы: {topic_title}",
                description="Автоматически созданный раздел для вопросов темы.", sort_order=0))
    await db.commit()
    await db.refresh(item)
    return {"id": item.id, "name": item.name, "source": item.source, "characters": len(text),
            "topic_created": bool(created_topic), "topic_id": created_topic.id if created_topic else None}


@router.get("/{course_id}/materials")
async def list_materials(course_id: int, user=Depends(require_teacher), db: AsyncSession = Depends(get_db)):
    course = await get_course_or_404(db, course_id)
    ensure_course_manager(course, user)
    items = (await db.execute(select(CourseMaterial).where(CourseMaterial.course_id == course_id)
        .order_by(CourseMaterial.id.desc()))).scalars().all()
    return [{"id": x.id, "name": x.name, "source": x.source, "characters": len(x.extracted_text),
             "created_at": x.created_at} for x in items]


@router.get("/{course_id}/report.csv")
async def course_report(course_id: int, user=Depends(require_teacher), db: AsyncSession = Depends(get_db)):
    course = await get_course_or_404(db, course_id)
    ensure_course_manager(course, user)
    topic_ids = select(LearningTopicCourse.topic_id).where(LearningTopicCourse.course_id == course_id)
    states = (await db.execute(select(AdaptiveRouteState, User.full_name, User.email)
        .join(User, User.id == AdaptiveRouteState.student_id)
        .join(CourseMember, CourseMember.user_id == User.id)
        .where(CourseMember.course_id == course_id, AdaptiveRouteState.topic_id.in_(topic_ids)))).all()
    diagnostics = (await db.execute(select(DiagnosticAttempt, User.full_name, User.email)
        .join(User, User.id == DiagnosticAttempt.student_id)
        .join(CourseMember, CourseMember.user_id == User.id)
        .where(CourseMember.course_id == course_id, DiagnosticAttempt.topic_id.in_(topic_ids)))).all()
    series = (await db.execute(select(AdaptiveSeriesAttempt, User.full_name, User.email)
        .join(User, User.id == AdaptiveSeriesAttempt.student_id)
        .join(CourseMember, CourseMember.user_id == User.id)
        .where(CourseMember.course_id == course_id, AdaptiveSeriesAttempt.topic_id.in_(topic_ids)))).all()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Студент", "Email", "Тема", "Тип записи", "Маршрут", "Результат", "Подсказки", "Дата"])
    for attempt, name, email in diagnostics:
        topic = await db.get(LearningTopic, attempt.topic_id)
        score = f"{attempt.total_score}%"
        writer.writerow([name or "", email, topic.title if topic else "", "Диагностика", "", score, "", attempt.created_at])
    for item, name, email in series:
        topic = await db.get(LearningTopic, item.topic_id)
        writer.writerow([name or "", email, topic.title if topic else "", "Серия", item.route,
            f"{item.correct}/{item.total}", item.hints_used, item.created_at])
    for state, name, email in states:
        topic = await db.get(LearningTopic, state.topic_id)
        writer.writerow([name or "", email, topic.title if topic else "", "Текущий маршрут", state.route,
            f"теория {state.theory_score}/{state.theory_max}; практика {state.practice_score}/{state.practice_max}", "", state.updated_at])
    csv_body = "\ufeff" + output.getvalue()
    return Response(content=csv_body, media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="course-{course_id}-report.csv"'})


