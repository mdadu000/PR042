# Historical Document AI Lite

[17 December 2026: guidelines-first redesign — local guideline compilation, API-key-only extraction, quota modal and policies](REDESIGN_REPORT.md)

[17 December 2026 update with adaptive routing, live measurements and limitations](ADAPTIVE_PROCESSING_REPORT.md)

Use a saved project to extract scans into the exact columns of a reference workbook. Project setup runs locally. Cloud extraction requires authorization and a request budget. See [project recovery and offline verification](PROJECT_VERIFICATION.md) for the tested workflow and its limits.

## Requirements and setup

- Python 3.11 or 3.12 (the project venv was created with Python 3.12.10)
- Node.js 20 or newer
- At least one provider key for cloud interpretation and extraction (NVIDIA, Gemini, or Groq); configure all three for parallel throughput and automatic failover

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

### Built-in P14_042 format

On first startup the app automatically creates the approved **P14_042 / Series 63448** project from the bundled preset in `backend/app/presets/p14_042_profile.json` and the reference/guideline files in `projects/P14_042/`. The project is selected automatically with 92 workbook columns matching `excelformat.xlsx`, series `63448` prefilled and the Appendix A DoNotKey bypass enabled. No guideline upload is required for similar civil-registration image sets; custom guidelines remain optional. The built-in rules cover French word months, numeric day/year conversion, name cleaning, `Header Language=fr` for French records, record scope rules and batch-restricted fields. Always review names, dates and flagged issues before delivering extracted workbooks.

1. Choose a saved version in **Project**. For a new project, provide a name, up to three guideline documents, and a completed example or blank XLSX reference. Supported guideline formats are XLSX, PDF, DOCX, ODT, PPTX, TXT, Markdown, JSON, YAML, XML, CSV, HTML, RTF and common image formats. Text, tables and workbook structure are read locally; scanned PDFs and images use the local Windows OCR language pack. Click **Compile locally**. If prompted, select the project specification and compile again. All selected guidelines are combined; no cloud request is made at setup.
2. Review the warnings, **Review all columns**, and resolve any ambiguous mappings. Column addresses disambiguate repeated labels. Select **Document classification** only for a column intended to hold the class name. When the guideline permits, select the continuation class, shared record key, and duplicate policy. Verify embedded examples in the original or in **View embedded examples**. Embedded examples can be viewed locally; guideline interpretation and column suggestion never use a cloud provider. Enter approved exceptions in **Additional approved instructions**. Select the review checkbox and **Approve project**.
3. Use **Edit configuration** for a new approved version or **Replace project files** to recompile. The batch keeps its original version, reference checksum, approved rules and model list. Preserve the entire `storage` folder, including SQLite, originals and batches, across upgrades and moves. The current browser remembers the selected version.
4. Add scans with **Browse files**, **Choose folder** or drag and drop. Enter the batch identifier if highlighted fields depend on a series. Leave **Classify each image** selected for mixed batches. A known single type narrows type-specific instructions. Set the maximum total provider requests including retries. The initial cap is ten. Confirm permission to send the scans and the availability of free usage on each chosen account before **Start extraction**. Billing cannot be inferred from an API key. Provider-side controls remain essential.
5. Open **Approved vision models**. Select all verified models, clear the selection or choose a subset. Use **Test all configured models** only after confirming available free usage on every configured account. It sends at most one synthetic request per candidate, including separate text and parser tests. **Connection and settings** also offers a single vision test. Text checks never qualify a model for image extraction.
6. **Maximum Free-Tier Performance** is the default. **Balanced Mode** halves the current worker limit and uses 75% of the configured quota target. **Accuracy Priority Mode** increases the weight of measured accuracy and reduces the weight of speed. Disabling intelligent selection spreads assignments by count. Automatic fallback permits another selected model to examine a failed or unresolved page. The approved batch keeps a snapshot of these choices.
7. Expand **Performance and Model Management** for request, quality, capacity and machine counters. **Current batch** shows the ETA, page status and request budget. Temporary quota or service waits resume automatically. A manual stop, cancellation or exhausted request budget requires explicit action. Increase the cap and reconfirm free usage to resume after a cap pause. Use **Stop batch** to pause active work and **Resume batch** to continue from the remaining queued images. In-flight work can finish during a stop. Interrupted calls remain charged to the request budget. If the application is stopped and started again, old active batches are marked paused and are not resumed automatically; open **Batch history** and press **Resume** on any incomplete batch to continue it. Resume interrupted uploads from history with the same project version, series and model list.
7. Download **Draft Excel** and review **Issues CSV** separately. Draft Excel includes every uploaded image: resolved rows keep their extracted values, and unresolved or unfinished rows keep any extracted values with the **ImageName** cell highlighted in red. Export is ordered by natural filename, page and record. A continuation can only supply complementary values to the immediately preceding record. Conflicts appear in review. File copies are identified by SHA-256, not by visual similarity.

### Delete a project or saved guideline

- Select a saved project and click **Delete project** under the file links. For a project with multiple versions, the confirmation defaults to the selected version. Check **Delete all versions** only to remove the entire project.
- Click **Cancel** to keep the selection. Confirmed deletion is permanent in the library. The app retains original files on disk, independent projects, batch snapshots, records and Excel exports. To correct a project's guideline while keeping its history, use **Replace project files**.

## Removed advanced guideline tools

The former **Advanced guideline tools** page (saved guideline library, cloud guideline interpretation jobs, template inspection and legacy batch create/init endpoints) was removed in the December 2026 redesign. Use **Project** for all work. Old endpoints return HTTP 410. See [REDESIGN_REPORT.md](REDESIGN_REPORT.md) and [PROJECT_NOTES.md](PROJECT_NOTES.md).

The app calls cloud models only to extract the already-approved fields from page images, plus consent-gated synthetic capability checks. Only providers with keys in `.env` are used. Restart the backend after editing `.env`. When a provider hits a quota or rate limit, a top-right notification and the provider status show what happened and the batch follows `QUOTA_EXHAUSTION_POLICY` (`failover`, `pause` or `wait`).

### Optional client rules

Use **Advanced schema** to review the rules. Save changes before starting. The default keeps pages separate and flags a response without records for review.

- Select a unique record identifier only if the client explicitly permits combining the last record of one page and the first of the next. This enables ordered uploads. Identical, nonempty string keys can combine complementary values. Conflicts retain both records and appear in Issues. Original page results and evidence remain in SQLite.
- Enable the empty-list option only when a valid empty list means a non-keyable page. The default flags empty results for review. Structured filename exclusions are applied locally before image inference.
- To apply exact client-approved substitutions, set `dictionaries` in the schema JSON, for example `{"event_commune":{"St. Étienne":"Saint-Étienne"}}`. These are local, case-sensitive lookups on top-level strings. The original is retained under `_original_values`. Never use a dictionary to guess illegible information.
- Classification, relationships, date conventions and calendar conversions depend on explicit rules and model interpretation. Review all ambiguities before relying on them. Only optional fields can be left unmapped after confirmation. Use **Draft Excel** to review pending, failed, cancelled or unresolved pages alongside completed records; unresolved image numbers are highlighted in red.

## Provider and resource configuration

The root `.env` holds the backend keys. Existing dashboard settings in SQLite override matching environment defaults. The frontend receives configured flags, model IDs, sanitized diagnostics and usage counters. Keep credentials out of model IDs, quota names, project files and logs. This installation supports one key each for NVIDIA, Gemini and Groq. NVIDIA Parse shares the NVIDIA account. Run one backend process per storage directory.

See [.env.example](.env.example) for the full configuration. The project router uses the approved subset of models passing a synthetic structured extraction check. You can add image-capable IDs through `ADDITIONAL_VISION_MODELS` as a JSON map of provider names to lists. `MAX_APPROVED_MODELS` defaults to 32. An empty selection cannot start a project. GPT-OSS candidates handle text only. Nemotron Parse uses its separate multipart endpoint. The legacy guideline tools retain their provider selectors.

- `AI_ROUTING_MODE=adaptive_parallel` uses availability, latency, recent success and structure validity, outstanding calls, remaining minute and day quotas, document complexity and optional local quality data. `round_robin` is the count-based alternative. `ENABLE_ALL_VERIFIED_MODELS` controls the starting selection. `ENABLE_FALLBACK_MODEL` controls the fallback default.
- `INITIAL_CONCURRENCY=12`, `MAX_CONCURRENCY=16`, `WORKER_CONCURRENCY=16`, `CONCURRENT_UPLOADS=6` and `MAX_CONCURRENT_IMAGE_DECODING=4` set the fast batch defaults. `ADAPTIVE_CONCURRENCY=true` increases capacity after healthy calls and reduces it on errors, latency spikes, CPU, RAM, disk or network pressure. Existing per-provider concurrency and RPM caps still apply.
- `FREE_TIER_ONLY=true` requires free-use confirmation for every new project batch and rejects paid approvals. The app cannot inspect account billing, provider-wide usage or external projects. Check limits and billing before authorizing any uploads or synthetic checks.
- `TARGET_QUOTA_UTILIZATION=0.90` applies to local rolling minute and 24-hour limits. For each provider, set `QUOTA_LIMITS` from the account console. Without overrides the app uses the configured RPM ceilings (20 NVIDIA, 5 Gemini, 5 Groq), 60,000 tokens/minute, 100 requests/day and 500,000 tokens/day per provider. These local safeguards can exceed or fall below actual allowances. At these defaults the combined daily request ceiling is **270 calls** before usage, checks, retries and token limits. A 1,000-image batch will span multiple days unless verified higher quotas are configured.
- Add quota entries for exact `provider:model-id` keys and any shared organization, project or account. `QUOTA_GROUPS` maps a provider or model key to the additional overlapping limits. All must have capacity. Never add accounts to bypass a limit. The following example uses illustrative local caps. Replace them only with confirmed limits.

```dotenv
QUOTA_LIMITS={"nvidia":{"rpm":15,"tpm":60000,"rpd":100,"tpd":500000,"concurrency":4},"archive-org":{"rpm":10,"tpm":50000,"rpd":80,"tpd":300000,"concurrency":3},"nvidia:qwen/qwen4-35b-a3b":{"rpm":6,"tpm":50000,"rpd":50,"tpd":250000,"concurrency":2}}
QUOTA_GROUPS={"nvidia":["archive-org"]}
```

Each reservation includes an estimated prompt and image allowance plus maximum output tokens. The ledger reconciles reported totals. Missing usage keeps its reservation. No local counter can guarantee provider tokenization or exact reset times. Configure `MODEL_FIELD_ACCURACY` with a JSON map of model IDs to fractions only from representative, manually scored labels. `MODEL_SPECIALIZATIONS` maps those IDs to lists of approved document classes. Leave both empty without evidence. Verification fixtures and model confidence do not populate field accuracy.

See the [adaptive processing implementation report](ADAPTIVE_PROCESSING_REPORT.md) for the 100, 1,000 and 2,000-page offline runs, the capped synthetic live run and limitations. Run `.\.venv\Scripts\python.exe benchmarks\adaptive_simulation.py` locally without cloud access. The separate `adaptive_live.py` requires new authorization, free capacity, completed simulations and an unused run directory. It never runs at startup.

Before interpreting guidelines or starting a batch, the UI requires confirmation that data may be sent to the enabled cloud provider and that the material is public or synthetic with no confidential or sensitive personal data. API routes enforce consent as well. Never use this prototype to transmit confidential client archives. Gemini's unpaid tier may use submitted content to improve Google products; free-tier eligibility is project-specific and is not assumed. Groq's current Qwen vision model lists paid per-token pricing, so do not assume free use. NVIDIA developer trial access has its own restricted terms. Explicitly inspect current provider terms and billing before enabling any provider.

Treat NVIDIA-hosted developer/API Catalog endpoints as evaluation services, not an approved confidential-data processor. NVIDIA's API Trial terms limit trial access to internal testing/evaluation, require a separate subscription for production, and prohibit input that contains confidential or sensitive data (including personal data unless an API service expressly permits it). Ordinary API sessions are described as not stored after the session, subject to stated exceptions and security/fraud logging; verify current per-model terms before each evaluation. Do not submit client or sensitive historical records to the trial endpoint. See [NVIDIA API Trial Terms](https://assets.ngc.nvidia.com/products/api-catalog/legal/NVIDIA%20API%20Trial%20Terms%20of%20Service.pdf) and [NVIDIA Terms of Use](https://developer.nvidia.com/legal/terms).

The local API also exposes `/api/provider/test` and consent-gated `/api/provider/test-image` for explicit connection checks. The image test accepts synthetic/public test material only and costs API usage when authenticated.

## Data, security, licensing

The database is `storage/app.sqlite3`; originals and rendered pages live under `storage/batches/<batch-id>/`. They are excluded from Git. Generated workbooks are streamed to the browser and are not retained as files. SQLite stores extraction records and token usage. Keep the workspace backed up if you want batch resumption after restart. Old in-progress work is not resumed automatically at startup; continued from **Batch history** with its **Resume** button.

## Large client guidelines and limits

Guidelines are capped at 500 MB, Excel templates at 100 MB. Guideline uploads are written in chunks to `storage/tmp_uploads`; a checksum-keyed original is preserved in `storage/guidelines/originals`. XLSX worksheets and shared strings are read with bounded XML parsing. ZIP expansion defaults to 4 GB, XML parts to 512 MB, text to 500,000 characters, and embedded examples to 250 unique images, 2,000 placements, 20 MB each and 500 MB total. Unsafe archive paths, encryption, duplicates, extreme compression ratios, malformed packages, oversized pixels and insufficient disk reserve are rejected. Adjust these limits in `.env` only when the machine has enough storage and memory.

Guidelines and the reference workbook are read and compiled locally. The full original guideline or workbook is never uploaded to an AI provider. Standard XLSX comments and drawing text are read locally; check arrow placement, threaded comments, custom XML and any unresolved visuals in the preserved original.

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
