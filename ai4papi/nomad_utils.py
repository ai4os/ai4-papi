"""
Manage deployments with Nomad.

Notes:
=====
* Terminology warning: what we call a "deployment" (as in `create_deployment`)
 is a Nomad "job" (not a Nomad "deployment"!)
"""

import math
import re
from datetime import datetime
from string import Template

import nomad
import requests
import urllib3
from cachetools import TTLCache, cached
from fastapi import HTTPException
from nomad.api import exceptions

import ai4papi.conf as papiconf

# Disable warning from python-nomad
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


Nomad = nomad.Nomad()

# Persistent requests session for faster requests
session = requests.Session()


def get_deployments(
    namespace: str,
    owner: str,
    prefix: str = "",
):
    """
    Returns a list of all deployments belonging to a user, in a given namespace.
    """
    job_filter = (
        'Status != "dead" and '
        + f'Name matches "^{prefix}" and '
        + "Meta is not empty and "
        + f'Meta.owner == "{owner}"'
    )
    jobs = Nomad.jobs.get_jobs(namespace=namespace, filter_=job_filter)
    return jobs


def get_deployment(
    deployment_uuid: str,
    namespace: str,
    owner: str,
    full_info: bool = True,
):
    """
    Retrieve the info of a specific deployment.
    Format outputs to a Nomad-independent format to be used by the Dashboard

    Parameters:
    * **vo**: Virtual Organization from where you want to retrieve your deployment
    * **deployment_uuid**: uuid of deployment to gather info about
    * **full_info**: retrieve the full information of that deployment (may increase
      latency)

    Returns a dict with info
    """
    # Check the deployment exists
    try:
        j = Nomad.job.get_job(
            id_=deployment_uuid,
            namespace=namespace,
        )
    except exceptions.URLNotFoundNomadException:
        raise HTTPException(
            status_code=400,
            detail="No deployment exists with this uuid.",
        )

    # Check job does belong to owner
    if j["Meta"] and owner != j["Meta"].get("owner", ""):
        raise HTTPException(
            status_code=400,
            detail="You are not the owner of that deployment.",
        )

    # Create job info dict
    info = {
        "job_ID": j["ID"],
        "name": j["Name"],
        "status": "",  # do not use j['Status'] as misleading
        "owner": j["Meta"]["owner"],
        "title": j["Meta"]["title"],
        "description": j["Meta"]["description"],
        "docker_image": None,
        "docker_command": None,
        "submit_time": datetime.fromtimestamp(j["SubmitTime"] // 1000000000).strftime(
            "%Y-%m-%d %H:%M:%S"
        ),  # nanoseconds to timestamp
        "resources": {},
        "endpoints": {},
        "active_endpoints": None,
        "main_endpoint": None,
        "alloc_ID": None,
        "datacenter": None,
    }

    # Retrieve tasks
    tasks = j["TaskGroups"][0]["Tasks"]
    usertask = [t for t in tasks if t["Name"] == "main"][0]

    # Retrieve Docker image
    info["docker_image"] = usertask["Config"]["image"]
    command = usertask["Config"].get("command", "")
    args = usertask["Config"].get("args", [])
    args[:] = [str(a) for a in args]
    info["docker_command"] = f"{command} {' '.join(args)}".strip()

    # Add endpoints
    info["endpoints"] = {}
    services = j["TaskGroups"][0].get("Services", []) or []
    for s in services:
        label = s["PortLabel"]

        # Iterate through tags to find `Host` tag
        url = "missing-endpoint"
        for t in s["Tags"]:
            patterns = [
                r"Host\(`(.+?)`",
                r"HostSNI\(`(.+?)`",
            ]
            for pattern in patterns:
                match = re.search(pattern, t)
                if match:
                    url = match.group(1)
                    break

            if url != "missing-endpoint":
                break

        # Old deployments had network ports with names [deepaas, ide, monitor]
        # instead of [api, ide, monitor] so we have to manually replace them
        # see: https://github.com/AI4EOSC/ai4-papi/issues/22
        if label == "deepaas":
            label = "api"

        info["endpoints"][label] = f"https://{url}"

    # Add '/ui' to deepaas endpoint
    # If in the future we support other APIs, this will have to be removed.
    if "api" in info["endpoints"].keys():
        info["endpoints"]["api"] += "/ui"

    # Add quick-access (main endpoint) + customize endpoints
    service2endpoint = {
        "deepaas": "api",
        "jupyter": "ide",
        "vscode": "ide",
        "opencode": "ide",
    }
    try:  # deep-start compatible service
        service = re.search(
            "deep-start --(.*)$",
            info["docker_command"],
        )
        if not service:
            raise ValueError(f"[{deployment_uuid}] Failed to parse Docker command.")
        service = service.group(1)

        info["main_endpoint"] = service2endpoint[service]

    except Exception:  # return first endpoint
        endpoints = list(info["endpoints"].keys())
        info["main_endpoint"] = endpoints[0] if endpoints else None

    # Add user script for batch jobs
    if full_info:
        templates = usertask.get("Templates", []) or []
        info["templates"] = {}
        for t in templates:
            info["templates"][t["DestPath"]] = t["EmbeddedTmpl"].replace("\n ", "\n")

    # Only fill resources if the job is allocated
    allocs = Nomad.job.get_allocations(
        id_=j["ID"],
        namespace=namespace,
    )
    evals = Nomad.job.get_evaluations(
        id_=j["ID"],
        namespace=namespace,
    )
    if allocs:
        # Reorder allocations based on recency
        dates = [a["CreateTime"] for a in allocs]
        allocs = [
            x
            for _, x in sorted(
                zip(dates, allocs),
                key=lambda pair: pair[0],
            )
        ][::-1]  # more recent first

        # Select the proper allocation
        statuses = [a["ClientStatus"] for a in allocs]
        if "unknown" in statuses:
            # The node has lost connection. Avoid showing temporary reallocated job,
            # to avoid confusions when the original allocation is restored back again.
            idx = statuses.index("unknown")
        elif "running" in statuses:
            # If an allocation is running, return that allocation
            # It happens that after a network cut, when the network is restored,
            # the temporary allocation created in the meantime (now with status
            # 'complete') is more recent than the original allocation that we
            # recovered (with status 'running'), so using only recency does not work.
            idx = statuses.index("running")
        else:
            # Return most recent allocation
            idx = 0

        a = Nomad.allocation.get_allocation(allocs[idx]["ID"])

        # Add ID
        info["alloc_ID"] = a["ID"]

        # Add datacenter
        info["datacenter"] = Nomad.node.get_node(a["NodeID"])["Datacenter"]

        # Replace Nomad status with a more user-friendly status
        # Final list includes: starting, down, running, complete, failed, dead, ...
        # We use the status of the "main" task because it isn more relevant the the
        # status of the overall job (a['ClientStatus'])
        status = a["TaskStates"]["main"]["State"] if a.get("TaskStates") else "queued"
        status_map = {  # nomad: papi
            "pending": "starting",
            "unknown": "down",
        }
        info["status"] = status_map.get(
            status, status
        )  # if not mapped, then return original status

        # Add error messages if needed
        if info["status"] == "failed":
            info["error_msg"] = a["TaskStates"]["main"]["Events"][0]["Message"]

            # Replace with clearer message
            if (
                info["error_msg"]
                == "Docker container exited with non-zero exit code: 1"
            ):
                info["error_msg"] = (
                    "An error seems to appear when running this Docker container. "
                    "Try to run this Docker locally with the command "
                    f"`{info['docker_command']}` to find what is the error "
                    "or contact the module owner."
                )

        elif info["status"] == "down":
            info["error_msg"] = (
                "There seems to be network issues in the cluster. Please wait until "
                "the network is restored and you should be able to fully recover "
                "your deployment."
            )

        # Add resources
        res = a["AllocatedResources"]["Tasks"]["main"]
        gpu = (
            [d for d in res["Devices"] if d["Type"] == "gpu"][0]
            if res["Devices"]
            else None
        )
        cpu_cores = res["Cpu"]["ReservedCores"]
        info["resources"] = {
            "cpu_num": len(cpu_cores) if cpu_cores else 0,
            "cpu_MHz": res["Cpu"]["CpuShares"],
            "gpu_num": len(gpu["DeviceIDs"]) if gpu else 0,
            "memory_MB": res["Memory"]["MemoryMB"],
            "disk_MB": a["AllocatedResources"]["Shared"]["DiskMB"],
        }

        # Retrieve the node the jobs landed at in order to properly fill the endpoints
        n = Nomad.node.get_node(a["NodeID"])
        for k, v in info["endpoints"].items():
            info["endpoints"][k] = v.replace("${meta.domain}", n["Meta"]["domain"])

        # Add active endpoints
        if full_info:
            info["active_endpoints"] = []
            for k, v in info["endpoints"].items():
                try:
                    # We use GET and not HEAD, because HEAD is not returning the correct status_codes (even with "allow_redirects=True")
                    # Anyway, both latencies are almost the same when using "allow_redirects=True"
                    # * IDE deployed: GET (200), HEAD (405) | latency: ~90 ms
                    # * API not deployed: GET (502), HEAD (502) | latency: ~40 ms
                    # * Non existing domain: GET (404), HEAD (404) | latency: ~40 ms
                    r = session.get(v, timeout=2)
                    if r.ok:
                        info["active_endpoints"].append(k)
                except (
                    requests.exceptions.Timeout,
                    requests.exceptions.ConnectionError,
                ):
                    continue

        # Disable access to endpoints if there is a network cut
        if info["status"] == "down" and info["active_endpoints"]:
            info["active_endpoints"] = []

        # Replace dead status with either "complete" of "failed"
        if info["status"] == "dead":
            info["status"] = a["ClientStatus"]

    elif evals:
        # If no allocs something happened, job didn't deploy. e.g.
        # - constraints filtered all resources
        # - job needs port that's currently being used
        if j["Status"] == "pending":
            info["status"] = "queued"
        else:
            info["status"] = "error"
        # We have to return `placement failures message`.
        info["error_msg"] = "FailedTGAllocs: " + f"{evals[0].get('FailedTGAllocs', '')}"

    else:
        # If no allocs and no evals, something probably went wrong
        info["status"] = "error"

    if info["status"] == "queued":
        # Fill info with _requested_ resources instead
        res = usertask["Resources"]
        gpu = (
            [d for d in res["Devices"] if d["Name"] == "gpu"][0]
            if res["Devices"]
            else None
        )
        info["resources"] = {
            "cpu_num": res["Cores"],
            "cpu_MHz": 0,  # not known before allocation
            "gpu_num": gpu["Count"] if gpu else 0,
            "memory_MB": res["MemoryMB"],
            "disk_MB": j["TaskGroups"][0]["EphemeralDisk"]["SizeMB"],
        }

    return info


class Raw(str):
    """
    Marks a *trusted*, server-built value that must be inserted verbatim into a job
    template by `render_job()` (eg. a JSON list used as an HCL list, or a string that
    intentionally contains Nomad runtime interpolation like `${meta.domain}`).

    Never wrap user-provided values with this class.
    """


# Contexts of a placeholder inside an HCL template
_CODE, _STRING, _HEREDOC, _COMMENT = "code", "string", "heredoc", "comment"
_HEREDOC_START = re.compile(r"<<-?([A-Za-z_][A-Za-z0-9_]*)[ \t]*\n")
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _hcl_contexts(text: str) -> list[str]:
    """
    Return, for each character of an HCL template, the syntactic context it lies in
    (code, quoted string, heredoc or comment).

    This is a lightweight scanner tailored to the job templates in `etc/`: it
    understands double-quoted strings (with backslash escapes), heredocs (`<<EOF` and
    `<<-EOF`) and `#`, `//` and `/* */` comments.
    """
    ctx = [_CODE] * len(text)
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            ctx[i : j + 1] = [_STRING] * (min(j + 1, n) - i)
            i = j + 1
        elif c == "#" or text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j == -1 else j
            ctx[i:j] = [_COMMENT] * (j - i)
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j == -1 else j + 2
            ctx[i:j] = [_COMMENT] * (j - i)
            i = j
        elif m := _HEREDOC_START.match(text, i):
            marker = m.group(1)
            body_start = m.end()
            end = re.compile(rf"^[ \t]*{re.escape(marker)}[ \t]*$", re.MULTILINE)
            m_end = end.search(text, body_start)
            j = n if m_end is None else m_end.start()
            ctx[body_start:j] = [_HEREDOC] * (j - body_start)
            i = j if m_end is None else m_end.end()
        else:
            i += 1
    return ctx


def _escape_template_sequences(value: str) -> str:
    """Escape HCL interpolation (`${`) and directive (`%{`) sequences."""
    return value.replace("${", "$${").replace("%{", "%%{")


def _render_value(name: str, value, context: str) -> str:
    """
    Convert a value to its HCL representation, given the context of the placeholder.
    """
    if isinstance(value, Raw):
        return str(value)

    if context == _CODE:
        # Only plain numbers can be written outside of strings
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid value for parameter {name}: expected a number.",
            )
        if not math.isfinite(value):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid value for parameter {name}: expected a finite number.",
            )
        return str(value)

    value = str(value)

    if context == _STRING:
        value = _CONTROL_CHARS.sub("", value)
        value = (
            value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\t", "\\t")
        )
        return _escape_template_sequences(value)

    # Heredocs and comments are line based: a newline would allow closing them
    if "\n" in value or "\r" in value or _CONTROL_CHARS.search(value):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid value for parameter {name}: line breaks are not allowed.",
        )
    if context == _COMMENT and "*/" in value:
        raise HTTPException(
            status_code=400, detail=f"Invalid value for parameter {name}."
        )
    return _escape_template_sequences(value)


def render_job(template: Template, values: dict) -> str:
    """
    Safe replacement for `template.safe_substitute(values)` for HCL job templates.

    Placeholders are replaced with exactly the same semantics as `safe_substitute()`
    (unknown placeholders and Nomad runtime variables like `${meta.domain}` are left
    untouched, `$$` becomes `$`), but each value is escaped according to where the
    placeholder is located, so that user values can never alter the structure of the
    job:
    * inside quoted strings: quotes, backslashes, newlines and HCL template sequences
      (`${`, `%{`) are escaped,
    * inside heredocs and comments: line breaks are rejected and HCL template
      sequences are escaped,
    * outside strings: only finite numbers are accepted.

    Values wrapped in `Raw` are inserted verbatim.
    """
    text = template.template
    contexts = _hcl_contexts(text)

    def replace(match: re.Match) -> str:
        name = match.group("named") or match.group("braced")
        if name is not None:
            if name not in values:
                return match.group()
            return _render_value(name, values[name], contexts[match.start()])
        if match.group("escaped") is not None:
            return template.delimiter
        return match.group()  # invalid placeholder: left untouched

    return template.pattern.sub(replace, text)


def load_job_conf(
    raw_str: str,
):
    """
    Transform raw hcl string to Nomad dict object
    """
    return Nomad.jobs.parse(raw_str)


def create_deployment(
    conf: dict,
):
    """
    Submit a deployment to Nomad.
    """
    # Submit job
    try:
        _ = Nomad.jobs.register_job({"Job": conf})
        return {
            "status": "success",
            "job_ID": conf["ID"],
        }
    except Exception as e:
        return {
            "status": "fail",
            "error_msg": str(e),
        }


def delete_deployment(
    deployment_uuid: str,
    namespace: str,
    owner: str,
):
    """
    Delete a deployment. Users can only delete their own deployments.

    Parameters:
    * **vo**: Virtual Organization where your deployment is located
    * **deployment_uuid**: uuid of deployment to delete

    Returns a dict with status
    """
    # Retrieve the deployment information. Under-the-hood it checks that:
    # - the job indeed exists
    # - the owner does indeed own the job
    info = get_deployment(
        deployment_uuid=deployment_uuid,
        namespace=namespace,
        owner=owner,
        full_info=False,
    )

    # If job is in stuck status, allow deleting with purge. Basically we allow purging
    # any job that is not running.
    # Most of the time, when a job is in this status, it is due to a platform error.
    # It gets stuck and cannot be deleted without purge
    if info["status"] in [
        "starting",
        "queued",
        "complete",
        "failed",
        "error",
        "down",
        "dead",
    ]:
        purge = True
    else:
        purge = False

    # Delete deployment
    Nomad.job.deregister_job(
        id_=deployment_uuid,
        namespace=namespace,
        purge=purge,
    )

    return {"status": "success"}


@cached(cache=TTLCache(maxsize=1024, ttl=1 * 60 * 60))
def get_gpu_models(vo: str | None = None):
    """
    Retrieve available GPU models in the cluster, optionally filtering nodes by VO.
    If vo is None, do not filter by VO.
    """
    gpu_models = set()
    nodes = Nomad.nodes.get_nodes(resources=True)
    for node in nodes:
        # Discard nodes that don't belong to the requested VO, if vo is specified
        meta = Nomad.node.get_node(node["ID"])["Meta"]
        if (vo is not None) and (
            papiconf.MAIN_CONF["nomad"]["namespaces"][vo]
            not in meta.get("namespace", "")
        ):
            continue

        # Discard GPU models of nodes that are not eligible
        if node["SchedulingEligibility"] != "eligible":
            continue

        # Retrieve GPU models of the node
        devices = node["NodeResources"]["Devices"]
        gpus = [d for d in devices if d["Type"] == "gpu"] if devices else []
        for gpu in gpus:
            gpu_models.add(gpu["Name"])

    return list(gpu_models)
