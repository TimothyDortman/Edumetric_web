"""Idempotently import bot courses, groups, topics, materials and questions.

Run from backend/ after configuring DATABASE_URL:
  python -m scripts.import_adaptive_bot --teacher-id 2
Add --publish to publish only topics that have an approved adaptive bank.
"""
import argparse
import asyncio
import json
import secrets
import sqlite3
import string
from pathlib import Path

from sqlalchemy import select

from app.db.session import AsyncSessionLocal, engine
from app.models.user import User
from app.models.org import Group, Course, CourseMaterial, WorkProgramTopic
from app.models.adaptive import (LearningTopic, LearningTopicCourse, TopicComponent,
    AdaptiveQuestion)


def read_bot(path: Path):
    source = sqlite3.connect(path)
    source.row_factory = sqlite3.Row
    try:
        groups = [dict(r) for r in source.execute("SELECT id, name FROM groups ORDER BY id")]
        disciplines = [dict(r) for r in source.execute("SELECT id, name FROM disciplines ORDER BY id")]
        courses = [dict(r) for r in source.execute("""
            SELECT c.id, c.discipline_id, c.group_id, d.name AS discipline, g.name AS group_name
            FROM courses c JOIN disciplines d ON d.id=c.discipline_id
            JOIN groups g ON g.id=c.group_id ORDER BY c.id
        """)]
        topics = [dict(r) for r in source.execute("""
            SELECT t.id, t.course_id, t.position, t.section, t.code, t.title
            FROM topics t ORDER BY t.course_id, t.position, t.id
        """)]
        questions = [dict(r) for r in source.execute("""
            SELECT q.id, q.course_id, q.topic_id, q.status, q.kind, q.data,
                   t.title AS topic_title, d.name AS discipline, g.name AS group_name
            FROM questions q JOIN topics t ON t.id=q.topic_id
            JOIN courses c ON c.id=q.course_id
            JOIN disciplines d ON d.id=c.discipline_id
            JOIN groups g ON g.id=c.group_id ORDER BY q.id
        """)]
        materials = [dict(r) for r in source.execute("""
            SELECT m.*, c.discipline_id, c.group_id, d.name AS discipline, g.name AS group_name
            FROM materials m JOIN courses c ON c.id=m.course_id
            JOIN disciplines d ON d.id=c.discipline_id
            JOIN groups g ON g.id=c.group_id ORDER BY m.id
        """)]
        for material in materials:
            material["text"] = "\n\n".join(r[0] for r in source.execute(
                "SELECT text FROM fragments WHERE material_id=? ORDER BY idx", (material["id"],)))
        return groups, disciplines, courses, topics, questions, materials
    finally:
        source.close()


def advanced_payload(data):
    value = data.get("advanced")
    if not value:
        return None
    return {"prompt": value.get("text", value.get("prompt", "")),
            "options": value.get("options", []), "correct": value.get("correct", 0),
            "explanation": value.get("explain", value.get("explanation", ""))}

def is_demo_stub(data):
    return "[ЗАГЛУШКА]" in json.dumps(data, ensure_ascii=False)


async def run(source_path: Path, teacher_id: int, publish: bool):
    bot_groups, _, bot_courses, bot_topics, bot_questions, bot_materials = read_bot(source_path)
    async with engine.begin() as connection:
        from app.db.base import Base
        import app.db.init_db  # register every table before create_all
        await connection.run_sync(Base.metadata.create_all)

    async with AsyncSessionLocal() as db:
        teacher = await db.get(User, teacher_id)
        if not teacher or teacher.role != "teacher":
            raise SystemExit(f"User {teacher_id} is not a teacher account in the website database.")

        groups_by_bot_id, courses_by_bot_id = {}, {}
        created_groups = created_courses = created_topics = created_components = 0
        created_questions = created_materials = 0
        for item in bot_groups:
            group = (await db.execute(select(Group).where(
                Group.owner_id == teacher_id, Group.name == item["name"][:120]))).scalars().first()
            if group is None:
                alphabet = string.ascii_uppercase + string.digits
                code = "".join(secrets.choice(alphabet) for _ in range(8))
                group = Group(name=item["name"][:120], owner_id=teacher_id, invite_code=code)
                db.add(group)
                await db.flush()
                created_groups += 1
            groups_by_bot_id[item["id"]] = group

        for item in bot_courses:
            group = groups_by_bot_id[item["group_id"]]
            course = (await db.execute(select(Course).where(
                Course.teacher_id == teacher_id, Course.group_id == group.id,
                Course.title == item["discipline"][:200]))).scalars().first()
            if course is None:
                course = Course(title=item["discipline"][:200], discipline=item["discipline"][:200],
                    group_id=group.id, teacher_id=teacher_id, status="active")
                db.add(course)
                await db.flush()
                created_courses += 1
            courses_by_bot_id[item["id"]] = course

        topics_by_bot_id, components_by_bot_topic = {}, {}
        approved_by_topic = {}
        for q in bot_questions:
            try:
                payload = json.loads(q["data"])
            except (TypeError, json.JSONDecodeError):
                continue
            if q["status"] == "approved" and not is_demo_stub(payload):
                approved_by_topic.setdefault(q["topic_id"], {"theory": 0, "practice": 0})[q["kind"]] += 1
        approved_topic_ids = {topic_id for topic_id, kinds in approved_by_topic.items()
            if kinds["theory"] >= 2 and kinds["practice"] >= 2}
        for item in bot_topics:
            course = courses_by_bot_id[item["course_id"]]
            topic = None
            existing_program = (await db.execute(select(WorkProgramTopic).where(
                WorkProgramTopic.course_id == course.id, WorkProgramTopic.code == (item["code"] or None))
                .order_by(WorkProgramTopic.id))).scalars().first() if item["code"] else None
            if existing_program:
                topic = await db.get(LearningTopic, existing_program.topic_id)
            if topic is None:
                topic = (await db.execute(select(LearningTopic).join(LearningTopicCourse,
                    LearningTopicCourse.topic_id == LearningTopic.id).where(
                    LearningTopic.created_by == teacher_id,
                    LearningTopicCourse.course_id == course.id,
                    LearningTopic.title == item["title"]))).scalars().first()
            if topic is None:
                topic = LearningTopic(title=item["title"], discipline=course.discipline or "Электротехника",
                    description=f"{item['section'] or ''} · {item['code'] or ''}".strip(" ·") or None,
                    created_by=teacher_id, is_published=False)
                db.add(topic)
                await db.flush()
                db.add(LearningTopicCourse(topic_id=topic.id, course_id=course.id))
                created_topics += 1
            elif not (await db.execute(select(LearningTopicCourse.id).where(
                LearningTopicCourse.topic_id == topic.id, LearningTopicCourse.course_id == course.id))).first():
                db.add(LearningTopicCourse(topic_id=topic.id, course_id=course.id))
            should_publish = publish and item["id"] in approved_topic_ids
            # Preserve an existing publication state on ordinary imports. A topic
            # may only be published by an explicit --publish run after validation.
            if should_publish:
                topic.is_published = True
            elif any(is_demo_stub(q) for q in item.get("questions", [])):
                topic.is_published = False
            topics_by_bot_id[item["id"]] = topic
            if not (await db.execute(select(WorkProgramTopic.id).where(
                WorkProgramTopic.topic_id == topic.id))).first():
                db.add(WorkProgramTopic(course_id=course.id, topic_id=topic.id,
                    code=item["code"] or None, section=item["section"] or None,
                    position=int(item["position"] or 0)))

            component = (await db.execute(select(TopicComponent).where(
                TopicComponent.topic_id == topic.id).order_by(TopicComponent.sort_order))).scalars().first()
            if component is None:
                component = TopicComponent(topic_id=topic.id, title="Теория и практическое применение",
                    description="Вопросы диагностики и самостоятельной работы.", sort_order=0)
                db.add(component)
                await db.flush()
                created_components += 1
            components_by_bot_topic[item["id"]] = component

        for row in bot_questions:
            topic = topics_by_bot_id.get(row["topic_id"])
            component = components_by_bot_topic.get(row["topic_id"])
            if not topic or not component:
                continue
            try:
                data = json.loads(row["data"])
            except (TypeError, json.JSONDecodeError):
                continue
            options = data.get("options", [])
            correct = int(data.get("correct", -1))
            if len(options) < 2 or not 0 <= correct < len(options):
                continue
            prompt = data.get("text", "").strip()
            placeholder = is_demo_stub(data)
            existing = (await db.execute(select(AdaptiveQuestion).where(
                AdaptiveQuestion.component_id == component.id,
                AdaptiveQuestion.prompt == prompt))).scalars().first()
            if existing:
                if placeholder:
                    existing.status = "draft"
                    topic.is_published = False
                elif row["status"] == "approved":
                    existing.status = "approved"
                continue
            why = data.get("why") or None
            status = "approved" if row["status"] == "approved" and not placeholder else "draft"
            quote = str(data.get("quote", "") or "").strip()
            db.add(AdaptiveQuestion(component_id=component.id, kind=row["kind"], prompt=prompt,
                options=options, correct_option=correct, explanation=data.get("explain"),
                sample=data.get("sample"), algorithm=data.get("algorithm"),
                hints=data.get("hints") or [], why=why, advanced=advanced_payload(data), status=status,
                source_citation=quote[:500] or None))
            if placeholder:
                topic.is_published = False
            created_questions += 1

        for item in bot_materials:
            course = courses_by_bot_id[item["course_id"]]
            name = (item["title"] or "Материал Telegram")[:255]
            source = (item["source"] or item["title"] or "Источник в базе Telegram")[:500]
            existing = (await db.execute(select(CourseMaterial).where(
                CourseMaterial.course_id == course.id, CourseMaterial.name == name,
                CourseMaterial.source == source))).scalars().first()
            if existing:
                continue
            text = item["text"] or ""
            # The bot stores material chunks rather than an uploaded original file.
            # Preserve the chunks in the web material record when source rights allow it.
            if not text:
                text = f"Материал «{name}». Исходный текст в базе бота отсутствует."
            db.add(CourseMaterial(course_id=course.id, name=name, source=source,
                extracted_text=text[:600000], rights_confirmed=bool(item["rights_ok"]), uploaded_by=teacher_id))
            created_materials += 1

        await db.commit()
        print(f"Imported structure: {created_groups} groups, {created_courses} courses, "
              f"{created_topics} topics, {created_components} components.")
        print(f"Imported content: {created_questions} questions and {created_materials} materials.")
        for bot_group_id, group in groups_by_bot_id.items():
            print(f"Group invite code — {group.name}: {group.invite_code}")
        print("Approved-bank topics were published only in their mapped courses." if publish else
              "Imported topics remain unpublished for teacher review.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path,
        default=Path(__file__).resolve().parents[3] / "adaptive-bot" / "bot.db",
        help="Path to the Telegram bot SQLite database")
    parser.add_argument("--teacher-id", type=int, required=True,
        help="Website teacher account id that owns the imported content")
    parser.add_argument("--publish", action="store_true",
        help="Publish only topics that already have approved questions, scoped to their groups")
    args = parser.parse_args()
    if not args.source.exists():
        raise SystemExit(f"Bot database not found: {args.source}")
    asyncio.run(run(args.source, args.teacher_id, args.publish))


if __name__ == "__main__":
    main()
