"""The real pilot GetRecord reuses PAPI retrieval and the actual DC converter."""

from copy import deepcopy
import json
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from lxml import etree

from ai4papi.main import app
from ai4papi.oai.conversion import IDENTIFIER, MODULE

NS = {
    "o": "http://www.openarchives.org/OAI/2.0/",
    "dc": "http://purl.org/dc/elements/1.1/",
}


class GetRecordTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        )
        self.addAsyncCleanup(self.client.aclose)
        self.metadata = {
            "title": "Real <Dogs> & 日本語",
            "author": ["José", "María"],
            "description": "Example description",
            "dates": {"created": "1970-01-01", "updated": "2025-07-08"},
        }
        self.params = {
            "verb": "GetRecord",
            "metadataPrefix": "oai_dc",
            "identifier": IDENTIFIER,
        }
        self.retrieve = self.enterContext(
            patch(
                "ai4papi.routers.v1.catalog.modules.Modules.get_metadata",
                return_value=self.metadata,
            )
        )
        self.tool_metadata = deepcopy(self.metadata)
        self.tool_metadata["title"] = "Real tool"
        self.tools = self.enterContext(
            patch(
                "ai4papi.routers.v1.catalog.tools.Tools.get_metadata",
                return_value=self.tool_metadata,
            )
        )
        self.github = self.enterContext(
            patch(
                "ai4papi.utils.session.get",
                side_effect=AssertionError("Unexpected GitHub request"),
            )
        )

    async def test_real_get_and_post(self):
        original = deepcopy(self.metadata)
        for method in ("get", "post"):
            with self.subTest(method=method):
                response = (
                    await self.client.get("/oai", params=self.params)
                    if method == "get"
                    else await self.client.post("/oai", data=self.params)
                )
                self.assertEqual(response.status_code, 200)
                root = etree.fromstring(response.content)
                self.assertEqual(
                    root.findtext(".//o:header/o:identifier", namespaces=NS), IDENTIFIER
                )
                self.assertEqual(
                    root.findtext(".//o:datestamp", namespaces=NS),
                    "2025-07-08T00:00:00Z",
                )
                self.assertEqual(
                    root.findtext(".//dc:title", namespaces=NS), original["title"]
                )
                self.assertEqual(
                    root.xpath(".//dc:creator/text()", namespaces=NS),
                    original["author"],
                )
                metadata = root.find(".//o:metadata", NS)
                self.assertEqual(len(metadata), 1)
                self.assertEqual(
                    metadata[0].tag, "{http://www.openarchives.org/OAI/2.0/oai_dc/}dc"
                )
                self.assertEqual(
                    root.findtext(".//o:setSpec", namespaces=NS), "modules"
                )
                self.assertEqual(self.metadata, original)
        self.retrieve.assert_called_with(MODULE)
        self.github.assert_not_called()

    async def test_failures_have_no_static_fallback(self):
        for kind in ("retrieval", "conversion"):
            with self.subTest(kind=kind):
                if kind == "retrieval":
                    self.retrieve.side_effect = RuntimeError("Catalog unavailable")
                else:
                    self.retrieve.side_effect = None
                    self.metadata["title"] = 123
                with self.assertLogs(level="ERROR"):
                    response = await self.client.get("/oai", params=self.params)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.headers["retry-after"], "60")
                self.assertNotIn("Static example", response.text)

    async def test_missing_module_and_format_errors(self):
        self.retrieve.side_effect = HTTPException(status_code=404)
        response = await self.client.get("/oai", params=self.params)
        self.assertEqual(
            etree.fromstring(response.content).find("o:error", NS).get("code"),
            "idDoesNotExist",
        )
        self.retrieve.assert_called_once_with(MODULE)
        response = await self.client.get(
            "/oai", params={**self.params, "metadataPrefix": "other"}
        )
        self.assertEqual(
            etree.fromstring(response.content).find("o:error", NS).get("code"),
            "cannotDisseminateFormat",
        )
        self.github.assert_not_called()

    async def test_existing_dates_and_invalid_dates(self):
        self.metadata["dates"]["updated"] = "1970-01-01"
        response = await self.client.get("/oai", params=self.params)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            etree.fromstring(response.content).findtext(
                ".//o:datestamp", namespaces=NS
            ),
            "1970-01-01T00:00:00Z",
        )
        for dates in ({}, {"updated": ""}, {"updated": "invalid"}):
            with self.subTest(dates=dates):
                self.metadata["dates"] = dates
                with self.assertLogs(level="ERROR"):
                    response = await self.client.get("/oai", params=self.params)
                self.assertEqual(response.status_code, 503)
        self.github.assert_not_called()

    async def test_modules_and_tools_use_the_correct_catalog(self):
        for kind, name, retrieve, data in (
            ("module", "dogs-breed-detector", self.retrieve, self.metadata),
            ("module", "another-module", self.retrieve, self.metadata),
            ("tool", "another-module", self.tools, self.tool_metadata),
        ):
            with self.subTest(kind=kind, name=name):
                identifier = f"oai:ai4eosc.eu:{kind}:{name}"
                original = deepcopy(data)
                response = await self.client.get(
                    "/oai",
                    params={
                        **self.params,
                        "identifier": identifier,
                    },
                )
                self.assertEqual(response.status_code, 200)
                root = etree.fromstring(response.content)
                self.assertEqual(
                    root.findtext(".//dc:title", namespaces=NS), data["title"]
                )
                self.assertEqual(
                    root.findtext(".//dc:identifier", namespaces=NS), identifier
                )
                self.assertEqual(
                    root.findtext(".//o:header/o:identifier", namespaces=NS), identifier
                )
                self.assertEqual(
                    root.xpath(".//o:setSpec/text()", namespaces=NS),
                    ["modules" if kind == "module" else "tools"],
                )
                retrieve.assert_called_with(name)
                self.assertEqual(data, original)
        self.github.assert_not_called()

    async def test_invalid_identifiers_do_not_retrieve_catalog_data(self):
        for identifier in (
            "missing",
            "oai:other.eu:module:dogs",
            "oai:ai4eosc.eu:dataset:dogs",
            "oai:ai4eosc.eu:module:",
            "oai:ai4eosc.eu:tool:a/b",
        ):
            with self.subTest(identifier=identifier):
                response = await self.client.get(
                    "/oai", params={**self.params, "identifier": identifier}
                )
                self.assertEqual(
                    etree.fromstring(response.content).find("o:error", NS).get("code"),
                    "idDoesNotExist",
                )
        self.retrieve.assert_not_called()
        self.tools.assert_not_called()
        self.github.assert_not_called()

    async def test_missing_tool_and_tool_conversion_failure(self):
        params = {**self.params, "identifier": "oai:ai4eosc.eu:tool:missing"}
        self.tools.side_effect = HTTPException(status_code=404)
        response = await self.client.get("/oai", params=params)
        self.assertEqual(
            etree.fromstring(response.content).find("o:error", NS).get("code"),
            "idDoesNotExist",
        )
        self.tools.side_effect = None
        self.tool_metadata["title"] = 123
        with self.assertLogs(level="ERROR"):
            response = await self.client.get("/oai", params=params)
        self.assertEqual(response.status_code, 503)
        self.retrieve.assert_not_called()


class CatalogCacheTests(unittest.TestCase):
    def test_same_name_in_different_catalogs_keeps_distinct_metadata(self):
        from ai4papi.routers.v1.catalog import common

        module = common.Catalog("ai4os-hub/modules-catalog", "module")
        tool = common.Catalog("ai4os/tools-catalog", "tool")
        responses = []
        for title in ("Module metadata", "Tool metadata"):
            response = Mock(ok=True)
            response.text = json.dumps(
                {
                    "title": title,
                    "links": {
                        "source_code": "https://github.com/ai4os/shared-name",
                        "docker_image": "https://hub.docker.com/r/ai4os/shared-name",
                    },
                }
            )
            responses.append(response)
        common.Catalog._get_metadata.cache_clear()
        self.addCleanup(common.Catalog._get_metadata.cache_clear)
        with (
            patch.object(
                common.Catalog,
                "get_items",
                return_value={
                    "shared-name": {"url": "https://github.com/ai4os/shared-name"}
                },
            ),
            patch.object(common.session, "get", side_effect=responses) as fetch,
            patch.object(common.ai4_metadata.validate, "validate"),
            patch.object(
                common.utils,
                "get_github_info",
                return_value={
                    "created": "1970-01-01",
                    "updated": "1970-01-01",
                    "license": "MIT",
                },
            ),
        ):
            self.assertEqual(
                module.get_metadata("shared-name")["title"], "Module metadata"
            )
            self.assertEqual(tool.get_metadata("shared-name")["title"], "Tool metadata")
            self.assertEqual(
                module.get_metadata("shared-name")["title"], "Module metadata"
            )
            self.assertEqual(fetch.call_count, 2)


if __name__ == "__main__":
    unittest.main()
