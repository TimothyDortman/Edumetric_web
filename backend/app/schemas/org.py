from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, EmailStr, Field

Role = Literal["admin", "teacher", "student"]


class GroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    specialty: Optional[str] = Field(default=None, max_length=200)


class GroupUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    specialty: Optional[str] = Field(default=None, max_length=200)
    is_active: Optional[bool] = None


class GroupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    specialty: Optional[str] = None
    invite_code: Optional[str] = None  # hidden from students
    owner_id: int
    is_active: bool
    created_at: Optional[datetime] = None


class JoinGroup(BaseModel):
    code: str = Field(min_length=4, max_length=16)


class MemberOut(BaseModel):
    user_id: int
    email: EmailStr
    full_name: Optional[str] = None


class CourseCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: Optional[str] = None
    discipline: Optional[str] = Field(default=None, max_length=200)
    specialty: Optional[str] = Field(default=None, max_length=200)
    group_id: Optional[int] = None


class CourseUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = None
    discipline: Optional[str] = Field(default=None, max_length=200)
    specialty: Optional[str] = Field(default=None, max_length=200)
    group_id: Optional[int] = None


class CourseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    title: str
    description: Optional[str] = None
    discipline: Optional[str] = None
    specialty: Optional[str] = None
    status: str
    approval_status: str = "approved"
    teacher_id: int
    group_id: Optional[int] = None
    created_at: Optional[datetime] = None


class SectionCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    position: int = 0


class SectionUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    position: Optional[int] = None


class SectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    course_id: int
    title: str
    position: int


class AdminUserCreate(BaseModel):
    email: EmailStr
    full_name: Optional[str] = Field(default=None, max_length=200)
    role: Role
    group_id: Optional[int] = None


class AdminUserUpdate(BaseModel):
    role: Optional[Role] = None
    is_active: Optional[bool] = None
    full_name: Optional[str] = Field(default=None, max_length=200)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    email: EmailStr
    full_name: Optional[str] = None
    role: str
    is_active: bool
    demo_password: Optional[str] = None
    created_at: Optional[datetime] = None

class AdminGroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    specialty: Optional[str] = Field(default=None, max_length=200)
    teacher_id: int

class AdminGroupAssign(BaseModel):
    teacher_id: int

class AdminCourseCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    discipline: Optional[str] = Field(default=None, max_length=200)
    description: Optional[str] = None
    group_id: Optional[int] = None
    teacher_id: int

class AdminCourseAssign(BaseModel):
    teacher_id: int
    group_id: Optional[int] = None
