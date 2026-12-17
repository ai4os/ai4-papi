from copy import deepcopy

from fastapi import APIRouter, HTTPException
from fastapi.security import HTTPBearer
import natsort

from ai4papi import quotas, utils, nomad_utils
import ai4papi.conf as papiconf
from .common import Catalog, retrieve_docker_tags, fmt_map
import ai4papi.routers.v1.stats.deployments as stats_router


security = HTTPBearer()


class ToolsCatalog(Catalog):
    def __init__(self):
        super().__init__(repo="ai4os/tools-catalog", item_type="tool")

    def get_config(
        self,
        item_name: str,
        vo: str,
    ):
        """
        Returns the default configuration (dict) for creating a deployment
        for a specific item. It is prefilled with the appropriate
        docker image and the available docker tags.
        """

        # Retrieve tool configuration
        try:
            conf = deepcopy(papiconf.TOOLS[item_name]["user"]["full"])
        except Exception:
            raise HTTPException(
                status_code=400,
                detail=f"{item_name} is not an available tool.",
            )

        # Retrieve tool metadata
        metadata = self.get_metadata(item_name)

        # Modify the resources limits for a given user or VO
        if "hardware" in conf.keys():
            conf["hardware"] = quotas.limit_resources(
                item_name=item_name,
                vo=vo,
            )

        # Add available datacenters
        cluster_stats = stats_router.get_cluster_stats(vo)
        conf["general"]["datacenter"]["options"] += list(
            cluster_stats.datacenters.keys()
        )

        # Fill with correct Docker image and tags
        if item_name in [
            "ai4os-federated-server",
            "ai4os-ai4life-loader",
            "ai4os-dev-env",
        ]:
            # Parse docker registry
            registry = metadata["links"]["docker_image"]
            repo, image = registry.split("/")[-2:]
            if repo not in papiconf.MAIN_CONF["docker"]["valid_origins"]:
                raise HTTPException(
                    status_code=400,
                    detail=f"The docker image does not belong to a valid Docker origin: {registry}",
                )
            conf["general"]["docker_image"]["value"] = f"{repo}/{image}"

            # Retrieve Docker tags
            tags = retrieve_docker_tags(image=image, repo=repo)
            conf["general"]["docker_tag"]["options"] = tags
            conf["general"]["docker_tag"]["value"] = tags[0]

        if item_name == "ai4os-dev-env":
            # For dev-env, order the tags in "Z-A" order instead of "newest"
            # This is done because builds are done in parallel, so "newest" is meaningless
            # (Z-A + natsort) allows to show more recent semver first
            tags = natsort.natsorted(tags)[::-1]
            conf["general"]["docker_tag"]["options"] = tags
            conf["general"]["docker_tag"]["value"] = tags[0]

        if item_name == "ai4os-ai4life-loader":
            ai4life_catalog = utils.ai4life_catalog()
            models = [m["id"] for m in ai4life_catalog.values()]
            conf["general"]["model_id"]["options"] = models
            conf["general"]["model_id"]["value"] = models[0]

        if item_name in ["ai4os-dev-env", "ai4os-ai4life-loader", "ai4os-scilifelab"]:
            # Fill with available GPU models in the cluster
            models = nomad_utils.get_gpu_models(vo)
            if models:
                conf["hardware"]["gpu_type"]["options"] += models

        if item_name == "ai4os-llm":
            models = list(papiconf.VLLM["models"].keys())
            conf["llm"]["vllm_model_id"]["options"] = models
            conf["llm"]["vllm_model_id"]["value"] = models[0]

        return conf


Tools = ToolsCatalog()

router = APIRouter(
    prefix="/tools",
    tags=["Catalog (tools)"],
    responses={404: {"description": "Not found"}},
)
router.add_api_route(
    "",
    Tools.get_filtered_list,
    methods=["GET"],
)
router.add_api_route(
    "/detail",
    Tools.get_summary,
    methods=["GET"],
)
router.add_api_route(
    "/{item_name}/metadata",
    Tools.get_metadata,
    methods=["GET"],
    responses={200: {"content": {i: {} for i in fmt_map.keys()}}},
)
router.add_api_route(
    "/{item_name}/config",
    Tools.get_config,
    methods=["GET"],
)
router.add_api_route(
    "/refresh",
    Tools.refresh_catalog,
    methods=["PUT"],
)
