# Large Guideline Ingestion Report

Date: 2026-12-15

## Implemented

- Configurable upload defaults are 500 MB per guideline, 100 MB per Excel template, 100 MB per image, 250 MB per PDF, 2,000 batch files, 20 GB aggregate batch size, three concurrent uploads, and a 10 GB free-disk reserve. Guideline inspection bounds are 100 worksheets, 250 unique embedded image contents, 2,000 image placements, 20 MB per embedded image, and 500 MB total unique embedded media. The image decoder concurrency is capped at two; guideline vision requests default to three concurrent requests. These values are in `.env.example`, backend settings and frontend validation.
- Guideline uploads are streamed to local storage and preserved in `storage/guidelines/originals`. XLSX inspection uses bounded ZIP/XML processing, path and expansion checks, malformed archive protection, disk checks, image verification/dimension limits, and worksheet progress callbacks. Original client workbooks remain unchanged.
- Worksheet names, text, tables, cell formatting, conditional rules, image anchors and nearby text are extracted locally. Repeated image contents are deduplicated while placement associations remain available. Named exclusion-list sheets such as `DoNotKey` are parsed locally, retain Excel zero-padding formats, and are omitted from external guideline text. Ordinary prose about excluded records is no longer treated as a list.
- Interpretation uses bounded semantic text chunks, one selected text model and one selected vision model, a versioned checksum cache, concurrent bounded visual requests, partial-result persistence, quota pause and retry. Explicitly detected project variants require a lightweight user selection before AI interpretation; unrelated candidate identifiers are filtered by requiring a nearby project cue. Conflicting or unresolved interpretation is surfaced in coverage metadata.
- Guideline job polling reports inspection, worksheet reading, instruction extraction, visual analysis, consolidation and ready/error/paused states. Work is off the frontend event loop. Settings do not reveal API keys. No API call was made during this task.
- API credential presence is distinct from successful connection, model availability, image inference, quota exhaustion and authentication failure in the provider status model. Only synthetic/public content should be used for live tests.

## Actual local workbook inspection

The local workbook `Keying Guideline for P14_042 _V1.1.xlsx` was inspected without uploading it or sending its content to any cloud API. Its measured file size is 316.94 MiB. The final bounded-parser pass took 70.63 seconds and reported 34 worksheets, 15,090 worksheet rows, 7,374 non-empty cells, 176,538 raw cell-text characters, 102 unique referenced media files / unique images, 117 placements, 15 repeated placements and 314.38 MiB of unique media. Python `tracemalloc` peak was 156.29 MiB; this is Python-tracked allocation, not total process RSS. The named DoNotKey worksheet contains 1,870 list entries in column B; list values are kept local and excluded before inference. The workbook was not interpreted by AI, and no client data was transmitted.

## Verification

- Backend: `30 passed, 4 skipped` with `.venv\\Scripts\\python.exe -m pytest backend\\tests -q`. The four skips are opt-in provider tests; no network inference was exercised.
- Frontend: `4 passed` with `npm test` from `frontend`.
- Frontend TypeScript check and production bundle: passed with `npm run build` from `frontend`.
- Regression coverage includes 102 embedded visuals, repeated-image placement deduplication, configurable upload/disk limits, versioned cache and source preservation, multi-project detection, structured zero-padded exclusion lists, 92-column template export, multilingual values, section cache recovery after quota pause, and skip-before-inference for excluded filenames.
- Actual workbook measurements are from local parser execution only; they do not establish interpretation quality or live API throughput.

## Remaining limitations

- No NVIDIA, Gemini or Groq endpoint, model availability, authentication, image inference or quota status was live-tested. Existing provider credentials were not printed or used.
- The actual client guideline has not been sent for interpretation. Its extracted rules and visual examples need user authorization before any cloud transmission. Confidential commercial processing remains unapproved by this prototype.
- Local extraction does not yet fully model every possible relationship in complex multi-image sequences, neighboring-page comparisons, drawing text boxes, comments/threaded notes or custom XML. Ambiguities should be checked against the original workbook. Unsupported content is not silently represented as verified AI interpretation.
- The 500 MB and 20 GB caps are code/config validations; a full-size destructive limit test and 10 GB disk exhaustion test were not performed. The Python-tracked memory figure is not process RSS.
- If the backend is already running, restart it to load changed settings and routes. Keep `.env`, `storage`, originals and generated workbooks private and excluded from version control.
