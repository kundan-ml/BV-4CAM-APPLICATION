"""Router composition and legacy read-only imports.

Implementations live in endpoints/<capability>.py. New callers should import
their capability directly; this facade keeps existing internal lookups working.
"""

from fastapi import APIRouter, Depends

from app.api.endpoints import auth as _auth
from app.api.endpoints import camera as _camera
from app.api.endpoints import configuration as _configuration
from app.api.endpoints import datasets as _datasets
from app.api.endpoints import diagnostics as _diagnostics
from app.api.endpoints import focus as _focus
from app.api.endpoints import hardware as _hardware
from app.api.endpoints import history as _history
from app.api.endpoints import inspection as _inspection
from app.api.endpoints import inspection_history as _inspection_history
from app.api.endpoints import inspection_recipes as _inspection_recipes
from app.api.endpoints import maintenance as _maintenance
from app.api.endpoints import ml_settings as _ml_settings
from app.api.endpoints import registration as _registration
from app.api.endpoints import reports as _reports
from app.api.endpoints import retention as _retention
from app.api.endpoints import streams as _streams
from app.api.endpoints import system as _system
from app.core.http_session import authorize_mutation

_MODULES = (
    _auth,
    _system,
    _camera,
    _hardware,
    _configuration,
    _ml_settings,
    _inspection_recipes,
    _inspection_history,
    _maintenance,
    _retention,
    _datasets,
    _diagnostics,
    _inspection,
    _history,
    _focus,
    _reports,
    _registration,
    _streams,
)
router = APIRouter(prefix="/api/v1", dependencies=[Depends(authorize_mutation)])
for module in _MODULES:
    router.include_router(module.router)


def __getattr__(name: str):
    for module in _MODULES:
        if hasattr(module, name):
            return getattr(module, name)
    raise AttributeError(name)
