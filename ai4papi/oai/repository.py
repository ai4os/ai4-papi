"""OAI-PMH provider for PAPI catalog metadata and repository discovery."""

from datetime import datetime
import re

from oaipmh.common import Identify

from ai4papi.conf import MAIN_CONF
from ai4papi.oai.catalog import require_existing_identifier
from ai4papi.oai.formats import METADATA_FORMATS
from ai4papi.oai.getrecord import get_record
from ai4papi.oai.identifiers import list_identifiers
from ai4papi.oai.sets import COMMON_SETS
from ai4papi.oai.records import list_records


class OAIRepository:
    def __init__(self, base_url):
        self.base_url = base_url
        config = MAIN_CONF.get("oai")
        if not isinstance(config, dict):
            raise ValueError("Invalid oai configuration: expected a mapping")
        name = config.get("repository_name")
        emails = config.get("admin_emails")
        stamp = config.get("earliest_datestamp")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Invalid oai.repository_name: expected a nonempty name")
        if (
            not isinstance(emails, list)
            or not emails
            or any(
                not isinstance(email, str)
                or not re.fullmatch(r"[^\s@]+@[^\s@]+", email)
                for email in emails
            )
        ):
            raise ValueError("Invalid oai.admin_emails: expected a nonempty email list")
        try:
            if not isinstance(stamp, str) or not re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", stamp, flags=re.ASCII
            ):
                raise ValueError
            self.earliest_datestamp = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError as exc:
            raise ValueError(
                "Invalid oai.earliest_datestamp: expected YYYY-MM-DDThh:mm:ssZ in UTC"
            ) from exc
        self.repository_name = name.strip()
        self.admin_emails = list(emails)

    def identify(self):
        return Identify(
            repositoryName=self.repository_name,
            baseURL=self.base_url,
            protocolVersion="2.0",
            adminEmails=self.admin_emails,
            earliestDatestamp=self.earliest_datestamp,
            deletedRecord="no",
            granularity="YYYY-MM-DDThh:mm:ssZ",
            compression=[],
            toolkit_description=False,
        )

    # oaipmh requires these method and keyword names; retain its public interface.
    def getRecord(self, metadataPrefix, identifier):
        return get_record(metadataPrefix, identifier)

    def listMetadataFormats(self, identifier=None):
        if identifier is not None:
            require_existing_identifier(identifier)
        return [
            (prefix, schema, namespace)
            for prefix, (schema, namespace, _) in METADATA_FORMATS.items()
        ]

    def listSets(self):
        # Discovery is static by design: no catalog access and no resumption.
        return [(spec, name, None) for spec, name in COMMON_SETS.values()]

    def listRecords(self, metadataPrefix, set=None, from_=None, until=None):
        return list_records(metadataPrefix, set, from_, until)

    def listIdentifiers(self, metadataPrefix, set=None, from_=None, until=None):
        return list_identifiers(metadataPrefix, set, from_, until)
