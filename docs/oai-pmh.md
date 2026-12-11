# OAI-PMH catalog endpoint

The public `/oai` endpoint provides real module and tool `GetRecord` responses.
It uses `oaipmh`, supports GET and form-encoded POST, and requires no credentials.
`GetRecord` returns catalog metadata through `ai4-metadata` for identifiers
`oai:ai4eosc.eu:module:<name>` and `oai:ai4eosc.eu:tool:<name>`. `ListSets`
advertises the `modules` and `tools` sets. `ListIdentifiers` returns real catalog
headers; `ListRecords` retrieves and converts real records page by page.
`Identify` describes the configured repository. `ListMetadataFormats` advertises
the common dynamically generated formats and checks optional identifiers against
the real catalogs. All six verbs now use configuration or real PAPI catalogs.

```bash
uvicorn ai4papi.main:app --reload --port 8080 --lifespan off
curl 'http://127.0.0.1:8080/oai?verb=Identify'
curl 'http://127.0.0.1:8080/oai?verb=ListSets'
curl 'http://127.0.0.1:8080/oai?verb=ListRecords&metadataPrefix=oai_dc&set=modules'
```

Identifiers use `oai:ai4eosc.eu:module:<name>` and `oai:ai4eosc.eu:tool:<name>`.
All records and headers belong to `modules` or `tools`; the former `default`
set is no longer supported. Deletion tracking is disabled. The page size is two. To continue, send only
`verb` and `resumptionToken`, preserving the token with `curl --data-urlencode`.

```bash
python -m unittest discover -s tests/unit -p test_oai.py -v
```

## Convert one real module without changing /oai

This separate example retrieves `dogs-breed-detector` by calling
`Modules.get_metadata()` directly, reusing PAPI's existing retrieval and cache.
It makes a JSON-compatible copy and adds
`identifier: oai:ai4eosc.eu:module:dogs-breed-detector`. The cached dictionary
is not modified. The copy is passed in memory to
`dublin_core.generate_mapping(from_metadata=...)`; no JSON file is read by the mapper.

The converter is bundled in `ai4papi/oai/dublin_core.py`, adapted from
`ai4-metadata` commit `29e835829136262455d0fef136bee6c7e65ec221`
(Apache-2.0). This preserves the verified XML mapping while allowing the
REST catalog to use the profile registry in `ai4-metadata==2.5.0rc1`, as
required by master. No development dependency override is needed.

```bash
python examples/oai_convert_module.py --output-dir ./papi-oai-conversion
```

Review the two outputs:

```bash
cat ./papi-oai-conversion/dogs-breed-detector.json
cat ./papi-oai-conversion/dogs-breed-detector.oai_dc.xml
```

Use `--output-dir ./another/directory` to choose a directory within the current
working directory. Paths that resolve outside it (including symbolic links)
are rejected. Output files must not be symbolic links.
Without this option, the script creates a private, unique temporary directory
and prints the artifact paths. The files remain available after the script exits.
Both artifacts are written only after retrieval, conversion and serialization
succeed. Errors return a nonzero exit status with a message; PAPI's invalid
metadata placeholders are rejected. Existing files are not replaced on a
retrieval or conversion failure, so files from an earlier run may remain.

Development-mode dates currently supplied by PAPI are mock 1970 values. The
example preserves those values and does not calculate OAI header datestamps.
No database, new cache, or persistent identifier tracking is introduced.
The example remains independently runnable; its shared conversion function
now lives in `ai4papi/oai/conversion.py` and is also used by the real GetRecord.

Run the conversion and OAI endpoint tests:

```bash
python -m unittest discover -s tests/unit -p 'test_oai*.py' -v
```

## Real GetRecord for modules and tools

```bash
curl --get 'http://127.0.0.1:8080/oai' \
  --data-urlencode 'verb=GetRecord' \
  --data-urlencode 'metadataPrefix=oai_dc' \
  --data-urlencode 'identifier=oai:ai4eosc.eu:module:dogs-breed-detector'

curl --get 'http://127.0.0.1:8080/oai' \
  --data-urlencode 'verb=GetRecord' \
  --data-urlencode 'metadataPrefix=oai_dc' \
  --data-urlencode 'identifier=oai:ai4eosc.eu:tool:ai4os-ai4life-loader'
```

The identifier selects `Modules.get_metadata(name)` or `Tools.get_metadata(name)`
and reuses their existing retrieval and caches. It calls the same conversion function as the standalone
example, inserts the generated XML as an element under `<metadata>`, and puts
the stable identifier and the common set membership (`modules` for modules,
`tools` for tools) into the OAI header.

The header uses `metadata["dates"]["updated"]` returned by
the selected catalog. PAPI already obtains and caches this value through
`utils.get_github_info()`: it is the repository's `updated_at` converted to
`YYYY-MM-DD`. GetRecord parses that existing date as midnight UTC for the OAI
header. No additional GitHub lookup, date-fetching helper, cache, or storage
is introduced. Existing PAPI retrieval can still contact GitHub on cache misses.

The date describes the repository as a whole, not a release or the latest
metadata-file commit. In development it remains `1970-01-01`, including in the
OAI header. A missing or invalid `dates.updated` fails the request rather than
inventing a date. This remains a provisional timestamp strategy.

A missing module/tool or malformed identifier produces `idDoesNotExist`; unsupported formats produce
`cannotDisseminateFormat`. Retrieval, conversion, or date parsing failures
produce HTTP 503 with `Retry-After: 60`, never a static replacement of the real
record. There is no static fallback for any harvesting verb.

The existing metadata cache key includes both the catalog repository and item
name so a module and a tool with the same name cannot reuse each other's data.
The existing refresh hook invalidates that same key. No new cache is added.

For VS Code breakpoints, follow `OAIRepository.getRecord()`,
`get_record()`, and `convert_metadata()`.


## Identify

`Identify` reads the `oai` block in `etc/main.yaml` through PAPI's existing
`MAIN_CONF` configuration:

```yaml
oai:
  repository_name: AI4EOSC Software Catalog
  admin_emails:
    - ai4eosc-support@listas.csic.es
  earliest_datestamp: "1970-01-01T00:00:00Z"
```

The provider validates a nonempty name, a nonempty list of email addresses,
and a valid UTC timestamp in the exact format shown above when initialized.
Invalid configuration raises a descriptive error; fallback values are never
substituted. Quote the timestamp to keep it a YAML string.

The date is a conservative lower bound on record datestamps, not the service
creation date or a calculated catalog minimum. It must remain no later than
any datestamp exposed by the repository, including development dates.
`Identify` does not enumerate catalogs, fetch GitHub data, convert metadata,
or retrieve any record.

The endpoint URL comes from `request.url_for("harvest")`, so local and HTTPS
installations advertise their own URL. Behind a reverse proxy, configure
Uvicorn's trusted proxy headers and root path for the public deployment.
The protocol is `2.0`, deleted-record support is `no`, and harvesting granularity
is `YYYY-MM-DDThh:mm:ssZ`. PAPI's current daily record dates are expressed at
midnight UTC. Compression and optional descriptions are omitted.

```bash
curl 'http://127.0.0.1:8080/oai?verb=Identify'
curl --data-urlencode 'verb=Identify' 'http://127.0.0.1:8080/oai'
python -m unittest discover -s tests/unit -p 'test_oai*.py' -v
```

`OAIRepository` in `repository.py` owns the repository interface. Real retrieval
remains in `getrecord.py`; `server.py` constructs the server and registers XML
serialization. Both listing verbs use `CatalogResumption`, which reconstructs
and validates their common header selection once per request. ListRecords
materializes only the selected page through `RecordSelection`. No demonstration
provider or static metadata serializer remains.

Identify tests validate responses against the vendored official schema at
`tests/fixtures/oai/OAI-PMH.xsd` (source:
https://www.openarchives.org/OAI/2.0/OAI-PMH.xsd), without network access.


## ListMetadataFormats

All existing modules and tools offer the same dynamically generated formats.
Currently the provider supports only `oai_dc`; `ai4papi/oai/formats.py` declares
its prefix, schema URL, namespace, and XML writer in one shared registry used
for discovery and server serialization. REST metadata profiles are not
implicitly exposed as OAI formats.

Without `identifier`, discovery returns the common list without catalog access.
With `identifier`, the provider resolves the same module/tool syntax as
GetRecord and checks membership using `Modules.get_items()` or
`Tools.get_items()`, reusing PAPI's existing caches. It does not retrieve item
metadata, parse dates, or run conversion. Existing items return the same list;
conversion problems are detected by GetRecord, not discovery.

Malformed and missing identifiers produce `idDoesNotExist`. Catalog exceptions
produce HTTP 503 with `Retry-After: 60`, never a replacement record.

```bash
curl 'http://127.0.0.1:8080/oai?verb=ListMetadataFormats'
curl --get 'http://127.0.0.1:8080/oai' \
  --data-urlencode 'verb=ListMetadataFormats' \
  --data-urlencode 'identifier=oai:ai4eosc.eu:module:dogs-breed-detector'
curl 'http://127.0.0.1:8080/oai' \
  --data-urlencode 'verb=ListMetadataFormats' \
  --data-urlencode 'identifier=oai:ai4eosc.eu:tool:ai4os-ai4life-loader'
```

## ListSets

Two common sets are declared in `ai4papi/oai/sets.py`, one per identifier type:

| setSpec | setName | identifier type |
|---------|---------|-----------------|
| `modules` | AI modules | `module` |
| `tools` | Tools | `tool` |

`OAIRepository.listSets()` returns both sets from this shared association
without consulting PAPI, GitHub, or the converter. There are no set descriptions and no resumption token
because the list is short and fixed. The same association decides the `<setSpec>`
elements of real GetRecord headers, so a module announces `modules` and a tool
announces `tools`, including when a module and a tool share the same name.

Both listing verbs use strict real catalog summaries and the advertised sets.
The former `default` set and its continuation tokens are not supported.

```bash
curl 'http://127.0.0.1:8080/oai?verb=ListSets'
curl 'http://127.0.0.1:8080/oai' --data-urlencode 'verb=ListSets'
python -m unittest discover -s tests/unit -p 'test_oai*.py' -v
```

Extra arguments produce `badArgument`, repeated arguments produce
`badArgument`, and any `resumptionToken` produces `badResumptionToken`.

## Strict catalog summaries

PAPI's `Modules.get_summary(strict=True)` and `Tools.get_summary(strict=True)`
reuse existing summary retrieval and caching, but propagate item retrieval
exceptions and reject PAPI's `invalid metadata` placeholders (or non-dictionary
metadata). Failed strict calls are not cached; successful strict summaries use
cache entries distinct from best-effort summaries.

The default remains `strict=False`: retrieval exceptions are logged to stdout
and the affected items are skipped, while invalid-metadata placeholders retain
the existing REST behavior. The `/v1/catalog/modules/detail` and
`/v1/catalog/tools/detail` endpoints also expose the optional `strict` query
parameter with that default.

Date parsing and OAI header validation remain the OAI consumer's responsibility.
ListIdentifiers uses strict summaries and translates retrieval/invalid-header
failures into retryable HTTP 503 responses.


## ListIdentifiers

`ListIdentifiers` queries `Modules.get_summary(strict=True)` for `set=modules`,
`Tools.get_summary(strict=True)` for `set=tools`, or both without a set filter.
It reuses PAPI's existing summary/metadata caches and never runs the converter.
A cold summary can still retrieve each item's metadata through existing PAPI
code; no extra metadata retrieval is performed after the summary is available.

Each header is built by `ai4papi/oai/headers.py`, also used by GetRecord:
`oai:ai4eosc.eu:<module|tool>:<name>`, the matching set, and `dates.updated`
parsed as midnight UTC from a valid `YYYY-MM-DD` string. Development dates of
`1970-01-01` are preserved. Headers are not marked deleted.

The provider validates `metadataPrefix` against the common format registry,
then sorts matching headers by their full identifier. Date bounds (`from` and
`until`) are inclusive, accept dates or UTC seconds, and must have matching
granularity when both are present. A daily `until` includes the entire day.
Unknown formats produce `cannotDisseminateFormat`; inverted intervals produce
`badArgument`; unknown sets (including `default`) and empty selections produce
`noRecordsMatch`. Failed summaries or invalid names/dates produce HTTP 503 with
`Retry-After: 60`, never silent omissions or demonstration replacements.

Pages currently contain two headers. To continue, send only `verb` and the
returned `resumptionToken`, preserving it with `--data-urlencode`. Continuations
use oaipmh's token encoding/decoding, with validation of format, set, dates,
argument names, duplicate arguments, and a positive aligned in-range cursor.
Malformed, empty, or out-of-range tokens produce `badResumptionToken`; extra
request arguments produce `badArgument`. Retrieval failures during continuation
still produce 503. Each request reconstructs its selection only once.

No persistent snapshots or additional caches are introduced. Replaying a token
is deterministic while catalog summaries remain unchanged. Changes between
requests may shift offsets and cause omissions or duplicates; an empty/shrunken
selection beyond the cursor invalidates the token. Stable snapshots remain a
production follow-up. ListRecords uses the same selection and continuation rules.

```bash
curl 'http://127.0.0.1:8080/oai?verb=ListIdentifiers&metadataPrefix=oai_dc'
curl --get 'http://127.0.0.1:8080/oai' \
  --data-urlencode 'verb=ListIdentifiers' \
  --data-urlencode 'metadataPrefix=oai_dc' \
  --data-urlencode 'set=modules' \
  --data-urlencode 'from=2025-01-01' \
  --data-urlencode 'until=2025-12-31'
curl 'http://127.0.0.1:8080/oai' \
  --data-urlencode 'verb=ListIdentifiers' \
  --data-urlencode 'resumptionToken=<token returned by the previous page>'
```


## Consolidated GetRecord validation

GetRecord retrieves full item metadata via `get_metadata(name)`, preserving the
existing PAPI cache. It validates the shared header before invoking the DC
converter, so a missing or invalid date does not trigger conversion. The name
validator shared by identifier resolution and header generation rejects empty
names, whitespace, colons, and slashes. Invalid requested identifiers produce
`idDoesNotExist` before catalog retrieval; invalid names in a summary cause
ListIdentifiers to fail with 503 instead of omitting them.

Unsupported formats produce `cannotDisseminateFormat` before retrieval. Only
catalog retrieval 404s are treated as missing records; other retrieval errors,
invalid metadata placeholders, invalid dates, and conversion errors return HTTP
503 with `Retry-After: 60`. The mapper works on a copy and never modifies cached
catalog metadata. The OAI identifier and module/tool set remain consistent with
ListIdentifiers. Dates remain repository-level daily timestamps, not
metadata-file modification times.

Tests now validate full GetRecord responses, including the Dublin Core content,
against the official local schemas in `tests/fixtures/oai/`. The shared helper
`tests/unit/oai_xml.py` imports the OAI-PMH and OAI DC schemas together, resolves
all dependencies from local fixtures, and rejects unregistered imports. DTDs,
external entities, and network resolution are disabled. Negative validation
tests cover invalid OAI headers, invalid DC elements/namespaces/content, and
unknown schema imports. Schema validation runs only in tests; request handling
retains its existing XML root/serialization checks without XSD network access.

This step does not add formats, new caches, persistence, or GitHub lookups.
The bundled Dublin Core converter uses the same mapping as the previously
verified development commit. A successful mapping is tested for XSD conformance but does not replace
an editorial check of the field mapping for a harvesting consumer.


## ListRecords

ListRecords uses the exact header selection, date filters, format validation,
set mapping, and identifier ordering of ListIdentifiers. With `set=modules` it
selects modules, with `set=tools` tools, and without a set both catalogs.
`default` is not a supported set.

`RecordSelection` in `ai4papi/oai/records.py` retains the selected headers until
pagination slices the requested page. Only then does it retrieve full metadata
and convert that page's records through the existing GetRecord service. The
summary is used for selection only: complete `get_metadata(name)` data supplies
fields such as `description` and `links` omitted by the summary. PAPI's existing
caches are reused. No record outside the page is retrieved again or converted.
A cold strict summary can still fetch item metadata while constructing the
selection, just as with ListIdentifiers.

Each result contains the same header and DC XML as GetRecord. The retrieved
header must match the selected identifier, datestamp, set membership and deletion
state. Changed headers, disappeared records, invalid metadata/dates, or retrieval
and conversion failures produce HTTP 503 with `Retry-After: 60`. A failure in any
record aborts the entire page; no partial XML page or silently omitted item is
returned. Retry after the catalog/summary caches have been refreshed if a header
mismatch persists.

`CatalogResumption` now handles both listing verbs. The page size remains two,
set/date/format filters survive continuation, and each request reconstructs its
selection once. Bad tokens and cursors outside the current selection produce
`badResumptionToken`; extra continuation arguments produce `badArgument`.
The selection is not a persistent snapshot: catalog changes between requests
can shift offsets, and may cause duplicates or omissions. Stable snapshots and
the development converter dependency remain production follow-ups.

```bash
curl 'http://127.0.0.1:8080/oai?verb=ListRecords&metadataPrefix=oai_dc'
curl --get 'http://127.0.0.1:8080/oai' \
  --data-urlencode 'verb=ListRecords' \
  --data-urlencode 'metadataPrefix=oai_dc' \
  --data-urlencode 'set=tools' \
  --data-urlencode 'from=2025-01-01' \
  --data-urlencode 'until=2025-12-31'
curl 'http://127.0.0.1:8080/oai' \
  --data-urlencode 'verb=ListRecords' \
  --data-urlencode 'resumptionToken=<token returned by the previous page>'
```

Tests validate complete ListRecords documents against the local OAI-PMH/DC
schemas, compare their records with GetRecord and headers with ListIdentifiers,
and check page-only conversion, selection filters, errors, and continuations.

### Static analysis compatibility exceptions

`OAIRepository` implements the `oaipmh` provider interface. The methods
`getRecord`, `listMetadataFormats`, `listSets`, `listRecords`, and
`listIdentifiers`, and the `metadataPrefix` parameters of `getRecord`,
`listRecords`, and `listIdentifiers`, must retain their library-defined names:
`oaipmh` dispatches to them by name and passes protocol parameters by keyword.
The internal helpers use `snake_case`.

In SonarCloud, accept the naming issues on these adapter methods and parameters
as compatibility exceptions, with the justification above. Do not disable
naming rules for the entire file or rename the protocol-facing interface.
