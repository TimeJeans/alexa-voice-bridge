"""Messages through ntfy: to the phone, and the alerts read out in the briefing.

Every reading method returns one spoken line and never raises. `limit` is the seconds it may take.
"""
import asyncio
import json
import logging
import re
import time
import unicodedata
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .brain import speakable

log = logging.getLogger("voicebridge.feeds")

MESSAGE_BYTES = 3900     # ntfy turns anything over 4096 bytes into an attachment
ALERT_HOURS = 12         # how long ntfy keeps messages unless cache-duration says otherwise
NO_NTFY = "Phone messages are not set up yet."


def plain(text, limit: int = 80) -> str:
    """Make text from elsewhere safe and short enough to say: no links, emoji or control characters."""
    text = re.sub(r"https?://\S+", " ", str(text))
    text = "".join(" " if unicodedata.category(c) in ("Cc", "Cf", "Cn", "Co", "Cs", "So", "Sk") else c
                   for c in text.replace("\ufe0f", ""))
    text = speakable(text)
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0]


def listed(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def count(n: int, thing: str) -> str:
    return f"{n or 'no'} {thing}{'' if n == 1 else 's'}"


def clip(text: str, size: int) -> str:
    raw = text.encode()
    return text if len(raw) <= size else raw[:size - 3].decode(errors="ignore") + "..."


class Feeds:
    def __init__(self, settings, http, clock=time.time):
        self.s, self.http, self.clock = settings, http, clock

    async def _try(self, what: str, work, limit: float):
        """The result, or None after logging the kind of failure (never the content)."""
        try:
            return await asyncio.wait_for(work, limit)
        except Exception as e:
            status = getattr(getattr(e, "response", None), "status_code", "")
            log.warning("%s failed: %s %s", what, type(e).__name__, status)
            return None

    # ---- ntfy --------------------------------------------------------------------------
    def _bearer(self) -> dict:
        return {"Authorization": f"Bearer {self.s.ntfy_token}"}

    async def push(self, title: str, message: str, limit: float, priority: int = 3, tags: tuple = ()) -> bool:
        async def send():
            r = await self.http.post(self.s.ntfy_url.rstrip("/") + "/", headers=self._bearer(), json={
                "topic": self.s.ntfy_topic, "title": title, "message": clip(message, MESSAGE_BYTES),
                "priority": priority, "tags": list(tags)})
            r.raise_for_status()
            return True
        return bool(await self._try("ntfy publish", send(), limit))

    async def alerts(self, limit: float) -> str:
        """"" when NTFY_ALERTS_TOPIC is blank, so the briefing leaves it out."""
        if not self.s.ntfy_alerts_topic:
            return ""
        if not self.s.ntfy_token:
            return "I can't check for alerts, because phone messages are not set up yet."
        return await self._try("ntfy alerts", self._alerts(), limit) or "I couldn't get the alerts."

    async def _alerts(self) -> str:
        now = datetime.fromtimestamp(self.clock(), ZoneInfo(self.s.timezone))
        since = (now - timedelta(days=1)).replace(hour=22, minute=0, second=0, microsecond=0)
        when = "overnight" if now.hour < 12 else "since ten last night"
        if now - since > timedelta(hours=ALERT_HOURS):      # older ones may be gone, so don't vouch for them
            since, when = now - timedelta(hours=ALERT_HOURS), f"in the last {ALERT_HOURS} hours"
        r = await self.http.get(f"{self.s.ntfy_url.rstrip('/')}/{self.s.ntfy_alerts_topic}/json",
                                params={"poll": 1, "since": int(since.timestamp())}, headers=self._bearer())
        r.raise_for_status()
        found = {}           # an updated message repeats its sequence_id: count it once
        for row in (json.loads(line) for line in r.text.splitlines() if line.strip()):
            if row.get("event") == "message":
                found[row.get("sequence_id") or row["id"]] = row
        if not found:
            return f"No alerts {when}."
        titles = []
        for row in reversed(found.values()):
            title = plain(row.get("title") or row.get("message") or "").rstrip(".")
            if title and title not in titles:
                titles.append(title)
        shown = titles[:3]
        joint = ": " if len(shown) == len(found) else ", including "
        return f"{count(len(found), 'alert')} {when}{joint + listed(shown) if shown else ''}."
