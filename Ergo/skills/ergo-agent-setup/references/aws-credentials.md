# AWS credentials for Amazon Ergo 1.0

Amazon Ergo 1.0 is served by Amazon Bedrock Runtime through its OpenAI-compatible endpoint,
`https://bedrock-runtime.<region>.amazonaws.com/openai/v1`, using a cross-Region inference profile:

| Inference profile ID | Requests are served in |
|---|---|
| `global.amazon.ergo-1.0` (default) | Any commercial AWS Region |
| `us.amazon.ergo-1.0` | US Regions only |

`ergo.py` calls from **us-west-2** by default (`--region` or `ERGO_REGION` to change it) and uses
`global.amazon.ergo-1.0` (set `ERGO_MODEL_ID=us.amazon.ergo-1.0` to keep requests in the US). The base model ID
`amazon.ergo-1.0` can't be called directly.

## What the user needs
- An AWS account that has access to Amazon Ergo 1.0.
- An AWS identity (IAM user, role or SSO permission set) with this IAM policy (or one that includes it):
  ```json
  {
    "Version": "2012-10-17",
    "Statement": [
      {
        "Effect": "Allow",
        "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
        "Resource": [
          "arn:aws:bedrock:*:*:inference-profile/us.amazon.ergo-1.0",
          "arn:aws:bedrock:*:*:inference-profile/global.amazon.ergo-1.0",
          "arn:aws:bedrock:*::foundation-model/amazon.ergo-1.0",
          "arn:aws:bedrock:::foundation-model/amazon.ergo-1.0"
        ]
      }
    ]
  }
  ```

If they don't have this, they can't use Amazon Ergo 1.0. They can keep using their current model.

## Getting the credentials onto the machine (the user does this, never through the chat)
Pick one:
1. **Access keys:** run `uv run ergo.py credentials` in their own terminal. It asks for the access key ID, the secret
   access key (hidden) and an optional session token, and saves them as the AWS profile `ergo` in
   `~/.aws/credentials` (Windows: `%USERPROFILE%\.aws\credentials`), readable only by them. `ergo.py` uses the
   `ergo` profile automatically when it exists.
2. **An existing AWS CLI profile**: pass `--profile <name>` to every `ergo.py` command.
3. **AWS IAM Identity Center (SSO)**: `aws configure sso` once, `aws sso login --profile <name>` when it expires,
   and `--profile <name>` on `ergo.py` commands. (Needs the AWS CLI v2.)
4. **Environment variables** (`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`) also work; `ergo.py`
   uses the standard AWS credential chain.

## How the model key works (no long-term key)
`ergo.py` turns the AWS credentials into a **short-term Bedrock API key** with the public
`aws-bedrock-token-generator` library. The key lasts up to **12 hours**, or until the AWS credentials expire if
that's sooner. Nothing needs to be created in the Bedrock console.

- `ergo.py check`: makes a key and sends one small request. Use it first.
- `ergo.py token`: writes a fresh key to `~/.ergo/bedrock-api-key` (owner-only) for OpenCode.
- `ergo.py refresh`: the same, but also checks the new key against the model and says what to restart. Agents run
  this when a key expires.
- `--profile` and `--region` are remembered in `~/.ergo/settings.json` after the first run that makes a key, so
  later commands don't need them.
- Codex (`ergo.py codex`) gets a new key every time it starts. OpenCode reads the file when it
  starts, so after `ergo.py token` it must be restarted. The Claude Code proxy makes its own key when it starts;
  restart the proxy after 12 hours.

The key is passed to each agent under its own name (never `AWS_BEARER_TOKEN_BEDROCK`). Setting
`AWS_BEARER_TOKEN_BEDROCK` in a shell profile makes every Bedrock tool on the machine, including Claude Code in
Bedrock mode, use that key instead of the user's AWS credentials.

## Reading `ergo.py check`
| Result | Meaning | Fix |
|---|---|---|
| `OK` | Ready | Configure the agents |
| no usable AWS credentials | Nothing found, or the profile name is wrong | `ergo.py credentials`, or `--profile` |
| 400 "The provided model identifier is invalid" | Wrong model ID, unsupported Region, or the account isn't enabled for Amazon Ergo 1.0 yet | Use `global.amazon.ergo-1.0` or `us.amazon.ergo-1.0`; otherwise keep the current model |
| 401 / 403 `UnrecognizedClientException` / key rejected | The AWS credentials expired | Refresh them (new keys, or `aws sso login`), then `ergo.py refresh` |
| 403 `AccessDeniedException` | Missing IAM permissions | Ask the account admin for the policy above |
| 429 `ThrottlingException` | The account's quota is used up for now | Try again later, or request a quota increase |
| 5xx | Server error | Try again in a few minutes |
| network error | No route to `bedrock-runtime.<region>.amazonaws.com` | Check internet, proxy, firewall |

## Long-term Bedrock API keys (not needed)
A long-term key from the Bedrock console (**API keys**) also works for OpenCode if the user already has one: they
save it to `~/.ergo/bedrock-api-key` themselves (it's a secret; `chmod 600` on macOS/Linux). Prefer the short-term
keys from `ergo.py`: long-term keys are IAM service-specific credentials that some accounts deactivate
automatically, which shows up later as an authentication error until someone reactivates the key.
