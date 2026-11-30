import asyncio

from app.db.session import engine
from app.db.base import Base

# IMPORTANT: import models so Base knows them
from app.models.user import User
from app.models.org import (Group, GroupMember, Course, CourseSection, CourseMember, AuditLog,
    CourseMaterial, WorkProgramTopic)
from app.models.assignment import Assignment
from app.models.submission import Submission
from app.models.adaptive import (LearningTopic, TopicComponent, DiagnosticQuestion, DiagnosticAttempt,
    LearningRouteStep, AdaptiveQuestion, AdaptiveRouteState, AdaptiveSeriesAttempt, AdaptiveQuizSession,
    LearningTopicCourse)


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # create_all creates new tables but does not add columns to an existing database.
        if engine.url.get_backend_name() == "sqlite":
            columns = await conn.exec_driver_sql("PRAGMA table_info(users)")
            if "full_name" not in {row[1] for row in columns.fetchall()}:
                await conn.exec_driver_sql("ALTER TABLE users ADD COLUMN full_name VARCHAR(200)")
            columns = await conn.exec_driver_sql("PRAGMA table_info(users)")
            if "demo_password" not in {row[1] for row in columns.fetchall()}:
                await conn.exec_driver_sql("ALTER TABLE users ADD COLUMN demo_password VARCHAR(128)")
            qcolumns = await conn.exec_driver_sql("PRAGMA table_info(adaptive_questions)")
            qcolumn_names = {row[1] for row in qcolumns.fetchall()}
            if "difficulty" not in qcolumn_names:
                await conn.exec_driver_sql("ALTER TABLE adaptive_questions ADD COLUMN difficulty VARCHAR(20) NOT NULL DEFAULT 'standard'")
            if "moderation_note" not in qcolumn_names:
                await conn.exec_driver_sql("ALTER TABLE adaptive_questions ADD COLUMN moderation_note TEXT")
            if "source_citation" not in qcolumn_names:
                await conn.exec_driver_sql("ALTER TABLE adaptive_questions ADD COLUMN source_citation VARCHAR(500)")
            if "variant_family" not in qcolumn_names:
                await conn.exec_driver_sql("ALTER TABLE adaptive_questions ADD COLUMN variant_family VARCHAR(120)")
                await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_adaptive_questions_variant_family ON adaptive_questions (variant_family)")
            course_columns = await conn.exec_driver_sql("PRAGMA table_info(courses)")
            course_names = {row[1] for row in course_columns.fetchall()}
            if "approval_status" not in course_names:
                await conn.exec_driver_sql("ALTER TABLE courses ADD COLUMN approval_status VARCHAR(20) NOT NULL DEFAULT 'approved'")
                await conn.exec_driver_sql("ALTER TABLE courses ADD COLUMN moderation_note TEXT")
            await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_courses_approval_status ON courses (approval_status)")
            topic_columns = await conn.exec_driver_sql("PRAGMA table_info(learning_topics)")
            topic_names = {row[1] for row in topic_columns.fetchall()}
            if "approval_status" not in topic_names:
                await conn.exec_driver_sql("ALTER TABLE learning_topics ADD COLUMN approval_status VARCHAR(20) NOT NULL DEFAULT 'approved'")
                await conn.exec_driver_sql("ALTER TABLE learning_topics ADD COLUMN moderation_note TEXT")
                await conn.exec_driver_sql("UPDATE learning_topics SET approval_status='pending' WHERE is_published=0 AND EXISTS (SELECT 1 FROM learning_topic_courses ltc JOIN courses c ON c.id=ltc.course_id WHERE ltc.topic_id=learning_topics.id AND c.status='active')")
            await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_learning_topics_approval_status ON learning_topics (approval_status)")
        elif engine.url.get_backend_name() == "postgresql":
            await conn.exec_driver_sql("ALTER TABLE users ADD COLUMN IF NOT EXISTS full_name VARCHAR(200)")
            await conn.exec_driver_sql("ALTER TABLE users ADD COLUMN IF NOT EXISTS demo_password VARCHAR(128)")
            await conn.exec_driver_sql("ALTER TABLE adaptive_questions ADD COLUMN IF NOT EXISTS source_citation VARCHAR(500)")
            await conn.exec_driver_sql("ALTER TABLE adaptive_questions ADD COLUMN IF NOT EXISTS difficulty VARCHAR(20) NOT NULL DEFAULT 'standard'")
            await conn.exec_driver_sql("ALTER TABLE adaptive_questions ADD COLUMN IF NOT EXISTS variant_family VARCHAR(120)")
            await conn.exec_driver_sql("ALTER TABLE adaptive_questions ADD COLUMN IF NOT EXISTS moderation_note TEXT")
            await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_adaptive_questions_variant_family ON adaptive_questions (variant_family)")
            await conn.exec_driver_sql("ALTER TABLE courses ADD COLUMN IF NOT EXISTS approval_status VARCHAR(20) NOT NULL DEFAULT 'approved'")
            await conn.exec_driver_sql("ALTER TABLE courses ADD COLUMN IF NOT EXISTS moderation_note TEXT")
            await conn.exec_driver_sql("ALTER TABLE learning_topics ADD COLUMN IF NOT EXISTS approval_status VARCHAR(20) NOT NULL DEFAULT 'approved'")
            await conn.exec_driver_sql("ALTER TABLE learning_topics ADD COLUMN IF NOT EXISTS moderation_note TEXT")
            await conn.exec_driver_sql("UPDATE learning_topics SET approval_status='pending' WHERE is_published=false AND EXISTS (SELECT 1 FROM learning_topic_courses ltc JOIN courses c ON c.id=ltc.course_id WHERE ltc.topic_id=learning_topics.id AND c.status='active') AND approval_status='approved'")
            await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_courses_approval_status ON courses (approval_status)")
            await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_learning_topics_approval_status ON learning_topics (approval_status)")


if __name__ == "__main__":
    asyncio.run(init_db())
