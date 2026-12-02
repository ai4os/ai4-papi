import time
from types import SimpleNamespace

from fastapi import HTTPException

from ai4papi.routers.v1 import datasets
from conf import token


auth = SimpleNamespace(credentials=token)
vo = "vo.ai4eosc.eu"

# Retrieve the config needed to download a dataset
config = datasets.get_config(vo=vo)
assert isinstance(config, dict)
assert {"general", "storage", "dataset"} <= set(config.keys())
assert "doi" in config["dataset"]
assert "rclone_url" in config["storage"]

# Fill the config with the storage provider and dataset id
conf = {
    "storage": {
        "rclone_conf": config["storage"]["rclone_conf"]["value"],
        "rclone_url": "https://share.cloud.ai4eosc.eu",
        "rclone_vendor": "nextcloud",
        "rclone_user": "mock_user",
        "rclone_password": "mock_password",
    },
    "dataset": {"doi": "10.5281/zenodo.18241879", "force_pull": False},
}

# Invalid DOI is rejected
try:
    datasets.create_dataset_download(
        vo=vo,
        conf={**conf, "dataset": {"doi": "not-a-doi", "force_pull": False}},
        authorization=auth,
    )
    raise AssertionError("Invalid DOI should have been rejected")
except HTTPException as e:
    assert e.status_code == 400

# Missing storage credentials are rejected
try:
    datasets.create_dataset_download(
        vo=vo,
        conf={"dataset": conf["dataset"]},
        authorization=auth,
    )
    raise AssertionError("Missing storage should have been rejected")
except HTTPException as e:
    assert e.status_code == 400

# Launch the download
rcreate = datasets.create_dataset_download(vo=vo, conf=conf, authorization=auth)
assert isinstance(rcreate, dict)
assert rcreate["status"] == "success", rcreate
assert "job_ID" in rcreate.keys()

time.sleep(0.2)  # Nomad takes some time to allocate deployment

# List downloads: the new one must be there
rdls = datasets.get_dataset_downloads(vos=[vo], authorization=auth)
assert isinstance(rdls, list)
job = next((d for d in rdls if d["job_ID"] == rcreate["job_ID"]), None)
assert job is not None
assert job["vo"] == vo
assert job["status"] != "complete"

# Delete the download
rdel = datasets.delete_dataset_download(
    vo=vo,
    deployment_uuid=rcreate["job_ID"],
    authorization=auth,
)
assert rdel["status"] == "success"

time.sleep(1)  # Nomad takes some time to stop the job

# The download is not listed anymore
rdls = datasets.get_dataset_downloads(vos=[vo], authorization=auth)
assert not any(d["job_ID"] == rcreate["job_ID"] for d in rdls)

# List datasets already downloaded in the storage
rdown = datasets.list_downloaded_datasets(
    vo=vo,
    storage_name="share.cloud.ai4eosc.eu",
    authorization=auth,
)
assert isinstance(rdown, list)
assert all("Path" in d and d["IsDir"] for d in rdown)

print("🟢 Datasets tests passed!")
