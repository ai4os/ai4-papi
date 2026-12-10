"""Validate catalog continuations and materialize only the requested page."""

import re
from urllib.parse import parse_qsl, unquote

from oaipmh import error
from oaipmh.server import Resumption, decodeResumptionToken, encodeResumptionToken

from ai4papi.oai.formats import METADATA_FORMATS
from ai4papi.oai.sets import COMMON_SETS


PAGE_SIZE = 2


class CatalogResumption(Resumption):
    def handleVerb(self, verb, kw):
        if verb == "ListSets" and "resumptionToken" in kw:
            raise error.BadResumptionTokenError("ListSets has no continuation")
        if verb not in {"ListIdentifiers", "ListRecords"}:
            return super().handleVerb(verb, kw)
        continuation = "resumptionToken" in kw
        cursor = 0
        if continuation:
            try:
                token = kw["resumptionToken"]
                pairs = parse_qsl(
                    unquote(token), keep_blank_values=True, strict_parsing=True
                )
                raw = dict(pairs)
                if len(raw) != len(pairs) or not raw.keys() <= {
                    "metadataPrefix",
                    "set",
                    "from_",
                    "until",
                    "cursor",
                }:
                    raise ValueError("Unexpected or repeated token arguments")
                if raw.get("metadataPrefix") not in METADATA_FORMATS:
                    raise ValueError("Unknown token format")
                if "set" in raw and raw["set"] not in {
                    spec for spec, _ in COMMON_SETS.values()
                }:
                    raise ValueError("Unknown token set")
                for key in ("from_", "until"):
                    if key in raw and not re.fullmatch(
                        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
                        raw[key],
                    ):
                        raise ValueError("Invalid token date")
                kw, cursor = decodeResumptionToken(token)
                if cursor <= 0 or cursor % self._batch_size:
                    raise ValueError("Invalid token cursor")
                if "from_" in kw and "until" in kw and kw["from_"] > kw["until"]:
                    raise ValueError("Inverted token interval")
            except (
                ValueError,
                TypeError,
                error.ErrorBase,
                error.DatestampError,
            ) as exc:
                raise error.BadResumptionTokenError("Invalid resumption token") from exc
        try:
            method = (
                self._server.listIdentifiers
                if verb == "ListIdentifiers"
                else self._server.listRecords
            )
            result = method(**kw)
        except error.NoRecordsMatchError as exc:
            if continuation:
                raise error.BadResumptionTokenError(
                    "Selection no longer exists"
                ) from exc
            raise
        if continuation and cursor >= len(result):
            raise error.BadResumptionTokenError("Cursor is beyond the matching headers")
        end = cursor + self._batch_size
        token = encodeResumptionToken(kw, end) if end < len(result) else None
        return result[cursor:end], token
