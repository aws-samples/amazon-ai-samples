# 8. Use Ergo from your application

[Home](../README.md) · previous: [7. Test it](07-test-it.md) · next: [9. Run it day to day](09-run-it-day-to-day.md)

Working request examples, and the handful of settings that decide whether Ergo behaves well in your application.

## The endpoint

| | |
|---|---|
| Address, from inside the cluster | `http://ergo-gpu-llm.ergo-demo.svc.cluster.local/v1` |
| Address, from your machine | `http://127.0.0.1:8000/v1`, after `kubectl -n ergo-demo port-forward --address 127.0.0.1 svc/ergo-gpu-llm 8000:80` |
| API | OpenAI-compatible: `/v1/chat/completions`, `/v1/responses`, `/v1/models` |
| Model name | `ergo` |
| Context | 131,072 tokens |
| API key | none; vLLM accepts any value. See "Before you let anyone else call it" below. |

## Step 1: Send a chat request

Start a port-forward and leave it running:

```bash
kubectl -n ergo-demo port-forward --address 127.0.0.1 svc/ergo-gpu-llm 8000:80 &
```

Send one question:

```bash
curl -s http://127.0.0.1:8000/v1/chat/completions -H 'Content-Type: application/json' -d '{
  "model": "ergo",
  "max_tokens": 1024,
  "messages": [{"role": "user", "content": "What is 17 times 23? Answer in one sentence."}]
}'
```

The reply has two parts. Read them separately:

| Field in `choices[0].message` | Holds |
|---|---|
| `content` | the answer: "17 times 23 is 391." |
| `reasoning` | Ergo's thinking before the answer. Do not show it to users as the answer or parse it as one. |

`usage.completion_tokens` counts both, and `usage.completion_tokens_details.reasoning_tokens` tells you how much was thinking.

## Step 2: Send a tool call

Send a request that offers one tool:

```bash
curl -s http://127.0.0.1:8000/v1/chat/completions -H 'Content-Type: application/json' -d '{
  "model": "ergo",
  "max_tokens": 1024,
  "messages": [{"role": "user", "content": "What is the weather in Columbus, Ohio right now?"}],
  "tools": [{"type": "function", "function": {"name": "get_weather", "description": "Current weather for a city",
             "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]
}'
```

**Example output** (shortened):

> `"finish_reason": "tool_calls",`<br>
> `"message": {`<br>
> `  "role": "assistant",`<br>
> `  "reasoning": "I'm handling a request for the current weather in Columbus, Ohio; I need to ...",`<br>
> `  "tool_calls": [{"id": "chatcmpl-tool-a40dc3c79e4bfc59", "type": "function",`<br>
> `                  "function": {"name": "get_weather", "arguments": "{\"city\": \"Columbus, Ohio\"}"}}]`<br>
> `},`<br>
> `"usage": {"prompt_tokens": 114, "completion_tokens": 84, "completion_tokens_details": {"reasoning_tokens": 64}}`

Your code runs the tool, appends the result as a `tool` message, and sends the conversation again, as with any OpenAI-style API.

## Step 3: Call it from Python

Any OpenAI client works when you point its base URL at the endpoint. From a pod inside the cluster:

```python
from openai import OpenAI

client = OpenAI(base_url="http://ergo-gpu-llm.ergo-demo.svc.cluster.local/v1", api_key="not-used")
r = client.chat.completions.create(
    model="ergo",
    max_tokens=1024,
    messages=[{"role": "user", "content": "Summarise this ticket in two sentences: ..."}],
)
print(r.choices[0].message.content)
```

## Step 4: Connect a coding tool

Codex CLI talks to Ergo through the Responses API. This is the configuration the test harness writes (`bench/coding-agent/agent-run.sh`), with the names changed for readability:

```toml
model = "ergo"
model_provider = "ergo"
model_context_window = 131072

[model_providers.ergo]
name = "Ergo on EKS"
base_url = "http://ergo-gpu-llm.ergo-demo.svc.cluster.local/v1"
env_key = "ERGO_API_KEY"          # any value; vLLM has no key
wire_api = "responses"
```

One thing to switch off: vLLM rejects the format of Codex's `apply_patch` tool (HTTP 400, "custom tools with a grammar format are not
supported"). The harness removes that tool through a model catalog entry (`codex_model_catalog()` in `bench/coding-agent/run_agent_test.py`); Codex then edits
files with ordinary shell commands, which worked on 24 real bugs.

## Six settings that matter

| Setting | Do this | Why |
|---|---|---|
| `max_tokens` | leave room for thinking: 1,024 or more for short answers | Ergo thinks before it answers. With a limit of 64 tokens every answer was cut off before it began. |
| The answer field | read `content`; treat `reasoning` as optional detail | they are separate fields on purpose |
| Conversation shape | keep the beginning of the conversation identical from call to call (system prompt, tools, earlier turns) | the prefix cache reuses it; in the [100-bug coding-agent report](../sample-reports/coding-agent-100-bugs-report.html) about 96% of input tokens came from the cache |
| Parallel requests | send many at once | total speed rose from 60 tokens/s with 1 request to 723 with 32, on the same node at the same price |
| Context | keep each conversation under 131,072 tokens, or raise `--max-model-len` and accept fewer parallel conversations | the KV cache is shared by all live conversations |
| Missing tool calls | when you expected a tool call and the reply has none, retry | in a test of 1,640 calls, about 1 in 100 at 32 parallel tasks came back with the right arguments as plain text and no `tool_calls`; none did at 1 task |

## What speed to expect

Measured on one p6-b200.48xlarge:

| Requests at once | Output tokens per second, all requests together | Cost per 1M output tokens at an example price of $113.67 an hour |
|---|---|---|
| 1 | 60 | about $529 |
| 4 | 163 | about $194 |
| 16 | 411 | about $77 |
| 32 | 723 | about $44 |

These are for the default settings (Marlin). Without `--moe-backend=marlin` the same node gave 77 / 218 / 534 / 932 tokens per second,
about 30% more (a run note, no report is included); chapter 6 has the trade-off.

First token: 0.21 s (median) for a short prompt with one request in the [gate checks report](../sample-reports/gate-checks-report.md), (3 requests; that report does not say whether thinking is counted). Timed to the first non-empty content chunk, the serving-scenarios report shows about 3 s at 1 stream. Long prompts: the first answer token, thinking included, took 3.7 s at 1,000
prompt tokens and 11.2 s at 113,000.

## Before you let anyone else call it

- **vLLM has no authentication.** Any pod in the cluster can call the Service. That is acceptable for a test and not for shared use.
- **Do not put a load balancer or an ingress in front of it as it is.** If other teams or systems need it, add an authenticating layer
  first (an API gateway or a model gateway with per-caller keys), keep it on private networking, and restrict which namespaces may
  reach the Service with a network policy.
- **The dashboards record counts and timings, not content.**
