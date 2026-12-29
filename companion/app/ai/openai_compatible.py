"""OpenAI, Google Gemini, OpenRouter, Mistral and others that copy OpenAI's interface, and local programs."""
import httpx

from .base import AIError, Provider, parse

# Listed by some providers next to the models that can answer questions.
NOT_CHAT = ("embed", "whisper", "tts", "dall-e", "image", "moderation", "realtime", "audio", "transcribe", "sora",
            "veo", "imagen", "rerank", "ocr", "guard", "speech", "babbage", "davinci")


class OpenAICompatible(Provider):
    part_words = 5000

    def __init__(self, label, base_url, key, model, extra=None):
        self.label = label
        self.model = model
        self.extra = extra or {}
        self.client = httpx.Client(
            base_url=base_url.rstrip("/") + "/", timeout=httpx.Timeout(300, connect=10),
            headers={"Authorization": f"Bearer {key}"} if key else {})

    def _request(self, method, path, body=None):
        try:
            response = self.client.request(method, path, json=body)
        except httpx.TimeoutException:
            raise AIError(f"{self.label} took too long to answer") from None
        except (httpx.HTTPError, RuntimeError):  # RuntimeError: closed while waiting
            raise AIError(f"Could not reach {self.label}") from None
        if response.is_success:
            try:
                return response.json()
            except ValueError:
                raise AIError(f"{self.label} gave an unexpected answer. Is the address right?") from None
        raise self._problem(response)

    def _problem(self, response) -> AIError:
        try:
            data = response.json()
            error = (data[0] if isinstance(data, list) else data)
            error = error.get("error", error)
            detail = error.get("message") or error.get("detail") if isinstance(error, dict) else error
        except (ValueError, LookupError, AttributeError):
            detail = ""
        reasons = {401: "The key was not accepted", 402: "The account has no credit left",
                   403: "The key has no access to this", 404: "The address or model was not found",
                   429: "Too many requests, or the account has no credit left"}
        problem = AIError(f"{self.label}: {reasons.get(response.status_code, f'error {response.status_code}')}. "
                          f"{str(detail or '')[:200]}".strip())
        problem.status = response.status_code
        return problem

    def models(self) -> list[str]:
        data = self._request("GET", "models")
        items = data.get("data", []) if isinstance(data, dict) else []
        names = [str(m["id"]).removeprefix("models/") for m in items if isinstance(m, dict) and m.get("id")]
        return sorted(n for n in names if not any(word in n.lower() for word in NOT_CHAT))

    def complete(self, system, user, answer):
        schema = answer.model_json_schema()
        body = {"model": self.model, **self.extra,
                "messages": [{"role": "system", "content": f"{system}\n\nAnswer with JSON in this form:\n{schema}"},
                             {"role": "user", "content": user}]}
        # Not every provider and model supports a fixed form; the answer is checked in any case.
        forms = [{"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}},
                 {"type": "json_object"}, None]
        for form in forms:
            try:
                data = self._request("POST", "chat/completions", {**body, **({"response_format": form} if form else {})})
                break
            except AIError as e:
                if form is None or getattr(e, "status", 0) not in (400, 422):
                    raise
        try:
            text = data["choices"][0]["message"]["content"]
        except (LookupError, TypeError):
            raise AIError(f"{self.label} gave no answer") from None
        return parse(text, answer)

    def close(self):
        self.client.close()
