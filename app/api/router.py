from fastapi import APIRouter

from app.api.routes import (
    auth,
    devices,
    health,
    inspection,
    inspection_feed,
    inspection_workflow,
    reviews,
)

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(inspection.router)
api_router.include_router(devices.router)
api_router.include_router(inspection_feed.router)
api_router.include_router(inspection_workflow.router)
api_router.include_router(reviews.router)
