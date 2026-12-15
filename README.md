# Historical Document AI Lite

Historical Document AI Lite is a local-first extraction pipeline. It interprets a client guideline once, lets the user review/correct the resulting generic extraction schema, accepts bulk scans, processes them asynchronously with a configured multimodal provider and streams an XLSX result. No domain or language is hardcoded.

## Requirements and setup

- Python 3.11 or 3.12 (the project venv was created with Python 3.12.10)
- Node.js 20 or newer
- At least one provider key for cloud interpretation and extraction (NVIDIA, Gemini, or Groq)

From PowerShell:

```powershell
cd "C:\Users\Onaiza Khan\OneDrive\Desktop\app yag\AI"
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
Copy-Item .env.example .env
notepad .env
```

Set a provider key in the root `.env` and enable only the provider you intend to use. API keys stay backend-only; the API returns only configured booleans. Do not send confidential client documents to a developer endpoint. Review account/API terms and billing before processing a batch.

Start both local services in one PowerShell command (first run creates/installs the environment and dependencies):

```powershell
.\start.ps1
```

Open the dashboard URL printed by the script (port 5173, or 5174 if 5173 is already occupied). Stop both services with ` .\stop.ps1`. Logs are written under ignored `storage\logs`.

For manual development, start the backend in one PowerShell window:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

Start the frontend in a second window:

```powershell
cd frontend
npm.cmd ci
npm.cmd run dev
```

The frontend dev server is bound to loopback and proxies `/api` to the local FastAPI service. `npm.cmd` avoids PowerShell's script execution policy blocking `npm.ps1`.

## Batch workflow

1. Upload one guideline file (PDF, DOCX, TXT, MD, JSON, or XLSX). Text, tables and structured values are read locally. Scanned PDF pages are included in the cloud interpretation request only after explicit consent.
2. Review and correct the domain-neutral schema, required fields, rules and output column mappings. Guideline interpretation is cached by file checksum and is not repeated for each document.
3. Optionally inspect an XLSX template. Worksheet names, header rows, columns and simple formatting are kept; field-to-column suggestions can be edited before processing.
4. Select up to 2,000 JPG/JPEG/PNG/WEBP/TIFF/PDF files (100 MB per image, 250 MB per PDF, 20 GB per batch). Uploads are streamed file-by-file to local storage, with up to three concurrent transfers and a 10 GB free-space reserve. SHA-256 checks skip already-uploaded source files when resuming a batch. PDFs and multipage TIFFs become independently tracked pages while originals remain stored.
5. Follow batch and per-page status, cancel queued work or retry failed items. Completed records are persisted immediately and can be downloaded while the batch is still running.

Document images are sent to the selected provider as private base64 data (or inline binary through Google's SDK); no public image URLs are created. Source content is treated as untrusted data. Responses are checked against dynamically generated Pydantic models, required missing fields trigger selective fallback handling, and unresolved records are retained with issue details. Records and evidence snippets include source filename and page internally. AI output is marked **Unverified**; the app makes no human-verification claim.

## Provider and resource configuration

Copy `.env.example` to `backend/.env`; place secrets there and restart the backend. NVIDIA uses `https://integrate.api.nvidia.com/v1`; Gemini uses Google's official `google-genai` SDK; Groq uses `https://api.groq.com/openai/v1`. Gemini and Groq are disabled until explicitly enabled. Confirm model access, account billing, and data terms first. `AI_PROVIDER=auto` selects the first enabled provider with a key in `AI_PROVIDER_ORDER`. `AI_PRIMARY_MODEL=provider:model-id` pins an explicit candidate. Model candidates and enabled state appear in settings, but configured credentials are not represented as endpoint-verified access.

Primary processing sends one page to one selected vision model. Automatic fallback is off by default. If explicitly enabled, it may invoke the configured NVIDIA fallback only after a retriable primary failure or invalid/unresolved output; quota, authentication, permission and missing-model failures do not trigger a second provider call. Provider throttling pauses work while preserving completed records. Retry-After and bounded exponential backoff with jitter apply to transient errors. Requests per minute, request timeout, retry count, semaphore concurrency, batch file and byte ceilings, image dimension/pixel ceilings, and token limits are configurable. RPM controls are application-local; daily and token quotas are not independently enforced because provider account limits vary and are not exposed consistently. Usage and latency are stored only when returned by providers.

The settings panel exposes provider/model candidates and usage from responses. A configured key means only that a value exists locally; use the explicit text connection test and synthetic image smoke tests to verify access. The provider panel does not claim live quota availability unless a provider returns it (currently no adapter exposes such a quota endpoint).

Before interpreting guidelines or starting a batch, the UI requires confirmation that data may be sent to the enabled cloud provider and that the material is public or synthetic with no confidential or sensitive personal data. API routes enforce consent as well. Never use this prototype to transmit confidential client archives. Gemini's unpaid tier may use submitted content to improve Google products; free-tier eligibility is project-specific and is not assumed. Groq's current Qwen vision model lists paid per-token pricing, so do not assume free use. NVIDIA developer trial access has its own restricted terms. Explicitly inspect current provider terms and billing before enabling any provider.

Treat NVIDIA-hosted developer/API Catalog endpoints as evaluation services, not an approved confidential-data processor. NVIDIA's API Trial terms limit trial access to internal testing/evaluation, require a separate subscription for production, and prohibit input that contains confidential or sensitive data (including personal data unless an API service expressly permits it). Ordinary API sessions are described as not stored after the session, subject to stated exceptions and security/fraud logging; verify current per-model terms before each evaluation. Do not submit client or sensitive historical records to the trial endpoint. See [NVIDIA API Trial Terms](https://assets.ngc.nvidia.com/products/api-catalog/legal/NVIDIA%20API%20Trial%20Terms%20of%20Service.pdf) and [NVIDIA Terms of Use](https://developer.nvidia.com/legal/terms).

The local API also exposes `/api/provider/test` and consent-gated `/api/provider/test-image` for explicit connection checks. The image test accepts synthetic/public test material only and costs API usage when authenticated.

## Data, security, licensing

The database is `storage/app.sqlite3`; originals and rendered pages live under `storage/batches/<batch-id>/`. They are excluded from Git. Generated workbooks are streamed to the browser and are not retained as files. SQLite stores extraction records and token usage. Keep the workspace backed up if you want batch resumption after restart.

## Large client guidelines

Guidelines are capped at 500 MB, Excel templates at 100 MB. Guideline uploads are written in chunks to `storage/tmp_uploads`; a checksum-keyed original is preserved in `storage/guidelines/originals`. XLSX worksheets and shared strings are read with bounded XML parsing. ZIP expansion defaults to 4 GB, XML parts to 512 MB, text to 500,000 characters, and embedded examples to 40 images / 20 MB each / 250 MB total. Unsafe archive paths, encryption, duplicates, extreme compression ratios, malformed packages, oversized pixels and insufficient disk reserve are rejected. Adjust these limits in `.env` only when the machine has enough storage and memory.

Text is split into bounded interpretation requests and merged into one generic schema; visual examples are sent individually with nearby worksheet text. A checksum plus interpretation-version cache avoids repeating provider calls. The dashboard shows upload and processing stages and supports cancellation. The full original workbook is never uploaded to an AI provider. Cloud interpretation still requires the in-app explicit consent and must only be used for public/synthetic or otherwise authorized, non-confidential data. XLSX comments, custom XML and drawing text-box contents are currently reported as inspection warnings and should be checked in the preserved original.

XLSX templates with formulas or external workbook links are rejected; external hyperlinks are removed. AI/user strings beginning with formula trigger characters are escaped before writing. The generated workbook is authored with openpyxl and preserves Unicode, historical date text, and string identifiers such as values with leading zeroes. Template sheets, headers and supported cell styling are retained.

PyMuPDF is used for PDF text extraction and page rendering. Review its AGPL/commercial licensing terms before distributing or commercially deploying the app. Other package and model/API licenses also apply.

## Tests and known limits

Run backend checks from the project root:

```powershell
.\.venv\Scripts\python.exe -m pytest backend\tests -q
```

Build the frontend with `cd frontend; npm.cmd ci; npm.cmd run build`.

To reproduce the no-inference local ingestion benchmark:

```powershell
.\.venv\Scripts\python.exe benchmarks\fixtures\generate_synthetic_suite.py
.\.venv\Scripts\python.exe benchmarks\run_bulk_ingestion.py
.\.venv\Scripts\python.exe benchmarks\create_sample_workbook.py
```

The synthetic fixture manifest contains invented multilingual expected values, script-font imitations (not genuine handwriting), a low-contrast image, and a two-record page. Bulk measurements keep the inference worker paused and make zero provider calls. They measure local validation, decoding, file writes and SQLite enqueueing only; they do not predict real model accuracy or API throughput.

The worker handles records independently per image/page. It supports multiple extracted records from one image and nested/repeating JSON fields, but does not yet link a logical record spread over multiple unrelated images. There is no handwriting deskew/crop review UI. User-uploaded files can be reselected after interruption; already-uploaded files are filtered by checksum, but partial bytes for the currently interrupted file must be sent again. In-flight provider calls finish before cancellation takes effect. Application access is intended for a single local user on loopback and does not implement multi-user login.
