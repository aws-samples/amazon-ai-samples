---
name: ergo-agent-setup
description: Set up Claude Code, Codex and/or OpenCode to use the Amazon Ergo 1.0 model on Amazon Bedrock with the user's own AWS credentials (short-term keys, nothing to create in the Bedrock console). Use when someone says "set up Amazon Ergo 1.0", "use ergo in Codex / OpenCode / Claude Code", or "connect my coding agent to Bedrock". Works on macOS, Linux and Windows.
version: 3.2.0
tags: [setup, amazon-bedrock, amazon-ergo, codex, opencode, claude-code]
---

# Set up Amazon Ergo 1.0 in Claude Code, Codex and OpenCode

## What this does
Configures each installed coding agent to run on **Amazon Ergo 1.0** on Amazon Bedrock, next to the model the user
already has. The only thing needed from the user is **AWS credentials** for an account that can use Amazon Ergo 1.0 on
Amazon Bedrock. Without them, the user can't use Amazon Ergo 1.0, but can keep using their current model.

Each agent is configured for Amazon Ergo 1.0's limits, so it works without further tuning:

| Limit | Amazon Ergo 1.0 | How the agents are set |
|---|---|---|
| Context | 1,000,000 tokens (prompt plus output) | Declared to Codex, OpenCode and Claude Code |
| Output | Up to 128,000 tokens; reasoning counts toward it | OpenCode and Claude Code cap each response at 32,000 (the quota reserves the full cap); Codex can't set a cap |
| Reasoning | Always on; effort `low`, `medium` (default) or `high` | Set to `medium` in Codex, OpenCode and the Claude Code proxy |
| Input | Text only | OpenCode marks the model text-only; the Claude Code proxy replaces images with a note |

The agents call Amazon Bedrock Runtime's OpenAI-compatible endpoint in **us-west-2** (change with `--region` or
`ERGO_REGION`) using the inference profile **`global.amazon.ergo-1.0`**, which can be served in any commercial Region.
To keep requests in US Regions, set `ERGO_MODEL_ID=us.amazon.ergo-1.0`. The ID lives in one place (`MODEL` in
`scripts/ergo.py` and `scripts/claude-ergo.sh`); the model is shown as **Amazon Ergo 1.0** everywhere else.

Paths below are relative to this skill's folder (`<skill-dir>`). `<py>` is `python3` on macOS/Linux and `py` on
Windows. `uv run` works the same on every OS.

## Rules you MUST follow
1. **Never ask for, accept, echo or store secrets in the chat** (AWS keys, Bedrock API keys). The user types them
   into their own terminal (`ergo.py credentials`). If they paste one, tell them to revoke it and create a new one.
2. **Back up before editing** an agent's config (the scripts do this; if you edit by hand, copy the file first).
3. **Don't change the user's default model** unless they ask. Add Amazon Ergo 1.0 next to what they have.
4. **Explain each config change in one line** as you make it, especially Codex's sandbox network setting.
5. Work out which agents are installed before starting (`claude --version`, `codex --version`, `opencode --version`,
   or the OpenCode desktop app). Only set up those, or the ones the user names.

## Step 0: prerequisites (once)
- **Python 3.9+** (`<py> --version`).
- **uv**. Install it if `uv --version` fails:
  - macOS/Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`
  - Windows (PowerShell): `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
  Then open a new terminal.

## Step 1: AWS credentials
**Ask:** "Do you have AWS credentials (an access key, or an AWS CLI profile / SSO login) for an AWS account that has
access to the Amazon Ergo 1.0 model on Amazon Bedrock?"
- **No / not sure:** say "You can't use Amazon Ergo 1.0 without AWS access to it. You can keep using your current
  model." Stop here.
- **Yes, as an existing AWS CLI profile or SSO:** use `--profile <name>` on every `ergo.py` command below (for SSO,
  the user runs `aws sso login --profile <name>` first).
- **Yes, as keys:** ask the user to run this **in their own terminal** and type the keys when prompted:
  `uv run <skill-dir>/scripts/ergo.py credentials`
  Details and the IAM permissions needed: `references/aws-credentials.md`.

## Step 2: check access
`uv run <skill-dir>/scripts/ergo.py check`. It makes a short-term Bedrock API key from the AWS credentials and sends
one tiny request. On anything but `OK`, relay its message (it says what's wrong: expired credentials, missing
permission, model not enabled for the account). If the model isn't available to the account, tell the user they can
keep using their current model, and stop.

## Step 3: configure each installed agent
Read the agent's reference first.

| Agent | Command | Start it with | Reference |
|---|---|---|---|
| Codex | `uv run <skill-dir>/scripts/ergo.py configure codex` | `uv run <skill-dir>/scripts/ergo.py codex` | `references/codex.md` |
| OpenCode | `uv run <skill-dir>/scripts/ergo.py token` then `... configure opencode` | Desktop app: model **Amazon Ergo 1.0**; CLI/TUI: `uv run <skill-dir>/scripts/ergo.py opencode` | `references/opencode.md` |
| Claude Code | `uv run <skill-dir>/scripts/ergo.py configure claude` | terminal 1: `... ergo.py proxy`; terminal 2: `... ergo.py claude` (on macOS/Linux, `scripts/claude-ergo.sh proxy` and `scripts/claude-ergo.sh` do the same) | `references/claude-code.md` |

No long-term API key and no Bedrock console step is needed: `ergo.py` derives a short-term Bedrock API key (valid up
to 12 hours) from the AWS credentials whenever needed.

**Optional: keys that renew themselves.** Claude Code goes through a local proxy that makes a new key every 30
minutes, so its sessions never stop on an expired key. Codex and OpenCode can use the same proxy: offer it to users
who run long sessions, and explain that the proxy must then be running whenever they use the agent.
`... configure codex --via-proxy`, `... configure opencode --via-proxy`, and `... ergo.py service install` to run
the proxy in the background at login. Details, and exactly what the proxy does and doesn't do (loopback only,
needs the local key, no logging of conversations): `references/proxy-mode.md`.

## Step 4: verify
Run a one-line prompt in each agent ("Reply with OK"). Tell the user how to start it next time, and the 12-hour key
rule for their agent (table above, and each reference).

## When a key expires (any time later)
Every key is short-term: it lasts up to 12 hours, or less if the AWS credentials expire first. When an agent reports
`401`, `403 UnrecognizedClientException`, or "The security token included in the request is expired/invalid":
1. Run `uv run <skill-dir>/scripts/ergo.py refresh`. It reuses the AWS profile and Region from earlier runs, makes a
   new key, checks it against the model, and prints what to restart.
2. If it says the AWS credentials are missing or expired, ask the user to refresh them **in their own terminal**
   (`aws sso login --profile <name>`, or new keys via `ergo.py credentials`), then run `refresh` again.
3. Tell the user to restart the agent that failed: quit and reopen the OpenCode desktop app (the OpenCode CLI via
   `ergo.py opencode`, and Codex via `ergo.py codex`, make a new key on every start).
4. Claude Code, and agents set up `--via-proxy`, need no restart: the proxy renews its key by itself and picks up
   refreshed AWS credentials at its next renewal. If those agents fail, check the proxy is running
   (`ergo.py status`). For users who keep hitting expired keys, suggest proxy mode (`references/proxy-mode.md`).

If the agent that lost its key is the one you are running on, you can't run commands: the user runs
`ergo.py refresh` in a terminal.

## When something goes wrong
`references/troubleshooting.md` lists every known problem with its cause and fix (keys expiring, environment
variables not reaching an app, images with a text-only model, oversized sessions, quota limits).
