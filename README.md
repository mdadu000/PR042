# Historical Document AI Lite

Use a saved project to extract scans into the exact columns of a reference workbook. Project setup runs locally. Cloud extraction requires authorization and a request budget. See [project recovery and offline verification](PROJECT_VERIFICATION.md) for the tested workflow and its limits.

## Requirements and setup

- Python 3.11 or 3.12 (the project venv was created with Python 3.12.10)
- Node.js 20 or newer
- At least one provider key for cloud interpretation and extraction (NVIDIA, Gemini, or Groq)

From PowerShell at the repository root:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

Set a provider key in the root `.env` and enable only the provider you intend to use. API keys stay backend-only; the API returns only configured booleans. Do not send confidential client documents to a developer endpoint. Review account/API terms and billing before processing a batch.

Start both local services in one PowerShell command (first run creates/installs the environment and dependencies):

```powershell
.\start.ps1
```

Open the dashboard URL printed by the script (port 5173, or 5174 if 5173 is already occupied). Stop both services with `.\stop.ps1`. Wait for running work to finish first. The startup script selects the first available API port from 8000 through 8010, configures the Vite proxy, and checks API health through the dashboard proxy. Logs are written under ignored `storage\logs`.

To restart after changing backend code, wait for running work to finish, run `.\stop.ps1` and then `.\start.ps1 -SkipInstall`. The launcher checks for a running instance. It no longer patches source files during startup.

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

## Project workflow

1. Choose a saved version in **Project**. For a new project, provide a name, guidelines (XLSX, extraction JSON, TXT or Markdown), and a completed example or blank XLSX reference. Click **Compile locally**. If prompted, select the project specification and compile again. The second step reads the cached workbook. No cloud request is made at setup.
2. Review the warnings, **Review all columns**, and resolve any ambiguous mappings. Column addresses disambiguate repeated labels. Select **Document classification** only for a column intended to hold the class name. When the guideline permits, select the continuation class, shared record key, and duplicate policy. Verify embedded examples in the original or in **View embedded examples**. The optional interpretation button sends one example and adjacent guideline text to the displayed provider after authorization. Review its suggestions and enter approved exceptions in **Additional approved instructions**. Select the review checkbox and **Approve project**.
3. Use **Edit configuration** for a new approved version or **Replace project files** to recompile. The batch keeps its original version, reference checksum, approved rules and model list. Preserve the entire `storage` folder, including SQLite, originals and batches, across upgrades and moves. The current browser remembers the selected version.
4. Add scans with **Browse files**, **Choose folder** or drag and drop. Enter the batch identifier if highlighted fields depend on a series. Leave **Classify each image** selected for mixed batches. A known single type narrows type-specific instructions. Set the maximum total provider requests including retries. The initial cap is ten. Confirm permission to send the scans and the availability of free usage on each chosen account before **Start extraction**. Billing cannot be inferred from an API key. Provider-side controls remain essential.
5. Project extraction uses the first enabled model with a passing saved image check. Use **Approved vision models** to opt into additional fallback accounts. With no checks, use **Connection and settings** and **Verify a vision model with a synthetic scan** only if authorized. That action sends the bundled synthetic test image externally. A text connection test alone does not validate vision.
6. Monitor processed pages, provider cooldowns, request count and issues. Pause, resume or cancel in **Current batch**. After a cap pause, increase the cap, reconfirm free usage and resume. After a provider pause, wait for cooldown or restore access before **Resume queue**. Successful files are retained. For an interrupted upload open the batch from history, select the same project version, series and model list, reselect the files and use **Resume upload**. In-flight requests can finish during a pause. A hard interruption after dispatch can consume budget even if no response is saved.
7. Download **Completed Excel** or **Partial Excel** and review **Issues CSV** separately. Export is ordered by natural filename, page and record. A continuation can only supply complementary values to the immediately preceding record. Conflicts appear in review. File copies are identified by SHA-256, not by visual similarity.

## Advanced guideline tools

This separate compatibility workflow keeps access to earlier saved guideline-only schemas, PDFs and DOCX. Use **Project** for a reference-driven, budgeted batch. Advanced tools can make live interpretation requests and do not have the project request cap.


1. In **Client instructions**, choose a completed interpretation from **Saved guidelines** or upload one new guideline file (PDF, DOCX, TXT, MD, JSON, or XLSX). Selecting saved rules uses local SQLite only. No file upload or model call is needed to select them. Text, tables and structured values are read locally. PDF guidelines use the text layer. For a scan without selectable text supply an OCR transcript or an XLSX containing examples. Select the relevant project when prompted.
2. Check the filename, project and field list. Completed interpretations appear automatically, including those made before the picker was introduced. Partial section checkpoints cannot be used for extraction. Check any coverage warnings. **Save schema corrections** updates the reusable rules for future batches. Existing batches retain their own snapshots.
3. Choose the XLSX output template and click **Suggest mappings**. Check every required field has a distinct column. Explicitly confirm any optional fields you want to omit. The server checks the saved rule revision, workbook fingerprint and case-sensitive headers before processing. Template changes apply only to the new batch. Without a template the standard workbook uses the saved fields.
4. Select up to 2,000 JPG/JPEG/PNG/WEBP/TIFF/PDF files (100 MB per image, 250 MB per PDF, 20 GB per batch). Uploads are streamed file-by-file to local storage, with up to three concurrent transfers and a 10 GB free-space reserve. SHA-256 checks skip already-uploaded source files when resuming a batch. PDFs and multipage TIFFs become independently tracked pages while originals remain stored.
5. Confirm cloud authorization for eligible documents and click **Start extraction**. Follow page status, cancel queued work or retry failed items. Completed records are persisted immediately and can be downloaded while the batch is still running. **New batch with this guideline** keeps the current rules and resets the document selection and workbook. Earlier results remain in **Batch history**.

Saved guidelines are local to this installation and persist across restarts. Re-uploading a file uses a separate interpretation cache keyed by checksum, project, interpretation version, models and token settings. Reuse the picker to avoid interpretation even when your extraction provider has changed. The provider still receives the applicable rules with each page after authorization. The app validates record keys and types and flags missing required values. Human review is still needed for accuracy and judgment-based rules.

Document images are sent to the selected provider as private base64 data (or inline binary through Google's SDK); no public image URLs are created. Source content is treated as untrusted data. Responses are checked against dynamically generated Pydantic models, required missing fields trigger selective fallback handling, and unresolved records are retained with issue details. Records and evidence snippets include source filename and page internally. AI output is marked **Unverified**; the app makes no human-verification claim.

### Optional client rules

Use **Advanced schema** to review the rules. Save changes before starting. The default keeps pages separate and flags a response without records for review.

- Select a unique record identifier only if the client explicitly permits combining the last record of one page and the first of the next. This enables ordered uploads. Identical, nonempty string keys can combine complementary values. Conflicts retain both records and appear in Issues. Original page results and evidence remain in SQLite.
- Enable the empty-list option only when a valid empty list means a non-keyable page. The default flags empty results for review. Structured filename exclusions are applied locally before image inference.
- To apply exact client-approved substitutions, set `dictionaries` in the schema JSON, for example `{"event_commune":{"St. Étienne":"Saint-Étienne"}}`. These are local, case-sensitive lookups on top-level strings. The original is retained under `_original_values`. Never use a dictionary to guess illegible information.
- Classification, relationships, date conventions and calendar conversions depend on explicit rules and model interpretation. Review all ambiguities before relying on them. Only optional fields can be left unmapped after confirmation. Use **Partial Excel** when pages are pending, failed, cancelled or unresolved.

## Provider and resource configuration

The backend reads the root `.env`. Dashboard choices in SQLite take precedence over corresponding routing defaults. Credentials stay in the environment. Configure Gemini and Groq explicitly before use. Automatic selection prefers candidates with a passing vision test in `storage/provider-checks.jsonl`, then untested enabled candidates in `AI_PROVIDER_ORDER`. Failed vision checks are excluded from automatic selection. A text test alone cannot demonstrate image access. An explicit `provider:model-id` selection pins a model. Restart after refreshing the diagnostic file.

The December acceptance run selected Groq Qwen for pages and embedded examples, GPT-OSS 120B for text and Gemini Flash Lite as an optional fallback. Automatic fallback is off. Each page starts with one model. When separately authorized, a second model may be used for failed, malformed or unresolved output. Quota, access, authentication and missing-model errors do not cross-route. Check the failed page and use **Resume queue** after service or quota recovery.

The global rate and concurrency settings are ceilings. Gemini and Groq also enforce their respective `*_REQUESTS_PER_MINUTE`, `*_MAX_CONCURRENCY` and `*_MAX_TOKENS` settings. These limits apply per running backend. Account token-per-minute, daily and billing limits are determined externally. Responses with usage are recorded in SQLite. Retries and provider failures without usage may not be reflected there.

The settings panel exposes provider/model candidates and usage from responses. A configured key means only that a value exists locally; use the explicit text connection test and synthetic image smoke tests to verify access. The provider panel does not claim live quota availability unless a provider returns it (currently no adapter exposes such a quota endpoint).

Before interpreting guidelines or starting a batch, the UI requires confirmation that data may be sent to the enabled cloud provider and that the material is public or synthetic with no confidential or sensitive personal data. API routes enforce consent as well. Never use this prototype to transmit confidential client archives. Gemini's unpaid tier may use submitted content to improve Google products; free-tier eligibility is project-specific and is not assumed. Groq's current Qwen vision model lists paid per-token pricing, so do not assume free use. NVIDIA developer trial access has its own restricted terms. Explicitly inspect current provider terms and billing before enabling any provider.

Treat NVIDIA-hosted developer/API Catalog endpoints as evaluation services, not an approved confidential-data processor. NVIDIA's API Trial terms limit trial access to internal testing/evaluation, require a separate subscription for production, and prohibit input that contains confidential or sensitive data (including personal data unless an API service expressly permits it). Ordinary API sessions are described as not stored after the session, subject to stated exceptions and security/fraud logging; verify current per-model terms before each evaluation. Do not submit client or sensitive historical records to the trial endpoint. See [NVIDIA API Trial Terms](https://assets.ngc.nvidia.com/products/api-catalog/legal/NVIDIA%20API%20Trial%20Terms%20of%20Service.pdf) and [NVIDIA Terms of Use](https://developer.nvidia.com/legal/terms).

The local API also exposes `/api/provider/test` and consent-gated `/api/provider/test-image` for explicit connection checks. The image test accepts synthetic/public test material only and costs API usage when authenticated.

## Data, security, licensing

The database is `storage/app.sqlite3`; originals and rendered pages live under `storage/batches/<batch-id>/`. They are excluded from Git. Generated workbooks are streamed to the browser and are not retained as files. SQLite stores extraction records and token usage. Keep the workspace backed up if you want batch resumption after restart.

## Large client guidelines in advanced tools

Guidelines are capped at 500 MB, Excel templates at 100 MB. Guideline uploads are written in chunks to `storage/tmp_uploads`; a checksum-keyed original is preserved in `storage/guidelines/originals`. XLSX worksheets and shared strings are read with bounded XML parsing. ZIP expansion defaults to 4 GB, XML parts to 512 MB, text to 500,000 characters, and embedded examples to 250 unique images, 2,000 placements, 20 MB each and 500 MB total. Unsafe archive paths, encryption, duplicates, extreme compression ratios, malformed packages, oversized pixels and insufficient disk reserve are rejected. Adjust these limits in `.env` only when the machine has enough storage and memory.

Text is split into bounded interpretation requests and merged into one generic schema; visual examples are sent individually with nearby worksheet text. Validated parts are saved. After a compact retry, a long malformed or truncated section can be split near a line boundary to a depth of two. Progress and saved parts appear in the job details. The dashboard shows upload and processing stages and supports cancellation. The full original workbook is never uploaded to an AI provider. Cloud interpretation still requires the in-app explicit consent and must only be used for public/synthetic or otherwise authorized, non-confidential data. Standard XLSX comments and drawing text are read separately. Check arrow placement, threaded comments, custom XML and any unresolved visuals in the preserved original.

Guideline requests use `MAX_COMPLETION_TOKENS` (default 8,192). For NVIDIA Qwen4-35B-A3B, the app disables thinking during guideline interpretation to reserve the output budget for JSON. If a response is cut short, empty or invalid, the app asks the same model for a compact answer once when `MAX_RETRIES` is positive. This extra request counts toward provider usage. Only validated sections are saved.

If interpretation pauses, use **Resume from saved sections** to reuse the upload and completed work. The job stays available while the backend is running. After a backend restart, select the same file and project again to reuse the sections saved in SQLite.

XLSX templates with formulas or external workbook links are rejected; external hyperlinks are removed. AI/user strings beginning with formula trigger characters are escaped before writing. The generated workbook is authored with openpyxl and preserves Unicode, historical date text, and string identifiers such as values with leading zeroes. Template sheets, headers and supported cell styling are retained.

PyMuPDF is used for PDF text extraction and page rendering. Review its AGPL/commercial licensing terms before distributing or commercially deploying the app. Other package and model/API licenses also apply.

## Tests and known limits

Run backend checks from the project root:

```powershell
.\.venv\Scripts\python.exe -m pytest backend\tests -q
```

Run `npm.cmd test` and `npm.cmd run build` inside `frontend`. The build includes TypeScript checks.

[Acceptance results and limitations](APPLICATION_ACCEPTANCE_REPORT.md) cover the live tests. With the app running on port 5173 and the local acceptance state still present, re-download and check the synthetic results without new inference.

```powershell
.\.venv\Scripts\python.exe benchmarks\live_acceptance.py --verify "$HOME\Downloads\excelformat.xlsx" --illustrated
```

The explicit `--live` modes of `benchmarks/check_providers.py` and `benchmarks/live_acceptance.py` send synthetic data externally and may incur charges. They are never part of startup.

To reproduce the no-inference local ingestion benchmark:

```powershell
.\.venv\Scripts\python.exe benchmarks\fixtures\generate_synthetic_suite.py
.\.venv\Scripts\python.exe benchmarks\run_bulk_ingestion.py
.\.venv\Scripts\python.exe benchmarks\create_sample_workbook.py
```

The synthetic fixture manifest contains invented multilingual expected values, script-font imitations (not genuine handwriting), a low-contrast image, and a two-record page. Bulk measurements keep the inference worker paused and make zero provider calls. They measure local validation, decoding, file writes and SQLite enqueueing only; they do not predict real model accuracy or API throughput.

The worker supports multiple records per page and nested or repeating JSON fields. The optional adjacent-page rule requires a shared unique identifier. It cannot infer arbitrary links across unrelated scans. There is no handwriting deskew/crop review UI. User-uploaded files can be reselected after interruption; already-uploaded files are filtered by checksum, but partial bytes for the currently interrupted file must be sent again. In-flight provider calls finish before cancellation takes effect. Application access is intended for a single local user on loopback and does not implement multi-user login.
