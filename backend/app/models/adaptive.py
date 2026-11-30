from sqlalchemy import Column, Integer, String, Text, Boolean, DateTime, ForeignKey, Float, JSON, UniqueConstraint
from sqlalchemy.sql import func
from app.db.base import Base

class LearningTopic(Base):
    __tablename__ = "learning_topics"
    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(255), nullable=False)
    discipline = Column(String(255), nullable=False, default="Электротехника")
    description = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    is_published = Column(Boolean, default=False, nullable=False)
    approval_status = Column(String(20), nullable=False, default="pending", index=True)
    moderation_note = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class LearningTopicCourse(Base):
    """Scope a learning topic to a course (and therefore its enrolled group)."""
    __tablename__ = "learning_topic_courses"
    id = Column(Integer, primary_key=True, index=True)
    topic_id = Column(Integer, ForeignKey("learning_topics.id", ondelete="CASCADE"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False, index=True)
    __table_args__ = (UniqueConstraint("topic_id", "course_id", name="uq_learning_topic_course"),)

class TopicComponent(Base):
    __tablename__ = "topic_components"
    id = Column(Integer, primary_key=True, index=True)
    topic_id = Column(Integer, ForeignKey("learning_topics.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    sort_order = Column(Integer, default=0, nullable=False)

class DiagnosticQuestion(Base):
    __tablename__ = "diagnostic_questions"
    id = Column(Integer, primary_key=True, index=True)
    component_id = Column(Integer, ForeignKey("topic_components.id", ondelete="CASCADE"), nullable=False, index=True)
    prompt = Column(Text, nullable=False)
    options = Column(JSON, nullable=False)
    correct_option = Column(Integer, nullable=False)
    explanation = Column(Text, nullable=True)

class DiagnosticAttempt(Base):
    __tablename__ = "diagnostic_attempts"
    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    topic_id = Column(Integer, ForeignKey("learning_topics.id"), nullable=False, index=True)
    component_scores = Column(JSON, nullable=False)
    total_score = Column(Float, nullable=False)
    answers = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class LearningRouteStep(Base):
    __tablename__ = "learning_route_steps"
    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    topic_id = Column(Integer, ForeignKey("learning_topics.id"), nullable=False, index=True)
    component_id = Column(Integer, ForeignKey("topic_components.id"), nullable=True)
    title = Column(String(255), nullable=False)
    rationale = Column(Text, nullable=False)
    content = Column(Text, nullable=True)
    step_type = Column(String(40), nullable=False, default="practice")
    status = Column(String(20), nullable=False, default="available")  # available/completed
    sort_order = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    completed_at = Column(DateTime(timezone=True), nullable=True)


class AdaptiveQuestion(Base):
    """Approved theory/practice question bank with the bot's route-specific supports."""
    __tablename__ = "adaptive_questions"
    id = Column(Integer, primary_key=True, index=True)
    component_id = Column(Integer, ForeignKey("topic_components.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = Column(String(20), nullable=False, default="theory")
    difficulty = Column(String(20), nullable=False, default="standard")  # easy / standard / hard
    prompt = Column(Text, nullable=False)
    options = Column(JSON, nullable=False)
    correct_option = Column(Integer, nullable=False)
    explanation = Column(Text, nullable=True)
    sample = Column(Text, nullable=True)
    algorithm = Column(Text, nullable=True)
    hints = Column(JSON, nullable=False, default=list)
    why = Column(JSON, nullable=True)
    advanced = Column(JSON, nullable=True)
    source_citation = Column(String(500), nullable=True)
    variant_family = Column(String(120), nullable=True, index=True)
    status = Column(String(20), nullable=False, default="draft", index=True)
    moderation_note = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class AdaptiveRouteState(Base):
    __tablename__ = "adaptive_route_states"
    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    topic_id = Column(Integer, ForeignKey("learning_topics.id", ondelete="CASCADE"), nullable=False, index=True)
    theory_score = Column(Integer, nullable=False, default=0)
    theory_max = Column(Integer, nullable=False, default=0)
    practice_score = Column(Integer, nullable=False, default=0)
    practice_max = Column(Integer, nullable=False, default=0)
    route = Column(String(1), nullable=False, default="A")
    reason = Column(Text, nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class AdaptiveSeriesAttempt(Base):
    __tablename__ = "adaptive_series_attempts"
    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    topic_id = Column(Integer, ForeignKey("learning_topics.id", ondelete="CASCADE"), nullable=False, index=True)
    route = Column(String(1), nullable=False)
    correct = Column(Integer, nullable=False)
    total = Column(Integer, nullable=False)
    hints_used = Column(Integer, nullable=False, default=0)
    answers = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class AdaptiveQuizSession(Base):
    __tablename__ = "adaptive_quiz_sessions"
    id = Column(String(36), primary_key=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    topic_id = Column(Integer, ForeignKey("learning_topics.id", ondelete="CASCADE"), nullable=False, index=True)
    mode = Column(String(20), nullable=False)
    route = Column(String(1), nullable=True)
    question_ids = Column(JSON, nullable=False)
    option_orders = Column(JSON, nullable=False, default=dict)
    hints_by_question = Column(JSON, nullable=False, default=dict)
    consumed = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
