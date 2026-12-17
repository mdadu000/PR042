# Final Report — Historical Document AI Lite

[17 December 2026 update with adaptive routing, live measurements and limitations](ADAPTIVE_PROCESSING_REPORT.md)

**Date:** 15 December 2026
**Validation scope:** local pipeline, tests, synthetic intake and startup/shutdown. Cloud inference was not available because no NVIDIA API key is configured.

## Delivery

- Added one-command Windows startup and paired shutdown: ` .\start.ps1` (first run installs Python dependencies and frontend dependencies when missing) and ` .\stop.ps1`. Both services bind to `127.0.0.1`; startup uses port 5173, or 5174 if 5173 is already occupied. Logs and process IDs are kept under ignored `storage\` paths.
- Validated the startup path with ` .\start.ps1 -SkipInstall`: dashboard returned HTTP 200, `/api/health` returned `status=ok` and `api_key_configured=false`, and ` .\stop.ps1` stopped both project processes. PowerShell parsed both scripts successfully.
- Reduced per-image database commits by storing extracted records and document completion in a single transaction. Default non-template Excel exports now use openpyxl write-only rows and stream records from SQLite. Provider client reuse, bounded concurrency, request-rate limiting, guideline checksum caching, and selective fallback remain in place.
- Kept source images at their original dimensions; outgoing image conversion uses lossless PNG optimization. This avoids reducing archival text legibility, though no provider payload or latency comparison could be measured.
- Added a synthetic eight-case multilingual image suite with manually specified expected values: French/Spanish/Italian printed and script-font cases, a degraded low-contrast scan, and a two-record page. Script-font cases are clearly synthetic and do not represent genuine handwriting. The suite and instructions are in [manifest.json](benchmarks/fixtures/manifest.json).
- Created [synthetic_ground_truth.xlsx](benchmarks/results/synthetic_ground_truth.xlsx), containing nine labeled fixture records. Every row is labeled **Ground truth fixture only; not AI output**.
- Added a repeatable bulk-ingestion benchmark. It validates image files, writes them to temporary local storage and enqueues SQLite documents with the inference worker gated closed. It performs no provider requests and removes temporary data at exit.

## Model comparison

Configured candidates remain `qwen/qwen4-35b-a3b` (primary) and `nvidia/nemotron-3.5-super-vl-120b-a12b` (fallback). NVIDIA's current Qwen model card describes image input, and its model API reference uses the OpenAI-compatible `/v1/chat/completions` endpoint. NVIDIA publishes the Nemotron vision model/API reference as well. These documents establish published interface/model references, not authenticated availability for this account. [Qwen model card](https://build.nvidia.com/qwen/qwen4-35b-a3b/modelcard), [NVIDIA chat completions API reference](https://docs.api.nvidia.com/nim/reference/nvidia-nemotron-3_5-super-vl-120b-a12b-infer), [Nemotron vision model/API reference](https://docs.api.nvidia.com/nim/reference/nvidia-nemotron-3_5-super-vl-120b-a12b).

| Requested measure | Primary | Fallback |
|---|---:|---:|
| Field exact/normalized accuracy | Not measured | Not measured |
| Missing/hallucinated values | Not measured | Not measured |
| Record-count correctness | Not measured | Not measured |
| Mean API latency/tokens | Not measured | Not measured |
| API failures/retries | Not measured | Not measured |

No API key is configured. The credential-gated synthetic image tests were skipped (**2 skipped**); no model output, successful request, model ranking, inference speed, token count or quota result is claimed. The expected-value manifest is ready for a small, controlled comparison when credentials and endpoint access are available. The primary model was not selected based on advertised model size or benchmarks.

## Local performance and bulk validation

The ingestion test ran each requested size with synthetic unique PNGs and **zero API calls**. It used this application's image validation, local file writes, page handling and SQLite enqueue path. Each run verified its final document count.

| Files | Local intake time | Intake throughput | Provider calls |
|---:|---:|---:|---:|
| 10 | 0.400 s | 25.03 images/s | 0 |
| 100 | 3.709 s | 26.96 images/s | 0 |
| 500 | 17.582 s | 28.44 images/s | 0 |
| 1,000 | 30.440 s | 32.85 images/s | 0 |

These are local synthetic ingestion measurements on this machine, not extraction throughput. For the same small-image profile, 1,000 files required about **30.4 seconds for local intake alone**. End-to-end time will be longer and cannot be credibly estimated from this result without measured model latency, permitted account rate, retries, image mix and output size. No 1,000-request inference run was launched. API concurrency values 1, 3 and higher were not benchmarked because actual account quotas and model access are unknown.

Results are reproducible with ` .\.venv\Scripts\python.exe benchmarks\run_bulk_ingestion.py`; the captured run is [bulk_ingestion.json](benchmarks/results/bulk_ingestion.json).

## Security and privacy review

- API credentials are read by the backend from `.env`; browser settings expose only whether a key is configured. The `.env`, uploaded documents, generated XLSX files, SQLite data, logs and runtime metadata are ignored by Git.
- Upload handlers restrict file types, names/paths, image dimensions/pixels, aggregate size and page counts; checksum duplicates are skipped. XLSX formulas/external links are rejected, and formula-like extracted strings are escaped. Temporary benchmark files are removed when the script exits. Batch source files persist locally to support resume and currently require manual cleanup from `storage\batches` when no longer needed.
- Extraction and guideline prompts treat document content as untrusted and explicitly prohibit following image-embedded instructions or inferring unseen values. Provider exceptions are converted to bounded, user-safe messages; no key is included in API responses.
- Localhost is the default binding. Startup/shutdown was exercised. Existing recovery tests cover re-queuing interrupted work. Default workbook generation now writes rows without first materializing every extracted record; template workbooks still require the normal editable workbook object model.
- This remains a single-user prototype without authentication, formal retention controls, client-data approval, or confidential-data processing authorization. Do **not** treat it as approved for confidential commercial processing.

NVIDIA's current API Trial terms say trial access is for internal testing/evaluation, not production without a separate subscription; they restrict confidential/sensitive input including personal data unless an API service expressly allows it. Terms describe ordinary session handling plus exceptions for certain services and security/fraud logging. Verify the current per-service agreement before use. [NVIDIA API Trial Terms](https://assets.ngc.nvidia.com/products/api-catalog/legal/NVIDIA%20API%20Trial%20Terms%20of%20Service.pdf), [NVIDIA Terms of Use](https://developer.nvidia.com/legal/terms). Do not transmit client historical records to a trial endpoint.

## Verification results

- Python **3.12.10**, dedicated `.venv`; pinned backend dependencies are in `backend/requirements.txt` (FastAPI 0.115.12, Uvicorn 0.34.2, OpenAI SDK 1.78.1, Pillow 11.2.1, PyMuPDF 1.25.5, python-docx 1.1.2, openpyxl 3.1.5, aiosqlite 0.21.0, pytest 8.3.5).
- Node.js **25.5.0**, npm **11.8.0**. Lockfile resolved React 19.3.1, Vite 6.4.6, TypeScript 5.8.3, Tailwind 4.3.5, Vitest 4.1.12 and Lucide React 1.92.0.
- Backend: `.\.venv\Scripts\python.exe -m pytest backend\tests -q` — **14 passed, 2 skipped**, 2.61s. Skips are live NVIDIA tests. One upstream Starlette/AnyIO deprecation warning remains.
- Frontend: `npm.cmd test -- --run` — **4 passed** across 2 files.
- Production: `npm.cmd run build` — TypeScript check and Vite build passed (2,245 modules, 3.58s). `npm.cmd audit --omit=dev` — **0 vulnerabilities**.
- The production server startup path, local health endpoint, frontend HTTP response and script-driven shutdown were exercised. A real browser screenshot and desktop/laptop visual review remain unavailable: the computer-use runtime did not expose its in-app browser and Windows denied automation access to Chrome. No screenshot is included.

## Complete workflow demonstration

1. Configure `NVIDIA_API_KEY` in a private root `.env`; do not paste it into the frontend or logs. Confirm model permissions and trial/subscription terms first.
2. Run ` .\start.ps1`, open the printed dashboard URL, and select `benchmarks\fixtures\synthetic_guidelines.txt` as the guideline.
3. Select one image or the whole `benchmarks\fixtures` folder. The schema shows `record_id`, `name`, `date`, and `location`; `it_multiple_records.png` expects two separate records.
4. Start automatic processing, watch per-image progress, compare exported records with `manifest.json`, and download the XLSX. The expected values are manually authored ground truth; this report does not claim AI matched them.
5. Stop the backend and frontend with ` .\stop.ps1`.

The cloud-backed steps above are instructions, not a completed live demonstration: no model key is configured. `synthetic_ground_truth.xlsx` is a clearly labeled reference workbook, not a workbook produced by cloud extraction. PyMuPDF's AGPL/commercial licensing must also be reviewed before redistribution or commercial deployment. An optional Gemini provider was not added; with no provider credentials and no need to introduce another data route, it would not improve validation in this phase.

## Setup commands

From the project root in PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
Copy-Item .env.example .env
notepad .env # set NVIDIA_API_KEY locally; never commit .env
.\start.ps1
```

Stop with ` .\stop.ps1`. For frontend checks, run from `frontend`:

```powershell
npm.cmd ci
npm.cmd test -- --run
npm.cmd run build
```
