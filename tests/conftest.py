import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voicebridge.alexa import Skill  # noqa: E402
from voicebridge.brain import Brain  # noqa: E402
from voicebridge.config import Settings  # noqa: E402
from voicebridge.hub import Hub  # noqa: E402
from voicebridge.store import Store  # noqa: E402

SKILL_ID = "amzn1.ask.skill.test"


class FakeClaude:
    """Stands in for AsyncAnthropic. `script` maps model -> reply text, (delay, text) or an Exception."""

    def __init__(self, script):
        self.script, self.calls = script, []
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.script[kwargs["model"]]
        if callable(reply):
            reply = reply(kwargs)
        if isinstance(reply, Exception):
            raise reply
        delay, text = reply if isinstance(reply, tuple) else (0, reply)
        await asyncio.sleep(delay)
        return SimpleNamespace(content=[SimpleNamespace(type="thinking", thinking="hidden"),
                                        SimpleNamespace(type="text", text=text)],
                               stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=10, output_tokens=5, server_tool_use=None))


class FakeHttp:
    def __init__(self):
        self.posts = []

    async def post(self, url, **kwargs):
        self.posts.append((url, kwargs))


def settings(**over) -> Settings:
    base = dict(anthropic_api_key="k", skill_id=SKILL_ID, verify_alexa=False, agent_token="t" * 40,
                answer_deadline=0.4)
    return Settings(**{**base, **over})


def envelope(intent=None, slots=None, kind="IntentRequest", attrs=None, app=SKILL_ID, user="user-1", new=True):
    req = {"type": kind, "requestId": "req-1", "timestamp": "2026-12-01T23:00:00Z"}
    if intent:
        req["intent"] = {"name": intent, "slots": slots or {}}
    return {"version": "1.0",
            "session": {"new": new, "attributes": attrs or {}, "application": {"applicationId": app},
                        "user": {"userId": user}},
            "context": {"System": {"application": {"applicationId": app}, "user": {"userId": user},
                                   "apiEndpoint": "https://api.eu.amazonalexa.com", "apiAccessToken": "tok"}},
            "request": req}


def q(text):
    return {"query": {"name": "query", "value": text}}


def asked(call) -> str:
    """The question text of a Claude call, without the date note in front of it."""
    return call["messages"][-1]["content"][-1]["text"]


def said(reply) -> str:
    return reply["response"].get("outputSpeech", {}).get("text", "")


@pytest.fixture
def rig(tmp_path):
    def make(script, **over):
        claude, http, hub = FakeClaude(script), FakeHttp(), Hub()
        store = Store(tmp_path / "questions.db")
        skill = Skill(settings(**over), Brain(claude), hub, store, http)
        return SimpleNamespace(skill=skill, claude=claude, http=http, hub=hub, store=store,
                               ask=lambda env: skill.handle(env, time.monotonic()))
    return make
