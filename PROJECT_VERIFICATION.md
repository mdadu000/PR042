# Project recovery and offline verification

[17 December 2026 update with adaptive routing, live measurements and limitations](ADAPTIVE_PROCESSING_REPORT.md)

16 December 2026

This report summarizes offline tests for project setup, recovery and ingestion. No client files, identifiers, database contents, recovered mappings or records are included. Synthetic acceptance runs made zero cloud requests.

## Start and stop

Open PowerShell in the repository root. The installation on this computer already has its dependencies.

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\start.ps1 -SkipInstall
~~~

Use the dashboard URL printed by the launcher. Calling it again while both managed services are healthy returns the existing URL. After a restart of Windows, use the same command. For the first installation on another machine, omit -SkipInstall and see README.md for dependencies and provider setup.

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\stop.ps1
~~~

## Finish setup

1. Select the intended saved project version. Recovery does not require uploading source files or making a provider request.
2. Review warnings, column mappings, classifications and any inferred project boundaries against the authorized source material.
3. Check all output columns and resolve ambiguous or repeated headers. Verify embedded examples and any instructions conveyed only by images.
4. Confirm continuation, duplicate and shared-key behavior against the approved rules. Make corrections before approving the project version.
5. Before extraction, confirm provider authorization, request budget and account usage permissions. A saved synthetic image check does not establish current endpoint availability or billing status.
6. Monitor request counts, page statuses, cooldowns and unresolved results. Review a sample against an authorized reference before considering production use.

## Recovery behavior

Project recovery can reuse locally saved interpretation sections when content hashes and project ownership match. Mixed or unassigned sections are kept out of active project rules, and original checkpoints remain unchanged. Any recovered project stays a review draft until its mappings and image-only instructions are checked.

## Measurements

| Run | Result | Elapsed | External requests | Cloud tokens |
|---|---|---:|---:|---:|
| Windows OCR with a parser for the labeled synthetic form | 6 images, 8 rows, 29 of 32 fields exact | 2.552 s | 0 | 0 |
| 100-file HTTP ingestion | 60,886 bytes, all 100 checksums recovered | 2.468 s | 0 | 0 |
| 2,000-file HTTP ingestion | 1,217,831 bytes, all 2,000 checksums recovered | 44.038 s | 0 | 0 |

The offline OCR score is **90.625%** for four labeled fields per record on six fixed synthetic forms. Manual labels came from benchmarks/fixtures/manifest.json. The benchmark uses the installed Windows OCR engine and a form-specific parser. It is separate from the production vision adapters and does not measure archival handwriting.

Offline tests check header order, worksheet names, supported styles, Unicode, leading zeros, case-sensitive mappings, multiple records, continuation, duplicate handling, exclusion rules and natural filename ordering.

The ingestion runs used three concurrent multipart uploads through FastAPI TestClient with processing paused. Each test recreated the backend service and compared the entire checksum set against the stored manifest. The tests cover file count and recovery with small generated PNGs. They do not measure large transfers, physical power failure or cloud throughput.

Provider retry, cooldown, fallback, cap enforcement and unavailable-provider recovery were tested with simulated adapters. Tests also covered edited versions retaining previous mappings, repeated column labels, synthetic examples, uncertainty flags and cached interpretation of one visual. **67 backend tests passed, 4 live tests skipped, 12 frontend tests passed**. The TypeScript and Vite build passed. The local dashboard was smoke-tested after backend restart, and starting twice returned the same URL.

## Artifacts and repeatable checks

- [Offline OCR results](benchmarks/results/offline_project.json)
- [Ingestion measurements](benchmarks/results/project_ingestion.json)

Generated workbooks and recovery data remain local and are not included. Run the following in the repository root with live test flags unset.

~~~powershell
.\.venv\Scripts\python.exe -m pytest backend/tests -q
.\.venv\Scripts\python.exe benchmarks/project_acceptance.py
.\.venv\Scripts\python.exe benchmarks/project_ingestion.py
Push-Location frontend
npm.cmd run build
npm.cmd test
Pop-Location
~~~

## Limits

- Project setup combines up to three XLSX, PDF, DOCX, ODT, PPTX, TXT, Markdown, JSON, YAML, XML, CSV, HTML, RTF or common image guidelines. Scanned PDFs and images require the local Windows OCR language pack. Multi-project scoping relies on identifiable project headings, column blocks and series IDs. Confirm inferred ownership and visually conveyed exceptions. Dictionary identifiers in the workbook do not supply dictionary contents.
- The compiler treats populated worksheet header sets as output fields. Use an output-only workbook when it contains unrelated populated lookup or notes sheets. Formulas, external links, more than 100 populated output columns, and unsafe workbook sizes are rejected. Complex Excel features unsupported by openpyxl need separate verification. Example rows guide formatting through masked shapes and field combinations. They are never inserted as evidence.
- Automatic duplicate handling detects byte-identical files. Different scans of the same original still need review. The page join requires an approved class or matching key, adjacency and nonconflicting values. Page-level results remain stored separately.
- Local examples and project configuration work offline. The production extraction worker needs an authorized vision provider. Requests in flight at an abrupt shutdown may have reached a provider before the local response was saved. Request reservations count against the cap even when interrupted. Confirm billing controls externally before processing.
