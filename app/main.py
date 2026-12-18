from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.orm import sessionmaker

from app import __version__
from app.api.router import api_router
from app.core.config import Settings
from app.db.connection import create_db_engine


async def validation_exception_handler(
    request: Request, error: RequestValidationError
) -> JSONResponse:
    if (
        request.method == "POST"
        and "session_id" in request.path_params
        and request.url.path.endswith("/pouches")
    ):
        # 포지 요청의 오류 응답에서 촬영 데이터나 원본 입력을 다시 보내지 않습니다.
        details = [{key: issue[key] for key in ("type", "loc", "msg")} for issue in error.errors()]
        return JSONResponse(status_code=422, content={"detail": details})
    return await request_validation_exception_handler(request, error)


@asynccontextmanager
async def lifespan(application: FastAPI):
    try:
        yield
    finally:
        engine = application.state.db_engine
        if engine is not None:
            engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings if settings is not None else Settings()
    application = FastAPI(
        title=settings.app_name,
        version=__version__,
        description=(
            "**프론트 연동 순서**\n\n"
            "1. `POST /api/v1/auth/session`으로 로그인합니다. 약국이 여러 곳이면 "
            "`PUT /api/v1/auth/session/pharmacy`로 선택합니다. 이후 업무 경로에 "
            "`pharmacy.id`를 넣습니다.\n"
            "2. 검수 스냅샷을 받은 뒤 `lastSeq` 이후 이벤트를 조회합니다. "
            "약국을 바꿀 때는 새 약국의 스냅샷부터 받습니다.\n"
            "3. 포지 상세에서 `version`을 읽고 판정을 저장합니다. "
            "이력 목록에서 저장된 결과를 확인합니다.\n\n"
            "**Swagger에서 직접 호출**\n\n"
            "`POST /api/v1/auth/login`으로 받은 `access_token`을 **Authorize**의 "
            "`HTTPBearer` 항목에 입력하세요. "
            "`GET /api/v1/pharmacies`에서 호출에 사용할 약국 ID를 확인할 수 있습니다."
        ),
        openapi_tags=[
            {"name": "authentication", "description": "S-01 · S-02 로그인, 세션과 약국 선택"},
            {"name": "live inspection", "description": "S-03 스냅샷과 순번 기반 변경 조회"},
            {
                "name": "inspection workflow",
                "description": "S-04 · S-05 포지 상세, 약사 판정과 이력",
            },
            {"name": "inspection", "description": "S-03 · S-06 등록 장비, 검수 세션과 포지 수집"},
            {"name": "devices", "description": "S-06 장비 등록, Edge 상태와 외부 카메라"},
            {"name": "reviews", "description": "기존 포지 미확인 목록과 판정 이력"},
            {"name": "health", "description": "서버 상태"},
        ],
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url="/redoc" if settings.docs_enabled else None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
        swagger_ui_parameters={"displayRequestDuration": True, "docExpansion": "list"},
        lifespan=lifespan,
    )
    application.state.settings = settings
    application.add_exception_handler(RequestValidationError, validation_exception_handler)
    engine = create_db_engine(settings.database_url) if settings.database_url else None
    application.state.db_engine = engine
    application.state.db_session_factory = (
        sessionmaker(engine, expire_on_commit=False) if engine is not None else None
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )
    application.include_router(api_router)
    return application


app = create_app()
