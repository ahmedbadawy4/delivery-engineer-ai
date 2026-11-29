# Architecture

The idea in one sentence: a person asks for a change in a chat thread, and the
change is ticketed in Jira, written as a GitLab merge request, checked by the
GitLab pipeline, reviewed by a person, and deployed by the same pipeline, one
environment at a time.

The diagrams are Mermaid, so GitHub draws them. What each part does and where
the code lives is in the tables under the diagrams.

## 1. The parts

```mermaid
flowchart TB
    subgraph people["People"]
        direction LR
        requester(["Requester"])
        approver(["Approver"])
        reviewer(["Reviewer"])
    end

    slack["Slack"]

    subgraph agent["delivery-engineer-ai: one small service"]
        direction LR
        http["HTTP endpoints<br/>verify the sender,<br/>answer at once"]
        flow["Workflow<br/>the code decides<br/>every step"]
        guard["Change guard<br/>paths, size,<br/>protected files"]
        model["Model adapter<br/>Bedrock or scripted"]
        store[("State<br/>one record<br/>per thread")]
        http --> flow
        flow --> guard
        flow --> model
        flow --> store
    end

    jira["Jira"]
    llm["LLM provider,<br/>or a self-hosted model"]

    subgraph gitlab["GitLab project"]
        direction LR
        repo["Repository and<br/>merge requests"]
        ci["Pipeline<br/>lint, test, build, deploy"]
        repo --> ci
    end

    subgraph envs["Environments"]
        direction LR
        dev["dev"]
        staging["staging"]
        prod["production"]
    end

    requester -->|"asks for a change"| slack
    approver -->|"clicks Deploy to staging"| slack
    slack <-->|"events and clicks in,<br/>questions and status out"| agent
    agent -->|"ticket, comments, status"| jira
    agent -.->|"intake, write change,<br/>fix a failed job"| llm
    agent -->|"branch, commit, merge request,<br/>start the staging job"| gitlab
    gitlab -->|"webhooks: pipeline,<br/>merge, deployment"| agent
    reviewer -->|"reviews and merges"| repo
    ci -->|"automatic after merge"| dev
    ci -->|"manual job"| staging
    reviewer -->|"starts the production job"| prod
```

| Part | What it does | Code |
| --- | --- | --- |
| HTTP endpoints | Verify the Slack signature or the GitLab secret, drop repeated deliveries, answer 200 at once and hand the work to a background task | `src/delivery_engineer_ai/server.py`, `security.py` |
| Workflow | The state machine. Every step is code. The model is asked only for text and for a tool call | `workflow.py` |
| Change guard | Checks what the model proposes before anything is committed: protected paths, path rules, number and size of files, create or update against what exists | `guard.py` |
| Model adapter | One interface, two implementations today: Amazon Bedrock Converse and a scripted model that replays recorded replies. A third calls a self-hosted open-weight model behind an OpenAI-compatible endpoint, such as vLLM: see [private-model.md](private-model.md) | `model.py`, `selfhosted.py` |
| State | One record per Slack thread: ticket, branch, merge request, merged commits, attempts, environments reached | `store.py` |
| Clients | Small clients for the Slack, Jira and GitLab APIs, with retries on 429 and, for reads, on 5xx | `clients/` |
| Fakes | Stand-ins for Slack, Jira and GitLab used by the tests, so a whole story runs on one machine | `src/delivery_engineer_ai_fakes/` |
| Target project | The example project the agent writes to: a small service, a Helm chart and a `.gitlab-ci.yml` | `sample-app/` |

## 2. One request, start to finish

```mermaid
sequenceDiagram
    autonumber
    actor R as Requester
    participant S as Slack
    participant A as Agent
    participant M as Model
    participant J as Jira
    participant G as GitLab
    actor P as Reviewer
    actor X as Approver

    R->>S: asks for a change in a thread
    S->>A: event (signed)
    A->>M: intake: ask questions, decline, or submit
    M-->>A: submit_request
    A->>J: create issue (label chat-request)
    A->>S: "Created PROJ-12"
    A->>G: read the file tree
    loop at most 8 tool turns
        A->>M: author the change
        M-->>A: read_file or propose_changes
        A->>A: guard checks the proposal
    end
    A->>G: commit on a new branch chat/PROJ-12-slug
    A->>G: open merge request
    A->>J: comment, link, move to In Progress
    A->>S: "Opened merge request"
    G->>A: pipeline hook
    alt pipeline failed (at most 2 repair attempts)
        A->>G: read the job log
        A->>M: repair
        M-->>A: propose_changes
        A->>G: commit to the same branch
    else pipeline passed
        A->>S: "Ready for review"
    end
    P->>G: review and merge
    G->>A: merge request hook
    A->>G: read the merge request for the merged commit
    G->>G: pipeline builds and deploys dev
    G->>A: deployment hook (dev, success)
    A->>S: "Deployed to dev. Deploy to staging next?" and a button
    X->>S: clicks the button
    S->>A: interactive payload (signed)
    A->>G: play job deploy-staging
    G->>A: deployment hook (staging, success)
    A->>S: "Deployed to staging. production is started by a person"
    P->>G: plays job deploy-production
    G->>A: deployment hook (production, success)
    A->>J: comment and move to Done
    A->>S: "Deployed to production"
```

## 3. The life of a request

```mermaid
stateDiagram-v2
    [*] --> intake: first mention in a thread
    intake --> intake: questions to the requester (up to 3 rounds)
    intake --> cancelled: not a change request
    intake --> needs_human: still unclear after 3 rounds
    intake --> working: ticket created
    working --> mr_open: merge request opened
    working --> needs_human: model gives up, GitLab refuses, or no valid change
    mr_open --> mr_open: pipeline failed, repair pushed (up to 2)
    mr_open --> needs_human: repairs used up
    mr_open --> merged: a person merges
    merged --> merged: deployed to dev, staging
    merged --> done: deployed to the last environment
    done --> [*]
    cancelled --> [*]
    needs_human --> [*]
```

`needs_human` is a normal end. The agent says why in the thread and on the Jira
ticket, and a person takes over.

## 4. Who may do what

```mermaid
flowchart TB
    subgraph model_can["The model can"]
        m1["read a file"]
        m2["propose a change"]
        m3["ask a question"]
        m4["ask for a person"]
    end
    subgraph code_does["The agent code does"]
        c1["check the proposal"]
        c2["commit to a new branch"]
        c3["open the merge request"]
        c4["start the staging job after an approval"]
    end
    subgraph people_do["People do"]
        p1["review and merge"]
        p2["approve staging in Slack"]
        p3["start the production job"]
    end
    subgraph never["Nobody in the agent path can"]
        n1["merge"]
        n2["edit the pipeline file"]
        n3["deploy production"]
    end
    m2 --> c1 --> c2 --> c3 --> p1
    p1 --> c4
    p2 --> c4
    p1 --> p3
```

| Question | Answer |
| --- | --- |
| Can the model write to GitLab? | No. It has one write-shaped tool, `propose_changes`, and the guard decides whether it becomes a commit |
| Which files are off limits? | `.gitlab-ci.yml` and `.gitlab/` by default (`PROTECTED_PATHS`). Everything else is allowed, or limited to `ALLOWED_PATH_PREFIXES` if set |
| Who merges? | A person, in GitLab. The agent never calls the merge endpoint |
| Who deploys dev? | The pipeline, automatically after the merge |
| Who deploys staging? | The pipeline job is manual. The agent starts it after a click by someone on `SLACK_APPROVER_IDS`, and only for environments in `BOT_MAY_DEPLOY` |
| Who deploys production? | A person in GitLab. The configuration check refuses to start the agent if production is in `BOT_MAY_DEPLOY` |
| What stops the agent token from running production anyway? | GitLab. Protect the production environment and leave the agent's user out of its deployers. This needs GitLab Premium or Ultimate. On the Free tier, keep `BOT_MAY_DEPLOY` empty and treat the production job as a person-only step by convention |
| Where is the record of what happened? | Jira (ticket, comments, links), the merge request, the GitLab pipeline and deployment history, and the Slack thread. There is no separate audit store |

## 5. What GitLab sends and what the agent does with it

| Webhook | Used for |
| --- | --- |
| Pipeline | Passed: tell the thread. Failed on the merge request branch: repair. Failed on the default branch after a merge: tell the thread, stop |
| Merge request | Merged: read the merge request through the API for the merged commit, move the request to `merged` |
| Deployment | Success: comment on the ticket and offer the next step. Failed, canceled, blocked (waiting for an approval): tell the thread |

Deliveries are de-duplicated by GitLab's `Idempotency-Key` header, which stays
the same when GitLab retries. The shared secret in `X-Gitlab-Token` is the only
sender check; GitLab's signed webhooks (newer versions) are not implemented.

## 6. Failure handling

| What goes wrong | What the agent does |
| --- | --- |
| The requester is unclear | Asks up to 3 questions per round, for up to 3 rounds, then asks for a Jira ticket by hand |
| The model proposes a protected file or a bad path | The guard rejects it and the model is told why. It can try again inside its 8 tool turns |
| The model calls no tool | Told once to use a tool. If it still does not, at intake the thread is asked to try again, and while writing or repairing the request goes to a person |
| Jira is down at intake | Tells the thread. No branch or merge request is made |
| Jira is down later | Logged and skipped. The change continues |
| GitLab refuses the commit or the merge request | Hands over to a person with the reason |
| The pipeline fails | Reads the failed job log (last 6000 characters), asks the model for a fix, commits to the same branch. At most 2 attempts |
| A deploy fails | Tells the thread and the ticket. A person looks. No automatic retry |
| The same Slack or GitLab event arrives twice | Handled once |
| A person clicks the deploy button twice | One job is started |
| The agent restarts | State is in SQLite, so open requests continue when the next event arrives. Work that was running at that moment is not resumed |

## 7. Settings that shape the flow

| Setting | Default | Meaning |
| --- | --- | --- |
| `ENVIRONMENTS` | `dev,staging,production` | Order a change moves through. The first is deployed by the pipeline, the last is always a person's |
| `BOT_MAY_DEPLOY` | `staging` | Environments the agent may start after a Slack approval |
| `SLACK_APPROVER_IDS` | empty | Slack users who may click the deploy button. Empty means nobody |
| `PROTECTED_PATHS` | `.gitlab-ci.yml,.gitlab/` | Paths the model may never change |
| `ALLOWED_PATH_PREFIXES` | empty | If set, the model may only change paths under these |
| `MAX_FILES`, `MAX_FILE_BYTES` | 10, 100000 | Size of one proposal |
| `MAX_CLARIFY_ROUNDS` | 3 | Question rounds at intake |
| `MAX_REPAIR_ATTEMPTS` | 2 | Fix attempts per merge request |
| `MAX_TOOL_TURNS` | 8 | Model tool turns per authoring or repair step |
| `MODEL_PROVIDER` | `bedrock` | `bedrock`, `openai_compatible` (a self-hosted server) or `scripted` (recorded replies, for tests) |
| `MODEL_ID` | empty | Bedrock model id, or the model name the self-hosted server serves |
| `MODEL_BASE_URL`, `MODEL_API_KEY` | empty | Self-hosted server address (including `/v1`) and optional key |
| `MODEL_REQUEST_EXTRA` | empty | JSON merged into every self-hosted request, for example `{"temperature": 0.2}` |
| `MODEL_FORCE_TOOL` | unset | Force a tool call. Unset means off for Bedrock and on for a self-hosted server |
| `MODEL_MAX_TOKENS`, `MODEL_TIMEOUT_SECONDS` | 16000, 120 | Reply length limit, and the wait for a self-hosted reply |
| `JIRA_TRANSITION_STARTED`, `JIRA_TRANSITION_DONE` | `In Progress`, `Done` | Transition names. Empty means "leave the ticket where it is" |

## 8. Limits of this skeleton

- It runs as one process with one SQLite file. Thread locks are in memory, so
  run exactly one copy.
- The person is identified by Slack user id. Mapping a Slack user to a GitLab
  user (so the merge request names the requester) is not done.
- The tests and the example scenarios run against fakes of Slack, Jira and
  GitLab that follow the documented API shapes, with a scripted model. Nothing
  here has talked to the real services or to a real model. The list of what to
  do against the real ones is in [todo.md](todo.md).
