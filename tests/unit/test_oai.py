"""HTTP contract checks for the static OAI-PMH endpoint."""

import unittest
from unittest.mock import patch
from httpx import ASGITransport, AsyncClient
from lxml import etree
from ai4papi.main import app

NS = {"o": "http://www.openarchives.org/OAI/2.0/"}


class OAIHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # GetRecord is real; keep catalog retrieval offline for this transport test.
        self.enterContext(
            patch(
                "ai4papi.routers.v1.catalog.tools.Tools.get_metadata",
                return_value={
                    "title": "Example tool",
                    "dates": {"updated": "2026-01-03"},
                },
            )
        )
        for kind in ("modules", "tools"):
            self.enterContext(patch(
                f"ai4papi.routers.v1.catalog.{kind}."
                f"{'Modules' if kind == 'modules' else 'Tools'}.get_summary",
                return_value=[{
                    "name": "example-item", "dates": {"updated": "2026-01-03"}
                }],
            ))
        # ASGITransport does not start application lifespan tasks.
        self.client = AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        )
        self.addAsyncCleanup(self.client.aclose)

    def xml(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/xml", response.headers["content-type"])
        return etree.fromstring(response.content)

    async def test_verbs_get_and_post(self):
        requests = {
            "Identify": {},
            "ListMetadataFormats": {},
            "ListRecords": {"metadataPrefix": "oai_dc", "set": "default"},
            "ListIdentifiers": {"metadataPrefix": "oai_dc"},
            "GetRecord": {
                "metadataPrefix": "oai_dc",
                "identifier": "oai:ai4eosc.eu:tool:example-tool",
            },
        }
        for verb, args in requests.items():
            for method in ("get", "post"):
                with self.subTest(verb=verb, method=method):
                    params = {"verb": verb, **args}
                    response = (
                        await self.client.get("/oai", params=params)
                        if method == "get"
                        else await self.client.post("/oai", data=params)
                    )
                    root = self.xml(response)
                    self.assertIsNotNone(root.find(f"o:{verb}", NS))
                    self.assertEqual(
                        root.findtext("o:request", namespaces=NS),
                        "http://testserver/oai",
                    )

    async def test_pagination_and_default_set(self):
        root = self.xml(
            await self.client.get(
                "/oai",
                params={
                    "verb": "ListRecords",
                    "metadataPrefix": "oai_dc",
                    "set": "default",
                },
            )
        )
        self.assertEqual(len(root.findall("o:ListRecords/o:record", NS)), 2)
        self.assertEqual(root.findall(".//o:setSpec", NS)[0].text, "default")
        token = root.findtext("o:ListRecords/o:resumptionToken", namespaces=NS)
        root = self.xml(
            await self.client.post(
                "/oai",
                data={
                    "verb": "ListRecords",
                    "resumptionToken": token,
                },
            )
        )
        self.assertEqual(len(root.findall("o:ListRecords/o:record", NS)), 1)
        self.assertEqual(
            root.findtext(".//o:identifier", namespaces=NS),
            "oai:ai4eosc.eu:tool:example-tool",
        )

    async def test_protocol_errors_are_xml(self):
        cases = [
            ({}, "badVerb"),
            ({"verb": "GetMetadata"}, "badVerb"),
            ({"verb": "ListRecords"}, "badArgument"),
            (
                {
                    "verb": "GetRecord",
                    "metadataPrefix": "oai_dc",
                    "identifier": "missing",
                },
                "idDoesNotExist",
            ),
            (
                {"verb": "ListRecords", "metadataPrefix": "other"},
                "cannotDisseminateFormat",
            ),
            (
                {"verb": "ListRecords", "resumptionToken": "invalid"},
                "badResumptionToken",
            ),
            (
                {"verb": "ListRecords", "metadataPrefix": "oai_dc", "set": "other"},
                "noRecordsMatch",
            ),
            (
                {
                    "verb": "ListRecords",
                    "metadataPrefix": "oai_dc",
                    "from": "2026-01-04",
                    "until": "2026-01-01",
                },
                "badArgument",
            ),
            (
                {
                    "verb": "ListRecords",
                    "metadataPrefix": "oai_dc",
                    "from": "2026-01-01T00:00:00.5Z",
                },
                "badArgument",
            ),
        ]
        for params, code in cases:
            with self.subTest(params=params):
                root = self.xml(await self.client.get("/oai", params=params))
                self.assertEqual(root.find("o:error", NS).get("code"), code)
        root = self.xml(await self.client.get("/oai?verb=Identify&verb=ListSets"))
        self.assertEqual(root.find("o:error", NS).get("code"), "badArgument")

    async def test_date_filter_and_post_content_type(self):
        root = self.xml(
            await self.client.get(
                "/oai",
                params={
                    "verb": "ListRecords",
                    "metadataPrefix": "oai_dc",
                    "from": "2026-01-03",
                    "until": "2026-01-03",
                },
            )
        )
        self.assertEqual(len(root.findall("o:ListRecords/o:record", NS)), 1)
        self.assertEqual(
            (await self.client.post("/oai", json={"verb": "Identify"})).status_code, 415
        )


if __name__ == "__main__":
    unittest.main()
