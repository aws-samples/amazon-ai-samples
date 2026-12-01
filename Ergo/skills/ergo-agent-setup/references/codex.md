# Codex (CLI) on Amazon Ergo 1.0

## Set up
1. `uv run <skill-dir>/scripts/ergo.py configure codex`. It backs up files and:
   - adds a provider to `~/.codex/config.toml` (Windows: `%USERPROFILE%\.codex\config.toml`):
     ```toml
     [model_providers.ergo-bedrock]
     name = "Amazon Bedrock (Amazon Ergo 1.0)"
     base_url = "https://bedrock-runtime.us-west-2.amazonaws.com/openai/v1"
     env_key = "ERGO_BEDROCK_API_KEY"
     wire_api = "responses"
     ```
   - adds an `ergo` profile. Newer Codex reads it from `~/.codex/ergo.config.toml`; older Codex reads a
     `[profiles.ergo]` table in `config.toml`. The script tries the new form, and falls back if this Codex
     rejects it:
     ```toml
     model_provider = "ergo-bedrock"
     model = "global.amazon.ergo-1.0"
     model_context_window = 1000000
     model_reasoning_effort = "medium"
     web_search = "disabled"
     sandbox_mode = "workspace-write"

     [sandbox_workspace_write]
     network_access = true
     ```
2. Start Codex with **`uv run <skill-dir>/scripts/ergo.py codex`** (any Codex arguments go after it, e.g.
   `... ergo.py codex resume`). It makes a new short-term Bedrock key on every start and passes it to Codex in
   `ERGO_BEDROCK_API_KEY`. Plain `codex` keeps the user's usual setup.

Tell the user about each setting:
- **`network_access = true`**: Codex's sandbox blocks the network for the commands it runs by default. Anything that
  downloads or uploads (package installs, `git clone`, API calls) then fails with "Could not resolve host". This is only for
  the `ergo` profile. If the user prefers, remove it and approve network commands when Codex asks.
- **`model_context_window = 1000000`**: Amazon Ergo 1.0's context window (prompt plus output). Codex has no built-in
  information about the model, so without it Codex guesses. It prints a harmless
  warning, "Model metadata for Amazon Ergo 1.0 not found".
- **`web_search = "disabled"`**: required. Amazon Ergo 1.0 doesn't support built-in server-side tools such as
  web search, and Codex fails with an error about the `web_search` tool without it.
- **`model_reasoning_effort = "medium"`**: the model's default; `low`, `medium`, `high`, `xhigh` and `max` are accepted.
- Codex has no setting for the output cap, so the model's default (128,000 tokens) applies.
- Don't set `model_auto_compact_token_limit` low. With many plugins, skills or MCP servers, a low limit makes Codex
  compact the conversation almost every turn, and the model loses track of the task.
- `wire_api = "responses"`: Codex talks to Bedrock's OpenAI-compatible Responses API directly, so no proxy is needed.

## Why the launcher instead of an environment variable in the shell profile
Codex needs the key in its environment. Setting it in `~/.zshrc`/`~/.bashrc` or a PowerShell profile breaks in
practice: terminals opened earlier keep the old environment, apps started from the Dock or Start menu never read
shell profiles, and the key expires after 12 hours anyway. `ergo.py codex` avoids all three. If the user insists on
plain `codex --profile ergo`, they must set `ERGO_BEDROCK_API_KEY` from `~/.ergo/bedrock-api-key` in the
same terminal first and refresh it with `ergo.py refresh` every 12 hours.

## Long sessions
The key `ergo.py codex` passes lasts up to 12 hours. For longer sessions, `configure codex --via-proxy` sends Codex
through the local proxy, which renews the key by itself (`references/proxy-mode.md`). Run the same command without
`--via-proxy` to switch back.

## Keep sessions light
- **Start new sessions** for new tasks. `resume` (or forking) carries the whole previous conversation; a resumed
  long session can start a single request at 250k+ tokens, then compacts constantly and loses its place.
- Every enabled MCP server and plugin is sent with every request. For app building, the `ergo` profile can switch
  off servers it doesn't need, e.g. add to the profile file:
  ```toml
  [mcp_servers.some-other-server]
  enabled = false
  ```
  Only do this for servers defined in `config.toml`; Codex rejects an entry for a server it doesn't know
  ("invalid transport").

## Images
Amazon Ergo 1.0 is text-only. Don't attach screenshots in Codex while on this profile; a request with an image fails
with "Model does not support Image modality".
