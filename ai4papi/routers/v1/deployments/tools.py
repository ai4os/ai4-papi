from copy import deepcopy
import datetime
import os
import json
import re
import secrets
import shlex
import types
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPBearer

from ai4papi import auth, quotas, schemas, utils
from ai4papi import energy as energy_accounting
from ai4papi.wattnet import green_director
import ai4papi.conf as papiconf
import ai4papi.nomad_utils as nomad_utils
from ai4papi.routers.v1.catalog.tools import Tools as Tools_catalog
from ai4papi.routers.v1 import secrets as ai4secrets
from ai4papi.routers.v1 import deployments as ai4_deployments
from ai4papi.routers.v1.llm import keys as litellm
from ai4papi.routers.v1.stats import deployments as ai4_stats


router = APIRouter(
    prefix="/tools",
    tags=["Deployments (tools)"],
    responses={404: {"description": "Not found"}},
)
security = HTTPBearer()


@router.get("")
def get_deployments(
    vos: schemas.VoList = None,
    full_info: bool = False,
    energy: bool = True,
    authorization=Depends(security),
):
    """
    Returns a list of all deployments belonging to a user.

    Parameters:
    * **vo**: Virtual Organizations from where you want to retrieve your deployments.
      If no vo is provided, it will retrieve the deployments of all VOs.
    * **full_info**: retrieve the full information of each deployment.
      Disabled by default, as it will increase latency too much if there are many
      deployments.
    * **energy**: attach energy/footprint stats to each deployment (`energy`
      key). Enabled by default. `full_info=false` -> accumulated `EnergyStats`;
      `full_info=true` -> extended `EnergyTimeSeries`.
    """
    # Retrieve authenticated user info
    auth_info = auth.get_user_info(token=authorization.credentials)

    # If no VOs, then retrieve jobs from all user VOs
    if vos is None:
        user_vos = set(papiconf.MAIN_CONF["auth"]["VO"])
    else:
        # Always remove VOs that do not belong to the project
        user_vos = set(vos).intersection(set(papiconf.MAIN_CONF["auth"]["VO"]))
    if not user_vos:
        raise HTTPException(
            status_code=401,
            detail=f"Your VOs do not match available VOs: {papiconf.MAIN_CONF['auth']['VO']}.",
        )

    user_jobs = []
    for vo in user_vos:
        namespace = papiconf.MAIN_CONF["nomad"]["namespaces"][vo]

        # Retrieve all jobs in namespace
        jobs = nomad_utils.get_deployments(
            namespace=namespace,
            owner=auth_info["id"],
            prefix="tool",
        )

        # Retrieve info for jobs in namespace
        vo_jobs = []
        for j in jobs:
            try:
                job_info = get_deployment(
                    vo=vo,
                    deployment_uuid=j["ID"],
                    full_info=full_info,
                    energy=False,
                    authorization=types.SimpleNamespace(
                        credentials=authorization.credentials  # token
                    ),
                )
            except HTTPException:  # not a tool
                continue

            vo_jobs.append(job_info)

        # `full_info=False` (default): one cheap batch. `full_info=True`: the
        # extended time series per deployment (heavier).
        if energy:
            energy_accounting.add_to_jobs(
                vo_jobs, namespace, auth_info["id"], full_info
            )

        user_jobs.extend(vo_jobs)

    # Sort deployments by submission time in descending order
    sorted_jobs = sorted(user_jobs, key=lambda x: x["submit_time"], reverse=True)

    return sorted_jobs


@router.get("/{deployment_uuid}")
def get_deployment(
    vo: str,
    deployment_uuid: str,
    full_info: bool = True,
    energy: bool = True,
    authorization=Depends(security),
):
    """
    Retrieve the info of a specific deployment.
    Format outputs to a Nomad-independent format to be used by the Dashboard

    Parameters:
    * **vo**: Virtual Organization from where you want to retrieve your deployment
    * **deployment_uuid**: uuid of deployment to gather info about
    * **full_info**: retrieve the full information of that deployment (may increase
      latency)
    * **energy**: attach energy/footprint stats (`energy` key). Enabled by
      default. `full_info=true` (default here) -> extended `EnergyTimeSeries`;
      `full_info=false` -> accumulated `EnergyStats`.

    Returns a dict with info
    """
    # Retrieve authenticated user info
    auth_info = auth.get_user_info(token=authorization.credentials)
    auth.check_authorization(auth_info, vo)

    # Retrieve the associated namespace to that VO
    namespace = papiconf.MAIN_CONF["nomad"]["namespaces"][vo]

    job = nomad_utils.get_deployment(
        deployment_uuid=deployment_uuid,
        namespace=namespace,
        owner=auth_info["id"],
        full_info=full_info,
    )

    # Check the deployment is indeed a tool
    if not job["name"].startswith("tool"):
        raise HTTPException(
            status_code=400,
            detail="This deployment is not a tool.",
        )

    # Add an additional field with the tool type
    # We map name from Nomad job to tool ID
    match = re.search(r"tool-(.*?)-[a-f0-9-]{36}", job["name"])
    nomad_name = match.group(1) if match else ""
    tool_id = papiconf.tools_nomad2id.get(nomad_name, "")
    job["tool_name"] = tool_id

    # Additional checks
    if tool_id == "ai4os-cvat":
        # Remove useless endpoints (they all point to same url)
        ignore = ["server", "grafana"]
        job["endpoints"] = {
            k: v for k, v in job["endpoints"].items() if k not in ignore
        }
        if job["active_endpoints"]:
            job["active_endpoints"] = [
                k for k in job["active_endpoints"] if k not in ignore
            ]

    if tool_id in ["ai4os-ai4life-loader", "ai4os-scilifelab"]:
        job["main_endpoint"] = "ui"  # instead of deepaas

    if tool_id == "ai4os-nvflare":
        # Remove useless endpoints (they are not meant to be opened by the user directly)
        ignore = ["server-admin", "server-fl"]
        job["endpoints"] = {
            k: v for k, v in job["endpoints"].items() if k not in ignore
        }
        if job["active_endpoints"]:
            job["active_endpoints"] = [
                k for k in job["active_endpoints"] if k not in ignore
            ]

    if energy:
        energy_accounting.add_to_job(job, namespace, full_info)

    return job


@router.post("")
def create_deployment(
    vo: str,
    tool_name: str,
    conf: dict | None = None,
    authorization=Depends(security),
):
    """
    Submit a deployment to Nomad.

    Parameters:
    * **vo**: Virtual Organization where you want to create your deployment
    * **conf**: configuration dict of the deployment to be submitted.
    For example:
    ```
    {
        "general":{
            "docker_image": "deephdc/deep-oc-image-classification-tf",
            "service": "deepaas"
        },
        "hardware": {
            "cpu_num": 4
        }
    }
    ```
    If only a partial configuration is submitted, the remaining will be filled with
    [default args](https://github.com/AI4EOSC/ai4-papi/blob/master/etc/userconf.yaml)

    Returns a dict with status
    """
    # Retrieve authenticated user info
    auth_info = auth.get_user_info(token=authorization.credentials)
    auth.check_authorization(auth_info, vo)
    auth_arg = types.SimpleNamespace(credentials=authorization.credentials)

    # Check tool_ID
    if tool_name not in Tools_catalog.get_items().keys():
        raise HTTPException(
            status_code=400,
            detail="This ID does not correspond to an available tool.",
        )

    # Check if your are allowed to deploy the tool
    restrictions = {"ai4os-llm": ["vo.imagine-ai.eu"]}
    if vo in restrictions.get(tool_name, []):
        raise HTTPException(
            status_code=403,
            detail="Your VO doesn't allow to deploy this tool.",
        )

    nomad_template = deepcopy(papiconf.TOOLS[tool_name]["nomad"])
    user_conf = deepcopy(papiconf.TOOLS[tool_name]["user"]["values"])
    # TODO: given that some parts of the configuration are dynamically generated
    # (eg. model_id in ai4life/vllm) we should read "user_conf" from the catalog
    # We have to apply conversion to only keep the values
    # Same goes for modules

    # Update values conf in case we received a submitted conf
    if conf is not None:
        user_conf = utils.update_values_conf(
            submitted=conf,
            reference=user_conf,
        )

    # Utils validate conf
    user_conf = utils.validate_conf(user_conf)

    # Check if the provided configuration is within the job quotas
    # We only do this for tools that have a "hardware" section in the conf
    if "hardware" in user_conf.keys():
        quotas.check_jobwise(
            conf=user_conf,
            vo=vo,
            item_name=tool_name,
        )

    # Check if requested hardware is within the user total quota (summing modules and
    # tools)
    tools_deps = get_deployments(vos=[vo], energy=False, authorization=auth_arg)
    modules_deps = ai4_deployments.modules.get_deployments(
        vos=[vo], energy=False, authorization=auth_arg
    )
    quotas.check_userwise(
        conf=user_conf,
        deployments=modules_deps + tools_deps,
    )

    # Generate UUID from (MAC address+timestamp) so it's unique
    job_uuid = str(uuid.uuid1())

    # Jobs from tutorial users should have low priority (ie. can be displaced if needed)
    if vo == "tutorials":
        priority = 25
    else:
        priority = 50

    base_domain = papiconf.MAIN_CONF["lb"]["domain"][vo]

    if tool_name == "ai4os-dev-env":
        # Retrieve LiteLLM API keys
        llm_key_name = "ai4os-dev_env"
        llm_key_path = f"/services/litellm/{llm_key_name}"
        litellm_keys = litellm.get_api_keys(authorization=auth_arg)
        in_litellm = any([k["id"] == llm_key_name for k in litellm_keys])

        # Retrieve MLflow credentials
        user_secrets = ai4secrets.get_secrets(
            vo=vo, subpath="/services", authorization=auth_arg
        )
        mlflow_credentials = user_secrets.get("/services/mlflow/credentials", {})
        saved_litellm_credentials = user_secrets.get(llm_key_path, {})

        # Make sure Vault key is in sync with LiteLLM key
        if in_litellm and saved_litellm_credentials:
            # Exists both in LiteLLM and Vault
            openai_api_key = saved_litellm_credentials["api_key"]
        else:
            # Exists in Vault but not in LiteLLM
            if saved_litellm_credentials:
                _ = ai4secrets.delete_secret(
                    vo=vo, secret_path=llm_key_path, authorization=auth_arg
                )
            # Exists in LiteLLM but not in Vault
            elif in_litellm:
                _ = litellm.delete_api_key(
                    key_name=llm_key_name, authorization=auth_arg
                )
            # Create new fresh API key and save in Vault
            openai_api_key = litellm.create_api_key(
                key_name=llm_key_name, authorization=auth_arg
            )
            litellm_keys = litellm.get_api_keys(authorization=auth_arg)
            key_info = next(
                (item for item in litellm_keys if item.get("id") == llm_key_name), None
            )
            _ = ai4secrets.create_secret(
                vo=vo,
                secret_path=llm_key_path,
                secret_data={
                    "api_key": openai_api_key,
                    "created_at": key_info["created_at"],
                },
                authorization=auth_arg,
            )

        # Check IDE password length
        if len(user_conf["general"]["jupyter_password"]) < 9:
            raise HTTPException(
                status_code=400,
                detail="Your IDE needs a password of at least 9 characters.",
            )

        # Nextcloud chunked uploads require you to use the /dav/files/USER endpoint instead
        # of /webdav.
        if user_conf["storage"]["rclone_vendor"] == "nextcloud":
            user_conf["storage"]["rclone_url"] = (
                f"{user_conf['storage']['rclone_url']}/remote.php/dav/files/{user_conf['storage']['rclone_user']}"
            )

        # Replace the Nomad job template
        nomad_conf_str = nomad_utils.render_job(
            nomad_template,
            {
                "JOB_UUID": job_uuid,
                "NAMESPACE": papiconf.MAIN_CONF["nomad"]["namespaces"][vo],
                "PRIORITY": priority,
                "OWNER": auth_info["id"],
                "OWNER_NAME": auth_info["name"],
                "OWNER_EMAIL": auth_info["email"],
                "TITLE": user_conf["general"]["title"][:45],
                "DESCRIPTION": user_conf["general"]["desc"][:1000],
                "BASE_DOMAIN": base_domain,
                "HOSTNAME": job_uuid,
                "DOCKER_IMAGE": user_conf["general"]["docker_image"],
                "DOCKER_TAG": user_conf["general"]["docker_tag"],
                "SERVICE": user_conf["general"]["service"],
                "CPU_NUM": user_conf["hardware"]["cpu_num"],
                "RAM": user_conf["hardware"]["ram"],
                "DISK": user_conf["hardware"]["disk"],
                "SHARED_MEMORY": user_conf["hardware"]["ram"] * 10**6 * 0.5,
                # Limit at 50% of RAM memory, in bytes
                "GPU_NUM": user_conf["hardware"]["gpu_num"],
                "GPU_MODELNAME": user_conf["hardware"]["gpu_type"],
                "JUPYTER_PASSWORD": user_conf["general"]["jupyter_password"],
                "RCLONE_CONFIG_RSHARE_URL": user_conf["storage"]["rclone_url"],
                "RCLONE_CONFIG_RSHARE_VENDOR": user_conf["storage"]["rclone_vendor"],
                "RCLONE_CONFIG_RSHARE_USER": user_conf["storage"]["rclone_user"],
                "RCLONE_CONFIG_RSHARE_PASS": user_conf["storage"]["rclone_password"],
                "RCLONE_CONFIG": user_conf["storage"]["rclone_conf"],
                "MLFLOW_USERNAME": mlflow_credentials.get("username", ""),
                "MLFLOW_PASSWORD": mlflow_credentials.get("password", ""),
                "MLFLOW_URI": papiconf.MAIN_CONF["mlflow"][vo],
                "AI4EOSC_LLM_KEY": openai_api_key,
                "MAILING_TOKEN": os.getenv("MAILING_TOKEN", default=""),
                "PROJECT_NAME": papiconf.MAIN_CONF["nomad"]["namespaces"][vo].upper(),
                "TODAY": str(datetime.date.today()),
            },
        )

        # Convert template to Nomad conf
        nomad_conf = nomad_utils.load_job_conf(nomad_conf_str)

        tasks = nomad_conf["TaskGroups"][0]["Tasks"]
        usertask = [t for t in tasks if t["Name"] == "main"][0]

        # Modify the GPU section
        if user_conf["hardware"]["gpu_num"] <= 0:
            # Delete GPU section in CPU deployments
            usertask["Env"]["NVIDIA_VISIBLE_DEVICES"] = "none"
            usertask["Resources"]["Devices"] = None
        elif not user_conf["hardware"]["gpu_type"]:
            # If gpu_type not provided, remove constraint to GPU model
            usertask["Resources"]["Devices"][0]["Constraints"] = None

        # If storage credentials not provided, remove all storage-related tasks
        rclone = {
            k: v for k, v in user_conf["storage"].items() if k.startswith("rclone")
        }
        if not all(rclone.values()):
            exclude_tasks = ["storage_mount", "storage_cleanup", "dataset_download"]
        else:
            # Obscure rclone password on behalf of user
            usertask["Env"]["RCLONE_CONFIG_RSHARE_PASS"] = utils.rclone_obscure(
                user_conf["storage"]["rclone_password"]
            )

            # If datasets provided, replicate 'dataset_download' task as many times as needed
            if user_conf["storage"]["datasets"]:
                download_task = [t for t in tasks if t["Name"] == "dataset_download"][0]
                for i, dataset in enumerate(user_conf["storage"]["datasets"]):
                    t = deepcopy(download_task)
                    t["Env"]["DOI"] = dataset["doi"]
                    t["Env"]["FORCE_PULL"] = dataset["doi"]
                    t["Name"] = f"dataset_download_{i}"
                    tasks.append(t)
            # Always exclude initial 'dataset_download' task, as it is used as template
            exclude_tasks = ["dataset_download"]

        tasks[:] = [t for t in tasks if t["Name"] not in exclude_tasks]

    # Deploy the server and all simulated clients on one site.
    elif tool_name == "arena-simulation-fedllm":
        storage = user_conf["storage"]
        if not all(v for k, v in storage.items() if k.startswith("rclone")):
            raise HTTPException(400, "You must fill all RCLONE-related variables.")
        if len(storage["datasets"]) != 1:
            raise HTTPException(
                400, "Provide one dataset to download for the simulation."
            )

        if not user_conf["fed_llm_simulation"]["data_file_name"]:
            raise HTTPException(400, "Provide the training CSV path in Nextcloud.")

        # Check IDE password length
        if len(user_conf["general"]["jupyter_password"]) < 9:
            raise HTTPException(
                status_code=400,
                detail="Your IDE needs a password of at least 9 characters.",
            )

        hardware = user_conf["hardware"]
        dataset = storage["datasets"][0]
        nomad_conf_str = nomad_utils.render_job(
            nomad_template,
            {
                "JOB_UUID": job_uuid,
                "NAMESPACE": papiconf.MAIN_CONF["nomad"]["namespaces"][vo],
                "PRIORITY": priority,
                "OWNER": auth_info["id"],
                "OWNER_NAME": auth_info["name"],
                "OWNER_EMAIL": auth_info["email"],
                "TITLE": user_conf["general"]["title"][:45],
                "DESCRIPTION": user_conf["general"]["desc"][:1000],
                "BASE_DOMAIN": base_domain,
                "DOCKER_IMAGE": user_conf["general"]["docker_image"],
                "CPU_NUM": hardware["cpu_num"],
                "RAM": hardware["ram"],
                "DISK": hardware["disk"],
                "SHARED_MEMORY": int(hardware["ram"] * 10**6 * 0.5),
                "GPU_NUM": hardware["gpu_num"],
                "GPU_MODELNAME": user_conf["hardware"]["gpu_type"],
                "JUPYTER_PASSWORD": user_conf["general"]["jupyter_password"],
                "RCLONE_CONFIG_RSHARE_URL": user_conf["storage"]["rclone_url"],
                "RCLONE_CONFIG_RSHARE_VENDOR": user_conf["storage"]["rclone_vendor"],
                "RCLONE_CONFIG_RSHARE_USER": user_conf["storage"]["rclone_user"],
                "RCLONE_CONFIG_RSHARE_PASS": user_conf["storage"]["rclone_password"],
                "RCLONE_CONFIG": user_conf["storage"]["rclone_conf"],
                "DATASET_DOI": dataset["doi"],
                "DATASET_FORCE_PULL": str(dataset["force_pull"]).lower(),
            },
        )
        nomad_conf = nomad_utils.load_job_conf(nomad_conf_str)
        tasks = {t["Name"]: t for t in nomad_conf["TaskGroups"][0]["Tasks"]}
        usertask = tasks["main"]

        # Add specific FedLLM envars
        usertask["Env"] |= {
            key.upper(): str(value)
            for key, value in user_conf["fed_llm_simulation"].items()
        }

        # Modify the GPU section
        if hardware["gpu_num"] <= 0:
            # Delete GPU section in CPU deployments
            usertask["Env"]["NVIDIA_VISIBLE_DEVICES"] = "none"
            usertask["Resources"]["Devices"] = None
        elif not user_conf["hardware"]["gpu_type"]:
            # If gpu_type not provided, remove constraint to GPU model
            usertask["Resources"]["Devices"][0]["Constraints"] = None

    elif tool_name == "arena-fl-server-llm":
        # Check IDE password length
        if len(user_conf["general"]["jupyter_password"]) < 9:
            raise HTTPException(
                status_code=400,
                detail="Your IDE needs a password of at least 9 characters.",
            )

        # Replace the Nomad job template
        nomad_conf_str = nomad_utils.render_job(
            nomad_template,
            {
                "JOB_UUID": job_uuid,
                "NAMESPACE": papiconf.MAIN_CONF["nomad"]["namespaces"][vo],
                "PRIORITY": priority,
                "OWNER": auth_info["id"],
                "OWNER_NAME": auth_info["name"],
                "OWNER_EMAIL": auth_info["email"],
                "TITLE": user_conf["general"]["title"][:45],
                "DESCRIPTION": user_conf["general"]["desc"][:1000],
                "CODE_CARBON": user_conf["general"]["co2"],
                "BASE_DOMAIN": base_domain,
                "HOSTNAME": job_uuid,
                "DOCKER_IMAGE": user_conf["general"]["docker_image"],
                "CPU_NUM": user_conf["hardware"]["cpu_num"],
                "RAM": user_conf["hardware"]["ram"],
                "DISK": user_conf["hardware"]["disk"],
                "SHARED_MEMORY": user_conf["hardware"]["ram"] * 10**6 * 0.5,
                "JUPYTER_PASSWORD": user_conf["general"]["jupyter_password"],
                "NUM_ROUNDS": user_conf["fed_llm_server"]["num_rounds"],
                "MODEL_NAME": user_conf["fed_llm_server"]["model_name"],
                "MODEL_QUANTIZATION": user_conf["fed_llm_server"]["model_quantization"],
                "NUM_EPOCHS": user_conf["fed_llm_server"]["num_epochs"],
                "FRACTION_TRAIN": user_conf["fed_llm_server"]["fraction_train"],
                "FRACTION_EVALUATE": user_conf["fed_llm_server"]["fraction_evaluate"],
            },
        )

        nomad_conf = nomad_utils.load_job_conf(nomad_conf_str)
        usertask = nomad_conf["TaskGroups"][0]["Tasks"][0]

        service = user_conf["general"]["service"]
        if service == "fedserver":
            usertask["Config"]["command"] = (
                "/srv/arena-fl-server-llm/start_superlink.sh"
            )
        elif service in ["jupyter", "vscode"]:
            usertask["Config"]["command"] = "deep-start"
            usertask["Config"]["args"] = [f"--{service}"]

    # Deploy a Federated server
    elif tool_name == "ai4os-federated-server":
        # Create a default secret for the Federated Server
        _ = ai4secrets.create_secret(
            vo=vo,
            secret_path=f"deployments/{job_uuid}/federated/default",
            secret_data={"token": secrets.token_hex()},
            authorization=auth_arg,
        )

        # Create a Vault token so that the deployment can access the Federated secret
        vault_token = ai4secrets.create_vault_token(
            jwt=authorization.credentials,
            ttl="365d",  # 1 year expiration date
        )

        # Replace the Nomad job template
        nomad_conf_str = nomad_utils.render_job(
            nomad_template,
            {
                "JOB_UUID": job_uuid,
                "NAMESPACE": papiconf.MAIN_CONF["nomad"]["namespaces"][vo],
                "PRIORITY": priority,
                "OWNER": auth_info["id"],
                "OWNER_NAME": auth_info["name"],
                "OWNER_EMAIL": auth_info["email"],
                "TITLE": user_conf["general"]["title"][:45],
                "DESCRIPTION": user_conf["general"]["desc"][:1000],
                "CODE_CARBON": user_conf["general"]["co2"],
                "BASE_DOMAIN": base_domain,
                "HOSTNAME": job_uuid,
                "DOCKER_IMAGE": user_conf["general"]["docker_image"],
                "DOCKER_TAG": user_conf["general"]["docker_tag"],
                "CPU_NUM": user_conf["hardware"]["cpu_num"],
                "RAM": user_conf["hardware"]["ram"],
                "DISK": user_conf["hardware"]["disk"],
                "SHARED_MEMORY": user_conf["hardware"]["ram"] * 10**6 * 0.5,
                # Limit at 50% of RAM memory, in bytes
                "JUPYTER_PASSWORD": user_conf["general"]["jupyter_password"],
                "VAULT_TOKEN": vault_token,
                "FEDERATED_ROUNDS": user_conf["flower"]["rounds"],
                "FEDERATED_METRIC": user_conf["flower"]["metric"],
                "FEDERATED_MIN_FIT_CLIENTS": user_conf["flower"]["min_fit_clients"],
                "FEDERATED_MIN_AVAILABLE_CLIENTS": user_conf["flower"][
                    "min_available_clients"
                ],
                "FEDERATED_STRATEGY": user_conf["flower"]["strategy"],
                "MU_FEDPROX": user_conf["flower"]["mu"],
                "FEDAVGM_SERVER_FL": user_conf["flower"]["fl"],
                "FEDAVGM_SERVER_MOMENTUM": user_conf["flower"]["momentum"],
                "DP": user_conf["flower"]["dp"],
                "METRIC_PRIVACY": user_conf["flower"]["mp"],
                "NOISE_MULT": user_conf["flower"]["noise_mult"],
                "SAMPLED_CLIENTS": user_conf["flower"]["sampled_clients"],
                "CLIP_NORM": user_conf["flower"]["clip_norm"],
            },
        )

        # Convert template to Nomad conf
        nomad_conf = nomad_utils.load_job_conf(nomad_conf_str)

        tasks = nomad_conf["TaskGroups"][0]["Tasks"]
        usertask = [t for t in tasks if t["Name"] == "main"][0]

        # Launch `deep-start` compatible service if needed
        service = user_conf["general"]["service"]
        if service in ["deepaas", "jupyter", "vscode"]:
            usertask["Config"]["command"] = "deep-start"
            usertask["Config"]["args"] = [f"--{service}"]

    # Deploy a CVAT tool
    elif tool_name == "ai4os-cvat":
        # Enforce defining CVAT username and password
        cvat = {
            k: v
            for k, v in user_conf["general"].items()
            if k in ["cvat_username", "cvat_password"]
        }
        if not all(cvat.values()):
            raise HTTPException(
                status_code=400,
                detail="You must fill all CVAT-related variables.",
            )

        # Enforce all rclone vars are defined
        rclone = {
            k: v for k, v in user_conf["storage"].items() if k.startswith("rclone")
        }
        if not all(rclone.values()):
            raise HTTPException(
                status_code=400,
                detail="You must fill all RCLONE-related variables.",
            )

        # Nextcloud chunked uploads require you to use the /dav/files/USER endpoint instead
        # of /webdav.
        if user_conf["storage"]["rclone_vendor"] == "nextcloud":
            user_conf["storage"]["rclone_url"] = (
                f"{user_conf['storage']['rclone_url']}/remote.php/dav/files/{user_conf['storage']['rclone_user']}"
            )

        # Replace the Nomad job template
        job_title = re.sub(
            r'[<>:"/\\|?* ]',
            "_",
            user_conf["general"]["title"][:45],
        )  # make title foldername-friendly

        nomad_conf_str = nomad_utils.render_job(
            nomad_template,
            {
                "JOB_UUID": job_uuid,
                "NAMESPACE": papiconf.MAIN_CONF["nomad"]["namespaces"][vo],
                "PRIORITY": priority,
                "OWNER": auth_info["id"],
                "OWNER_NAME": auth_info["name"],
                "OWNER_EMAIL": auth_info["email"],
                "TITLE": user_conf["general"]["title"][:45],
                "DESCRIPTION": user_conf["general"]["desc"][:1000],
                "BASE_DOMAIN": base_domain,
                "HOSTNAME": job_uuid,
                "CVAT_USERNAME": user_conf["general"]["cvat_username"],
                "CVAT_PASSWORD": user_conf["general"]["cvat_password"],
                "RESTORE_FROM": user_conf["storage"]["cvat_backup"],
                "BACKUP_NAME": f"{job_title}",
                "RCLONE_CONFIG_RSHARE_URL": user_conf["storage"]["rclone_url"],
                "RCLONE_CONFIG_RSHARE_VENDOR": user_conf["storage"]["rclone_vendor"],
                "RCLONE_CONFIG_RSHARE_USER": user_conf["storage"]["rclone_user"],
                "RCLONE_CONFIG_RSHARE_PASS": user_conf["storage"]["rclone_password"],
                "RCLONE_CONFIG": user_conf["storage"]["rclone_conf"],
            },
        )

        # Convert template to Nomad conf
        nomad_conf = nomad_utils.load_job_conf(nomad_conf_str)

    # Deploy an NVFlare Federated server and Dashboard
    elif tool_name == "ai4os-nvflare":
        # Enforce having NVFLARE credentials
        if not (user_conf["nvflare"]["username"] and user_conf["nvflare"]["password"]):
            raise HTTPException(
                status_code=400,
                detail="You must provide credentials for NVFLARE.",
            )

        # Replace the Nomad job template
        nomad_conf_str = nomad_utils.render_job(
            nomad_template,
            {
                "JOB_UUID": job_uuid,
                "NAMESPACE": papiconf.MAIN_CONF["nomad"]["namespaces"][vo],
                "PRIORITY": priority,
                "OWNER": auth_info["id"],
                "OWNER_NAME": auth_info["name"],
                "OWNER_EMAIL": auth_info["email"],
                "TITLE": user_conf["general"]["title"][:45],
                "DESCRIPTION": user_conf["general"]["desc"][:1000],
                "BASE_DOMAIN": base_domain,
                "HOSTNAME": job_uuid,
                "CPU_NUM": user_conf["hardware"]["cpu_num"],
                "RAM": user_conf["hardware"]["ram"],
                "DISK": user_conf["hardware"]["disk"],
                "SHARED_MEMORY": user_conf["hardware"]["ram"] * 10**6 * 0.5,
                "NVFL_VERSION": "2.8.1",
                "NVFL_USERNAME": user_conf["nvflare"]["username"],
                "NVFL_PASSWORD": user_conf["nvflare"]["password"],
                # NVFlare requires the org name to match ^[A-Za-z0-9_]+$,
                # so replace any disallowed character (e.g. dots in
                # "vo.ai4eosc.eu") with an underscore
                "NVFL_ORGANIZATION": re.sub(r"\W", "_", vo),
                "NVFL_SERVER1": nomad_utils.Raw(
                    "%s-server.${meta.domain}-%s" % (job_uuid, base_domain)
                ),
                "NVFL_SHORTNAME": job_uuid[:16],
                "NVFL_APP_LOCATION": user_conf["nvflare"]["app_location"],
                "NVFL_STARTING_DATE": user_conf["nvflare"]["starting_date"],
                "NVFL_END_DATE": user_conf["nvflare"]["end_date"],
                "NVFL_PUBLIC_PROJECT": user_conf["nvflare"]["public_project"],
            },
        )

        # Convert template to Nomad conf
        nomad_conf = nomad_utils.load_job_conf(nomad_conf_str)

    # Deploy a OpenWebUI+vllm tool
    elif tool_name == "ai4os-llm":
        vllm_args = []

        if user_conf["llm"]["type"] == "open-webui":
            # Check if user has provided OpenAPI key/url
            if not (
                user_conf["llm"]["openai_api_key"]
                and user_conf["llm"]["openai_api_url"]
            ):
                raise HTTPException(
                    status_code=400,
                    detail="You need to define an OpenAI key and url to deploy Open WebUI as standalone.",
                )
            api_token = user_conf["llm"]["openai_api_key"]
            api_endpoint = user_conf["llm"]["openai_api_url"]

        if user_conf["llm"]["type"] in ["openwebui", "both"]:
            # Check if user has provided a username
            if not user_conf["llm"]["ui_username"]:
                raise HTTPException(
                    status_code=400,
                    detail="A username is required to deploy this tool.",
                )
            # Check if user has provided a password
            if not user_conf["llm"]["ui_password"]:
                raise HTTPException(
                    status_code=400,
                    detail="A password is required to deploy this tool.",
                )

        if user_conf["llm"]["type"] in ["vllm", "both"]:
            # Create a OpenAPI key secret for the vLLM deployment
            api_token = secrets.token_hex()
            _ = ai4secrets.create_secret(
                vo=vo,
                secret_path=f"deployments/{job_uuid}/llm/vllm",
                secret_data={"token": api_token},
                authorization=auth_arg,
            )
            # Server-built value with Nomad runtime interpolation: inserted verbatim
            api_endpoint = nomad_utils.Raw(
                f"https://vllm-{job_uuid}" + ".${meta.domain}" + f"-{base_domain}/v1"
            )

            # Show error message if user does not have T4 GPU available in their VO
            models = nomad_utils.get_gpu_models(vo)
            if "Tesla T4" not in models:
                raise HTTPException(
                    status_code=405,
                    detail="The deployment of this tool currently requires NVIDIA T4 GPUs,"
                    "which are not currently not available in your Virtual Organization."
                    f"Available GPU models: {models}.",
                )

            # Configure VLLM args
            model_id = user_conf["llm"]["vllm_model_id"]
            vllm_args += papiconf.VLLM["models"][model_id]["args"]
            vllm_args += [model_id]

            # Check if HF token is needed
            if (
                papiconf.VLLM["models"][model_id]["needs_HF_token"]
                and not user_conf["llm"]["HF_token"]
            ):
                raise HTTPException(
                    status_code=400,
                    detail="This model requires a valid Huggingface token for deployment.",
                )

        # Replace the Nomad job template
        nomad_conf_str = nomad_utils.render_job(
            nomad_template,
            {
                "JOB_UUID": job_uuid,
                "NAMESPACE": papiconf.MAIN_CONF["nomad"]["namespaces"][vo],
                "PRIORITY": priority,
                "OWNER": auth_info["id"],
                "OWNER_NAME": auth_info["name"],
                "OWNER_EMAIL": auth_info["email"],
                "TITLE": user_conf["general"]["title"][:45],
                "DESCRIPTION": user_conf["general"]["desc"][:1000],
                "BASE_DOMAIN": base_domain,
                "HOSTNAME": job_uuid,
                "VLLM_ARGS": nomad_utils.Raw(json.dumps(vllm_args)),
                "API_TOKEN": api_token,
                "API_ENDPOINT": api_endpoint,
                "HUGGINGFACE_TOKEN": user_conf["llm"]["HF_token"],
                "OPEN_WEBUI_USERNAME": user_conf["llm"]["ui_username"],
                "OPEN_WEBUI_PASSWORD": user_conf["llm"]["ui_password"],
            },
        )

        # Convert template to Nomad conf
        nomad_conf = nomad_utils.load_job_conf(nomad_conf_str)

        # Define what to exclude
        if user_conf["llm"]["type"] == "vllm":
            exclude_tasks = ["open-webui", "create-admin"]
            exclude_services = ["ui"]
        elif user_conf["llm"]["type"] == "open-webui":
            exclude_tasks = ["vllm", "check_vllm_startup"]
            exclude_services = ["vllm"]
        else:
            exclude_tasks, exclude_services = [], []

        tasks = nomad_conf["TaskGroups"][0]["Tasks"]
        tasks[:] = [t for t in tasks if t["Name"] not in exclude_tasks]

        services = nomad_conf["TaskGroups"][0]["Services"]
        services[:] = [s for s in services if s["PortLabel"] not in exclude_services]

        if user_conf["llm"]["type"] == "vllm":
            # If vLLM is launched standalone, then we have to make it a main task
            # Otherwise the job would SIGTERM once the vLLM health check is completed
            task = [t for t in tasks if t["Name"] == "vllm"][0]
            task["Lifecycle"]["Sidecar"] = False

        # Rename first task as main task
        t = tasks[0]
        t["Name"] = "main"

    # Deploy AI4Life tool
    elif tool_name == "ai4os-ai4life-loader":
        # Replace the Nomad job template
        nomad_conf_str = nomad_utils.render_job(
            nomad_template,
            {
                "JOB_UUID": job_uuid,
                "NAMESPACE": papiconf.MAIN_CONF["nomad"]["namespaces"][vo],
                "PRIORITY": priority,
                "OWNER": auth_info["id"],
                "OWNER_NAME": auth_info["name"],
                "OWNER_EMAIL": auth_info["email"],
                "TITLE": user_conf["general"]["title"][:45],
                "DESCRIPTION": user_conf["general"]["desc"][:1000],
                "BASE_DOMAIN": base_domain,
                "HOSTNAME": job_uuid,
                "DOCKER_IMAGE": user_conf["general"]["docker_image"],
                "DOCKER_TAG": user_conf["general"]["docker_tag"],
                "AI4LIFE_MODEL": user_conf["general"]["model_id"],
                "CPU_NUM": user_conf["hardware"]["cpu_num"],
                "RAM": user_conf["hardware"]["ram"],
                "DISK": user_conf["hardware"]["disk"],
                "SHARED_MEMORY": user_conf["hardware"]["ram"] * 10**6 * 0.5,
                # Limit at 50% of RAM memory, in bytes
                "GPU_NUM": user_conf["hardware"]["gpu_num"],
                "GPU_MODELNAME": user_conf["hardware"]["gpu_type"],
            },
        )

        # Convert template to Nomad conf
        nomad_conf = nomad_utils.load_job_conf(nomad_conf_str)

        tasks = nomad_conf["TaskGroups"][0]["Tasks"]
        usertask = [t for t in tasks if t["Name"] == "main"][0]

        # Modify the GPU section
        if user_conf["hardware"]["gpu_num"] <= 0:
            # Delete GPU section in CPU deployments
            usertask["Resources"]["Devices"] = None
        elif not user_conf["hardware"]["gpu_type"]:
            # If gpu_type not provided, remove constraint to GPU model
            if not user_conf["hardware"]["gpu_type"]:
                usertask["Resources"]["Devices"][0]["Constraints"] = None

    # Deploy SciLifeLab app
    elif tool_name == "ai4os-scilifelab":
        # Check user-provided Docker image and port
        if not user_conf["general"]["docker_image"]:
            raise HTTPException(
                status_code=400,
                detail="You must provide a Docker image to deploy.",
            )
        docker_port = user_conf["general"]["docker_port"]
        if (
            not isinstance(docker_port, int)
            or isinstance(docker_port, bool)
            or not (1 <= docker_port <= 65535)
        ):
            raise HTTPException(
                status_code=400,
                detail="The Docker port must be an integer between 1 and 65535.",
            )

        # Replace the Nomad job template
        nomad_conf_str = nomad_template.safe_substitute(
            {
                "JOB_UUID": job_uuid,
                "NAMESPACE": papiconf.MAIN_CONF["nomad"]["namespaces"][vo],
                "PRIORITY": priority,
                "OWNER": auth_info["id"],
                "OWNER_NAME": auth_info["name"],
                "OWNER_EMAIL": auth_info["email"],
                "TITLE": user_conf["general"]["title"][:45],
                "DESCRIPTION": user_conf["general"]["desc"][:1000],
                "BASE_DOMAIN": base_domain,
                "HOSTNAME": job_uuid,
                "DOCKER_IMAGE": user_conf["general"]["docker_image"],
                "DOCKER_TAG": user_conf["general"]["docker_tag"],
                "DOCKER_PORT": docker_port,
                "CPU_NUM": user_conf["hardware"]["cpu_num"],
                "RAM": user_conf["hardware"]["ram"],
                "DISK": user_conf["hardware"]["disk"],
                "SHARED_MEMORY": user_conf["hardware"]["ram"] * 10**6 * 0.5,
                # Limit at 50% of RAM memory, in bytes
                "GPU_NUM": user_conf["hardware"]["gpu_num"],
                "GPU_MODELNAME": user_conf["hardware"]["gpu_type"],
            }
        )

        # Convert template to Nomad conf
        nomad_conf = nomad_utils.load_job_conf(nomad_conf_str)

        tasks = nomad_conf["TaskGroups"][0]["Tasks"]
        usertask = [t for t in tasks if t["Name"] == "main"][0]

        # Override the image launch command, if the user provided one
        # (otherwise the command preconfigured in the Docker image is used)
        docker_command = user_conf["general"]["docker_command"].strip()
        if docker_command:
            try:
                cmd = shlex.split(docker_command)
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail="The Docker command could not be parsed.",
                )
            usertask["Config"]["command"] = cmd[0]
            usertask["Config"]["args"] = cmd[1:]

        # Modify the GPU section
        if user_conf["hardware"]["gpu_num"] <= 0:
            # Delete GPU section in CPU deployments
            usertask["Resources"]["Devices"] = None
        elif not user_conf["hardware"]["gpu_type"]:
            # If gpu_type not provided, remove constraint to GPU model
            usertask["Resources"]["Devices"][0]["Constraints"] = None

    # Sometimes the user wants the deployment to land in a particular datacenter to comply
    # with ISO or privacy requirements (i.e. data must not leave the datacenter)
    if user_conf["general"]["datacenter"]:
        constraints = nomad_conf.get("Constraints") or []
        constraints.append(
            {
                "LTarget": "${node.datacenter}",
                "Operand": "=",
                "RTarget": user_conf["general"]["datacenter"],
            }
        )
        nomad_conf["Constraints"] = constraints

    # Add affinity for greener nodes
    nomad_conf = green_director.add_green_affinities(
        nomad_conf=nomad_conf,
        stats=ai4_stats.get_cluster_stats(vo, energy=False),
        workload_type="cpu"
        if user_conf.get("hardware", {}).get("gpu_num", 0) == 0
        else "gpu",
    )

    # Submit job
    r = nomad_utils.create_deployment(nomad_conf)

    return r


@router.delete("/{deployment_uuid}")
def delete_deployment(
    vo: str,
    deployment_uuid: str,
    authorization=Depends(security),
):
    """
    Delete a deployment. Users can only delete their own deployments.

    Parameters:
    * **vo**: Virtual Organization where your deployment is located
    * **deployment_uuid**: uuid of deployment to delete

    Returns a dict with status
    """
    # Retrieve authenticated user info
    auth_info = auth.get_user_info(token=authorization.credentials)
    auth.check_authorization(auth_info, vo)
    auth_arg = types.SimpleNamespace(credentials=authorization.credentials)

    # Delete deployment
    r = nomad_utils.delete_deployment(
        deployment_uuid=deployment_uuid,
        namespace=papiconf.MAIN_CONF["nomad"]["namespaces"][vo],
        owner=auth_info["id"],
    )

    # Remove Vault secrets belonging to that deployment
    user_secrets = ai4secrets.get_secrets(
        vo=vo, subpath=f"/deployments/{deployment_uuid}", authorization=auth_arg
    )
    for path in user_secrets.keys():
        _ = ai4secrets.delete_secret(vo=vo, secret_path=path, authorization=auth_arg)

    return r
