"""Action tiers and the spoken confirm flow (job 4).

Every tool declares a tier:
  read        looks, changes nothing (clock, memory_read, history). Runs at once.
  reversible  changes something that can be undone (memory_write, a lamp). Runs at once,
              logged to jarvis-data/logs/actions.jsonl.
  confirm     can't be undone, or speaks for you to the outside world (send mail, unlock a
              door, delete). Never runs until you say yes in your *next* command.
A tool that does not declare a tier is treated as confirm.

Rules enforced in code, not left to the prompt:
1. A confirm action runs only on a plain yes from you, checked here (not by the model),
   within confirm_timeout_seconds. No, silence, timeout or any other command drops it.
2. The question you hear is built from the tool's own describe(input), not from the
   model's words, so you hear what will really happen.
3. If a tool that returns outside content (email, web, ...: untrusted=True) ran earlier
   in the same command, a confirm action in that command is refused, not even asked.
   Outside text can make Jarvis read; it can't make him act.
4. One pending action at a time.
"""
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime

from .config import CONFIG, DATA_DIR

log = logging.getLogger("jarvis.safety")

TIERS = ("read", "reversible", "confirm")
ACTIONS_LOG = DATA_DIR / "logs" / "actions.jsonl"
CONFIRM_TIMEOUT = float(CONFIG.get("safety", {}).get("confirm_timeout_seconds", 60))

# --- yes / no, decided in code -------------------------------------------
_YES = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "confirm", "confirmed", "correct",
        "affirmative", "absolutely", "definitely"}
_YES_PHRASES = ("do it", "go ahead", "go for it")
_FILLER = {"please", "jarvis", "hey", "do", "it", "go", "ahead", "for", "that", "right", "thanks",
           "thank", "you"}
_NO = {"no", "nope", "nah", "not", "don't", "dont", "cancel", "stop", "wait", "never", "hold",
       "negative", "abort"}


def answer_kind(text: str) -> str | None:
    """'yes', 'no', or None (anything else). Only a short, plain answer counts.

    "yes but send it to Dana" is None, not yes: a changed request needs a new question.
    """
    words = re.findall(r"[a-z']+", text.lower())
    if not words or len(words) > 5:
        return None
    if any(w in _NO for w in words):
        return "no"
    joined = " ".join(words)
    if all(w in _YES or w in _FILLER for w in words) and (
            any(w in _YES for w in words) or any(p in joined for p in _YES_PHRASES)):
        return "yes"
    return None


# --- the pending action --------------------------------------------------
@dataclass
class Pending:
    name: str
    input: dict
    question: str
    created: float = field(default_factory=time.monotonic)

    def expired(self) -> bool:
        return time.monotonic() - self.created > CONFIRM_TIMEOUT


def question(tool, tool_input: dict) -> str:
    try:
        what = tool.describe(tool_input) if tool and tool.describe else None
    except Exception:
        log.exception("describe() failed for %s", tool.schema["name"])
        what = None
    if not what:
        name = tool.schema["name"] if tool else "that"
        args = ", ".join(f"{k} {v}" for k, v in tool_input.items())
        what = f"run {name.replace('_', ' ')}" + (f" with {args}" if args else "")
    what = what.strip().rstrip(".?")[:300]
    return f"Should I {what}? Say yes or no."


# --- results the model sees ----------------------------------------------
WAITING = ("Not run yet. The system is asking the user to confirm out loud, and their answer "
           "comes as the next message. Do not call this tool again and do not ask them yourself.")
REFUSED_TAINTED = ("Refused, not run and not offered: this action came after reading outside "
                   "content (email, web, history) in the same request. If the user wants it, "
                   "they have to ask for it themselves.")
ONE_AT_A_TIME = "Not run: only one action can wait for confirmation at a time. Offer it again afterwards."


def log_action(name: str, tool_input: dict, output: str, tier: str, confirmed: bool = False) -> None:
    try:
        ACTIONS_LOG.parent.mkdir(parents=True, exist_ok=True)
        entry = {"ts": datetime.now().isoformat(timespec="seconds"), "tool": name, "tier": tier,
                 "confirmed": confirmed, "input": tool_input, "result": output[:300]}
        with open(ACTIONS_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    except Exception:
        log.exception("could not write the actions log")
