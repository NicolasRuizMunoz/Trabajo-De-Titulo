"""
Sentence-Transformers embedding backend.

Soporta cualquier modelo de HuggingFace Hub. Los prefijos de query/passage son
configurables por modelo (algunos los requieren, otros no):

  - e5      → "query: " / "passage: "
  - bge-m3  → sin prefijo
  - distiluse / mpnet → sin prefijo

Los embeddings se devuelven SIN normalizar; la normalización a coseno la hace
el índice HNSW (space_type=cosinesimil) o el cálculo de similitud aguas abajo.
"""
import logging
from typing import List

import numpy as np

from app.services.embedding.base import BaseEmbedder

LOGGER = logging.getLogger(__name__)


class SentenceTransformerEmbedder(BaseEmbedder):
    def __init__(
        self,
        model_name: str,
        query_prefix: str = "",
        passage_prefix: str = "",
    ):
        self._model_name = model_name
        self._query_prefix = query_prefix
        self._passage_prefix = passage_prefix
        self._model = None
        self._dim: int = 0

    def _load(self):
        if self._model is not None:
            return
        from sentence_transformers import SentenceTransformer
        self._model = SentenceTransformer(self._model_name)
        probe = self._model.encode(["probe"], normalize_embeddings=False)
        self._dim = int(probe.shape[1])
        LOGGER.info(
            f"[EMBED] Cargado '{self._model_name}' (dim={self._dim}, "
            f"query_prefix={self._query_prefix!r}, passage_prefix={self._passage_prefix!r})"
        )

    @property
    def dim(self) -> int:
        self._load()
        return self._dim

    def embed_query(self, text: str) -> np.ndarray:
        self._load()
        prefixed = f"{self._query_prefix}{text}"
        return self._model.encode([prefixed], normalize_embeddings=False)

    def embed_passages(self, texts: List[str]) -> np.ndarray:
        self._load()
        prefixed = [f"{self._passage_prefix}{t}" for t in texts]
        return self._model.encode(prefixed, normalize_embeddings=False)
