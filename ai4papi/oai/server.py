"""Construct the OAI-PMH server and its metadata serializers."""

from oaipmh.metadata import MetadataRegistry
from oaipmh.server import ServerBase

from ai4papi.oai.formats import METADATA_FORMATS
from ai4papi.oai.pagination import CatalogResumption
from ai4papi.oai.repository import OAIRepository
from ai4papi.oai.static import PAGE_SIZE


def make_server(base_url):
    registry = MetadataRegistry()
    for prefix, (_, _, writer) in METADATA_FORMATS.items():
        registry.registerWriter(prefix, writer)
    return ServerBase(CatalogResumption(OAIRepository(base_url), PAGE_SIZE), registry)
