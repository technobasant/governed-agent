Latency profile: evals_fresh/cases.jsonl, 30 case(s) on qwen3:8b (Ollama 0.23.2), 29 warm.

Warm total per question: p50 13,622 ms, p95 53,980 ms, mean 21,712 ms, max 87,141 ms.

| Bucket | Median ms / question | Share of summed time |
|---|---:|---:|
| Model load (Ollama load_duration) | 130.4 | 0.7% |
| Prompt processing (prompt_eval_duration) | 4,654.6 | 26.9% |
| Generation (eval_duration) | 8,579.1 | 71.3% |
| Model other (total_duration minus the three above) | 137.1 | 0.8% |
| Tool execution (MCP calls) | 9.2 | 0.1% |
| Orchestration (graph, HTTP, JSON, catalog fetch, checks) | 30.2 | 0.2% |

Mean per question: 3.48 model calls, 1.48 tool calls.

| Graph node | Cases | Median ms | Share of summed time | Mean visits |
|---|---:|---:|---:|---:|
| act | 29 | 6,540.3 | 49.5% | 2.48 |
| draft | 29 | 7,036.6 | 50.3% | 1.00 |
| ground | 29 | 1.6 | 0.0% | 1.00 |
| plan | 29 | 4.2 | 0.0% | 1.00 |
| policy | 29 | 0.1 | 0.0% | 1.00 |
| relevance | 29 | 0.1 | 0.0% | 1.00 |
| route | 29 | 0.0 | 0.0% | 1.00 |
| tools | 26 | 9.7 | 0.1% | 1.65 |
| validate | 29 | 0.2 | 0.0% | 1.00 |

`relevance` node (a regex rule), 29 visits: p50 0.1 ms, p95 0.2 ms, max 1.5 ms (the agent rounds step times to 0.1 ms).

Cold case (f01, excluded from the figures above): total 41,070 ms = model load 3,611 + prompt 14,134 + generation 22,937 + tools 47 + orchestration and other 81.
