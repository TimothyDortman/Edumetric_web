from pydantic import BaseModel,EmailStr,Field

class RegisterRequest(BaseModel):
    email: EmailStr
    password: str | None = Field(default=None, min_length=8, max_length=128)
    full_name: str | None = Field(default=None, max_length=200)
    invite_code: str | None = Field(default=None, min_length=4, max_length=16)

class RegisterResponse(BaseModel):
    id: str
    email: EmailStr
    role: str
    full_name: str | None = None
    generated_password: str | None = None

class LoginRequest(BaseModel):
    email: EmailStr
    password: str

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


