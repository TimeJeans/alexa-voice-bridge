"""Commands answered here rather than by Claude: phone messages, the alerts briefing and lasting facts.

The skill calls reply() only after its account, device and phone-at-home checks have passed.
"""
import logging
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import intents
from .feeds import NO_NTFY, Feeds, plain

log = logging.getLogger("voicebridge.extras")

FETCH_LIMIT = 4.0        # seconds for each source
MAX_FACTS = 50
MAX_FACT_LENGTH = 300
READ_FACTS = 8           # how many are read out, newest first
READ_LENGTH = 700        # characters of facts read out

_FILLER = set("a an the my your our is are was were in on at of to for and or that this it i me you about".split())


def _keywords(text: str) -> set[str]:
    found = {re.sub(r"'s?$", "", w) for w in re.findall(r"[^\W_][\w']*", text.lower())}
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in found} - _FILLER


class Extras:
    def __init__(self, settings, store, http):
        self.s, self.store = settings, store
        self.feeds = Feeds(settings, http)
        self._commands = {"SendToPhoneIntent": self._send_last, "FindPhoneIntent": self._find_phone,
                          "BriefingIntent": self._briefing, "RecallFactsIntent": self._recall}

    def help(self) -> str:
        """Names only the commands whose feature is set up."""
        s = self.s
        can = (["good morning"] if s.ntfy_alerts_topic else []) + (
            ["find my phone", "send that to my phone"] if s.ntfy_token else [])
        return f"You can also say {', '.join(can)}{', or ' if can else ''}remember that, followed by something to keep."

    async def reply(self, name: str, req: dict, uid: str, received: float) -> str | None:
        """What to say, or None when this is not one of ours."""
        slots = (req.get("intent") or {}).get("slots") or {}
        query = ((slots.get("query") or {}).get("value") or "").strip()
        if name in intents.ASK:      # Alexa may hear one of our phrases as a question
            name = intents.EXACT.get(intents.spoken(f"{intents.ASK[name][1]} {query}"))
            if name:
                log.info("treated as %s", name)
        # half a second is left for putting the reply together
        limit = min(FETCH_LIMIT, max(0.2, self.s.answer_deadline - (time.monotonic() - received) - 0.5))
        if name in self._commands:
            return await self._commands[name](uid, limit)
        if name == "RememberIntent":
            return self._remember(uid, query)
        if name == "ForgetFactIntent":
            return self._forget(uid, query)
        return None

    # ---- phone -------------------------------------------------------------------------
    async def _send_last(self, uid: str, limit: float) -> str:
        if not self.s.ntfy_token:
            return NO_NTFY
        last = self.store.recall(uid, self.s.memory_hours, self.s.memory_turns)[-2:]
        if not last:
            return "There's nothing recent to send."
        question, answer = (m["content"] for m in last)
        if len(question) > 120:
            question, answer = "Voice Bridge", f"{question}\n\n{answer}"
        sent = await self.feeds.push(question, answer, limit)
        return "Sent to your phone." if sent else "Sorry, I couldn't send that to your phone."

    async def _find_phone(self, uid: str, limit: float) -> str:
        if not self.s.ntfy_token:
            return NO_NTFY
        sent = await self.feeds.push("Find my phone", "You asked me to find this phone.", limit,
                                     priority=5, tags=("rotating_light",))
        return ("I've sent an urgent message to your phone. Whether it makes a sound depends on its settings."
                if sent else "Sorry, I couldn't send a message to your phone.")

    # ---- briefing -------------------------------------------------------------------------
    async def _briefing(self, uid: str, limit: float) -> str:
        hour = datetime.fromtimestamp(self.feeds.clock(), ZoneInfo(self.s.timezone)).hour
        greeting = "Good morning." if hour < 12 else "Good afternoon." if hour < 18 else "Good evening."
        return f"{greeting} {await self.feeds.alerts(limit) or 'Alerts are not set up yet.'}"

    # ---- lasting facts (their text is never logged) --------------------------------------
    def _remember(self, uid: str, query: str) -> str:
        fact = plain(re.sub(r"^that ", "", query, flags=re.I), limit=MAX_FACT_LENGTH + 1000)
        if not fact:
            return "I didn't catch what to remember. Try again."
        if len(fact) > MAX_FACT_LENGTH:
            return "That's too long for me to remember. Try a shorter version."
        known = [text.lower() for _, text in self.store.facts(uid)]
        if fact.lower() in known:
            return "I already have that one."
        if len(known) >= MAX_FACTS:
            return f"I'm full. I can keep {MAX_FACTS} facts, so ask me to forget one first."
        self.store.add_fact(uid, fact)
        return f"I'll remember this: {fact}."

    async def _recall(self, uid: str, limit: float) -> str:
        facts = [text for _, text in self.store.facts(uid)][::-1]
        if not facts:
            return "You haven't asked me to remember anything."
        read = facts[:1]
        for fact in facts[1:READ_FACTS]:
            if sum(map(len, read)) + len(fact) > READ_LENGTH:
                break
            read.append(fact)
        left = len(facts) - len(read)
        intro = "You asked me to remember this" if len(facts) == 1 else f"You asked me to remember {len(facts)} things"
        return f"{intro}: {'. '.join(read)}." + (f" And {left} more." if left else "")

    def _forget(self, uid: str, query: str) -> str:
        wanted = _keywords(query)
        scored = [(len(wanted & _keywords(fact)), fact_id, fact) for fact_id, fact in self.store.facts(uid)]
        best = max((score for score, _, _ in scored), default=0)
        if best == 0 or best * 2 < len(wanted):      # deleting is final, so half the words must match
            return "I don't have a fact like that, so I haven't removed anything."
        matches = [(fact_id, fact) for score, fact_id, fact in scored if score == best]
        if len(matches) > 1:
            return f"{len(matches)} facts match that equally, so I haven't removed any. Try being more specific."
        self.store.drop_fact(uid, matches[0][0])
        return f"I've forgotten this: {matches[0][1]}."
