# Cookbook: Web search for coding agents with Amazon Ergo 1.0

**Let the agent look it up.** Amazon Ergo 1.0 has a built-in web search tool on Amazon Bedrock's OpenAI-compatible Responses API. This recipe turns it on in Codex CLI and Claude Code, so Ergo can check current documentation while it codes instead of relying on what it remembers. OpenCode has no setting for that tool, so for OpenCode the recipe uses Amazon Bedrock AgentCore web search as an MCP tool instead, in one of two ways: through a small local MCP server, or as a managed tool behind an AgentCore Gateway. The cookbook also includes an example: Ergo uses web search to update a Lambda settings checker to AWS Lambda's November 2026 limits.

Each harness has its own section in Part 1, with everything it needs: IAM permissions, credentials, settings and a check that search is real. Set up only the one you use.

## What you get

-   Ergo can search the web and open pages while it works. AWS runs the searches and returns the content to the model, so nothing on your machine connects to the websites.

-   Every search and every page Ergo opened appears in the harness's output, so you can see what it read before it wrote the code.

-   Ergo works from the current documentation, not from what it learned in training. In the example, it found Lambda's November 2026 limits, including the 14-minute limit for Amazon MQ and Amazon DocumentDB event sources that the main timeout page lists only as an exception.

## How it works

There are two ways for Ergo to search, depending on the harness:

```mermaid
flowchart LR
    subgraph builtin ["Ergo's built-in web search: Codex CLI, Claude Code + LiteLLM"]
        A1["Harness"] -- "Responses API request<br/>with the web_search tool" --> B1["Amazon Bedrock"]
        B1 -- "search, open page" --> B1
        B1 -- "answer + web_search_call records" --> A1
    end
    subgraph mcp ["MCP tool: OpenCode"]
        A2["OpenCode"] -- "Responses API request" --> B2["Amazon Bedrock (Ergo)"]
        B2 -- "tool call: web_search" --> A2
        A2 -- "MCP" --> C2["AgentCore web search<br/>(local MCP server, or AgentCore Gateway)"]
        C2 -- "results" --> A2
    end
```

-   **Built-in search.** The harness only declares the `web_search` tool in its requests. When Ergo decides to search, Bedrock runs the search or opens the page, gives the content to Ergo and returns a `web_search_call` record to the harness with the query or URL.

-   **MCP tool.** OpenCode lists a web search tool among its own tools. When Ergo calls it, OpenCode runs it through Amazon Bedrock AgentCore web search and sends the results back to Ergo. AgentCore searches a web index that Amazon operates; queries aren't sent to a third-party search engine.

## Choose your setup

| Setup | Search | Ergo is called with | Search is authorized by | Section |
|---|---|---|---|---|
| Codex CLI 0.166.0 | Ergo's built-in | A short-term Bedrock API key | `bedrock-websearch:*` on the key's identity | [Codex CLI](#codex-cli) |
| Claude Code 2.1.310 through LiteLLM | Ergo's built-in | AWS credentials, by LiteLLM | `bedrock-websearch:*` on LiteLLM's identity | [Claude Code through LiteLLM](#claude-code-through-litellm) |
| OpenCode 2.x | AgentCore Web Search API, through a local MCP server | A short-term Bedrock API key | `bedrock-agentcore:InvokeWebSearch` on the MCP server's identity | [OpenCode with a local MCP server](#opencode-with-a-local-mcp-server-agentcore-web-search-api) |
| OpenCode 2.x | Web Search Tool on an AgentCore Gateway | A short-term Bedrock API key | An OAuth token for the gateway; the gateway's own role calls search | [OpenCode with an AgentCore Gateway](#opencode-with-an-agentcore-gateway-web-search-tool) |

The two OpenCode setups work with any model OpenCode can use, not only Ergo.

## Before you start

-   **An AWS account with access to Amazon Ergo 1.0** through a cross-Region inference profile. The examples use `us.amazon.ergo-1.0`, which serves requests in US Regions only; `global.amazon.ergo-1.0` serves them in any commercial Region and works the same way. The policies below allow both.

    With `us.amazon.ergo-1.0`, you can call it from `us-east-1`, `us-east-2` or `us-west-2`, and Bedrock routes each request to one of `us-east-1`, `us-east-2`, `us-west-1` or `us-west-2`. The examples call from `us-east-1`, where we tested everything; in another Region, change the Region in the URLs, ARNs and settings to yours. We haven't tested Ergo's built-in web search or the AgentCore Web Search API outside `us-east-1`. The AgentCore Web Search Tool connector is available in all three source Regions.

-   **AWS credentials on your computer**, for an identity you can attach the policy from your harness's section to.

-   **[uv](https://docs.astral.sh/uv/) and Python 3**, to make short-term keys and to run the example.

## Part 1: Set up your harness

### Codex CLI

Codex sends Ergo's built-in `web_search` tool with every request, and Bedrock runs the searches.

**You need:** [Codex CLI](https://github.com/openai/codex) 0.166.0 or later.

#### 1. Allow Ergo and web search in IAM

Attach this policy to the identity whose AWS credentials you'll make the key from:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ShortTermBedrockKey",
      "Effect": "Allow",
      "Action": "bedrock:CallWithBearerToken",
      "Resource": "*"
    },
    {
      "Sid": "InvokeErgo",
      "Effect": "Allow",
      "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
      "Resource": [
        "arn:aws:bedrock:*:<ACCOUNT_ID>:inference-profile/us.amazon.ergo-1.0",
        "arn:aws:bedrock:*:<ACCOUNT_ID>:inference-profile/global.amazon.ergo-1.0",
        "arn:aws:bedrock:*::foundation-model/amazon.ergo-1.0",
        "arn:aws:bedrock:*:<ACCOUNT_ID>:project/default"
      ]
    },
    {
      "Sid": "ErgoWebSearch",
      "Effect": "Allow",
      "Action": [
        "bedrock-websearch:InvokeSearch",
        "bedrock-websearch:InvokeFetch",
        "bedrock-websearch:ExternalWebAccess"
      ],
      "Resource": "*"
    }
  ]
}
```

-   `bedrock:CallWithBearerToken` lets the identity use a Bedrock API key.

-   `project/default` is your account's default Bedrock project. The Responses API checks `bedrock:InvokeModel` on it as well as on the model.

-   The [web search actions](https://docs.aws.amazon.com/bedrock/latest/userguide/security-web-search.html) are checked each time Ergo searches (`InvokeSearch`) or opens a page (`InvokeFetch`, plus `ExternalWebAccess`). Codex's `web_search = "live"` asks Bedrock to fetch pages from the live web when they aren't cached (`external_web_access: true`), which needs `ExternalWebAccess`. With `web_search = "cached"`, Codex sends `external_web_access: false`, pages come only from Bedrock's cache, and you can leave `ExternalWebAccess` out.

> [!WARNING]
> **A missing web search permission fails the whole request.** In our tests, the first search or page open that the policy didn't allow ended the request with `HTTP 403` and *"You don't have access to the model with the specified model ID."* Ergo didn't get to continue without the result. See [IAM tests](#reference-iam-tests-for-ergos-built-in-web-search).

#### 2. Get a short-term Bedrock API key

Codex reads the key from `AWS_BEARER_TOKEN_BEDROCK`. Make one from your AWS credentials; it lasts at most 12 hours, and no longer than the credentials it was made from:

```bash
export AWS_BEARER_TOKEN_BEDROCK=$(uv run --quiet --with aws-bedrock-token-generator python -c \
  "from aws_bedrock_token_generator import provide_token; print(provide_token(region='us-east-1'))")
```

Keep the key out of files and shell history you share. It can call any Bedrock model your identity can.

#### 3. Configure Codex

Copy `codex/config.toml` to `~/.codex/config.toml`, or merge it with your existing settings. The parts that matter:

```toml
model = "us.amazon.ergo-1.0"
model_provider = "ergo"
web_search = "live"                  # Ergo's built-in search, run by Bedrock

[model_providers.ergo]
name = "Ergo on Bedrock"             # any name except "Amazon Bedrock"
base_url = "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1"
env_key = "AWS_BEARER_TOKEN_BEDROCK"
wire_api = "responses"
```

-   `web_search = "live"` adds the Responses API's `web_search` tool to each request. Use `"cached"` for cached pages only, or `"disabled"` to turn search off.

-   The provider must not be named `Amazon Bedrock`. Codex treats a provider with exactly that name as its built-in Bedrock provider, which signs requests with AWS credentials and ignores the API key.

-   The sample keeps the agent's commands off the network (`sandbox_mode = "workspace-write"`, `network_access = false`). Search still works, because Bedrock runs it.

Start Codex in your project with `codex`. When Ergo searches, Codex shows the query or the page it opened.

#### 4. Check that search is real

Run a question that only a current page answers:

```bash
codex exec --json "Use web search to find the maximum function timeout for a Lambda function invoked by an Amazon MQ event source mapping. Quote the sentence from the AWS docs and give the URL." < /dev/null
```

Each search is an item of type `web_search`, with `action.type` set to `search` (with the queries) or `open_page` (with the URL):

```json
{"type":"item.completed","item":{"type":"web_search","action":{"type":"open_page","url":"https://docs.aws.amazon.com/lambda/latest/dg/with-mq.html"}}}
```

The answer should quote [the 14-minute sentence](#what-a-real-answer-looks-like). No `web_search` item means no search, whatever the answer says.

#### If something goes wrong

| Symptom | Likely cause | Fix |
|---|---|---|
| HTTP 401 or 403 from Bedrock on every request | The key has expired, or its identity may not invoke Ergo 1.0 in your Region | Make a new key, and check the `InvokeErgo` statement |
| `not authorized to perform: bedrock:InvokeModel on resource: …:project/default` | The policy doesn't include the default project | Add `project/default` to `InvokeErgo` |
| HTTP 403 *"You don't have access to the model with the specified model ID"* only when Ergo searches | The policy doesn't allow a web search action Ergo used | Add the `ErgoWebSearch` statement |
| `Model metadata for us.amazon.ergo-1.0 not found` | Codex has no built-in entry for Ergo | Expected. `model_context_window` and `model_auto_compact_token_limit` in `codex/config.toml` cover what it needs |
| Codex signs requests with AWS credentials instead of the key | The provider is named `Amazon Bedrock` | Rename it |
| `codex exec` waits for input | It reads stdin when stdin isn't a terminal | Redirect it: `codex exec ... < /dev/null` |

### Claude Code through LiteLLM

Claude Code speaks Anthropic's Messages API, so it reaches Ergo through a [LiteLLM](https://docs.litellm.ai) proxy that translates to Bedrock's OpenAI-compatible API. Claude Code's WebSearch tool then becomes Ergo's built-in search, but only if LiteLLM uses the Responses API:

| LiteLLM sends Claude Code's requests to | What happens to WebSearch |
|---|---|
| Chat Completions (LiteLLM's default for this model) | The tool is dropped. **Ergo answers the "search" from memory**, and Claude Code shows the answer as search results |
| Responses API (with the two `model_info` lines in step 2) | LiteLLM turns it into the Responses API's `web_search` tool, and Bedrock runs real searches |

**You need:** Claude Code 2.1.310 or later, and Docker to run LiteLLM 1.106.5.

#### 1. Allow Ergo and web search in IAM

LiteLLM calls Bedrock with AWS credentials, not with a Bedrock API key. Attach this policy to the identity whose credentials LiteLLM uses:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "InvokeErgo",
      "Effect": "Allow",
      "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
      "Resource": [
        "arn:aws:bedrock:*:<ACCOUNT_ID>:inference-profile/us.amazon.ergo-1.0",
        "arn:aws:bedrock:*:<ACCOUNT_ID>:inference-profile/global.amazon.ergo-1.0",
        "arn:aws:bedrock:*::foundation-model/amazon.ergo-1.0",
        "arn:aws:bedrock:*:<ACCOUNT_ID>:project/default"
      ]
    },
    {
      "Sid": "ErgoWebSearch",
      "Effect": "Allow",
      "Action": [
        "bedrock-websearch:InvokeSearch",
        "bedrock-websearch:InvokeFetch",
        "bedrock-websearch:ExternalWebAccess"
      ],
      "Resource": "*"
    }
  ]
}
```

-   `project/default` is your account's default Bedrock project. The Responses API checks `bedrock:InvokeModel` on it as well as on the model.

-   LiteLLM sends the `web_search` tool without `external_web_access`, so Bedrock uses its default, `true`, and every page open needs `ExternalWebAccess` as well as `InvokeFetch`.

> [!WARNING]
> **A missing web search permission fails the whole request.** In our tests, the first search or page open that the policy didn't allow ended the request with `HTTP 403` and *"You don't have access to the model with the specified model ID."* In Claude Code, that turn fails. See [IAM tests](#reference-iam-tests-for-ergos-built-in-web-search).

#### 2. Configure LiteLLM

Copy `claude-code/litellm-config.yaml`. The part that matters is the `model_info` block:

```yaml
model_list:
  - model_name: us.amazon.ergo-1.0
    litellm_params:
      model: bedrock_mantle/us.amazon.ergo-1.0
      api_base: https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1
      aws_region_name: us-east-1
    model_info:
      mode: responses                   # use the Responses API bridge
      use_openai_responses_path: true   # bedrock-runtime serves /openai/v1/responses
```

These lines change how all of Claude Code's requests reach Ergo, not only the searches: every request goes over the Responses API instead of Chat Completions. Our Lambda runs below worked this way.

#### 3. Start LiteLLM on your machine only

The image below is LiteLLM 1.106.5, the version we tested. Pass your AWS credentials, and a key of your choice for Claude Code to use:

```bash
export LITELLM_MASTER_KEY="sk-$(openssl rand -hex 16)"
docker run --rm -p 127.0.0.1:4000:4000 \
  -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN -e LITELLM_MASTER_KEY \
  -v "$PWD/claude-code/litellm-config.yaml:/app/config.yaml:ro" \
  ghcr.io/berriai/litellm@sha256:7d6ae6c8d73d1b6aea4cb75d07c4a8a953f0809b0764522b8eab693734c5e905 \
  --config /app/config.yaml --port 4000
```

Use short-term credentials, for example from `aws configure export-credentials --format env`. `-p 127.0.0.1:4000:4000` keeps the proxy reachable only from your machine: anyone who can reach it can use your AWS credentials through it.

#### 4. Point Claude Code at the proxy

Use Ergo for every model slot:

```bash
export ANTHROPIC_BASE_URL=http://127.0.0.1:4000
export ANTHROPIC_AUTH_TOKEN="$LITELLM_MASTER_KEY"
export ANTHROPIC_MODEL=us.amazon.ergo-1.0
export ANTHROPIC_DEFAULT_HAIKU_MODEL=us.amazon.ergo-1.0   # background calls, including WebFetch's summaries
claude
```

Optional: if WebFetch fails with *"Unable to verify if domain … is safe to fetch"*, Claude Code couldn't reach claude.ai for its domain check. Setting `"skipWebFetchPreflight": true` in `~/.claude/settings.json` skips that check. It's the WebFetch blocklist check, so only turn it off if you accept that.

Two things to know:

-   **Claude Code doesn't count these searches.** Its usage shows `web_search_requests: 0` even when Bedrock ran them, because LiteLLM doesn't pass the count back.

-   **WebSearch returns a summary, not the page.** Claude Code's WebSearch asks the model to summarize what it found. When Ergo needs an exact sentence, it searches again, so expect more searches than with the other harnesses.

#### 5. Check that search is real

Ask: *"Use web search to find the maximum function timeout for a Lambda function invoked by an Amazon MQ event source mapping. Quote the sentence from the AWS docs and give the URL."*

Claude Code's output has no record of Bedrock's searches, so check the content: results should contain details only the live page has. In our test with the `model_info` lines, one result reported that the durable functions page says Amazon MQ and DocumentDB event source mappings *"remain limited to 15 minutes"*, which that page does say; others returned Stack Overflow pages or "no matching result". Without the lines, the results said *"I don't have live web-search access in this session"*. A good answer quotes [the 14-minute sentence](#what-a-real-answer-looks-like).

#### If something goes wrong

| Symptom | Likely cause | Fix |
|---|---|---|
| WebSearch results say *"I don't have a web search tool"*, or cite sentences that aren't on the page | LiteLLM sent the request to Chat Completions and dropped the tool | Add the `model_info` lines and restart LiteLLM |
| `not authorized to perform: bedrock:InvokeModel on resource: …:project/default` | The policy doesn't include the default project | Add `project/default` to `InvokeErgo` |
| HTTP 403 *"You don't have access to the model with the specified model ID"* only when Ergo searches | The policy doesn't allow a web search action Ergo used | Add the `ErgoWebSearch` statement |
| Errors about expired credentials after a few hours | The AWS credentials passed to LiteLLM expired | Restart LiteLLM with new credentials |
| WebFetch fails with *"Unable to verify if domain … is safe to fetch"* | Claude Code couldn't reach claude.ai for its domain check | See the optional setting in step 4 |

### OpenCode with a local MCP server (AgentCore Web Search API)

OpenCode's own `websearch` tool calls third-party search services such as Exa through their MCP endpoints. This setup follows the same pattern with AWS: `aws-web-search/aws_web_search_mcp.py` is a small local MCP server with one tool, `web_search`, that calls the [Amazon Bedrock AgentCore Web Search API](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/web-search-api.html) (`InvokeWebSearch`). Its results can be filtered with `include_domains` and `exclude_domains`, for example `["docs.aws.amazon.com"]`.

**You need:** [OpenCode](https://opencode.ai) 2.x (we checked this setup with 2.4.1), and boto3 1.45.5 or later (the config below gets it with `uv`).

#### 1. Allow Ergo and the Web Search API in IAM

Two identities are involved, and they can be the same one:

-   **The identity you make OpenCode's Bedrock API key from** calls Ergo. The policy includes your account's default Bedrock project, which Bedrock's Responses API checks:

    ```json
    {
      "Version": "2012-10-17",
      "Statement": [
        {
          "Sid": "ShortTermBedrockKey",
          "Effect": "Allow",
          "Action": "bedrock:CallWithBearerToken",
          "Resource": "*"
        },
        {
          "Sid": "InvokeErgo",
          "Effect": "Allow",
          "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
          "Resource": [
            "arn:aws:bedrock:*:<ACCOUNT_ID>:inference-profile/us.amazon.ergo-1.0",
            "arn:aws:bedrock:*:<ACCOUNT_ID>:inference-profile/global.amazon.ergo-1.0",
            "arn:aws:bedrock:*::foundation-model/amazon.ergo-1.0",
            "arn:aws:bedrock:*:<ACCOUNT_ID>:project/default"
          ]
        }
      ]
    }
    ```

    No `bedrock-websearch` actions are needed: Ergo's built-in search isn't used.

-   **The identity the MCP server runs as** calls the Web Search API. AWS owns the tool, so the account in the ARN is the literal `aws`:

    ```json
    {
      "Version": "2012-10-17",
      "Statement": [
        {
          "Sid": "AgentCoreWebSearch",
          "Effect": "Allow",
          "Action": "bedrock-agentcore:InvokeWebSearch",
          "Resource": "arn:aws:bedrock-agentcore:us-east-1:aws:tool/web-search.v1"
        }
      ]
    }
    ```

> [!TIP]
> The agent's commands can read the environment OpenCode runs in. To limit what they could do with the MCP server's credentials, give the server credentials that can call only `InvokeWebSearch`. In our harness, the backend made them with `sts:GetFederationToken` and an inline session policy with the single statement above.

#### 2. Get a short-term Bedrock API key

OpenCode reads the key from `AWS_BEARER_TOKEN_BEDROCK` (see the config below). Make one from your AWS credentials; it lasts at most 12 hours, and no longer than the credentials it was made from:

```bash
export AWS_BEARER_TOKEN_BEDROCK=$(uv run --quiet --with aws-bedrock-token-generator python -c \
  "from aws_bedrock_token_generator import provide_token; print(provide_token(region='us-east-1'))")
```

Keep the key out of files and shell history you share. It can call any Bedrock model your identity can.

#### 3. Configure OpenCode

1.  Copy `aws-web-search/aws_web_search_mcp.py` somewhere stable.

    Run its `uv` command from step 2 once by hand and stop it with Ctrl+C, so `uv` downloads `mcp` and `boto3` ahead of time. OpenCode 2.x starts MCP servers in the background and doesn't wait for them, so a server that's still downloading its packages misses the first request.

2.  Use `opencode/opencode-aws-web-search.json` as `~/.config/opencode/opencode.json`, or merge it with your settings, and set the server's absolute path. The provider block is the same as in the [Ergo samples](../../README.md). The parts for search:

    ```json
    "mcp": {
      "servers": {
        "aws-web-search": {
          "type": "local",
          "enabled": true,
          "codemode": false,
          "command": ["uv", "run", "--quiet", "--with", "mcp", "--with", "boto3>=1.45.5", "python",
                      "/Users/<you>/tools/aws_web_search_mcp.py"],
          "environment": {"AWS_WEB_SEARCH_REGION": "us-east-1"}
        }
      }
    },
    "permissions": [
      {"action": "websearch", "resource": "*", "effect": "deny"}
    ]
    ```

    -   **`codemode: false`** lists the server's tool as a normal tool, `aws-web-search_web_search`. By default, OpenCode 2.x puts MCP tools in a "Code Mode" catalog that the model reaches by writing JavaScript in OpenCode's `execute` tool.

    -   **The `websearch` rule** removes OpenCode's own `websearch` tool, which calls a third-party search integration. Without it, Ergo sees two search tools.

    The server signs its requests with your usual AWS credentials (environment, `~/.aws` profile or SSO). To give it different ones, set `AWS_WEB_SEARCH_ACCESS_KEY_ID`, `AWS_WEB_SEARCH_SECRET_ACCESS_KEY` and `AWS_WEB_SEARCH_SESSION_TOKEN` in its `environment`; it then uses those instead.

3.  Start OpenCode in your project with `opencode`.

The same server works in any MCP client, such as Claude Code (`claude mcp add aws-web-search -- uv run --quiet --with mcp --with "boto3>=1.45.5" python /path/to/aws_web_search_mcp.py`) or Codex (`[mcp_servers.aws-web-search]` in its config). We tested it only in OpenCode.

#### 4. Check that search is real

```bash
opencode run --format json "Use web search to find the maximum function timeout for a Lambda function invoked by an Amazon MQ event source mapping. Quote the sentence from the AWS docs and give the URL." < /dev/null
```

Each search is a `tool_use` event for tool `aws-web-search_web_search`, with the query in its input and the results in its output. The answer should quote [the 14-minute sentence](#what-a-real-answer-looks-like).

#### If something goes wrong

| Symptom | Likely cause | Fix |
|---|---|---|
| HTTP 401 or 403 from Bedrock on every request | The key has expired, or its identity may not invoke Ergo 1.0 in your Region | Make a new key, and check the `InvokeErgo` statement |
| `not authorized to perform: bedrock:InvokeModel on resource: …:project/default` | The policy doesn't include the default project | Add `project/default` to `InvokeErgo` |
| `aws-web-search_web_search` fails with `AccessDeniedException` | The MCP server's credentials may not call `InvokeWebSearch` | Attach the `AgentCoreWebSearch` statement to the server's identity |
| `aws-web-search_web_search` fails with `Unknown operation` or a parameter error | boto3 is older than 1.45.5 | Use `boto3>=1.45.5` |
| OpenCode doesn't list the tool | The server isn't under `mcp.servers`, the path to it is wrong, or `uv` isn't on OpenCode's `PATH` | Check the config against step 3, use an absolute path, and check that `uv` runs from the same shell |
| `aws-web-search_web_search` is missing from the first reply of a session, then appears | OpenCode 2.x connects MCP servers in the background, and the server wasn't ready yet, usually because `uv` was still downloading packages | Run the server's `uv` command once by hand (step 3) |
| Ergo searches through OpenCode's `execute` or `websearch` tool instead | `codemode: false` or the `websearch` rule is missing | Add both (step 3) |

### OpenCode with an AgentCore Gateway (Web Search Tool)

The same search is also available as a managed MCP tool. You add the [Web Search Tool connector](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-target-connector-web-search-tool.html) as a target on an [Amazon Bedrock AgentCore Gateway](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway.html), and OpenCode connects to the gateway's MCP endpoint over HTTPS. Compared with the local MCP server:

-   **Nothing to run locally.** No Python server and no AWS credentials for search in OpenCode's environment, only a token for the gateway.

-   **Domain lists the agent can't change.** The gateway administrator can set include and exclude lists on the target. They apply to every search, and the agent can't see or relax them.

-   **One endpoint for a team.** Several people or agents share one gateway, and all searches go through it.

The connector and the `InvokeWebSearch` API share the same search index and the same monthly free queries.

**You need:** [OpenCode](https://opencode.ai) 2.x (we checked this setup with 2.4.1), and permission to create an AgentCore Gateway and an Amazon Cognito user pool (or another OAuth identity provider), or a gateway someone has already set up.

#### 1. Understand the gateway's two sides of auth

A gateway authenticates in two directions, and you configure each one separately:

| Direction | Question | Options |
|---|---|---|
| **Inbound** | Who may call the gateway? | `CUSTOM_JWT`: an OAuth 2.0 access token from an identity provider such as Amazon Cognito. `AWS_IAM`: SigV4-signed requests; the caller needs `bedrock-agentcore:InvokeGateway` on the gateway ARN. |
| **Outbound** | How does the gateway call web search? | `GATEWAY_IAM_ROLE`: the gateway's service role, which needs `bedrock-agentcore:InvokeGateway` and `bedrock-agentcore:InvokeWebSearch`. The agent never holds these permissions. |

**For OpenCode, use `CUSTOM_JWT`.** OpenCode supports OAuth for remote MCP servers, but it can't sign requests with SigV4. An `AWS_IAM` gateway works only through a local signing proxy such as [`mcp-proxy-for-aws`](https://github.com/aws/mcp-proxy-for-aws), and then you're running a local process again.

> [!WARNING]
> **Don't create a gateway with inbound auth `NONE`.** It answers anyone who has its URL, and every search is billed to your account. An MCP client with no credentials can list its tools and run searches. If you have one, switch it to `CUSTOM_JWT` or `AWS_IAM`. A correctly set up JWT gateway answers a request without a token with `HTTP 401` and `Missing Bearer token`.

#### 2. Set up IAM

Three identities are involved:

-   **The identity you make OpenCode's Bedrock API key from** calls Ergo. The policy includes your account's default Bedrock project, which Bedrock's Responses API checks:

    ```json
    {
      "Version": "2012-10-17",
      "Statement": [
        {
          "Sid": "ShortTermBedrockKey",
          "Effect": "Allow",
          "Action": "bedrock:CallWithBearerToken",
          "Resource": "*"
        },
        {
          "Sid": "InvokeErgo",
          "Effect": "Allow",
          "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
          "Resource": [
            "arn:aws:bedrock:*:<ACCOUNT_ID>:inference-profile/us.amazon.ergo-1.0",
            "arn:aws:bedrock:*:<ACCOUNT_ID>:inference-profile/global.amazon.ergo-1.0",
            "arn:aws:bedrock:*::foundation-model/amazon.ergo-1.0",
            "arn:aws:bedrock:*:<ACCOUNT_ID>:project/default"
          ]
        }
      ]
    }
    ```

    No `bedrock-websearch` or `bedrock-agentcore` actions are needed: the gateway does the searching.

-   **The gateway's service role** (outbound) calls web search:

    ```json
    {
      "Version": "2012-10-17",
      "Statement": [
        {"Effect": "Allow", "Action": "bedrock-agentcore:InvokeGateway",
         "Resource": "arn:aws:bedrock-agentcore:us-east-1:<ACCOUNT_ID>:gateway/*"},
        {"Effect": "Allow", "Action": "bedrock-agentcore:InvokeWebSearch",
         "Resource": "arn:aws:bedrock-agentcore:us-east-1:aws:tool/web-search.v1"}
      ]
    }
    ```

-   **The administrator who creates the gateway** needs permission to create AgentCore gateways and targets, pass the service role, and create the Cognito user pool and app client.

#### 3. Create the gateway with JWT inbound auth

The AWS console's quick-create path for JWT gateways also creates an Amazon Cognito user pool, app client and resource-server scope for you. With the [AgentCore CLI](https://github.com/aws/agentcore-cli), as in the AWS guide for Claude:

```bash
agentcore create --name WebSearch --project-name WebSearch --no-agent
cd WebSearch
agentcore add gateway --name web-search --protocol-type MCP --authorizer-type CUSTOM_JWT \
  --discovery-url https://cognito-idp.us-east-1.amazonaws.com/<user-pool-id>/.well-known/openid-configuration \
  --allowed-clients <app-client-id> --no-semantic-search
agentcore add gateway-target --name amazon-web-search --gateway web-search --type connector --connector web-search
agentcore deploy -y
```

The deploy output includes the gateway URL, which ends in `/mcp`. To create the target with boto3 instead, call `create_gateway_target` with `targetConfiguration={"mcp": {"connector": {"source": {"connectorId": "web-search"}, "configurations": [{"name": "WebSearch", "parameterValues": {}}]}}}` and `credentialProviderConfigurations=[{"credentialProviderType": "GATEWAY_IAM_ROLE"}]`.

#### 4. Set up the Cognito app client for OpenCode

OpenCode signs you in with the authorization code flow and receives the code on a local callback server. In the app client:

-   Turn on the authorization code grant.
-   Add the callback URL `http://127.0.0.1:19876/mcp/oauth/callback` (OpenCode's default; change the port with `oauth.callbackPort`).
-   Allow the scope the gateway asks for.

To find that scope, send a request without a token. The `WWW-Authenticate` header in the `401` response names it, together with the gateway's metadata URL:

```bash
curl -si -X POST "$GATEWAY_URL" -H 'content-type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | grep -i www-authenticate
# www-authenticate: Bearer error="invalid_token", scope="gateway/access_as_user",
#   resource_metadata="https://<gateway-id>.gateway.bedrock-agentcore.us-east-1.amazonaws.com/.well-known/oauth-protected-resource"
```

#### 5. Get a short-term Bedrock API key

OpenCode reads the key for Ergo from `AWS_BEARER_TOKEN_BEDROCK`. Make one from your AWS credentials; it lasts at most 12 hours, and no longer than the credentials it was made from:

```bash
export AWS_BEARER_TOKEN_BEDROCK=$(uv run --quiet --with aws-bedrock-token-generator python -c \
  "from aws_bedrock_token_generator import provide_token; print(provide_token(region='us-east-1'))")
```

#### 6. Configure OpenCode

Use `opencode/opencode-agentcore-gateway.json` as `~/.config/opencode/opencode.json`, or merge it with your settings. The provider block is the same as in the [Ergo samples](../../README.md). The parts for search:

```json
"mcp": {
  "servers": {
    "web-search": {
      "type": "remote",
      "enabled": true,
      "codemode": false,
      "url": "https://<gateway-id>.gateway.bedrock-agentcore.us-east-1.amazonaws.com/mcp",
      "oauth": {
        "clientId": "<app-client-id>",
        "clientSecret": "{env:WEB_SEARCH_GATEWAY_CLIENT_SECRET}",
        "scope": "gateway/access_as_user"
      }
    }
  }
},
"permissions": [
  {"action": "websearch", "resource": "*", "effect": "deny"}
]
```

`codemode: false` lists the gateway's tool as a normal tool, and the `websearch` rule removes OpenCode's own search tool, as in the [local MCP server setup](#opencode-with-a-local-mcp-server-agentcore-web-search-api).

Then sign in once with `opencode mcp auth web-search`. OpenCode opens the Cognito sign-in page, stores the tokens and refreshes them. Cognito doesn't support dynamic client registration, so `clientId` is required.

**For scripts and CI** (`opencode run` with no browser), get an access token another way, for example with the client credentials grant on a separate app client that the gateway allows. Pass it as a header instead of `oauth`:

```json
"headers": {"Authorization": "Bearer {env:WEB_SEARCH_GATEWAY_TOKEN}"},
"oauth": false
```

Cognito access tokens last an hour by default, so get a new one for each run. The agent's shell can read OpenCode's environment and its stored tokens. A token works only for this gateway and expires, which limits what someone could do with it.

The tool shows up as `web-search_<target-name>___WebSearch`, for example `web-search_amazon-web-search___WebSearch`. It takes `query` (up to 200 characters), `maxResults` (1 to 25, default 10) and, from connector version 1.2.0, `filters.domainFilter.include` / `exclude` and `filters.publishedDateFilter.from` / `to`. Results come back as JSON with `title`, `url`, `text` and `publishedDate`.

#### 7. Check that search is real

```bash
opencode run --format json "Use web search to find the maximum function timeout for a Lambda function invoked by an Amazon MQ event source mapping. Quote the sentence from the AWS docs and give the URL." < /dev/null
```

Each search is a `tool_use` event for tool `web-search_<target-name>___WebSearch`, with the query in its input and the results in its output. The answer should quote [the 14-minute sentence](#what-a-real-answer-looks-like).

> [!NOTE]
> We checked the parts on our side: the gateway's `401` with its OAuth metadata, the tool list and a search through a gateway, and that OpenCode 2.4.1 loads this config and, without a token, marks the gateway as needing authentication and offers none of its tools. We didn't run the OpenCode sign-in or a full OpenCode session against a JWT gateway.

#### If something goes wrong

| Symptom | Likely cause | Fix |
|---|---|---|
| HTTP 401 or 403 from Bedrock on every request | The key has expired, or its identity may not invoke Ergo 1.0 in your Region | Make a new key, and check the `InvokeErgo` statement |
| `not authorized to perform: bedrock:InvokeModel on resource: …:project/default` | The policy doesn't include the default project | Add `project/default` to `InvokeErgo` |
| OpenCode lists the gateway as *"Needs authentication"* | No token yet, or the refresh token has expired | Run `opencode mcp auth web-search` |
| The gateway returns `401` with `Missing Bearer token` or `invalid_token` | No token was sent, or the token's client or scope isn't one the gateway allows | Check `clientId` and `scope` against the gateway's `401` header and its allowed clients |
| Cognito sign-in fails with `redirect_mismatch` | The app client doesn't list OpenCode's callback URL | Add `http://127.0.0.1:19876/mcp/oauth/callback` |
| Gateway searches fail with `AccessDeniedException` | The gateway's service role may not call `InvokeWebSearch` | Add the service-role policy in step 2 |

### What a real answer looks like

For the check question in each section, a real answer quotes the docs: *"While Lambda Event Functions typically have a maximum timeout limit of 30 minutes, event source mappings for Amazon DocumentDB and Amazon MQ for ActiveMQ and RabbitMQ only support functions with maximum timeout limits of 14 minutes."* (`https://docs.aws.amazon.com/lambda/latest/dg/with-mq.html`). An answer without a search record, in the harnesses that keep one, came from memory, whatever it says.

## Part 2: Example: updating code to Lambda's new timeout limits

On November 19, 2026, AWS raised Lambda's maximum timeout from 15 to 30 minutes. The new limits come with exceptions for Lambda Managed Instances, the new Lambda Web Functions, and the Amazon MQ and Amazon DocumentDB event sources, spread over several pages of the Lambda Developer Guide. All of this is newer than what Ergo learned in training.

### The task

We gave Ergo a small Python checker for Lambda settings that still had the old limits (1 to 900 seconds), and asked it to:

1.  Return the current maximum timeout for every combination of function type (Event or Web Function), compute (on-demand or Lambda Managed Instances), invocation (synchronous, asynchronous or event source mapping) and event source.

2.  Add the minimum and default timeout for each function type.

3.  Flag function settings outside those limits.

4.  Add a checker for SQS event source mappings: the queue's visibility timeout against the function timeout, the batch size for standard and FIFO queues, and the batching window.

The prompt said to use the current Lambda Developer Guide, not memory, and gave none of the numbers. We graded each result with 51 tests written from the Lambda Developer Guide in December 2026. The original checker failed 40 of them.

### Results

With web search on, **every run passed all 51 tests, in every harness**. Ergo searched for the limits, opened the exact pages that state them, including the Amazon MQ and DocumentDB pages with their 14-minute limit, and used those numbers. We ran each setup three times with `us.amazon.ergo-1.0` in `us-east-1`:

| Harness | Search | Tests passed (of 51), per run | Searches and pages per run | Cost per run (mean) |
|---|---|---|---|---|
| Codex CLI 0.166.0 | Ergo's built-in web search | 51, 51, 51 | 8, 14, 13 | $0.30 |
| Claude Code 2.1.310, through LiteLLM | Ergo's built-in web search | 51, 51, 51 | 67, 68, 60 | $0.71 |
| OpenCode 1.19.5 | AgentCore Web Search API (local MCP server) | 51, 51, 51 | 19, 0, 15 | $0.23 |

Costs are Ergo's token charges at $1.10 per million input tokens, $3.30 output, $1.375 cache write and $0.033 cache read, and don't include any charge for the searches. One OpenCode run read the guide with `curl` instead of the search tool. Claude Code searched more, because its WebSearch tool returns a summary rather than the page.

### Why web search, when the agent can fetch pages itself

Without web search, Ergo still tried to read the docs: it recalled documentation URLs from training and downloaded them with `curl` or OpenCode's `webfetch`. That works for pages it already knows. It doesn't work for pages it has never seen:

-   **New pages have to be guessed.** Lambda Web Functions launched with the new limits, so Ergo had never seen their pages. Without search, one run tried `web-functions-timeout.html`, `configuration-function-web.html` and `web-functions-configuring.html`, none of which exist, before it found `web-functions-configuration.html`.

-   **A page it doesn't know about can't be fetched at all.** The main timeout page says Lambda Managed Instances allow 90 minutes *"except Amazon MQ and Amazon DocumentDB"*, without saying what those get. In our runs without search, Ergo often filled that gap with the standard 30 minutes and moved on.

That second case is the dangerous one. The code looked right, used numbers from real AWS pages, and passed most tests, but it would approve a 30-minute timeout for an Amazon MQ trigger that Lambda limits to 14 minutes. A reviewer has no reason to doubt it. With web search, Ergo can find the pages it didn't know existed, and its search record shows where each number came from.

## Tips for good results

-   **Ask for sources.** For example, *"Cite the page for every limit you use."* Ergo then checks the claim instead of assuming it, and you can see where each number came from.

-   **Ask it to follow up exceptions.** Docs often state a limit and then list exceptions without their values. Asking Ergo to find each exception's own value on its own page makes it look them up instead of guessing.

-   **Check search output in reviews.** If a change depends on a fact from the web, the search record shows which page it came from.

-   **Give it the document when you have it.** A spec in the repository costs nothing to search, and is the version you meant.

## Security and limits

| Topic | What to know |
|---|---|
| What leaves your machine | Ergo writes the search queries, and they can contain names, identifiers or snippets from your code: in our tests, one run searched for `"lambda_lint.py"`. Queries go to Bedrock, which runs the search. Don't use web search on code whose details mustn't appear in a query. |
| Prompt injection | Web pages are untrusted input, and a page could contain instructions aimed at the agent. Review the agent's changes before you run or merge them, and keep approvals on in interactive sessions. |
| The shell | Search doesn't need the shell to reach the internet. Codex can keep commands offline (`sandbox_mode = "workspace-write"` with `network_access = false`) while Ergo still searches. OpenCode and Claude Code run commands with your network access unless you sandbox them yourself; in our harness, Claude Code's container could reach only LiteLLM, and search still worked. |
| The LiteLLM proxy | It holds your AWS credentials, and anyone who can reach it can call Bedrock with them. Publish it on `127.0.0.1` only, and keep `LITELLM_MASTER_KEY` secret. |
| Which sites | We know of no setting to limit which sites Ergo's built-in search may open. Leaving out `bedrock-websearch:ExternalWebAccess` and using Codex's `web_search = "cached"` limits page opens to Bedrock's cache, but not to particular sites. The AWS Web Search API tool takes `include_domains` and `exclude_domains`, but Ergo chooses them, so they aren't a control. On an AgentCore Gateway, target-level include and exclude lists are a control: the agent can't see or relax them ([OpenCode with an AgentCore Gateway](#opencode-with-an-agentcore-gateway-web-search-tool)). |
| Benchmarks | Search can find published answers. If you evaluate a model on public tasks, check what it opened. |
| Cost | Each search adds content to the conversation. Check Bedrock pricing for any per-search charge. |

## Troubleshooting (all harnesses)

Each harness section has its own table. These apply to all of them:

| Symptom | Likely cause | Fix |
|---|---|---|
| Ergo doesn't search when you expect it to | It searches only when it decides it needs to | Ask for a lookup or for sources explicitly |
| Errors only in a Region other than `us-east-1` | Web search may not be available in that source Region, or a URL or ARN still names `us-east-1` | Check the Region in every URL, ARN and setting; we tested only `us-east-1` |

## Reference: IAM tests for Ergo's built-in web search

These tests apply to the [Codex CLI](#codex-cli) and [Claude Code](#claude-code-through-litellm) setups, which use Ergo's built-in search. We tested with `us.amazon.ergo-1.0` in `us-east-1` in December 2026, one request per policy, each with temporary credentials limited to the `InvokeErgo` statement plus the web search actions listed, and signed with SigV4. The request asked Ergo to search, then open a page:

| Web search actions allowed | `external_web_access` | Result |
|---|---|---|
| None | default or `false` | 403 |
| `InvokeSearch` | `false` | 403 when Ergo opened the page; a search-only request succeeded |
| `InvokeFetch` | `false` | 403 |
| `InvokeSearch`, `InvokeFetch` | default or `true` | 403 when Ergo opened the page; a search-only request succeeded |
| `InvokeSearch`, `ExternalWebAccess` | default | 403 |
| `InvokeFetch`, `ExternalWebAccess` | default | 403 |
| `InvokeSearch`, `InvokeFetch` | `false` | Searched, opened the page and quoted it |
| All three | default | Searched, opened the page and quoted it |

-   Every 403 said *"You don't have access to the model with the specified model ID."* The AWS documentation says the model can continue after a denied call; in our tests, the whole request failed instead.

-   Without the `web_search` tool, the same identity succeeded with only the `InvokeErgo` statement. Without `project/default` in that statement, every request failed.

-   Codex's `web_search = "live"` sends `external_web_access: true`, its `"cached"` sends `false`, and LiteLLM leaves the field out.

-   We didn't repeat the tests with a Bedrock API key instead of SigV4. The key acts with its identity's permissions, so we expect the same results.

-   To restrict web search to some Regions, add an `aws:RequestedRegion` condition to the `ErgoWebSearch` statement. Bedrock checks web search in your source Region.

## Reference: sample files

| Sample | Where it goes | What it is |
|---|---|---|
| `codex/config.toml` | `~/.codex/config.toml` | Codex settings for Ergo 1.0 with web search on |
| `claude-code/litellm-config.yaml` | Mounted into the LiteLLM container | LiteLLM settings that give Claude Code Ergo's built-in web search |
| `aws-web-search/aws_web_search_mcp.py` | Anywhere; started by OpenCode | MCP server with a `web_search` tool backed by the AgentCore Web Search API |
| `opencode/opencode-aws-web-search.json` | `~/.config/opencode/opencode.json` | OpenCode settings for Ergo 1.0 with the AWS web search MCP server |
| `opencode/opencode-agentcore-gateway.json` | `~/.config/opencode/opencode.json` | OpenCode settings for Ergo 1.0 with the Web Search Tool on an AgentCore Gateway (OAuth) |
