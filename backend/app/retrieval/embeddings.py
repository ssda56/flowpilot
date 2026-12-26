from __future__ import annotations

from functools import lru_cache
from typing import Protocol

from backend.app.config import settings

EXPECTED_EMBEDDING_DIM = 512


class Embedder(Protocol):
    @property
    def model_name(self) -> str: ...

    @property
    def dim(self) -> int: ...

    def embed_texts(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class LocalSentenceEmbedder:
    """Offline SentenceTransformer embedder (BAAI/bge-small-zh-v1.5, 512-dim)."""

    def __init__(
        self,
        model_name: str = settings.embedding_model,
        *,
        expected_dim: int = EXPECTED_EMBEDDING_DIM,
    ) -> None:
        from sentence_transformers import SentenceTransformer

        self._model_name = model_name
        self._expected_dim = expected_dim
        self._model = SentenceTransformer(model_name, local_files_only=True)
        probe = self._model.encode("维度校验", normalize_embeddings=True)
        actual_dim = len(probe)
        if actual_dim != expected_dim:
            raise RuntimeError(
                f"Embedding model {model_name!r} returned dim={actual_dim}, expected {expected_dim}"
            )

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dim(self) -> int:
        return self._expected_dim

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vecs = self._model.encode(texts, normalize_embeddings=True)
        result = [list(map(float, row)) for row in vecs]
        if result and len(result[0]) != self._expected_dim:
            raise RuntimeError(
                f"Unexpected embedding dim {len(result[0])}, expected {self._expected_dim}"
            )
        return result

    def embed_query(self, text: str) -> list[float]:
        return self.embed_texts([text])[0]


@lru_cache(maxsize=2)
def get_local_embedder(model_name: str = settings.embedding_model) -> LocalSentenceEmbedder:
    return LocalSentenceEmbedder(model_name=model_name)
