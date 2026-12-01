"""List supported MCP servers from the Official MCP Registry."""

from fastapi import APIRouter, Depends, HTTPException, Query

from ai4papi.mcp.catalog import MCPRegistryCatalog, registry_catalog
from ai4papi.mcp.registry import MCPRegistryClient

router = APIRouter(
    prefix="/mcp/self",
    tags=["AI4OS LLM (MCP)"],
    responses={404: {"description": "Not found"}},
)


def get_registry_catalog() -> MCPRegistryCatalog:
    return registry_catalog


def get_registry_client() -> MCPRegistryClient:
    return MCPRegistryClient()


def refresh_registry_catalog() -> None:
    registry_catalog.refresh(get_registry_client())


@router.get("")
def list_registry_mcps(
    limit: int = Query(default=30, ge=1, le=100),
    cursor: str | None = None,
    search: str | None = None,
    catalog: MCPRegistryCatalog = Depends(get_registry_catalog),
):
    """List cached, active, supported latest-version MCP servers."""
    normalized_search = search.strip() if search is not None else ""
    if normalized_search and len(normalized_search) < 3:
        raise HTTPException(
            status_code=422,
            detail="Search terms must contain at least 3 characters.",
        )

    try:
        offset = int(cursor) if cursor is not None else 0
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="The cursor must be a non-negative integer.",
        ) from exc
    if offset < 0:
        raise HTTPException(
            status_code=400,
            detail="The cursor must be a non-negative integer.",
        )

    page = catalog.get_page(
        limit=limit,
        offset=offset,
        search=normalized_search or None,
    )
    if page is None:
        raise HTTPException(
            status_code=503,
            detail="The self-deployed MCP Registry catalog is warming up. Retry shortly.",
            headers={"Retry-After": "60"},
        )
    return page
