from pydantic import BaseModel


class ErrorDetail(BaseModel):
    detail: str


AUTH_REQUIRED = {
    401: {
        "model": ErrorDetail,
        "description": "세션 또는 Bearer 인증이 필요하거나 만료됐습니다.",
        "content": {"application/json": {"example": {"detail": "authentication_required"}}},
    },
    503: {
        "model": ErrorDetail,
        "description": "서버에 데이터베이스 연결이 설정되지 않았습니다.",
        "content": {"application/json": {"example": {"detail": "database_not_configured"}}},
    },
}

PHARMACY_ACCESS_ERRORS = {
    **AUTH_REQUIRED,
    403: {
        "model": ErrorDetail,
        "description": "선택한 약국과 업무 경로가 다르거나 쓰기 요청 출처가 허용되지 않습니다.",
        "content": {"application/json": {"example": {"detail": "pharmacy_not_selected"}}},
    },
    404: {
        "model": ErrorDetail,
        "description": "접근 가능한 약국 또는 해당 약국의 요청 자원이 없습니다.",
        "content": {"application/json": {"example": {"detail": "pharmacy_not_found"}}},
    },
}
