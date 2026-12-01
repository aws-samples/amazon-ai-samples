# ergo-agent-setup

A coding-agent skill that sets up **Claude Code, Codex and OpenCode** to use the **Amazon Ergo 1.0** model on Amazon
Bedrock, with your own AWS credentials: no long-term API key, nothing to create in the Bedrock console. Your current
model stays available.

## Install this skill
Unzip it into your coding agent's skills folder (`~/.claude/skills/`, `~/.codex/skills/` or
`~/.config/opencode/skills/`; on Windows `%USERPROFILE%\...`), restart the agent, and ask:

> Set up Amazon Ergo 1.0 for my coding agents.

The agent follows `SKILL.md`. It will ask you to type your AWS credentials into your own terminal, never into the
chat.

## Requirements
- macOS, Linux or Windows, with Python 3.9+.
- [uv](https://docs.astral.sh/uv/) (the agent can install it).
- AWS credentials for an account with access to Amazon Ergo 1.0 on Amazon Bedrock, and the IAM permissions
  `bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream` on its inference profiles
  (`references/aws-credentials.md` has the policy).

## Contents
- `SKILL.md`: the steps the agent follows.
- `references/`: per-agent details, AWS credentials, troubleshooting.
- `scripts/ergo.py`: credentials, access check, short-term keys (including `refresh` when one expires), per-agent
  config, launchers for Codex, OpenCode and Claude Code, and the Claude Code proxy. Run with `uv run`.
- `scripts/claude-ergo.sh`: the Claude Code proxy and launcher as one shell script (macOS/Linux).
- `scripts/ergo_litellm_hooks.py`: the local proxy's hook (renews the Bedrock key, replaces images).
- `references/proxy-mode.md`: optional proxy mode for Codex and OpenCode, and what the proxy does and doesn't do.
