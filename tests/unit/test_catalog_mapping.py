"""Keep REST registry mappings working alongside the OAI XML converter."""

import json
from unittest.mock import patch

from fastapi import HTTPException
from starlette.requests import Request
import pytest

from ai4papi.routers.v1.catalog.common import Catalog, supported_profiles


def test_registry_profiles_and_jsonld_conversion():
    assert "mldcat-ap" in supported_profiles
    catalog = Catalog("example/catalog")
    metadata = {"title": "Example"}
    request = Request(
        {"type": "http", "headers": [(b"accept", b"application/ld+json")]}
    )
    with (
        patch.object(catalog, "_get_metadata", return_value=metadata),
        patch(
            "ai4papi.routers.v1.catalog.common.profiles_base.generate_mapping",
            return_value=json.dumps({"@id": "example"}),
        ) as convert,
    ):
        assert catalog.get_metadata("example", "mldcat-ap", request) == {
            "@id": "example"
        }
    assert convert.call_args.kwargs["profile"].name == "mldcat-ap"
    assert convert.call_args.kwargs["from_metadata"] == metadata


def test_unsupported_rest_accept_type():
    catalog = Catalog("example/catalog")
    request = Request({"type": "http", "headers": [(b"accept", b"text/xml")]})
    with patch.object(catalog, "_get_metadata", return_value={"title": "Example"}):
        with pytest.raises(HTTPException) as error:
            catalog.get_metadata("example", "mldcat-ap", request)
    assert error.value.status_code == 415
