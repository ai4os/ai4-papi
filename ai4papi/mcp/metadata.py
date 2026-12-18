"""Normalized metadata returned by MCP listing endpoints."""

from typing import Any


def build_mcp_list_item(
    *,
    id: str | None,
    name: str | None,
    title: str | None,
    description: str | None,
    version: str | None,
    litellm_status: str | None,
    source_id: str | None,
    source_status: str | None,
    source_url: str | None,
    deployment_type: str | None,
    deployment_id: str | None = None,
    deployment_status: str | None = None,
    deployment_healthy: bool | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Build the shared response shape for Registry entries and MCP registrations."""
    normalized_name = name or id
    return {
        "id": id,
        "name": normalized_name,
        "title": title or normalized_name,
        "description": description,
        "version": version,
        "litellm": {"status": litellm_status},
        "source": {
            "type": "registry" if source_id else "unknown",
            "id": source_id,
            "status": source_status,
            "url": source_url,
        },
        "deployment": {
            "type": deployment_type,
            "id": deployment_id,
            "status": deployment_status,
            "healthy": deployment_healthy,
        },
        "created_at": created_at,
    }
