from sqlalchemy import Column, String, Boolean, DateTime, Integer
from sqlalchemy.sql import func

from app.db.base import Base


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)

    email = Column(String, unique=True, nullable=False, index=True)
    hashed_password = Column(String, nullable=False)
    # Demo-only credential copy for administrator handoff. In production this
    # would be replaced by a password reset flow and never shown again.
    demo_password = Column(String(128), nullable=True)

    role = Column(String, nullable=False)  # teacher / student
    full_name = Column(String(200), nullable=True)

    is_active = Column(Boolean, default=True)

    created_at = Column(
        DateTime(timezone=True),
        server_default=func.now()
    )

    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now()
    )
