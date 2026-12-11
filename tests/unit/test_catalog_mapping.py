"""Keep real REST profile mappings working alongside the OAI XML converter."""

from copy import deepcopy
from unittest.mock import patch

from ai4_metadata.mapping import registry
from fastapi import HTTPException
from starlette.requests import Request
import pytest
import rdflib

from ai4papi.routers.v1.catalog.common import Catalog, supported_profiles


@pytest.mark.parametrize("profile", ["mldcat-ap", "fair4ml"])
@pytest.mark.parametrize("accept", ["application/ld+json", "text/turtle"])
def test_registry_profiles_and_conversion(profile, accept):
    """Use actual mappers with offline contexts; only catalog retrieval is stubbed."""
    assert profile in supported_profiles
    catalog = Catalog("example/catalog")
    metadata = {
        "title": "Example <model> & 日本語",
        "summary": "Summary",
        "description": "Description",
        "links": {"source_code": "https://example.org/code"},
        "tags": ["test"],
        "tasks": ["Classification"],
        "categories": ["AI4 trainable"],
        "libraries": ["PyTorch"],
    }
    original = deepcopy(metadata)
    request = Request({"type": "http", "headers": [(b"accept", accept.encode())]})
    with patch.object(catalog, "_get_metadata", return_value=metadata):
        result = catalog.get_metadata("example", profile, request)
    if accept == "application/ld+json":
        assert "@context" in result
        title_field = "name" if profile == "fair4ml" else "title"
        assert result[title_field] == metadata["title"]
    else:
        assert result.headers["content-type"].split(";", 1)[0] == accept
        graph = rdflib.Graph().parse(data=result.body.decode(), format="turtle")
        assert any(str(value) == metadata["title"] for value in graph.objects())
    assert metadata == original


def test_xml_only_profile_is_not_advertised_by_rest():
    """OAI DC stays discoverable in the registry without expanding REST formats."""
    assert "oai_dc" in registry.list_profiles()
    assert "oai_dc" not in supported_profiles
    assert set(supported_profiles) == {"mldcat-ap", "fair4ml"}


@pytest.mark.parametrize(
    "accept", ["text/xml", "application/xml", "application/rdf+xml"]
)
def test_unsupported_rest_accept_type(accept):
    catalog = Catalog("example/catalog")
    request = Request({"type": "http", "headers": [(b"accept", accept.encode())]})
    with patch.object(catalog, "_get_metadata", return_value={"title": "Example"}):
        with pytest.raises(HTTPException) as error:
            catalog.get_metadata("example", "mldcat-ap", request)
    assert error.value.status_code == 415
