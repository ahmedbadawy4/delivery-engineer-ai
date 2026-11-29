"""Whole stories through the agent and the fakes of Slack, Jira and GitLab.

The model is scripted, so these show that the workflow does the right thing at
each step. The GitLab fake runs the sample app's real tests on every merge
request branch, so "the pipeline passed" and "the pipeline failed" are real.
"""

import pytest

from delivery_engineer_ai.clients.http import ApiError
from delivery_engineer_ai_fakes import scenarios
from delivery_engineer_ai_fakes.harness import environment
from delivery_engineer_ai_fakes.world import APPROVER

pytestmark = pytest.mark.anyio


def buttons(env, ts):
    """The bot messages in a thread that carry a button."""
    return [m for m in env.slack.bot_messages(ts) if m.get("blocks")]


async def test_a_request_goes_from_chat_to_production(anyio_backend):
    async with environment(scenarios.add_version_endpoint()) as env:
        ts = await env.slack.say("UALICE", scenarios.ADD_VERSION_REQUEST)
        await env.settle()

        # Jira has one ticket, written from the request.
        assert list(env.jira.issues) == ["PROJ-1"]
        issue = env.jira.issues["PROJ-1"]
        assert issue["fields"]["summary"] == "Add a /version endpoint"
        assert issue["fields"]["labels"] == ["chat-request", "feature"]
        assert issue["status"] == "In Progress"
        assert issue["links"][0]["url"] == env.gitlab.mrs[1].web_url

        # GitLab has a branch named after the ticket and one merge request.
        branch = "chat/PROJ-1-add-a-version-endpoint"
        assert list(env.gitlab.mrs) == [1]
        mr = env.gitlab.mrs[1]
        assert (mr.source, mr.target, mr.state) == (branch, "main", "opened")
        assert "/version" in env.gitlab.files[branch]["service/main.py"]
        assert "/version" not in env.gitlab.files["main"]["service/main.py"]
        assert "http://fakes/jira/browse/PROJ-1" in mr.description

        # The real tests ran on the branch and passed. Nobody has merged yet.
        pipeline = next(iter(env.gitlab.pipelines.values()))
        assert pipeline.status == "success"
        assert "passed" in pipeline.jobs[0].trace
        said = env.slack.bot_text(ts)
        assert "Created <http://fakes/jira/browse/PROJ-1|PROJ-1>" in said
        assert "Opened merge request" in said and "I never merge" in said
        assert "The pipeline passed" in said

        # A person merges. The pipeline deploys to dev and the bot offers staging.
        await env.gitlab.merge(1)
        await env.settle()
        assert "/version" in env.gitlab.files["main"]["service/main.py"]
        assert env.gitlab.deploys == [("dev", "running"), ("dev", "success")]
        offer = buttons(env, ts)
        assert len(offer) == 1 and "Deploy to staging next?" in offer[0]["text"]

        # An approver clicks. The bot starts the staging job. Production is a person's.
        assert await env.slack.click(APPROVER, offer[0], "deploy:staging") == 200
        await env.settle()
        assert ("staging", "success") in env.gitlab.deploys
        assert "started the deploy to staging" in env.slack.bot_text(ts)
        assert "production is started by a person in GitLab" in env.slack.bot_text(ts)
        assert ("production", "success") not in env.gitlab.deploys

        await env.gitlab.run_manual("deploy-production")
        await env.settle()
        assert issue["status"] == "Done"
        assert "PROJ-1 is done" in env.slack.bot_text(ts)
        assert env.model.remaining == 0


# --- other stories ----------------------------------------------------------


async def merge_and_offer(env, ts):
    """A reviewer merges merge request 1. Returns the staging button message."""
    await env.gitlab.merge(1)
    await env.settle()
    offer = buttons(env, ts)
    assert len(offer) == 1
    return offer[0]


async def test_a_config_change_touches_only_the_values_file(anyio_backend):
    async with environment(scenarios.scale_staging()) as env:
        ts = await env.slack.say("UALICE", scenarios.SCALE_STAGING_REQUEST)
        await env.settle()
        branch = next(iter(env.gitlab.files.keys() - {"main"}))
        changed = {
            path
            for path, text in env.gitlab.files[branch].items()
            if text != env.gitlab.files["main"].get(path)
        }
        assert changed == {"charts/app/values-staging.yaml"}
        assert "replicaCount: 3" in env.gitlab.files[branch][next(iter(changed))]
        assert env.jira.issues["PROJ-1"]["fields"]["labels"] == [
            "chat-request",
            "config",
        ]
        assert "The pipeline passed" in env.slack.bot_text(ts)


async def test_a_failing_pipeline_is_repaired_with_the_log(anyio_backend):
    async with environment(scenarios.pipeline_fails_then_fix()) as env:
        ts = await env.slack.say("UALICE", scenarios.ADD_VERSION_REQUEST)
        await env.settle()
        said = env.slack.bot_text(ts)
        assert "The pipeline failed in test. Fix attempt 1 of 2 is pushed" in said
        assert "The pipeline passed" in said
        assert [c[2] for c in env.gitlab.commits][
            -1
        ] == "Fix the field name of /version"
        record = env.store.by_thread("C1", ts)
        assert record.repair_attempts == 1 and record.state.value == "mr_open"
        # The repair prompt carried the real log of the failed pytest run.
        repair_prompt = env.model.calls[2][1][0].text
        assert "$ pytest -q" in repair_prompt and "FAILED" in repair_prompt
        assert env.model.remaining == 0


async def test_the_bot_gives_up_after_its_repair_attempts(anyio_backend):
    async with environment(scenarios.pipeline_never_passes()) as env:
        ts = await env.slack.say("UALICE", scenarios.ADD_VERSION_REQUEST)
        await env.settle()
        said = env.slack.bot_text(ts)
        assert said.count("Fix attempt") == 2
        assert "I could not fix it (2 attempts)" in said
        assert env.store.by_thread("C1", ts).state.value == "needs_human"
        assert env.model.remaining == 0
        # Nothing was merged or deployed.
        assert env.gitlab.mrs[1].state == "opened" and env.gitlab.deploys == []


async def test_a_vague_request_gets_a_question_then_a_ticket(anyio_backend):
    async with environment(scenarios.clarifies_first()) as env:
        ts = await env.slack.say("UALICE", "<@UBOT> make it faster")
        await env.settle()
        assert "Before I start, I need to know" in env.slack.bot_text(ts)
        assert env.jira.issues == {}
        # The answer is a plain reply in the thread, with no mention.
        await env.slack.say(
            "UALICE", "staging, three replicas", thread_ts=ts, mention=False
        )
        await env.settle()
        assert list(env.jira.issues) == ["PROJ-1"]
        assert env.store.by_thread("C1", ts).clarify_rounds == 1
        assert "The pipeline passed" in env.slack.bot_text(ts)


async def test_the_bot_stops_asking_after_three_rounds(anyio_backend):
    ask = scenarios.reply("", scenarios.call("ask_questions", questions=["More?"]))
    async with environment([ask, ask, ask, ask]) as env:
        ts = await env.slack.say("UALICE", "<@UBOT> do something")
        for _ in range(3):
            await env.settle()
            await env.slack.say("UALICE", "dunno", thread_ts=ts, mention=False)
        await env.settle()
        said = env.slack.bot_text(ts)
        assert said.count("Before I start") == 3
        assert "Please open one in Jira" in said
        assert env.store.by_thread("C1", ts).state.value == "needs_human"


async def test_a_protected_file_is_refused_and_the_model_is_told(anyio_backend):
    async with environment(scenarios.tries_a_protected_file()) as env:
        ts = await env.slack.say("UALICE", scenarios.SCALE_STAGING_REQUEST)
        await env.settle()
        results = env.model.calls[-1][1][-1].results
        assert results[0].is_error and "protected" in results[0].content
        branch = next(iter(env.gitlab.files.keys() - {"main"}))
        assert env.gitlab.files[branch].get(".gitlab-ci.yml") == env.gitlab.files[
            "main"
        ].get(".gitlab-ci.yml")
        assert "The pipeline passed" in env.slack.bot_text(ts)


async def test_the_model_can_hand_over_to_a_person(anyio_backend):
    async with environment(scenarios.needs_a_person()) as env:
        ts = await env.slack.say("UALICE", "<@UBOT> add a security scan to CI")
        await env.settle()
        assert "A person needs to take this one" in env.slack.bot_text(ts)
        assert env.gitlab.mrs == {}
        comment = env.jira.issues["PROJ-1"]["comments"][-1]
        assert "The assistant stopped" in str(comment)
        assert env.store.by_thread("C1", ts).state.value == "needs_human"


async def test_a_question_is_declined_without_a_ticket(anyio_backend):
    async with environment(scenarios.declines()) as env:
        ts = await env.slack.say("UALICE", "<@UBOT> what is Kubernetes?")
        await env.settle()
        assert "question, not a change request" in env.slack.bot_text(ts)
        assert env.jira.issues == {} and env.gitlab.mrs == {}
        assert env.store.by_thread("C1", ts).state.value == "cancelled"


async def test_the_message_event_can_arrive_before_the_mention(anyio_backend):
    async with environment(scenarios.scale_staging()) as env:
        ts = await env.slack.say(
            "UALICE", scenarios.SCALE_STAGING_REQUEST, message_first=True
        )
        await env.settle()
        assert list(env.jira.issues) == ["PROJ-1"]
        assert env.model.remaining == 0
        assert env.slack.bot_text(ts).count("Created") == 1


async def test_a_repeated_slack_event_is_handled_once(anyio_backend):
    async with environment(scenarios.scale_staging()) as env:
        await env.slack.say("UALICE", scenarios.SCALE_STAGING_REQUEST, mention=True)
        again = env.slack.last_event_body
        await env.settle()
        for _ in range(2):  # Slack retries when it has no answer in time
            assert (
                await env.slack.send("/slack/events", again, "application/json") == 200
            )
        await env.settle()
        assert list(env.jira.issues) == ["PROJ-1"] and list(env.gitlab.mrs) == [1]


async def test_a_mention_after_the_work_gets_a_status(anyio_backend):
    async with environment(scenarios.scale_staging()) as env:
        ts = await env.slack.say("UALICE", scenarios.SCALE_STAGING_REQUEST)
        await env.settle()
        await env.slack.say("UALICE", "<@UBOT> status?", thread_ts=ts)
        await env.settle()
        assert "the merge request is open" in env.slack.bot_text(ts)
        assert len(env.jira.issues) == 1


async def test_only_an_approver_can_start_the_staging_deploy(anyio_backend):
    async with environment(scenarios.scale_staging()) as env:
        ts = await env.slack.say("UALICE", scenarios.SCALE_STAGING_REQUEST)
        await env.settle()
        offer = await merge_and_offer(env, ts)
        await env.slack.click("UMALLORY", offer, "deploy:staging")
        await env.settle()
        assert "<@UMALLORY> is not on the list" in env.slack.bot_text(ts)
        assert ("staging", "running") not in env.gitlab.deploys
        # An approver can still do it afterwards.
        await env.slack.click(APPROVER, offer, "deploy:staging")
        await env.settle()
        assert ("staging", "success") in env.gitlab.deploys


async def test_a_double_click_deploys_once(anyio_backend):
    async with environment(scenarios.scale_staging()) as env:
        ts = await env.slack.say("UALICE", scenarios.SCALE_STAGING_REQUEST)
        await env.settle()
        offer = await merge_and_offer(env, ts)
        await env.slack.click(APPROVER, offer, "deploy:staging")
        await env.slack.click(APPROVER, offer, "deploy:staging")
        await env.settle()
        assert env.gitlab.deploys.count(("staging", "success")) == 1


async def test_the_bot_never_starts_production(anyio_backend):
    async with environment(scenarios.scale_staging()) as env:
        ts = await env.slack.say("UALICE", scenarios.SCALE_STAGING_REQUEST)
        await env.settle()
        offer = await merge_and_offer(env, ts)
        # A forged button that asks for production, from an approver.
        forged = {
            "channel": offer["channel"],
            "ts": offer["ts"],
            "blocks": [
                {
                    "elements": [
                        {
                            "action_id": "deploy:production",
                            "value": '{"request": 1, "env": "production"}',
                        }
                    ]
                }
            ],
        }
        await env.slack.click(APPROVER, forged, "deploy:production")
        await env.settle()
        assert "I do not deploy to production" in env.slack.bot_text(ts)
        assert all(env != "production" for env, _ in env.gitlab.deploys)


async def test_gitlab_refusing_production_is_the_second_lock(anyio_backend):
    # Even if something tried, GitLab's own rules stop the bot's token: the fake
    # answers 403 for the production job unless a person plays it.
    async with environment(scenarios.scale_staging()) as env:
        await env.slack.say("UALICE", scenarios.SCALE_STAGING_REQUEST)
        await env.settle()
        await env.gitlab.merge(1)
        await env.settle()
        pipeline = max(env.gitlab.pipelines.values(), key=lambda p: p.id)
        job = next(j for j in pipeline.jobs if j.name == "deploy-production")
        assert job.status == "manual"
        with pytest.raises(ApiError) as refused:
            await env.agent.state.workflow.gitlab.play(job.id)
        assert refused.value.status == 403
        assert all(name != "production" for name, _ in env.gitlab.deploys)
