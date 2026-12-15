# Phase 2 Report — Automated Document Extraction and Excel Pipeline

**Date:** 15 December 2026

## Delivered

- Generic guideline ingestion for PDF, DOCX, TXT/MD, JSON, and XLSX. Text, tables, and scanned PDF pages are interpreted once, cached by SHA-256, and shown as an editable extraction specification with required/type/rule/missing-value/language/mapping fields.
- Optional XLSX inspection and worksheet-aware output mappings. Template sheets and supported styles are retained. Formula cells and external workbook links are rejected; formula-like AI values are escaped. Without a template, a workbook is generated from the approved schema.
- Persistent SQLite batches, document/page states, extraction records, and token usage. Original images are stored locally; JPEG/PNG/WEBP, multipage TIFF, and PDF pages are supported. Uploads stream in 1 MiB chunks; aggregate size, free disk, file/page count, checksum duplicates, and image dimensions are bounded.
- Per-file resumable upload sessions: the browser persists the batch ID and compares local file checksums with uploaded checksums, so completed files are skipped after a browser interruption. PDF pages render independently while source PDFs remain stored.
- Async worker queue starts at concurrency 3, recovers queued/processing DB records after restart, records each extraction immediately, and supports progress, cancellation, retry, unresolved records, and partial XLSX downloads.
- Direct multimodal extraction uses the primary configured NVIDIA vision model and a dynamic JSON schema. Pydantic validates nested records; multiple records per image, Unicode, historical dates and string identifiers are retained. Evidence excerpts, source filename and page are stored internally. Results are marked Unverified.
- Automatic fallback is disabled by default (`ENABLE_FALLBACK_MODEL=false`) to prevent an unapproved second-model charge. If enabled, it is called only after invalid structure or required-field failures. There is no other provider routing.

## Verification results

- NVIDIA request compatibility follows the published Qwen reference for `POST /v1/chat/completions`, `image_url` data URLs, `response_format`, and usage fields. The primary model listing documents image input; the configured fallback has a published NIM API reference. See the [Qwen API reference](https://build.nvidia.com/qwen/qwen4-35b-a3b/apireference), [Qwen model card](https://build.nvidia.com/qwen/qwen4-35b-a3b/modelcard), and [Nemotron API reference](https://docs.api.nvidia.com/nim/reference/nvidia-nemotron-3_5-super-vl-120b-a12b-infer).
- Python **3.12.10**; dedicated `.venv` created; all backend dependencies installed from `backend/requirements.txt`.
- `python -m pytest backend\tests -q`: **14 passed, 2 skipped** (3.06 seconds on the final run). Coverage includes schema validation/nested fields, Unicode/historical dates/leading-zero identifiers, guideline cache, multiple records and evidence, invalid JSON/unresolved fallback behavior, duplicate uploads, restart recovery, quota pausing, rate limiting, XLSX generation/reopen, template mapping/styles, formula neutralization/rejection, and local FastAPI lifespan/health.
- `npm.cmd ci`: installed 83 packages; npm audit reported **0 vulnerabilities**. Versions resolved from lockfile: React 19.3.1, Vite 6.4.6, TypeScript 5.8.3, Tailwind 4.3.5.
- `npm.cmd ci`: installed 83 packages, audit found 0 vulnerabilities. `npm.cmd run build`: passed (last build 1.09 seconds; 29 modules transformed).
- Workbook tests save and reopen generated/template XLSX files with openpyxl and check values, sheet retention, formatting, and unsafe string escaping.
- NVIDIA actual image integration tests are opt-in and use only the synthetic fixture. Both were skipped because no NVIDIA API key is configured. No successful model response or extraction quality is claimed. The Phase 1 unauthenticated endpoint probe returned HTTP 401; it does not verify authenticated model behavior.

## Performance and limits

Local offline checks completed in about three seconds for the backend test suite. No real inference throughput or 1,000-file run was measured because no provider key was configured. Worker/provider concurrency is set to 3 and the request rate is configurable; raise limits only after measuring the applicable NVIDIA account quota and reliability. The suite emits one upstream Starlette/AnyIO deprecation warning from its TestClient dependency.

The current pipeline extracts records from each image/page independently. It does not yet link one logical record spread across several separate images. There is no deskew/crop correction interface. A browser interruption requires selecting the same files again; already completed uploads are checksum-skipped, but bytes of the currently interrupted file are uploaded again. An active NVIDIA call may finish before cancellation takes effect. Scanned guideline PDF pages are capped to the first five low-text pages per interpretation request. Multi-user authentication is out of scope; the service is bound to loopback for a single local user.

## Setup and remaining actions

Use the exact PowerShell setup and launch commands in [README.md](README.md). Configure `NVIDIA_API_KEY` in `.env` and verify account billing before model requests. Run the two opt-in synthetic image tests only after key configuration. Review PyMuPDF licensing before distribution or commercial use.
