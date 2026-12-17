import asyncio
import json
import re
from pathlib import Path

import httpx

from conftest import FakeClaude, envelope, q, settings
from voicebridge import intents
from voicebridge.brain import Brain
from voicebridge.main import build
from voicebridge.store import Store

TOKEN = {"Authorization": "Bearer " + "t" * 40}


def apps(tmp_path, **over):
    claude = FakeClaude({"claude-opus-5-5": "Hello there."})
    public, agent, skill = build(settings(**over), brain=Brain(claude), store=Store(tmp_path / "r.db"))
    client = lambda app: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")  # noqa: E731
    return client(public), client(agent), claude


async def test_public_listener_answers_on_any_path(tmp_path):
    public, _, _ = apps(tmp_path)
    for path in ("/", "/voice-bridge", "/voice-bridge/alexa"):
        r = await public.post(path, json=envelope("AskWhatIntent", q("is up")))
        assert r.status_code == 200 and r.json()["response"]["outputSpeech"]["text"] == "Hello there."


async def test_public_listener_exposes_nothing_else(tmp_path):
    public, _, _ = apps(tmp_path)
    for path in ("/", "/healthz", "/agent/poll?name=laptop", "/docs", "/openapi.json"):
        assert (await public.get(path, headers=TOKEN)).status_code in (404, 405)
    assert (await public.post("/", content=b"not json")).status_code == 400
    assert (await public.post("/", json={"hello": "world"})).status_code == 400
    assert (await public.post("/", content=b"x" * 70000)).status_code == 400
    other = envelope("AskWhatIntent", q("x"), app="amzn1.ask.skill.other")
    assert (await public.post("/", json=other)).status_code == 400


async def test_unsigned_request_rejected_when_verification_on(tmp_path):
    public, _, claude = apps(tmp_path, verify_alexa=True)
    r = await public.post("/", json=envelope("AskWhatIntent", q("is up")))
    assert r.status_code == 400 and claude.calls == []
    forged = {"SignatureCertChainUrl": "https://s3.amazonaws.com/echo.api/x.pem", "Signature-256": "!!"}
    assert (await public.post("/", json=envelope("AskWhatIntent", q("x")), headers=forged)).status_code == 400


async def test_agent_listener_auth_and_delivery(tmp_path):
    public, agent, _ = apps(tmp_path)
    assert (await agent.get("/agent/poll?name=laptop")).status_code == 401
    assert (await agent.get("/agent/poll?name=laptop", headers={"Authorization": "Bearer wrong"})).status_code == 401
    assert (await agent.get("/agent/poll?name=toaster", headers=TOKEN)).status_code == 400
    assert (await agent.post("/", json=envelope("AskWhatIntent", q("x")))).status_code in (404, 405)

    poll = asyncio.create_task(agent.get("/agent/poll?name=Laptop", headers=TOKEN))
    await asyncio.sleep(0.2)
    assert (await agent.get("/healthz")).json()["devices_online"] == ["laptop"]
    r = await public.post("/", json=envelope("VolumeUpIntent"))
    assert r.json()["response"]["outputSpeech"]["text"] == "OK."
    assert (await poll).json() == {"commands": [{"action": "volume_up"}]}


def test_interaction_model_is_valid_and_current():
    model = intents.interaction_model()
    committed = json.loads((Path(__file__).parent.parent / "skill" / "en-GB.json").read_text())
    assert committed == model, "run: python skill/build_model.py"

    lm = model["interactionModel"]["languageModel"]
    assert re.fullmatch(r"[a-z]+( [a-z]+)+", lm["invocationName"])
    names = [i["name"] for i in lm["intents"]]
    assert len(names) == len(set(names)) and len(names) <= 250
    seen = {}
    for intent in lm["intents"]:
        assert re.fullmatch(r"(AMAZON\.)?[A-Za-z_]+", intent["name"])
        slots = {s["name"]: s["type"] for s in intent.get("slots", [])}
        for sample in intent["samples"]:
            assert re.fullmatch(r"[a-z .'{}]+", sample), sample
            assert sample not in seen, f"{sample!r} is in both {seen.get(sample)} and {intent['name']}"
            seen[sample] = intent["name"]
            used = re.findall(r"\{(\w+)\}", sample)
            assert set(used) <= set(slots), sample
            if "AMAZON.SearchQuery" in slots.values():
                # phrase slots: need a carrier phrase, must come last, and cannot share an utterance
                assert used == ["query"] and sample.endswith(" {query}") and len(sample) > len(" {query}")
    # every handler table entry exists in the model, and vice versa
    custom = {n for n in names if not n.startswith("AMAZON.")}
    assert custom == (set(intents.ASK) | set(intents.FORCED) | set(intents.MEDIA) | set(intents.ALL_DEVICES)
                      | set(intents.COMMANDS) | set(intents.FACTS) | {"VolumeSetIntent", "ContinueIntent", "ResetIntent"})
    assert len(intents.ASK) == len(intents.ASK_CARRIERS)       # no two carriers collapsed into one intent name


async def test_british_voice_is_applied_and_escaped(tmp_path):
    claude = FakeClaude({"claude-opus-5-5": "Marks & Spencer is < a mile away."})
    public, _, _ = build(settings(voice="Amy"), brain=Brain(claude), store=Store(tmp_path / "v.db"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=public), base_url="http://test") as c:
        r = await c.post("/", json=envelope("AskWhereIntent", q("is the nearest m and s")))
    assert r.json()["response"]["outputSpeech"] == {
        "type": "SSML", "ssml": "<speak><voice name='Amy'>Marks &amp; Spencer is &lt; a mile away.</voice></speak>"}


async def test_presence_heartbeat_needs_its_own_token(tmp_path):
    public, agent, _ = apps(tmp_path, require_presence=True, presence_token="p" * 40)
    ask = lambda: public.post("/", json=envelope("AskWhatIntent", q("is up")))  # noqa: E731
    good = {"Authorization": "Bearer " + "p" * 40}
    for headers in ({}, TOKEN):                                  # the PC agents' token does not work here
        assert (await agent.post("/presence", headers=headers)).status_code == 401
    assert (await agent.get("/agent/poll?name=laptop", headers=good)).status_code == 401
    assert (await public.post("/presence", headers=good)).status_code == 400      # not on the internet side
    assert "not available" in (await ask()).json()["response"]["outputSpeech"]["text"]
    assert (await agent.post("/presence", headers=good)).status_code == 204
    assert (await ask()).json()["response"]["outputSpeech"]["text"] == "Hello there."


async def test_presence_is_closed_without_a_token(tmp_path):
    _, agent, _ = apps(tmp_path)
    assert (await agent.post("/presence", headers={"Authorization": "Bearer "})).status_code == 401
