## Amazon Ergo 1.0 getting-started notebooks

Welcome to the Amazon Ergo 1.0 getting-started notebooks! Four short notebooks take you from your first API call to a
working Ergo agent in about an hour. They use coding and work tasks, because that's what Ergo is built for.

### Ergo 1.0 overview

| Model characteristics       | Amazon Ergo 1.0                                                                  |
| --------------------------- | -------------------------------------------------------------------------------- |
| What it is                  | Open-weight model for agentic coding and professional work                       |
| Architecture                | Mixture of experts (MoE): 1.1T total parameters, 55B active                      |
| Inference profile IDs       | `global.amazon.ergo-1.0` (Global), `us.amazon.ergo-1.0` (US Geo): see [Regions](#regions) |
| In-Region inference         | Not supported: use one of the inference profile IDs                              |
| Input / output modalities   | Text / text                                                                      |
| Context window              | 1M tokens                                                                        |
| Max output tokens           | 131,072                                                                          |
| APIs                        | Responses, Chat Completions (OpenAI-compatible), Converse, InvokeModel           |
| Reasoning effort            | `low`, `medium`, `high`, `xhigh`, `max`                                          |
| Streaming                   | Yes                                                                              |
| Prompt caching              | Yes                                                                              |
| Tool use                    | Yes (client-side tools, and server-side web search)                              |
| Structured outputs          | Yes                                                                              |
| Bedrock Guardrails          | Yes                                                                              |
| Batch inference             | Yes                                                                              |
| Bedrock Knowledge Bases     | No                                                                               |
| Data handling               | Zero Data Retention and Zero Operator Access on Amazon Bedrock                   |

For prices and the full list of features, see the
[Amazon Ergo 1.0 model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-ergo-1-0.html).

### Regions

Ergo isn't available from every AWS Region. You send each request to the Bedrock endpoint of a *source Region* (the
`REGION` setting in the notebooks), and the inference profile decides where it's served. As of December 2026, the
model card lists these source Regions, all on the `bedrock-runtime` endpoint:

| Inference profile | Source Regions you can call from | Where requests are served |
| --- | --- | --- |
| `us.amazon.ergo-1.0` (US Geo) | us-east-1, us-east-2, us-west-1, us-west-2 | us-east-2 |
| `global.amazon.ergo-1.0` (Global) | The 31 Regions listed below | Any Region worldwide, chosen by Bedrock |

Source Regions for `global.amazon.ergo-1.0`:

- **United States:** us-east-1, us-east-2, us-west-1, us-west-2
- **Canada and Mexico:** ca-central-1, ca-west-1, mx-central-1
- **South America:** sa-east-1
- **Europe:** eu-central-1, eu-central-2, eu-north-1, eu-south-1, eu-south-2, eu-west-1, eu-west-2, eu-west-3
- **Asia Pacific:** ap-east-2, ap-northeast-1, ap-northeast-2, ap-northeast-3, ap-south-1, ap-south-2,
  ap-southeast-1, ap-southeast-2, ap-southeast-3, ap-southeast-4, ap-southeast-5, ap-southeast-6, ap-southeast-7
- **Middle East and Africa:** il-central-1, af-south-1

Ergo isn't available from ap-east-1 (Hong Kong), me-central-1 (UAE), me-central-2 (Saudi Arabia) or me-south-1
(Bahrain), and In-Region inference isn't supported in any Region.

The notebooks use `us-west-2`, which works with both profiles. Web search (notebook 03) has a shorter list: us-east-1,
us-east-2 and us-west-2. Availability changes over time, so check the
[model card's Regional availability section](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-ergo-1-0.html#model-card-amazon-ergo-1-0-regional-availability)
for the current list.

### Prerequisites

- Access to Amazon Ergo 1.0 in your AWS account, and an IAM identity with the permissions in
  [step 1.2 of the Ergo guide](../README.md#12-iam-permissions).
- Either a Bedrock API key in the `AWS_BEARER_TOKEN_BEDROCK` environment variable
  ([step 1.3](../README.md#13-api-key)), or AWS credentials such as an AWS CLI profile.
- A source Region where Ergo is available (see [Regions](#regions)). The notebooks use `us-west-2`.
- Python 3.10 or later, and Jupyter.

Running the notebooks makes billed Amazon Bedrock calls. Each notebook prints an estimated cost for its calls.

### Notebooks

| Notebook | What you'll learn |
| --- | --- |
| [01_getting_started.ipynb](01_getting_started.ipynb) | First calls with the OpenAI SDK: Responses and Chat Completions APIs, multi-turn, streaming, reasoning effort and cost estimates |
| [02_using_converse_api.ipynb](02_using_converse_api.ipynb) | Ergo with `boto3` and the Converse API: multi-turn, streaming, summarized reasoning, tool use and prompt caching |
| [03_skills_examples.ipynb](03_skills_examples.ipynb) | What Ergo is good at: code generation, bug fixing, structured outputs, web search, long context and a policy-checking task |
| [04_strands_examples.ipynb](04_strands_examples.ipynb) | Build agents with Strands Agents: custom tools, built-in file tools limited to one folder, a small coding agent and streaming |

Run the notebooks in order the first time. Each one also runs on its own: its first code cell installs the packages it
needs. To set up one environment for all four, run `pip install -r requirements.txt`.

The sample files in [`data/`](data/) are small and synthetic.

### Learn more

- [Getting started with Ergo 1.0 on Amazon Bedrock](../README.md): access setup, API parameters, coding harnesses and
  troubleshooting
- [Amazon Ergo 1.0 model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-ergo-1-0.html)
- [Strands Agents documentation](https://strandsagents.com/)
