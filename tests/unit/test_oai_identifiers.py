"""Real identifier selection, shared headers, and validated continuation pages."""

from copy import deepcopy
from datetime import datetime
import unittest
from unittest.mock import patch
from urllib.parse import quote, urlencode

from httpx import ASGITransport, AsyncClient
from lxml import etree
from oaipmh.server import encodeResumptionToken

from oai_xml import oai_schema, validated_xml

from ai4papi.main import app

NS = {"o": "http://www.openarchives.org/OAI/2.0/"}


def item(name, day):
    return {"name": name, "title": name, "dates": {"updated": f"2025-07-{day:02}"}}


class IdentifierTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        )
        self.addAsyncCleanup(self.client.aclose)
        self.module_data = [item("z-last", 10), item("shared", 8), item("a-first", 8)]
        self.tool_data = [item("shared", 8), item("tool", 9)]
        self.modules = self.enterContext(
            patch(
                "ai4papi.routers.v1.catalog.modules.Modules.get_summary",
                return_value=self.module_data,
            )
        )
        self.tools = self.enterContext(
            patch(
                "ai4papi.routers.v1.catalog.tools.Tools.get_summary",
                return_value=self.tool_data,
            )
        )
        self.converter = self.enterContext(
            patch("ai4papi.oai.getrecord.convert_metadata", side_effect=AssertionError)
        )
        for target in (
            "ai4papi.routers.v1.catalog.modules.Modules.get_metadata",
            "ai4papi.routers.v1.catalog.tools.Tools.get_metadata",
            "ai4papi.utils.session.get",
        ):
            self.enterContext(patch(target, side_effect=AssertionError(target)))
        self.schema = oai_schema()

    async def request(self, method="get", **params):
        params = {"verb": "ListIdentifiers", **params}
        return (
            await self.client.get("/oai", params=params)
            if method == "get"
            else await self.client.post("/oai", data=params)
        )

    def xml(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("text/xml", response.headers["content-type"])
        root = etree.fromstring(response.content)
        self.schema.assertValid(root)
        return root

    def error(self, response, code):
        self.assertEqual(self.xml(response).find("o:error", NS).get("code"), code)

    async def collect(self, method="get", **params):
        headers = []
        for _ in range(10):
            root = self.xml(await self.request(method, **params))
            self.assertIsNone(root.find("o:error", NS))
            headers.extend(root.findall("o:ListIdentifiers/o:header", NS))
            token = root.findtext("o:ListIdentifiers/o:resumptionToken", namespaces=NS)
            if not token:
                return headers
            params = {"resumptionToken": token}
        self.fail("Pagination did not terminate")

    def ids(self, headers):
        return [header.findtext("o:identifier", namespaces=NS) for header in headers]

    async def test_sets_and_union_are_sorted_and_use_strict_summaries(self):
        for method in ("get", "post"):
            for spec, kind, source, other, data in (
                ("modules", "module", self.modules, self.tools, self.module_data),
                ("tools", "tool", self.tools, self.modules, self.tool_data),
            ):
                self.modules.reset_mock()
                self.tools.reset_mock()
                headers = await self.collect(method, metadataPrefix="oai_dc", set=spec)
                self.assertEqual(
                    self.ids(headers),
                    sorted(f"oai:ai4eosc.eu:{kind}:{row['name']}" for row in data),
                )
                for header in headers:
                    self.assertEqual(header.findtext("o:setSpec", namespaces=NS), spec)
                    self.assertIsNone(header.get("status"))
                for call in source.call_args_list:
                    self.assertEqual(call.kwargs, {"strict": True})
                other.assert_not_called()
            headers = await self.collect(method, metadataPrefix="oai_dc")
            self.assertEqual(len(headers), 5)
            self.assertEqual(self.ids(headers), sorted(self.ids(headers)))
            self.assertEqual(len(set(self.ids(headers))), 5)
        self.converter.assert_not_called()

    async def test_order_does_not_depend_on_summary_order(self):
        first = self.ids(await self.collect(metadataPrefix="oai_dc"))
        self.module_data.reverse()
        self.tool_data.reverse()
        self.assertEqual(self.ids(await self.collect(metadataPrefix="oai_dc")), first)

    async def test_page_size_last_page_and_one_selection_per_request(self):
        root = self.xml(await self.request(metadataPrefix="oai_dc"))
        self.assertEqual(len(root.findall("o:ListIdentifiers/o:header", NS)), 2)
        token = root.findtext(".//o:resumptionToken", namespaces=NS)
        for expected_size in (2, 1):
            self.modules.reset_mock()
            self.tools.reset_mock()
            root = self.xml(await self.request("post", resumptionToken=token))
            self.assertEqual(
                len(root.findall("o:ListIdentifiers/o:header", NS)), expected_size
            )
            self.modules.assert_called_once_with(strict=True)
            self.tools.assert_called_once_with(strict=True)
            token = root.findtext(".//o:resumptionToken", namespaces=NS)
        self.assertIsNone(token)

    async def test_date_bounds_and_filters_survive_pagination(self):
        for method in ("get", "post"):
            headers = await self.collect(
                method,
                metadataPrefix="oai_dc",
                **{"from": "2025-07-08", "until": "2025-07-08"},
            )
            self.assertEqual(len(headers), 3)
            for header in headers:
                self.assertEqual(
                    header.findtext("o:datestamp", namespaces=NS),
                    "2025-07-08T00:00:00Z",
                )
            headers = await self.collect(
                method,
                metadataPrefix="oai_dc",
                set="modules",
                **{"from": "2025-07-08T00:00:00Z", "until": "2025-07-10T00:00:00Z"},
            )
            self.assertEqual(len(headers), 3)
            self.assertTrue(
                all(":module:" in identifier for identifier in self.ids(headers))
            )
            headers = await self.collect(
                method,
                metadataPrefix="oai_dc",
                **{"from": "2025-07-08T00:00:01Z", "until": "2025-07-09T00:00:00Z"},
            )
            self.assertEqual(self.ids(headers), ["oai:ai4eosc.eu:tool:tool"])

    async def test_development_dates_are_preserved(self):
        self.modules.return_value = [
            {"name": "dev", "dates": {"updated": "1970-01-01"}}
        ]
        headers = await self.collect(metadataPrefix="oai_dc", set="modules")
        self.assertEqual(
            headers[0].findtext("o:datestamp", namespaces=NS), "1970-01-01T00:00:00Z"
        )

    async def test_protocol_errors(self):
        for method in ("get", "post"):
            for params, code in (
                ({}, "badArgument"),
                ({"metadataPrefix": "other"}, "cannotDisseminateFormat"),
                ({"metadataPrefix": "oai_dc", "set": "default"}, "noRecordsMatch"),
                ({"metadataPrefix": "oai_dc", "set": "unknown"}, "noRecordsMatch"),
                ({"metadataPrefix": "oai_dc", "identifier": "x"}, "badArgument"),
                (
                    {
                        "metadataPrefix": "oai_dc",
                        "from": "2025-07-10",
                        "until": "2025-07-08",
                    },
                    "badArgument",
                ),
                ({"metadataPrefix": "oai_dc", "from": "2025-02-30"}, "badArgument"),
                (
                    {
                        "metadataPrefix": "oai_dc",
                        "from": "2025-07-08",
                        "until": "2025-07-09T00:00:00Z",
                    },
                    "badArgument",
                ),
                ({"metadataPrefix": "oai_dc", "from": "2030-01-01"}, "noRecordsMatch"),
            ):
                with self.subTest(params=params, method=method):
                    self.error(await self.request(method, **params), code)

    async def test_empty_catalogs_and_one_empty_catalog(self):
        self.modules.return_value = []
        for method in ("get", "post"):
            self.error(
                await self.request(method, metadataPrefix="oai_dc", set="modules"),
                "noRecordsMatch",
            )
            headers = await self.collect(method, metadataPrefix="oai_dc")
            self.assertEqual(len(headers), 2)
        self.tools.return_value = []
        self.error(await self.request(metadataPrefix="oai_dc"), "noRecordsMatch")

    async def test_invalid_headers_fail_instead_of_being_skipped(self):
        for metadata in (
            {"name": "bad", "dates": {}},
            {"name": "bad", "dates": {"updated": "2025-02-30"}},
            {"name": "bad", "dates": {"updated": "2025-7-8"}},
            {"name": "a/b", "dates": {"updated": "2025-07-08"}},
            {"name": "two words", "dates": {"updated": "2025-07-08"}},
            {"name": "a:b", "dates": {"updated": "2025-07-08"}},
            {"name": "", "dates": {"updated": "2025-07-08"}},
            {"dates": {"updated": "2025-07-08"}},
        ):
            self.modules.return_value = [item("good", 8), metadata]
            with self.subTest(metadata=metadata), self.assertLogs(level="ERROR"):
                response = await self.request(metadataPrefix="oai_dc", set="modules")
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.headers["retry-after"], "60")

    async def test_summary_errors_in_initial_and_continuation_requests(self):
        root = self.xml(await self.request(metadataPrefix="oai_dc", set="modules"))
        token = root.findtext(".//o:resumptionToken", namespaces=NS)
        for catalog in (self.modules, self.tools):
            for failure in (RuntimeError("offline"), ValueError("Invalid metadata")):
                catalog.side_effect = failure
                for params in (
                    {"metadataPrefix": "oai_dc"},
                    {"resumptionToken": token},
                ):
                    if catalog is self.tools and "resumptionToken" in params:
                        continue
                    with self.assertLogs(level="ERROR"):
                        response = await self.request(**params)
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.headers["retry-after"], "60")
                catalog.side_effect = None

    async def test_invalid_tokens(self):
        tokens = ["", "invalid"]
        base = {"metadataPrefix": "oai_dc"}
        for kw, cursor in (
            (base, 0),
            (base, -2),
            (base, 1),
            (base, 100),
            ({}, 2),
            ({"metadataPrefix": "other"}, 2),
            ({**base, "set": "default"}, 2),
            ({**base, "extra": "x"}, 2),
            (
                {**base, "from_": datetime(2025, 7, 10), "until": datetime(2025, 7, 8)},
                2,
            ),
        ):
            tokens.append(encodeResumptionToken(kw, cursor))
        tokens.extend(
            quote(token)
            for token in (
                "metadataPrefix=oai_dc&cursor=2&cursor=4",
                "metadataPrefix=oai_dc&cursor=2&from_=2025-02-30T00:00:00Z",
                "metadataPrefix=oai_dc&cursor=2&from_=2025-07-08",
            )
        )
        for method in ("get", "post"):
            for token in tokens:
                with self.subTest(token=token, method=method):
                    self.error(
                        await self.request(method, resumptionToken=token),
                        "badResumptionToken",
                    )
        # Only the out-of-range cursor needs the real selection to validate.
        self.assertEqual(self.modules.call_count, 2)
        self.assertEqual(self.tools.call_count, 2)

    async def test_continuation_rejects_extra_arguments_and_stale_cursor(self):
        root = self.xml(await self.request(metadataPrefix="oai_dc", set="modules"))
        token = root.findtext(".//o:resumptionToken", namespaces=NS)
        self.error(
            await self.request(resumptionToken=token, metadataPrefix="oai_dc"),
            "badArgument",
        )
        self.modules.return_value = [item("only", 8)]
        self.error(await self.request(resumptionToken=token), "badResumptionToken")
        self.modules.return_value = []
        self.error(await self.request(resumptionToken=token), "badResumptionToken")

    async def test_repeated_request_arguments(self):
        query = urlencode(
            [
                ("verb", "ListIdentifiers"),
                ("metadataPrefix", "oai_dc"),
                ("metadataPrefix", "oai_dc"),
            ]
        )
        self.error(await self.client.get("/oai?" + query), "badArgument")
        self.error(
            await self.client.post(
                "/oai",
                content=query,
                headers={"content-type": "application/x-www-form-urlencoded"},
            ),
            "badArgument",
        )

    async def test_getrecord_and_listing_headers_are_identical(self):
        for kind, spec, target, metadata in (
            ("module", "modules", "modules.Modules", self.module_data[0]),
            ("tool", "tools", "tools.Tools", self.tool_data[0]),
        ):
            original = deepcopy(metadata)
            headers = await self.collect(metadataPrefix="oai_dc", set=spec)
            identifier = f"oai:ai4eosc.eu:{kind}:{metadata['name']}"
            listed = next(
                h
                for h in headers
                if h.findtext("o:identifier", namespaces=NS) == identifier
            )
            self.converter.side_effect = None
            self.converter.return_value = (
                {},
                (
                    '<oai_dc:dc xmlns:oai_dc="http://www.openarchives.org/OAI/2.0/oai_dc/"/>'
                ),
            )
            with patch(
                f"ai4papi.routers.v1.catalog.{target}.get_metadata",
                return_value=metadata,
            ):
                response = await self.client.get(
                    "/oai",
                    params={
                        "verb": "GetRecord",
                        "metadataPrefix": "oai_dc",
                        "identifier": identifier,
                    },
                )
            self.assertEqual(response.status_code, 200)
            retrieved = validated_xml(response.content).find(
                "o:GetRecord/o:record/o:header", NS
            )
            for field in ("identifier", "datestamp", "setSpec"):
                self.assertEqual(
                    listed.findtext("o:" + field, namespaces=NS),
                    retrieved.findtext("o:" + field, namespaces=NS),
                )
            self.assertEqual(metadata, original)
            self.converter.side_effect = AssertionError
