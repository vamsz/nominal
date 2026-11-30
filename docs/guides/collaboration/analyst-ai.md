# AI Analyst

Ask questions about test data in plain language. The Analyst answers by calling REDline's own tools on your data,
shows which tools it used, and flags any number it cannot trace back to a tool result.

**For:** everyone. It sees exactly what the asking user can see, and nothing more.

## Ask a question

Choose **Ask AI** in the top bar. The context follows the page you are on:

- on a run: questions are about that run (*"Summarize this run: anything abnormal?"*),
- on a live feed: about the last minutes (*"Which channels stopped reporting?"*),
- elsewhere: about everything you can read (*"Which runs failed checks?"*).

Conversations are saved per user. Reopen one from the history list, start **New**, or **Delete** it.

## What it can do

The Analyst does not read raw files or the database directly. It calls tools, each running with your permissions:

| Tool | Does |
|---|---|
| `search`, `list_programs`, `list_runs`, `get_run` | Find programs, runs, channels and assets |
| `get_run_events` | Read the messages a vehicle logged |
| `channel_stats` | Exact min, max, mean and their times over all samples, optionally in a window |
| `compare_runs` | The same channel across two runs |
| `compute_psd` | Dominant frequencies (vibration, oscillation) |
| `detect_anomalies` | Channels whose recent behavior departs from the baseline |
| `fleet_trend` | A channel across runs over time |
| `runs_with_failed_checks`, `run_checks`, `test_plan_status` | Limit results and campaign status |
| `get_verification_matrix` | Requirement coverage |
| `search_specs` | Full-text search over requirements, test plans, procedures, findings and run notes |
| `get_procedure_executions` | Procedure steps and results |
| `suggest_workbook` | Proposes a workbook of channels you can save |

## Reading an answer

Each answer lists the tools called and whether each succeeded. Below it, **grounding** shows which numbers and IDs in
the answer were found in tool results, and which were not. Treat an ungrounded number as unverified.

Text that comes from uploaded files (channel names, run notes, vehicle messages) is passed to the model as inert data,
and instructions hidden in it are ignored. Attempts are flagged in the grounding panel.

## Models

| Setting | Where the model runs | When to use |
|---|---|---|
| **Local model (air-gapped)**, default | On your network: Ollama or vLLM, any OpenAI-compatible server | Always available; required for classified data |
| **Claude (cloud)** | Anthropic's API | Unclassified programs, when the site allows it and an Org Admin enables it |

The cloud option needs **two** decisions: the site operator sets `ANTHROPIC_API_KEY` on the server (air-gapped sites
never do, so the option cannot be turned on there), and an Org Admin selects **Claude (cloud)** in the Analyst panel
after a confirmation. With Claude, questions and the tool results the Analyst reads are sent to Anthropic. Every
question records the provider and model in the audit log.

## Local model sizing

| Hardware | Model | Experience |
|---|---|---|
| Laptop, 8 GB GPU | `qwen3:8b`, 12k–16k context | Single-step questions in 20–70 s. Can misread multi-step questions. |
| Range server, 24–48 GB GPU | 32B-class open model via vLLM | Recommended for daily use |

Two server settings matter more than the model:

- **Context window.** Ollama defaults to 2,048 tokens and silently drops the beginning of longer prompts, including
  your question. Set `OLLAMA_CONTEXT_LENGTH=16384` (or create a model with `num_ctx 16384`). REDline detects a
  truncated prompt and shows an error rather than a wrong answer.
- **Reasoning.** `LLM_REASONING=none` (the default) turns off the model's step-by-step thinking, which is about 4x
  faster for the same tool call on small GPUs.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `LLM_URL` | `http://host.docker.internal:11434/v1` | OpenAI-compatible model server |
| `LLM_MODEL` | `qwen3:8b` | Local model name |
| `LLM_REASONING` | `none` | Sent as `reasoning_effort`; empty to omit for servers that reject it |
| `ANTHROPIC_API_KEY` | empty | Enables the cloud option for the site |
| `CLAUDE_MODEL` | `claude-opus-5-5` | Cloud model |
