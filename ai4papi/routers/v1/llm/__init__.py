import fastapi

from . import chat, keys, mcp_platform, mcp_self, mcp_user

router = fastapi.APIRouter()

router.include_router(
    router=chat.router,
    prefix="/llm",
)

router.include_router(
    router=keys.router,
    prefix="/llm",
)

router.include_router(
    router=mcp_self.router,
    prefix="/llm",
)

router.include_router(
    router=mcp_platform.router,
    prefix="/llm",
)

router.include_router(router=mcp_user.router, prefix="/llm")
