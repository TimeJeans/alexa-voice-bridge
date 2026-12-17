# Voice Bridge

Ask Claude questions out loud from a Fire TV, Echo or any other Alexa device, and hear the answer. It is a
private Alexa skill that you host yourself, with your own server and your own Claude API key.

What sets it apart from other Alexa-to-AI bridges:

- **Locked to you.** Beyond Amazon's signature check, it can be limited to your Amazon account, to chosen
  devices, and to times when your phone is on your home Wi-Fi.
- **No open ports.** Alexa reaches your server through Tailscale Funnel, so nothing is forwarded on your
  router. PC agents and the phone check never leave your private tailnet.
- **A setup page that writes the commands for you.** Fill in your details and copy what it builds.
  [Try it in your browser](https://timejeans.github.io/alexa-voice-bridge/setup/).
- **Pick the model by voice.** "Use haiku", "on high effort", "search for".
- **Optional extras.** Pause, skip, set the volume on, lock or sleep your Windows PCs, and send answers
  to your phone.

![The setup page](docs/setup-page.png)

```
Alexa device -> Alexa cloud -> Tailscale Funnel :443 /voice-bridge -> your server 127.0.0.1:8093 -> Claude API
PC agents and the phone check (optional) -> tailnet only :8449 -> your server 127.0.0.1:8094
```

## Set it up

Open the [setup page](https://timejeans.github.io/alexa-voice-bridge/setup/), or download the repository and
double-click **`setup/index.html`** to use it offline. You fill in your details and switch features on or
off, and it builds the exact commands to paste on each machine, plus a short guide to creating the Alexa
skill. Either way the page is blocked from using the network, so nothing you type leaves it.

What you need:

- A Linux server that is always on, with systemd, git and Python 3.11 or newer with `venv`.
- [Tailscale](https://tailscale.com) on that server, with Funnel allowed for your tailnet. Funnel needs
  MagicDNS and HTTPS certificates switched on in the Tailscale admin console.
- An Amazon account with an Alexa device, and the free Alexa developer console.
- A Claude API key from [platform.claude.com](https://platform.claude.com) (Settings > API keys). Questions
  are billed to that account.

The steps the page walks you through:

1. Create the skill in the Alexa developer console and paste in the interaction model.
2. Clone this repository to `/opt/voice-bridge` and run `deploy/setup.sh`.
3. Save your settings with `deploy/configure.sh` and give it the API key.
4. Start it with `deploy/deploy.sh` and publish it with `deploy/tailscale-publish.sh`.
5. Ask a question, then lock the skill to your account and devices.

Every setting is described in [`deploy/voice-bridge.env.example`](deploy/voice-bridge.env.example). The real
file is `/etc/voice-bridge.env` on the server and is never part of the repository.

## What you say

The invocation name is yours to choose on the setup page. These examples use "voice bridge".

| You say | What happens |
|---|---|
| "Alexa, ask voice bridge what the capital of Peru is" | Opus on medium effort |
| "... to use haiku and tell me a joke" | Haiku, medium effort |
| "... to use opus on high effort and compare ..." | Opus, high effort |
| "... why do cats purr using sonnet on low effort" | Sonnet, low effort |
| "... to think hard about ..." | high effort |
| "... to do a deep dive on ..." | extra high effort |
| "... to search for ..." | always searches the web first |
| "Alexa, open voice bridge" | stays open for follow-up questions |
| "new chat", "start again" | forgets the conversation so far |
| "continue" | fetches an answer that missed Alexa's 8 second limit |
| "remember that ...", "what do you remember", "forget the fact about ..." | facts kept for good and given to Claude with each question |

Models: opus, sonnet, haiku, fable. Efforts: low, medium, high, extra high, max. The default and the model IDs
are in `voicebridge/models.json`.

A question must start with a carrier word (what, who, how, why, is, can, tell me, explain, use, ...). That is
an Alexa rule for free-text questions. The full list is `ASK_CARRIERS` in `voicebridge/intents.py`.

## Optional extras

All of these are off until you fill them in on the setup page.

| Extra | You say | Needs |
|---|---|---|
| PC control | "pause the computer", "next on the laptop", "set volume to thirty", "lock the computer", "put the laptop to sleep", "pause everything" | Windows, Tailscale on each PC, the agent in `agent/` |
| Phone messages | "send that to my phone", "find my phone" | Your own [ntfy](https://ntfy.sh) server on the same machine |
| Overnight alerts | "good morning" | Phone messages, plus an ntfy topic that your own alerts go to |

Notes on PC control: the agent only makes outbound requests and only knows a fixed list of actions (media
keys, volume, lock, sleep). It cannot run commands. "Sleep" always needs a device name, so it is never sent to
the wrong PC. `VoiceBridgeAgent.ps1 -SelfTest` shows which apps Windows reports as playing and presses
nothing. A player that does not report itself to Windows only gets the media key, so it may need to be the
window in front.

## Who can use it

Three locks, each optional beyond the first:

- **Skill ID.** Every request is checked for Amazon's signature and must carry your Skill ID. Always on.
- **Account and device.** `ALEXA_USER_IDS` and `ALEXA_DEVICE_IDS` limit it to your Amazon account and to
  chosen devices. Both IDs change if the skill is disabled and enabled again.
- **Phone at home.** With `REQUIRE_PRESENCE=1` the skill answers only while your phone is on your home
  Wi-Fi. A machine at home runs `home/phone-home.sh` every minute and tells the server when it sees the
  phone. With no report for `PRESENCE_MINUTES`, the skill says "I'm not available right now" and does not
  say why. Reserve the phone's IP address in your router (a DHCP reservation) and use the Wi-Fi (MAC)
  address the phone shows for that network. The setup page builds the install commands.

## Memory

Your questions and the spoken answers are kept in `/var/lib/voice-bridge/questions.db` on your server and
sent with each new question. An exchange is deleted after 6 hours, or once 100 newer ones exist
(`MEMORY_HOURS`, `MEMORY_TURNS`; 0 switches it off). Everyone using your Alexa account shares it.
`LOG_QUESTION_TEXT=0` keeps question text out of the question log.

## Timing

Alexa drops a skill that has not replied in about 8 seconds. After 2.5 seconds Voice Bridge says "Let me
think about that". At 6.5 seconds it says "Still thinking. Say continue", and keeps the answer for 15 minutes.

## Looking after it

Server, bash:

```bash
curl -s http://127.0.0.1:8094/healthz; echo                    # healthy? PCs online? phone home?
sudo journalctl -u voice-bridge -f                              # watch requests live
sudo bash /opt/voice-bridge/deploy/configure.sh --show          # which settings are filled in (secrets hidden)
cd /opt/voice-bridge && sudo .venv/bin/python -m voicebridge.store   # what was asked, which model, how long
sudo bash /opt/voice-bridge/deploy/deploy.sh                    # update to the latest version and restart
```

To update a PC agent, update the server first, then pull on the PC and run the installer with `-Update`.

| What happens | Look at |
|---|---|
| Alexa does not open the skill at all | Nothing in the log means it never reached the server. Check the endpoint address in the Alexa console, and that the skill shows under Skills & Games > Your Skills > Dev in the Alexa app |
| "I'm not available right now" at home | Is the phone's Wi-Fi on? Does it still have its reserved address? Is the check still scheduled? `phone_home` in healthz |
| The phone check never sees the phone | The phone's Wi-Fi address changes if it forgets the network. Update the reservation and `PHONE_MAC` |
| "This device isn't approved" or "This skill is private" | The ID changed. Find the new one in the log and update `ALEXA_DEVICE_IDS` or `ALEXA_USER_IDS` |
| "I hit a problem getting an answer" | The log. Often the API key is wrong or the account has run out of credit |
| "The computer isn't connected" | Is the PC on and signed in, with Tailscale running? Look at `%LOCALAPPDATA%\VoiceBridge\agent.log` |

## Security notes

- Every Alexa request is verified (certificate URL, chain, signature, 150 second timestamp window) and must
  carry your Skill ID. Anything else gets a bare 400 before any Claude call is made.
- The public listener has one route and no docs pages. The agent hub is a different port that Funnel never
  points at, so nothing on the internet-facing side can reach it.
- Secrets live only in `/etc/voice-bridge.env` (root and the service user can read it). The scripts never
  print them, and `configure.sh --ask` takes a value without showing it.
- PC agents authenticate with a 64-character token, stored on each PC so that only that Windows user can
  decrypt it (DPAPI). The home machine has its own token, which can report the phone and nothing else.
- The service runs as its own system user with a hardened systemd unit and writes only to
  `/var/lib/voice-bridge`.
- None of this depends on the code being private. The locks are your Skill ID, your IDs and your tokens.

## Costs

You pay Anthropic for the tokens each question uses, and per web search when a question needs one (at most 3
searches per question). Opus on medium effort is the default; "use haiku" or a different default in
`voicebridge/models.json` is cheaper. Set a spend limit in the Claude Console if you want a ceiling.

## Changing things

- **Phrases and commands** are in `voicebridge/intents.py`. After editing, run `python skill/build_model.py`
  and `python setup/build.py`, paste the new `skill/en-GB.json` into the Alexa console and build the skill
  again.
- **Tests:** `pip install -r requirements-dev.txt`, then `pytest`.
- **Another way in:** any HTTPS reverse proxy with a certificate Alexa trusts can stand in for Tailscale
  Funnel. Point it at `127.0.0.1:8093` and keep port 8094 private. This is untested.

## Tested and not tested

Tested: the automated suite (Claude, Alexa signatures and every outside service are stood in for), and a
scripted run-through of the commands the setup page generates. The core runs on one live setup:
an Ubuntu server on Python 3.14, a Fire TV Cube, a Synology NAS running the phone check and two Windows PCs.

Not tested: any Alexa language other than English (UK), a reverse proxy other than Tailscale Funnel, and
home machines other than a Synology NAS for the phone check. The setup page, `deploy/configure.sh` and the
switches that turn each extra off are newer than the rest and have only been through the automated tests and
the scripted run-through.

## Layout

```
setup/         index.html (the setup page) and build.py (refreshes the copies it carries)
index.html     sends visitors of the hosted copy on to the setup page
voicebridge/   config, verify (Alexa signatures), alexa (handler), brain (Claude calls, spoken overrides),
               extras and feeds (phone messages, alerts, facts), hub (agents), store, main
skill/         en-GB.json (generated) and build_model.py
agent/         VoiceBridgeAgent.ps1, Install-VoiceBridgeAgent.ps1
home/          phone-home.sh, the phone-at-home check
deploy/        systemd unit, env example, setup.sh, configure.sh, setup-ntfy.sh, deploy.sh, tailscale-publish.sh
tests/         pytest suite
```

## Licence

MIT. See [LICENSE](LICENSE). Voice Bridge is not affiliated with Amazon or Anthropic.
