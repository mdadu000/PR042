# Multi-Provider AI Engine and Benchmark Report

**Date:** 2026-12-15
**Project:** Historical Document AI Lite (separate laptop workspace)
**Scope:** Provider adapters, conservative model selection, consent enforcement, synthetic benchmark data, provider status, and focused validation.

## Implemented

- Added async adapters for NVIDIA NIM, Google Gemini using the official `google-genai` SDK, and Groq using the OpenAI-compatible SDK/client.
- Kept provider IDs, model IDs, base URLs, credentials, enable flags, timeouts, concurrency and request rates in backend configuration. Gemini and Groq default to disabled. Keys never appear in provider status responses.
- NVIDIA candidate IDs are configurable: `thinkingmachines/inkling-2-mini`, `thinkingmachines/inkling-2-small`, `qwen/qwen4-35b-a3b`, `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`, `nvidia/nemotron-3.5-super-vl-120b-a12b`, and `z-ai/glm-5.3-flash`. The standard chat candidates use the documented `/v1/chat/completions` route. Inkling/Qwen/Super VL use structured JSON schema output; GLM and Nemotron Omni use JSON object mode plus application-side Pydantic validation because their published API references do not list `response_format`.
- Implemented NVIDIA Nemotron 3.5 Parse as a separate multipart endpoint adapter. It returns OCR/layout text and is an explicit parser test route; it is not silently substituted for structured extraction.
- Gemini uses inline image bytes and JSON response schema. Groq uses `qwen/qwen3.8-27b` for image work and best-effort JSON schema output followed by Pydantic validation. Groq GPT OSS 120B/20B are catalogued as text-only candidates but are not sent document images; the pipeline currently has no separate OCR-to-text stage that would use them.
- Added provider/model status in settings. A credential is shown as configured, not verified. Successful explicit connection or image smoke tests are tracked for the current backend session only; status resets at restart.
- Added bounded retries, retry-after support where the response carries it, exponential backoff with jitter, provider-specific in-process request-rate limiting, timeouts, concurrency semaphores, latency and usage recording, and quota/rate-limit pause/resume. 401/403/404/402/422/429 and provider errors are reported without returning secrets or payloads.
- The router selects one vision model for each image according to the explicit model or configured provider preference order. Optional fallback is off by default; quota, rate-limit, authentication, permission and missing-model failures do not cause cross-provider retries. Invalid or unresolved results can invoke the configured fallback only when the user enables fallback.
- Added a required UI confirmation and API-side consent flag before guideline interpretation or batch creation. The persistent batch record stores authorization so a restart cannot silently process a batch that lacks consent. The image smoke-test endpoints also require explicit confirmation and are intended for synthetic/public fixtures only.

## Published interface checks

- NVIDIA's Inkling 2 Mini and Small references document `https://integrate.api.nvidia.com/v1/chat/completions`, text/image message content, base64 image data URLs, optional `response_format`, and returned token usage. Qwen4 and Nemotron Super VL also have published API/model references for image or vision-language requests. [Inkling Mini API reference](https://build.nvidia.com/thinkingmachines/inkling-2-mini/apireference), [Inkling Small API reference](https://build.nvidia.com/thinkingmachines/inkling-2-small/apireference), [Qwen4 API reference](https://build.nvidia.com/qwen/qwen4-35b-a3b/apireference), [Qwen4 model card](https://build.nvidia.com/qwen/qwen4-35b-a3b/modelcard), [Nemotron Super VL API reference](https://docs.api.nvidia.com/nim/reference/nvidia-nemotron-3_5-super-vl-120b-a12b-infer).
- Nemotron Omni documents base64 image data URLs on the same chat endpoint but does not list structured response format in its published parameter table. Its model card identifies English in its supported-language listing; it should not be treated as validated for the other requested languages. [Nemotron Omni API reference](https://build.nvidia.com/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning/apireference).
- GLM 5.3 Flash has a hosted chat API reference and model card describing image input, but its parameter table does not document `response_format`; the adapter therefore uses JSON mode/prompting with local validation. [GLM API reference](https://build.nvidia.com/z-ai/glm-5-3-flash/apireference), [GLM model card](https://build.nvidia.com/z-ai/glm-5-3-flash/modelcard).
- Nemotron 3.5 Parse is a distinct `POST https://ai.api.nvidia.com/v1/retrieval/nvidia/nemotron-3.5-parse/parse` multipart endpoint with a PNG/JPEG `document` and optional JSON `options`; it returns parser text/layout and is implemented separately. [Nemotron Parse API reference](https://build.nvidia.com/nvidia/nemotron-3.5-parse/apireference).
- Google's current model documentation lists `gemini-3.5-flash-lite`; its structured output documentation supports image understanding and schema-constrained JSON with the Gen AI SDK. PaliGemma is documented as downloadable model checkpoints (Kaggle/Hugging Face), not a Gemini API hosted model; Google also cautions that pretrained checkpoints may need tuning. Since local models are out of scope, PaliGemma is not added as a provider. [Gemini model documentation](https://ai.google.dev/gemini-api/docs/models), [Gemini structured output documentation](https://ai.google.dev/gemini-api/docs/structured-output), [PaliGemma documentation](https://ai.google.dev/gemma/docs/paligemma).
- Groq documents `qwen/qwen3.8-27b` as vision-capable with image/OCR input and JSON schema modes. Its published model page lists a 20 MB request image size limit, up to three images per request, and current per-token pricing. GPT OSS 120B/20B are exposed for text use in the catalog. [Groq Qwen vision model](https://console.groq.com/docs/model/qwen/qwen3.8-27b), [Groq structured outputs](https://console.groq.com/docs/structured-outputs), [Groq model list and rates](https://console.groq.com/docs/models).

These sources verify published identifiers and request shapes, not account entitlement, endpoint health, free-tier eligibility, or permission to process a particular document.

## Synthetic benchmark and measured local ingestion

The manually labeled synthetic suite now contains **10 images, 12 logical records and 48 expected fields**: French, Spanish and Italian printed samples; French, Spanish and Italian handwriting-style synthetic samples; degraded low-contrast samples; and pages containing multiple records. Handwriting-style images are generated script-font samples, not genuine archival handwriting. Expected values are in `benchmarks/fixtures/manifest.json`. A separate multilingual smoke fixture includes French, Spanish and Italian names, dates, registration IDs and locations with an expected-value JSON file.

Live smoke checks used one synthetic multilingual image per vision candidate: NVIDIA Qwen4, NVIDIA Nemotron Super VL, NVIDIA Inkling Mini, Gemini Flash-Lite and Groq Qwen 3.8. All five returned parseable JSON with three records; **0/5 images passed the exact whole-record comparison**. The Qwen4/Gemini/Groq assertion output specifically showed a French name mismatch (`Élodie Martin`); the Super VL and Inkling checks recorded only the whole-result exact-match boolean. Field-level exact accuracy and normalized accuracy were not calculated because the responses were not retained and no field-by-field mismatch manifest was emitted. No live result should be used to rank the models. No alternate credential was tried after a candidate's response.

For the two regular NVIDIA candidates whose provider metadata was captured, response latency averaged **3.87 seconds** (Super VL 4.524 s; Inkling Mini 3.223 s); mean token usage was 1,357 prompt and 485 completion tokens. This is a two-call smoke sample, not a stable performance estimate. Qwen4, Gemini and Groq test assertions did not record latency/usage before failing; they were not called again. The separate Nemotron Parse request returned 529 characters of parser text in 1.217 s and reported 165 completion tokens; OCR text was not field-accuracy scored. No failures or retries occurred in these six calls; provider quota remaining is not exposed/known. The 10-image suite itself remains unrun against models. Nemotron Omni, the fallback through the app, and PaliGemma remain untested/unavailable respectively. The older unauthenticated NVIDIA 401 probe in Phase 1 was not a model test.

Local bulk ingestion ran with the provider worker gate closed. These measurements cover local file validation/upload handling and SQLite queue insertion only; they exclude user-side file selection, model inference, cloud/network latency and workbook download.

| Synthetic files | Elapsed | Intake throughput | Provider calls |
| ---: | ---: | ---: | ---: |
| 10 | 0.295 s | 33.93 images/s | 0 |
| 100 | 2.960 s | 33.78 images/s | 0 |
| 500 | 15.266 s | 32.75 images/s | 0 |
| 1,000 | 26.876 s | 37.21 images/s | 0 |

End-to-end 1,000-image time cannot be estimated from these local measurements because no cloud throughput was measured. A realistic estimate requires representative image dimensions, account quota and provider response-time measurements. No live 1,000-call benchmark was started.

## Security and provider terms

- Development smoke tests and ingestion fixtures are synthetic; no confidential client files were sent.
- NVIDIA's API Trial terms restrict trial use to evaluation/testing and restrict confidential or sensitive inputs, including personal data unless expressly permitted by a service. Do not use trial endpoints for confidential commercial archives; check current terms and model-specific access before testing. [NVIDIA API Trial Terms](https://assets.ngc.nvidia.com/products/api-catalog/legal/NVIDIA%20API%20Trial%20Terms%20of%20Service.pdf).
- Gemini free-tier eligibility is project-specific; Google documents that free-tier prompt/response handling may be used to improve products. The adapter stays disabled by default. Do not submit confidential/sensitive records through an unpaid project. Review current pricing and additional service terms before enabling. [Gemini pricing and tier details](https://ai.google.dev/gemini-api/docs/pricing).
- Groq's listed Qwen vision pricing is paid per token; key configuration does not guarantee free access or stop billing. Groq stays disabled by default.
- Credential presence was checked without printing values: NVIDIA, Gemini and Groq are configured and enabled in ignored root `.env`. `.env.example` remains blank. The Qwen, Gemini and Groq keys are configured for app use; the one-off candidate-specific NVIDIA keys were used only for the explicitly labeled Super VL, Inkling and Parse smoke requests and are not persisted in app settings.
- All services bind to loopback by default. Uploaded data and workbooks stay in ignored local storage. Provider errors omit request contents and credentials. Existing workbook formula-injection protections remain in place.

## Validation and setup

- Python: 3.12.10 in the dedicated `.venv`; Google SDK pinned to `google-genai==3.9.0`.
- Backend: `python -m pytest -q` — **17 passed, 4 skipped**, one upstream Starlette/AnyIO deprecation warning. Live provider tests require `RUN_LIVE_PROVIDER_TESTS=1` so routine test runs do not spend API usage. The six direct smoke requests above were made before this guard was added; the app's automatic fallback path was not run.
- Frontend: `npm test -- --run` — **2 test files, 4 tests passed**.
- Production frontend: `npm run build` — TypeScript check and Vite production build passed.
- Local bulk intake: 10/100/500/1,000 synthetic files successfully ingested without provider calls.
- The React app requires the cloud-consent checkbox before guideline interpretation and batch processing. Users must still avoid confidential or sensitive personal data; a checkbox cannot determine legal entitlement or provider terms.

Use the Windows setup in `README.md`: copy `.env.example` to root `.env`, configure only intended provider credentials, review billing/data terms, and start with `start.ps1`. Automatic fallback remains disabled. The three providers are enabled in the ignored local `.env`; inspect account access and billing before further calls.

## Remaining limitations

- Exact field-level accuracy, response latency, usage, per-day/token quota behavior and 1,000-image cloud throughput remain unknown. The three smoke checks detected a French name mismatch; do not use them to rank models.
- The default model remains a configurable starter candidate, not an accuracy-validated winner. No evidence supports selecting a primary/fallback based on historical handwriting accuracy. Keep fallback disabled until controlled tests are complete.
- Routing uses enabled credentials, explicit user preference/provider order and capability-by-model configuration; it is not yet accuracy-weighted, quota-aware across provider accounts, document-complexity-aware, or split into independent provider queues. It does not detect conflicting visual evidence. Provider rate settings enforce local RPM only; providers' daily/token limits and live remaining quota are not consistently exposed or tracked.
- The benchmark corpus is synthetic and small. Script-font text is not authentic handwriting, and printed samples do not represent the variation in real archival scans. No public-source 10-image manual benchmark was performed.
- PaliGemma is not supported as a hosted provider. Nemotron Parse is an OCR/layout experiment and not the extraction route. Groq text-only models are not yet connected to a separate OCR/text validation stage.
- API model IDs, quota policies, terms and pricing may change. Recheck vendor documentation and account-level availability before live processing. This prototype is not approved for confidential commercial records.
