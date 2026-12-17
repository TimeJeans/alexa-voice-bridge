"""The voice interface, defined once.

The Alexa interaction model (skill/en-GB.json) is generated from this file by
skill/build_model.py, and the request handler dispatches on the same tables.
After editing, rebuild the JSON and paste it into the Alexa developer console.
"""
import re

INVOCATION = "voice bridge"

# Free-form questions. Alexa never passes the raw utterance, and a free-text slot must sit
# behind a carrier phrase, so each leading word gets its own intent and the question is
# rebuilt as "<prefix> <slot>". Value = the prefix to put back ("" = the slot is the question).
ASK_CARRIERS = {
    "what": "what", "what's": "what's", "who": "who", "who's": "who's",
    "where": "where", "where's": "where's", "when": "when", "when's": "when's",
    "why": "why", "how": "how", "how's": "how's", "which": "which",
    "is": "is", "are": "are", "was": "was", "were": "were",
    "can": "can", "could": "could", "do": "do", "does": "does", "did": "did",
    "should": "should", "would": "would", "will": "will",
    "tell me": "tell me", "explain": "explain", "define": "define", "describe": "describe",
    "give me": "give me", "compare": "compare", "summarise": "summarise",
    "translate": "translate", "calculate": "calculate", "convert": "convert",
    "name": "name", "list": "list", "recommend": "recommend", "suggest": "suggest",
    "help me": "help me",
    "about": "tell me about", "if": "tell me if", "whether": "tell me whether",
    "question": "", "i want to know": "", "answer this": "",
    # model and effort overrides; brain.parse_choice reads the rest
    "use": "use", "using": "using", "with": "with", "on": "on",
}

# Spoken shortcuts for more effort or a forced web search: intent -> (Choice fields, carriers).
FORCED = {
    "ThinkIntent": ({"effort": "high"}, ["think about", "think hard about", "think carefully about", "work through"]),
    "DeepIntent": ({"effort": "xhigh"}, ["deep dive on", "do a deep dive on", "think deeply about", "think very hard about"]),
    "SearchIntent": ({"search": True}, ["search for", "search the web for", "look up", "find out", "check online for"]),
}

# Agent names the skill understands: id -> spoken forms. An agent's Name must be one of the ids.
DEVICES = {
    "laptop": ["laptop", "notebook"],
    "pc": ["computer", "p. c.", "desktop", "main p. c.", "main computer", "workstation"],
}

# Media intents: action sent to the agent, phrases that work alone or with "on the {device}",
# and phrases that already contain the device slot.
MEDIA = {
    "MediaPauseIntent": ("pause",
                         ["pause playback", "pause the video", "pause the music"],
                         ["pause the {device}", "pause my {device}", "pause on the {device}", "pause on my {device}"]),
    "MediaPlayIntent": ("play",
                        ["play", "unpause", "resume playback", "play the video", "play the music"],
                        ["play the {device}", "resume the {device}", "resume on the {device}", "unpause the {device}"]),
    "MediaToggleIntent": ("play_pause", ["play pause", "toggle playback"], []),
    "MediaNextIntent": ("next",
                        ["skip", "skip this", "skip track", "next track", "next song"],
                        ["next on the {device}"]),
    "MediaPreviousIntent": ("previous",
                            ["previous track", "previous song", "last track", "go back a track"],
                            ["previous on the {device}"]),
    "VolumeUpIntent": ("volume_up",
                       ["volume up", "louder", "turn it up", "turn up the volume", "turn the volume up",
                        "increase the volume"],
                       ["turn up the {device}", "turn the {device} up"]),
    "VolumeDownIntent": ("volume_down",
                         ["volume down", "quieter", "turn it down", "turn down the volume",
                          "turn the volume down", "lower the volume", "decrease the volume"],
                         ["turn down the {device}", "turn the {device} down"]),
    "MuteIntent": ("mute",
                   ["mute", "unmute", "mute the sound", "toggle mute", "silence"],
                   ["mute the {device}", "unmute the {device}", "mute my {device}"]),
    "LockIntent": ("lock",
                   ["lock the screen", "lock my screen"],
                   ["lock the {device}", "lock my {device}"]),
    "SleepIntent": ("sleep",
                    ["go to sleep", "sleep mode"],      # no device named, so these only get "Which one?"
                    ["put the {device} to sleep", "put my {device} to sleep", "sleep the {device}",
                     "send the {device} to sleep", "send my {device} to sleep"]),
}
# Sent to every online PC at once: action, what to say when it worked, phrases.
ALL_DEVICES = {
    "PauseAllIntent": ("pause", "Paused",
                       ["pause everything", "pause all", "stop everything playing", "pause both computers",
                        "pause all computers", "pause all the computers", "pause all my computers"]),
    "LockAllIntent": ("lock", "Locked",
                      ["lock everything", "lock both computers", "lock all computers",
                       "lock all the computers", "lock all my computers"]),
}
VOLUME_SET = ["set volume to {level}", "set the volume to {level}", "volume {level}", "volume to {level}",
              "change the volume to {level}", "volume {level} percent", "set volume to {level} percent"]

CONTINUE = ["carry on", "go on", "go ahead", "ready", "i'm ready", "are you done", "is it ready", "finished yet"]

RESET = ["new chat", "start a new chat", "new conversation", "start again", "start over", "start afresh",
         "forget that", "forget everything", "forget our conversation", "clear your memory"]

# Commands answered by extras.py without asking Claude.
COMMANDS = {
    "SendToPhoneIntent": ["send that to my phone", "send it to my phone", "send this to my phone",
                          "send the last answer to my phone", "send the answer to my phone", "text that to me",
                          "text it to me", "text me that", "text that to my phone"],
    "FindPhoneIntent": ["find my phone", "where's my phone", "where is my phone", "ring my phone",
                        "locate my phone", "help me find my phone", "i can't find my phone", "i've lost my phone"],
    "BriefingIntent": ["good morning", "morning briefing", "my morning briefing", "the morning briefing",
                       "give me my briefing", "give me my morning briefing", "give me the morning briefing",
                       "what's my briefing", "daily briefing", "my briefing"],
    "RecallFactsIntent": ["what do you remember", "what do you remember about me", "what have you remembered",
                          "what have you remembered about me", "what did i ask you to remember",
                          "what have i asked you to remember", "tell me what you remember",
                          "list what you remember"],
}
FACTS = {
    "RememberIntent": ["remember", "remember that", "please remember", "please remember that",
                       "can you remember that", "make a note that", "don't forget that"],
    "ForgetFactIntent": ["forget what i said about", "forget what i told you about", "forget the fact about",
                         "forget the fact that", "forget the note about", "delete the fact about"],
}


def spoken(text: str) -> str:
    text = text.lower().replace("\u2019", "'")
    return re.sub(r"\s+", " ", text).strip(" .?!")


# Whole phrase -> intent, for when Alexa hears a command as a general question.
EXACT = {p: name for name, phrases in COMMANDS.items() for p in phrases}

BUILT_IN = ["AMAZON.CancelIntent", "AMAZON.HelpIntent", "AMAZON.StopIntent", "AMAZON.NavigateHomeIntent",
            "AMAZON.FallbackIntent", "AMAZON.PauseIntent", "AMAZON.ResumeIntent", "AMAZON.NextIntent",
            "AMAZON.PreviousIntent", "AMAZON.YesIntent", "AMAZON.NoIntent"]
BUILT_IN_MEDIA = {"AMAZON.PauseIntent": "pause", "AMAZON.ResumeIntent": "play",
                  "AMAZON.NextIntent": "next", "AMAZON.PreviousIntent": "previous"}


def ask_intent_name(carrier: str) -> str:
    return "Ask" + "".join(w.capitalize() for w in re.sub(r"[^a-z ]", "", carrier).split()) + "Intent"


ASK = {ask_intent_name(c): (c, prefix) for c, prefix in ASK_CARRIERS.items()}


def interaction_model() -> dict:
    query = [{"name": "query", "type": "AMAZON.SearchQuery"}]
    device = {"name": "device", "type": "DEVICE"}
    intents = [{"name": n, "samples": []} for n in BUILT_IN]
    for name, (carrier, _) in ASK.items():
        intents.append({"name": name, "slots": query, "samples": [carrier + " {query}"]})
    for name, (_, carriers) in FORCED.items():
        intents.append({"name": name, "slots": query, "samples": [c + " {query}" for c in carriers]})
    for name, (_, phrases, with_device) in MEDIA.items():
        samples = phrases + [f"{p} on the {{device}}" for p in phrases] + [f"{p} on my {{device}}" for p in phrases]
        intents.append({"name": name, "slots": [device], "samples": samples + with_device})
    intents += [{"name": name, "samples": phrases} for name, (_, _, phrases) in ALL_DEVICES.items()]
    volume = VOLUME_SET + [f"{p} on the {{device}}" for p in VOLUME_SET] + [f"{p} on my {{device}}" for p in VOLUME_SET]
    intents.append({"name": "VolumeSetIntent",
                    "slots": [{"name": "level", "type": "AMAZON.NUMBER"}, device], "samples": volume})
    intents.append({"name": "ContinueIntent", "samples": CONTINUE})
    intents.append({"name": "ResetIntent", "samples": RESET})
    intents += [{"name": name, "samples": phrases} for name, phrases in COMMANDS.items()]
    for name, carriers in FACTS.items():
        intents.append({"name": name, "slots": query, "samples": [c + " {query}" for c in carriers]})
    types = [{"name": "DEVICE", "values": [
        {"id": dev, "name": {"value": spoken[0], "synonyms": spoken[1:]}} for dev, spoken in DEVICES.items()]}]
    return {"interactionModel": {"languageModel": {
        "invocationName": INVOCATION, "intents": intents, "types": types}}}
