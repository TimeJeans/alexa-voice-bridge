"""Two listeners in one process.

public app  127.0.0.1:PUBLIC_PORT  Alexa only. Published to the internet through Tailscale Funnel.
agent app   127.0.0.1:AGENT_PORT   PC agents + /healthz. Published tailnet-only through tailscale serve.

Keeping them on separate ports means nothing on the internet-facing side can reach the agent hub,
whatever path the Funnel proxy forwards.
"""
import asyncio
import hmac
import json
import logging
import time

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from . import intents
from .alexa import NotForUs, Skill, speak, with_voice
from .brain import Brain
from .config import Settings
from .hub import Hub
from .presence import Presence
from .store import Store
from .verify import NotAlexa, Verifier

log = logging.getLogger("voicebridge")
MAX_BODY = 64 * 1024


def build(settings: Settings, brain=None, verifier=None, store=None, http=None):
    if brain is None:
        from anthropic import AsyncAnthropic
        brain = Brain(AsyncAnthropic(api_key=settings.anthropic_api_key, max_retries=1), tz=settings.timezone,
                      city=settings.home_city, country=settings.home_country)
    if store is None:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        store = Store(settings.data_dir / "questions.db", settings.log_question_text)
    if verifier is None and settings.verify_alexa:
        verifier = Verifier()
    hub = Hub()
    presence = Presence(settings.presence_minutes * 60)
    skill = Skill(settings, brain, hub, store, http or httpx.AsyncClient(), presence)

    public = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @public.post("/{path:path}")
    async def alexa(request: Request):
        received = time.monotonic()
        body = await request.body()
        if len(body) > MAX_BODY:
            return Response(status_code=400)
        try:
            env = await verifier.verify(request.headers, body) if settings.verify_alexa else json.loads(body)
            if not isinstance(env.get("request"), dict):
                raise NotAlexa("no request object")
        except (NotAlexa, ValueError, AttributeError) as e:
            log.warning("rejected request: %s", e)
            return Response(status_code=400)
        try:
            return JSONResponse(with_voice(await skill.handle(env, received), settings.voice))
        except NotForUs as e:
            log.warning("rejected request: %s", e)
            return Response(status_code=400)
        except Exception:
            log.exception("handler failed")
            return JSONResponse(speak("Sorry, something went wrong on my side.", {}, end=True))

    agent = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    expected = f"Bearer {settings.agent_token}".encode()

    @agent.get("/agent/poll")
    async def poll(request: Request, name: str = "", v: int = 1):
        if not hmac.compare_digest(request.headers.get("authorization", "").encode(), expected):
            return Response(status_code=401)
        name = name.strip().lower()
        if name not in intents.DEVICES:
            return JSONResponse({"error": f"unknown device, expected one of {sorted(intents.DEVICES)}"}, 400)
        task = asyncio.create_task(hub.poll(name, version=v))
        while not task.done():      # stop holding the poll if the agent has gone away
            if await request.is_disconnected():
                task.cancel()
                return Response(status_code=204)
            await asyncio.wait({task}, timeout=1.0)
        return {"commands": task.result()}

    @agent.post("/presence")
    async def phone_seen(request: Request):
        wanted = f"Bearer {settings.presence_token}".encode()
        if not settings.presence_token or not hmac.compare_digest(
                request.headers.get("authorization", "").encode(), wanted):
            return Response(status_code=401)
        presence.seen()
        return Response(status_code=204)

    @agent.get("/healthz")
    async def healthz():
        return {"status": "ok", "devices_online": hub.online(), "answers_pending": len(skill.pending),
                "presence_required": settings.require_presence, "phone_home": presence.home(),
                "agent_versions": hub.versions()}

    return public, agent, skill


async def serve(settings: Settings) -> None:
    public, agent, _ = build(settings)
    servers = [uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                             access_log=False))
               for app, port in ((public, settings.public_port), (agent, settings.agent_port))]
    log.info("alexa endpoint on 127.0.0.1:%s, agent hub on 127.0.0.1:%s", settings.public_port, settings.agent_port)
    await asyncio.gather(*(s.serve() for s in servers))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(serve(Settings.from_env()))


if __name__ == "__main__":
    main()
