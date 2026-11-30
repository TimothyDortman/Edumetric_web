"""add variant families to adaptive questions

Revision ID: 0002
Revises: 0001
"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("adaptive_questions", sa.Column("variant_family", sa.String(length=120), nullable=True))
    op.create_index("ix_adaptive_questions_variant_family", "adaptive_questions", ["variant_family"])


def downgrade():
    op.drop_index("ix_adaptive_questions_variant_family", table_name="adaptive_questions")
    op.drop_column("adaptive_questions", "variant_family")
