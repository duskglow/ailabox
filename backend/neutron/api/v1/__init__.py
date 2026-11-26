from fastapi import APIRouter

from neutron.api.v1 import auth, mail, system, tokens

router = APIRouter(prefix="/api/v1")
router.include_router(system.router)
router.include_router(auth.router)
router.include_router(tokens.router)
router.include_router(mail.router)
