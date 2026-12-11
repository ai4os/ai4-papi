"""Public OAI-PMH endpoint backed by PAPI catalogs."""

import logging
import re

from fastapi import APIRouter, Request, Response
from oaipmh import error
from starlette.concurrency import run_in_threadpool

from ai4papi.oai.catalog import CatalogUnavailable
from ai4papi.oai.server import make_server

router = APIRouter()
VERBS = {
    "Identify",
    "ListMetadataFormats",
    "ListSets",
    "GetRecord",
    "ListIdentifiers",
    "ListRecords",
}
DATE = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}Z)?", re.ASCII)


def handle_parameters(server, pairs):
    """Keep HTTP validation errors in the OAI XML protocol envelope."""
    try:
        params = dict(pairs)
        if len(params) != len(pairs):
            raise error.BadArgumentError("Repeated arguments are not allowed")
        if params.get("verb") not in VERBS:
            raise error.BadVerbError("Missing or unsupported verb")
        if "from_" in params:
            raise error.BadArgumentError("Use from, not from_")
        for name in ("from", "until"):
            if name in params and not DATE.fullmatch(params[name]):
                raise error.BadArgumentError(f"Invalid {name} date")
        return server.handleRequest(params)
    except error.ErrorBase as exc:
        return server.handleException({}, (type(exc), exc, exc.__traceback__))


@router.get(
    "/oai",
    operation_id="oai_harvest_get",
    tags=["OAI-PMH"],
    summary="OAI-PMH catalog metadata harvesting",
    response_class=Response,
    responses={200: {"content": {"text/xml": {}}}},
)
@router.post(
    "/oai",
    operation_id="oai_harvest_post",
    tags=["OAI-PMH"],
    summary="OAI-PMH catalog metadata harvesting",
    response_class=Response,
    responses={200: {"content": {"text/xml": {}}}},
)
async def harvest(request: Request):
    server = make_server(str(request.url_for("harvest")))
    if request.method == "POST":
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip()
        if media_type != "application/x-www-form-urlencoded":
            return Response("Use application/x-www-form-urlencoded", status_code=415)
        form = await request.form()
        pairs = list(form.multi_items())
        if request.query_params:
            exc = error.BadArgumentError("POST arguments must be in the form body")
            xml = server.handleException({}, (type(exc), exc, None))
            return Response(xml, media_type="text/xml")
    else:
        pairs = list(request.query_params.multi_items())
    try:
        xml = await run_in_threadpool(handle_parameters, server, pairs)
    except CatalogUnavailable:
        logging.exception("OAI catalog operation failed")
        return Response(
            "Catalog metadata temporarily unavailable",
            status_code=503,
            headers={"Retry-After": "60"},
            media_type="text/plain",
        )
    return Response(xml, media_type="text/xml")
