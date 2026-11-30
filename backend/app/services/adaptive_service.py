from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.adaptive import (TopicComponent, DiagnosticQuestion, LearningRouteStep,
    AdaptiveRouteState, AdaptiveSeriesAttempt)

ROUTE_INFO = {
    "A": ("Старт с опорой", "Пошаговые подсказки и разобранный образец."),
    "B": ("От теории к практике", "Теорию вы знаете хорошо; сосредоточьтесь на применении."),
    "C": ("От практики к обоснованию", "Практика получается; в заданиях важно объяснять почему."),
    "D": ("Повышенная сложность", "Теория и практика уверенные; можно решать нестандартные задачи."),
}

def assign_bot_route(theory: int, practice: int, theory_max: int, practice_max: int):
    t_high = theory_max > 0 and theory / theory_max >= 0.6
    p_high = practice_max > 0 and practice / practice_max >= 0.6
    route = "D" if t_high and p_high else "B" if t_high else "C" if p_high else "A"
    reason = (f"теория {theory}/{theory_max} ({'высокий' if t_high else 'низкий'}), "
              f"практика {practice}/{practice_max} ({'высокий' if p_high else 'низкий'})")
    return route, reason

def revise_bot_route(route: str, correct: int, total: int, hints: int, theory: int, practice: int):
    if total <= 0:
        return route, "Нет ответов для пересмотра маршрута."
    good = correct * 3 >= total * 2
    weak = correct * 3 <= total
    perfect = correct == total
    few_hints = hints * 3 <= total * 2
    almost_none = hints * 3 <= total
    mid_route = "C" if practice > theory else "B"
    stat = f"верно {correct} из {total}, подсказок {hints}"
    if route == "A" and good and few_hints:
        return mid_route, f"{stat}: с A можно снижать уровень поддержки"
    if route in ("B", "C"):
        if perfect and almost_none:
            return "D", f"{stat}: уверенное выполнение без опоры"
        if weak:
            return "A", f"{stat}: нужна дополнительная поддержка"
    if route == "D" and weak:
        return mid_route, f"{stat}: возвращаем часть опоры"
    return route, f"{stat}: изменений нет"

async def store_route_state(db, student_id: int, topic_id: int, theory: int, theory_max: int,
                            practice: int, practice_max: int, route: str, reason: str):
    from sqlalchemy import select
    result = await db.execute(select(AdaptiveRouteState).where(
        AdaptiveRouteState.student_id == student_id, AdaptiveRouteState.topic_id == topic_id))
    state = result.scalar_one_or_none()
    if state is None:
        state = AdaptiveRouteState(student_id=student_id, topic_id=topic_id)
        db.add(state)
    state.theory_score, state.theory_max = theory, theory_max
    state.practice_score, state.practice_max = practice, practice_max
    state.route, state.reason = route, reason
    return state

async def revise_state_after_series(db, state: AdaptiveRouteState, correct: int, total: int,
                                    hints: int, answers: dict):
    new_route, reason = revise_bot_route(state.route, correct, total, hints,
                                         state.theory_score, state.practice_score)
    db.add(AdaptiveSeriesAttempt(student_id=state.student_id, topic_id=state.topic_id,
        route=state.route, correct=correct, total=total, hints_used=hints, answers=answers))
    state.route, state.reason = new_route, reason
    return new_route, reason

async def build_route(db: AsyncSession, student_id: int, topic_id: int, scores: dict[int, float]):
    """Create a topic-specific route. Thresholds are transparent pedagogical rules, not an AI diagnosis."""
    old = await db.execute(select(LearningRouteStep).where(
        LearningRouteStep.student_id == student_id,
        LearningRouteStep.topic_id == topic_id,
    ))
    for step in old.scalars().all():
        await db.delete(step)
    components_result = await db.execute(
        select(TopicComponent).where(TopicComponent.topic_id == topic_id).order_by(TopicComponent.sort_order)
    )
    components = components_result.scalars().all()
    order = 0
    for component in components:
        score = scores.get(component.id, 0)
        if score < 70:
            steps = [
                ("Разобрать основу", "Диагностика показала, что этот компонент требует повторения.", "theory"),
                ("Посмотреть разобранный пример", "Закрепите понимание на примере перед самостоятельной практикой.", "example"),
                ("Выполнить тренировочное задание", "Проверьте, можете ли применить материал самостоятельно.", "practice"),
                ("Повторно проверить понимание", "После практики вернитесь к ключевому вопросу компонента.", "recheck"),
            ]
        elif score < 85:
            steps = [
                ("Закрепить материал на практике", "Базовое понимание сформировано; рекомендуется практическое применение.", "practice"),
                ("Решить задачу повышенной сложности", "Проверьте устойчивость навыка в новой ситуации.", "challenge"),
            ]
        else:
            steps = [
                ("Перейти к задаче повышенной сложности", "Компонент освоен по результатам диагностики; можно углубить применение.", "challenge"),
            ]
        for title, rationale, kind in steps:
            db.add(LearningRouteStep(student_id=student_id, topic_id=topic_id,
                component_id=component.id, title=f"{component.title}: {title}",
                rationale=rationale, content=component.description, step_type=kind,
                status="available", sort_order=order))
            order += 1
    await db.flush()
