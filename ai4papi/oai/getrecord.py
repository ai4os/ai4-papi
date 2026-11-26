"""Retrieve and convert a real catalog record for OAI-PMH."""

from fastapi import HTTPException
from oaipmh import error

from ai4papi.oai.catalog import CatalogUnavailable, resolve_identifier
from ai4papi.oai.conversion import convert_metadata
from ai4papi.oai.formats import METADATA_FORMATS
from ai4papi.oai.headers import make_header


class GetRecordUnavailable(CatalogUnavailable):
    """Real metadata could not be retrieved, converted, or dated."""


def get_record(metadataPrefix, identifier):
    if metadataPrefix not in METADATA_FORMATS:
        raise error.CannotDisseminateFormatError(metadataPrefix)
    kind, catalog, name = resolve_identifier(identifier)
    try:
        metadata = catalog.get_metadata(name)
        _, xml = convert_metadata(metadata, identifier=identifier)
        header = make_header(kind, name, metadata)
    except error.IdDoesNotExistError:
        raise
    except HTTPException as exc:
        if exc.status_code == 404:
            raise error.IdDoesNotExistError(identifier) from exc
        raise GetRecordUnavailable(
            "Catalog metadata could not be retrieved"
        ) from exc
    except Exception as exc:
        raise GetRecordUnavailable(
            "Metadata conversion or date parsing failed"
        ) from exc
    return header, xml, None

