"""OpenAI-compatible provider. API credentials remain on the server."""
import httpx
from fastapi import HTTPException

from app.core.config import settings


TEACHER_SYSTEM_PROMPT = """Ты — ИИ-помощник преподавателя платформы EDUMETRIC для системы СПО.
Помогай разрабатывать занятия, методические материалы, тесты, практические и ситуационные задания,
критерии оценивания и анализировать учебные результаты. Отделяй факты от предположений.
Не выдумывай содержание загруженных источников, страницы, цитаты или нормативные значения.
Если источник не предоставлен, прямо укажи, что ответ основан на общих знаниях модели.
Не утверждай, что проводил действия в платформе, если это не было выполнено через её функции."""

STUDENT_SYSTEM_PROMPT = """Ты — учебный ИИ-помощник студента СПО в EDUMETRIC.
Объясняй сложное простым языком, помогай понять профессиональные термины и ход решения.
Сначала предлагай подсказку и объяснение принципа, а не готовый ответ на контрольную работу.
Не утверждай, что знаешь личный образовательный маршрут или материалы курса, если они не переданы
в контексте. Не выдумывай цитаты, источники и технические характеристики."""


async def generate_reply(role: str, messages: list[dict[str, str]]) -> str:
    if not settings.AI_API_KEY:
        raise HTTPException(
            status_code=503,
            detail="ИИ-помощник не подключён: администратору необходимо настроить AI_API_KEY на сервере.",
        )
    system_prompt = TEACHER_SYSTEM_PROMPT if role == "teacher" else STUDENT_SYSTEM_PROMPT
    payload = {
        "model": settings.AI_MODEL,
        "messages": [{"role": "system", "content": system_prompt}, *messages],
        "temperature": 0.4,
        "max_tokens": settings.AI_MAX_TOKENS,
    }
    headers = {"Authorization": f"Bearer {settings.AI_API_KEY}", "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=settings.AI_TIMEOUT_SECONDS) as client:
            response = await client.post(
                f"{settings.AI_BASE_URL.rstrip('/')}/chat/completions",
                json=payload,
                headers=headers,
            )
            response.raise_for_status()
            data = response.json()
            answer = data["choices"][0]["message"]["content"]
            if not isinstance(answer, str) or not answer.strip():
                raise ValueError("Empty AI response")
            return answer.strip()
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=504, detail="ИИ-провайдер не ответил вовремя.") from exc
    except httpx.HTTPStatusError as exc:
        # Do not expose provider response bodies, which may contain sensitive details.
        raise HTTPException(status_code=502, detail="Ошибка ответа ИИ-провайдера.") from exc
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Не удалось получить корректный ответ ИИ.") from exc
