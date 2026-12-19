# delivery-engineer-ai

**An AI delivery engineer: from a chat message to a deployed change, with people at the decisions.**

It does the routine delivery work of a junior engineer. A person writes a
request in a Slack thread. The agent turns it into a Jira ticket, writes the
change as a GitLab merge request, and watches the GitLab pipeline. A person
reviews and merges. The same pipeline deploys, one environment at a time.

This repository is an **idea with a working skeleton**, shared for learning and
study. It records the design, the architecture, the rules that keep it safe, and
the list of work needed to run it in a company. It is not production software
and it has not been connected to real Slack, Jira, GitLab or a real model.

## The flow

```mermaid
flowchart TB
    A["Request<br/>in a Slack thread"] --> B["Jira ticket<br/>made by the agent"]
    B --> C["Change written<br/>as a GitLab merge request"]
    C --> D{"Pipeline<br/>passes?"}
    D -- "no, up to 2 repairs" --> C
    D -- yes --> E["Person reviews<br/>and merges"]
    E --> F["Pipeline<br/>deploys dev"]
    F --> G["Approver clicks<br/>in Slack"]
    G --> H["Pipeline<br/>deploys staging"]
    H --> I["Person starts<br/>production job"]
    I --> J["Ticket is Done"]
```

Every arrow is a step the program takes in code. The language model is asked for
three things only: to read the request, to write the change, and to fix a
failed pipeline job. The full architecture, with more diagrams, is in
[docs/architecture.md](docs/architecture.md).

## The rules that keep it safe

- The model can read files and propose a change. It cannot write to GitLab. The
  program checks each proposal (protected paths, size, what exists) and then
  commits it to a new branch.
- The agent never merges. A person reviews the merge request in GitLab.
- The pipeline file (`.gitlab-ci.yml`) is on a protected list the model cannot
  change.
- The pipeline deploys the first environment after a merge. The agent may start
  later manual jobs only for environments you list, and only after someone on an
  approver list clicks a button in Slack.
- Production is always started by a person in GitLab. The agent refuses to start
  if its settings would let it deploy the last environment.
- Control comes from tools the team already has: Jira, merge request review and
  GitLab's own protections. There is no separate policy engine.

## What is in the repository

| Path | What it is |
| --- | --- |
| `src/delivery_engineer_ai/` | The agent: HTTP endpoints, workflow, change guard, model adapter, state, clients for Slack, Jira and GitLab |
| `src/delivery_engineer_ai_fakes/` | Stand-ins for Slack, Jira and GitLab, plus recorded model replies for eight stories |
| `sample-app/` | The project the agent writes to: a small service, a Helm chart, a deploy script and a `.gitlab-ci.yml` |
| `tests/` | Unit tests and whole-story tests that run the agent against the fakes |
| `docs/architecture.md` | The diagrams, who may do what, failure handling, settings |
| `docs/todo.md` | The work to do to run this in a company's own systems |
| `docs/private-model.md` | The plan to replace the hosted model with an open-weight model trained and run inside the company: base model choice, data, training, evaluation, serving, rollout |

## What has been shown, and what has not

The whole-story tests run the agent against the fakes with a scripted model.
They show that the workflow does the right thing in each story: a change that
passes, a configuration change, a pipeline that fails and is repaired, a
pipeline that cannot be repaired, a vague request, a refused protected file, a
handover to a person, a declined question, a click by someone who is not an
approver, and a try at production. The fake GitLab runs the sample app's real
tests on the merge request branch.

Not shown, because it needs the real systems:

- how the real Slack, Jira and GitLab behave (the fakes follow their documented
  API shapes, and a few details are listed in the to-do list as things to check)
- how well a real model writes changes and fixes failures
- the `.gitlab-ci.yml` and the Helm chart running against a real cluster
- the model adapters for Amazon Bedrock and for a self-hosted server (vLLM or any
  OpenAI-compatible API), which are checked only against stand-ins, never against
  the real service or a real model

## Try the tests

Python 3.12 or newer.

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -q
```

## Run it for real

Do not start with the code. Start with [docs/todo.md](docs/todo.md): it lists
the accounts, permissions, secrets, hosting and checks needed, in order. If the
company does not want any request text or code to leave its network, the
[private model plan](docs/private-model.md) describes how to train and serve an
open-weight model in place of a hosted one. The
settings the agent reads are listed in
[docs/architecture.md](docs/architecture.md#7-settings-that-shape-the-flow),
and `delivery-engineer-ai check-config` tells you what is missing or unsafe.

## License

Copyright 2026 Ahmed Badawy. Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0-only). You may use, change and share it under those terms, and if you run a changed version as a network service you must offer its source to the users of that service. See [LICENSE](LICENSE). This is shared as an idea for learning and study.
