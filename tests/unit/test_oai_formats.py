"""Common metadata format discovery with optional real catalog identifiers."""

from pathlib import Path
import unittest
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient
from lxml import etree

from ai4papi.main import app

NS = {"o": "http://www.openarchives.org/OAI/2.0/"}
SCHEMA = Path(__file__).parents[1] / "fixtures/oai/OAI-PMH.xsd"
EXPECTED = [
    (
        "oai_dc",
        "http://www.openarchives.org/OAI/2.0/oai_dc.xsd",
        "http://www.openarchives.org/OAI/2.0/oai_dc/",
    )
]


class MetadataFormatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        )
        self.addAsyncCleanup(self.client.aclose)
        self.modules = self.enterContext(
            patch(
                "ai4papi.routers.v1.catalog.modules.Modules.get_items",
                return_value={"shared-name": {}},
            )
        )
        self.tools = self.enterContext(
            patch(
                "ai4papi.routers.v1.catalog.tools.Tools.get_items",
                return_value={"shared-name": {}},
            )
        )
        for target in (
            "ai4papi.routers.v1.catalog.modules.Modules.get_metadata",
            "ai4papi.routers.v1.catalog.tools.Tools.get_metadata",
            "ai4papi.oai.getrecord.convert_metadata",
            "ai4papi.utils.session.get",
        ):
            self.enterContext(patch(target, side_effect=AssertionError(target)))

    async def request(self, method, **arguments):
        params = {"verb": "ListMetadataFormats", **arguments}
        return (
            await self.client.get("/oai", params=params)
            if method == "get"
            else await self.client.post("/oai", data=params)
        )

    def formats(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/xml", response.headers["content-type"])
        root = etree.fromstring(response.content)
        etree.XMLSchema(etree.parse(str(SCHEMA))).assertValid(root)
        self.assertIsNone(root.find("o:error", NS))
        return [
            tuple(
                item.findtext("o:" + field, namespaces=NS)
                for field in ("metadataPrefix", "schema", "metadataNamespace")
            )
            for item in root.findall("o:ListMetadataFormats/o:metadataFormat", NS)
        ]

    async def test_global_discovery_does_not_consult_catalogs(self):
        for method in ("get", "post"):
            self.assertEqual(self.formats(await self.request(method)), EXPECTED)
        self.modules.assert_not_called()
        self.tools.assert_not_called()

    async def test_existing_modules_and_tools_offer_the_same_formats(self):
        for kind, selected, other in (
            ("module", self.modules, self.tools),
            ("tool", self.tools, self.modules),
        ):
            for method in ("get", "post"):
                self.modules.reset_mock()
                self.tools.reset_mock()
                response = await self.request(
                    method, identifier=f"oai:ai4eosc.eu:{kind}:shared-name"
                )
                self.assertEqual(self.formats(response), EXPECTED)
                selected.assert_called_once_with()
                other.assert_not_called()

    async def test_invalid_identifiers_do_not_consult_catalogs(self):
        for identifier in (
            "missing",
            "oai:other.eu:module:x",
            "oai:ai4eosc.eu:dataset:x",
            "oai:ai4eosc.eu:module:",
            "oai:ai4eosc.eu:tool:a/b",
        ):
            for method in ("get", "post"):
                response = await self.request(method, identifier=identifier)
                self.assert_error(response, "idDoesNotExist")
        self.modules.assert_not_called()
        self.tools.assert_not_called()

    async def test_missing_items_in_both_catalogs(self):
        for kind in ("module", "tool"):
            for method in ("get", "post"):
                response = await self.request(
                    method, identifier=f"oai:ai4eosc.eu:{kind}:absent"
                )
                self.assert_error(response, "idDoesNotExist")

    async def test_catalog_failure_returns_retryable_503(self):
        for kind, catalog in (("module", self.modules), ("tool", self.tools)):
            catalog.side_effect = RuntimeError("Catalog unavailable")
            for method in ("get", "post"):
                with self.assertLogs(level="ERROR"):
                    response = await self.request(
                        method, identifier=f"oai:ai4eosc.eu:{kind}:shared-name"
                    )
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.headers["retry-after"], "60")
            catalog.side_effect = None

    async def test_illegal_and_repeated_arguments(self):
        for method in ("get", "post"):
            self.assert_error(
                await self.request(method, metadataPrefix="oai_dc"), "badArgument"
            )
        response = await self.client.get(
            "/oai?verb=ListMetadataFormats&identifier=a&identifier=b"
        )
        self.assert_error(response, "badArgument")
        self.modules.assert_not_called()
        self.tools.assert_not_called()

    def assert_error(self, response, code):
        self.assertEqual(response.status_code, 200)
        root = etree.fromstring(response.content)
        etree.XMLSchema(etree.parse(str(SCHEMA))).assertValid(root)
        self.assertEqual(root.find("o:error", NS).get("code"), code)
