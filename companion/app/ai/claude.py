import anthropic
from pydantic import ValidationError

from .base import AIError, Provider


class Claude(Provider):
    label = "Claude"
    part_words = 5000

    def __init__(self, key, model=""):
        self.model = model
        self.client = anthropic.Anthropic(api_key=key)

    def _call(self, action):
        try:
            return action()
        except anthropic.AuthenticationError:
            raise AIError("Claude: The key was not accepted") from None
        except anthropic.PermissionDeniedError:
            raise AIError("Claude: The key has no access to this") from None
        except anthropic.NotFoundError:
            raise AIError(f"Claude: The model {self.model} was not found") from None
        except anthropic.RateLimitError:
            raise AIError("Claude: Too many requests. Try again in a moment") from None
        except anthropic.APIStatusError as e:
            raise AIError(f"Claude: {e.message[:200]}") from None
        except (anthropic.APIConnectionError, RuntimeError):  # RuntimeError: closed while waiting
            raise AIError("Could not reach Claude") from None

    def models(self):
        return self._call(lambda: [m.id for m in self.client.models.list()])

    def complete(self, system, user, answer):
        try:
            response = self._call(lambda: self.client.messages.parse(
                model=self.model, max_tokens=16000, system=system,
                messages=[{"role": "user", "content": user}], output_format=answer))
        except ValidationError:
            response = None
        if response is None or response.stop_reason != "end_turn" or response.parsed_output is None:
            if response is not None and response.stop_reason == "refusal":
                raise AIError("Claude declined to answer this")
            raise AIError("Claude gave an answer that could not be read. Try again.")
        return response.parsed_output

    def close(self):
        self.client.close()
