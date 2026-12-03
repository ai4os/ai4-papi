"""
Misc utilities regarding AI4OS compatible storages.
"""

import json
import logging
import os
import subprocess
import types

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPBearer

from ai4papi import auth, utils
from ai4papi.routers.v1 import secrets as ai4secrets


router = APIRouter(
    prefix="/storage",
    tags=["Storage"],
    responses={404: {"description": "Not found"}},
)
security = HTTPBearer()


def sanitize_subpath(subpath: str) -> str:
    """
    Validate and normalize a user-provided storage subpath.

    The result is always relative to the storage root ("." means the root itself)
    and never contains ".." segments or control characters.
    """
    if any(ord(c) < 32 or ord(c) == 127 for c in subpath):
        raise HTTPException(status_code=400, detail="Invalid characters in subpath.")
    parts = [p for p in subpath.strip().split("/") if p not in ("", ".")]
    if ".." in parts:
        raise HTTPException(status_code=400, detail="Invalid subpath.")
    return "/".join(parts) or "."


def run_rclone(args, storage_name, vo, token):
    """
    Run an RCLONE command, setting the appropriate configuration based on the user
    secrets stored in Vault.

    `args` is the list of arguments passed to rclone (without the `rclone` binary
    itself). The command is never run through a shell and the credentials are passed
    to rclone through environment variables.
    """
    # Retrieve the rclone credentials
    user_secrets = ai4secrets.get_secrets(
        vo=vo,
        subpath="/services/storage/",
        authorization=types.SimpleNamespace(
            credentials=token,
        ),
    )
    storage = user_secrets.get(f"/services/storage/{storage_name}")
    if not storage:
        raise HTTPException(
            status_code=401,
            detail="Invalid storage name.",
        )

    # Validate the stored storage configuration
    fields = ["vendor", "server", "loginName", "appPassword"]
    if not all(isinstance(storage.get(k), str) and storage.get(k) for k in fields):
        raise HTTPException(
            status_code=400,
            detail="Invalid storage configuration.",
        )
    if not storage["server"].startswith("https://"):
        raise HTTPException(
            status_code=400,
            detail="The storage server must be an https:// URL.",
        )

    # Nextcloud chunked uploads require you to use the /dav/files/USER endpoint instead
    # of /webdav.
    server = storage["server"]
    if storage["vendor"] == "nextcloud":
        server = f"{server}/remote.php/dav/files/{storage['loginName']}"

    env = {
        **os.environ,
        "RCLONE_CONFIG_RSHARE_TYPE": "webdav",
        "RCLONE_CONFIG_RSHARE_VENDOR": storage["vendor"],
        "RCLONE_CONFIG_RSHARE_URL": server,
        "RCLONE_CONFIG_RSHARE_USER": storage["loginName"],
        "RCLONE_CONFIG_RSHARE_PASS": utils.rclone_obscure(storage["appPassword"]),
    }

    result = subprocess.run(
        ["rclone", *args],
        env=env,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )

    # Check for possible errors
    # (rclone's stderr is logged but not returned, as it can contain internal details)
    if result.returncode == 3:
        raise HTTPException(
            status_code=404,
            detail="Directory not found.",
        )
    elif result.returncode != 0:
        logging.error("rclone failed (exit %s): %s", result.returncode, result.stderr)
        raise HTTPException(
            status_code=500,
            detail="Error running the RCLONE command.",
        )

    return result


@router.get("/{storage_name}/cat")
def storage_cat(
    vo: str,
    storage_name: str,
    subpath: str = "",
    authorization=Depends(security),
):
    """
    Returns the content of TXT file at a given subpath of the specified storage.
    It is using RCLONE under-the-hood.

    It is used for retrieve the logs of batch jobs to show them in the Dashboard.

    Parameters:
    * **vo**: Virtual Organization where you want to create your deployment
    * **storage_name**: storage to parse.
    * **subpath**: subpath to query
    """
    # Retrieve authenticated user info
    auth_info = auth.get_user_info(token=authorization.credentials)
    auth.check_authorization(auth_info, vo)

    if storage_name:
        # Sanitize user path (avoid security risk)
        subpath = subpath.strip().split(" ")[0]
        subpath = os.path.normpath(subpath).strip()

        # Run RCLONE command
        result = run_clone(
            command=f"rclone cat rshare:/{subpath}",
            storage_name=storage_name,
            vo=vo,
            token=authorization.credentials,
        )

        return result.stdout


@router.get("/{storage_name}/ls")
def storage_ls(
    vo: str,
    storage_name: str,
    subpath: str = "",
    authorization=Depends(security),
):
    """
    Returns a list of files/folders inside a given subpath of the specified storage.
    It is using RCLONE under-the-hood.

    It is used for example to allow listing CVAT snapshots from storage.

    Parameters:
    * **vo**: Virtual Organization where you want to create your deployment
    * **storage_name**: storage to parse.
    * **subpath**: subpath to query
    """
    # Retrieve authenticated user info
    auth_info = auth.get_user_info(token=authorization.credentials)
    auth.check_authorization(auth_info, vo)

    if storage_name:
        subpath = sanitize_subpath(subpath)

        # Run RCLONE command
        result = run_rclone(
            args=["lsjson", "--", f"rshare:/{subpath}"],
            storage_name=storage_name,
            vo=vo,
            token=authorization.credentials,
        )

        # Parse the JSON output
        try:
            json_output = json.loads(result.stdout)
            return json_output
        except Exception:
            raise HTTPException(
                status_code=500,
                detail="Error retrieving information from storage.",
            )


@router.delete("/{storage_name}/rm")
def storage_rm(
    vo: str,
    storage_name: str,
    subpath: str,
    authorization=Depends(security),
):
    """
    Deletes the files/folders inside a given subpath of the specified storage.
    It is using RCLONE under-the-hood.

    It is used for example to allow deleting CVAT snapshots from storage.

    Parameters:
    * **vo**: Virtual Organization where you want to create your deployment
    * **storage_name**: storage to parse.
    * **subpath**: subpath of the file/folder to delete
    """
    # Retrieve authenticated user info
    auth_info = auth.get_user_info(token=authorization.credentials)
    auth.check_authorization(auth_info, vo)

    if storage_name:
        subpath = sanitize_subpath(subpath)

        # Do not allow to delete root folder to prevent accidents
        if subpath == ".":
            raise HTTPException(
                status_code=400,
                detail="You cannot delete the root folder for security reasons.",
            )

        # Run RCLONE command
        _ = run_rclone(
            args=["purge", "--", f"rshare:/{subpath}"],
            storage_name=storage_name,
            vo=vo,
            token=authorization.credentials,
        )

        return {"status": "success"}
