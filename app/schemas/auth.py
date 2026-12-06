from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr

from app.db.models import Role


class LoginRequest(BaseModel):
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
    pharmacy: SessionPharmacy | None


class SelectPharmacyRequest(BaseModel):
    pharmacy_id: UUID = Field(alias="pharmacyId")
