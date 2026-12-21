from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr

from app.db.models import Role


class LoginRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"email": "pharmacist@example.com", "password": "<테스트 계정 비밀번호>"}]
        }
    )

    email: EmailStr
    password: SecretStr


class AccountResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: EmailStr
    display_name: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_at: datetime
    account: AccountResponse


class SessionPharmacy(BaseModel):
    id: UUID
    name: str


class PharmacyResponse(SessionPharmacy):
    role: Role


class SessionUser(BaseModel):
    id: UUID
    name: str
    email: EmailStr
    role: Role


class SessionResponse(BaseModel):
    user: SessionUser
    pharmacies: list[SessionPharmacy]
    pharmacy: SessionPharmacy | None = Field(
        description="현재 세션에서 선택한 약국. 미선택 시 null."
    )


class SelectPharmacyRequest(BaseModel):
    pharmacy_id: UUID = Field(
        alias="pharmacyId",
        description="세션 응답의 pharmacies 배열에서 선택한 약국 ID",
        examples=["70000000-0000-4000-8000-000000000001"],
    )
