"""
Miscellaneous utils
"""

import csv
from datetime import datetime
import json
import math
from pathlib import Path
import os
import re
import subprocess

from cachetools import cached, TTLCache, LRUCache
from fastapi import HTTPException
import requests

import ai4papi.conf as papiconf


# Persistent requests session for faster requests
session = requests.Session()

# Retrieve tokens for better rate limit
github_token = os.environ.get("GITHUB_TOKEN", None)


def rclone_obscure(password: str) -> str:
    """
    Obscure a password with `rclone obscure`.

    The password is passed as a separate argument (never through a shell), and `--`
    makes sure passwords starting with `-` are not interpreted as rclone flags.
    """
    if not isinstance(password, str):
        raise HTTPException(status_code=400, detail="The password must be a string.")
    result = subprocess.run(
        ["rclone", "obscure", "--", password],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    if result.returncode != 0:
        raise HTTPException(
            status_code=500,
            detail="Failed to process the storage credentials.",
        )
    return result.stdout.strip()


def _check_value_type(group: str, key: str, value, ref):
    """
    Check that a user submitted value has the same type as the reference (default)
    value of that parameter. Returns the (possibly normalized) value.
    """

    def invalid(expected):
        raise HTTPException(
            status_code=400,
            detail=f"The parameter `{group}.{key}` should be of type {expected}.",
        )

    if isinstance(ref, bool):
        if not isinstance(value, bool):
            invalid("bool")
    elif isinstance(ref, (int, float)):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            invalid("number")
        # Normalize integral floats (eg. `4.0`) for integer parameters
        if isinstance(ref, int) and isinstance(value, float) and value.is_integer():
            value = int(value)
        # Hardware resources are always integers
        if group == "hardware" and not isinstance(value, int):
            invalid("integer")
    elif isinstance(ref, str):
        if not isinstance(value, str):
            invalid("string")
    elif isinstance(ref, list):
        if not isinstance(value, list):
            invalid("list")
    elif isinstance(ref, dict):
        if not isinstance(value, dict):
            invalid("dict")
    return value


def update_values_conf(submitted, reference):
    """
    Update the reference YAML values configuration with a user submitted ones.
    We also check that the submitted conf has the appropriate keys, and that values
    have the same type as the reference (default) values.
    """
    if not isinstance(submitted, dict):
        raise HTTPException(status_code=400, detail="The conf should be a dict.")

    for k in submitted.keys():
        # Check level 1 keys
        if k not in reference.keys():
            raise HTTPException(
                status_code=400, detail=f"The key `{k}` in not a valid parameter."
            )
        if not isinstance(submitted[k], dict):
            raise HTTPException(
                status_code=400, detail=f"The key `{k}` should contain a dict."
            )

        # Check level 2 keys
        s1 = set(submitted[k].keys())
        s2 = set(reference[k].keys())
        subs = s1.difference(s2)
        if subs:
            raise HTTPException(
                status_code=400, detail=f"The keys `{subs}` are not a valid parameters."
            )

        # Check value types and update with user values
        for k2, v in submitted[k].items():
            reference[k][k2] = _check_value_type(k, k2, v, reference[k][k2])

    return reference


def validate_conf(conf):
    """
    Validate user configuration
    """
    # Check that the Dockerhub image belongs either to "deephdc" or "ai4oshub"
    # or that it points to our Harbor instance (eg. CVAT)
    image = conf.get("general", {}).get("docker_image")
    if (
        image
        and image.split("/")[0] not in papiconf.MAIN_CONF["docker"]["valid_origins"]
    ):
        raise HTTPException(
            status_code=400,
            detail=f"The docker image does not belong to a valid Docker origin: {image}",
        )

    # Check datasets_info list
    datasets = conf.get("storage", {}).get("datasets")
    if datasets:
        for d in datasets:
            if not (
                isinstance(d, dict)
                and isinstance(d.get("doi"), str)
                and "force_pull" in d
            ):
                raise HTTPException(
                    status_code=400,
                    detail='Each dataset should be a dict with "doi" and "force_pull".',
                )

            # Validate DOI and URL
            # ref: https://stackoverflow.com/a/48524047/18471590
            doi_pattern = r"^10.\d{4,9}/[-._;()/:A-Z0-9]+$"
            url_pattern = r"https?:\/\/(www\.)?[-a-zA-Z0-9@:%._\+~#=]{1,256}\.[a-zA-Z0-9()]{1,6}\b([-a-zA-Z0-9()@:%_\+.~#?&//=]*)"
            if not (
                re.match(doi_pattern, d["doi"], re.IGNORECASE)
                or re.match(url_pattern, d["doi"], re.IGNORECASE)
            ):
                raise HTTPException(status_code=400, detail="Invalid DOI or URL.")

            # Check force pull parameter
            if not isinstance(d["force_pull"], bool):
                raise HTTPException(
                    status_code=400, detail="Force pull should be bool."
                )

    return conf


@cached(cache=TTLCache(maxsize=1024, ttl=30 * 7 * 24 * 60 * 60))
def get_github_info(owner, repo):
    """
    Retrieve information from a Github repo

    We cache for a long period (1 month) because this cache will be manually expired by
    _get_metadata() each time the metadata needs to be recomputed.
    """
    # Avoid running this function if were are doing local development, because
    # repeatedly calling the Github API will otherwise get you blocked. Return mock data
    if papiconf.IS_DEV:
        print("[info] Skipping Github API info fetching (development).")
        return {
            "created": "1970-01-01",
            "updated": "1970-01-01",
            "license": "MIT",
        }

    # Retrieve information from Github API
    url = f"https://api.github.com/repos/{owner}/{repo}"
    headers = {"Authorization": f"token {github_token}"} if github_token else {}
    r = session.get(url, headers=headers)

    # Parse the information
    out = {}
    if r.ok:
        repo_data = r.json()
        out["created"] = (
            datetime.strptime(
                repo_data["created_at"],
                "%Y-%m-%dT%H:%M:%SZ",
            )
            .date()
            .strftime("%Y-%m-%d")
        )  # keep only the date
        out["updated"] = (
            datetime.strptime(
                repo_data["updated_at"],
                "%Y-%m-%dT%H:%M:%SZ",
            )
            .date()
            .strftime("%Y-%m-%d")
        )
        out["license"] = (repo_data["license"] or {}).get("spdx_id", "")
    else:
        msg = "API rate limit exceeded" if r.status_code == 403 else ""
        print(f"  [Error] Failed to parse Github repo info: {msg}")

    return out


@cached(cache=LRUCache(maxsize=20))
def retrieve_from_snapshots(
    deployment_uuid: str,
):
    """
    Retrieve the deployment info from Nomad periodic snapshots.

    This implementation is ugly as hell (iterate through all JSONs). Hopefully
    after refactoring the "ai4-accounting" repo we will implement something cleaner
    (eg. database).

    Anyway, not a big concern because this function is not meant to be called very
    frequently and latency from reading JSONs is very small.
    """
    main_dir = os.environ.get("ACCOUNTING_PTH", None)
    if not main_dir:
        raise HTTPException(
            status_code=500,
            detail="Accounting repo with snapshots not available.",
        )
    snapshot_dir = Path(main_dir) / "snapshots"

    # Iterate over snapshots, from recent to old
    for snapshot_pth in sorted(snapshot_dir.glob("**/*.json"), reverse=True):
        # Load the snapshot
        with open(snapshot_pth, "r") as f:
            snapshot = json.load(f)

        # Iterate over deployments until we find the correct one
        for namespace, jobs in snapshot.items():
            for job in jobs:
                if (job["job_ID"] == deployment_uuid) and (job["status"] == "running"):
                    job["namespace"] = namespace
                    job["alloc_end"] = (
                        f"{snapshot_pth.stem}0000Z"  # the end date is approximate (true value lies between this snapshot date and next one)
                    )
                    return job

    # If no deployment found, show error
    raise HTTPException(
        status_code=404, detail="Could not find the deployment in the database."
    )


@cached(cache=TTLCache(maxsize=1024, ttl=7 * 24 * 60 * 60))
def ai4life_catalog():
    """
    Load the AI4Life catalog, after filtering the models that AI4EOSC can support.
    """
    url = "https://raw.githubusercontent.com/ai4os/ai4os-ai4life-loader/refs/heads/main/models/filtered_models.json"
    response = session.get(url)
    return response.json()


@cached(cache=TTLCache(maxsize=1024, ttl=10000 * 60 * 60))
def gpu_specs():
    # Check if datacenter info file is available
    pth = papiconf.main_path.parent / "var" / "gpu_models.csv"
    if not pth.is_file():
        return {}

    # Load datacenter info
    models: dict[str, dict[str, str | int | float]] = {}
    with open(pth, "r") as f:
        reader = csv.DictReader(f, delimiter=",")
        if not reader.fieldnames:
            raise ValueError("CSV is missing fieldnames")
        dc_keys = list(reader.fieldnames)
        dc_keys.remove("name")
        for row in reader:
            for k, v in row.items():
                if k == "name":
                    name = v
                    models[name] = dict.fromkeys(dc_keys, 0)
                else:
                    models[name][k] = float(v)

    return models


@cached(cache=TTLCache(maxsize=1024, ttl=10000 * 60 * 60))
def cpu_specs():
    """
    The key os the cpu_models dict is not only the modelname but the tuple
    (modelname, datacenter) because due to virtualization, the Hypervisor can assign
    the same modelname to different processor in different datacenters.
    """

    # Check if datacenter info file is available
    pth = papiconf.main_path.parent / "var" / "cpu_models.csv"
    if not pth.is_file():
        return {}

    # Add some defaults in case a datacenter has not provided values
    defaults = {"norm_factor": 30, "tdp_per_core": 10}

    # Load datacenter info
    models: dict[str, dict[str, str | int | float]] = {}
    with open(pth, "r") as f:
        reader = csv.DictReader(f, delimiter=",")
        if not reader.fieldnames:
            raise ValueError("CSV is missing fieldnames")
        dc_keys = list(reader.fieldnames)
        dc_keys.remove("name")
        dc_keys.remove("cloud")
        dc_keys.remove("notes")
        for row in reader:
            for k, v in row.items():
                if k == "name":
                    name = v
                elif k == "cloud":
                    name = (name, v)
                    models[name] = dict.fromkeys(dc_keys, 0)
                elif k == "notes":
                    continue
                else:
                    if not v:
                        print(f"CPU model {name} is missing specifications: {k}.")
                        v = defaults.get(k, "")
                    models[name][k] = float(v)

    return models
