# To do when this is run in a company

The skeleton is finished as an idea. This is the work that remains to run it
against a company's real Slack, Jira, GitLab, cloud and model. The order matters:
each part needs the one before it.

Tick the boxes as you go. Items marked **Check** are details the skeleton took
from public documentation and that must be confirmed against the real system
before anyone relies on them.

## 0. Decide first

- [ ] Name an owner for the agent: someone who answers when it misbehaves.
- [ ] Pick the first project: one GitLab project, low risk, with tests that run
      in CI and a deploy that is already automated or easy to automate.
- [ ] Pick the environments and their order (default: dev, staging, production).
      The first is deployed by the pipeline, the last is always a person.
- [ ] List who may click "Deploy to staging" (`SLACK_APPROVER_IDS`). Keep the list
      short and named.
- [ ] Decide what kinds of change the agent may write first. Recommended:
      configuration and documentation only, then small code changes.
- [ ] Decide which model provider is allowed to see the company's code, and get
      that agreed with whoever owns data and security rules. The agent sends
      file contents and pipeline logs to the model.
- [ ] Check the license. This repository is AGPL-3.0-licensed, and many
      companies do not allow AGPL code. Confirm that the company's own rules on
      open-source code allow it.
- [ ] Decide where the company's version lives. It belongs in the company's own
      repository and under the company's own rules. This repository stays the
      general idea. Before moving any code or text either way, read the
      employment or services contract for who owns what.

## 1. Accounts and access

### Slack

- [ ] Create a Slack app in the company workspace.
- [ ] Bot scopes: `app_mentions:read`, `channels:history` (add `groups:history` for
      private channels), `chat:write`.
- [ ] Subscribe to the bot events `app_mention` and `message.channels`
      (and `message.groups` for private channels).
- [ ] Turn on Interactivity and set its request URL to `/slack/interactive`.
- [ ] Set the Events request URL to `/slack/events`. Slack sends a challenge
      first; the agent answers it.
- [ ] Store the bot token (`SLACK_BOT_TOKEN`) and signing secret
      (`SLACK_SIGNING_SECRET`) in the secret manager.
- [ ] Invite the bot to the channels where requests are allowed. Use a dedicated
      channel at first.
- [ ] **Check** that the button click payload names the message, and that the
      agent finds the right request from the request id stored in the button
      value (Slack does not document the thread timestamp for button clicks).

### Jira

- [ ] Create a service account for the agent and an API token. The client is
      written for Jira Cloud (REST API v3, basic authentication with email and
      token). Jira Data Center needs a different client. Give the account only:
      create issues, comment, transition, link, in the one project.
- [ ] Set `JIRA_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`, `JIRA_PROJECT_KEY`,
      `JIRA_ISSUE_TYPE`.
- [ ] Add the label `chat-request` to a dashboard or filter so the team can see
      what the agent created.
- [ ] Set the transition names that really exist in the workflow
      (`JIRA_TRANSITION_STARTED`, `JIRA_TRANSITION_DONE`), or empty to leave the
      ticket alone. The agent matches a transition by name, so it must be
      reachable from the ticket's current status.
- [ ] **Check** the real request bodies for create issue (description in Atlassian
      Document Format), add comment, transitions and remote link. Required custom
      fields in the project will make creation fail until the agent sends them.
- [ ] **Check** what happens at the API rate limit. The client waits and retries
      on 429; confirm it against the company's limits.

### GitLab

- [ ] Create a bot user for the agent. Give it the **Developer** role on the one
      project. It must be able to create branches and merge requests, and must
      not be able to push to the default branch or merge.
- [ ] Create a project access token for that user with scope `api` (the narrower
      `write_repository` scope does not cover the REST API calls the agent
      makes). Store it as `GITLAB_TOKEN`.
- [ ] Set `GITLAB_URL`, `GITLAB_PROJECT` (id or path) and `GITLAB_TARGET_BRANCH`.
- [ ] Add a webhook on the project: URL `/webhooks/gitlab`, a secret token
      (`GITLAB_WEBHOOK_SECRET`), events: Pipeline, Merge request, Deployment.
- [ ] **Check** which GitLab version is in use. Versions before 17.4 do not send
      the `Idempotency-Key` header the agent uses to drop repeated deliveries; the
      agent then relies only on its own per-event checks. Newer versions can sign
      webhooks; the agent does not check that signature yet (see section 6).

### Model

- [ ] Enable the chosen model in the provider's console and in the right region.
- [ ] For Amazon Bedrock: use the inference profile id of the model
      (`MODEL_ID`), give the agent's role permission to call it
      (`bedrock:InvokeModel`), and install the extra: `pip install ".[bedrock]"`.
- [ ] **Check** the Converse API behaviour for the chosen model. Some newer
      models reject a forced tool choice, so the agent asks for `auto` and nudges
      once if no tool is called (`MODEL_FORCE_TOOL` turns the forced choice on).
      Some models need their earlier thinking blocks sent back unchanged; the
      adapter already replays the reply as received.
- [ ] Set a spending limit or alarm on the model account.

## 2. Prepare the GitLab project

- [ ] Protect the default branch: no direct push, merge only through a merge
      request, at least one approval, pipeline must succeed.
- [ ] Add a CODEOWNERS entry so `.gitlab-ci.yml` and `.gitlab/` need a platform
      owner's approval. The agent already refuses to change them, and this makes
      it true for people as well.
- [ ] Copy the shape of `sample-app/.gitlab-ci.yml` into the real pipeline:
      verify jobs on merge requests, a build job, then one deploy stage per
      environment with manual jobs after the first. Keep the job names
      `deploy-<environment>`: the agent finds the manual job by that name.
- [ ] **Check** that a blocking manual job holds back the later stage, so staging
      waits for dev and production waits for staging.
- [ ] **Check** the status GitLab gives the manual jobs when the pipeline starts.
      The agent looks for jobs with status `manual`.
- [ ] Connect the pipeline to each cluster with the GitLab agent for Kubernetes
      and set `KUBE_CONTEXT` per environment (`path/to/agent-project:agent-name`).
      Give each context only the namespace it deploys to.
- [ ] **Check** that the deploy image has the tools the job uses (`bash`,
      `kubectl`, `helm`). The example uses `alpine/k8s`.
- [ ] Set up the container registry and a runner that can build images (the
      example uses Docker-in-Docker; use Kaniko or Buildah if the company does not
      allow privileged runners).
- [ ] Create the environments `dev`, `staging`, `production` in GitLab with the
      right deployment tier.
- [ ] Protect the `production` environment so only named people can deploy, and
      leave the agent's bot user out of that list. This needs GitLab Premium or
      Ultimate. On the Free tier, set `BOT_MAY_DEPLOY` to an empty value, so the
      agent starts no deploy at all, and treat production as a person-only step
      by agreement.
- [ ] Decide the merge method (merge commit, squash or fast-forward). The agent
      collects the merge, squash and merge request head commits and matches the
      deployment event against any of them.
- [ ] **Check** the real behaviour of: commit on a new branch with `start_branch`,
      the repository tree listing for a large repository, job log download, and
      starting a manual job with the bot's token.

## 3. Run the agent

- [ ] Choose hosting: a container in the company's cluster is the natural fit.
      Slack and GitLab must reach it over HTTPS, so it needs a public or
      allow-listed address. Slack must reach it from the internet; GitLab only
      if it is hosted outside the company network.
- [ ] Build an image of the agent (a Dockerfile is not included in this
      repository). Run it as a non-root user with a read-only file system apart
      from the data volume.
- [ ] Give it its settings from the secret manager, not from files in the image.
- [ ] Run **exactly one copy**. State is a SQLite file and thread locks are in
      memory. For more than one copy, move the state to Postgres and the locks to
      the database first (section 7).
- [ ] Put the SQLite file on a persistent volume, and back it up.
- [ ] Add the liveness check `/healthz` and send logs to the company's log
      system.
- [ ] If GitLab is self-managed and the agent runs on an internal address, an
      administrator must allow webhooks to the local network.
- [ ] Run `delivery-engineer-ai check-config` in the deploy job so a missing or unsafe
      setting stops the rollout.

## 4. Check against the real systems

Do these in a throwaway project with a throwaway Jira project and a test channel
before any real repository. The tests in this repository use fakes, so every item
here is new information.

- [ ] A mention in a thread creates one ticket, one branch and one merge request.
- [ ] A repeated mention, an edited message and a message by the bot itself
      cause nothing extra.
- [ ] The real pipeline fails on a bad change and the agent's repair works with a
      real log.
- [ ] A person merges. The agent reports the merge, the dev deploy, and offers
      staging.
- [ ] A person who is not an approver clicks the button: refused. An approver
      clicks: the staging job starts.
- [ ] The bot's token is refused when it tries to start the production job
      (needs Premium or Ultimate), and the agent never tries.
- [ ] A change to `.gitlab-ci.yml` and a change outside the allowed prefixes are
      refused.
- [ ] Jira, GitLab and Slack each unavailable in turn: the agent says what it
      could not do and does not leave half-made work without telling anyone.
- [ ] Restart the agent while a request is open and while a pipeline runs.

## 5. Work on the model

(To replace the hosted model with a private one, see section 9.)

- [ ] Replace the scripted replies with a small set of real requests from the
      team, each with the change a person would accept. Run them against the
      real model and look at the results by hand.
- [ ] Tune the prompts in `prompts.py` with that set. Keep the rules about
      protected files and about asking when unsure.
- [ ] Decide what the model sees: the file list of the project and the files it
      reads. `PROTECTED_PATHS` stops changes only. The file reader does not use
      it yet, so add a block list for secrets and sensitive paths to the reader.
- [ ] Measure cost and time per request. Set `MAX_TOOL_TURNS`, `MAX_FILES` and
      `MAX_FILE_BYTES` to match.
- [ ] Record the requests the agent should refuse and add them to the set.

## 6. Security review

- [ ] Treat everything the model reads as untrusted: Slack messages, Jira text,
      files in the repository and pipeline logs can all carry instructions meant
      for the model. The design limits the damage (the model can only propose, the
      guard checks, a person merges), but run a review with this in mind.
- [ ] Review the guard rules for the company's repository layout. Add to
      `PROTECTED_PATHS`: deployment secrets, infrastructure code, dependency lock
      files if changes to them need a person, and the files that define who can
      approve what.
- [ ] Add a check on what a merge request may do beyond file edits, for example
      new dependencies or changes to the Dockerfile, if the company wants a person
      to look at those first. The pipeline's own scanners (dependency, secret and
      container scanning) are the usual place for this.
- [ ] Map Slack users to GitLab users so the merge request names the requester
      and the requester cannot approve their own change.
- [ ] Verify GitLab's signed webhooks instead of the shared secret where the
      GitLab version supports it.
- [ ] Rotate the tokens on a schedule and say who does it.
- [ ] Limit how often one person can start requests, to keep the model bill and
      the branch count under control.
- [ ] Have the security team read the document and the code, and write down what
      they changed.

## 7. Make it dependable

- [ ] Add CI to this repository: lint (`ruff`), the tests, a dependency update
      bot and secret scanning.
- [ ] Replace SQLite and in-memory locks with Postgres if more than one copy is
      needed.
- [ ] Resume work that was running when the agent restarted: today, open requests
      continue only when the next event arrives.
- [ ] Add a place where failed background tasks are recorded and can be replayed.
- [ ] Add metrics and alerts: requests started, finished, handed to a person,
      pipeline repairs, model errors, time from request to merge.
- [ ] Write a runbook: how to stop the agent, how to see what it did (Jira,
      merge request, pipeline, Slack thread), how to take over a request.
- [ ] Put the settings in version control as a template, without secrets.

## 8. Pilot

- [ ] Week 1: one channel, one project, configuration and documentation changes
      only, deploy to dev only.
- [ ] Review every merge request together. Count: accepted as is, accepted after
      edits, rejected. Write down why.
- [ ] Week 2 to 3: allow small code changes if the numbers are good. Turn on the
      staging button for the approver list.
- [ ] Decide on the next project only after the first has run for a month with a
      known number of handovers and failures.
- [ ] Production stays a person's job. Revisit only if the company wants to
      change that, and then through its normal change-approval process.

## 9. A private model instead of a provider

The full reasoning, the shortlist of base models, the data and training method,
the evaluation gates and the rollout are in [private-model.md](private-model.md).
The work, in order:

**Decide**

- [ ] Confirm with security and legal that a provider is not acceptable, or that
      one in the company's own cloud account is not enough. If either is
      acceptable, stop here: it costs far less than training.
- [ ] Get GPUs: at least one 80 GB card for experiments, and the serving plan.
- [ ] Name the owner, the machine-learning engineer, the platform engineer and the
      security reviewer.

**Baseline (no training)**

- [ ] Add an edit-style tool to `propose_changes`, with the guard applying it, and
      compare it with whole-file rewrites.
- [x] The self-hosted model adapter is written (`src/delivery_engineer_ai/selfhosted.py`,
      `MODEL_PROVIDER=openai_compatible`). Check it against the real server: tool
      calls come back in the right shape, the forced tool choice works with the
      chosen model, and the reasoning setting in `MODEL_REQUEST_EXTRA` does what
      you expect.
- [ ] Build the evaluation set and the sandbox that scores a proposal with the
      guard, lint, tests and chart checks. Freeze the set.
- [ ] Write down the gates before the first run.
- [ ] Serve two or three shortlisted models with vLLM and measure each with the
      current prompts. If one meets the gates, serve it as is and skip training.

**Data**

- [ ] Mine Jira and GitLab history into author, repair and intake examples.
- [ ] Scrub secrets and personal data. Record sources and approvals.
- [ ] Split by repository and by time. Remove duplicates.
- [ ] Have legal confirm which outputs may be used for training (see the provider
      terms note in private-model.md).
- [ ] Add checked synthetic examples for declines, questions, protected files and
      handovers. Keep only those that pass in the sandbox.
- [ ] Log pilot traces and reviewer outcomes from the first day the agent runs.

**Train**

- [ ] LoRA supervised fine-tuning with loss on assistant turns only. Check the
      loss mask on one example by eye.
- [ ] Keep every run reproducible: data version, commit, base revision, seed,
      report.
- [ ] Evaluate against the gates and the baseline. Look at failures by hand.
- [ ] Only if a measured gap remains: reinforcement learning on the sandbox
      rewards, then preference tuning from reviewer edits.

**Serve and roll out**

- [ ] Serve the tuned model with vLLM in a private network with no outbound access.
- [ ] Shadow mode against the live model, then one channel with fallback, then
      primary.
- [ ] Record the model version in every merge request and Jira comment. Add the
      kill switch.
- [ ] Write the model card and keep the approval with the evaluation report.
- [ ] Watch the measures on live traffic and retrain when they slip.

## 10. Ideas for later

- Several projects behind one channel, with a routing step that picks the
  project from the request.
- A preview environment per merge request, so the requester can look at the
  result before review.
- A rollback request: "undo the last deploy to staging" as a merge request that
  reverts the commit.
- A chat adapter for Microsoft Teams, and a Git adapter for another host.
- Using the Jira ticket as the source of truth when a request starts in Jira and
  not in chat.
- A summary posted when the ticket is done: what changed, where it is deployed,
  how long it took.
