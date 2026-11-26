# OAI-PMH development endpoint

The public `/oai` endpoint provides real module and tool `GetRecord` responses.
It uses `oaipmh`, supports GET and form-encoded POST, and requires no credentials.
`GetRecord` returns catalog metadata through `ai4-metadata` for identifiers
`oai:ai4eosc.eu:module:<name>` and `oai:ai4eosc.eu:tool:<name>`. `ListSets`
advertises the real `modules` and `tools` sets. `ListIdentifiers` and `ListRecords`
still serve static examples. This is a partial development integration:
`Identify` describes the configured repository. `ListMetadataFormats` advertises the common dynamically generated
formats and checks optional identifiers against the real catalogs. The remaining
list verbs still use the demonstration repository.

```bash
uvicorn ai4papi.main:app --reload --port 8080 --lifespan off
curl 'http://127.0.0.1:8080/oai?verb=Identify'
curl 'http://127.0.0.1:8080/oai?verb=ListSets'
curl 'http://127.0.0.1:8080/oai?verb=ListRecords&metadataPrefix=oai_dc&set=default'
```

Identifiers use `oai:ai4eosc.eu:module:<name>` and `oai:ai4eosc.eu:tool:<name>`.
Real GetRecord records belong to `modules` or `tools`; the static demonstration
records still belong to `default`, their dates are fixed example values, and
deletion tracking is disabled. The page size is two. To continue, send only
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
`oaidc.generate_mapping(from_metadata=...)`; no JSON file is read by the mapper.

Activate the PAPI virtual environment and install the verified development
converter for this experiment:

```bash
python -m pip install --force-reinstall --no-deps \
  'ai4-metadata @ git+https://github.com/ai4os/ai4-metadata.git@29e835829136262455d0fef136bee6c7e65ec221'
python examples/oai_convert_module.py
```

The development branch still reports version 2.4.2, so `--force-reinstall` is
needed to replace the published package of the same version. The project's
general dependency in `pyproject.toml` remains unchanged. Mapper discovery has
only been adjusted to resolve the profile `oai_dc` to its module `oaidc`; this
does not add XML conversion to the REST catalog endpoints. PAPI may warn that
the newly discovered `xml` format has no REST Accept-type mapping yet.

Review the two outputs:

```bash
cat /tmp/papi-oai-conversion/dogs-breed-detector.json
cat /tmp/papi-oai-conversion/dogs-breed-detector.oai_dc.xml
```

Use `--output-dir /another/directory` to choose a different output directory.
Both artifacts are written only after retrieval, conversion and serialization
succeed. Errors return a nonzero exit status with a message; PAPI's invalid
metadata placeholders are rejected. Existing files are not replaced on a
retrieval or conversion failure, so files from an earlier run may remain.

Development-mode dates currently supplied by PAPI are mock 1970 values. The
example preserves those values and does not calculate OAI header datestamps.
No database, new cache, or persistent identifier tracking is introduced.
The example remains independently runnable; its shared conversion function
now lives in `ai4papi/oai/conversion.py` and is also used by the real GetRecord.

Run the conversion tests and the static endpoint tests:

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
record. GetRecord no longer falls back to static examples. The static list verbs,
their `default` membership, pagination, and fixed example dates are unchanged
in this step.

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
Invalid configuration raises a descriptive error; demonstration values are
never substituted. Quote the timestamp to keep it a YAML string.

The date is a conservative lower bound on record datestamps, not the service
creation date or a calculated catalog minimum. It must remain no later than
any datestamp exposed by the repository, including development dates.
`Identify` does not enumerate catalogs, fetch GitHub data, convert metadata,
or create the demonstration provider.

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

`OAIRepository` in `repository.py` owns the repository interface without static
inheritance. Real retrieval remains in `getrecord.py`; `server.py` constructs
the server and registers XML serialization. The remaining list verbs
(`ListIdentifiers` and `ListRecords`) explicitly delegate to a lazily created
`StaticRepository`. Their serializer, page size, and router token validation
still depend on the demonstration code and will migrate when those verbs are
implemented.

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
produce HTTP 503 with `Retry-After: 60`, never a demonstration response.
The pending static list verbs and their pagination are unchanged.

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
without consulting PAPI, GitHub, or the converter, and without creating the
demonstration provider. There are no set descriptions and no resumption token
because the list is short and fixed. The same association decides the `<setSpec>`
elements of real GetRecord headers, so a module announces `modules` and a tool
announces `tools`, including when a module and a tool share the same name.

Known pilot limitation: the static demonstration listings (`ListIdentifiers`,
`ListRecords`) and their resumption tokens still use `default`, which is no
longer advertised by `ListSets`. Their migration to `Modules.get_items()` and
`Tools.get_items()` (both catalogs when no `set` is given, reusing PAPI caches
and `get_metadata(name)`) happens when those verbs are implemented.

```bash
curl 'http://127.0.0.1:8080/oai?verb=ListSets'
curl 'http://127.0.0.1:8080/oai' --data-urlencode 'verb=ListSets'
python -m unittest discover -s tests/unit -p 'test_oai*.py' -v
```

Extra arguments produce `badArgument`, repeated arguments produce
`badArgument`, and any `resumptionToken` produces `badResumptionToken`.
