import asyncio
from types import SimpleNamespace

import pytest

from conftest import asked, envelope, q, said
from voicebridge.alexa import NotForUs
from voicebridge.presence import Presence
from voicebridge.brain import Brain, Choice, parse_choice, speakable, spoken_part

HAIKU, SONNET, OPUS = "claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"


async def test_default_is_opus_on_medium(rig):
    r = rig({OPUS: "**Paris** is the capital of France."})
    reply = await r.ask(envelope("AskWhatIntent", q("is the capital of france")))
    assert said(reply) == "Paris is the capital of France."       # markdown stripped for speech
    assert reply["response"]["shouldEndSession"] is True          # one-shot question ends the session
    assert reply["response"]["card"]["title"] == "what is the capital of france"
    call = r.claude.calls[0]
    assert call["model"] == OPUS and call["output_config"] == {"effort": "medium"}
    assert len(call["messages"]) == 1 and asked(call) == "what is the capital of france"
    assert "Current date and time" in call["messages"][0]["content"][0]["text"]
    assert "thinking" not in call                                 # Opus 5.5 rejects thinking=disabled
    assert call["tools"][0]["type"] == "web_search_20250305" and len(r.claude.calls) == 1
    assert r.http.posts == []                                     # quick answer, so no interim speech
    assert r.store.rows("SELECT question, model, effort, delivered FROM turns")[0] == (
        "what is the capital of france", OPUS, "medium", "direct")


@pytest.mark.parametrize("spoken, question, model, effort", [
    ("what is the capital of peru", "what is the capital of peru", None, None),
    ("use haiku and tell me a joke", "tell me a joke", "haiku", None),
    ("use haiku to tell me a joke", "tell me a joke", "haiku", None),
    ("using haiku what is the capital of peru", "what is the capital of peru", "haiku", None),
    ("use claude sonnet to explain tides", "explain tides", "sonnet", None),
    ("use sonnet five point five to explain tides", "explain tides", "sonnet", None),
    ("use opus on high effort and compare heat pumps and boilers", "compare heat pumps and boilers", "opus", "high"),
    ("use fable on extra high to plan a garden", "plan a garden", "fable", "xhigh"),
    ("use low effort haiku and name three rivers", "name three rivers", "haiku", "low"),
    ("on high effort why do cats purr", "why do cats purr", None, "high"),
    ("use maximum effort to solve this", "solve this", None, "max"),
    ("why do cats purr using sonnet", "why do cats purr", "sonnet", None),
    ("why do cats purr using haiku on low effort", "why do cats purr", "haiku", "low"),
    ("why do cats purr on high effort", "why do cats purr", None, "high"),
    # ordinary questions that merely contain these words must be left alone
    ("what is a haiku", "what is a haiku", None, None),
    ("tell me a haiku about rain", "tell me a haiku about rain", None, None),
    ("who wrote sonnet eighteen", "who wrote sonnet eighteen", None, None),
    ("using python how do i read a file", "using python how do i read a file", None, None),
    ("use less salt or more", "use less salt or more", None, None),
    ("is high blood pressure dangerous", "is high blood pressure dangerous", None, None),
    ("on average how tall are giraffes", "on average how tall are giraffes", None, None),
    ("what is the high tide in dover", "what is the high tide in dover", None, None),
])
def test_parse_choice(spoken, question, model, effort):
    assert parse_choice(spoken) == (question, Choice(model, effort))


async def test_spoken_override_reaches_the_api(rig):
    r = rig({HAIKU: "Lima."})
    assert said(await r.ask(envelope("AskUseIntent", q("haiku on low effort and what is the capital of peru")))) == "Lima."
    call = r.claude.calls[0]
    assert call["output_config"] == {"effort": "low"} and asked(call) == "what is the capital of peru"


async def test_shortcut_intents(rig):
    r = rig({OPUS: "ok", SONNET: "ok"})
    await r.ask(envelope("ThinkIntent", q("the trolley problem")))
    await r.ask(envelope("DeepIntent", q("the riemann hypothesis")))
    await r.ask(envelope("ThinkIntent", q("the trolley problem using sonnet")))
    await r.ask(envelope("SearchIntent", q("tonight's football scores")))
    assert [(c["model"], c["output_config"]["effort"]) for c in r.claude.calls] == [
        (OPUS, "high"), (OPUS, "xhigh"), (SONNET, "high"), (OPUS, "medium")]
    assert ["asked you to look this up" in c["messages"][-1]["content"][0]["text"] for c in r.claude.calls] == [False, False, False, True]


async def test_every_effort_has_a_token_limit():
    cfg = Brain(None)._cfg
    assert set(cfg["max_tokens"]) == {"low", "medium", "high", "xhigh", "max"}
    assert cfg["default"] == {"model": "opus", "effort": "medium"}


async def test_web_search_turn_keeps_only_the_final_answer():
    block = lambda kind, text="": SimpleNamespace(type=kind, text=text)  # noqa: E731
    usage = SimpleNamespace(input_tokens=1, output_tokens=1, server_tool_use=SimpleNamespace(web_search_requests=1))
    turns = [SimpleNamespace(stop_reason="pause_turn", usage=usage,
                             content=[block("text", "Let me look that up."), block("server_tool_use")]),
             SimpleNamespace(stop_reason="end_turn", usage=usage,
                             content=[block("web_search_tool_result"), block("text", "It is "), block("text", "raining.")])]
    sent = []

    async def create(**kw):
        sent.append(list(kw["messages"]))
        return turns[len(sent) - 1]
    result = await Brain(SimpleNamespace(messages=SimpleNamespace(create=create))).answer("is it raining")
    assert result.text == "It is raining." and result.searches == 2 and result.error is None
    assert sent[1][-1] == {"role": "assistant", "content": turns[0].content}


async def test_interim_speech_when_not_instant(rig):
    r = rig({OPUS: (0.3, "Forty two.")})
    assert said(await r.ask(envelope("AskHowIntent", q("much is six times seven")))) == "Forty two."
    url, kwargs = r.http.posts[0]
    assert url == "https://api.eu.amazonalexa.com/v1/directives" and len(r.http.posts) == 1
    assert kwargs["json"]["directive"] == {"type": "VoicePlayer.Speak",
                                           "speech": "<speak>Let me think about that.</speak>"}


async def test_slow_answer_uses_continue(rig):
    r = rig({OPUS: (1.0, "The slow answer.")})
    first = await r.ask(envelope("AskWhatIntent", q("is the meaning of life")))
    assert said(first).startswith("Still thinking") and first["response"]["shouldEndSession"] is False
    again = await r.ask(envelope("ContinueIntent", new=False))
    assert said(again).startswith("Still working")
    await asyncio.sleep(0.5)
    final = await r.ask(envelope("AMAZON.ResumeIntent", new=False))     # "continue" arrives as ResumeIntent
    assert said(final) == "The slow answer."
    assert r.skill.pending == {}
    assert r.store.rows("SELECT delivered FROM turns")[0] == ("continue",)
    assert len(r.http.posts) <= 1


async def test_answer_survives_session_end(rig):
    r = rig({OPUS: (0.6, "Late answer.")})
    assert said(await r.ask(envelope("AskWhatIntent", q("time is it")))).startswith("Still thinking")
    assert await r.ask(envelope(kind="SessionEndedRequest")) == {"version": "1.0", "response": {}}
    await asyncio.sleep(0.4)
    assert said(await r.ask(envelope("ContinueIntent"))) == "Late answer."


async def test_gives_up_after_too_many_waits(rig):
    r = rig({OPUS: (30, "never")}, answer_deadline=0.05)
    await r.ask(envelope("AskWhatIntent", q("x")))
    for _ in range(5):
        assert "continue" in said(await r.ask(envelope("ContinueIntent")))
    assert "too long" in said(await r.ask(envelope("ContinueIntent")))
    assert r.skill.pending == {}


async def test_api_failure_is_spoken_not_raised(rig):
    r = rig({OPUS: RuntimeError("boom")})
    reply = await r.ask(envelope("AskWhatIntent", q("x")))
    assert "problem" in said(reply)
    assert r.store.rows("SELECT * FROM memory") == []
    assert "RuntimeError" in r.store.rows("SELECT error FROM turns")[0][0]


async def test_memory_survives_the_session_closing(rig):
    r = rig({OPUS: "<say>Paris.</say>"})
    await r.ask(envelope("AskWhatIntent", q("is the capital of france")))          # one-shot, session ends
    launch = await r.ask(envelope(kind="LaunchRequest"))
    reply = await r.ask(envelope("AskHowIntent", q("many people live there"), attrs=launch["sessionAttributes"]))
    assert reply["response"]["shouldEndSession"] is False and "history" not in reply["sessionAttributes"]
    sent = r.claude.calls[-1]["messages"]
    assert sent[0] == {"role": "user", "content": "what is the capital of france"}
    assert sent[1] == {"role": "assistant", "content": [
        {"type": "text", "text": "<say>Paris.</say>", "cache_control": {"type": "ephemeral"}}]}
    assert asked(r.claude.calls[-1]) == "how many people live there" and len(sent) == 3
    # the part before the new question is identical between calls, so caching can work
    assert r.claude.calls[0]["system"] == r.claude.calls[1]["system"]
    # another Alexa account sees none of it
    await r.ask(envelope("AskWhatIntent", q("is up"), user="user-2"))
    assert len(r.claude.calls[-1]["messages"]) == 1


async def test_memory_limits_six_hours_and_hundred_exchanges(rig):
    r = rig({OPUS: "ok"})
    for i in range(105):
        r.store.remember("user-1", f"q{i}", f"a{i}")
    history = r.store.recall("user-1", 6, 100)
    assert len(history) == 200 and history[0]["content"] == "q5" and history[-1]["content"] == "a104"
    r.store._db.execute("UPDATE memory SET ts = ts - 6 * 3600 - 1 WHERE question != 'q104'")
    assert [m["content"] for m in r.store.recall("user-1", 6, 100)] == ["q104", "a104"]
    assert r.store.rows("SELECT COUNT(*) FROM memory") == [(1,)]                    # really deleted


@pytest.mark.parametrize("conv", [True, False])
async def test_new_chat_clears_memory(rig, conv):
    r = rig({OPUS: "ok"})
    await r.ask(envelope("AskWhatIntent", q("is up")))
    r.store.remember("user-2", "q", "a")
    reply = await r.ask(envelope("ResetIntent", attrs={"conv": conv}))
    assert "afresh" in said(reply) and reply["response"]["shouldEndSession"] is not conv
    assert r.store.rows("SELECT uid FROM memory") == [("user-2",)]


async def test_memory_can_be_switched_off_and_never_blocks_an_answer(rig, monkeypatch):
    r = rig({OPUS: "ok"}, memory_hours=0)
    await r.ask(envelope("AskWhatIntent", q("is up")))
    assert r.store.rows("SELECT * FROM memory") == []
    r = rig({OPUS: "fine"})
    monkeypatch.setattr(r.store, "recall", lambda *a: 1 / 0)
    monkeypatch.setattr(r.store, "remember", lambda *a: 1 / 0)
    assert said(await r.ask(envelope("AskWhatIntent", q("is up")))) == "fine"


async def test_wrong_skill_and_private_user(rig):
    r = rig({OPUS: "x"}, user_ids=["owner"])
    with pytest.raises(NotForUs):
        await r.ask(envelope("AskWhatIntent", q("x"), app="amzn1.ask.skill.other"))
    assert "private" in said(await r.ask(envelope("AskWhatIntent", q("x"), user="stranger")))
    assert r.claude.calls == []


async def test_stop_cancels_pending(rig):
    r = rig({OPUS: (30, "never")}, answer_deadline=0.05)
    await r.ask(envelope("AskWhatIntent", q("x")))
    task = r.skill.pending["user-1"].task
    reply = await r.ask(envelope("AMAZON.StopIntent"))
    await asyncio.sleep(0)
    assert reply["response"] == {"shouldEndSession": True} and task.cancelled()


def device(dev_id):
    return {"device": {"name": "device", "value": dev_id, "resolutions": {"resolutionsPerAuthority": [
        {"status": {"code": "ER_SUCCESS_MATCH"}, "values": [{"value": {"name": dev_id, "id": dev_id}}]}]}}}


async def test_media_command_reaches_named_device(rig):
    r = rig({})
    poll = asyncio.create_task(r.hub.poll("laptop", hold=2))
    await asyncio.sleep(0)
    reply = await r.ask(envelope("MediaToggleIntent", device("laptop")))
    assert said(reply) == "OK." and await poll == [{"action": "play_pause"}]


async def test_media_defaults_to_only_online_device_and_volume(rig):
    r = rig({})
    poll = asyncio.create_task(r.hub.poll("pc", hold=2))
    await asyncio.sleep(0)
    reply = await r.ask(envelope("VolumeSetIntent", {"level": {"name": "level", "value": "30"}}))
    assert said(reply) == "OK." and await poll == [{"action": "volume_set", "value": 30}]
    assert "between zero" in said(await r.ask(envelope("VolumeSetIntent", {"level": {"value": "250"}})))


async def test_media_when_nothing_connected(rig, monkeypatch):
    monkeypatch.setattr("voicebridge.hub.PICKUP_WAIT", 0.05)
    r = rig({})
    assert said(await r.ask(envelope("AMAZON.PauseIntent"))) == "No computer is connected right now."
    reply = await r.ask(envelope("MuteIntent", device("pc")))
    assert said(reply) == "The computer isn't connected."
    # the undelivered command must not fire when the PC comes back later
    assert await r.hub.poll("pc", hold=0.1) == []


async def test_unknown_device_and_fallback(rig):
    r = rig({})
    reply = await r.ask(envelope("MediaNextIntent", {"device": {"value": "toaster"}}))
    assert said(reply) == "I don't know a device called toaster."
    assert "didn't get that" in said(await r.ask(envelope("AMAZON.FallbackIntent")))
    assert "Nothing is waiting" in said(await r.ask(envelope("ContinueIntent")))


@pytest.mark.parametrize("raw, spoken", [
    ("<say>Paris.</say>", "Paris."),
    # what came back from the first live test: reasoning in front of the answer
    ("<thinking_mode>The user wants the capital of France. The answer is Paris.<say>The capital of France is Paris.</say>",
     "The capital of France is Paris."),
    ("<say>Let me see.</say> thinking aloud <say>Lima.</say>", "Lima."),
    ("<say>Cut off mid sen", "Cut off mid sen"),
    ("<thinking>hmm</thinking>Lima.", "Lima."),                  # tags forgotten: still drop marked reasoning
    ("<thinking>never closed, so no answer", ""),
    ("Lima.", "Lima."),
])
def test_only_the_answer_is_spoken(raw, spoken):
    assert speakable(spoken_part(raw)) == spoken


async def test_only_approved_devices(rig):
    r = rig({OPUS: "ok"}, device_ids=["cube"])
    for device, answer in (("cube", "ok"), ("phone", "Sorry, this device isn't approved."), (None, "Sorry, this device isn't approved.")):
        env = envelope("AskWhatIntent", q("is up"))
        if device:
            env["context"]["System"]["device"] = {"deviceId": device}
        assert said(await r.ask(env)) == answer
    assert len(r.claude.calls) == 1


async def test_refuses_unless_the_phone_is_home(rig):
    now = [1000.0]
    r = rig({OPUS: "ok"}, require_presence=True)
    r.skill.presence = Presence(600, clock=lambda: now[0])
    ask = lambda: r.ask(envelope("AskWhatIntent", q("is up")))  # noqa: E731
    refused = await ask()                                        # never seen: refuse
    assert said(refused) == "Sorry, I'm not available right now." and refused["response"]["shouldEndSession"] is True
    assert "not available" in said(await r.ask(envelope(kind="LaunchRequest")))
    assert await r.ask(envelope(kind="SessionEndedRequest")) == {"version": "1.0", "response": {}}
    assert r.claude.calls == []
    r.skill.presence.seen()
    now[0] += 600
    assert said(await ask()) == "ok"
    now[0] += 1                                                  # ten minutes since the last sighting
    assert "not available" in said(await ask()) and len(r.claude.calls) == 1
