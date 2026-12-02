"""Text helpers for speaking a reply while it is still being written. No audio here.

Sentences: cut a stream of text pieces into speakable chunks, so the first sentence
can go to the speaker while the model is still writing the second.
is_goodbye: "thanks, that's all" ends a conversation without bothering the brain.
"""
import re

_END = re.compile(r"[.!?;:]['\")\]]*(?=\s)|\n")      # end of a sentence, followed by space/newline
_COMMA = re.compile(r",(?=\s)")
_MARKDOWN = re.compile(r"[*_#`>|]+")


def clean(text: str) -> str:
    """What the speaker should actually say (no markdown symbols, tidy spaces)."""
    return re.sub(r"\s+", " ", _MARKDOWN.sub("", text)).strip()


class Sentences:
    """feed() pieces as they stream in, get back whole sentences; flush() the rest at the end.

    min_chars keeps tiny fragments ("Dr.", "e.g.") from becoming their own clip;
    a very long sentence is cut at a comma so the speaker isn't left waiting.
    """
    def __init__(self, min_chars: int = 12, long_chars: int = 160, first_comma_chars: int = 25):
        self.buf = ""
        self.min_chars = min_chars
        self.long_chars = long_chars
        self.first_comma_chars = first_comma_chars   # the first chunk may end at a comma: he starts sooner
        self.first = True

    def feed(self, piece: str) -> list[str]:
        self.buf += piece
        out = []
        while True:
            cut = self._cut()
            if cut is None:
                return out
            chunk, self.buf = self.buf[:cut], self.buf[cut:]
            if clean(chunk):
                out.append(clean(chunk))
                self.first = False

    def _cut(self) -> int | None:
        for m in _END.finditer(self.buf):
            if m.end() >= self.min_chars:
                return m.end()
        if self.first:
            for m in _COMMA.finditer(self.buf):
                if m.end() >= self.first_comma_chars:
                    return m.end()
        if len(self.buf) > self.long_chars:
            commas = [m.end() for m in _COMMA.finditer(self.buf) if m.end() >= self.min_chars]
            if commas:
                return commas[-1]
        return None

    def flush(self) -> list[str]:
        rest, self.buf = clean(self.buf), ""
        return [rest] if rest else []


_BYE_KEY = {"thanks", "thank", "bye", "goodbye", "all", "mind", "nevermind", "nothing", "done"}
_BYE_OK = _BYE_KEY | {"you", "that's", "thats", "that", "is", "it", "for", "now", "never", "ok", "okay",
                      "cool", "great", "jarvis", "no", "good", "so", "much", "very", "i'm", "im", "see", "ya"}


def is_goodbye(text: str) -> bool:
    """A short closing like "thanks", "that's all", "never mind", "no thank you, bye"."""
    words = re.findall(r"[a-z']+", text.lower())
    return 0 < len(words) <= 6 and all(w in _BYE_OK for w in words) and any(w in _BYE_KEY for w in words)
