# Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ergo.py check`: no usable AWS credentials | No credentials, wrong profile name, or expired SSO login | `ergo.py credentials` (own terminal), `--profile <name>`, or `aws sso login --profile <name>` |
| `401` "The security token included in the request is expired" (Codex retries, then stops) | The AWS credentials are temporary and have expired; a new key made from them doesn't work either | Refresh the AWS credentials (`aws sso login`, or new temporary keys via `ergo.py credentials`), then start the agent again |
| `401`/`403 UnrecognizedClientException` / "The security token included in the request is invalid" | The short-term Bedrock key or the AWS credentials expired (12 hours at most). With a long-term console key: the key was deactivated | `ergo.py refresh`, then restart the agent (quit and reopen the OpenCode app; restart the Claude Code proxy). Codex via `ergo.py codex` and the OpenCode CLI via `ergo.py opencode` get a new key on every start. Refresh expired AWS credentials first |
| `403 AccessDeniedException` | The AWS identity lacks permissions | Attach the policy in `references/aws-credentials.md` (`bedrock:InvokeModel`, `bedrock:InvokeModelWithResponseStream` on the Amazon Ergo 1.0 inference profiles) |
| `400` "The provided model identifier is invalid" | Wrong model ID (the base ID `amazon.ergo-1.0` can't be called), an unsupported Region, or the account isn't enabled for Amazon Ergo 1.0 | Use `global.amazon.ergo-1.0` or `us.amazon.ergo-1.0` from a supported Region; otherwise keep the current model |
| `429 ThrottlingException` | The account's quota is used up for now | Try again later, lower the output cap, or request a quota increase |
| Empty answer (`finish_reason: "length"`, `status: "incomplete"`) | The output limit was used up by reasoning before any answer text | Allow at least 8,192 output tokens (the configs use 32,000) |
| Codex: "Missing environment variable: `ERGO_BEDROCK_API_KEY`" | Codex was started with plain `codex --profile ergo` | Start it with `ergo.py codex` |
| Codex: "Error loading config.toml: --profile `ergo` cannot be used while … contains legacy `[profiles.ergo]`" | Both profile forms exist | Keep one: delete the `[profiles.ergo]` table or the `ergo.config.toml` file, then rerun `ergo.py configure codex` |
| Codex: "invalid transport" when loading the config | A `[mcp_servers.X] enabled = false` entry for a server that isn't defined in `config.toml` (e.g. one from a plugin) | Remove that entry |
| Codex: "Incomplete response returned, reason: max_output_tokens" | The conversation filled the context window, leaving no room for the answer | Start a new session (or `/compact`); don't resume very long sessions |
| Codex: compacts constantly, forgets tools or the task, says tools "aren't available" | Too much is sent with every request (old resumed history, many plugins, skills and MCP servers), or a low `model_auto_compact_token_limit` | New session; remove a low compact limit; disable unneeded MCP servers in the profile |
| Codex: "Could not resolve host" when a command uses the network | The sandbox blocks network access | `network_access = true` under `[sandbox_workspace_write]` in the ergo profile (set by `configure codex`) |
| OpenCode: "Missing 'authorization' or 'x-api-key' header" | The background service started before the key file existed, or can't read the path | Use a full path in `{file:...}` (set by `configure opencode`), `ergo.py token`, then quit and reopen OpenCode |
| OpenCode: "Model does not support Image modality", and the session stays stuck | An image is in the conversation; Amazon Ergo 1.0 is text-only | Mark the model text-only (set by `configure opencode`) and start a new session |
| Claude Code: 401 from the proxy | Claude Code's auth token doesn't match the proxy's key | Start Claude Code with `ergo.py claude` (or `claude-ergo.sh`), which uses the matching key |
| Claude Code: "The proxy isn't running" | `ergo.py claude` needs the proxy | Start `ergo.py proxy` in another terminal |
| A setting "doesn't take effect" | The agent (or its background service) is still running with the old config or environment | Fully quit and restart it; open a new terminal |
| Proxy mode: "The Amazon Ergo 1.0 proxy isn't running", or OpenCode/Codex can't connect to `127.0.0.1:4747` | The proxy isn't running | `ergo.py proxy` in a terminal, or `ergo.py service install` once; `ergo.py status` shows its state |
| Proxy log: "could not make a new Bedrock API key" | The AWS credentials expired (for example an SSO login) | Refresh them (`aws sso login --profile <name>`); the proxy uses them at its next renewal. `ergo.py refresh` confirms |
| `ergo.py claude` says the proxy isn't running although something listens on the port | Another program uses that port | Set `ERGO_PROXY_PORT` to a free port for both `proxy` and the agents, then reconfigure (`configure ... --via-proxy`) |
