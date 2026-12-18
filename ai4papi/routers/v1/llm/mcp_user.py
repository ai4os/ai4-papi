"""Manage the authenticated user's MCP servers."""

from copy import deepcopy

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPBearer
import requests

import ai4papi.conf as papiconf
from ai4papi import auth, quotas, utils
from ai4papi.clients.litellm import LiteLLMClient
from ai4papi.mcp.metadata import build_mcp_list_item
from ai4papi.routers.v1.llm.mcp_platform import (
    _mcp_status_by_server_id,
    _redact_mcp_registration,
    get_litellm_client,
    get_mcp_nomad_client,
)
from ai4papi.mcp.nomad import (
    MCPNomadClient,
    MCPNomadError,
)
from ai4papi.mcp.packages import (
    MCPPackageNotDeployableError,
    select_npm_mcp_package,
)
from ai4papi.mcp.registry import (
    MCPRegistryClient,
    MCPRegistryError,
    MCPRegistryTimeoutError,
    MCPRegistryUnavailableError,
    MCPServerNotFoundError,
    select_remote_endpoint,
)

router = APIRouter(
    prefix="/mcp/user",
    tags=["AI4OS LLM (MCP)"],
    responses={404: {"description": "Not found"}},
)

security = HTTPBearer()


def get_registry_client() -> MCPRegistryClient:
    return MCPRegistryClient()


@router.get("/config")
def get_user_mcp_configuration(vo: str):
    """Return the default MCP configuration with hardware limits for the VO."""
    configuration = deepcopy(papiconf.MCP["user"]["full"])
    configuration["hardware"] = quotas.limit_resources(
        item_name="mcp",
        vo=vo,
    )
    return configuration


@router.get("")
def list_user_mcps(
    authorization=Depends(security),
    litellm: LiteLLMClient = Depends(get_litellm_client),
):
    """List MCP servers accessible to the authenticated user."""
    auth_info = auth.get_user_info(token=authorization.credentials)
    auth.check_authorization(auth_info)

    try:
        servers = litellm.list_user_accessible_mcp_servers(auth_info["id"])
        status_by_server_id = _mcp_status_by_server_id(litellm, servers)
        result = []
        for server in servers:
            mcp_info = server.get("mcp_info") or {}
            if not isinstance(mcp_info, dict):
                mcp_info = {}
            server_id = server.get("server_id")
            result.append(
                build_mcp_list_item(
                    id=server_id,
                    name=(
                        mcp_info.get("registry_name")
                        if isinstance(mcp_info.get("registry_name"), str)
                        else mcp_info.get("server_name") or server.get("server_name")
                    ),
                    title=(
                        mcp_info.get("title")
                        or mcp_info.get("server_name")
                        or server.get("server_name")
                    ),
                    description=(
                        mcp_info.get("description")
                        or _redact_mcp_registration(server).get("description")
                    ),
                    version=mcp_info.get("registry_version"),
                    litellm_status=status_by_server_id.get(server_id, "unknown"),
                    source_id=(
                        mcp_info.get("registry_name")
                        if isinstance(mcp_info.get("registry_name"), str)
                        else None
                    ),
                    source_status=mcp_info.get("registry_status"),
                    source_url=None,
                    deployment_type=mcp_info.get("deployment_type") or "remote",
                    deployment_id=mcp_info.get("nomad_job_id"),
                    created_at=server.get("created_at"),
                )
            )
        return result
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else 502
        detail = exc.response.text if exc.response is not None else str(exc)
        raise HTTPException(status_code=status_code, detail=detail) from exc
    except (requests.RequestException, ValueError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("", status_code=201)
def create_mcp(
    vo: str,
    mcp_type: str,
    conf: dict | None = None,
    authorization=Depends(security),
    registry: MCPRegistryClient = Depends(get_registry_client),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    nomad: MCPNomadClient = Depends(get_mcp_nomad_client),
):
    """Register a remote MCP or deploy its npm package in Nomad."""
    auth_info = auth.get_user_info(token=authorization.credentials)
    auth.check_authorization(auth_info)

    user_conf = deepcopy(papiconf.MCP["user"]["values"])
    # Update values conf in case we received a submitted conf
    if conf is not None:
        user_conf = utils.update_values_conf(
            submitted=conf,
            reference=user_conf,
        )

    # Utils validate conf
    user_conf = utils.validate_conf(user_conf)

    mcp_id = user_conf["general"]["mcp_id"]
    if not isinstance(mcp_id, str) or not mcp_id.strip():
        raise HTTPException(
            status_code=400,
            detail="The general.mcp_id parameter is required.",
        )

    # Check if the provided configuration is within the job quotas
    # We only do this for tools that have a "hardware" section in the conf
    if mcp_type != "remote":
        quotas.check_jobwise(conf=user_conf, vo=vo, item_name="mcp")

    server_id = None
    access_was_granted = False
    try:
        # Registry lookup and endpoint selection are read-only. LiteLLM is mutated
        # only after the requested name resolves to a supported remote or package.
        registry_server = registry.get_server(mcp_id)

        remote_endpoint = None
        if registry_server.get("remotes"):
            try:
                remote_endpoint = select_remote_endpoint(registry_server)
            except MCPRegistryError:
                # A hybrid entry may expose only SSE remotely but also publish a
                # supported npm package. It can still be deployed even though the
                # provider endpoint itself is unsupported.
                if not registry_server.get("packages"):
                    raise

        if remote_endpoint is not None:
            # Remote and hybrid entries prefer a provider-hosted Streamable HTTP
            # endpoint, avoiding an unnecessary Nomad deployment.
            deployment_type = "remote"
            deployment = None
            endpoint = remote_endpoint
            registration = litellm.create_remote_mcp_server(
                registry_server=registry_server,
                owner=auth_info["id"],
                endpoint=endpoint,
            )
        else:
            # Deployable case: validate the VO before consuming cluster resources.
            auth.check_authorization(auth_info, vo)

            package = select_npm_mcp_package(registry_server)
            namespace = papiconf.MAIN_CONF["nomad"]["namespaces"][vo]
            base_domain = papiconf.MAIN_CONF["lb"]["domain"][vo]

            # Use the same configuration flow as catalog modules: start from the
            # declarative YAML defaults, merge only known submitted keys and enforce
            # the resource ranges before creating any Nomad resource.
            user_conf = deepcopy(papiconf.MCP["user"]["values"])
            if conf is not None:
                user_conf = utils.update_values_conf(
                    submitted=conf,
                    reference=user_conf,
                )
            user_conf = utils.validate_conf(user_conf)
            quotas.check_jobwise(conf=user_conf, vo=vo, item_name="mcp")

            submitted = nomad.create_mcp_deployment(
                registry_server=registry_server,
                package=package,
                owner=auth_info["id"],
                namespace=namespace,
                base_domain=base_domain,
                litellm_url=papiconf.LITELLM_URL,
                litellm_api_key=papiconf.LITELLM_API_KEY,
                resources=user_conf["hardware"],
                title=user_conf["general"].get("title") or None,
            )

            # Nomad accepted the durable resource, so return immediately. Its
            # poststart task now waits for the MCP, registers it in LiteLLM with
            # Nomad metadata and updates the user's stable access group.
            return {
                "name": registry_server["name"],
                "version": registry_server["version"],
                "deployment_type": "self_deployed",
                "endpoint": None,
                "registration": None,
                "deployment": submitted,
            }

        server_id = registration["server_id"]

        # All of this user's MCPs share one stable private access group. Existing
        # keys should include that group; the shared authorization team is never changed.
        key_ids = litellm.list_user_key_ids(auth_info["id"])
        access_group = litellm.add_asset_to_user_access_group(
            owner=auth_info["id"],
            asset_type="mcp",
            asset_id=server_id,
            key_ids=key_ids,
        )
        access_was_granted = True

        # Persist the group link while retaining the remote Registry metadata. Add user access group id to the MCP info.
        mcp_info = dict(registration.get("mcp_info") or {})
        mcp_info.update(
            {
                "access_group_id": access_group["access_group_id"],
                "access_group_name": access_group["access_group_name"],
            }
        )
        registration = litellm.update_mcp_server_metadata(server_id, mcp_info)

    except Exception as exc:
        # Rollback MCP creation to avoid having dangling resources
        if server_id is not None:
            try:
                litellm.delete_mcp_server(server_id)
            except requests.RequestException:
                pass
            if access_was_granted:
                try:
                    litellm.remove_asset_from_user_access_group(
                        owner=auth_info["id"],
                        asset_type="mcp",
                        asset_id=server_id,
                    )
                except requests.RequestException:
                    pass

        # Convert errors from each backend into the same HTTP semantics used by
        # the existing remote MCP flow, after cleanup has been attempted.
        if isinstance(exc, HTTPException):
            raise
        if isinstance(exc, MCPServerNotFoundError):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if isinstance(exc, MCPRegistryTimeoutError):
            raise HTTPException(status_code=504, detail=str(exc)) from exc
        if isinstance(exc, MCPRegistryUnavailableError):
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if isinstance(exc, MCPRegistryError):
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if isinstance(exc, MCPPackageNotDeployableError):
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if isinstance(exc, MCPNomadError):
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if isinstance(exc, requests.HTTPError):
            status_code = exc.response.status_code if exc.response is not None else 502
            detail = exc.response.text if exc.response is not None else str(exc)
            raise HTTPException(status_code=status_code, detail=detail) from exc
        if isinstance(exc, (requests.RequestException, ValueError, KeyError)):
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        raise

    response_registration = _redact_mcp_registration(registration)

    return {
        "name": registry_server["name"],
        "version": registry_server["version"],
        "deployment_type": deployment_type,
        "endpoint": endpoint,
        "registration": response_registration,
        "deployment": deployment,
    }


@router.delete("/{server_id}", status_code=204)
def delete_mcp(
    server_id: str,
    authorization=Depends(security),
    litellm: LiteLLMClient = Depends(get_litellm_client),
    nomad: MCPNomadClient = Depends(get_mcp_nomad_client),
):
    """Delete an MCP server after verifying ownership in LiteLLM metadata."""
    auth_info = auth.get_user_info(token=authorization.credentials)
    auth.check_authorization(auth_info)

    try:
        server = litellm.get_mcp_server(server_id)
        mcp_info = server.get("mcp_info") or {}
        owner = mcp_info.get("owner")

        # The admin key used internally could delete any server. Enforce ownership
        # in PAPI before making that LiteLLM request.
        if owner != auth_info["id"]:
            raise HTTPException(
                status_code=403,
                detail="You are not the owner of that MCP server.",
            )

        # Stop a self-deployed server before removing its LiteLLM registration, so
        # a partial failure cannot leave a reachable Nomad service without PAPI's
        # ownership record. A retry is safe when the job is already absent.
        if mcp_info.get("deployment_type") == "self_deployed":
            job_id = mcp_info.get("nomad_job_id")
            namespace = mcp_info.get("nomad_namespace")
            if not job_id or not namespace:
                raise HTTPException(
                    status_code=502,
                    detail="The self-deployed MCP has incomplete Nomad metadata.",
                )
            nomad.delete_mcp_deployment(
                job_id=job_id,
                namespace=namespace,
                owner=auth_info["id"],
                ignore_not_found=True,
            )

        litellm.remove_asset_from_user_access_group(
            owner=auth_info["id"],
            asset_type="mcp",
            asset_id=server_id,
        )
        litellm.delete_mcp_server(server_id)

    except HTTPException:
        raise
    except MCPNomadError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else 502
        detail = exc.response.text if exc.response is not None else str(exc)
        raise HTTPException(status_code=status_code, detail=detail) from exc
    except (requests.RequestException, ValueError, KeyError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
