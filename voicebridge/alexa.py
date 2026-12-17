"""Turns Alexa requests into spoken replies: questions go to the Brain, media commands to the Hub."""
import asyncio
import logging
import time
from dataclasses import dataclass
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

from . import intents
from .brain import Choice, parse_choice
from .extras import Extras
from .hub import AgentTooOld

log = logging.getLogger("voicebridge.alexa")

MAX_WAITS = 6            # how many times we will say "still thinking" before giving up
PENDING_TTL = 900        # seconds a finished answer is kept for a later "continue"
HELP = ("Ask me a question starting with a word like what, how, why or tell me. "
        "Say new chat to make me forget our conversation. "
        "I use Opus on medium effort. To change that, start with something like use haiku and, or on high effort. "
        "For your computer, say pause, next, mute, set volume to thirty, lock the computer, or pause everything.")
INTERIM_AFTER = 2.5      # seconds of silence before "Let me think about that"


class NotForUs(Exception):
    """Signed by Alexa, but meant for a different skill."""


@dataclass
class Pending:
    question: str
    choice: Choice
    started: float
    task: asyncio.Task | None = None
    waits: int = 0


def speak(text: str, attrs: dict, end: bool, reprompt: str | None = None, card: tuple | None = None) -> dict:
    response: dict = {"shouldEndSession": end}
    if text:
        response["outputSpeech"] = {"type": "PlainText", "text": text}
    if not end:
        response["reprompt"] = {"outputSpeech": {"type": "PlainText", "text": reprompt or "Anything else?"}}
    if card:
        response["card"] = {"type": "Simple", "title": card[0][:120], "content": card[1][:7000]}
    return {"version": "1.0", "sessionAttributes": attrs, "response": response}


def with_voice(reply: dict, voice: str) -> dict:
    """Wrap plain speech in SSML for one of Amazon's British voices. "" keeps Alexa's own voice."""
    response = reply["response"]
    for holder in (response, response.get("reprompt") or {}):
        speech = holder.get("outputSpeech")
        if voice and speech and speech["type"] == "PlainText":
            holder["outputSpeech"] = {"type": "SSML", "ssml": f"<speak><voice name='{voice}'>"
                                                              f"{escape(speech['text'])}</voice></speak>"}
    return reply


def _slot(req: dict, name: str) -> dict:
    return ((req.get("intent") or {}).get("slots") or {}).get(name) or {}


class Skill:
    def __init__(self, settings, brain, hub, store, http=None, presence=None):
        self.presence = presence
        self.s, self.brain, self.hub, self.store, self.http = settings, brain, hub, store, http
        self.extras = Extras(settings, store, http)
        self.pending: dict[str, Pending] = {}
        self._seen: set[tuple[str, str]] = set()
        self._background: set[asyncio.Task] = set()

    # ---- entry point -------------------------------------------------------------------
    async def handle(self, env: dict, received: float) -> dict:
        system = (env.get("context") or {}).get("System") or {}
        session = env.get("session") or {}
        app_id = (system.get("application") or session.get("application") or {}).get("applicationId")
        if self.s.skill_id and app_id != self.s.skill_id:
            raise NotForUs(f"application id {app_id!r}")
        uid = (system.get("user") or session.get("user") or {}).get("userId") or "unknown"
        device = (system.get("device") or {}).get("deviceId") or "unknown"
        if (uid, device) not in self._seen:
            self._seen.add((uid, device))
            log.info("request from Alexa userId %s", uid)
            log.info("request from Alexa deviceId %s", device)
        attrs = dict(session.get("attributes") or {})
        if self.s.user_ids and uid not in self.s.user_ids:
            return speak("Sorry, this skill is private.", attrs, end=True)
        if self.s.device_ids and device not in self.s.device_ids:
            log.warning("refused: deviceId %s is not approved", device)
            return speak("Sorry, this device isn't approved.", attrs, end=True)
        self._expire()
        if self.s.require_presence and not (self.presence and self.presence.home()):
            log.warning("refused: phone not seen on home Wi-Fi recently")
            self._drop(uid)      # and do not say why: that would tell whoever is asking that nobody is home
            if env["request"].get("type") not in ("LaunchRequest", "IntentRequest"):
                return {"version": "1.0", "response": {}}
            return speak("Sorry, I'm not available right now.", attrs, end=True)

        req = env["request"]
        kind = req.get("type")
        if kind == "LaunchRequest":
            attrs["conv"] = True
            return speak("Ready.", attrs, end=False, reprompt="Ask me something, or say stop.")
        if kind == "SessionEndedRequest":     # carries the reason when Alexa rejects one of our replies
            log.info("session ended: %s %s", req.get("reason"), req.get("error") or "")
        if kind != "IntentRequest":
            return {"version": "1.0", "response": {}}     # SessionEndedRequest and friends: no speech allowed

        name = req["intent"]["name"]
        log.info("intent %s from device ...%s", name, device[-6:])
        end = not attrs.get("conv")
        waiting = uid in self.pending

        extra = await self.extras.reply(name, req, uid, received)
        if extra is not None:
            return speak(extra, attrs, end=end)
        if name in intents.ASK or name in intents.FORCED:
            query = (_slot(req, "query").get("value") or "").strip()
            if not query:
                return speak("I didn't catch the question. Try again.", attrs, end=False)
            if name in intents.ASK:
                question, choice = parse_choice(f"{intents.ASK[name][1]} {query}")
            else:
                question, named = parse_choice(query)       # "think hard about x using sonnet" works too
                extra = intents.FORCED[name][0]
                choice = Choice(named.model, named.effort or extra.get("effort"), extra.get("search", False))
            return await self._ask(env, uid, attrs, question, choice, received)
        if name == "ResetIntent":
            self._drop(uid)
            self.store.forget(uid)
            kept = " I've kept the things you asked me to remember." if self._facts(uid) else ""
            return speak("Done. We're starting afresh." + kept, attrs, end=end)
        if name == "ContinueIntent" or (waiting and name in ("AMAZON.YesIntent", "AMAZON.ResumeIntent")):
            if not waiting:
                return speak("Nothing is waiting. Ask me something.", attrs, end=False)
            return await self._deliver(uid, attrs, received)
        if name in intents.MEDIA or name in intents.BUILT_IN_MEDIA:
            action = intents.MEDIA[name][0] if name in intents.MEDIA else intents.BUILT_IN_MEDIA[name]
            return await self._media(req, attrs, end, action)
        if name in intents.ALL_DEVICES:
            return await self._everywhere(attrs, end, *intents.ALL_DEVICES[name][:2])
        if name == "VolumeSetIntent":
            try:
                level = int(_slot(req, "level").get("value"))
            except (TypeError, ValueError):
                level = -1
            if not 0 <= level <= 100:
                return speak("Give me a volume between zero and one hundred.", attrs, end=False)
            return await self._media(req, attrs, end, "volume_set", level)
        if name == "AMAZON.HelpIntent":
            return speak(f"{HELP} {self.extras.help()}", attrs, end=False)
        if name in ("AMAZON.StopIntent", "AMAZON.CancelIntent", "AMAZON.NoIntent", "AMAZON.NavigateHomeIntent"):
            self._drop(uid)
            return speak("", attrs, end=True)
        return speak("Sorry, I didn't get that. Start with a word like what, how or tell me.", attrs, end=False)

    # ---- questions ---------------------------------------------------------------------
    async def _ask(self, env, uid, attrs, question, choice, received) -> dict:
        self._drop(uid)      # a new question replaces one still in flight
        p = Pending(question, choice, time.monotonic())
        p.task = asyncio.create_task(self.brain.answer(question, self._history(uid), choice, self._facts(uid)))
        self.pending[uid] = p
        done, _ = await asyncio.wait({p.task}, timeout=min(INTERIM_AFTER, self.s.answer_deadline / 2))
        if not done:         # fill the silence; Alexa needs this to finish before the full reply is sent
            await self._progressive(env, "Let me think about that.")
        return await self._deliver(uid, attrs, received)

    async def _deliver(self, uid, attrs, received) -> dict:
        p = self.pending.get(uid)
        if p is None:        # replaced or stopped while we were waiting
            return speak("", attrs, end=True)
        budget = max(0.2, self.s.answer_deadline - (time.monotonic() - received))
        done, _ = await asyncio.wait({p.task}, timeout=budget)
        if self.pending.get(uid) is not p or p.task.cancelled():
            return speak("", attrs, end=True)
        if not done:
            p.waits += 1
            if p.waits > MAX_WAITS:
                self._drop(uid)
                return speak("Sorry, that is taking too long. Try asking again.", attrs, end=not attrs.get("conv"))
            text = ("Still thinking. Say continue when you want the answer." if p.waits == 1
                    else "Still working on it. Say continue again in a moment.")
            return speak(text, attrs, end=False, reprompt="Say continue to hear the answer.")
        del self.pending[uid]
        result = p.task.result()
        try:
            self.store.log(p.question, result, "direct" if p.waits == 0 else "continue")
        except Exception:
            log.exception("could not write question log")
        log.info("model=%s effort=%s total_ms=%s waits=%s searches=%s error=%s", result.model, result.effort,
                 result.total_ms, p.waits, result.searches, result.error)
        if not result.error:
            self._remember(uid, p.question, result.text)
        return speak(result.text, attrs, end=not attrs.get("conv"), card=(p.question, result.text))

    def _history(self, uid: str) -> list[dict]:
        """Kept on the server, so it survives the session closing. Losing it must never block an answer."""
        try:
            return self.store.recall(uid, self.s.memory_hours, self.s.memory_turns)
        except Exception:
            log.exception("could not read memory")
            return []

    def _facts(self, uid: str) -> list[str]:
        try:
            return [fact for _, fact in self.store.facts(uid)]
        except Exception:
            log.exception("could not read facts")
            return []

    def _remember(self, uid: str, question: str, answer: str) -> None:
        if self.s.memory_hours > 0 and self.s.memory_turns > 0:
            try:
                self.store.remember(uid, question, answer)
            except Exception:
                log.exception("could not save memory")

    async def _progressive(self, env: dict, speech: str) -> None:
        """Interim speech while Claude works. Best effort: failures are ignored."""
        system = env["context"]["System"]
        endpoint, token = system.get("apiEndpoint") or "", system.get("apiAccessToken")
        host = urlsplit(endpoint).hostname or ""
        if not (self.http and token and endpoint.startswith("https://") and host.endswith(".amazonalexa.com")):
            return
        try:
            await self.http.post(f"{endpoint}/v1/directives", timeout=1.5,
                                 headers={"Authorization": f"Bearer {token}"},
                                 json={"header": {"requestId": env["request"]["requestId"]},
                                       "directive": {"type": "VoicePlayer.Speak",
                                                     "speech": f"<speak>{speech}</speak>"}})
        except Exception as e:
            log.debug("progressive response failed: %s", e)

    # ---- media -------------------------------------------------------------------------
    def _pick_device(self, req: dict) -> tuple[str | None, str | None]:
        slot = _slot(req, "device")
        for authority in ((slot.get("resolutions") or {}).get("resolutionsPerAuthority") or []):
            if (authority.get("status") or {}).get("code") == "ER_SUCCESS_MATCH":
                return authority["values"][0]["value"]["id"], None
        if slot.get("value"):
            return None, f"I don't know a device called {slot['value']}."
        online = self.hub.online()
        if len(online) == 1:
            return online[0], None
        if self.s.default_device:
            return self.s.default_device, None
        if not online:
            return None, "No computer is connected right now."
        return None, "Which one? Say, for example, pause the laptop."

    async def _media(self, req, attrs, end, action, value=None) -> dict:
        if action == "sleep" and not _slot(req, "device").get("value"):
            # never guess: the main PC runs a media server and other jobs that sleep would stop
            return speak("Which one? Say, for example, put the laptop to sleep.", attrs, end=False)
        device, problem = self._pick_device(req)
        if problem:
            return speak(problem, attrs, end)
        payload = {"action": action} if value is None else {"action": action, "value": value}
        spoken = intents.DEVICES.get(device, [device])[0]
        try:
            sent = await self.hub.send(device, payload)
        except AgentTooOld:
            return speak(f"The {spoken}'s agent needs updating first.", attrs, end)
        return speak("OK." if sent else f"The {spoken} isn't connected.", attrs, end)

    async def _everywhere(self, attrs, end, action, done) -> dict:
        online = self.hub.online()
        if not online:
            return speak("No computer is connected right now.", attrs, end)
        results = await asyncio.gather(*(self.hub.send(d, {"action": action}) for d in online),
                                       return_exceptions=True)
        worked, problems = [], []
        for device, result in zip(online, results):
            spoken = f"the {intents.DEVICES.get(device, [device])[0]}"
            if result is True:
                worked.append(spoken)
            elif isinstance(result, AgentTooOld):
                problems.append(f"{spoken.capitalize()}'s agent needs updating first.")
            else:
                problems.append(f"{spoken.capitalize()} didn't answer.")
        if not problems:
            return speak(f"{done}.", attrs, end)
        return speak(" ".join(([f"{done} {' and '.join(worked)}."] if worked else []) + problems), attrs, end)

    # ---- housekeeping ------------------------------------------------------------------
    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _drop(self, uid: str) -> None:
        p = self.pending.pop(uid, None)
        if p and p.task and not p.task.done():
            p.task.cancel()

    def _expire(self) -> None:
        now = time.monotonic()
        for uid in [u for u, p in self.pending.items() if now - p.started > PENDING_TTL]:
            self._drop(uid)
