"""Select real records, retrieving and converting only requested slices."""

from collections.abc import Sequence

from oaipmh import error

from ai4papi.oai.catalog import CatalogUnavailable
from ai4papi.oai.getrecord import get_record
from ai4papi.oai.identifiers import select_headers


class RecordSelection(Sequence):
    """Retain selected headers until the pagination layer requests a page."""

    def __init__(self, headers, metadata_prefix):
        self.headers = headers
        self.metadata_prefix = metadata_prefix

    def __len__(self):
        return len(self.headers)

    def __getitem__(self, key):
        if isinstance(key, slice):
            return [self._record(header) for header in self.headers[key]]
        return self._record(self.headers[key])

    def _record(self, selected):
        try:
            record = get_record(self.metadata_prefix, selected.identifier())
        except error.IdDoesNotExistError as exc:
            raise CatalogUnavailable("Selected record no longer exists") from exc
        header = record[0]
        if (
            header.identifier() != selected.identifier()
            or header.datestamp() != selected.datestamp()
            or header.setSpec() != selected.setSpec()
            or header.isDeleted() != selected.isDeleted()
        ):
            raise CatalogUnavailable("Record header changed after selection")
        return record


def list_records(metadata_prefix, set=None, from_=None, until=None):
    return RecordSelection(
        select_headers(metadata_prefix, set, from_, until), metadata_prefix
    )
