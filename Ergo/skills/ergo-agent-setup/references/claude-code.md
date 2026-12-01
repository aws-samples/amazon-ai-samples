# Claude Code on Amazon Ergo 1.0

Claude Code speaks the Anthropic Messages API, so a small local LiteLLM proxy translates its requests for Bedrock's
OpenAI-compatible endpoint. `ergo.py` runs the proxy and launches Claude Code against it. (This is the `claude-ergo.sh`
approach, rewritten in Python so it also runs on Windows.)

## Set up and run
1. `uv run <skill-dir>/scripts/ergo.py configure claude`: writes `~/.ergo/proxy/claude-settings.json` and a random
   local proxy key (owner-only).
2. Terminal 1, left open: `uv run <skill-dir>/scripts/ergo.py proxy`. It makes a short-term Bedrock key from the AWS
   credentials and starts LiteLLM (`litellm[proxy]==1.108.1`, fetched by uv) on `127.0.0.1:4747` (this machine only). It's ready when
   the log shows the proxy started. Set `ERGO_PROXY_PORT` to use another port (for both commands).
3. Terminal 2, from the project folder: `uv run <skill-dir>/scripts/ergo.py claude` (Claude Code arguments go after
   it). This runs Claude Code with Amazon Ergo 1.0 for the main model and subagents. Plain `claude` keeps the user's
   usual setup.

### claude-ergo.sh (macOS / Linux)
`scripts/claude-ergo.sh` is the same setup as one shell script, for users who prefer it to `ergo.py`: `./claude-ergo.sh proxy` in
terminal 1, `./claude-ergo.sh [claude args]` in terminal 2. It uses the same hook, port (`ERGO_PROXY_PORT`), settings and
`~/.ergo/proxy` folder, so the two can be mixed. It needs `uv`, `curl` and `openssl`, and picks AWS credentials
from `$AWS_PROFILE`, else the `ergo` profile if it exists, else the default chain. Windows: use `ergo.py`.

## What the proxy does
LiteLLM translates Claude Code's Anthropic Messages requests to Amazon Bedrock's OpenAI-compatible **Responses API**.
That route passes the model's earlier reasoning back to it on later turns. The reasoning effort (`medium`) is
pinned in the proxy config, because LiteLLM drops the `reasoning_effort` parameter on this route.

`scripts/ergo_litellm_hooks.py` changes one thing before a request leaves the machine: Amazon Ergo 1.0 is
text-only, so image parts (including images inside tool results) are replaced with a one-line note instead of
failing the whole conversation.

Other settings `ergo.py claude` applies: `ANTHROPIC_BASE_URL` points at the proxy, all model slots (Opus, Sonnet,
Haiku, subagents) are Amazon Ergo 1.0, `fallbackModel` is empty (so Claude Code never switches to a Claude model
the proxy can't serve), the context window is Amazon Ergo 1.0's
1,000,000 tokens (`CLAUDE_CODE_MAX_CONTEXT_TOKENS`, since Claude Code doesn't know this model), the output cap is
32,000 tokens per response (`CLAUDE_CODE_MAX_OUTPUT_TOKENS`; the model allows 128,000, but the account quota
reserves the full cap on every request), the model picker shows "Amazon Ergo 1.0", nonessential traffic is off, and `CLAUDE_CODE_USE_BEDROCK`,
`AWS_BEARER_TOKEN_BEDROCK` and `ANTHROPIC_API_KEY` are removed from Claude Code's environment so they can't send
requests around the proxy.

A `[claude-code:unrecognized_model]` line in `-p` output is harmless: it only says Claude Code has no built-in
entry for Amazon Ergo 1.0.

## Keys renew by themselves
The proxy makes a new short-term Bedrock key every 30 minutes from the AWS credentials, so a long Claude Code session
doesn't stop on an expired key. Only if the AWS credentials themselves expire (for example an SSO login) do requests
start failing: refresh the credentials, then run `ergo.py refresh` to check them. The proxy picks them up at its next
key renewal. The same proxy can serve Codex and OpenCode too: see `references/proxy-mode.md`.

## Claude Code in VS Code
The extension doesn't use `ergo.py claude`. In each project where they want Amazon Ergo 1.0, the user can create
`.claude/settings.local.json` with the `env` block from `~/.ergo/proxy/claude-settings.json` (it holds the local
proxy key, so don't commit it), keep the proxy running, and start a new conversation.
