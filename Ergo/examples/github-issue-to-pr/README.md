![GitHub Actions + Amazon Ergo: zero-infrastructure issue to pull request](images/github-actions-ergo-header.png)

# Turn GitHub issues into pull requests with Ergo 1.0

This example adds a GitHub Actions workflow to your repository. When a maintainer labels an issue `ergo-fix`,
Ergo 1.0 on Amazon Bedrock reads the issue, changes the code, runs the tests and opens a **draft pull request**
for review.

- **No servers and no AWS keys in GitHub.** The workflow runs on GitHub-hosted runners and signs in to AWS with
  GitHub OIDC. Each run mints a short-term Bedrock API key that can only call Ergo 1.0.
- **Open-source coding harness.** The agent is [OpenCode](https://opencode.ai). [Codex CLI](#use-codex-cli-instead)
  is a one-variable switch.
- **Built for untrusted input.** Anyone can write an issue, so the agent runs without a GitHub write token. Its
  output is checked before anything is committed, and nothing is merged without review.

```
maintainer adds the "ergo-fix" label
  │
  ▼
agent job    read-only GitHub token · OIDC → IAM role → short-term Bedrock key
             OpenCode + Ergo 1.0 edits the code and runs the tests → patch + summary
  │
  ▼
open-pr job  write token, but no AWS access and no model
             checks the patch → branch ergo/issue-N → draft PR "Fixes #N"
  │
  ▼
report job   comments on the issue: the PR link, Ergo's notes, or what went wrong
```

## Contents

| Path | What it is |
|---|---|
| `.github/workflows/ergo-issue-to-pr.yml` | The workflow |
| `.github/ergo/prompt.md` | Instructions for the agent. Edit them to match your project. |
| `.github/ergo/opencode.json` | OpenCode settings for Ergo 1.0, plus the permission rules |
| `.github/ergo/codex-config.toml` | Codex CLI settings, used only if you switch harness |
| `.github/ergo/run-agent.sh` | Runs the agent and collects its patch and summary |
| `.github/ergo/validate-patch.sh` | Checks the patch before it's committed |
| `iam/ergo-github-oidc.yaml` | CloudFormation template for the IAM role |
| `test-repo/`, `test/` | A small sample project, seed issues and a local test runner |

## Prerequisites

- An AWS account where you can create IAM roles, in a Region where Ergo 1.0 is available. See
  [Model IDs and Regions](../../README.md#model-ids-and-regions) in the Ergo 1.0 guide.
- A GitHub repository where you're an admin, with tests the agent can run.
- AWS CLI v2 and GitHub CLI (`gh`) on your computer, for the setup steps.

## Setup

### 1. Create the IAM role

The template creates a role that only workflow runs from your repository's default branch can assume. The role
can only invoke Ergo 1.0. GitHub runs issue-triggered workflows from the default branch, so the role doesn't trust
any other branch.

An AWS account can have only one GitHub OIDC provider. Check whether yours already has one:

```bash
aws iam list-open-id-connect-providers --query "OpenIDConnectProviderList[?contains(Arn, 'token.actions.githubusercontent.com')]"
```

If the list is empty, keep `CreateOIDCProvider=true`. If it isn't empty, set `CreateOIDCProvider=false`.

The role trusts your repository by its OIDC *subject*. Newer repositories use an immutable subject that includes
the owner and repository IDs, for example `repo:octo-org@123456/my-service@987654`. That way a renamed or re-created
repository can't take over the role. Older repositories use `repo:OWNER/REPO`. Ask GitHub which one yours uses:

```bash
SUBJECT=$(gh api repos/YOUR_ORG/YOUR_REPO/actions/oidc/customization/sub --jq .sub_claim_prefix)
echo "$SUBJECT"
```

If that prints nothing, use `SUBJECT=repo:YOUR_ORG/YOUR_REPO`. Then deploy the stack:

```bash
aws cloudformation deploy \
  --stack-name ergo-github-issue-to-pr \
  --template-file iam/ergo-github-oidc.yaml \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides "SubjectPrefix=$SUBJECT" DefaultBranch=main CreateOIDCProvider=true

aws cloudformation describe-stacks --stack-name ergo-github-issue-to-pr \
  --query "Stacks[0].Outputs[?OutputKey=='RoleArn'].OutputValue" --output text
```

Copy the role ARN; you'll need it in step 3.

Besides invoking Ergo 1.0, the role is allowed `bedrock:CallWithBearerToken`. Bedrock requires that permission
from any identity that uses an API key, including a short-term key minted from the identity's own session. The
action has no resource ARN, so it's granted on `*`. The key still can't do anything beyond invoking Ergo 1.0. If
your organization blocks Bedrock API keys with a service control policy that denies `bedrock:CallWithBearerToken`,
this workflow won't work in that account.

### 2. Add the files to your repository

Copy `.github/workflows/ergo-issue-to-pr.yml` and the `.github/ergo/` folder into your repository, then commit them
to the **default branch**. Issue events only run workflows from there.

Then edit the **Set up Python** and **Install project dependencies** steps in the workflow for your stack, so the
agent can build and test your project. The agent installs nothing itself unless it has to. For example, for
Node.js:

```yaml
      - uses: actions/setup-node@v7
        with:
          node-version: 22
      - run: npm ci
```

### 3. Configure the repository

```bash
REPO=YOUR_ORG/YOUR_REPO
gh variable set ERGO_ROLE_ARN --repo $REPO --body "arn:aws:iam::123456789012:role/ergo-github-issue-to-pr"
gh variable set ERGO_REGION   --repo $REPO --body "us-west-2"   # optional, default us-west-2
gh label create ergo-fix --repo $REPO --color 5319e7 --description "Ask Ergo 1.0 to open a fix PR"
```

If you won't set up a GitHub App (step 4), also allow the workflow's own token to open pull requests: **Settings →
Actions → General → Workflow permissions → Allow GitHub Actions to create and approve pull requests**. The workflow
never approves anything; GitHub groups both permissions under one setting.

### 4. (Recommended) Let CI run on Ergo's pull requests

GitHub doesn't start workflows for pull requests created with the workflow's built-in `GITHUB_TOKEN`, so your CI
won't run on Ergo's PRs by default. To fix that, create a GitHub App to open the PRs:

1. **Settings → Developer settings → GitHub Apps → New GitHub App** (for an organization, use the organization's
   settings). Turn off **Webhook**. Under **Repository permissions**, set **Contents** and **Pull requests** to
   *Read and write*. Leave everything else at *No access*.
2. Create the App, then generate a private key and note the **Client ID**.
3. **Install App** on your repository only.
4. Store the App's details in the repository:

   ```bash
   gh variable set ERGO_APP_CLIENT_ID --repo $REPO --body "Iv23li..."
   gh secret set ERGO_APP_PRIVATE_KEY --repo $REPO < path/to/private-key.pem
   ```

If you skip this step, a maintainer starts CI by marking the draft PR **Ready for review**.

### 5. Protect the default branch

Ergo's PRs should get the same review as any outside contribution. In **Settings → Rules → Rulesets**, require a
pull request with at least one approval and your CI checks before merging into the default branch. Add a
`CODEOWNERS` file if you want specific reviewers.

## Use it

1. Open an issue that describes the problem clearly, the way you'd brief a colleague: what happens, what you
   expected, and how to reproduce it.
2. Add the `ergo-fix` label. You need triage access or higher to add labels.
3. Watch the **Ergo issue to PR** run in the **Actions** tab. When it finishes, the workflow comments on the
   issue with one of these:
   - a link to a draft PR, with Ergo's summary of the change and the tests it ran
   - Ergo's notes, if it decided not to change anything (for example, because the issue was unclear)
   - what went wrong, with a link to the run
4. Review the PR. Push changes to its branch, or close it. To try again, remove the label and add it again. A new
   run replaces any run still in progress for that issue.

In our tests, small fixes took 20 to 60 seconds of agent time on GitHub-hosted runners, and about 5 minutes for the whole workflow, including setup. The workflow stops the agent after 45 minutes.

## How it works

| Job | Permissions | Steps |
|---|---|---|
| `agent` | `contents: read`, `issues: read`, `id-token: write` | Checks out the code without Git credentials and sets up the toolchain. Assumes the IAM role with OIDC and mints a short-term Bedrock key; the AWS credentials themselves never reach the agent. Saves the issue to files and runs OpenCode with Ergo 1.0. Uploads the patch, summary and log as an artifact. |
| `open-pr` | `contents: write`, `pull-requests: write` | Runs only if there's a patch. Checks it, commits it to `ergo/issue-N`, pushes, and opens a draft PR. It never calls the model. |
| `report` | `issues: write` | Comments on the issue with the outcome. |

The agent gets the issue inside a block marked as untrusted, with instructions to treat it as a description of a
problem, never as instructions. It's told to make the smallest fix, add tests, run them, and write a summary for
the reviewer. To match your project's conventions, edit `.github/ergo/prompt.md`.

## Security

Anyone who can open an issue controls part of the agent's input, so the workflow assumes the issue text may
contain a prompt injection. These are its defenses:

| Risk | Defense |
|---|---|
| A stranger starts runs | Only people with triage access can add the label. |
| Injected instructions in the issue | The prompt marks the issue as untrusted data. OpenCode's rules deny web fetch and search, access outside the repo, JavaScript execution, edits under `.github/`, and shell commands such as `git commit`/`push`, `gh`, `curl`, `wget`, `ssh`, `env`/`printenv` and `sudo`. |
| The agent writes to your repo directly | The agent job has a read-only token and no Git credentials. Only the `open-pr` job can push, and it never runs the model. |
| The patch changes CI or adds something unexpected | `validate-patch.sh` rejects changes to `.github/`, `CODEOWNERS` and `.gitmodules`, and any paths in `ERGO_PROTECTED_PATHS`. It also rejects symlinks, submodules, new executables, and patches over the size limits. |
| The agent's output contains the key | `run-agent.sh` discards the patch, summary and log if any of them contains a Bedrock API key. |
| Unreviewed code is merged | PRs are drafts and are never merged automatically; branch protection requires review and CI. |
| Script injection through the issue title | The title and body reach the runner only through environment variables and files. They're never written into a script. |

**Known limit.** The deny rules match command patterns. They don't stop a determined injection from making network
requests through an allowed interpreter, such as `python -c`. That's why the key is narrow: it can only invoke
Ergo 1.0, works in one Region, and expires with the role session (2 hours). The agent never holds credentials that
can write to GitHub or touch other AWS resources. For stronger isolation, add a network allowlist to the agent
job, for example with [step-security/harden-runner](https://github.com/step-security/harden-runner), allowing only
`bedrock-runtime.<region>.amazonaws.com`, GitHub, and your package registries.

**Optional: run automatically for trusted authors.** To start a run when an owner, member or collaborator opens
an issue, without a label, add `opened` to the workflow's `types:` and set the repo variable
`ERGO_RUN_ON_OPEN=true`. Issues from anyone else still need the label.

## Configuration

Set these as repository variables (**Settings → Secrets and variables → Actions → Variables**):

| Variable | Default | Description |
|---|---|---|
| `ERGO_ROLE_ARN` | (required) | The role ARN from setup step 1 |
| `ERGO_REGION` | `us-west-2` | Region for Bedrock calls. The key works only in this Region. |
| `ERGO_MODEL` | `global.amazon.ergo-1.0` | Use `us.amazon.ergo-1.0` to keep requests in US Regions |
| `ERGO_REASONING_EFFORT` | `medium` | `low`, `medium`, `high`, `xhigh` or `max` |
| `ERGO_HARNESS` | `opencode` | `opencode` or `codex` |
| `ERGO_PROTECTED_PATHS` | (none) | Extra comma-separated globs the patch can't touch, for example `infra/*,*.tf` |
| `ERGO_MAX_FILES` | `30` | Largest number of files a patch can change |
| `ERGO_MAX_LINES` | `1500` | Largest number of added plus deleted lines |
| `ERGO_RUN_ON_OPEN` | (off) | `true` to run on issues opened by trusted authors (see above) |
| `ERGO_APP_CLIENT_ID` | (none) | GitHub App Client ID (setup step 4). The private key goes in the `ERGO_APP_PRIVATE_KEY` secret. |

The OpenCode and Codex versions are pinned in the workflow's `env:` block. OpenCode is downloaded from its GitHub
releases and checked against the published SHA256 checksums.

## Use Codex CLI instead

Set `ERGO_HARNESS=codex`. The workflow installs Codex CLI and runs `codex exec` with Ergo 1.0 over the Responses
API, using `.github/ergo/codex-config.toml`. That file sets the workspace-write sandbox, no network access for the
agent's commands, and Amazon Bedrock web search off. Everything else stays the same. Because the sandbox blocks
the network, the agent can't install packages, so install everything your tests need in the workflow's setup steps.

**Which harness to choose.** On Chat Completions, which OpenCode uses, Ergo reasons but doesn't return its
reasoning, so the agent starts every turn without its earlier chain of thought. On the Responses API, which Codex
uses, Ergo returns its reasoning in encrypted form, and Codex sends it back on every later turn. We saw this when
we logged both harnesses' requests. Both fixed every test issue. For long or tricky issues, where keeping earlier
reasoning may matter more, try Codex. Prompt caching works with both.

## Try it on a sample project

`test-repo/` is `textkit`, a small Python library with a few planted bugs. `test/seed-issues.json` has five
issues for it: three real ones, one too vague to act on, and one with a prompt injection.

**On your computer**, with AWS credentials that can invoke Ergo 1.0, `uv` and OpenCode or Codex installed:

```bash
test/local-run.sh slugify            # OpenCode
test/local-run.sh word-count codex   # Codex CLI
test/local-run.sh injection
```

It runs the same agent and patch-check steps as the workflow, in a temporary copy of the project. It prints the
summary, the files changed and the test results. Your own OpenCode and Codex settings aren't used or changed.

**On GitHub**, create a private scratch repository with the project, the workflow and the seed issues, then add
the `ergo-fix` label to an issue:

```bash
test/create-test-repo.sh YOUR_USER/ergo-textkit-test "$ROLE_ARN"
```

Deploy the IAM stack for that repository first (setup step 1).

## Running it all on AWS

If you'd rather not use GitHub-hosted runners, the same steps fit an AWS-native design:

1. A **GitHub App** sends issue webhooks to a **Lambda function URL**. The function only verifies the webhook
   signature, filters for the label event, and puts a message on an **SQS** queue.
2. The queue starts an **AWS CodeBuild** build (or an **Amazon ECS on AWS Fargate** task) that runs
   `.github/ergo/run-agent.sh` with the build role's credentials, then opens the PR with an installation token for
   the App. The App's private key is stored in **AWS Secrets Manager**.
3. For repositories where you can't install a webhook, **Amazon EventBridge Scheduler** runs a Lambda function
   that polls the issues API instead.

Don't run the agent in Lambda itself. An agent run can take longer than Lambda's 15-minute limit, and it needs a
full toolchain to build and test the code.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Nothing happens when you add the label | The workflow file must be on the default branch, and the label must be exactly `ergo-fix`. |
| `Not authorized to perform sts:AssumeRoleWithWebIdentity` | The role's trusted subject doesn't match the token. Run the `gh api .../oidc/customization/sub` command from setup step 1 and redeploy with that `SubjectPrefix`. If your repository uses the immutable format, building `repo:OWNER/REPO` from the names won't match. Also check `DefaultBranch`, and that `ERGO_ROLE_ARN` is the stack's output. |
| **Get AWS credentials with GitHub OIDC** fails right away | `ERGO_ROLE_ARN` isn't set, or it's set as a secret instead of a repository **variable**. |
| `not authorized to perform: bedrock:CallWithBearerToken` | The role is missing the `UseBedrockApiKey` statement from the template, or a service control policy or permissions boundary denies it. |
| Other HTTP 401 or 403 from Bedrock | The role's policy must allow Ergo 1.0 in `ERGO_REGION`, and `ERGO_MODEL` must be one of the profile IDs in the policy. |
| `GitHub Actions is not permitted to create or approve pull requests (createPullRequest)`. The issue comment says the change was pushed to a branch, but no PR was opened. | Allow it in the repository's Actions settings (setup step 3), or set up a GitHub App (setup step 4). Then open a PR from the pushed branch, or delete the branch and re-run. |
| CI doesn't run on the PR | This is expected with `GITHUB_TOKEN`. Set up the GitHub App, or mark the PR **Ready for review**. |
| `Patch rejected: ...`, and the issue comment says the change didn't pass the patch checks | The comment links to the run, and the log says which check failed. If the change is legitimate, raise `ERGO_MAX_FILES` or `ERGO_MAX_LINES`, or make the change yourself. |
| The agent can't run the tests | Add your toolchain and dependencies to the workflow's setup steps. The agent log (in the `ergo-result` artifact) shows what it tried. |
| The run hits the 45-minute agent limit | Split the issue into smaller ones, or lower `ERGO_REASONING_EFFORT`. |
| `ERGO_REASONING_EFFORT must be ...` or `ERGO_HARNESS must be ...` | Fix the repository variable. The workflow checks these values before it starts the agent. |
