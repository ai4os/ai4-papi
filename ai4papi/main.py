"""
Create an app with FastAPI
"""

from contextlib import asynccontextmanager
import fastapi
import uvicorn
import logging

from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi_utils.tasks import repeat_every

from ai4papi import energy as energy_accounting
from ai4papi.conf import MAIN_CONF, paths, papi_branch, papi_commit
from ai4papi.routers import v1
from ai4papi.routers.v1.llm.mcp_self import (
    refresh_registry_catalog,
    registry_catalog,
)
from ai4papi.routers.v1.stats.deployments import get_cluster_stats_bg


description = (
    "<img"
    " src='https://ai4eosc.eu/wp-content/uploads/sites/10/2023/01/horizontal-bg-dark.png'"
    " width=200 alt='' />"
    "<br><br>"
    "This is the Platform API for interacting with the AI4EOSC services. "
    "It aims at providing a stable UI, effectively decoupling the services offered by "
    "the project from the underlying tools we use to provide them (ie. Nomad)."
    "<br><br>"
    "You can also access the functionalities of the API through our dashboards: <br>"
    "- [AIEOSC Dashboard](https://dashboard.cloud.ai4eosc.eu/) <br>"
    "- [iMagine Dashboard](https://dashboard.cloud.imagine-ai.eu/)"
    "<br><br>"
    "For more information, please visit: <br>"
    "- [AI4EOSC Homepage](https://ai4eosc.eu) <br>"
    "- [API Github repository](https://github.com/AI4EOSC/ai4-papi)"
    "<br><br>"
    "**Acknowledgements** <br>"
    "This work is co-funded by [AI4EOSC](https://ai4eosc.eu/) project that has "
    "received funding from the European Union's Horizon Europe 2022 research and "
    "innovation programme under agreement No 101058593"
    "<br><br>"
    "PAPI version:"
    f"[`ai4-papi/{papi_branch}@{papi_commit[:5]}`]"
    f"(https://github.com/ai4os/ai4-papi/tree/{papi_commit})"
)


@asynccontextmanager
async def lifespan(app: fastapi.FastAPI):
    # on startup
    await get_cluster_stats_thread()
    await energy_accounting_thread()
    await refresh_mcp_registry_catalog_thread()
    yield
    # on shutdown
    # (nothing to do)


app = fastapi.FastAPI(
    title="AI4EOSC Platform API",
    description=description,
    lifespan=lifespan,
    version=f"{papi_branch}@{papi_commit[:5]}",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=MAIN_CONF["auth"]["CORS_origins"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(v1.router, prefix="/v1")


@app.get(
    "/",
    summary="Get AI4EOSC Platform API Information",
    tags=["API"],
)
def root(
    request: fastapi.Request,
):
    root = str(request.url_for("root"))
    versions = [v1.get_version(request)]

    links = []
    if app.docs_url is not None:
        links.append(
            {
                "rel": "help",
                "type": "text/html",
                "href": f"{root}" + app.docs_url.strip("/"),
            }
        )
    if app.redoc_url is not None:
        links.append(
            {
                "rel": "help",
                "type": "text/html",
                "href": f"{root}" + app.redoc_url.strip("/"),
            }
        )
    if app.openapi_url is not None:
        links.append(
            {
                "rel": "describedby",
                "type": "application/json",
                "href": f"{root}" + app.openapi_url.strip("/"),
            }
        )

    response = {
        "versions": versions,
        "links": links,
    }
    return response


@app.get(
    "/favicon.ico",
    include_in_schema=False,
)
async def favicon():
    return FileResponse(paths["media"] / "cropped-favicon-32x32.png")


def run(
    host: str = "0.0.0.0",
    port: int = 8080,
    ssl_keyfile: str | None = None,
    ssl_certfile: str | None = None,
):
    uvicorn.run(
        app,
        host=host,
        port=port,
        ssl_keyfile=ssl_keyfile,
        ssl_certfile=ssl_certfile,
    )


# Compute cluster stats in background task
@repeat_every(seconds=30)
def get_cluster_stats_thread():
    """
    Recompute cluster stats
    Do *not* run as async to avoid blocking the main event.
    ref: https://stackoverflow.com/questions/67599119/fastapi-asynchronous-background-tasks-blocks-other-requests
    """
    try:
        get_cluster_stats_bg.cache_clear()
        get_cluster_stats_bg()
    except Exception:
        logging.exception("Error in background task get_cluster_stats_bg")


# Accumulate per-deployment energy / footprint stats in background task.
# No-op unless the `energy` feature is enabled and Mimir credentials are set.
@repeat_every(seconds=MAIN_CONF.get("energy", {}).get("sweep_seconds", 900))
def energy_accounting_thread():
    """
    Incrementally integrate Mimir power into per-deployment energy/carbon/water.
    Not async, same reasoning as get_cluster_stats_thread.
    """
    try:
        energy_accounting.run_sweep()
    except Exception:
        logging.exception("Error in background task energy_accounting")


def _log_mcp_registry_refresh_error(exc: Exception) -> None:
    logging.error(
        "Error refreshing MCP Registry catalog: %s",
        exc,
        exc_info=(type(exc), exc, exc.__traceback__),
    )


# Load MCPs from Official MCP Registry
@repeat_every(seconds=5 * 60, on_exception=_log_mcp_registry_refresh_error)
def refresh_mcp_registry_catalog_thread():
    """Refresh the MCP catalog in the background."""
    if registry_catalog.needs_refresh(max_age_seconds=6 * 60 * 60):
        refresh_registry_catalog()


if __name__ == "__main__":
    run()
