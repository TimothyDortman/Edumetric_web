from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Literal, Any

class TopicCreate(BaseModel):
    title: str = Field(min_length=2, max_length=255)
    discipline: str = Field(default="Электротехника", max_length=255)
    description: Optional[str] = None
    is_published: bool = False
    course_id: int | None = None

class TopicUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=2, max_length=255)
    discipline: Optional[str] = Field(default=None, max_length=255)
    description: Optional[str] = None

class ComponentCreate(BaseModel):
    title: str = Field(min_length=2, max_length=255)
    description: Optional[str] = None
    sort_order: int = 0

class QuestionCreate(BaseModel):
    prompt: str
    options: List[str] = Field(min_length=2)
    correct_option: int = Field(ge=0)
    explanation: Optional[str] = None

class DiagnosticSubmit(BaseModel):
    # question_id -> selected option index
    answers: Dict[int, int]

class RouteStepOut(BaseModel):
    id: int
    title: str
    rationale: str
    content: Optional[str]
    step_type: str
    status: str
    sort_order: int
    class Config:
        from_attributes = True

class RichQuestionCreate(BaseModel):
    prompt: str = Field(min_length=10)
    kind: Literal["theory", "practice"]
    difficulty: Literal["easy", "standard", "hard"] = "standard"
    options: List[str] = Field(min_length=2)
    correct_option: int = Field(ge=0)
    explanation: Optional[str] = None
    sample: Optional[str] = None
    algorithm: Optional[str] = None
    hints: List[str] = Field(default_factory=list)
    why: Optional[Dict[str, Any]] = None
    advanced: Optional[Dict[str, Any]] = None
    variant_family: Optional[str] = Field(default=None, max_length=120)

class RichQuestionUpdate(BaseModel):
    prompt: Optional[str] = Field(default=None, min_length=10)
    kind: Optional[Literal["theory", "practice"]] = None
    difficulty: Optional[Literal["easy", "standard", "hard"]] = None
    options: Optional[List[str]] = Field(default=None, min_length=2)
    correct_option: Optional[int] = Field(default=None, ge=0)
    explanation: Optional[str] = None
    sample: Optional[str] = None
    algorithm: Optional[str] = None
    hints: Optional[List[str]] = None
    why: Optional[Dict[str, Any]] = None
    advanced: Optional[Dict[str, Any]] = None
    variant_family: Optional[str] = Field(default=None, max_length=120)

class RichDiagnosticSubmit(BaseModel):
    session_id: str
    answers: Dict[int, Any]

class SeriesSubmit(BaseModel):
    session_id: str
    answers: Dict[int, Any]

class TeacherRouteUpdate(BaseModel):
    route: Literal["A", "B", "C", "D"]
    reason: str = Field(min_length=4, max_length=1000)
