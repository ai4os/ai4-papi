"""Fictional records for the static OAI-PMH integration stage."""

from datetime import datetime

from oaipmh import error
from oaipmh.common import Header, Identify, Metadata
from oaipmh.metadata import MetadataRegistry
from oaipmh.server import Server, oai_dc_writer

PAGE_SIZE = 2


class StaticRepository:
    def __init__(self, base_url="http://127.0.0.1:8080/oai"):
        self.base_url = base_url
        self.records = {}
        for day, (kind, name) in enumerate(
            [
                ("module", "dogs-breed-detector"),
                ("module", "image-classifier"),
                ("tool", "example-tool"),
            ],
            start=1,
        ):
            identifier = f"oai:ai4eosc.eu:{kind}:{name}"
            self.records[identifier] = (
                Header(None, identifier, datetime(2026, 1, day), ["default"], False),
                Metadata(
                    None,
                    {
                        "title": [f"Static example: {name}"],
                        "creator": ["Example author"],
                        "description": [
                            "Demonstration metadata, not real catalog data."
                        ],
                        "identifier": [f"https://example.org/{kind}s/{name}"],
                        "type": ["Software"],
                    },
                ),
                None,
            )

    def identify(self):
        return Identify(
            repositoryName="AI4EOSC catalog (static demonstration)",
            baseURL=self.base_url,
            protocolVersion="2.0",
            adminEmails=["ai4eosc-support@listas.csic.es"],
            earliestDatestamp=datetime(2026, 1, 1),
            deletedRecord="no",
            granularity="YYYY-MM-DDThh:mm:ssZ",
            compression=[],
        )

    def listMetadataFormats(self, identifier=None):
        if identifier is not None and identifier not in self.records:
            raise error.IdDoesNotExistError(identifier)
        return [
            (
                "oai_dc",
                "http://www.openarchives.org/OAI/2.0/oai_dc.xsd",
                "http://www.openarchives.org/OAI/2.0/oai_dc/",
            )
        ]

    def getRecord(self, metadataPrefix, identifier):
        self._check_format(metadataPrefix)
        if identifier not in self.records:
            raise error.IdDoesNotExistError(identifier)
        return self.records[identifier]

    def listRecords(self, metadataPrefix, set=None, from_=None, until=None):
        self._check_format(metadataPrefix)
        if set is not None and set != "default":
            raise error.NoRecordsMatchError()
        if from_ is not None and until is not None and from_ > until:
            raise error.BadArgumentError("from must not be later than until")
        records = [
            record
            for record in self.records.values()
            if (from_ is None or record[0].datestamp() >= from_)
            and (until is None or record[0].datestamp() <= until)
        ]
        if not records:
            raise error.NoRecordsMatchError()
        return records

    def listIdentifiers(self, **kwargs):
        return [record[0] for record in self.listRecords(**kwargs)]

    def listSets(self):
        return [("default", "All modules and tools", None)]

    @staticmethod
    def _check_format(metadataPrefix):
        if metadataPrefix != "oai_dc":
            raise error.CannotDisseminateFormatError(metadataPrefix)


def write_dc(element, metadata):
    # oaipmh 4.0.0 pairs the DC namespace with the oai_dc schema URL.
    # Correct that schema hint while reusing its metadata serializer.
    oai_dc_writer(element, metadata)
    element[-1].set(
        "{http://www.w3.org/2001/XMLSchema-instance}schemaLocation",
        "http://www.openarchives.org/OAI/2.0/oai_dc/ "
        "http://www.openarchives.org/OAI/2.0/oai_dc.xsd",
    )


def make_server(base_url="http://127.0.0.1:8080/oai"):
    registry = MetadataRegistry()
    registry.registerWriter("oai_dc", write_dc)
    return Server(StaticRepository(base_url), registry, resumption_batch_size=PAGE_SIZE)
