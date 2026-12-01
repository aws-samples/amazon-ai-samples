# OpenCode (desktop app or CLI) on Amazon Ergo 1.0

## Set up
1. `uv run <skill-dir>/scripts/ergo.py token`: writes the short-term Bedrock key to `~/.ergo/bedrock-api-key`.
2. `uv run <skill-dir>/scripts/ergo.py configure opencode` (add `--make-default` only if the user wants Amazon Ergo 1.0 as
   OpenCode's default). It backs up and edits `~/.config/opencode/opencode.json` (Windows:
   `%USERPROFILE%\.config\opencode\opencode.json`), keeping everything else:
   ```json
   "provider": {
     "bedrock-runtime": {
       "npm": "@ai-sdk/openai-compatible",
       "name": "Amazon Bedrock (Amazon Ergo 1.0)",
       "options": {
         "baseURL": "https://bedrock-runtime.us-west-2.amazonaws.com/openai/v1",
         "apiKey": "{file:/Users/<you>/.ergo/bedrock-api-key}"
       },
       "models": {
         "global.amazon.ergo-1.0": {
           "name": "Amazon Ergo 1.0",
           "attachment": false,
           "modalities": { "input": ["text"], "output": ["text"] },
           "limit": { "context": 1000000, "output": 32000 },
           "options": { "reasoningEffort": "medium" }
         }
       }
     }
   }
   ```
3. **Quit OpenCode completely and reopen it.** The desktop app runs a background service that keeps the config it
   started with; closing the window isn't enough. Then pick **Amazon Bedrock (Amazon Ergo 1.0) → Amazon Ergo 1.0**
   (`/models` in the CLI or TUI).

Why these settings:
- **`apiKey` from a file, with a full path**: the key never sits in the config, and refreshing it only means rewriting
  the file. The full path matters because the background service may not expand `~`.
- **`limit`**: OpenCode has no built-in entry for this model. The context is Amazon Ergo 1.0's real window (prompt plus
  output). The output cap of 32,000 is a choice, not the model's maximum (128,000): the account quota reserves the
  full cap at the start of every request, so a lower cap lets more requests run. Don't go below about 8,192:
  reasoning counts toward output and a small cap can end before any answer text.
- **`reasoningEffort: "medium"`**: the model's default. `low`, `medium`, `high`, `xhigh` and `max` are accepted.
- **Text-only (`attachment: false`, text modalities)**: Amazon Ergo 1.0 rejects images ("Model does not support Image
  modality"). Without this, one image in a conversation (a pasted screenshot, or the agent opening a PNG) makes every
  later message in that session fail. The session can't be recovered; start a new one.

## Every 12 hours
The key expires after at most 12 hours (sooner if the AWS credentials do). Errors look like `401` /
`403 UnrecognizedClientException` / "The security token included in the request is invalid".
- **Desktop app:** run `uv run <skill-dir>/scripts/ergo.py refresh`, then quit OpenCode completely and reopen it.
- **CLI or TUI:** start it with `uv run <skill-dir>/scripts/ergo.py opencode [opencode args]`. It writes a new key
  before every start, so it never runs on an expired one (arguments pass through, e.g. `... opencode run "hi"`).

## No restarts: proxy mode
`configure opencode --via-proxy` adds **Amazon Ergo 1.0 (local proxy)**, which goes through the local proxy that
renews the key by itself. The desktop app then never needs `refresh` or a restart for an expired key, as long as
the proxy is running (`references/proxy-mode.md`).

## CLI
If only the desktop app is installed, its CLI is bundled inside it (macOS:
`/Applications/OpenCode.app/Contents/Resources/opencode-cli`). A quick test:
`opencode run --model bedrock-runtime/global.amazon.ergo-1.0 "Reply with OK"`.
