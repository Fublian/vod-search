"""Turns text into vectors for "related moments". Runs on the CPU."""
import numpy as np

from ..config import data_dir


class Embedder:
    name = "BAAI/bge-small-en-v1.5"

    _vocabulary = None

    def __init__(self):
        from fastembed import TextEmbedding
        folder = data_dir() / "models"
        ready = folder / "ready.txt"  # with this, searching works without internet
        self.model = TextEmbedding(self.name, cache_dir=str(folder), local_files_only=ready.exists())
        ready.touch()

    def passages(self, texts) -> np.ndarray:
        return np.array(list(self.model.embed(texts)), np.float32).reshape(len(texts), -1)

    def question(self, text) -> np.ndarray:
        # The authors suggest an instruction in front of questions. It made no difference on our test VOD.
        return self.passages([text])[0]

    def is_common(self, word) -> bool:
        """Whether this is an ordinary word: the model's vocabulary has about 30,000 of them."""
        if self._vocabulary is None:
            self._vocabulary = frozenset(self.model.model.tokenizer.get_vocab())
        return word in self._vocabulary
