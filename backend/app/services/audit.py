import json
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.org import AuditLog


def log_event(db: AsyncSession, actor_id, action: str, entity: str | None = None,
              entity_id: int | None = None, details: dict | None = None) -> None:
    """Add an audit record to the current session; the caller commits."""
    db.add(AuditLog(
        actor_id=actor_id, action=action, entity=entity, entity_id=entity_id,
        details=json.dumps(details, ensure_ascii=False) if details else None,
    ))
