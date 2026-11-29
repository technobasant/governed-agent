Latency profile: evals/golden.jsonl, 54 case(s) on qwen3:8b (Ollama 0.23.2), 53 warm.

Warm total per question: p50 12,023 ms, p95 24,491 ms, mean 14,121 ms, max 33,888 ms.

| Bucket | Median ms / question | Share of summed time |
|---|---:|---:|
| Model load (Ollama load_duration) | 130.7 | 1.0% |
| Prompt processing (prompt_eval_duration) | 4,566.5 | 34.5% |
| Generation (eval_duration) | 7,449.6 | 63.3% |
| Model other (total_duration minus the three above) | 130.4 | 1.0% |
| Tool execution (MCP calls) | 7.5 | 0.1% |
| Orchestration (graph, HTTP, JSON, catalog fetch, checks) | 28.6 | 0.2% |

Mean per question: 3.09 model calls, 1.11 tool calls.

| Graph node | Cases | Median ms | Share of summed time | Mean visits |
|---|---:|---:|---:|---:|
| act | 53 | 5,579.4 | 48.9% | 2.09 |
| draft | 53 | 6,704.7 | 50.9% | 1.00 |
| ground | 53 | 1.6 | 0.0% | 1.00 |
| plan | 53 | 4.3 | 0.0% | 1.00 |
| policy | 53 | 0.1 | 0.0% | 1.00 |
| relevance | 53 | 0.1 | 0.0% | 1.00 |
| route | 53 | 0.0 | 0.0% | 1.00 |
| tools | 45 | 9.1 | 0.1% | 1.29 |
| validate | 53 | 0.2 | 0.0% | 1.00 |

`relevance` node (a regex rule), 53 visits: p50 0.1 ms, p95 0.2 ms, max 0.6 ms (the agent rounds step times to 0.1 ms).

Cold case (n01, excluded from the figures above): total 17,193 ms = model load 3,344 + prompt 7,442 + generation 6,162 + tools 52 + orchestration and other 57.
