import json
import re
from typing import TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class AIError(Exception):
    """An AI problem, worded for the user."""


class Provider:
    """One AI. Uses no tools: it only reads text and returns an answer in a fixed form."""
    label: str       # shown to the user
    part_words: int  # how much of a transcript to read at once

    def complete(self, system: str, user: str, answer: type[T]) -> T:
        raise NotImplementedError

    def close(self):
        """Called when a search is done, or to stop one from another thread."""


def parse(text: str, answer: type[T]) -> T:
    """Reads the answer, also when a model wraps it in ``` or in extra words."""
    match = re.search(r"\{.*\}", text or "", re.DOTALL)
    try:
        return answer.model_validate(json.loads(match[0] if match else ""))
    except (json.JSONDecodeError, ValidationError):
        raise AIError("The AI gave an answer in a form that could not be read. Try again or choose another model.") from None
