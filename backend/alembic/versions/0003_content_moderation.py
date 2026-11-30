"""add moderation status for courses and learning topics

Revision ID: 0003
Revises: 0002
"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("courses", sa.Column("approval_status", sa.String(length=20), nullable=False, server_default="approved"))
    op.add_column("courses", sa.Column("moderation_note", sa.Text(), nullable=True))
    op.create_index("ix_courses_approval_status", "courses", ["approval_status"])
    op.add_column("learning_topics", sa.Column("approval_status", sa.String(length=20), nullable=False, server_default="approved"))
    op.add_column("learning_topics", sa.Column("moderation_note", sa.Text(), nullable=True))
    op.create_index("ix_learning_topics_approval_status", "learning_topics", ["approval_status"])
    op.add_column("adaptive_questions", sa.Column("moderation_note", sa.Text(), nullable=True))
    op.execute("UPDATE learning_topics SET approval_status='pending' WHERE is_published=false AND EXISTS (SELECT 1 FROM learning_topic_courses ltc JOIN courses c ON c.id=ltc.course_id WHERE ltc.topic_id=learning_topics.id AND c.status='active')")


def downgrade():
    op.drop_index("ix_learning_topics_approval_status", table_name="learning_topics")
    op.drop_column("adaptive_questions", "moderation_note")
    op.drop_column("learning_topics", "moderation_note")
    op.drop_column("learning_topics", "approval_status")
    op.drop_index("ix_courses_approval_status", table_name="courses")
    op.drop_column("courses", "moderation_note")
    op.drop_column("courses", "approval_status")
