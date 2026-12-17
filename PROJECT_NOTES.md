# Project Description Note — Historical Document AI Lite

This note is written so that another AI or a new developer can understand the project quickly. Read it before changing code. See `REDESIGN_REPORT.md` for the December 2026 guidelines-first redesign.

## 1. What the app does

The app extracts records from scans of historical documents (JPG, PNG, WEBP, TIFF, PDF) into the exact columns of a reference Excel workbook.

There is **one workflow** (the legacy "Advanced guideline tools" workflow was removed):

1. **Project setup (local only).** The user creates a project from a name, up to 3 guideline files (XLSX, PDF, DOCX, ODT, PPTX, TXT, MD, JSON, YAML, XML, CSV, HTML, RTF, images) and one reference XLSX. `projects.prepare` reads everything locally with `documents.py`, `guidelines.py` and `compiler.py`. It builds a complete `ExtractionSpec` (fields, types, formats, zero-pad width, allowed values, min/max, regex, examples, rules, continuation/duplicate policy, evidence rules) plus the Excel column map, suggests column mappings and stores `guideline_digest` = SHA-256 of normalized guideline text, reference workbook structure and reference file SHA-256. Cache key = `(guideline_digest, compiler_version, reference_workbook_digest)`. The compiled guide is cached under `storage/projects/<compiler-version>/spec-<digest>.json`; guideline table constraints are parsed into field attributes.
2. **Field Spec Review.** The user reviews the project panel (`Projects.tsx`): fields/mappings, warnings, continuation type, shared record key, duplicate policy and extra instructions. Embedded examples can be viewed locally only. No cloud call happens here.
3. **Approve (guidelines-as-code).** Approval validates `projects.extraction_spec`, freezes the spec, writes an immutable project version and stores the deterministic compiled rule table at `storage/projects/<compiler-version>/<digest>/validators.json` (plus `spec.json`). `rules.py` executes that rule table on every model response.
4. **Extraction.** The user starts a batch (`projects.launch`), uploads images (`/api/batches/{id}/uploads`), and workers process pages. The per-page prompt lists fields in workbook column order with the workbook header text and compiled constraints. Cloud vision models receive only that field list, the rule text and the page image. Only providers with keys in `.env` are eligible. Every call goes through `router.call`, token reservation/reconciliation and the `requests` ledger. A failed, slow, erroring, invalid or rate-limited call fails over to another configured provider/model in the same document attempt.
5. **Quota handling.** Provider-specific rate/quota/billing errors are parsed, a cooldown and a `quota_events` row are recorded, the batch follows `QUOTA_EXHAUSTION_POLICY` (`failover` default, `pause`, `wait`), the UI shows a quota modal/banner naming the provider and the takeover provider, and remaining images stay queued or resumable. The batch pauses only when all configured providers are unavailable.
6. **Export.** The user exports the XLSX in the template layout (`project_export.render`, loads the original reference workbook). Partial exports use the same template/column map, contain completed rows only, and include a `__meta` sheet (`partial: true`, status, total pages, rows) plus `partial` in the filename. Issues CSV lists each unresolved cell with batch id, document id, source filename, page, field id, column letter + header, reason code, raw model value (debug only, never in the workbook).

### Project P14_042 / Series 63448 (guidelines-as-code extension)

`backend/app/p14_042.py` (data in `backend/app/p14_042_data.json`) is detected locally when the uploaded guideline text contains the P14_042 / 63448 markers and the canonical field map. It does not hard-code projects: detection runs on the uploaded text, and any other guideline keeps the generic compiler. The consolidated PDF wins over `Keywords.pdf` (Baptism -> Event Type `Birth`, Burial -> Event Type `Death`; the subtype stays in review metadata only and is never a workbook column).

- **Rules:** image-level `DocType` vs record-level `Event Type`, non-data DocTypes (`Content`, `UNKNOWN`, `HWR Fail` are temporary and rejected; `DoNotKey` calls use Appendix A 1869 prefixes), Notes codes `ID/N/J/A/D/O`, name/role rules (prefix/given/surname/suffix, declarant substitution, maiden marker, last spouse only), gender M/F with flag for `Mädchen` conflicts, deceased `Y`/blank (never `N`), age as seen, date components as seen (D-M-Y / Y-D-M, French Republican same components, no hours), commune-only places, `Header Language` enum `fr/de/du/la` (`nl` -> `du`), and per-scope eligibility (`B`=40, `M`=81, `D`=53, `XM`=76, `XN`=76, `O`=notes only). `rules.enforce_record` calls `p14_042.enforce_record` before the generic rule table; rejected values become null with reasons such as `out_of_scope`, `batch_restricted`, `not_allowed`, `maiden_marker_missing`, `gender_conflict`, `doctype_requires_review`.
- **Batch-restricted fields:** `Mother Maiden Name`, `Header Language` and `Doctype` (the notes column) are keyable only when the batch/series ID starts with `63448.IDX.016/.018/.019/.020/.021/.023/.024` (`is_batch_restricted_eligible(series_id)`), unless the client confirms an exception (`client_exception_confirmed`). Otherwise they are forced null with reason `batch_restricted`.
- **Workbook contract:** the uploaded `excelformat.xlsx` is authoritative. Its 92 headers (`ImageName`, `DocType`, then 90 canonical fields in order) are mapped to stable field ids; output labels, order, styles, widths and freeze pane are preserved by `project_export.render`. Approval requires `series_id` and fails with a clear missing/unexpected list if workbook headers do not match the canonical map. `ImageName` comes from the filename; output is sorted by natural filename then reading order. Restricted and ineligible fields stay blank in the workbook; raw rejected values only appear in the issues CSV.
- **Inputs:** `Approval` and `Launch` accept `series_id` (required before approval for P14_042) and optional `client_exception_confirmed`; both are stored in the immutable project/batch snapshot. The review UI shows all 92 columns with lock icons on the three restricted fields, the scope summary and a Project notes panel. `Launch` can also remap the series ID per batch.
- **Reference files:** fixture PDFs, workbook, dictionary placeholders and the canonical/prefix JSON fixtures live under `projects/P14_042/` and `backend/tests/fixtures/`. The three reference page images were not supplied; `projects/P14_042/reference_images/README.md` records that. Tests: `test_p14_042_compile.py`, `test_p14_042_rules.py`, `test_p14_042_export.py`, `test_p14_042_failover.py`, and opt-in `test_p14_042_fixture_smoke.py` (`RUN_PROJECT_FIXTURE_TESTS=1`).

## 2. Tech stack

- **Backend**: Python 3.11/3.12, FastAPI, Uvicorn, Pydantic v2 + pydantic-settings, aiosqlite (SQLite), openpyxl, Pillow, PyMuPDF, python-docx, defusedxml, httpx, psutil.
- **AI providers**: NVIDIA (OpenAI-compatible chat + separate Nemotron Parse multipart endpoint), Gemini (`google-genai`), Groq (OpenAI-compatible). Adapters in `provider.py` and `ai_engine.py`.
- **Frontend**: React 19, Vite 6, TypeScript 5.8, Tailwind 4, lucide-react, vitest + Testing Library, `@noble/hashes` (SHA-256).
- **Storage**: SQLite at `storage/app.sqlite3`; originals and batches under `storage/`.
- **Launchers**: `start.ps1`, `stop.ps1` (Windows PowerShell). API on 8000–8010, dashboard on 5173/5174.

## 3. Runtime rules

- Single local user, loopback only, no login.
- API keys live only in root `.env` and are read at backend start. **Restart the backend after changing `.env`.** The API returns only booleans/lists, never key values.
- `FREE_TIER_ONLY=true` by default. Every project batch and synthetic check needs explicit consent. Only configured providers are used; there is no hidden default provider.
- `AIEngine.configured_providers()` is the single source of eligible providers (key present + enable flag + adapter). Used by `verified_models()`, `primary_model()`, `fallback_model()`, `_resolve()`, `Router.eligible_models()`.

## 4. Directory and file map

```
backend/app/
  main.py              FastAPI routes; legacy routes return HTTP 410
  config.py            Settings model (env vars and limits incl. quota policy)
  schemas.py           ExtractionSpec / FieldSpec + UnexpectedField
  documents.py         local guideline readers (all formats) + Windows OCR helper
  guidelines.py        bounded XLSX guideline inspector
  compiler.py          local project compilation, column suggestion, checkpoints
  projects.py          versioned project profiles: prepare/approve/launch, digest, inference_spec, validate_evidence
  batches.py           BatchService: schema, uploads, workers, quota policy handler, records, export, status, history
  routing.py           Router: eligible_models, reserve, trip (quota events), finish, routed, Standby, BudgetReached
  capacity.py          rolling RPM/TPM/RPD/TPD windows, Controller (adaptive concurrency)
  ai_engine.py         adapters, configured_providers(), catalog, vision validation
  provider.py          NVIDIAProvider, strict schema helper, retry_delay, ProviderError
  performance.py       read-only counters for the Performance panel
  verification.py      consent-gated synthetic capability probe (vision / parse only)
  project_export.py    renders final XLSX from original reference workbook
  saved_guidelines.py  legacy helpers (no route uses this now)
  read_scans.ps1       local OCR helper

backend/app/rules.py             guidelines-as-code: declarative rule table + pure validator functions
backend/app/project_export.py    renders XLSX into the original reference workbook (layout preserved)

backend/tests/
  test_guideline_rules.py          per-rule pass/fail + in-code enforcement, zero cloud calls at compile
  test_failover_busy_provider.py   busy/429 provider skipped, healthy provider takes over, slow provider when window full
  test_failover_all_three_exhausted.py  all three 429: pause, failure list, provider states, resume after cooldown
  test_export_matches_template.py  merged header, freeze, widths, formats, fill, fixed cells, prompt column order
  test_partial_export.py           partial export marked and completed-only; Issues CSV per unresolved cell
  test_guidelines_local_only.py    zero cloud calls in prepare/approve, spec fields, stable digest
  test_configured_providers_only.py only providers with keys are eligible
  test_quota_exhaustion_policy.py  100 images, limit at 80, pause/wait/failover + resume + partial export
  test_quota_modal_contract.py     GET batch quota object, /quota, resume ack rule, configured providers
  test_extraction_spec_only.py     unexpected field -> unresolved/unexpected_field
  test_projects.py, test_adaptive.py, test_provider.py, test_nvidia_fixture.py, test_multi_provider_smoke.py
  (skipped legacy modules: test_phase2_pipeline, test_guideline_responses, test_saved_guidelines,
   test_delete_saved, test_guidelines, test_acceptance)

frontend/src/
  App.tsx              single project workflow dashboard, quota banner, history, settings, results
  QuotaNotice.tsx      accessible quota modal (alertdialog, focus trap, Escape rules, Resume)
  Projects.tsx         project picker/editor, spec review, approve, local example view
  Performance.tsx      ModelPool + statistics/quota panel
  DeleteSavedItem.tsx  delete confirmation widget for projects
  utils.ts             formatting/filter helpers
  App.test.tsx, QuotaNotice.test.tsx, Projects.test.tsx, Performance.test.tsx,
  DeleteSavedItem.test.tsx, utils.test.ts
```

## 5. Main data flow

1. `POST /api/projects` → `projects.prepare` (local only). Validates name/limits, preserves files by SHA-256, parses guidelines locally, inspects reference workbook, computes digest, compiles spec from cache/pipeline, suggests mappings. Returns `select` if several project codes exist, else `review`.
2. `POST /api/projects/{pid}/approve` → validates `extraction_spec`, freezes version (`status='approved'`).
3. `POST /api/projects/{pid}/start` → `projects.launch`: checks approval, consent, free usage, model limit, models are verified and eligible, series if needed, reference checksum. Stores batch snapshot (`batch_specs`) with `guideline_digest`, inserts `project_batches` and `batches` (with `quota_policy`). Returns `batch_id`.
4. `POST /api/batches/{id}/uploads` (one file per call) + `GET uploaded-checksums` for resume. PDFs/TIFFs split into pages; duplicate sources skipped by SHA-256.
5. Workers (`BatchService.initialize`): take queued page → `inference_spec` (active schema, scoped rules, anonymized example shapes) → `routing.routed` → `router.call` → provider `extract_spec` → validate with dynamic Pydantic model + `validate_evidence`; unknown fields → `UnexpectedField` → `unresolved` with reason `unexpected_field`. Store in `records`, log in `requests`.
6. `GET /api/batches/{id}/workbook` → `project_export.render` or default workbook. `?partial=true` or incomplete batch adds `__meta` sheet and `partial` in the filename.

## 6. Database tables (SQLite, additive `CREATE TABLE IF NOT EXISTS`)

- `project_versions`, `project_version_history`, `project_batches` (see `projects.PROJECT_SQL`).
- `batches(id, spec_id, template_path, template_json, status, total, uploaded_bytes, external_authorized, quota_policy, paused_reason, created_at, updated_at)`. Status values include `queued`, `processing`, `waiting`, `paused`, `paused_quota`, `cancelled`, `complete`, `partial`.
- `batch_specs(batch_id, spec_json)` — immutable snapshot.
- `documents(... status ...)` — statuses: queued, processing, complete, unresolved, failed, cancelled, excluded.
- `records(...)` — extracted rows (`unresolved` flag, `data_json` includes `_unresolved_reason`, `_evidence`, `_provider`, `_model`, `_source_filename`, `_page`).
- `requests(... state, http, tokens, at, reserved_tokens, total_tokens, latency_ms, kind)` — quota ledger and stats (`kind`: project/probe/benchmark/auxiliary).
- `cooldowns(provider, until, strikes, reason)`.
- `quota_events(id, batch_id, provider, model, kind, detail_json, at)` — `kind` = `rate_limited` | `quota_exhausted` | `billing` | `local_window`.
- `routing_wait(batch_id, until, reason)`, `runtime_flags`, `app_settings`, `usage`, `duplicate_sources`.
- `guideline_cache`, `guideline_sections`, `guideline_splits` — kept for old `storage/` data; no longer written by interpretation.

## 7. HTTP API (`backend/app/main.py`)

Settings/providers:
- `GET /api/settings`, `PUT /api/settings`; `GET /api/performance?batch_id=`; `GET /api/providers`; `GET /api/providers/configured` (usable provider names/models, no keys); `GET /api/health`.
- `POST /api/provider/verify`, `/verify-vision` (consent-gated synthetic checks; configured providers only); `POST /api/provider/test`, `/test-image`, `/nemotron-parse/test-image`; `POST /api/provider/resume`.

Projects:
- `GET /api/projects`, `GET /api/projects/{pid}/{version}`, `DELETE /api/projects/{pid}[/{version}]` (`If-Match` revision).
- `POST /api/projects` (multipart: name, guidelines, reference, selected, project_id, version).
- `POST /api/projects/{pid}/approve`, `POST /api/projects/{pid}/start`.
- `GET /api/projects/{pid}/{version}/original/{guideline|reference}`, `/original/guidelines/{index}`, `/visuals/{index}` (local example image only).

Batches:
- `GET /api/batches`, `GET /api/batches/{id}` (includes `paused_reason` and `quota: {active, events, next_resume_at, policy, remaining_eligible_providers, providers}` where `providers` gives the live state per configured provider: ready/busy/cooldown/exhausted), `GET /api/batches/{id}/quota`.
- `POST /api/batches/{id}/pause`, `/resume?budget=&free_usage_confirmed=&acknowledge_quota=`, `/cancel`, `/retry?document_id=`, `/uploads`; `GET /api/batches/{id}/uploaded-checksums`.
- `GET /api/batches/{id}/results`, `/workbook?include_issues=&partial=`, `/issues.csv`, `/documents/{document_id}/image`.

`POST /api/batches/{id}/resume` returns HTTP 409 without `acknowledge_quota=true` when the batch is `paused_quota` and no configured provider is currently available.

Removed legacy routes (HTTP 410 with a pointer to `/api/projects`): `/api/guidelines*`, `/api/templates/inspect`, `POST /api/batches`, `/api/batches/init`, `/api/extract`, `/api/workbook`. `POST /api/projects/{pid}/{version}/visuals/{index}/review` was removed.

## 8. Quota exhaustion and three-provider automatic failover

Configured providers are exactly the subset of `{nvidia, gemini, groq}` with a non-empty key in `.env` and `ENABLE_*`/`GEMINI_ENABLED` true. `config.configured_providers(settings)` computes this once at startup; `AIEngine` stores it, `Router.eligible_models()` filters through it, and `GET /api/providers/configured` returns names, models and `PROVIDER_PRIORITY` (never keys). `PROVIDER_PRIORITY` (default `nvidia,gemini,groq`) breaks equal adaptive scores. A provider without a key is never selected, retried or counted.

- `QUOTA_EXHAUSTION_POLICY` (`failover` default, `pause`, `wait`), `MAX_QUOTA_WAIT_SECONDS` (3600), `MAX_FAILOVER_ATTEMPTS` (3 = one attempt per configured provider), `PROVIDER_MAX_CONCURRENCY` (0 = split `MAX_CONCURRENCY` across configured providers). A batch stores its policy in `batches.quota_policy`.
- **Per-call failover (`routing.routed`):** a call moves to the next eligible model (adaptive score, excluding the just-failed model) when the provider returns 429/402/quota/billing, 5xx, timeout/connection error after its retry budget, malformed/non-JSON/invalid output that is not repaired, a "busy/overloaded/try again later" message, or when the model is in cooldown or its local rolling window has no budget. Each attempt appends `{provider, model, reason}` to the document failure list (`rate_limited`, `quota_exhausted`, `billing`, `server_error`, `timeout_or_connection`, `invalid_output`, `auth_error`, ...). Attempts are bounded by `MAX_FAILOVER_ATTEMPTS`.
- **Busyness penalty (`Router.score`):** the score falls with in-flight calls on the model and on its provider; a model/provider that failed in the last 60 seconds is multiplied by 0.05; recent latency, success and validity still apply. `Router.reserve` enforces the per-provider in-flight cap, so a slow provider cannot take slots from the others. When one provider cools down its slots drop to 0 and the other configured providers continue at full concurrency.
- **Provider error shapes (`ai_engine._quota_error`, `_safe_provider_error`, `Router.trip`):** NVIDIA/OpenAI-compatible (`429`, `insufficient_quota`, `rate_limit_exceeded`, `Retry-After`; Nemotron Parse multipart parsed the same way), Groq (`429`, `rate_limit_exceeded`, tokens/requests per minute/day; Groq Qwen vision may be paid, `FREE_TIER_ONLY` still applies), Gemini (`429`, `RESOURCE_EXHAUSTED`, RPM/RPD/TPM/quota messages). Daily/billing errors give a 24-hour quota cooldown; temporary limits use Retry-After or the rolling window reset; repeated 429/401 scopes to the provider account (`*`-style model-wide cooldown), other 5xx/400/404/422 to the model. `Router.trip` writes `cooldowns` with a reason that includes `rate_limited`/`quota_exhausted`/`billing` and records a `quota_events` row; `Router.reserve` records a `local_window` event when a local rolling window is full.
- **All attempts fail for a document:** the page is never `complete`. If any eligible provider becomes available within `MAX_QUOTA_WAIT_SECONDS`, the page waits/requeues per policy (`_handle_standby`, queue state) with the failure JSON list in `documents.error`. If no provider will be available in time (or all three are exhausted), `AllProvidersUnavailable` marks the page `unresolved` with reason `all_providers_unavailable` in the error JSON list, sets the batch to `paused_quota`, emits an `all_providers_unavailable` event (naming all providers) and keeps the failure list per provider/model/reason. The batch pauses only when all configured providers are exhausted/unavailable.
- `_handle_standby` applies the policy for temporary waits without all-provider exhaustion: `failover` continues on an available lane or pauses; `pause` sets `paused_quota`; `wait` keeps `waiting` with `routing_wait` and auto-wakes, pausing if the wait exceeds `MAX_QUOTA_WAIT_SECONDS`.
- **Resume:** `POST /api/batches/{id}/resume?acknowledge_quota=true` requeues queued pages and pages unresolved with `all_providers_unavailable`; without acknowledgement a `paused_quota` batch with no available provider returns HTTP 409. Already-extracted records stay. Request budget exhaustion (`BudgetReached`) still sets `paused`.
- **Dashboard indicator:** `GET /api/batches/{id}` `quota.providers` gives per-provider live state (`ready`, `busy`, `cooldown` with `until`, `exhausted`) from cooldowns, in-flight calls and recent quota events. The quota modal and banner name the provider that hit the limit and the provider(s) taking over.

## 9. Frontend behaviour

- Single workflow UI: Project → Document images → Start extraction → progress → Records/Export.
- `ProviderStatus` (Dashboard): shows the three configured providers (NVIDIA, Google Gemini, Groq) with live state `ready`, `busy`, `cooldown until HH:MM` or `exhausted`, driven by `GET /api/batches/{id}` quota `providers` and `GET /api/providers/configured`.
- `QuotaNotice` modal: `role="alertdialog"`, focus on first control, Tab trap, Escape dismisses only when the batch is not paused (`paused_quota`); Resume posts `/api/batches/{id}/resume?acknowledge_quota=true`; names the provider that hit the limit (NVIDIA / Google Gemini / Groq) and says which provider(s) took over; explains when all configured providers are exhausted and offers Open settings (note: `.env` changes need backend restart).
- Persistent banner while `batch.quota.active` (shows provider/model/kind, processed, remaining, policy, View details, Resume when paused).
- History tab shows "Quota limit" badge on batches with `paused_quota` or `quota_events > 0`, with Resume button.
- Polling of `GET /api/batches/{id}` every 2.5 s includes the quota object. No websocket.

## 10. Invariants (must not break)

- Approved project versions and batch snapshots are immutable.
- Deleted project version numbers are never reused.
- Source files are identified by SHA-256; duplicates handled by policy.
- AI output is always marked unverified (`verified: false`).
- Confidence, fixtures and model checks never populate field accuracy.
- Validation never guesses; uncertain → `null` with reason; example-mask values rejected if not in evidence; day/month checks do not force Gregorian conversion.
- Only visible image evidence may be used. Unknown model fields are rejected (`unexpected_field`).
- Guidelines-as-code: guideline rules (type, format, zero-pad width, allowed values, min/max, regex, evidence, example mask, continuation key, duplicate policy) are compiled into a deterministic rule table and enforced in code after every model response. The model is never asked to interpret guidelines or choose columns. A rejected value becomes `null` with a machine-readable reason in `_unresolved_reasons`; the raw value stays only in `_raw_values` (debug, never exported) and the record is `unresolved`.
- Excel is the source of truth for output layout: the spec carries sheet, header row, exact header text, column order/letters, per-column format, freeze panes, widths, merged cells and an explicit `field_id -> column_index` map. Export loads the original reference workbook and never renames or reorders columns; approval fails if a mapped field has no matching workbook header.
- No cloud call during guideline interpretation, column suggestion or schema discovery.
- Only providers with keys in `.env` are called; every call needs consent and counts in `requests`.
- Upload limits, free-disk reserve and XLSX safety checks stay enforced.
- Secrets never appear in logs, model names, error bodies or the frontend.
- CORS allows only localhost 5173/5174.

## 11. Environment variables (see `.env.example`)

- Providers: `NVIDIA_API_KEY`, `NVIDIA_*_MODEL`, `NVIDIA_PARSE_URL`, `ENABLE_NVIDIA`; `GEMINI_API_KEY`, `GEMINI_*`, `GEMINI_ENABLED`; `GROQ_API_KEY`, `GROQ_*`, `GROQ_ENABLED`; `AI_PROVIDER=auto`, `AI_PROVIDER_ORDER=nvidia,gemini,groq`, `AI_PRIMARY_MODEL`, `AI_FALLBACK_MODEL`.
- Routing/quotas: `AI_ROUTING_MODE=adaptive_parallel`, `ENABLE_ALL_VERIFIED_MODELS`, `MAX_APPROVED_MODELS=32`, `ADDITIONAL_VISION_MODELS={}`, `FREE_TIER_ONLY=true`, `QUOTA_EXHAUSTION_POLICY=failover`, `MAX_QUOTA_WAIT_SECONDS=3600`, `MAX_FAILOVER_ATTEMPTS=3`, `PROVIDER_PRIORITY=nvidia,gemini,groq`, `PROVIDER_MAX_CONCURRENCY=0`, `TARGET_QUOTA_UTILIZATION=0.90`, `ADAPTIVE_CONCURRENCY=true`, `INITIAL_CONCURRENCY=6`, `QUOTA_LIMITS={}`, `QUOTA_GROUPS={}`, `MODEL_FIELD_ACCURACY={}`, `MODEL_SPECIALIZATIONS={}`.
- Runtime/limits: `REQUEST_TIMEOUT_SECONDS=90`, `MAX_CONCURRENCY=16`, `REQUESTS_PER_MINUTE=20`, `MAX_RETRIES=2`, `ENABLE_FALLBACK_MODEL=true`, `MAX_COMPLETION_TOKENS=8192`, `WORKER_CONCURRENCY=16`, plus upload/guideline limits (`MAX_*`). `GUIDELINE_INTERPRETATION_VERSION` was removed.

## 12. Commands

```
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
npm.cmd ci                        # inside frontend/
.\start.ps1                       # both services; .\start.ps1 -SkipInstall after first run
.\stop.ps1
.\.venv\Scripts\python.exe -m pytest backend\tests -q
cd frontend && npm.cmd test && npm.cmd run build
```

In this workspace the pytest temp directory gave a Windows permission error; `--basetemp=storage/pytest-tmp -p no:cacheprovider` avoids it.

## 13. Known limits

- Single local user; no auth.
- App cannot verify provider billing or provider-wide usage. Local quotas are ceilings. Default combined daily ceiling is about 270 calls.
- Text-only models are not used; guideline interpretation is local only.
- In-flight calls finish before cancel and stay charged to the budget.
- Provider terms matter: do not send confidential client records; NVIDIA trial endpoints are evaluation only; Gemini free tier may use content for product improvement; Groq Qwen vision is paid.
- PyMuPDF is AGPL/commercial licensed.
- Keep `storage/` across moves/upgrades.
- Legacy benchmarks that call the removed cloud guideline interpreter need updating before reuse.

## 14. Rules for future changes

1. Read `REDESIGN_REPORT.md`, related reports and tests before editing.
2. Keep snapshots immutable and project versions frozen on approval.
3. No cloud call for guideline interpretation, column suggestion or schema discovery.
4. Only configured providers (`.env`) may be called; never add a hidden default or unconfigured fallback.
5. New quota paths must record a `quota_events` row, keep failed pages queued, and follow `QUOTA_EXHAUSTION_POLICY`.
6. Use short, plain English in UI text and reports.
