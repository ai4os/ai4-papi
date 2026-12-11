"""Real record pages use the shared selection and convert only their own items."""

from copy import deepcopy
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from lxml import etree
from oaipmh.server import encodeResumptionToken
from oaipmh.common import Header

from oai_xml import validated_xml

from ai4papi.main import app
from ai4papi.oai.conversion import convert_metadata
from ai4papi.oai.catalog import CatalogUnavailable
from ai4papi.oai.records import RecordSelection
from ai4papi.oai.headers import make_header

NS = {
    "o": "http://www.openarchives.org/OAI/2.0/",
    "dc": "http://purl.org/dc/elements/1.1/",
}


def metadata(name, day):
    return {
        "name": name,
        "title": f"Real <{name}> & 日本語",
        "author": ["José"],
        "description": "Full description missing from the summary",
        "links": {"source_code": f"https://example.org/{name}"},
        "dates": {"updated": f"2025-07-{day:02}"},
    }


def normalized(element):
    # Ignore envelope indentation/tails while preserving metadata text content.
    parser = etree.XMLParser(remove_blank_text=True)
    root = etree.fromstring(etree.tostring(element, with_tail=False), parser)
    return etree.tostring(root, method="c14n")


class RecordTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        )
        self.addAsyncCleanup(self.client.aclose)
        self.data = {
            "module": {
                row["name"]: row
                for row in (
                    metadata("z-last", 10),
                    metadata("shared", 8),
                    metadata("a-first", 8),
                )
            },
            "tool": {
                row["name"]: row for row in (metadata("shared", 8), metadata("tool", 9))
            },
        }
        self.summaries = {}
        self.retrievals = {}
        for kind, path in (("module", "modules.Modules"), ("tool", "tools.Tools")):
            base = f"ai4papi.routers.v1.catalog.{path}"
            rows = [
                {
                    key: value
                    for key, value in row.items()
                    if key not in {"description", "links"}
                }
                for row in deepcopy(list(self.data[kind].values()))
            ]
            self.summaries[kind] = self.enterContext(
                patch(base + ".get_summary", return_value=rows)
            )
            self.retrievals[kind] = self.enterContext(
                patch(base + ".get_metadata", side_effect=self.data[kind].__getitem__)
            )
        self.converter = self.enterContext(
            patch("ai4papi.oai.getrecord.convert_metadata", wraps=convert_metadata)
        )
        self.enterContext(
            patch("ai4papi.utils.session.get", side_effect=AssertionError)
        )

    async def request(self, method="get", **params):
        params = {"verb": "ListRecords", **params}
        return (
            await self.client.get("/oai", params=params)
            if method == "get"
            else await self.client.post("/oai", data=params)
        )

    def xml(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("text/xml", response.headers["content-type"])
        return validated_xml(response.content)

    def error(self, response, code):
        self.assertEqual(self.xml(response).find("o:error", NS).get("code"), code)

    async def collect(self, method="get", **params):
        records = []
        for _ in range(10):
            root = self.xml(await self.request(method, **params))
            self.assertIsNone(root.find("o:error", NS))
            records.extend(root.findall("o:ListRecords/o:record", NS))
            token = root.findtext("o:ListRecords/o:resumptionToken", namespaces=NS)
            if not token:
                return records
            params = {"resumptionToken": token}
        self.fail("Pagination did not finish")

    def ids(self, records):
        return [
            record.findtext("o:header/o:identifier", namespaces=NS)
            for record in records
        ]

    async def test_each_set_and_union_get_and_post(self):
        original = deepcopy(self.data)
        for method in ("get", "post"):
            for spec, kinds in (
                ("modules", ["module"]),
                ("tools", ["tool"]),
                (None, ["module", "tool"]),
            ):
                for mock in (*self.retrievals.values(), *self.summaries.values()):
                    mock.reset_mock()
                records = await self.collect(
                    method, metadataPrefix="oai_dc", **({"set": spec} if spec else {})
                )
                expected = sorted(
                    f"oai:ai4eosc.eu:{kind}:{name}"
                    for kind in kinds
                    for name in self.data[kind]
                )
                self.assertEqual(self.ids(records), expected)
                for record in records:
                    self.assertIsNotNone(record.find("o:metadata", NS))
                    self.assertIn(
                        "Full description",
                        record.findtext(".//dc:description", namespaces=NS),
                    )
                for kind in kinds:
                    for call in self.summaries[kind].call_args_list:
                        self.assertEqual(call.kwargs, {"strict": True})
                for kind in {"module", "tool"} - set(kinds):
                    self.summaries[kind].assert_not_called()
                    self.retrievals[kind].assert_not_called()
        self.assertEqual(self.data, original)

    async def test_only_requested_page_is_retrieved_and_converted(self):
        params = {"metadataPrefix": "oai_dc"}
        for size, names in (
            (2, {"module": ["a-first", "shared"], "tool": []}),
            (2, {"module": ["z-last"], "tool": ["shared"]}),
            (1, {"module": [], "tool": ["tool"]}),
        ):
            self.converter.reset_mock()
            for mock in (*self.retrievals.values(), *self.summaries.values()):
                mock.reset_mock()
            root = self.xml(await self.request(**params))
            self.assertEqual(len(root.findall("o:ListRecords/o:record", NS)), size)
            self.assertEqual(self.converter.call_count, size)
            for kind, expected in names.items():
                actual = [call.args[0] for call in self.retrievals[kind].call_args_list]
                self.assertEqual(actual, expected)
                self.summaries[kind].assert_called_once_with(strict=True)
            token = root.findtext(".//o:resumptionToken", namespaces=NS)
            params = {"resumptionToken": token}
        self.assertIsNone(token)

    async def test_date_filters_survive_continuation_and_exclude_records(self):
        for method in ("get", "post"):
            self.converter.reset_mock()
            for mock in self.retrievals.values():
                mock.reset_mock()
            records = await self.collect(
                method,
                metadataPrefix="oai_dc",
                **{"from": "2025-07-08", "until": "2025-07-08"},
            )
            self.assertEqual(len(records), 3)
            self.assertEqual(self.converter.call_count, 3)
            for kind in self.data:
                loaded = [c.args[0] for c in self.retrievals[kind].call_args_list]
                self.assertNotIn("z-last", loaded)
                self.assertNotIn("tool", loaded)
            records = await self.collect(
                method,
                metadataPrefix="oai_dc",
                set="modules",
                **{"from": "2025-07-08T00:00:00Z", "until": "2025-07-10T00:00:00Z"},
            )
            self.assertEqual(len(records), 3)
            self.assertTrue(all(":module:" in value for value in self.ids(records)))

    async def test_records_equal_getrecord_and_identifiers_headers(self):
        records = await self.collect(metadataPrefix="oai_dc")
        listed_headers = []
        params = {"verb": "ListIdentifiers", "metadataPrefix": "oai_dc"}
        while True:
            root = self.xml(await self.client.get("/oai", params=params))
            listed_headers.extend(root.findall("o:ListIdentifiers/o:header", NS))
            token = root.findtext(".//o:resumptionToken", namespaces=NS)
            if not token:
                break
            params = {"verb": "ListIdentifiers", "resumptionToken": token}
        for record, identifier_header in zip(records, listed_headers, strict=True):
            identifier = record.findtext("o:header/o:identifier", namespaces=NS)
            root = self.xml(
                await self.client.get(
                    "/oai",
                    params={
                        "verb": "GetRecord",
                        "metadataPrefix": "oai_dc",
                        "identifier": identifier,
                    },
                )
            )
            single = root.find("o:GetRecord/o:record", NS)
            self.assertEqual(normalized(record), normalized(single))
            self.assertEqual(
                normalized(record.find("o:header", NS)), normalized(identifier_header)
            )

    async def test_protocol_errors_and_empty_catalogs(self):
        for method in ("get", "post"):
            for params, code in (
                ({}, "badArgument"),
                ({"metadataPrefix": "other"}, "cannotDisseminateFormat"),
                ({"metadataPrefix": "oai_dc", "set": "default"}, "noRecordsMatch"),
                ({"metadataPrefix": "oai_dc", "set": "unknown"}, "noRecordsMatch"),
                (
                    {
                        "metadataPrefix": "oai_dc",
                        "from": "2025-07-10",
                        "until": "2025-07-08",
                    },
                    "badArgument",
                ),
                ({"metadataPrefix": "oai_dc", "from": "2025-02-30"}, "badArgument"),
                ({"metadataPrefix": "oai_dc", "from": "2030-01-01"}, "noRecordsMatch"),
                ({"metadataPrefix": "oai_dc", "identifier": "x"}, "badArgument"),
            ):
                self.error(await self.request(method, **params), code)
        self.converter.assert_not_called()
        for mock in self.summaries.values():
            mock.return_value = []
        self.error(await self.request(metadataPrefix="oai_dc"), "noRecordsMatch")

    async def test_invalid_tokens_do_not_convert_records(self):
        tokens = ["", "invalid"]
        for kw, cursor in (
            ({"metadataPrefix": "oai_dc"}, 0),
            ({"metadataPrefix": "oai_dc"}, 100),
            ({"metadataPrefix": "oai_dc"}, 1),
            ({"metadataPrefix": "oai_dc", "set": "default"}, 2),
            ({"metadataPrefix": "other"}, 2),
        ):
            tokens.append(encodeResumptionToken(kw, cursor))
        for method in ("get", "post"):
            for token in tokens:
                self.error(
                    await self.request(method, resumptionToken=token),
                    "badResumptionToken",
                )
        self.converter.assert_not_called()
        for mock in self.retrievals.values():
            mock.assert_not_called()

    async def test_extra_and_repeated_continuation_arguments(self):
        root = self.xml(await self.request(metadataPrefix="oai_dc"))
        token = root.findtext(".//o:resumptionToken", namespaces=NS)
        self.error(
            await self.request(resumptionToken=token, set="modules"), "badArgument"
        )
        query = urlencode(
            [
                ("verb", "ListRecords"),
                ("metadataPrefix", "oai_dc"),
                ("metadataPrefix", "oai_dc"),
            ]
        )
        self.error(
            await self.client.post(
                "/oai",
                content=query,
                headers={"content-type": "application/x-www-form-urlencoded"},
            ),
            "badArgument",
        )

    async def assert_retryable(self, **params):
        with self.assertLogs(level="ERROR"):
            response = await self.request(**params)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["retry-after"], "60")
        self.assertNotIn("<record>", response.text)

    async def test_second_record_failure_never_returns_a_partial_page(self):
        self.data["module"]["shared"]["title"] = 123
        await self.assert_retryable(metadataPrefix="oai_dc", set="modules")
        self.assertEqual(self.converter.call_count, 2)

    async def test_disappearing_item_and_header_change_are_retryable(self):
        original = deepcopy(self.data["module"]["shared"])
        for failure in (
            HTTPException(status_code=404),
            RuntimeError("Catalog offline"),
            {**original, "dates": {"updated": "2025-07-09"}},
            {**original, "dates": {}},
            {**original, "tags": ["invalid metadata"]},
        ):

            def retrieve(name):
                if name != "shared":
                    return self.data["module"][name]
                if isinstance(failure, Exception):
                    raise failure
                return failure

            self.retrievals["module"].side_effect = retrieve
            await self.assert_retryable(metadataPrefix="oai_dc", set="modules")

    async def test_set_or_identity_mismatch_fails_before_returning_a_page(self):
        selected = make_header("module", "shared", self.data["module"]["shared"])
        selection = RecordSelection([selected], "oai_dc")
        for changed in (
            make_header("tool", "shared", self.data["tool"]["shared"]),
            Header(None, selected.identifier(), selected.datestamp(), ["tools"], False),
            Header(
                None, selected.identifier(), selected.datestamp(), ["modules"], True
            ),
        ):
            with patch(
                "ai4papi.oai.records.get_record", return_value=(changed, "", None)
            ):
                with self.assertRaises(CatalogUnavailable):
                    selection[:1]

    async def test_failures_during_continuation_and_stale_cursor(self):
        root = self.xml(await self.request(metadataPrefix="oai_dc"))
        token = root.findtext(".//o:resumptionToken", namespaces=NS)
        self.retrievals["module"].side_effect = RuntimeError("Offline")
        await self.assert_retryable(resumptionToken=token)
        self.retrievals["module"].side_effect = self.data["module"].__getitem__
        self.summaries["tool"].side_effect = RuntimeError("Summary failed")
        await self.assert_retryable(resumptionToken=token)
        self.summaries["tool"].side_effect = None
        for mock in self.summaries.values():
            mock.return_value = []
        self.error(await self.request(resumptionToken=token), "badResumptionToken")
