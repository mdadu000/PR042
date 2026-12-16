# Historical Document AI Lite acceptance report

**16 December 2026 · Windows laptop · Asia/Kolkata**

**The live synthetic workflow passed. Client acceptance is pending.** The dashboard and FastAPI service are running locally. Two live runs processed the same six historical-style scans. Each produced eight records, 56 matching extracted values and eight correct filenames in a 92-column format. Both downloads were reopened and checked again after restarting both processes. All AI records remain unverified. No client records or confidential source material are included in this report or the sample outputs.

Provider-specific authorization and confirmation of data eligibility are required before any client interpretation. The application was exercised over real HTTP through Vite. Interactive browser access was unavailable, so a visual dashboard walkthrough still requires user interaction.

## Start and inspect

From the repository root in PowerShell run `.\start.ps1`. The verified URL is [http://127.0.0.1:5173](http://127.0.0.1:5173). [API health](http://127.0.0.1:8000/api/health) and the same endpoint through the Vite proxy returned OK. Use `.\stop.ps1` after work finishes. The startup script reports an occupied API port and tries 5174 if 5173 is occupied. At final verification, ports 8000 and 5173 accepted connections and 5174 did not.

The backend reads the repository-root `.env`. The selected routing settings are saved in SQLite. No credential values were copied to code, logs or this report. I changed the runtime selection to Groq Qwen for vision and Groq GPT-OSS 120B for text, with Gemini Flash Lite available as a fallback. **Automatic fallback is disabled.** No billing settings were changed. The saved provider selection, batch results, template copies, prior section checkpoints and both downloads survived restart. SQLite `quick_check` returned `ok`.

To inspect the successful Groq run, open **Batch history** and select batch `aa021152-85c7-4a82-8ed3-bb2cad98f52d`. The [sample download](outputs/acceptance/Illustrated-register-unverified.xlsx) came from the application's actual workbook endpoint. The [first download](outputs/acceptance/Synthetic-register-unverified.xlsx) contains the same eight records after selective retry.

## Live application runs

The harness opened the dashboard through port 5173, read the proxied settings, submitted an XLSX with two projects, selected `DEMO_102`, and polled the actual job. It inspected the local output template, checked all seven mapping suggestions, saved the confirmed mappings, registered six scans, polled persisted records and downloaded the XLSX attachment. Neither interpretation used the final-spec cache. No test double supplied any result in the live database.

| Step | First run | Second run with an illustrated guideline |
| --- | --- | --- |
| Batch | `7414f55b-e6fa-4b19-ac1b-8881d11434ee` | `aa021152-85c7-4a82-8ed3-bb2cad98f52d` |
| Interpretation | Gemini, 2 text sections, 7.395 s | Groq GPT-OSS 120B, 2 text sections, plus Qwen vision on 1 embedded example, 7.153 s |
| Coverage | Complete for the fixture | 1/1 images analyzed, no conflicting fields. The XLSX drawing warning requires checking shape placement. |
| First pass | 4/6 pages and 5 records after 130.09 s. Two page calls exhausted retries. | 6/6 pages and 8 records in 143.55 s. No failed, cancelled or unresolved pages. |
| Recovery | Retried only the failed French script and Italian two-record pages on Groq after switching the primary. Both succeeded. Total batch wall time about 171 s including intervention. | No document retry or fallback required |
| Export | Partial workbook reopened mid-run. Final 8 records, 0 mismatches. | Partial workbook reopened after 1 record. Final 8 records, 0 mismatches. |

The first run's original Gemini exception wrapper lost the underlying reason for the two failed requests. The evidence does not distinguish an outage, timeout or throttling. The new handling retains sanitized failure type, HTTP status when available, model and attempt count. The successful retry preserved the five earlier records. The second run used only Groq, including the illustrated guideline. The time measurements include local throttling, provider delays, polling and any internal retries. They are not isolated server compute times.

### Reference and Excel checks

I compared the synthetic images with the fixture references and checked the generated cells programmatically using `benchmarks/live_acceptance.py`. The two runs used the **same** six inputs, so the accuracy sample is eight distinct records. Script-style fonts are imitations. The result does not establish accuracy for authentic handwriting.

| Synthetic image | Expected rows | Matching extracted cells per run |
| --- | ---: | ---: |
| French print | 1 | 7/7 |
| French script-style | 1 | 7/7 |
| Spanish print | 1 | 7/7 |
| Italian print | 1 | 7/7 |
| Italian multiple records | 2 | 14/14 |
| French multiple records | 2 | 14/14 |
| **Total** | **8** | **56/56** |

The checked fields were entry number, given name, surname, registration day, registration month, registration year and event commune. The app populated ImageName locally for all eight rows, including the leading zeros. Every row had model and provider metadata and evidence. Both results endpoints returned `verified=false`. This comparison did not promote any record to human-verified status.

- The actual `Downloads\excelformat.xlsx` contained a single header row on Sheet1. The input and both stored template copies have SHA-256 `d24ebdaa7d0d6b333b357473ea59bff372b23312a8dff587a588ea8064a00e48`.
- All 92 headers and their order and style IDs matched. Column B is `DocType` and D is `Doctype`. Neither was part of the seven-field demonstration. Both stayed blank. Offline tests populate them with different values and verify they remain distinct.
- Each output contained 64 populated data cells, zero unexpected values, no formulas and an empty Issues sheet with headers. Accents such as Élodie, María, García and août survived. I rendered both populated column groups and the Issues sheet to check legibility. Widths expand only for sheets with no explicit column widths.
- The app clears old examples on mapped sheets and preserves separate support sheets. It rejects templates containing formulas or external workbook links and escapes formula-triggering values. Offline regression tests covered sample-row removal, styling, textual ages, historical date strings, blanks, leading zeros, and formula-like text. The supplied template itself had no sample rows or formulas. Complex Excel features beyond supported openpyxl formatting were not certified.

## Provider checks

Small synthetic requests authenticated successfully on all three services. Text means the endpoint returned a nonempty response. The image checks used three synthetic multilingual records with four expected fields each. Schema checks requested a specific field and validated the returned JSON. All times below are elapsed seconds, including any local waits.

| Service and configured model | Text | Vision, structured output or parser | Routing decision |
| --- | ---: | --- | --- |
| Groq `qwen/qwen3.8-27b` | 0.328, 0.609 | Initial HTTP 400. JSON object mode then passed 12/12 in 1.000. | Primary vision |
| Groq `openai/gpt-oss-120b` | 0.422, 0.469 | Initial HTTP 400. Schema retest passed in 1.187. | Primary text |
| Groq `openai/gpt-oss-20b` | 0.281 | Initial HTTP 400. Schema retest passed in 57.969 including rate-gate waiting. | Text candidate |
| Gemini `gemini-3.5-flash-lite` | 2.078 | Vision 12/12 in 3.359, schema 1.266. Mixed reliability during the first batch. | Optional fallback, disabled |
| NVIDIA `qwen/qwen4-35b-a3b` | 2.547, 2.719 | Vision timed out twice at 45 s. Additional image diagnostics timed out at 90 and 30 s. | Excluded from automatic vision |
| NVIDIA `thinkingmachines/inkling-2-mini` | 2.546, 0.500 | Vision timed out twice at 45 s | Excluded from automatic vision |
| NVIDIA `thinkingmachines/inkling-2-small` | 10.031 | Vision timeout at 45 s | Manual candidate only |
| NVIDIA `nvidia/nemotron-3.5-super-vl-120b-a12b` | 3.079 | Vision timeout at 45 s | Not selected for fallback |
| NVIDIA `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` | 0.719 | Vision timeout at 45 s | Manual candidate only |
| NVIDIA `z-ai/glm-5.3-flash` | 45 s timeout | Vision untested after text timeout | No automatic selection |
| NVIDIA `nvidia/nemotron-3.5-parse` | Separate parser | Multipart image request timed out at 45 s | No automatic selection |

Timeouts establish that these calls missed the test deadline. They do not establish permanent unavailability. The optional diagnostic writes sanitized local results to `storage/provider-checks.jsonl`. Routing uses the latest outcome by model and capability at startup. An explicit model choice can override automatic ranking. Future network or account changes may change the results.

### Usage, limits and capacity

| Activity | Logical calls | Responses counted for tokens | Reported tokens |
| --- | ---: | ---: | ---: |
| Adapter diagnostics on the network | 31 | 19 successful checks | 6,546 |
| Additional NVIDIA timeout diagnostics | 2 | 0 | Unknown |
| First run including two manual page retries | 10 | 8 | 12,917 |
| Illustrated run | 9 | 9 | 15,243 |
| **Total** | **52** | **36** | **34,706 reported** |

The application recorded 23,545 prompt and 4,615 completion tokens for these runs. Those figures exclude pre-existing activity and the initial sandbox network failure. Logical calls exclude hidden transport retries. Failed calls may consume tokens without returning usage. Billed requests and costs cannot be inferred from these counters.

No HTTP 429 surfaced in the direct probes. The client was not intentionally driven into quota exhaustion. Local throttling and a simulated quota pause with explicit recovery were tested. Both Groq and Gemini had a local ceiling of five calls per minute and two in flight, under global ceilings of 20 per minute and three in flight. Output budgets were capped at 8,192 tokens. The account's remaining balance, daily allowance and token throughput were unavailable.

- The illustrated batch's page-call times were 0.790, 54.883, 56.346, 114.756, 60.341 and 87.649 seconds, overlapping across workers. The effective throughput was about 2.51 pages per minute. At that observed rate, 100 similar one-page images would take about **40 minutes** and 1,000 about **6 hours 39 minutes**. At five successful requests per minute sustained, the corresponding planning figures are 20 and 200 minutes. Both estimates exclude guideline work, extra pages, interruptions and account quota resets.
- Upload-only measurements registered 100/100 files in 1.939 s (51.56/s) and 1,000/1,000 in 17.008 s (58.8/s). The service generated and registered one file at a time in temporary storage with workers gated. It made zero model calls. These timings exclude browser selection, network transfer and inference. The dashboard hashes in 4 MiB pieces with bounded concurrent uploads.

## Client-data boundary

Client acceptance remains pending. Before any client interpretation, establish that the selected provider permits the data and obtain explicit authorization. The current dashboard consent is limited to eligible public or synthetic material. Do not use it to transmit confidential or sensitive client documents. Real client rules, records and outputs have not been validated by the synthetic acceptance runs.

## Defects corrected

| Area | Observed defect and correction |
| --- | --- |
| Guideline processing | Generic failures and duplicated section labels hid invalid or truncated replies. The parser detects finish reasons, validates JSON, handles fences and a bounded trailing-comma repair, requests a compact retry, then splits long failed text up to two levels. It saves successful halves and split decisions. |
| Workbook coverage | Archive identifiers polluted project selection. Discovery now uses standalone codes and project context. Section and visual references, placement counts, field variants, review warnings and conflicts remain available. Local exclusion-list values are withheld from prompts. |
| Recovery and cache | Previously compatible-looking checksums could refer to different projects or model settings. Cache keys now include project, source digest, models, version and relevant output budgets. An expired job tells the user to reselect the file and project. Paused jobs can resume while the service is running. |
| Provider adapters | Groq rejected the old structured request formats. Groq now receives JSON object mode with application validation. NVIDIA Qwen guideline requests disable reasoning to conserve the output budget. Failed vision tests affect automatic selection. Transient retries, throttles, HTTP errors and quota pauses are separated. |
| Batch reliability | Missing required values could discard readable values. The app preserves valid fields and marks unresolved records. Per-batch snapshots protect previous exports from later schema edits. Provider outage pauses survive restart. Retry, cancellation, resume and duplicate handling retain saved work. |
| Client rules | Added optional exact local substitutions with original values retained, explicit non-keyable empty results and opt-in adjacent-page joining by a unique identifier. Conflicts retain both rows for review. Original per-page evidence remains stored. General interpretation still depends on the model and the approved specification. |
| Excel | Fixed case-sensitive mapping, explicit unmapped columns, deterministic source filenames, styling and sample-row handling. An explicit final download now returns HTTP 409 for an incomplete batch. Partial downloads remain available and labelled. |
| Dashboard | Fixed duplicated API prefixes on cancel/retry, expired job polling, project selection, interrupted upload retry, schema draft editing, progress and sanitized error details. Start checks consent, provider state, file limits and valid distinct mappings. Corrected corrupted multilingual fixture characters. |
| Startup | Corrected root environment guidance, child-process shutdown, port checks, unique log names and startup readiness through the Vite proxy. |

## Verification boundaries and reproduction

- The complete backend suite in isolated temporary storage passed **50 tests**, with **4 opt-in live tests skipped** and one Starlette/AnyIO deprecation warning. Live access was tested separately as reported above. Offline tests include malformed output, split recovery, project/configuration isolation, duplicate registration, interruption, provider pause/resume, exclusions, adjacent-page conflicts, formulas, age/date text and formatting.
- **10 frontend tests passed** in Vitest. TypeScript `tsc -b`, Vite production build and `git diff --check` passed. The browser automation host could not provide a usable dashboard tab. Component tests and the proxied HTTP run do not certify browser layout, native file pickers or every interactive control.
- After restarting, the two commands below downloaded both outputs again without requesting inference. They require the saved synthetic batch state under local storage, the original template and the dashboard on port 5173.

```powershell
.\.venv\Scripts\python.exe benchmarks\live_acceptance.py --verify "$HOME\Downloads\excelformat.xlsx"
.\.venv\Scripts\python.exe benchmarks\live_acceptance.py --verify "$HOME\Downloads\excelformat.xlsx" --illustrated
```

The separate `--live` option sends synthetic content to a provider and consumes usage. No bulk live inference was run.

## Saved-guideline update after acceptance

The dashboard change is staged for the next clean launch with `.\start.ps1`. The running API and dashboard processes were deliberately left in place for an ongoing manual test. I checked activation in a temporary copy twice. The first pass installed the same sources tested below and the second skipped installation. The current session has the previous interface.

The library reads completed interpretations from SQLite, including earlier successful jobs. Choosing one requires no source upload or extra interpretation. Each batch binds the reviewed rules to one inspected workbook. Revision and file-hash checks reject changes between review and submission. Duplicate or ambiguous target headers, missing required mappings and record keys outside the schema are rejected or marked unresolved. Optional omissions need confirmation in the dashboard.

In isolated testing, one simulated interpretation survived a service restart and supplied two six-image batches with different sheet names, column orders and optional fields. Both exports were reopened and matched the expected values. A read-only check also loaded the earlier live illustrated example, retained its rules, matched seven columns in the 92-column template and validated all eight previously returned records. No new cloud inference was requested for this update.

The updated suites passed 59 backend tests and 11 frontend tests. Four opt-in live tests were skipped. TypeScript, the production build and patch preflight passed. Semantic compliance with every free-text rule still requires review. This update has not yet been applied to the running session.
