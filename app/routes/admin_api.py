from fastapi import APIRouter

from routes.admin_keys import router as keys_router
from routes.admin_models import router as models_router
from routes.admin_settings import router as settings_router
from routes.admin_telemetry import router as telemetry_router

router = APIRouter()
router.include_router(telemetry_router)
router.include_router(models_router)
router.include_router(keys_router)
router.include_router(settings_router)
