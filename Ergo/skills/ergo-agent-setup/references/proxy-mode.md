# Proxy mode: keys that renew themselves (optional)

By default Codex and OpenCode call Amazon Bedrock directly with a short-term key that lasts up to 12 hours. A session
that runs longer stops with an authentication error until the key is refreshed and the agent restarted.

Proxy mode avoids that. The agent sends its requests to a small proxy on the user's own machine, and the proxy
attaches a current Bedrock key to each one, making a new key from the AWS credentials every 30 minutes. Long-running
sessions in Claude Code, Codex and OpenCode (including the desktop app) keep working with no restarts. Claude Code
always uses this proxy; for Codex and OpenCode it's opt-in.

## Turn it on
1. Keep the proxy running, either:
   - in a terminal: `uv run <skill-dir>/scripts/ergo.py proxy`, or
   - in the background, starting at login: `uv run <skill-dir>/scripts/ergo.py service install` (macOS LaunchAgent,
     Linux systemd user service, Windows scheduled task). `service status` and `service uninstall` manage it.
2. Point the agent at it:
   - Codex: `uv run <skill-dir>/scripts/ergo.py configure codex --via-proxy`, then start Codex with
     `uv run <skill-dir>/scripts/ergo.py codex` as usual.
   - OpenCode: `uv run <skill-dir>/scripts/ergo.py configure opencode --via-proxy` (add `--make-default` to make it
     the default model), then quit and reopen OpenCode once. It shows up as **Amazon Ergo 1.0 (local proxy)**.
3. To go back to direct connections, run the same `configure` command without `--via-proxy`.

If the proxy isn't running, agents in proxy mode can't reach the model; `ergo.py status` shows its state.

## What the proxy does, and doesn't do
- It **listens on 127.0.0.1 only** (port 4747; `ERGO_PROXY_PORT` changes it). Other machines on the network can't
  reach it, and there's no option to widen it.
- Every request must carry the **local proxy key**, a random value in `~/.ergo/proxy/proxy-key` readable only by the
  user. Requests without it are rejected. The key never appears in an agent config (configs reference the file)
  or in the background-service definition.
- For each request it does two things, and nothing else: **attaches a current Bedrock key**, and **replaces images
  with a short text note** (Amazon Ergo 1.0 accepts text only). It forwards only to Amazon Bedrock Runtime in the
  configured Region.
- **Nothing is stored or logged** about the conversation: message logging is off, there's no database, and
  prompts, responses and keys are never written to disk. The log (`~/.ergo/proxy/proxy.log` for the background
  service, owner-only) holds request lines and "made a new key" notices only.
- The **admin UI and API docs are off**, and the proxy doesn't download anything at startup beyond its own Python
  packages.
- Bedrock keys exist only in the proxy's memory. They're made from the user's own AWS credentials, which never
  leave the machine except to sign requests to AWS.

## When the AWS credentials expire
The proxy can renew keys only while the AWS credentials are valid. Long-lived credentials (access keys, a role
profile) keep it working indefinitely. With temporary credentials (an SSO login, or keys with a session token), the
proxy logs "could not make a new Bedrock API key" once they expire, and requests fail with an authentication error.
The user refreshes the credentials (`aws sso login --profile <name>`, or new keys via `ergo.py credentials`); the
proxy uses them at its next renewal, with no restart. `ergo.py refresh` checks that the credentials work again.
