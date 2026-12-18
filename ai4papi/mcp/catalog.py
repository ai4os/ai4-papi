"""Cached, filtered catalog of deployable MCP servers from the Official MCP Registry."""

from datetime import datetime, timezone
from threading import Lock
from typing import Any

from ai4papi.mcp.packages import (
    MCPPackageNotDeployableError,
    _is_registry_server_supported,
    get_registry_deployment_type,
)
from ai4papi.mcp.metadata import build_mcp_list_item
from ai4papi.mcp.registry import (
    MCPRegistryClient,
    MCPRegistryError,
    OFFICIAL_META_KEY,
)

SEARCHABLE_FIELDS = ("name", "title", "description")
STATUS_MAP = {
    "active": "healthy",
    "deprecated": "unknown",
    "deleted": "unhealthy",
}


def _build_search_text(server: dict[str, Any]) -> str:
    """Join the searchable fields, one per line, so matches cannot span two fields."""

    values = (server.get(field) for field in SEARCHABLE_FIELDS)
    return "\n".join(value.casefold() for value in values if isinstance(value, str))


class MCPRegistryCatalog:
    """Keep an in-memory snapshot so API requests do not page through the Registry."""

    def __init__(self) -> None:
        self._servers: list[dict[str, Any]] | None = None
        self._search_texts: list[str] = []
        self._cached_at: datetime | None = None
        self._lock = Lock()
        self._refresh_lock = Lock()

    def refresh(self, registry: MCPRegistryClient) -> None:
        """Fetch all pages and atomically replace the active supported catalog."""
        with self._refresh_lock:
            servers: list[dict[str, Any]] = []
            search_texts: list[str] = []
            seen_names: set[str] = set()
            seen_cursors: set[str] = set()
            cursor = None

            while True:
                page = registry.list_servers(limit=100, cursor=cursor)
                for entry in page["servers"]:
                    if not isinstance(entry, dict):
                        raise MCPRegistryError(
                            "The MCP registry returned an invalid server entry."
                        )

                    server = entry.get("server", {})
                    entry_metadata = entry.get("_meta") or {}
                    if not isinstance(entry_metadata, dict):
                        raise MCPRegistryError(
                            "The MCP registry returned invalid server metadata."
                        )
                    metadata = entry_metadata.get(OFFICIAL_META_KEY, {})
                    if not isinstance(server, dict) or not isinstance(metadata, dict):
                        raise MCPRegistryError(
                            "The MCP registry returned an invalid server entry."
                        )
                    registry_status = metadata.get("status")
                    if (
                        registry_status not in STATUS_MAP
                        or metadata.get("isLatest") is not True
                    ):
                        continue

                    name = server.get("name")
                    if (
                        not isinstance(name, str)
                        or name in seen_names
                        or not _is_registry_server_supported(server)
                    ):
                        continue

                    try:
                        deployment_type = get_registry_deployment_type(server)
                    except MCPPackageNotDeployableError:
                        continue

                    seen_names.add(name)
                    title = server.get("title")
                    description = server.get("description")
                    version = server.get("version")
                    website_url = server.get("websiteUrl")
                    servers.append(
                        build_mcp_list_item(
                            id=name,
                            name=name,
                            title=title if isinstance(title, str) else None,
                            description=(
                                description if isinstance(description, str) else None
                            ),
                            version=version if isinstance(version, str) else None,
                            litellm_status=None,
                            source_id=name,
                            source_status=STATUS_MAP[registry_status],
                            source_url=(
                                website_url if isinstance(website_url, str) else None
                            ),
                            deployment_type=deployment_type,
                        )
                    )
                    search_texts.append(_build_search_text(server))

                next_cursor = page["metadata"].get("nextCursor")
                if not next_cursor:
                    break
                if not isinstance(next_cursor, str) or next_cursor in seen_cursors:
                    raise MCPRegistryError(
                        "The MCP registry returned an invalid pagination cursor."
                    )

                seen_cursors.add(next_cursor)
                cursor = next_cursor

            with self._lock:
                self._servers = servers
                self._search_texts = search_texts
                self._cached_at = datetime.now(timezone.utc)

    def needs_refresh(self, *, max_age_seconds: int) -> bool:
        with self._lock:
            return (
                self._cached_at is None
                or (datetime.now(timezone.utc) - self._cached_at).total_seconds()
                >= max_age_seconds
            )

    def get_page(
        self,
        *,
        limit: int,
        offset: int,
        search: str | None = None,
    ) -> dict[str, Any] | None:
        """Return a filtered local page, or None until the snapshot is ready."""
        # Only hold the lock to read a consistent snapshot. The lists are replaced,
        # never mutated, so filtering can run without blocking other requests.
        with self._lock:
            all_servers = self._servers
            search_texts = self._search_texts
            cached_at = self._cached_at

        if all_servers is None or cached_at is None:
            return None

        matching_servers = all_servers
        if search:
            normalized_search = search.casefold()
            matching_servers = [
                entry
                for entry, search_text in zip(all_servers, search_texts)
                if normalized_search in search_text
            ]

        total = len(matching_servers)
        servers = matching_servers[offset : offset + limit]
        next_offset = offset + len(servers)
        return {
            "servers": servers,
            "metadata": {
                "count": len(servers),
                "nextCursor": str(next_offset) if next_offset < total else None,
                "totalCount": total,
                "cachedAt": cached_at.isoformat(),
            },
        }


registry_catalog = MCPRegistryCatalog()
