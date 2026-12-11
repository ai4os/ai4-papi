"""Shared real header selection using PAPI's strict summary cache."""

from oaipmh import error

from ai4papi.oai.catalog import CatalogUnavailable
from ai4papi.oai.formats import METADATA_FORMATS
from ai4papi.oai.headers import make_header
from ai4papi.oai.sets import COMMON_SETS


def _within_dates(header, from_, until):
    stamp = header.datestamp()
    return (from_ is None or stamp >= from_) and (until is None or stamp <= until)


def select_headers(metadata_prefix, set=None, from_=None, until=None):
    if metadata_prefix not in METADATA_FORMATS:
        raise error.CannotDisseminateFormatError(metadata_prefix)
    if from_ is not None and until is not None and from_ > until:
        raise error.BadArgumentError("from must not be later than until")
    kinds = [
        kind for kind, (spec, _) in COMMON_SETS.items() if set is None or spec == set
    ]
    if not kinds:
        raise error.NoRecordsMatchError()

    from ai4papi.routers.v1.catalog.modules import Modules
    from ai4papi.routers.v1.catalog.tools import Tools

    catalogs = {"module": Modules, "tool": Tools}
    headers = []
    try:
        for kind in kinds:
            for metadata in catalogs[kind].get_summary(strict=True):
                header = make_header(kind, metadata["name"], metadata)
                if _within_dates(header, from_, until):
                    headers.append(header)
    except Exception as exc:
        raise CatalogUnavailable(
            "Catalog identifier headers could not be built"
        ) from exc
    if not headers:
        raise error.NoRecordsMatchError()
    return sorted(headers, key=lambda header: header.identifier())


def list_identifiers(metadata_prefix, set=None, from_=None, until=None):
    return select_headers(metadata_prefix, set, from_, until)
