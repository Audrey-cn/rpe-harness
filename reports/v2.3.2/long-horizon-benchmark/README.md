# RPE-Harness `v2.3.2` · Ten-step benchmark

On 2026-11-27, five runs compared direct model output with locally executed operations on macOS arm64 (Python 3.12.15). The [original script](https://github.com/Audrey-cn/rpe-harness/blob/b8719731151d5d581fc8d846cdf1f2ae015be516/scripts/long_horizon_benchmark.py) and the five JSON records below describe the historical experiment.

> **Correction · 2026-12-15.** The [Codex CLI record](results-gpt-6.1-sol.json#L31-L75) shows that CSV filtering passed. Deduplication and the environment file edit failed. The previous summary also mixed seven shared steps with three RPE-only checks. This correction uses the original records without rerunning the models.

## Seven shared steps per run

The workload covered a 300-row SQLite export, deduplication of a 200-row CSV with leading zeros, a 160-row filter, patching and minifying a nested JSON document, editing a 60-line `.env.production` and detecting conflicting inputs. The direct path passed **24/35** checks and RPE passed **35/35** under their respective rules. Each model name links to its recorded result.

| Model and interface | Direct pass | RPE pass | Failed direct steps | Direct → RPE usage | Reduction |
| :--- | ---: | ---: | :--- | ---: | ---: |
| [Qwen4 Max · API](results.json) | 5/7 | 7/7 | CSV deduplication, filtering | 35,209 → 709 tokens | 98.0% |
| [MiMo v2.6 Pro · API](results-mimo-v2.6-pro.json) | 4/7 | 7/7 | CSV deduplication, filtering, environment file edit | 33,819 → 727 tokens | 97.9% |
| [DeepSeek Chat · API](results-deepseek-chat.json) | 5/7 | 7/7 | CSV deduplication, filtering | 23,119 → 494 tokens | 97.9% |
| [gpt-6.1-sol · Codex CLI](results-gpt-6.1-sol.json) | 5/7 | 7/7 | CSV deduplication, environment file edit | 112,981 → 75,232 tokens | 33.4% |
| [Gemini · Antigravity](results-gemini.json) | 5/7 | 7/7 | CSV deduplication, filtering | 22,482 → 632 output chars | 97.2% |

**How the checks differed.** The direct path generated file contents. RPE used structured parameters and local execution. Some direct outputs were checked against files produced by RPE. For example, [step 5](https://github.com/Audrey-cn/rpe-harness/blob/b8719731151d5d581fc8d846cdf1f2ae015be516/scripts/long_horizon_benchmark.py#L333-L345) checked that RPE succeeded and preserved `"ratio":1.0`, then compared the entire trimmed direct answer with RPE’s file. The paths used different prompts and checks. These counts cannot establish accuracy against an independent reference.

**How to read usage.** The original script handled JSON minification and conflict detection locally on the RPE side without a model call. The three Chat API runs used 97.9–98.0% fewer tokens with RPE. Codex CLI included startup instructions and tool definitions in the count. Its reduction was 33.4%. Gemini reported output characters and verdicts only. Compare each row within its own interface. These observations do not predict session costs or billed amounts.

## Three additional checks per RPE run

Steps 8–10 checked rejection of destructive SQL, stale confirmations and cancellation, and approval through MCP and the local inbox. RPE passed **15/15** across five runs. The direct path had no corresponding checks. These extra steps recorded zero model tokens in the four detailed traces.

## Timing and later scoring

The [original timing calculation](https://github.com/Audrey-cn/rpe-harness/blob/b8719731151d5d581fc8d846cdf1f2ae015be516/scripts/long_horizon_benchmark.py#L511-L520) divides the direct total for seven steps by the RPE total for ten. The values below reproduce those totals and ratios. They include different amounts of work, so they cannot establish a seven-step speedup.

| Run | Direct, 7 steps (s) | RPE, 10 steps (s) | Recorded ratio |
| :--- | ---: | ---: | ---: |
| qwen4-max | 102.932 | 8.952 | 11.50× |
| mimo-v2.6-pro | 162.288 | 12.514 | 12.97× |
| deepseek-chat | 25.054 | 3.682 | 6.81× |
| gpt-6.1-sol (codex-cli) | 343.091 | 134.364 | 2.55× |

Gemini did not report timings. The [`independent-seed/v2` scorer](https://github.com/Audrey-cn/rpe-harness/blob/db60cffb6fbe48f69d8e85e884440083eb441914/scripts/long_horizon_benchmark.py#L597-L620) introduced independent references after these runs. The [offline tests](../../../tests/test_long_horizon_reference.py) exercise the newer scoring rules with simulated replies. The results on this page use the historical rules throughout.
