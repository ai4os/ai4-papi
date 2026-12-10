"""Strict summaries preserve errors and stay separate from best-effort caching."""

from contextlib import redirect_stdout
from copy import deepcopy
import io
import unittest
from unittest.mock import patch

from ai4papi.main import app
from ai4papi.routers.v1.catalog.common import Catalog


class CatalogSummaryTests(unittest.TestCase):
    def setUp(self):
        self.catalog = Catalog("example/catalog", "module")
        Catalog.get_summary.cache_clear()
        self.addCleanup(Catalog.get_summary.cache_clear)
        self.items = self.enterContext(
            patch.object(
                self.catalog, "get_items", return_value={"first": {}, "second": {}}
            )
        )
        self.metadata = {
            "title": "Example",
            "dates": {"updated": "2025-07-08"},
            "description": "Full description",
            "links": {"source_code": "https://example.org/source"},
        }
        self.retrieve = self.enterContext(
            patch.object(self.catalog, "get_metadata", return_value=self.metadata)
        )

    def test_success_preserves_summary_shape_and_source_metadata(self):
        original = deepcopy(self.metadata)
        expected = [
            {"title": "Example", "dates": original["dates"], "name": name}
            for name in ("first", "second")
        ]
        self.assertEqual(self.catalog.get_summary(), expected)
        self.assertEqual(self.catalog.get_summary(strict=True), expected)
        self.assertEqual(self.metadata, original)

    def test_best_effort_cache_does_not_hide_failure_from_strict_call(self):
        failure = RuntimeError("Second item unavailable")
        self.retrieve.side_effect = [self.metadata, failure]
        with redirect_stdout(io.StringIO()):
            summary = self.catalog.get_summary()
        self.assertEqual([item["name"] for item in summary], ["first"])
        self.retrieve.side_effect = [self.metadata, failure]
        with self.assertRaises(RuntimeError) as caught:
            self.catalog.get_summary(strict=True)
        self.assertIs(caught.exception, failure)
        self.assertEqual(self.retrieve.call_count, 4)
        # A strict failure must not replace the cached best-effort result.
        self.assertEqual(self.catalog.get_summary(), summary)
        self.assertEqual(self.retrieve.call_count, 4)

    def test_failed_strict_call_is_retried_and_success_is_cached(self):
        self.retrieve.side_effect = RuntimeError("Temporary failure")
        with self.assertRaises(RuntimeError):
            self.catalog.get_summary(strict=True)
        self.retrieve.side_effect = None
        summary = self.catalog.get_summary(strict=True)
        self.assertEqual(len(summary), 2)
        self.retrieve.assert_called_with("second")
        self.retrieve.reset_mock()
        self.assertEqual(self.catalog.get_summary(strict=True), summary)
        self.retrieve.assert_not_called()

    def test_invalid_placeholders_are_only_rejected_in_strict_mode(self):
        self.retrieve.return_value = {
            "title": "Unavailable",
            "tags": ["invalid metadata"],
        }
        self.assertEqual(len(self.catalog.get_summary()), 2)
        with self.assertRaisesRegex(ValueError, "first"):
            self.catalog.get_summary(strict=True)

    def test_non_dictionary_metadata_is_rejected_in_strict_mode(self):
        self.retrieve.return_value = None
        with self.assertRaisesRegex(ValueError, "first"):
            self.catalog.get_summary(strict=True)

    def test_catalog_failure_propagates(self):
        self.items.side_effect = RuntimeError("Catalog unavailable")
        for strict in (False, True):
            with self.subTest(strict=strict), self.assertRaises(RuntimeError):
                self.catalog.get_summary(strict=strict)
        self.retrieve.assert_not_called()

    def test_rest_summary_defaults_remain_best_effort(self):
        schema = app.openapi()
        for path in ("/v1/catalog/modules/detail", "/v1/catalog/tools/detail"):
            parameters = schema["paths"][path]["get"]["parameters"]
            strict = next(p for p in parameters if p["name"] == "strict")
            self.assertFalse(strict["required"])
            self.assertFalse(strict["schema"]["default"])
