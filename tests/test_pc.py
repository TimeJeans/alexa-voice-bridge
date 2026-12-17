"""PC control: separate play and pause, every PC at once, lock, sleep, and agents of different ages."""
import asyncio
import time

import pytest

from conftest import envelope, q, said
from test_http_and_model import TOKEN, apps
from test_skill import OPUS, device
from voicebridge import intents
from voicebridge.presence import Presence


async def online(hub, name, version=2, hold=2):
    poll = asyncio.create_task(hub.poll(name, hold=hold, version=version))
    await asyncio.sleep(0)
    return poll


def seen(hub, name, version=2):
    """Polled a moment ago, so still listed as online, but nobody is there to collect anything."""
    hub._device(name).last_seen = time.monotonic()
    hub._device(name).version = version


@pytest.mark.parametrize("intent, new, old", [
    ("MediaPauseIntent", "pause", "play_pause"), ("AMAZON.PauseIntent", "pause", "play_pause"),
    ("MediaPlayIntent", "play", "play_pause"), ("AMAZON.ResumeIntent", "play", "play_pause"),
    ("MediaToggleIntent", "play_pause", "play_pause"), ("AMAZON.NextIntent", "next", "next"),
])
async def test_play_and_pause_differ_and_old_agents_still_get_the_toggle(rig, intent, new, old):
    r = rig({})
    for version, action in ((2, new), (1, old)):
        poll = await online(r.hub, "pc", version)
        assert said(await r.ask(envelope(intent))) == "OK." and await poll == [{"action": action}]


async def test_resume_fetches_a_waiting_answer_first(rig):
    r = rig({OPUS: (0.6, "The answer.")})
    poll = await online(r.hub, "pc")
    assert said(await r.ask(envelope("AskWhatIntent", q("is up")))).startswith("Still thinking")
    await asyncio.sleep(0.3)
    assert said(await r.ask(envelope("AMAZON.ResumeIntent"))) == "The answer." and not poll.done()
    assert said(await r.ask(envelope("AMAZON.ResumeIntent"))) == "OK." and await poll == [{"action": "play"}]


@pytest.mark.parametrize("intent, action", [("LockIntent", "lock"), ("SleepIntent", "sleep")])
async def test_lock_and_sleep_need_a_current_agent(rig, intent, action):
    r = rig({})
    poll = await online(r.hub, "laptop")
    assert said(await r.ask(envelope(intent, device("laptop")))) == "OK." and await poll == [{"action": action}]
    poll = await online(r.hub, "laptop", version=1)
    assert said(await r.ask(envelope(intent, device("laptop")))) == "The laptop's agent needs updating first."
    assert said(await r.ask(envelope("MuteIntent", device("laptop")))) == "OK."      # that poll is still usable
    assert await poll == [{"action": "mute"}]


async def test_sleep_never_guesses_the_device(rig):
    r = rig({}, default_device="pc")
    poll = await online(r.hub, "pc", hold=0.2)                  # the default and the only one online
    for slots in ({}, {"device": {"name": "device"}}):
        reply = await r.ask(envelope("SleepIntent", slots))
        assert said(reply) == "Which one? Say, for example, put the laptop to sleep."
        assert reply["response"]["shouldEndSession"] is False
    assert "don't know" in said(await r.ask(envelope("SleepIntent", {"device": {"value": "telly"}})))
    assert await poll == []
    poll = await online(r.hub, "pc")
    assert said(await r.ask(envelope("LockIntent"))) == "OK." and await poll == [{"action": "lock"}]


@pytest.mark.parametrize("intent, action, done", [("PauseAllIntent", "pause", "Paused"),
                                                  ("LockAllIntent", "lock", "Locked")])
async def test_every_device_at_once(rig, monkeypatch, intent, action, done):
    monkeypatch.setattr(type(rig({}).hub).send, "__defaults__", (0.2,))
    ask = lambda r: r.ask(envelope(intent))  # noqa: E731
    r = rig({}, default_device="pc")
    assert said(await ask(r)) == "No computer is connected right now."

    one = await online(r.hub, "laptop")
    assert said(await ask(r)) == f"{done}." and await one == [{"action": action}]

    r = rig({})
    both = [await online(r.hub, n) for n in ("laptop", "pc")]
    assert said(await ask(r)) == f"{done}." and [await p for p in both] == [[{"action": action}]] * 2

    r = rig({})
    one = await online(r.hub, "laptop")
    seen(r.hub, "pc")
    assert said(await ask(r)) == f"{done} the laptop. The computer didn't answer."
    assert await one == [{"action": action}]

    r = rig({})
    seen(r.hub, "laptop")
    seen(r.hub, "pc")
    started = time.monotonic()
    assert said(await ask(r)) == "The laptop didn't answer. The computer didn't answer."
    assert time.monotonic() - started < 0.35                    # asked together, not one after the other


async def test_every_device_with_one_old_agent(rig):
    r = rig({})
    new, old = await online(r.hub, "pc"), await online(r.hub, "laptop", version=1, hold=0.3)
    assert said(await r.ask(envelope("LockAllIntent"))) == "Locked the computer. The laptop's agent needs updating first."
    assert await new == [{"action": "lock"}] and await old == []
    new, old = await online(r.hub, "pc"), await online(r.hub, "laptop", version=1)
    assert said(await r.ask(envelope("PauseAllIntent"))) == "Paused."
    assert await new == [{"action": "pause"}] and await old == [{"action": "play_pause"}]


NEW = ["MediaPauseIntent", "MediaPlayIntent", "PauseAllIntent", "LockIntent", "LockAllIntent", "SleepIntent"]


@pytest.mark.parametrize("intent", NEW)
async def test_refusals_cover_the_new_intents(rig, intent):
    for over, words in (({"device_ids": ["cube"]}, "isn't approved"), ({"require_presence": True}, "not available")):
        r = rig({}, **over)
        r.skill.presence = Presence(600)
        poll = await online(r.hub, "laptop", hold=0.05)
        slots = {} if intent.endswith("AllIntent") else device("laptop")
        assert words in said(await r.ask(envelope(intent, slots))) and await poll == []


async def test_agent_version_travels_from_the_poll_to_healthz(tmp_path):
    public, agent, _ = apps(tmp_path)
    polls = [asyncio.create_task(agent.get(f"/agent/poll?name={n}", headers=TOKEN)) for n in ("laptop", "pc&v=2")]
    await asyncio.sleep(0.2)
    health = (await agent.get("/healthz")).json()
    assert health.pop("agent_versions") == {"laptop": 1, "pc": 2}
    assert health == {"status": "ok", "devices_online": ["laptop", "pc"], "answers_pending": 0,
                      "presence_required": False, "phone_home": False}
    r = await public.post("/", json=envelope("PauseAllIntent"))
    assert r.json()["response"]["outputSpeech"]["text"] == "Paused."
    assert [(await p).json()["commands"][0]["action"] for p in polls] == ["play_pause", "pause"]


def test_phrases_land_on_one_intent_each():
    owner = {}
    for intent in intents.interaction_model()["interactionModel"]["languageModel"]["intents"]:
        for sample in intent["samples"]:
            assert sample not in owner, sample
            owner[sample] = intent["name"]
    for phrase, name in {
        "pause the {device}": "MediaPauseIntent", "play": "MediaPlayIntent", "play pause": "MediaToggleIntent",
        "pause everything": "PauseAllIntent", "pause both computers": "PauseAllIntent",
        "lock my {device}": "LockIntent", "lock everything": "LockAllIntent",
        "put the {device} to sleep": "SleepIntent", "sleep the {device}": "SleepIntent",
    }.items():
        assert owner[phrase] == name
