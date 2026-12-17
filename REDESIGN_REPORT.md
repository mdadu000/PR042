# Redesign Report — Guidelines-First, API-Key-Only Extraction

Date: 17 December 2026

## What changed

The app now has one workflow:

**Project (guidelines + reference XLSX) → local Field Spec Review → Approve → upload images → extract with configured API keys → export XLSX.**

1. **Guidelines are interpreted locally only.** `projects.prepare` uses the local readers (`documents.py`, `guidelines.py`, `compiler.py`) to build the full `ExtractionSpec`. No provider is called during `prepare` or `approve`. A new `guideline_digest` (SHA-256 of normalized guideline text plus the reference workbook structure) is stored on the profile and on the extraction spec. The compiled spec is cached under `storage/projects/<compiler-version>/spec-<digest>.json`.
2. **Cloud calls are extraction-only.** The only external calls are:
   - page image → structured field values for the already-approved spec, through `router.call` and the `requests` ledger;
   - explicit synthetic capability checks at `/api/provider/verify` and `/api/provider/verify-vision`;
   - the consent-gated synthetic Nemotron Parse test.
   Text-only guideline interpretation methods were removed from the provider adapters (`NVIDIAProvider`, `GoogleGeminiAdapter`, `GroqAdapter`, `AIEngine`). `guideline_prompt` was removed. A "text" capability probe is rejected with HTTP 422.
3. **Model output may only contain spec fields.** Unknown fields in a model reply raise `UnexpectedField`. The page is stored as `unresolved` with reason `unexpected_field`; no invented values are stored.
4. **Only providers with keys in `.env` are used.** New helper `AIEngine.configured_providers()` returns providers that have a key, an enable flag and an adapter, in `AI_PROVIDER_ORDER`. `verified_models()`, `primary_model()`, `fallback_model()`, `_resolve()` and `Router.eligible_models()` use it. There is no hidden default provider and no fallback to an unconfigured key. `GET /api/providers/configured` lists usable names and models without key values.
5. **Quota exhaustion detection and policy.**
   - `Router.trip` records a `quota_events` row (`provider`, `model`, `kind` = `rate_limited` | `quota_exhausted` | `billing`, `detail_json`, `at`) on HTTP 429, HTTP 402 and quota-exhausted errors.
   - `Router.reserve` records a `local_window` event when a local rolling window (RPM/TPM/RPD/TPD) is full during a project batch.
   - New setting `QUOTA_EXHAUSTION_POLICY` (`failover` default, `pause`, `wait`) and `MAX_QUOTA_WAIT_SECONDS` (default 3600, range 60..86400). A batch stores its policy in `batches.quota_policy` at launch; `projects.Launch` accepts an optional `quota_policy`.
   - New batch status `paused_quota` with `batches.paused_reason`.
     - `failover`: keep working with the next configured provider/model. When no eligible model is available, pause as `paused_quota`.
     - `pause`: pause as `paused_quota` on the first quota event.
     - `wait`: wait in `waiting` for the cooldown reset (automatic wake). If the wait would exceed `MAX_QUOTA_WAIT_SECONDS`, pause as `paused_quota`.
   - A page that fails because of a quota limit stays `queued` (never `complete`). Already-extracted records are kept.
   - `POST /api/batches/{id}/resume` accepts `acknowledge_quota=true`. Without it, resume of a `paused_quota` batch is rejected (HTTP 409) when no configured provider is available.
   - `GET /api/batches/{id}` now returns `quota: {active, events, next_resume_at, policy, remaining_eligible_providers}` and `paused_reason`. New endpoint `GET /api/batches/{id}/quota`.
   - Partial export: `GET /api/batches/{id}/workbook?partial=true` still works with completed rows only, and the workbook now has a `__meta` sheet (`partial: true`, `batch_status`, `total_pages`, `rows`) in both the project template path and the default workbook path. The filename still contains `partial`.
6. **Frontend.**
   - New `QuotaNotice.tsx`: accessible `role="alertdialog"` modal (focus trap, Escape works only when the batch is not paused waiting for the user) showing provider, model, reason, processed/remaining counts, next action, policy, and buttons Resume (posts `acknowledge_quota=true`), View details, Dismiss, and Open settings when all configured providers are exhausted.
   - Dashboard shows a persistent quota banner while `quota.active`. History shows a "Quota limit" badge on affected batches and a Resume button for `paused_quota`.
   - `App.tsx` was rewritten for the single project workflow. The Settings dialog states that only configured keys are used and that `.env` changes need a backend restart.
   - `Projects.tsx` no longer has the cloud "Interpret this example" button; embedded examples are still shown locally.
7. **Database (additive only).**
   - `quota_events(id, batch_id, provider, model, kind, detail_json, at)` plus index.
   - `batches.quota_policy`, `batches.paused_reason` added with guarded `ALTER TABLE`.
   - Existing tables (`guideline_cache`, `guideline_sections`, `guideline_splits`) were kept for old `storage/` data but are no longer written during interpretation.

## Removed or deprecated API endpoints

These routes now return HTTP 410 with a short pointer to `/api/projects`:

- `GET/POST /api/guidelines`, `GET/POST/PUT/DELETE /api/guidelines/{...}` (saved guideline library and cloud interpretation jobs).
- `POST /api/templates/inspect`.
- `POST /api/batches` (legacy combined create) and `POST /api/batches/init`.
- `POST /api/extract`, `POST /api/workbook`.
- `POST /api/projects/{pid}/{version}/visuals/{index}/review` was removed (it sent guideline example images to a cloud model).

`BatchService.interpret_guidelines`, `interpret_guidelines_path`, `create_batch` and `initialize_batch` are kept only as stubs that raise `ValueError`. `saved_guidelines.py` remains in the repository for old database helpers but no route uses it.

## Tests

New backend tests:

- `test_guidelines_local_only.py` — prepare/approve makes zero provider calls, no `requests` rows, full spec fields and stable digest.
- `test_configured_providers_only.py` — three keys → exactly NVIDIA/Gemini/Groq models; missing or disabled keys remove a provider; a fake extra provider is never selected; fallback never points to an unconfigured provider.
- `test_quota_exhaustion_policy.py` — parametrized `pause` / `wait` / `failover` with 100 images. `pause`/`wait`: exactly 80 complete, 20 queued, quota event recorded, partial export has 80 rows and `__meta`, resume processes exactly the remaining 20. `failover`: all 100 complete through the second configured model with the event recorded.
- `test_quota_modal_contract.py` — `GET /api/batches/{id}` quota object shape, `/quota` endpoint, 409 resume without acknowledgement, `/api/providers/configured` response.
- `test_extraction_spec_only.py` — a reply with a field outside the spec is stored as `unresolved` with reason `unexpected_field`.

Updated / skipped legacy tests:

- `test_adaptive.py`: removed the `engine.interpret_guidelines` call from the text-model test.
- `test_projects.py`: cloud visual-review test marked `skip` (removed feature).
- `test_phase2_pipeline.py`, `test_guideline_responses.py`, `test_saved_guidelines.py`, `test_delete_saved.py`, `test_guidelines.py`, `test_acceptance.py`: module-level `pytest.skip` with reason "Legacy cloud guideline workflow removed in the guidelines-first redesign." They tested the removed cloud guideline workflow.
- Frontend: `App.test.tsx` rewritten for the single workflow, with a new quota modal/banner test. `QuotaNotice.test.tsx` added. The saved-guideline test in `DeleteSavedItem.test.tsx` was removed. `Projects.test.tsx`, `Performance.test.tsx`, `utils.test.ts` pass unchanged.

## Verification run

- `pytest backend/tests -q` → all pass, 11 skipped (legacy modules and skipped tests).
- `cd frontend && npm test` → 17 passed.
- `cd frontend && npm run build` → TypeScript and Vite build pass.

No live provider call was made in tests. The quota scenarios use synthetic images and a fake provider.

## P14_042 / Series 63448 — source conflicts and workbook authority

- **Conflict resolution:** where `Keywords.pdf` and `P14_042_Consolidated_Extraction_Guidelines.pdf` disagree, the consolidated PDF wins. Baptism is keyed as Event Type `Birth` and Burial as Event Type `Death`; the `baptism` / `burial` subtype is kept in review metadata only, never as an output column and never confused with birth/death dates. A dispatch table (`p14_042.py`) encodes this along with the scope tables, DocType actions, Notes dictionary and Appendix A `DoNotKey` prefixes. Detection runs on the uploaded guideline text (local, zero cloud calls) so no project is hard-coded.
- **Workbook-authoritative rule:** the reference workbook (`excelformat.xlsx`, 92 columns A–CN, Sheet1 row 1) defines column order, spelling and layout. Compiled fields take their workbook header as the output label and a stable canonical field id as the internal/JSON key; approval fails with a missing/unexpected column list when the workbook does not match the 90-field canonical map plus `ImageName` and `DocType`. Export loads the original workbook, writes from row 2, preserves header row, widths, styles and freeze pane, keeps `ImageName` from the source filename in natural filename + reading order, and leaves ineligible (`out_of_scope`) and non-eligible restricted fields (`batch_restricted`) blank. Raw rejected values and reason codes stay in issues CSV only.

## Notes and limits

- Changing `.env` keys requires a backend restart; the UI says so in the quota modal and settings dialog.
- `scripts` (`start.ps1` / `stop.ps1`) were not changed.
- Benchmarks under `benchmarks/` that call the old cloud guideline interpreter need updating before reuse. They are not used at startup.
- README still contains some historical descriptions of the removed Advanced guideline tools section; `PROJECT_NOTES.md` and this report describe the current behaviour.


---

# ADDENDUM — Guidelines-as-Code, Automatic Multi-Provider Failover, Excel-Driven Output

## A. Guidelines as code (choice: Design 2, rule table + interpreter, with the existing dynamic Pydantic model)

I chose **Design 2** from the addendum: a declarative, deterministic rule table executed by a small local interpreter (`backend/app/rules.py`), combined with the existing dynamic Pydantic model from `schemas.py` for structure/types. Reasons:

- The existing compiler already produces structured field attributes; a rule table is easy to diff, cache, inspect and unit-test as pure functions.
- `storage/projects/<compiler-version>/<digest>/validators.json` (written at approval together with `spec.json`) is the compiled runnable spec module: deterministic JSON keyed by `(guideline_digest, compiler_version, reference_workbook_digest)`. `guideline_digest` now includes the reference workbook SHA-256, the workbook structure (headers, formats, sheet, index) and normalized guideline text.
- Pydantic still validates the envelope, aliases (workbook column keys), `_uncertain` and `_evidence`; `rules.enforce_record` runs after every model response.

Rule kinds enforced in code (`backend/app/rules.py`): type, format, zero-pad width, allowed values, min/max (number or string length), regex, evidence (`not_in_evidence` only when the model returned evidence excerpts), example mask (`example_mask_value`), continuation key (`continuation_matches`) and duplicate policy (`duplicate_action`, also applied by the existing batch dedup logic). A rejected value becomes `null`, its machine reason goes into `_unresolved_reasons` as `<field_id>:<reason>` (human text in `_unresolved_reason`), the raw value stays in `_raw_values` for debug only (never exported), and the record is stored `unresolved`. Guideline table columns `Allowed values`, `Min`, `Max`, `Regex`/`Pattern`, `Zero pad`/`Width` are parsed into field attributes by `compiler.compile_guide`.

The model is never asked what columns exist or to interpret guidelines. The per-page prompt (`projects.inference_spec`) lists fields in workbook column order with the workbook header text as label, field id, type, format, zero-pad width, allowed values, min/max, regex and rule text. JSON keys are the spec field ids (unique workbook column keys, including address-qualified keys for duplicate headers); an explicit `column_map` (`field_id -> sheet, column_index, column_letter, header, format, order`) is stored in the spec. Unknown fields are rejected (`unexpected_field`).

## B. Failover order and busyness

- Configured providers: `config.configured_providers(settings)` = providers among `{nvidia, gemini, groq}` with a non-empty key and enabled flag, computed once at startup; `AIEngine` caches it; `Router.eligible_models()` filters by it. `PROVIDER_PRIORITY` (default `nvidia,gemini,groq`) is the tie-breaker for equal adaptive scores.
- `Router.routed` tries up to `MAX_FAILOVER_ATTEMPTS` (default 3) models per document, excluding each just-failed model. Triggers: 429/402/quota/billing, 5xx, timeout/connection, malformed/invalid output, busy/overloaded messages, cooldown, full local window. Attempts are appended as `{provider, model, reason}`.
- If all attempts fail: when an eligible provider becomes available within `MAX_QUOTA_WAIT_SECONDS`, the policy (`_handle_standby`) waits/requeues (`Standby`); otherwise `AllProvidersUnavailable` marks the page `unresolved` with reason `all_providers_unavailable` in the JSON failure list in `documents.error`, pauses the batch as `paused_quota`, and emits an `all_providers_unavailable` quota event. Resume requeues these pages (after cooldown reset or with `acknowledge_quota=true`).
- `Router.score` includes model and provider in-flight busyness; a provider/model that failed in the last 60 s gets a x0.05 penalty; `Router.reserve` skips providers at their in-flight cap (`PROVIDER_MAX_CONCURRENCY`, 0 = `MAX_CONCURRENCY` split across configured providers).
- Provider error parsing: `ai_engine._quota_error` recognizes NVIDIA/OpenAI (`insufficient_quota`, `rate_limit_exceeded`), Groq (`rate_limit_exceeded`, tokens/requests per minute/day) and Gemini (`RESOURCE_EXHAUSTED`, `quota`, RPM/RPD/TPM) terms; daily/billing errors become 24 h quota cooldowns, temporary limits use Retry-After/window reset, provider-wide scopes use the provider account. Cooldown reasons include `rate_limited`, `quota_exhausted` or `billing`, and `quota_events` rows feed the modal/banner.
- `GET /api/batches/{id}` `quota` now also has `providers`: live state per configured provider (`ready`, `busy`, `cooldown` with `until`, `exhausted`). The dashboard `ProviderStatus` component renders it; `QuotaNotice` names the provider that hit the limit and the provider(s) taking over ("Switching to ...").

## C. Excel-driven output

- `compiler.inspect_reference` now also captures `data_start_row`, `freeze`, `column_widths`, `formulas` and per-column `letter` alongside headers (exact text, whitespace and case), header row, merged ranges, tables, sample number formats, styles and example shapes. `projects.extraction_spec` stores `column_map`, `sheets_layout` and per-field `field_id`, `header`, `sheet`, `column_index`, `column_letter`.
- `project_export.render` loads the original template, validates the header row is unchanged, clears only mapped table columns below the header (preserving template formulas and fixed cells outside the table columns), writes records from the detected data-start row with template styles/formats/row heights, and keeps merged cells, frozen panes, widths, styles, fills, fonts and borders. Approval fails if a mapped field has no matching workbook header; columns are never renamed or reordered.
- Extraction prompt is built from the workbook column map in workbook column order (section A).
- Partial export `GET /api/batches/{id}/workbook?partial=true` uses the same template/column map, filters out unresolved rows (completed records only), adds the `__meta` sheet (`partial: true`, `batch_status`, `total_pages`, `rows`) and the filename contains `partial` (existing behaviour).
- `GET /api/batches/{id}/issues.csv` now has one row per unresolved cell: `Batch ID, Document ID, Source filename, Page, Field ID, Workbook column, Reason code, Issue, Raw model value, Unverified record`. Raw model values are exported only in this debug CSV, never in the workbook.

## D. Tests added/updated for the addendum

- `backend/tests/test_guideline_rules.py` — pass/fail per rule kind (type, format, zero-pad, allowed values, min/max, regex, evidence, example-mask, continuation key, duplicate policy), pure rule-table enforcement, and an end-to-end compile/approve/extract test proving zero provider calls during compilation, cached `validators.json`/`spec.json`, and in-code rejection of bad values with raw debug values kept out of the workbook.
- `test_configured_providers_only.py` — extended with `config.configured_providers()` and `PROVIDER_PRIORITY` order; still proves fake fourth provider never becomes eligible.
- `test_failover_busy_provider.py` — provider A always 429, B healthy with a small daily window, C slow; B takes calls until its window is full, then C; A skipped while in cooldown; all documents complete.
- `test_failover_all_three_exhausted.py` — NVIDIA, Gemini and Groq all 429 quota: pages unresolved with JSON failure lists and `all_providers_unavailable`, batch `paused_quota`, provider states `exhausted`, `remaining_eligible_providers: []`, events name all three, resume after cooldown completes all pages.
- `test_export_matches_template.py` — synthetic template with merged title, bold/filled headers, zero-pad and date formats, column widths, frozen pane, row fill and a fixed cell outside the table: export preserves all, values in correct cells, prompt uses header labels in workbook column order.
- `test_partial_export.py` — partial export has `__meta`, completed rows only; full export keeps unresolved row with null values and no raw debug data; Issues CSV header/columns and a `zero_pad_mismatch` cell row with batch/document/source/page/column/raw value.
- Updated `test_projects.py` (row id "001" so it satisfies the new zero-pad rule), `test_quota_exhaustion_policy.py` (remaining pages may be `queued` or resumable `unresolved`), `test_quota_modal_contract.py` (quota `providers` key, provider event + `all_providers_unavailable` event), `test_configured_providers_only.py` (config function).
- Frontend: `QuotaNotice.test.tsx` extended (provider names + takeover sentence), new `ProviderStatus.tsx` + `ProviderStatus.test.tsx`, `App.test.tsx` updated for `/api/providers/configured` and the live provider indicator.

## E. Checks

- `pytest backend/tests -q` → 67 passed, 11 skipped.
- `cd frontend && npm test` → 20 passed (7 files).
- `cd frontend && npm run build` → passes.
- No live provider call was made. UI was not viewed in a browser. `start.ps1`/`stop.ps1` were not changed or rerun.
