"""
Download datasets to the user storage, decoupled from any module/tool deployment.
"""

from copy import deepcopy
import json
import os
import shlex
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPBearer

from ai4papi import auth, nomad_utils, schemas, utils
import ai4papi.conf as papiconf
from ai4papi.routers.v1.stats import deployments as ai4_stats
from ai4papi.routers.v1.storage import run_rclone


router = APIRouter(
    prefix="/datasets",
    tags=["Datasets (download)"],
    responses={404: {"description": "Not found"}},
)
security = HTTPBearer()

# Folder (inside the user storage) where datasets are downloaded
DATASETS_FOLDER = "ai4os-storage/datasets"


@router.get("/config")
def get_config(vo: str):
    """
    Returns the default configuration (dict) needed to download a dataset: the storage
    provider (rclone) and the dataset to download (DOI/URL).

    Parameters:
    * **vo**: Virtual Organization where you want to download the dataset
    """
    conf = deepcopy(papiconf.DATASETS["user"]["full"])

    # Add available datacenters
    cluster_stats = ai4_stats.get_cluster_stats(vo)
    conf["general"]["datacenter"]["options"] += list(cluster_stats.datacenters.keys())

    return conf


@router.post("/nomad")
def create_dataset_download(
    vo: str,
    conf: dict | None = None,
    authorization=Depends(security),
):
    """
    Submit a Nomad job that downloads a dataset to your storage.

    Parameters:
    * **vo**: Virtual Organization where you want to run the download
    * **conf**: configuration dict of the download. For example:
    ```
    {
        "storage": {
            "rclone_url": "https://share.cloud.ai4eosc.eu/remote.php/dav/files/USER-ID",
            "rclone_user": "USER-ID",
            "rclone_password": "PASSWORD"
        },
        "dataset": {
            "doi": "10.5281/zenodo.1234567",
            "force_pull": false
        }
    }
    ```
    If only a partial configuration is submitted, the remaining will be filled with
    the defaults from `GET /datasets/config`.

    Returns a dict with status
    """
    # Retrieve authenticated user info
    auth_info = auth.get_user_info(token=authorization.credentials)
    auth.check_authorization(auth_info, vo)

    # Load configuration
    nomad_template = deepcopy(papiconf.DATASETS["nomad"])
    user_conf = deepcopy(papiconf.DATASETS["user"]["values"])
    if conf is not None:
        user_conf = utils.update_values_conf(
            submitted=conf,
            reference=user_conf,
        )

    # Validate dataset and storage
    utils.validate_dataset(
        doi=user_conf["dataset"]["doi"],
        force_pull=user_conf["dataset"]["force_pull"],
    )
    storage = user_conf["storage"]
    if not all(v for k, v in storage.items() if k.startswith("rclone")):
        raise HTTPException(
            status_code=400,
            detail="You must fill all RCLONE-related variables.",
        )

    # Nextcloud chunked uploads require you to use the /dav/files/USER endpoint instead
    # of /webdav.
    if storage["rclone_vendor"] == "nextcloud":
        storage["rclone_url"] = (
            f"{storage['rclone_url']}/remote.php/dav/files/{storage['rclone_user']}"
        )

    # TODO: reenable when obscuring is removed from docker-storage
    # # Obscure rclone password on behalf of user
    # obscured = subprocess.run(
    #     ["rclone", "obscure", storage["rclone_password"]],
    #     capture_output=True,
    #     text=True,
    # )
    # storage["rclone_password"] = obscured.stdout.strip()

    # Jobs from tutorial users should have low priority (ie. can be displaced if needed)
    priority = 25 if vo == "tutorials" else 50

    general = user_conf["general"]
    doi = user_conf["dataset"]["doi"]
    nomad_conf_str = nomad_template.safe_substitute(
        {
            "JOB_UUID": uuid.uuid1(),
            "NAMESPACE": papiconf.MAIN_CONF["nomad"]["namespaces"][vo],
            "DATACENTER": general["datacenter"],
            "PRIORITY": priority,
            "OWNER": auth_info["id"],
            "OWNER_NAME": auth_info["name"],
            "OWNER_EMAIL": auth_info["email"],
            "TITLE": (general["title"] or f"Dataset {doi}")[:45],
            "DESCRIPTION": (general["desc"] or doi)[:1000],
            "RCLONE_CONFIG": storage["rclone_conf"],
            "RCLONE_CONFIG_RSHARE_URL": storage["rclone_url"],
            "RCLONE_CONFIG_RSHARE_VENDOR": storage["rclone_vendor"],
            "RCLONE_CONFIG_RSHARE_USER": storage["rclone_user"],
            "RCLONE_CONFIG_RSHARE_PASS": storage["rclone_password"],
            "DATASET_DOI": doi,
            "DATASET_FORCE_PULL": str(user_conf["dataset"]["force_pull"]).lower(),
        }
    )

    # Convert template to Nomad conf
    nomad_conf = nomad_utils.load_job_conf(nomad_conf_str)

    # If the user didn't provide a datacenter, remove that constraint from the job
    if not general["datacenter"]:
        nomad_conf["Constraints"] = [
            c for c in nomad_conf["Constraints"] if c["LTarget"] != "${node.datacenter}"
        ]

    # Submit job
    return nomad_utils.create_deployment(nomad_conf)


@router.get("/nomad")
def get_dataset_downloads(
    vos: schemas.VoList = None,
    authorization=Depends(security),
):
    """
    Returns a list of all your dataset downloads that are active or failed. Successfully
    completed downloads are not listed.

    Parameters:
    * **vo**: Virtual Organizations from where you want to retrieve your downloads.
      If no vo is provided, it will retrieve the downloads of all VOs.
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

        # Retrieve all jobs in namespace (including dead ones, to show failures)
        job_filter = (
            'Name matches "^datasets" and '
            + "Meta is not empty and "
            + f'Meta.owner == "{auth_info["id"]}"'
        )
        jobs = nomad_utils.Nomad.jobs.get_jobs(
            namespace=namespace,
            filter_=job_filter,
        )

        for j in jobs:
            job_info = nomad_utils.get_deployment(
                deployment_uuid=j["ID"],
                namespace=namespace,
                owner=auth_info["id"],
                full_info=False,
            )
            if job_info["status"] == "complete":
                continue
            job_info["vo"] = vo
            user_jobs.append(job_info)

    # Sort downloads by submission time in descending order
    return sorted(user_jobs, key=lambda x: x["submit_time"], reverse=True)


@router.delete("/nomad/{deployment_uuid}")
def delete_dataset_download(
    vo: str,
    deployment_uuid: str,
    authorization=Depends(security),
):
    """
    Delete a dataset download job. Users can only delete their own jobs.

    Parameters:
    * **vo**: Virtual Organization where the download is located
    * **deployment_uuid**: uuid of the download job to delete

    Returns a dict with status
    """
    # Retrieve authenticated user info
    auth_info = auth.get_user_info(token=authorization.credentials)
    auth.check_authorization(auth_info, vo)
    namespace = papiconf.MAIN_CONF["nomad"]["namespaces"][vo]

    # Check the job is indeed a dataset download
    job = nomad_utils.get_deployment(
        deployment_uuid=deployment_uuid,
        namespace=namespace,
        owner=auth_info["id"],
        full_info=False,
    )
    if not job["name"].startswith("datasets"):
        raise HTTPException(
            status_code=400,
            detail="This deployment is not a dataset download.",
        )

    return nomad_utils.delete_deployment(
        deployment_uuid=deployment_uuid,
        namespace=namespace,
        owner=auth_info["id"],
    )


@router.get("/downloaded/{storage_name}")
def list_downloaded_datasets(
    vo: str,
    storage_name: str,
    authorization=Depends(security),
):
    """
    Returns the datasets downloaded in the specified storage: the folders inside
    `ai4os-storage/datasets`, or their first-level subfolders when they have any
    (in which case the parent folder is not listed).
    It is using RCLONE under-the-hood.

    Parameters:
    * **vo**: Virtual Organization where the storage is configured
    * **storage_name**: storage to parse
    """
    # Retrieve authenticated user info
    auth_info = auth.get_user_info(token=authorization.credentials)
    auth.check_authorization(auth_info, vo)

    try:
        result = run_rclone(
            command=(
                "rclone lsjson -R --dirs-only --max-depth 2 "
                f"rshare:/{shlex.quote(DATASETS_FOLDER)}"
            ),
            storage_name=storage_name,
            vo=vo,
            token=authorization.credentials,
        )
    except HTTPException as e:
        # No datasets folder means no datasets have been downloaded yet
        if e.status_code == 404:
            return []
        raise

    try:
        folders = json.loads(result.stdout)
    except Exception:
        raise HTTPException(
            status_code=500,
            detail=f"Error retrieving information from storage. \n\n {result.stderr}",
        )

    # Folders with subfolders are only containers, so we return just the subfolders
    parents = {f["Path"].rsplit("/", 1)[0] for f in folders if "/" in f["Path"]}
    return [f for f in folders if f["Path"] not in parents]


@router.delete("/downloaded/{storage_name}")
def delete_downloaded_dataset(
    vo: str,
    storage_name: str,
    dataset: str,
    authorization=Depends(security),
):
    """
    Deletes a downloaded dataset from the specified storage.
    It is using RCLONE under-the-hood.

    Parameters:
    * **vo**: Virtual Organization where the storage is configured
    * **storage_name**: storage where the dataset is located
    * **dataset**: path of the dataset folder, relative to `ai4os-storage/datasets`
      (as returned by `GET /datasets/downloaded/{storage_name}`)

    Returns a dict with status
    """
    # Retrieve authenticated user info
    auth_info = auth.get_user_info(token=authorization.credentials)
    auth.check_authorization(auth_info, vo)

    # Sanitize user path: it must stay strictly inside the datasets folder
    dataset = os.path.normpath(dataset.strip()).strip()
    if dataset in (".", "") or dataset.startswith(("/", "..")):
        raise HTTPException(
            status_code=400,
            detail="Invalid dataset path.",
        )

    run_rclone(
        command=f"rclone purge rshare:/{shlex.quote(f'{DATASETS_FOLDER}/{dataset}')}",
        storage_name=storage_name,
        vo=vo,
        token=authorization.credentials,
    )

    return {"status": "success"}
