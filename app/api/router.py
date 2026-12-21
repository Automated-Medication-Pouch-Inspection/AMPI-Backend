from fastapi import APIRouter

from app.api.routes import auth, health, inspection, reviews

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(inspection.router)
api_router.include_router(reviews.router)
