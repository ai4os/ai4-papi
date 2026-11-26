"""Identify configuration, transport, and independence from catalog services."""

from copy import deepcopy
from pathlib import Path
import unittest
from urllib.parse import urlencode
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient
from lxml import etree

from ai4papi.conf import MAIN_CONF
from ai4papi.main import app
from ai4papi.oai.repository import OAIRepository

NS = {"o": "http://www.openarchives.org/OAI/2.0/"}
SCHEMA = Path(__file__).parents[1] / "fixtures/oai/OAI-PMH.xsd"


class IdentifyTests(unittest.IsolatedAsyncioTestCase):
    async def test_identify_configuration_and_transport(self):
        config = deepcopy(MAIN_CONF["oai"])
        config["admin_emails"].append("second@example.org")
        config["repository_name"] = "Catalog <AI> & tools"
        config["earliest_datestamp"] = "1980-02-03T04:05:06Z"
        with (
            patch.dict(MAIN_CONF, oai=config),
            patch("ai4papi.oai.repository.StaticRepository", side_effect=AssertionError),
            patch(
                "ai4papi.routers.v1.catalog.modules.Modules.get_metadata",
                side_effect=AssertionError,
            ),
            patch(
                "ai4papi.routers.v1.catalog.tools.Tools.get_metadata",
                side_effect=AssertionError,
            ),
            patch("ai4papi.utils.session.get", side_effect=AssertionError),
            patch("ai4papi.oai.getrecord.convert_metadata", side_effect=AssertionError),
        ):
            for base_url in ("http://localhost:8080", "https://catalog.example.org"):
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url=base_url
                ) as client:
                    for method in ("get", "post"):
                        response = (
                            await client.get("/oai", params={"verb": "Identify"})
                            if method == "get"
                            else await client.post("/oai", data={"verb": "Identify"})
                        )
                        self.assertEqual(response.status_code, 200)
                        self.assertIn("text/xml", response.headers["content-type"])
                        root = etree.fromstring(response.content)
                        self.assertEqual(
                            root.findtext("o:request", namespaces=NS), base_url + "/oai"
                        )
                        self.assertEqual(
                            root.find("o:request", NS).get("verb"), "Identify"
                        )
                        identify = root.find("o:Identify", NS)
                        expected = {
                            "repositoryName": config["repository_name"],
                            "baseURL": base_url + "/oai",
                            "protocolVersion": "2.0",
                            "earliestDatestamp": config["earliest_datestamp"],
                            "deletedRecord": "no",
                            "granularity": "YYYY-MM-DDThh:mm:ssZ",
                        }
                        for field, value in expected.items():
                            self.assertEqual(
                                identify.findtext("o:" + field, namespaces=NS), value
                            )
                        self.assertEqual(
                            identify.xpath("o:adminEmail/text()", namespaces=NS),
                            config["admin_emails"],
                        )
                        self.assertIsNone(identify.find("o:compression", NS))
                        self.assertIsNone(identify.find("o:description", NS))
                        schema = etree.XMLSchema(etree.parse(str(SCHEMA)))
                        schema.assertValid(root)

    async def test_identify_rejects_extra_and_repeated_arguments(self):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            for arguments in (
                [("verb", "Identify"), ("metadataPrefix", "oai_dc")],
                [("verb", "Identify"), ("verb", "Identify")],
            ):
                for method in ("get", "post"):
                    response = (
                        await client.get("/oai", params=arguments)
                        if method == "get"
                        else await client.post(
                            "/oai",
                            content=urlencode(arguments),
                            headers={
                                "content-type": "application/x-www-form-urlencoded"
                            },
                        )
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(
                        etree.fromstring(response.content)
                        .find("o:error", NS)
                        .get("code"),
                        "badArgument",
                    )


class IdentifyConfigTests(unittest.TestCase):
    def test_invalid_configuration_is_rejected_at_provider_initialization(self):
        invalid = [None, {}]
        for key, values in {
            "repository_name": [None, "", "  ", 42],
            "admin_emails": [
                None, [], "admin@example.org", [""], ["invalid"], [None]
            ],
            "earliest_datestamp": [
                None,
                "1970-01-01",
                "2025-02-30T00:00:00Z",
                "2025-01-01T00:00:00+00:00",
                "2025-1-1T00:00:00Z",
            ],
        }.items():
            for value in values:
                invalid.append({**MAIN_CONF["oai"], key: value})
        for config in invalid:
            with self.subTest(config=config), patch.dict(MAIN_CONF, oai=config):
                with self.assertRaisesRegex(ValueError, "oai"):
                    OAIRepository("http://test/oai")

    def test_pending_adapter_is_lazy_and_reused(self):
        repository = OAIRepository("http://test/oai")
        self.assertIsNone(repository._demonstration)
        repository.identify()
        self.assertIsNone(repository._demonstration)
        # ListSets is real now; a still-delegated verb creates the adapter.
        repository.listSets()
        self.assertIsNone(repository._demonstration)
        repository.listRecords("oai_dc")
        adapter = repository._demonstration
        self.assertIsNotNone(adapter)
        repository.listMetadataFormats()
        self.assertIs(repository._demonstration, adapter)
