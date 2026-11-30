"""Prepare the confirmed EDUMETRIC study lines without deleting imported records.

Run from backend/: python -m scripts.prepare_current_project --teacher-id 2
"""
import argparse
import asyncio

from sqlalchemy import select

from app.db.session import AsyncSessionLocal
from app.models.adaptive import AdaptiveQuestion, LearningTopic, LearningTopicCourse, TopicComponent
from app.models.org import Course, Group
from app.models.user import User
from app.services.org import new_invite_code

SPECIALTY = "Мехатроника и робототехника"
STUDY_LINES = [
    ("МР-132", "1 курс · Производственная практика", "Программирование Arduino",
     "Производственная практика 1 курса для группы МР-132."),
    ("МР-132", "1 курс · Учебная практика", "Пайка",
     "Учебная практика 1 курса для группы МР-132."),
    ("МР-132", "1 курс · Учебная практика", "Электромонтаж",
     "Учебная практика 1 курса для группы МР-132."),
    ("МР-234", "2 курс · Производственная практика", "Программирование мобильных роботов в системе LabVIEW",
     "Производственная практика 2 курса для группы МР-234."),
    ("МР-234", "2 курс · Учебная практика", "Программирование мобильных роботов в системе LabVIEW",
     "Учебная практика 2 курса для группы МР-234."),
    ("МР-331", "МДК 02.02", "Техническое обслуживание программного обеспечения мехатронных устройств и систем",
     "Курс для группы МР-331 (3 курс). Темы будут добавлены по рабочей программе и теории преподавателя."),
]

async def run(teacher_id: int):
    async with AsyncSessionLocal() as db:
        teacher = await db.get(User, teacher_id)
        if not teacher or teacher.role != "teacher":
            raise SystemExit(f"Преподаватель с id={teacher_id} не найден")

        groups_by_name = {}
        target_names = {item[0] for item in STUDY_LINES}
        for group_name in target_names:
            group = (await db.execute(select(Group).where(
                Group.owner_id == teacher_id, Group.name == group_name))).scalars().first()
            if group is None:
                group = Group(name=group_name, specialty=SPECIALTY, owner_id=teacher_id,
                    invite_code=await new_invite_code(db))
                db.add(group)
                await db.flush()
            else:
                group.specialty = group.specialty or SPECIALTY
                group.is_active = True
            groups_by_name[group_name] = group

        created_courses = 0
        target_course_ids = set()
        for group_name, course_title, discipline, description in STUDY_LINES:
            group = groups_by_name[group_name]
            course = (await db.execute(select(Course).where(
                Course.teacher_id == teacher_id, Course.group_id == group.id,
                Course.title == course_title, Course.discipline == discipline))).scalars().first()
            if course is None:
                course = Course(title=course_title, discipline=discipline, description=description,
                    group_id=group.id, teacher_id=teacher_id, status="active")
                db.add(course)
                await db.flush()
                created_courses += 1
            else:
                course.discipline = discipline
                course.description = description
                course.status = "active"
            target_course_ids.add(course.id)

        archived_courses = (await db.execute(select(Course).where(
            Course.teacher_id == teacher_id, Course.id.not_in(target_course_ids),
            Course.status == "active"))).scalars().all()
        for course in archived_courses:
            course.status = "archived"
        old_groups = (await db.execute(select(Group).where(
            Group.owner_id == teacher_id, Group.name.not_in(target_names), Group.is_active.is_(True)
        ))).scalars().all()
        for group in old_groups:
            group.is_active = False

        placeholder_questions = (await db.execute(select(AdaptiveQuestion).where(
            AdaptiveQuestion.prompt.contains("[ЗАГЛУШКА]")
        ))).scalars().all()
        affected_topic_ids = set()
        for question in placeholder_questions:
            question.status = "draft"
            component = await db.get(TopicComponent, question.component_id)
            if component:
                affected_topic_ids.add(component.topic_id)
        for topic_id in affected_topic_ids:
            topic = await db.get(LearningTopic, topic_id)
            if topic:
                topic.is_published = False

        await db.commit()
        print({"groups_ready": sorted(target_names), "courses_created": created_courses,
            "legacy_courses_archived": len(archived_courses), "legacy_groups_deactivated": len(old_groups),
            "placeholder_questions_moved_to_draft": len(placeholder_questions),
            "topics_unpublished": len(affected_topic_ids)})

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--teacher-id", type=int, required=True)
    asyncio.run(run(parser.parse_args().teacher_id))
