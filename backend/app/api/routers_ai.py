from datetime import timezone
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.models.ai import AIConversation, AIMessage
from app.schemas.ai import ConversationCreate, MessageCreate
from app.services.ai_provider import generate_reply

router = APIRouter(prefix="/ai", tags=["AI assistant"])


def _iso(value):
    return value.isoformat() if value else None


@router.post("/conversations")
async def create_conversation(data: ConversationCreate, user=Depends(get_current_user),
                              db: AsyncSession = Depends(get_db)):
    conversation = AIConversation(user_id=int(user["sub"]), title=data.title.strip())
    db.add(conversation)
    await db.commit()
    await db.refresh(conversation)
    return {"id": conversation.id, "title": conversation.title,
            "created_at": _iso(conversation.created_at), "updated_at": _iso(conversation.updated_at)}


@router.get("/conversations")
async def list_conversations(user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(AIConversation).where(AIConversation.user_id == int(user["sub"]))
        .order_by(AIConversation.updated_at.desc())
    )
    return [{"id": c.id, "title": c.title, "created_at": _iso(c.created_at),
             "updated_at": _iso(c.updated_at)} for c in result.scalars().all()]


@router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: int, user=Depends(get_current_user),
                           db: AsyncSession = Depends(get_db)):
    conversation = await db.get(AIConversation, conversation_id)
    if not conversation or conversation.user_id != int(user["sub"]):
        raise HTTPException(status_code=404, detail="Диалог не найден.")
    result = await db.execute(
        select(AIMessage).where(AIMessage.conversation_id == conversation_id)
        .order_by(AIMessage.created_at, AIMessage.id)
    )
    return {"id": conversation.id, "title": conversation.title,
            "messages": [{"id": m.id, "role": m.role, "content": m.content,
                          "created_at": _iso(m.created_at)} for m in result.scalars().all()]}


@router.post("/conversations/{conversation_id}/messages")
async def send_message(conversation_id: int, data: MessageCreate, user=Depends(get_current_user),
                       db: AsyncSession = Depends(get_db)):
    conversation = await db.get(AIConversation, conversation_id)
    if not conversation or conversation.user_id != int(user["sub"]):
        raise HTTPException(status_code=404, detail="Диалог не найден.")

    # Keep a bounded context window; conversation history itself remains stored in the DB.
    result = await db.execute(
        select(AIMessage).where(AIMessage.conversation_id == conversation_id)
        .order_by(AIMessage.created_at.desc(), AIMessage.id.desc()).limit(20)
    )
    previous = list(reversed(result.scalars().all()))
    messages = [{"role": m.role, "content": m.content} for m in previous]
    messages.append({"role": "user", "content": data.content.strip()})

    # Persist the user message only after the provider succeeds, avoiding orphaned turns.
    answer = await generate_reply(user.get("role", "student"), messages)
    user_message = AIMessage(conversation_id=conversation_id, role="user", content=data.content.strip())
    assistant_message = AIMessage(conversation_id=conversation_id, role="assistant", content=answer)
    db.add_all([user_message, assistant_message])
    if conversation.title == "Новый диалог":
        conversation.title = data.content.strip()[:150] or "Новый диалог"
    await db.commit()
    await db.refresh(user_message)
    await db.refresh(assistant_message)
    return {
        "user_message": {"id": user_message.id, "role": "user", "content": user_message.content,
                         "created_at": _iso(user_message.created_at)},
        "assistant_message": {"id": assistant_message.id, "role": "assistant",
                              "content": assistant_message.content,
                              "created_at": _iso(assistant_message.created_at)},
    }


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(conversation_id: int, user=Depends(get_current_user),
                              db: AsyncSession = Depends(get_db)):
    conversation = await db.get(AIConversation, conversation_id)
    if not conversation or conversation.user_id != int(user["sub"]):
        raise HTTPException(status_code=404, detail="Диалог не найден.")
    messages = await db.execute(
        select(AIMessage).where(AIMessage.conversation_id == conversation_id)
    )
    for message in messages.scalars().all():
        await db.delete(message)
    await db.delete(conversation)
    await db.commit()
    return {"ok": True}
