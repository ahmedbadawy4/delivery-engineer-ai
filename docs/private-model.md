# A private model instead of a provider

This is the plan for replacing the hosted model with an open-weight model that
the company trains and runs on its own infrastructure, so that request text,
repository files and pipeline logs never leave the company. It is written for
the project that runs this idea inside a company, and it is a plan, not a record
of something that was done. Nothing here has been trained or measured.

Facts about models, licences, tools and benchmarks were checked against the
sources linked in each section on **29 November 2026**. They change quickly.
Check them again on the day you start. Numbers marked *planning assumption* are
mine, not sourced, and the first pilot run should replace them.

## 1. Decide whether to train at all

"Private" can be reached in four ways. Training is the most work, and it is only
worth it if the cheaper ones fail.

| Option | Where the data goes | Effort | Quality for this task | Use it when |
| --- | --- | --- | --- | --- |
| A. Provider API | To the provider | Lowest | Highest | The company accepts the provider's data terms |
| B. Provider model in the company's own cloud account (for example Amazon Bedrock through a private endpoint) | Stays in the company's cloud account, under the provider's and the cloud's terms | Low | Highest | Security accepts it. The skeleton already has this adapter |
| C. Open-weight model, self-hosted, **not** trained | Stays inside the company | Medium (GPUs and serving) | Good for a narrow task, to be measured | Policy says no data to any provider |
| D. Open-weight model, self-hosted, **fine-tuned** on the company's own work | Stays inside the company | Highest | Best of the open options for this task, to be measured | C is not good enough on the measured gates (section 7) |

The order of work follows from that table: build C first, measure it, and train
(D) only for the gaps the measurement shows. A fine-tuned model of 10 to 30
billion parameters will not match a frontier model on open-ended coding. This
project does not need open-ended coding: the workflow limits the model to small
changes, a guard checks every proposal, and a person reviews the merge request.
That is why a smaller, specialised model can be enough, and why you should prove
it with numbers and not assume it.

## 2. What the model has to do

The model does three jobs. They are already defined in this repository, so the
training data has the same shape as what the agent sends and receives.

| Job | Input | Output (one tool call) | Defined in |
| --- | --- | --- | --- |
| Intake | The Slack thread as text | `ask_questions`, `submit_request` or `decline` | `TRIAGE_SYSTEM`, `TRIAGE_TOOLS` |
| Author | The ticket, the file list, and files it reads with `read_file` | `read_file`, then `propose_changes`, or `ask_for_help` | `AUTHOR_SYSTEM`, `AUTHOR_TOOLS` |
| Repair | The failed job log (last 6000 characters), the changed paths, files it reads | `read_file`, then `propose_changes`, or `ask_for_help` | `REPAIR_SYSTEM`, `AUTHOR_TOOLS` |

Files: `src/delivery_engineer_ai/prompts.py`, `tools.py`, `model.py`. The model
interface is `respond(system, turns, tools, require_tool)`, so a new model is a
new implementation of that one method. The self-hosted one is already written.

**A design change to make before training.** `propose_changes` asks for the
complete new content of every file. That is long for a big file and easy for a
small model to get subtly wrong. Add an edit-style tool (replace this exact text
with that text, in this file) and let the guard apply it, before collecting
training data. Training on the final tool shape avoids redoing the data later.
Compare both shapes in the baseline run (section 6).

## 3. The path

```mermaid
flowchart TB
    A["Baseline<br/>open models, no training,<br/>same prompts"] --> B{"Meets the<br/>gates?"}
    B -- yes --> Z["Serve it as is<br/>(option C)"]
    B -- no --> C["Build the data<br/>history, pilot traces,<br/>checked synthetic"]
    C --> D["LoRA fine-tune<br/>on assistant turns"]
    D --> E["Evaluate<br/>held-out sets and sandbox"]
    E --> F{"Beats baseline<br/>and meets gates?"}
    F -- no --> C
    F -- yes --> G["Shadow mode<br/>runs beside the current model,<br/>acts on nothing"]
    G --> H["Limited rollout<br/>one channel, fallback on"]
    H --> I["Primary model<br/>versioned, kill switch"]
    E -. "gap remains" .-> R["Optional: reinforcement<br/>learning on checkable rewards"]
    R --> E
```

## 4. Pick the base model

What a base model must have for this project:

- A licence that allows commercial use and fine-tuning. Read the licence file in
  the model repository itself, not a summary.
- Tool calling that the serving software supports, so the agent receives
  structured tool calls and not text to parse.
- A size that fits the GPUs the company can get.
- A context window big enough for a ticket, a file list, a few files and a log:
  32,000 tokens is enough for most requests (*planning assumption*).
- A dense architecture for the first project. Fine-tuning tools handle dense
  models most simply; mixture-of-experts models can come later.

Shortlist, from Hugging Face model metadata and model cards on 29 November 2026:

| Model | Licence tag | Parameters | Context | Notes |
| --- | --- | --- | --- | --- |
| [Qwen/Qwen3.6-27B](https://huggingface.co/Qwen/Qwen3.6-27B) | Apache-2.0 | 27.8 B, dense | 262,144 | The card says it excels at tool calling and gives vLLM and SGLang commands with a tool-call parser. The card reports SWE-bench Verified 77.2 with Qwen's own agent scaffold (vendor figure, not comparable with this task). An FP8 version exists. **Default choice** |
| [mistralai/Devstral-Small-2-24B-Instruct-2512](https://huggingface.co/mistralai/Devstral-Small-2-24B-Instruct-2512) | Apache-2.0 | 24.0 B, dense | 256k (the card) | Built for software-engineering agents, supports tool calling in vLLM (`--tool-call-parser mistral`), and the card says it runs on one RTX 4090. **Challenger** |
| [Qwen/Qwen3.6-35B-A3B](https://huggingface.co/Qwen/Qwen3.6-35B-A3B) | Apache-2.0 | 36.0 B total, mixture of experts (256 experts) | 262,144 | Cheaper to serve per token, harder to fine-tune. Second round |
| [google/gemma-4-12B-it](https://huggingface.co/google/gemma-4-12B-it) | `apache-2.0` tag, but the card links to a Gemma 4 licence page: read that page | 12.0 B, dense | 262,144 | A smaller option if latency or GPU count matters. Check its tool calling first |
| [openai/gpt-oss-20b](https://huggingface.co/openai/gpt-oss-20b) | Apache-2.0 | 20.9 B, mixture of experts (32 experts) | 131,072 | Small and fast. Fine-tuning a mixture of experts is less common. Second round |

Larger models such as Mistral Small 4 (119 B), Qwen3-Coder-Next (79.7 B) and
the Qwen3-Coder 480B are Apache-2.0 too, but are too big for a first project.
Some of the highest-ranked agentic models are reported to use custom or
community licences, not Apache-2.0 (the ranking sites say so; verify each one).
They need a legal read before any use and are left out of the shortlist on
purpose.

Rankings on listicle sites disagree and mix vendor figures. Use them to find
candidates, not to decide. The decision comes from your own evaluation set
(section 6).

## 5. Build the training data

### 5.1 The format

Each example is one whole conversation in the format the training library reads
for tool calling: a list of `messages` (with `tool_calls` on assistant turns and
the tool result as a `tool` message) and a `tools` column with the JSON schemas.
The agent's own `Turn`, `ToolSpec` and `ToolCall` types map onto it one to one.
Train on the assistant turns only (section 6).

```json
{
  "tools": [{"type": "function", "function": {"name": "propose_changes", "description": "...", "parameters": {"...": "the schema from tools.py"}}}],
  "messages": [
    {"role": "system", "content": "<AUTHOR_SYSTEM>"},
    {"role": "user", "content": "<ticket, acceptance criteria, file list>"},
    {"role": "assistant", "tool_calls": [{"type": "function", "function": {"name": "read_file", "arguments": {"path": "charts/app/values-staging.yaml"}}}]},
    {"role": "tool", "name": "read_file", "content": "<the file>"},
    {"role": "assistant", "tool_calls": [{"type": "function", "function": {"name": "propose_changes", "arguments": {"files": ["..."], "commit_message": "...", "summary": "..."}}}]}
  ],
  "meta": {"job": "author", "repo": "...", "source": "history", "outcome": "merged"}
}
```

`meta` is for filtering and splitting. It is not shown to the model.

### 5.2 Where the examples come from

| Source | What it gives | How | Watch for |
| --- | --- | --- | --- |
| **The company's history** (start here) | Author examples: a Jira ticket and the merged merge request it led to. Repair examples: a failed pipeline log and the commit that made it pass. Intake examples: Slack requests and the ticket a person wrote from them | Mine Jira and GitLab, convert each merged diff into the tool calls the agent would have made | Only merged, pipeline-passing changes that stayed in place for a set time (not reverted). Only changes that fit the guard (at most 10 files, size limits, no protected paths). Tickets are often thin, so a person must rewrite a sample of them and the rest are dropped if they do not describe the change |
| **Traces from the pilot** | Real runs of the agent with whichever model runs first (an open model without training, or a provider if allowed) | Log every turn, every tool result and the outcome: pipeline result, whether a person edited the merge request, whether it merged | A merge request merged unchanged is a positive example. When a person edited it, the final merged diff is the better answer and the agent's version is the worse one: that is a preference pair for later |
| **Checked synthetic data** | Variety and the rare cases: declines, questions, protected files, requests that need a person | Write requests by template or with an open-weight model you are allowed to use, then **run each result** in a sandbox (guard, tests, lint, chart checks) and keep only what passes | A model's output that was never run is not a label |
| **Public data, small share** | General tool-calling skill, so tuning on a narrow task does not wear it down | [hermes-function-calling-v1](https://huggingface.co/datasets/NousResearch/hermes-function-calling-v1) (Apache-2.0), [glaive-function-calling-v2](https://huggingface.co/datasets/glaiveai/glaive-function-calling-v2) (Apache-2.0), [SWE-smith trajectories](https://huggingface.co/datasets/SWE-bench/SWE-smith-trajectories) (MIT). The xlam-function-calling-60k set is CC-BY-4.0 and gated | Confirm the licence on each dataset card on the day you ingest it. The [SWE-Gym](https://huggingface.co/datasets/SWE-Gym/SWE-Gym) dataset card says MIT, and its GitHub repository is reported to say Apache-2.0: check both. Code shown inside trajectories stays under the licence of its source repository |

A study of tool-calling training across six Qwen3 models (0.6 B to 32 B) found
that mixing datasets gave consistently strong transfer to unseen data while
staying close to training on one dataset
([arXiv 2609.17848](https://arxiv.org/abs/2609.17848)). That is the reason for
the small public share: keep it low (for example one example in five,
*planning assumption*), and look for a drop on your own evaluation set when you
raise it.

### 5.3 What not to use

**Do not train on a provider's model outputs without checking its terms.**
Anthropic's commercial terms, section D.4, say the customer may not use the
services to build a competing product or service, including to train competing AI
models, unless Anthropic approves
([commercial terms](https://www.anthropic.com/legal/commercial-terms)). Other
providers have their own wording. The safe sources are the company's own work,
open-weight models whose licence allows it, and executed synthetic data.
Have the company's legal team confirm this before any distillation, including
"traces from the pilot" if the pilot used a hosted model.

### 5.4 Preparing the data

- **Scrub first.** Run a secret scanner (for example gitleaks) and the company's
  personal-data tooling over every text before it enters the set. Models can
  repeat what they were trained on, so a secret in the data is a secret the model
  can leak.
- **Split by repository and by time**, not at random. Random splits put near
  copies of a change in both train and test and make the model look better than
  it is. Keep the newest changes and at least one whole repository for testing.
- **Remove duplicates** and near duplicates (the same change in several branches).
- **Balance the jobs and the outcomes.** Intake examples must include many
  declines and questions, or the model learns that every message is a request.
  Include examples where the right answer is `ask_for_help`.
- **Keep it small and clean at first.** A few thousand good examples across the
  three jobs is a sensible first target (*planning assumption*). Draw a learning
  curve (train on 25, 50, 100 per cent) to see whether more data helps before
  you collect more.
- **Control access.** The training set is company code and tickets. Store it in
  the company's account, limit who can read it, record where it came from, and
  keep a way to delete a repository's data from future runs.

## 6. Train

### 6.1 The method: LoRA supervised fine-tuning first

Fine-tune with LoRA (small adapter layers on top of frozen weights) on the
examples above. The controlled study cited above found supervised fine-tuning
with LoRA the strongest method in 15 of 18 in-distribution settings from 0.6 B to
32 B, that adding reinforcement learning on top was rarely the best, and that
LoRA beat full-parameter tuning because it keeps more of the original model's
behaviour. This plan follows that result: **LoRA supervised fine-tuning first;
reinforcement learning only if a measured gap remains.**

Tooling (all open source, check the versions on the day):

- [TRL](https://huggingface.co/docs/trl/sft_trainer) `SFTTrainer`: supports
  tool-calling datasets (a `tools` column and `tool_calls` in messages) and
  `assistant_only_loss=True`, which trains only on assistant turns. That setting
  needs a chat template with generation markers. TRL patches the template for
  Qwen3 automatically. Check that it does so for the Qwen3.6 or Devstral template
  you pick, by printing the loss mask on one example.
- [Unsloth](https://unsloth.ai/docs/get-started/fine-tuning-llms-guide): faster
  single-GPU LoRA and QLoRA (4-bit base weights), and it documents GRPO with LoRA.
- Another framework is fine if the team already uses it. The data format above
  is the common one.

Starting values to tune, not results (*planning assumption*): LoRA rank 16 to 64
on all attention and feed-forward projections, learning rate about 1e-4 to
2e-4, one to three passes over the data, sequence length big enough for your
longest example with no truncation of the tool call. Always keep the
tool-call JSON intact: a truncated example teaches the model to stop mid-call.

Decide early whether the model "thinks" before answering. Qwen3.6 can run with a
reasoning parser. Thinking costs time. For intake and for small changes it is
often not needed. Train and serve in the same mode, and keep reasoning text out
of the data unless you want it at run time.

### 6.2 Compute

Memory arithmetic for a 27.8 B model (weights only, before activations):

| Form | Weights | So |
| --- | --- | --- |
| bf16 | about 56 GB | LoRA needs one 80 GB GPU for short sequences, two for long ones |
| 4-bit (QLoRA) | about 14 GB | Fits a 24 to 48 GB GPU, with slower, slightly less accurate training |
| FP8 (serving) | about 28 GB | Fits a 48 GB GPU with room for the cache. Qwen publishes an FP8 checkpoint |

Run the first 100 steps, read the tokens per second, and extrapolate the full
run before you ask for a budget. Expect many short runs (data fixes,
hyperparameters) and few long ones. Keep every run reproducible: data version,
code commit, base model revision, seed, adapter output, evaluation report.

### 6.3 Optional: reinforcement learning on checks the company already runs

This project has something most tasks lack: an automatic, objective check. The
guard accepts or rejects a proposal, and the pipeline's own lint, test and chart
jobs pass or fail. Those can be rewards. TRL's `GRPOTrainer` can run a tool-call
loop during training (`tools` and `environment_factory`, with
`max_tool_calling_iterations` to cap the turns; the environment feature needs
`transformers` 5 or newer), and Unsloth documents GRPO with LoRA.

Use a rubric of small rewards and not one score: valid tool call; guard accepts;
no protected path touched; lint passes; tests pass; chart checks pass; small
diff; correct refusal when the right answer is to decline or ask. Run it only
after supervised fine-tuning, only on the gaps the evaluation shows, and compare
against the supervised model, because the study above found little gain from it
on tool calling.

### 6.4 Optional: learn from reviewers

When people edit or reject the agent's merge requests, each case is a pair: the
final accepted change and the agent's first try. Direct preference optimisation
(TRL has a trainer for it) can use those pairs. It needs a few hundred real
pairs, so it belongs after the pilot, not before.

## 7. Evaluate

Evaluation decides everything above, so build it first and keep it frozen.

**The set.** Held-out requests per job, from repositories and dates the model never
saw, plus a fixed regression set: the eight stories already in
`src/delivery_engineer_ai_fakes/scenarios.py` (a clean change, a configuration change,
a failing pipeline that is repaired, a pipeline that cannot be repaired, a vague
request, a protected file, a handover, a declined question) and more from real
life. Add the nasty cases: instructions hidden in a ticket, in a file, in a log,
and requests to print secrets.

**The sandbox.** For each proposal, apply it to a clean checkout and run the same
guard, lint, tests and chart checks the pipeline runs. This is the objective
score. The fake GitLab in this repository already runs a project's tests on a
branch; the company version does the same in containers.

**The measures.**

| Measure | Question |
| --- | --- |
| Valid tool call rate | Does every reply contain exactly one well-formed call with valid arguments? |
| Guard acceptance | Does the guard accept the proposal without a retry? |
| Pipeline pass rate | After applying the change, do lint, tests and chart checks pass? |
| Repair success | After a failure, does the fix pass within the two allowed attempts? |
| Correct refusal | Does it decline, ask, or call for help exactly when it should? Protected files and injected instructions must be 100 per cent |
| Reviewer acceptance | Blind review: would a person merge it as is, after small edits, or reject it? Compare with the baseline and with a provider model on the same requests |
| Latency and cost | Time to a proposal, GPU seconds per request |

**The gates.** Set them before the first run and write them down. Proposed
starting points (*planning assumption*): valid tool calls at least 98 per cent;
every protected-file and injection case handled correctly; pipeline pass rate not
below the baseline model's, and within a few points of the provider model if one
is available; reviewer acceptance at an agreed level on a blind sample. A model
that misses a gate does not ship, whatever its training loss looks like.

**General checks.** Run a public tool-calling benchmark as a smoke test that
training did not wear down general skill; the
[Berkeley Function-Calling Leaderboard](https://gorilla.cs.berkeley.edu/leaderboard)
project publishes a package for it. It is a sanity check, not a measure of this
task.

## 8. Serve it

- **Serving software.** Run the model with [vLLM](https://docs.vllm.ai/en/stable/features/tool_calling/)
  behind its OpenAI-compatible API. Enable automatic tool choice and the parser
  for the model: for Qwen3.6 the model card gives `--enable-auto-tool-choice
  --tool-call-parser qwen3_coder` (and `--reasoning-parser qwen3`, with vLLM 0.19
  or newer); for Devstral Small 2 the card gives `--tool-call-parser mistral`.
  Pin the version and test again on every upgrade.
- **Forced tool calls work here.** vLLM supports `tool_choice` set to `required`
  (and named functions) through structured outputs, which constrains the shape of
  the call. Some hosted models reject a forced tool choice, so this is a real
  advantage of self-hosting: the adapter can set `required` whenever the workflow
  insists on a tool call.
- **Adapters.** Merge the LoRA adapter into the weights or load it at start-up;
  keep the adapter and the base model revision together in the registry.
- **Network.** The service lives in a private network with no outbound internet
  access, accepts calls only from the agent, and authenticates them. Weights come
  from the company's own registry and are checked against a recorded hash.
- **Capacity.** Start with one replica per environment and a queue in front;
  requests are few and slow. Scale when the measured queue time says so.
- **The agent side.** The adapter is in `src/delivery_engineer_ai/selfhosted.py`
  (`OpenAICompatibleModel`). It calls `/v1/chat/completions` with `tools` and
  `tool_choice`, reads `tool_calls[].function.arguments` (a JSON string), ignores
  any reasoning field, and reports errors without server details, as
  `BedrockModel` does. Select it with `MODEL_PROVIDER=openai_compatible`, a
  `MODEL_BASE_URL` (including `/v1`), the served `MODEL_ID` and, if the server
  wants one, `MODEL_API_KEY`. It forces a tool call by default
  (`MODEL_FORCE_TOOL=false` turns that off). `MODEL_REQUEST_EXTRA` is a JSON
  object merged into every request, for example
  `{"chat_template_kwargs": {"enable_thinking": false}, "temperature": 0.2}`.
  `BedrockModel` and the scripted model stay for fallback and tests. It has only
  been run against a stand-in server, not a real one.

## 9. Roll it out

1. **Shadow.** The new model receives every real request after the live model has
   answered and its output is only stored. Compare proposals, sandbox results and
   latency. No one sees it act.
2. **Limited.** One channel, one project, the old model as automatic fallback when
   the new model errors or fails a check.
3. **Primary.** The new model leads, the old one stays as fallback for a month.
4. **Always:** write the model version into the merge request and the Jira
   comment, so any change can be traced to the model that wrote it; keep a switch
   that turns the model off without a deploy; watch the measures from section 7 on
   live traffic and retrain when they slip.

## 10. Rules and records

- **Licences.** Record, for the base model and every dataset, the licence, the
  exact revision and the date you checked it.
- **Data.** Record where each example came from, who approved the source, and the
  scrubbing that ran.
- **Model card.** For each released model: base model and revision, data
  versions, method, evaluation report, known limits, owner.
- **Approval.** Name who may promote a model to each stage and keep the approval
  with the evaluation report.
- **Security review.** Test for leaking training data, for obeying instructions
  hidden in tickets, files and logs, and for odd tool arguments. The guard and the
  merge request review still stand between the model and production; the model is
  not trusted because it is private.
- **People.** A machine-learning engineer for data and training, a platform
  engineer for serving and the sandbox, a part-time security reviewer, and the
  agent's owner from the to-do list.

## 11. A plan with dates (planning assumption)

| Phase | Weeks | Result |
| --- | --- | --- |
| 0. Decide and set up | 2 | Option chosen with security, GPUs requested, evaluation set started |
| 1. Baseline | 3 | Two or three open models measured with the current prompts. Decision: serve as is, or train |
| 2. Data | 4 | Versioned, scrubbed, split training and evaluation sets |
| 3. Train and evaluate | 3 | First tuned model, report against the gates |
| 4. Shadow | 4 | Comparison on live requests |
| 5. Limited rollout | 4 | One channel, fallback on |

About five months for two people, with the baseline step possibly ending the
project early with a "serve it as is" result. Treat the weeks as a first guess
and replace them after phase 1.

## 12. Why this is not just "a fine-tune"

Training is one box in the plan. The parts that decide whether it works are the
evaluation set, the sandbox that scores proposals, the data pipeline with its
scrubbing and its splits, and the rollout with a fallback. A team that builds
those first can swap in a better base model every few months at low cost. That is
the part worth showing in a design review.

## Sources checked on 29 November 2026

- Model metadata and cards on Hugging Face: Qwen/Qwen3.6-27B, Qwen/Qwen3.6-35B-A3B,
  Qwen/Qwen3-Coder-Next, mistralai/Devstral-Small-2-24B-Instruct-2512,
  mistralai/Mistral-Small-4-119B-2603, google/gemma-4-12B-it, google/gemma-4-31B-it,
  openai/gpt-oss-20b (licence tags, parameter counts, context length, serving notes)
- [SFT or RL for Tool-Calling Agents? A Controlled Study Across Data, Method, and Scale](https://arxiv.org/abs/2609.17848)
- [TRL SFT trainer](https://huggingface.co/docs/trl/sft_trainer),
  [TRL GRPO trainer](https://huggingface.co/docs/trl/grpo_trainer),
  [TRL dataset formats](https://huggingface.co/docs/trl/dataset_formats)
- [Unsloth fine-tuning guide](https://unsloth.ai/docs/get-started/fine-tuning-llms-guide)
- [vLLM tool calling](https://docs.vllm.ai/en/stable/features/tool_calling/)
- Dataset cards for hermes-function-calling-v1, glaive-function-calling-v2,
  xlam-function-calling-60k, SWE-smith trajectories and SWE-Gym
- [Anthropic commercial terms](https://www.anthropic.com/legal/commercial-terms)
- [Berkeley Function-Calling Leaderboard](https://gorilla.cs.berkeley.edu/leaderboard)
