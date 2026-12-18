"""
Client for the LiteLLM management API.

It avoids direct HTTP calls to LiteLLM, and provides a convenient interface for creating
and managing LiteLLM assets (MCPs, LLMs, agents).
"""

import re
from typing import Any, Literal
import secrets

import requests


def build_litellm_mcp_server_name(registry_name: str) -> str:
    """Build a globally unique LiteLLM/MCP-compatible server name."""

    readable_name = registry_name.rsplit("/", 1)[-1]
    # LiteLLM's MCP manager rejects hyphens even though they are common in
    # Registry and npm names. Normalize every separator to an underscore before
    # sending server_name to LiteLLM.
    readable_name = re.sub(r"[^A-Za-z0-9_]", "_", readable_name).strip("_")
    readable_name = readable_name[:40] or "server"
    _uuid = secrets.token_hex(8)

    return f"papi_{readable_name}_{_uuid}"


def build_user_access_group_name(owner: str) -> str:
    """
    Build the stable name of a user's single private access group.
    It is used to grant access to their own MCPs/LLMs/agents.
    """
    return f"user_{owner}"


class LiteLLMClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        timeout: float = 90,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
        )

    # ----------------------------------------------
    # API keys
    # ----------------------------------------------
    def list_user_key_ids(self, user_id: str) -> list[str]:
        """Return the stored LiteLLM identifiers of all keys owned by a user."""

        response = self.session.get(
            f"{self.base_url}/key/list",
            params={"user_id": user_id, "return_full_object": "true"},
            timeout=self.timeout,
        )
        response.raise_for_status()
        return [
            key["token"] for key in response.json().get("keys", []) if key.get("token")
        ]

    # ----------------------------------------------
    # User-specific info
    # ----------------------------------------------

    def list_user_accessible_assets(
        self,
        user_id: str,
    ) -> list[dict[str, Any]]:
        """
        Retrieve the assets (llms, mcps, agents) the user has access to.
        Access is granted either via:
        * teams (e.g. public access group attached to ap-b team)
        * keys (e.g. user private access group attached to user's keys)
        """
        # The admin key PAPI uses sees every asset, so collect the user's key- and
        # team-level entitlements before filtering that complete list.

        # Get the user's team memberships and their object permissions.
        user_response = self.session.get(
            f"{self.base_url}/user/info",
            params={"user_id": user_id},
            timeout=self.timeout,
        )
        # A user can own an asset before creating a LiteLLM key. In that case there
        # is no LiteLLM user row yet, so treat 404 as "no team memberships" and
        # continue: owned and public assets can still be listed without creating data.
        if user_response.status_code == 404:
            user = {"teams": []}
        else:
            user_response.raise_for_status()
            user = user_response.json()

        # Get the user's keys. For a user not present in LiteLLM this is normally
        # empty, but querying it keeps the same permission flow for every user.
        keys_response = self.session.get(
            f"{self.base_url}/key/list",
            params={"user_id": user_id, "return_full_object": "true"},
            timeout=self.timeout,
        )
        keys_response.raise_for_status()
        keys = keys_response.json().get("keys", [])

        # Case 1: a key can belong to a team even if the user information does not
        # include that membership. Collect the team attached to every user key.
        team_ids = {key.get("team_id") for key in keys if key.get("team_id")}

        # Case 2: the user may belong to a team such as "researchers" even when
        # none of their current keys uses that team. Include explicit memberships.
        team_ids.update(
            team.get("team_id") for team in user.get("teams", []) if team.get("team_id")
        )

        # Keys and teams can both carry permission data, so keep them in one list
        # and process all possible visibility sources below.
        permission_records = list(keys)
        for team_id in team_ids:
            # Fetching each team lets us discover grants inherited through team
            # membership, for example access to the Access group "research".
            team_response = self.session.get(
                f"{self.base_url}/team/info",
                params={"team_id": team_id},
                timeout=self.timeout,
            )
            team_response.raise_for_status()
            permission_records.append(team_response.json())

        # LiteLLM permissions can grant access to an asset:
        # 1. directly
        # 2. via an asset groups (e.g. LLM group "demo models")
        # 3. via an access group (e.g. "user-..." access group, "public" access group)
        allowed_assets = {"models": set(), "mcp_servers": set(), "agents": set()}
        allowed_asset_groups: set[str] = {
            "models": set(),
            "mcp_servers": set(),
            "agents": set(),
        }
        access_group_ids: set[str] = set()
        for record in permission_records:
            # Unified access-group case: when PAPI creates a private MCP it adds
            # the new group's ID directly to each existing key of its owner. The
            # group, rather than the shared team, names the permitted MCP server.
            access_group_ids.update(record.get("access_group_ids") or [])

            object_permission = record.get("object_permission") or {}
            # Externally managed records may contain null or another invalid
            # representation. Ignore them instead of treating them as permissions.
            if not isinstance(object_permission, dict):
                continue

            # Direct-grant case: a key or team explicitly names an MCP server ID,
            # for example mcp_servers=["server-1"].
            allowed_assets["models"].update(object_permission.get("models") or [])
            allowed_assets["mcp_servers"].update(
                object_permission.get("mcp_servers") or []
            )
            allowed_assets["agents"].update(object_permission.get("mcp_servers") or [])

            # Group-grant case: a key or team grants a group such as "research";
            # every MCP server assigned to that group becomes a candidate.
            # (!): For some reason, object permissions does not have a "models_access_group"
            allowed_asset_groups["mcp_servers"].update(
                object_permission.get("mcp_access_groups") or []
            )
            allowed_asset_groups["agents"].update(
                object_permission.get("agent_access_groups") or []
            )

        for access_group_id in access_group_ids:
            try:
                access_group = self.get_access_group(access_group_id)
            except requests.HTTPError as exc:
                # A stale group reference must not prevent listing all other MCPs.
                if exc.response is not None and exc.response.status_code == 404:
                    continue
                raise
            allowed_assets["models"].update(
                access_group.get("access_model_names") or []
            )
            allowed_assets["mcp_servers"].update(
                access_group.get("access_mcp_server_ids") or []
            )
            allowed_assets["agents"].update(access_group.get("access_agent_ids") or [])

        return allowed_assets, allowed_asset_groups

    def list_public_accessible_mcp_servers(self) -> list[dict[str, Any]]:
        """Return MCP servers publicly available without an owner."""
        return [
            mcp
            for mcp in self.list_mcp_servers()
            if "owner" not in mcp.get("mcp_info", {})
        ]

    def list_user_accessible_mcp_servers(
        self,
        user_id: str,
    ) -> list[dict[str, Any]]:
        """Return MCP servers available to a user through all supported grants."""
        allowed_assets, allowed_asset_groups = self.list_user_accessible_assets(user_id)
        servers = self.list_mcp_servers()
        accessible_servers = []
        for server in servers:
            mcp_info = server.get("mcp_info") or {}
            owner = mcp_info.get("owner") if isinstance(mcp_info, dict) else None
            server_groups = set(server.get("mcp_access_groups") or [])

            # Visibility case 1 — owned MCP: the user registered this server through
            # PAPI, so mcp_info["owner"] contains their Keycloak subject ID.
            is_owned = owner == user_id

            # Visibility case 2 — public MCP: LiteLLM explicitly makes the server
            # available to every key with allow_all_keys=true.
            is_public = server.get("allow_all_keys") is True

            # Visibility case 3 — direct permission: at least one user key or team
            # explicitly contains this server_id in object_permission.mcp_servers.
            has_direct_access = server.get("server_id") in allowed_assets["mcp_servers"]

            # Visibility case 4 — group permission: the user belongs, through a key
            # or team, to a group also assigned to this MCP. For example, both sides
            # contain "research", so their set intersection is not empty.
            # This groups are not managed by PAPI, but MCPs on that group are still visible to the user.
            has_group_access = bool(server_groups & allowed_asset_groups["mcp_servers"])

            # A server is listed when at least one independent visibility case holds.
            if is_owned or is_public or has_direct_access or has_group_access:
                accessible_servers.append(server)

        return accessible_servers

    # ----------------------------------------------
    # MCP servers
    # ----------------------------------------------
    def create_remote_mcp_server(
        self,
        *,
        registry_server: dict[str, Any],
        owner: str,
        endpoint: dict[str, str],
    ) -> dict[str, Any]:
        """
        Add a new remote MCP server (deployed externally, not in Nomad).

        Args:
            registry_server (dict[str, Any]): The registry server information.
            owner (str): The owner of the MCP server.
            endpoint (dict[str, str]): The endpoint information.

        Returns:
            dict[str, Any]: The created MCP server information.
        """
        server_name = build_litellm_mcp_server_name(registry_server["name"])
        registry_metadata = registry_server.get("registry_metadata") or {}
        registry_status = registry_metadata.get("status")
        payload = {
            "server_name": server_name,
            "description": registry_server.get("description"),
            "transport": endpoint["transport"],
            "url": endpoint["url"],
            # This MCP is private: only explicitly granted keys can use it.
            "allow_all_keys": False,
            "mcp_info": {
                # owner is the Keycloak subject (sub), used by PAPI for authorization.
                "owner": owner,
                "server_name": server_name,
                "title": registry_server.get("title") or registry_server["name"],
                "description": registry_server.get("description"),
                "source": "official-mcp-registry",
                "registry_name": registry_server["name"],
                "registry_version": registry_server["version"],
                "registry_status": (
                    registry_status if isinstance(registry_status, str) else None
                ),
                "deployment_type": "remote",
                "nomad_job_id": None,
            },
        }
        response = self.session.post(
            f"{self.base_url}/v1/mcp/server",
            json=payload,
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()

    def get_mcp_server(self, server_id: str) -> dict[str, Any]:
        """
        Get the details of an existing MCP server by its LiteLLM server ID.
        """
        response = self.session.get(
            f"{self.base_url}/v1/mcp/server/{server_id}",
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()

    def list_mcp_servers(self) -> list[dict[str, Any]]:
        """Return all MCP servers visible to PAPI's LiteLLM admin key."""
        response = self.session.get(
            f"{self.base_url}/v1/mcp/server",
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()

    def list_mcp_server_health(
        self,
        server_ids: list[str],
    ) -> list[dict[str, Any]]:
        """Return health status for the requested MCP server IDs."""
        response = self.session.get(
            f"{self.base_url}/v1/mcp/server/health",
            params=[("server_ids", server_id) for server_id in server_ids],
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()

    def update_mcp_server_metadata(
        self,
        server_id: str,
        mcp_info: dict[str, Any],
    ) -> dict[str, Any]:
        """Replace only the MCP metadata field of an existing server."""

        response = self.session.put(
            f"{self.base_url}/v1/mcp/server",
            json={"server_id": server_id, "mcp_info": mcp_info},
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()

    def delete_mcp_server(self, server_id: str) -> None:
        response = self.session.delete(
            f"{self.base_url}/v1/mcp/server/{server_id}",
            timeout=self.timeout,
        )
        response.raise_for_status()

    # ----------------------------------------------
    # Access groups
    # ----------------------------------------------

    def list_access_groups(self) -> list[dict[str, Any]]:
        """
        Return all unified access groups visible to PAPI's admin key.
        Each user has its own private group.
        All user MCPs are attached to that group.
        """
        response = self.session.get(
            f"{self.base_url}/v1/access_group",
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()

    def get_access_group(self, access_group_id: str) -> dict[str, Any]:
        """
        Get the details of an existing MCP access group by its ID.
        """

        response = self.session.get(
            f"{self.base_url}/v1/access_group/{access_group_id}",
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()

    def get_user_access_group(self, owner: str) -> dict[str, Any] | None:
        """Find the single PAPI-managed access group for a Keycloak user."""

        expected_name = build_user_access_group_name(owner)
        return next(
            (
                group
                for group in self.list_access_groups()
                if group.get("access_group_name") == expected_name
            ),
            None,
        )

    def create_access_group(
        self,
        *,
        name: str,
        description: str | None = None,
        key_ids: list[str] | None = None,
        team_ids: list[str] | None = None,
        mcp_server_ids: list[str] | None = None,
        model_names: list[str] | None = None,
        agent_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """
        Create a new LiteLLM access group.
        """
        payload: dict[str, Any] = {
            "access_group_name": name,
            "assigned_key_ids": sorted(set(key_ids)) if key_ids else [],
            "assigned_team_ids": sorted(set(team_ids)) if team_ids else [],
        }
        if description is not None:
            payload["description"] = description
        if mcp_server_ids is not None:
            payload["access_mcp_server_ids"] = sorted(set(mcp_server_ids))
        if model_names is not None:
            payload["access_model_names"] = sorted(set(model_names))
        if agent_ids is not None:
            payload["access_agent_ids"] = sorted(set(agent_ids))

        response = self.session.post(
            f"{self.base_url}/v1/access_group",
            json=payload,
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()

    def create_user_access_group(
        self,
        *,
        owner: str,
        key_ids: list[str] | None = None,
        description: str | None = "Private PAPI access for one Keycloak user",
        mcp_server_ids: list[str] | None = None,
        model_names: list[str] | None = None,
        agent_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """
        Create the single PAPI-managed private access group for a Keycloak user.
        """
        return self.create_access_group(
            name=build_user_access_group_name(owner),
            description=description,
            key_ids=key_ids,
            team_ids=[],
            mcp_server_ids=mcp_server_ids,
            model_names=model_names,
            agent_ids=agent_ids,
        )

    def add_asset_to_user_access_group(
        self,
        *,
        owner: str,
        asset_type: Literal["mcp", "llm", "agent"],
        asset_id: str,
        key_ids: list[str],
    ) -> dict[str, Any]:
        """
        Create or update the user's private access group with an asset (MCP, LLM, or agent).
        """
        existing = self.get_user_access_group(owner)

        match asset_type:
            case "mcp":
                if existing is not None:
                    server_ids = sorted(
                        {
                            *(existing.get("access_mcp_server_ids") or []),
                            asset_id,
                        }
                    )
                    payload = {
                        "access_mcp_server_ids": server_ids,
                        # This list is the complete set of the owner's current keys. Using
                        # replacement semantics also removes assignments to deleted keys.
                        # Keys are needed in the request as user autenticates against the access group through their key,
                        # not through their user ID.
                        "assigned_key_ids": sorted(set(key_ids)),
                        "assigned_team_ids": [],
                    }
                    response = self.session.put(
                        f"{self.base_url}/v1/access_group/{existing['access_group_id']}",
                        json=payload,
                        timeout=self.timeout,
                    )
                    response.raise_for_status()
                    return response.json()

                # If user has no existing group, create a new one with the MCP and all their keys.
                return self.create_user_access_group(
                    owner=owner,
                    key_ids=key_ids,
                    description="Private PAPI MCP access for one Keycloak user",
                    mcp_server_ids=[asset_id],
                )

            case "llm":
                # TODO: Implement logic for adding LLM assets (e.g. updating access_model_names)
                raise NotImplementedError(
                    "Adding LLM models to user access group is not yet implemented."
                )

            case "agent":
                # TODO: Implement logic for adding agent assets (e.g. updating access_agent_ids)
                raise NotImplementedError(
                    "Adding agents to user access group is not yet implemented."
                )

            case _:
                raise ValueError(f"Unknown asset type: {asset_type!r}")

    def remove_asset_from_user_access_group(
        self,
        *,
        owner: str,
        asset_type: Literal["model", "mcp", "agent"],
        asset_id: str,
    ) -> dict[str, Any] | None:
        """
        Remove an asset (MCP, LLM, or agent) from the user's access group.
        """
        access_group = self.get_user_access_group(owner)
        if access_group is None:
            # Deletion is retryable: a previous request or manual cleanup may have
            # already removed the group without deleting the asset registration.
            return None

        match asset_type:
            case "mcp":
                remaining_server_ids = sorted(
                    set(access_group.get("access_mcp_server_ids") or []) - {asset_id}
                )

                # Update users access group with the remaining server ids.
                response = self.session.put(
                    f"{self.base_url}/v1/access_group/{access_group['access_group_id']}",
                    json={"access_mcp_server_ids": remaining_server_ids},
                    timeout=self.timeout,
                )
                response.raise_for_status()
                return response.json()

            case "model":
                # TODO: Implement logic for removing LLM assets (e.g. updating access_model_names)
                raise NotImplementedError(
                    "Removing LLM models from user access group is not yet implemented."
                )

            case "agent":
                # TODO: Implement logic for removing agent assets (e.g. updating access_agent_ids)
                raise NotImplementedError(
                    "Removing agents from user access group is not yet implemented."
                )

            case _:
                raise ValueError(f"Unknown asset type: {asset_type!r}")
