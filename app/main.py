from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import sessionmaker

from app import __version__
from app.api.router import api_router
from app.core.config import Settings
from app.db.connection import create_db_engine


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
            "AMPI 약포장 검수 API입니다. "
            "`POST /api/v1/auth/login` 응답의 `access_token`을 **Authorize**에 입력한 뒤 "
            "`GET /api/v1/pharmacies`에서 접근 가능한 약국을 조회할 수 있습니다. "
            "웹 로그인은 `POST /api/v1/auth/session`으로 세션 쿠키를 발급받습니다. "
            "포지 검출 수량은 `0`으로 0정을, `null`로 판독 불가를 표현합니다."
        ),
        openapi_tags=[
            {"name": "health", "description": "서버 상태를 확인합니다."},
            {"name": "authentication", "description": "로그인 세션과 소속 약국을 조회합니다."},
            {"name": "inspection", "description": "장비, 검수 세션, 포지 결과를 관리합니다."},
            {"name": "reviews", "description": "약사 확인이 필요한 포지와 판정 이력을 관리합니다."},
        ],
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url="/redoc" if settings.docs_enabled else None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
        lifespan=lifespan,
    )
    application.state.settings = settings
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
