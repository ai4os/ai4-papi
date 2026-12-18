"""Manage external MCP servers exposed through LiteLLM."""

from copy import deepcopy

from fastapi import APIRouter, Depends, HTTPException
import requests

import ai4papi.conf as papiconf
from ai4papi.clients.litellm import LiteLLMClient
from ai4papi.mcp.metadata import build_mcp_list_item
from ai4papi.mcp.nomad import (
    MCPNomadClient,
    MCPNomadDeploymentNotFoundError,
    MCPNomadError,
)

router = APIRouter(
    prefix="/mcp/platform",
    tags=["AI4OS LLM (MCP)"],
    responses={404: {"description": "Not found"}},
)


def get_litellm_client() -> LiteLLMClient:
    return LiteLLMClient(
        base_url=papiconf.LITELLM_URL,
        api_key=papiconf.LITELLM_API_KEY,
    )


def get_mcp_nomad_client() -> MCPNomadClient:
    return MCPNomadClient()


def _redact_mcp_registration(server: dict) -> dict:
    """Remove upstream credentials from LiteLLM admin responses."""

    registration = deepcopy(server)
    static_headers = registration.get("static_headers")
    if isinstance(static_headers, dict):
        registration["static_headers"] = {name: "***" for name in static_headers}
    if registration.get("credentials"):
        registration["credentials"] = "***"
    return registration


def _mcp_status_by_server_id(
    litellm: LiteLLMClient,
    servers: list[dict],
) -> dict[str, str]:
    server_ids = [
        server["server_id"]
        for server in servers
        if isinstance(server.get("server_id"), str)
    ]
    health_checks = litellm.list_mcp_server_health(server_ids) if server_ids else []
    status_by_server_id = {}
    for health in health_checks:
        if not isinstance(health, dict) or not isinstance(health.get("server_id"), str):
            continue
        status = health.get("status")
        status = status.lower() if isinstance(status, str) else "unknown"
        status_by_server_id[health["server_id"]] = (
            status
            if status in {"healthy", "reachable", "unhealthy", "unknown"}
            else "unknown"
        )
    return status_by_server_id


@router.get("")
def list_mcps(
    litellm: LiteLLMClient = Depends(get_litellm_client),
    nomad: MCPNomadClient = Depends(get_mcp_nomad_client),
):
    """List public LiteLLM MCPs with health and Nomad deployment status."""
    try:
        servers = litellm.list_public_accessible_mcp_servers()
        status_by_server_id = _mcp_status_by_server_id(litellm, servers)

        deployments_by_id = {}
        for server in servers:
            mcp_info = server.get("mcp_info") or {}
            if not isinstance(mcp_info, dict):
                continue
            if mcp_info.get("deployment_type") != "self_deployed":
                continue

            # LiteLLM is the catalogue and source of authorization. Nomad is only
            # queried for the concrete job referenced by an accessible MCP; PAPI
            # never enumerates a namespace looking for additional MCP jobs.
            job_id = mcp_info.get("nomad_job_id")
            namespace = mcp_info.get("nomad_namespace")
            if not job_id or not namespace:
                continue
            try:
                deployments_by_id[job_id] = nomad.get_mcp_deployment(
                    job_id,
                    namespace,
                )
            except MCPNomadDeploymentNotFoundError:
                deployments_by_id[job_id] = {
                    "job_id": job_id,
                    "namespace": namespace,
                    "status": "missing",
                    "healthy": False,
                    "endpoint": None,
                    "error_message": "The referenced Nomad job no longer exists.",
                }
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else 502
        detail = exc.response.text if exc.response is not None else str(exc)
        raise HTTPException(status_code=status_code, detail=detail) from exc
    except (requests.RequestException, ValueError, MCPNomadError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    # Attach Nomad state only to self-deployed LiteLLM registrations.
    result = []
    for server in servers:
        mcp_info = server.get("mcp_info") or {}
        if not isinstance(mcp_info, dict):
            mcp_info = {}
        server_id = server.get("server_id")
        registry_name = mcp_info.get("registry_name")
        job_id = mcp_info.get("nomad_job_id")
        deployment = deployments_by_id.get(job_id, {})
        registry_title = mcp_info.get("title")
        server_name = mcp_info.get("server_name") or server.get("server_name")

        result.append(
            build_mcp_list_item(
                id=server_id,
                name=registry_name if isinstance(registry_name, str) else server_name,
                title=(
                    registry_title if isinstance(registry_title, str) else server_name
                ),
                description=(
                    mcp_info.get("description")
                    or _redact_mcp_registration(server).get("description")
                ),
                version=mcp_info.get("registry_version"),
                litellm_status=status_by_server_id.get(server_id, "unknown"),
                source_id=registry_name if isinstance(registry_name, str) else None,
                source_status=mcp_info.get("registry_status"),
                source_url=None,
                deployment_type=mcp_info.get("deployment_type") or "remote",
                deployment_id=job_id,
                deployment_status=deployment.get("status"),
                deployment_healthy=deployment.get("healthy"),
                created_at=server.get("created_at"),
            )
        )

    return result
