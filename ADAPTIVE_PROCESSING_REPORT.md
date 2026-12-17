# Adaptive processing implementation and acceptance

17 December 2026 · Historical Document AI Lite

## Outcome

The installation has six verified vision candidates, two verified text candidates and one verified document parser. It starts project inference at six concurrent requests with 16 workers and a 16-request ceiling. The measured six-page live run completed five pages in 52.808 seconds. A timeout spent the final request and the queue preserved the unfinished page. **The test did not demonstrate 1,000–1,500 images/hour or 90% field accuracy on historical documents.**

The account owner confirmed free availability for this run. All 18 authorized requests used synthetic material. No client images, guidelines, workbook contents or reference records were sent. Provider account balances, exact tier limits and external usage were unavailable from the adapters.

## What changed

- The project-start endpoint accepts a distinct, explicitly approved pool, capped by `MAX_APPROVED_MODELS` (32 by default). A regression test posts 20 verified models through FastAPI. A catalog listing or a text probe alone cannot qualify a model for project vision work.
- Selection, automatic assignment, fallback and processing mode are saved with the batch. Workers reserve one model per page and refill slots independently. Reservations are atomic with the request budget. A retry consumes another request. Disagreements and missing evidence are flagged, and a conflicting retry cannot erase readable fields.
- The scheduler scores recent valid results, response latency, successful calls, available slots, quota headroom, expected document class, number of fields, image size and previous failed attempts. Representative field scores and specialties can be supplied separately. No confidence values or smoke-test scores were used as historical accuracy. Successful image checks seed latency for cold models.
- Each provider, configured model and shared organization, account or project group must have capacity. Sliding minute and 24-hour windows include pending reservations. The app conservatively retains estimates for unreported tokens. Rates also include text, verification and parser traffic. Parse shares the NVIDIA allowance. Authentication failures, throttling, daily limits and temporary model errors have separate diagnostics. Repeated access rejection disables the affected credential or model until a successful check.
- Worker demand increases after healthy responses and decreases on latency spikes, failures or machine pressure. CPU, available disk, RAM, network traffic and packet errors are sampled through psutil. The expandable dashboard reports live health, request totals, tokens, effective capacity, completed images, pending retries and quota use. It distinguishes pool controls for the next batch from the saved pool of a running batch.
- Projects reuse approved mappings, interpretations and immutable snapshots. The service caches up to 16 batch specifications with per-series schema variants and compiled validators. A type hint scopes optional fields and instructions. Conditional and filename exclusions still run locally. Pages retain original dimensions, and preprocessing normalizes orientation and strips metadata with lossless PNG encoding. Provider clients reuse connections. Strict structured-output adapters avoid repeating the whole response schema in the prompt.
- A persistent wait table checkpoints only affected project batches. Capacity recovery requeues unfinished pages. Manual pauses, cancellations and request caps take precedence. Interrupted reservations still count. Natural filenames, page numbers and record indices determine workbook order. All-excluded, failed or unresolved-only runs remain partial. The older guideline workflow retains its saved provider choices and manual queue recovery.
- The Windows launcher detects a missing psutil dependency and permits an IPv4 dashboard to coexist with an unrelated IPv6 loopback listener. Existing application storage paths and credential variables were retained.

## Offline processing before any live calls

[Simulation harness](benchmarks/adaptive_simulation.py) · [Recorded metrics](benchmarks/results/adaptive_simulation.json)

The harness prepared isolated, approved projects with real synthetic PNG files, staged in reverse filename order. Timing covers queue release through persistent completion. It excludes fixture creation, uploads and workbook serialization. Four fake model lanes decode an ID from pixels, wait for different intervals and produce known rows. They use high test-only quotas and inject HTTP 503 on every 97th page's first attempt. Every Excel row was checked after each run.

| Images | Seconds | Images/min | Peak concurrent | Requests | Errors recovered | Exact rows |
|---:|---:|---:|---:|---:|---:|---:|
| 100 | 2.930 | 2,047.62 | 4 | 101 | 1/1 | 100 |
| 1,000 | 28.818 | 2,082.03 | 7 | 1,010 | 10/10 | 1,000 |
| 2,000 | 76.732 | 1,563.88 | 7 | 2,020 | 20/20 | 2,000 |

Across 3,100 pages, 31 of 3,131 requests failed initially (0.99%). All recovered with 1.01 requests per completed image. The 2,000-page run assigned 677 and 696 requests to the two fast lanes and 247 to the slowest lane. This measures local scheduling, validation, persistence and ordering. The simulated provider does no handwriting recognition.

## Authorized live checks

[Bounded harness](benchmarks/adaptive_live.py) · [Sanitized checks and attempt ledger](benchmarks/results/adaptive_live.json)

The test used one synthetic structured extraction per vision candidate, one schema task per text candidate and one multipart OCR request for Parse. The vision fixture has three multilingual records with four fields each. The table reports dispatch-to-response times from the ledger, excluding queue time. Two initial local token deferrals have `attempts=0` and an HTTP-style 429 in the check list. Neither contacted NVIDIA. Both checks subsequently ran inside the original cap. The scheduler now waits for pending token reservations to reconcile before declaring a token window exhausted.

| Provider | Candidate | Seconds | Outcome |
|---|---|---:|---|
| NVIDIA | qwen/qwen4-35b-a3b | 3.385 | Vision 12/12 |
| NVIDIA | thinkingmachines/inkling-2-mini | 2.710 | Vision 12/12 |
| NVIDIA | nvidia/nemotron-3.5-super-vl-120b-a12b | 17.860 | Vision 12/12 |
| NVIDIA | thinkingmachines/inkling-2-small | 50.009 | Timed out |
| NVIDIA | nvidia/nemotron-3-nano-omni-30b-a3b-reasoning | 21.017 | Vision 12/12 |
| NVIDIA | z-ai/glm-5.3-flash | 50.005 | Timed out |
| Gemini | gemini-3.5-flash-lite | 3.178 | Vision 12/12 |
| Gemini | gemini-3.8-flash | 3.853 | HTTP 503 |
| Groq | qwen/qwen3.8-27b | 1.202 | Vision 12/12 |
| Groq | openai/gpt-oss-120b | 1.804 | Text schema passed |
| Groq | openai/gpt-oss-20b | 1.073 | Text schema passed |
| NVIDIA Parse | nvidia/nemotron-3.5-parse | 3.256 | OCR identifier check passed |

The failed checks remain unverified. A timeout cannot establish whether the account lacks model access. The Parse check establishes a readable identifier only. The [NVIDIA Parse model card](https://build.nvidia.com/nvidia/nemotron-3.5-parse/modelcard), [Inkling Mini card](https://build.nvidia.com/thinkingmachines/inkling-2-mini/modelcard), [GLM Flash card](https://build.nvidia.com/z-ai/glm-5-3-flash/modelcard) and [Groq vision documentation](https://console.groq.com/docs/vision) informed capability selection. Local qualification depends on the actual probes.

## Six-page extraction benchmark

The independent batch used the five vision models that had passed when processing began. Nano Omni passed its deferred check afterward. The benchmark timeout was 50 seconds and the batch budget was six calls. All six slots were already committed when Super VL timed out. The batch correctly stopped at its limit with one queued page. No further extraction retries were authorized. The live test remained isolated from user projects.

| Model | Requests | Successful | Time per request in seconds | Reported tokens |
|---|---:|---:|---|---:|
| Gemini Flash Lite | 1 | 1 | 2.691 | 1,357 |
| Groq Qwen | 2 | 2 | 1.456, 0.663 | 3,788 |
| NVIDIA Qwen | 1 | 1 | 1.841 | 1,473 |
| NVIDIA Inkling Mini | 1 | 1 | 1.550 | 1,440 |
| NVIDIA Super VL | 1 | 0 | 50.005 | Unknown |

The average time was 1.640 seconds for successful responses and 9.701 seconds across all six attempts. There were 1.20 requests per successful page. One request failed (16.7%) and zero of one recovered inside the budget. Across both phases four of 18 calls failed (22.2%). Reported token totals were 8,058 for extraction and 15,585 for capability checks. The parser and failed requests lacked complete totals.

| Provider | Extraction requests / configured RPM | Reported extraction tokens / local TPM | Full run requests / local 24 h cap |
|---|---:|---:|---:|
| NVIDIA including Parse | 3 / 20 (15%) | 2,913 / 60,000 (4.86%) plus unreported timeout | 10 / 100 |
| Gemini | 1 / 5 (20%) | 1,357 / 60,000 (2.26%) | 3 / 100 |
| Groq | 2 / 5 (40%) | 3,788 / 60,000 (6.31%) | 5 / 100 |

These percentages compare calls inside one minute with local settings. Provider-wide utilization is unknown. The target is 90% of the configured ceilings. Exact free account allowances were unavailable.

### Field scoring

I visually checked the [reference records](benchmarks/fixtures/manifest.json) against all six synthetic PNGs. Each record contributes four exact, reading-order comparisons covering ID, full name, original date text and location. Missing pages score zero. Extra rows increase the denominator. The script fonts approximate cursive. No genuine archival handwriting, complex family relationships or production-wide columns were assessed live.

| Synthetic fixture | Exact fields |
|---|---:|
| Italian print, timed out | 0/4 |
| French script font | 4/4 |
| Spanish script font | 4/4 |
| French low contrast | 4/4 |
| Italian two records | 8/8 |
| French two records | 8/8 |
| **All expected fields** | **28/32 (87.5%)** |

The returned seven records matched 28/28 fields. The full denominator includes the eighth missing record. The run averaged **5.68 completed images/minute**. A linear extrapolation of this short run is **176 minutes per 1,000 successes**, ignoring quota waits. The default three-provider daily request target totals 270 before retries and other traffic. With these ceilings, 1,000 successes require at least four daily allotments. The only measured 1,000-page time is the **28.818-second simulation**. A live 1,000-page estimate needs verified account capacity, a larger representative holdout and a separate authorized request budget.

## Preservation and regression checks

- Backend regression suite passed 93 tests. Four opt-in live tests were skipped to keep the separate live run within budget. Frontend production build passed and 14 frontend tests passed.
- A separate offline replay of the existing review draft used a temporary database, simulated quotas and six image inputs. It reproduced all 92 column headers and original sheet names. Four simulated calls yielded five correctly ordered output records after applying the exclusion, duplicate and continuation rules. It checked accents and the identifier 0007. No project approval was written to the application.
- Activation kept the existing database and added routing tables and columns. A local SQLite snapshot and copy of the capability file were taken before changing the saved concurrency and importing diagnostics. The application ledger includes the 18 live attempts for local quota accounting. The synthetic batch and its records remain separate. Local settings changed from three workers and a three-request ceiling to 16 workers and a 16-request ceiling. Fallback is enabled within the selected pool.
- The live dashboard returned six verified vision models, a pool maximum of 32, a 90% target and six starting slots. SQLite integrity passed. Bidirectional row comparisons against the activation snapshot matched two prior completed batches, 12 documents, 16 records, two batch snapshots, two guideline cache entries, 146 guideline sections and the single saved draft. The installation had no previously approved project versions to exercise directly. Automated tests cover immutable approved versions and restart recovery.
- No account billing API, tokenization guarantee or cross-installation coordination is assumed. Keep one running backend per storage directory and reserve headroom for usage outside this app. Current resource and latency feedback can reduce dispatch below the target. A locally interrupted request can still consume provider quota. Unique record positions and atomic page claims prevent duplicate persisted results.
