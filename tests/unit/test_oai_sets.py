"""Common ListSets discovery without catalog access or resumption."""

from pathlib import Path
import unittest
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient
from lxml import etree
from oaipmh.server import encodeResumptionToken

from ai4papi.main import app

NS = {"o": "http://www.openarchives.org/OAI/2.0/"}
SCHEMA = Path(__file__).parents[1] / "fixtures/oai/OAI-PMH.xsd"
EXPECTED = [("modules", "AI modules"), ("tools", "Tools")]


class ListSetsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        )
        self.addAsyncCleanup(self.client.aclose)
        for target in (
            "ai4papi.routers.v1.catalog.modules.Modules.get_items",
            "ai4papi.routers.v1.catalog.modules.Modules.get_metadata",
            "ai4papi.routers.v1.catalog.tools.Tools.get_items",
            "ai4papi.routers.v1.catalog.tools.Tools.get_metadata",
            "ai4papi.oai.getrecord.convert_metadata",
            "ai4papi.utils.session.get",
        ):
            self.enterContext(patch(target, side_effect=AssertionError(target)))

    async def request(self, method, **extra):
        params = {"verb": "ListSets", **extra}
        return (
            await self.client.get("/oai", params=params)
            if method == "get"
            else await self.client.post("/oai", data=params)
        )

    def sets(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/xml", response.headers["content-type"])
        root = etree.fromstring(response.content)
        etree.XMLSchema(etree.parse(str(SCHEMA))).assertValid(root)
        self.assertIsNone(root.find("o:error", NS))
        self.assertIsNone(root.find("o:ListSets/o:resumptionToken", NS))
        return [
            tuple(
                item.findtext("o:" + field, namespaces=NS)
                for field in ("setSpec", "setName")
            )
            for item in root.findall("o:ListSets/o:set", NS)
        ]

    def assert_error(self, response, code):
        self.assertEqual(response.status_code, 200)
        root = etree.fromstring(response.content)
        etree.XMLSchema(etree.parse(str(SCHEMA))).assertValid(root)
        self.assertEqual(root.find("o:error", NS).get("code"), code)

    async def test_both_sets_are_advertised_without_catalog_access(self):
        for method in ("get", "post"):
            self.assertEqual(self.sets(await self.request(method)), EXPECTED)
        # Every catalog, converter, and network target above
        # raises AssertionError when called, so reaching this point proves
        # the request stayed offline.

    async def test_illegal_and_repeated_arguments(self):
        for method in ("get", "post"):
            self.assert_error(
                await self.request(method, metadataPrefix="oai_dc"), "badArgument"
            )
            self.assert_error(
                await self.request(method, resumptionToken="invalid"),
                "badResumptionToken",
            )
        self.assert_error(
            await self.request(
                "get", resumptionToken=encodeResumptionToken(
                    {"metadataPrefix": "oai_dc"}, 2
                )
            ),
            "badResumptionToken",
        )
        response = await self.client.get("/oai?verb=ListSets&verb=ListSets")
        self.assert_error(response, "badArgument")


if __name__ == "__main__":
    unittest.main()
