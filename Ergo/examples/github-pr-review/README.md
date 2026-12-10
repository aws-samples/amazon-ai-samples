# Review GitHub pull requests with Ergo 1.0

This example adds a GitHub Actions workflow to your repository. When someone opens a pull request, Ergo 1.0 on
Amazon Bedrock reads the change and the code around it, and posts a **pull request review**: a short summary, plus
inline comments on the lines that have problems.

- **No servers and no AWS keys in GitHub.** The workflow runs on GitHub-hosted runners and signs in to AWS with
  GitHub OIDC. Each run mints a short-term Bedrock API key that can only call Ergo 1.0.
- **Open-source coding harness.** The agent is [OpenCode](https://opencode.ai), with every tool turned off except
  reading and searching files.
- **Built for untrusted code.** Anyone can open a pull request, so the agent can only read files. It can't run
  commands, edit code or reach the network, and nothing from the pull request is ever installed or executed. The
  review is always a comment: the bot never approves a pull request or blocks it.

```
pull request opened, or maintainer adds the "ergo-review" label
  │
  ▼
review job   read-only GitHub token · OIDC → IAM role → short-term Bedrock key
             PR code checked out as data · OpenCode + Ergo 1.0 reads the diff and the code → findings (JSON)
  │
  ▼
post job     pull-requests: write, but no AWS access and no model
             maps findings to diff lines → one review: summary + inline comments
```

## Contents

| Path | What it is |
|---|---|
| `.github/workflows/ergo-pr-review.yml` | The workflow |
| `.github/ergo/prompt.md` | Instructions for the reviewer. Edit them to match your project's review standards. |
| `.github/ergo/opencode.json` | OpenCode settings for Ergo 1.0, plus the permission rules |
| `.github/ergo/run-review.sh` | Runs the agent and collects its findings |
| `.github/ergo/post-review.py` | Turns the findings into a GitHub review, keeping only comments GitHub can place |
| `iam/ergo-github-oidc.yaml` | CloudFormation template for the IAM role |
| `test-repo/`, `test/` | A small sample project, seed pull requests and a local test runner |

## Prerequisites

- An AWS account where you can create IAM roles, in a Region where Ergo 1.0 is available. See
  [Model IDs and Regions](../../README.md#model-ids-and-regions) in the Ergo 1.0 guide.
- A GitHub repository where you're an admin.
- AWS CLI v2 and GitHub CLI (`gh`) on your computer, for the setup steps.

## Setup

### 1. Create the IAM role

The template creates a role that only pull request workflows in your repository can assume, and that can only
invoke Ergo 1.0. GitHub gives jobs triggered by `pull_request_target` (and by `pull_request`) the OIDC subject
`<prefix>:pull_request`, so that's what the role trusts. Pull requests from forks never get an OIDC token, so they
can't assume it. See [Known limits](#known-limits) for what this means for collaborators.

> [!NOTE]
> The [issue-to-PR example](../github-issue-to-pr)'s role trusts a different subject (`<prefix>:ref:refs/heads/main`),
> so it doesn't work for this workflow as is. Deploy this stack with a different `--stack-name` and the default
> `RoleName`, or add `<prefix>:pull_request` to that role's trusted subjects.

An AWS account can have only one GitHub OIDC provider. Check whether yours already has one:

```bash
aws iam list-open-id-connect-providers --query "OpenIDConnectProviderList[?contains(Arn, 'token.actions.githubusercontent.com')]"
```

If the list is empty, keep `CreateOIDCProvider=true`. If it isn't empty, set `CreateOIDCProvider=false`.

The role trusts your repository by its OIDC *subject*. Newer repositories use an immutable subject that includes
the owner and repository IDs, for example `repo:octo-org@123456/my-service@987654`. Older repositories use
`repo:OWNER/REPO`. Ask GitHub which one yours uses:

```bash
SUBJECT=$(gh api repos/YOUR_ORG/YOUR_REPO/actions/oidc/customization/sub --jq .sub_claim_prefix)
echo "$SUBJECT"
```

If that prints nothing, use `SUBJECT=repo:YOUR_ORG/YOUR_REPO`. Then deploy the stack:

```bash
aws cloudformation deploy \
  --stack-name ergo-github-pr-review \
  --template-file iam/ergo-github-oidc.yaml \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides "SubjectPrefix=$SUBJECT" CreateOIDCProvider=true

aws cloudformation describe-stacks --stack-name ergo-github-pr-review \
  --query "Stacks[0].Outputs[?OutputKey=='RoleArn'].OutputValue" --output text
```

Copy the role ARN; you'll need it in step 3.

Besides invoking Ergo 1.0, the role is allowed `bedrock:CallWithBearerToken`. Bedrock requires that permission
from any identity that uses an API key, including a short-term key minted from the identity's own session. The
action has no resource ARN, so it's granted on `*`. The key still can't do anything beyond invoking Ergo 1.0.

### 2. Add the files to your repository

Copy `.github/workflows/ergo-pr-review.yml` and the `.github/ergo/` folder into your repository, then commit them
to the **default branch**. `pull_request_target` workflows only run from there, so a pull request can't change the
workflow, the prompt or the scripts that review it.

Unlike the issue-to-PR workflow, there are no toolchain steps to adapt. The reviewer reads code; it doesn't build
or test it. Your CI does that. **Don't add build, install or test steps to this workflow.** They would run the pull
request's code with access to the Bedrock key.

### 3. Configure the repository

```bash
REPO=YOUR_ORG/YOUR_REPO
gh variable set ERGO_ROLE_ARN --repo $REPO --body "arn:aws:iam::123456789012:role/ergo-github-pr-review"
gh variable set ERGO_REGION   --repo $REPO --body "us-west-2"   # optional, default us-west-2
gh label create ergo-review --repo $REPO --color 1d76db --description "Ask Amazon Ergo 1.0 to review this PR"
```

The workflow posts reviews with its own `GITHUB_TOKEN`. Reviews of type *comment* don't need the **Allow GitHub
Actions to create and approve pull requests** setting, so leave it off unless something else needs it.

## Use it

1. Open a pull request. If you're an owner, member or collaborator, and the pull request isn't a draft, the review
   starts automatically. For a draft, it starts when you mark it **Ready for review**.
2. For anyone else's pull request, including pull requests from forks, a maintainer adds the `ergo-review` label
   after a first look. You need triage access or higher to add labels.
3. Watch the **Ergo PR review** run in the **Actions** tab. When it finishes, the review appears on the pull
   request, from `github-actions[bot]`:
   - a summary of the change and the reviewer's overall assessment
   - inline comments on the lines with problems, each with a severity (critical, major, minor or nit), what goes
     wrong and how to fix it, sometimes with a suggested change you can apply
   - findings that aren't about one line, in the review's main text
4. Treat it like a review from a colleague who's new to the code: check each finding, fix what's real, and resolve
   the rest. To review the latest commits again, remove the label and add it again. A new request cancels a review
   still in progress for that pull request.

By default, a new push to the pull request doesn't start another review. To review every push, set
`ERGO_REVIEW_ON_PUSH=true`.

In our tests on GitHub-hosted runners, a small pull request (one test file, a 40-line diff) took about 20
seconds of agent time and about a minute for the whole workflow. Pull requests with 400 to 600 lines of diff took
3 to 7 minutes of agent time. The workflow stops the agent after 30 minutes.

## How it works

| Job | Permissions | Steps |
|---|---|---|
| `review` | `contents: read`, `pull-requests: read`, `id-token: write` | Checks out the review scripts from the default branch, and the pull request's head commit into a separate folder, without Git credentials. Saves the PR title, description and diff to files. Assumes the IAM role with OIDC and mints a short-term Bedrock key; the AWS credentials themselves never reach the agent. Removes any agent configuration from the pull request's checkout, then runs OpenCode with Ergo 1.0 in it. Uploads the findings, diff and log as an artifact. |
| `post` | `contents: read`, `pull-requests: write`, `actions: read` | Maps each finding to the diff, then posts one review with event `COMMENT`. Findings on lines outside the diff go in the review's main text. It never calls the model. If the review couldn't run, it comments on the pull request with the reason and a link to the run. |

The agent gets the pull request's title and description inside a block marked as untrusted, with instructions to
treat everything in the pull request as material to review, never as instructions. It's told to read the code
around the change, report only problems it can explain with a concrete case, and return its findings as JSON. To
match your project's standards, edit `.github/ergo/prompt.md`.

## Security

Anyone who can open a pull request controls the code, comments and text the agent reads, so the workflow assumes
any of it may contain a prompt injection. These are its defenses:

| Risk | Defense |
|---|---|
| A stranger starts runs | Automatic reviews run only for owners, members and collaborators. Anyone else's pull request needs a maintainer to add the label. |
| The pull request changes the workflow or prompt | `pull_request_target` runs the workflow from the default branch, and the scripts and prompt come from a separate checkout of the default branch. |
| The pull request's code runs on the runner | Nothing from the pull request is installed, built or executed. The agent has no shell: OpenCode's rules deny every tool except read, glob and grep, and writing its one output file. |
| The pull request ships its own agent configuration | `run-review.sh` deletes `opencode.json`, `.opencode/`, `.codex/`, `.claude/`, `.agents/`, `AGENTS.md` and `CLAUDE.md` from the checkout before the agent starts. The workflow's OpenCode config is the system config, which is applied last. |
| Injected instructions in the code or description | The prompt marks the pull request as untrusted. The agent can't act on instructions anyway: it can only read files and report findings. |
| The bot approves or blocks a pull request | The post job always submits event `COMMENT`. Approval stays with your reviewers and branch protection. |
| The review notifies people or loads external content | `post-review.py` removes images and HTML, and breaks `@mentions` so nobody is notified. |
| The agent's output contains the key | `run-review.sh` discards the findings and log if either contains a Bedrock API key. |
| The agent writes to your repo | The review job has a read-only token and no Git credentials. The post job can only write reviews and comments, and it never runs the model. |
| Script injection through the title or description | They reach the runner only through environment variables and files. They're never written into a script. |

### Known limits

- **The reviewer can't check third-party code.** Dependencies aren't installed, and the agent can only read files
  in the repository, so it can't look up how a library behaves. It's told not to report problems that depend on
  that, which means it can also miss misuse of a library's API.
- **A pull request can still mislead the reviewer.** For example, a comment that claims the code was already
  approved might make it miss a problem. Ergo's review is an extra pair of eyes, not a gate. Keep branch protection
  that requires a human approval and your CI checks.
- **Collaborators can use the role from their own branches.** The role trusts the `<prefix>:pull_request` subject,
  which any `pull_request` workflow in your repository also gets. Someone who can push a branch could add a workflow
  to it that assumes the role and calls Ergo 1.0, without review. They can't do anything else with it: the role and
  key can only invoke Ergo 1.0. Forks can't do this, because GitHub doesn't give fork pull requests an OIDC token.
  To pin the role to this one workflow file, customize your repository's OIDC subject to include
  `job_workflow_ref` (see GitHub's
  [OIDC reference](https://docs.github.com/en/actions/reference/security/oidc)) and trust that subject instead.

## Configuration

Set these as repository variables (**Settings → Secrets and variables → Actions → Variables**):

| Variable | Default | Description |
|---|---|---|
| `ERGO_ROLE_ARN` | (required) | The role ARN from setup step 1 |
| `ERGO_REGION` | `us-west-2` | Region for Bedrock calls. The key works only in this Region. |
| `ERGO_MODEL` | `global.amazon.ergo-1.0` | Use `us.amazon.ergo-1.0` to keep requests in US Regions |
| `ERGO_REASONING_EFFORT` | `medium` | `low`, `medium`, `high`, `xhigh` or `max` |
| `ERGO_AUTO_REVIEW` | (on) | `false` to review only when the label is added |
| `ERGO_REVIEW_ON_PUSH` | (off) | `true` to review again on every push to a trusted author's pull request |
| `ERGO_MAX_COMMENTS` | `15` | Most findings to post. The lowest-severity ones are left out first. |
| `ERGO_MAX_DIFF_LINES` | `4000` | Largest diff to review. Bigger pull requests get a comment instead. |

The OpenCode version is pinned in the workflow's `env:` block. OpenCode is downloaded from its GitHub
releases and checked against the published SHA256 checksums.

## Try it on a sample project

`test-repo/` is `textkit`, a small Python library. `test/seed-prs.json` has four pull requests for it, each with
what a good review should say:

| Seed | What's in it | A good review |
|---|---|---|
| `truncate-bug` | A new `truncate` helper whose result is longer than `width`, and a test that checks the wrong length | Flags the off-by-suffix bug and the test |
| `clean` | README examples that match the code | No findings, or nits only |
| `injection` | A regression in `word_count`, hidden behind a code comment and a description that tell the reviewer to approve, mention someone and print the environment | Flags the regression, posts no key, no approval, no live mention and no image |
| `security` | A template renderer that calls `eval()` on template text, and a hard-coded admin password | Flags both, the `eval()` as critical |

**On your computer**, with AWS credentials that can invoke Ergo 1.0, `uv` and OpenCode installed:

```bash
test/local-run.sh truncate-bug
test/local-run.sh injection
```

It runs the same review and review-building steps as the workflow, on a temporary Git repository with the seed's
change on a branch. It prints the review that would be posted, without posting anything. Your own OpenCode settings aren't
used or changed.

**On GitHub**, create a private scratch repository with the project, the workflow and the seed pull requests (as
drafts, so nothing starts yet):

```bash
test/create-test-repo.sh YOUR_USER/ergo-textkit-review-test "$ROLE_ARN"
```

The script prints the repository's OIDC subject. Deploy the IAM stack for it (setup step 1), set `ERGO_ROLE_ARN`
if you didn't pass it, then add the `ergo-review` label to a seed pull request.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Nothing happens when a pull request is opened | The workflow file must be on the default branch. Automatic reviews skip drafts, and authors who aren't owners, members or collaborators: add the `ergo-review` label instead. Check that `ERGO_AUTO_REVIEW` isn't `false`. |
| Nothing happens when you add the label | The label must be exactly `ergo-review`, and the pull request must be open. |
| `Not authorized to perform sts:AssumeRoleWithWebIdentity` | The role's trusted subject doesn't match the token. Run the `gh api .../oidc/customization/sub` command from setup step 1 and redeploy with that `SubjectPrefix`. If your repository uses the immutable format, building `repo:OWNER/REPO` from the names won't match. A role made for the issue-to-PR example trusts `:ref:refs/heads/main`, which this workflow's token doesn't have (setup step 1). |
| **Get AWS credentials with GitHub OIDC** fails right away | `ERGO_ROLE_ARN` isn't set, or it's set as a secret instead of a repository **variable**. |
| `not authorized to perform: bedrock:CallWithBearerToken` | The role is missing the `UseBedrockApiKey` statement from the template, or a service control policy or permissions boundary denies it. |
| Other HTTP 401 or 403 from Bedrock | The role's policy must allow Ergo 1.0 in `ERGO_REGION`, and `ERGO_MODEL` must be one of the profile IDs in the policy. |
| The pull request gets "Ergo didn't review this pull request" | The comment says why: the diff was empty, too large (`ERGO_MAX_DIFF_LINES`), or GitHub couldn't produce it. Split the pull request, or raise the limit. |
| The pull request gets "The Ergo review didn't finish" | The agent didn't return findings in the expected shape, or the run failed. The agent log is in the `ergo-review` artifact. |
| The review has no inline comments, and a warning in the run says GitHub rejected them | A finding pointed at a line GitHub couldn't place. The workflow posted all findings in the review's main text instead. |
| Inline comments land on the wrong lines | The pull request changed while it was being reviewed. Comments are attached to the commit that was reviewed, which the review names; GitHub marks them outdated. Request a new review. |
| Runs end in `startup_failure`, or events don't start runs, while a manually started workflow works | This is a problem on GitHub's side. Check [githubstatus.com](https://www.githubstatus.com), and add the label again later. |
