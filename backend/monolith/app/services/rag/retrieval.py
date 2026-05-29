"""
RetrievalStrategy — componente "plug and play" entre el motor de búsqueda y el
generador.

Recibe (query, mode, k) y devuelve los fragmentos ordenados. El modo y k son
parámetros en tiempo de query: cambiarlos NO requiere reindexar. Esto cubre dos
de los tres ejes experimentales (modo de búsqueda y cantidad de fragmentos); el
tercer eje (modelo de embedding) lo determina el índice/embedder usado.

Modos:
  - bm25   → solo léxico
  - vector → solo HNSW/coseno
  - hybrid → fusión min-max BM25 + vectorial

Fallback a documento completo: si un solo file_id domina el top-k por encima de
RETRIEVAL_FULL_DOC_THRESHOLD, se entrega el documento completo (desde S3) en vez
de los fragmentos sueltos, porque la respuesta probablemente requiere el contexto
entero de ese documento.
"""
import os
import time
import logging
from typing import List, Dict, Optional
from collections import Counter

from app.services.embedding.factory import get_embedder
from app.services.vector_store_opensearch import OpenSearchStore, model_to_index
from app.services import s3_service
from app.config import (
    EMBED_MODEL,
    RETRIEVAL_MODE,
    RETRIEVAL_K,
    RETRIEVAL_FULL_DOC_THRESHOLD,
    PROCESSED_DIR,
)

LOGGER = logging.getLogger(__name__)

VALID_MODES = ("bm25", "vector", "hybrid")


class RetrievalStrategy:
    """Estrategia de recuperación configurable por modelo, modo y k."""

    def __init__(self, model_name: Optional[str] = None):
        self.model_name = model_name or EMBED_MODEL
        self.embedder = get_embedder(self.model_name)
        self.store = OpenSearchStore(
            index_name=model_to_index(self.model_name),
            dim=self.embedder.dim,
        )

    def retrieve(
        self,
        query: str,
        mode: str = None,
        k: int = None,
        organization_id: Optional[int] = None,
        full_doc_fallback: bool = True,
    ) -> Dict:
        """Recupera fragmentos para la query.

        Devuelve dict con:
          - sources: List[Dict]  (chunks con content_text + metadata)
          - retrieval_time_ms: float
          - mode, k, full_doc_triggered
        """
        mode = (mode or RETRIEVAL_MODE).lower()
        k = k or RETRIEVAL_K
        if mode not in VALID_MODES:
            raise ValueError(f"Modo inválido '{mode}'. Válidos: {VALID_MODES}")

        t0 = time.perf_counter()
        if mode == "bm25":
            hits = self.store.search_bm25(query, k=k, organization_id=organization_id)
        elif mode == "vector":
            qvec = self.embedder.embed_query(query)[0].tolist()
            hits = self.store.search_vector(qvec, k=k, organization_id=organization_id)
        else:  # hybrid
            qvec = self.embedder.embed_query(query)[0].tolist()
            hits = self.store.search_hybrid(
                query, qvec, k=k, organization_id=organization_id
            )
        retrieval_time_ms = (time.perf_counter() - t0) * 1000.0

        sources = [
            {"score": score, **meta} for score, meta in hits
        ]

        full_doc_triggered = False
        if full_doc_fallback and sources:
            dominant_file = self._dominant_file(sources)
            if dominant_file is not None:
                full_text = self._load_full_document(dominant_file, sources)
                if full_text:
                    sources = [{
                        "score": 1.0,
                        "vector_id": f"{dominant_file}:full",
                        "file_id": dominant_file,
                        "content_text": full_text,
                        "full_document": True,
                    }]
                    full_doc_triggered = True

        return {
            "sources": sources,
            "retrieval_time_ms": retrieval_time_ms,
            "mode": mode,
            "k": k,
            "model": self.model_name,
            "full_doc_triggered": full_doc_triggered,
        }

    # ── D3: lógica de fallback a documento completo ───────────────────────────
    def _dominant_file(self, sources: List[Dict]) -> Optional[int]:
        """Devuelve el file_id si domina el top-k por encima del umbral."""
        file_ids = [s.get("file_id") for s in sources if s.get("file_id") is not None]
        if not file_ids:
            return None
        counts = Counter(file_ids)
        top_file, top_count = counts.most_common(1)[0]
        if top_count / len(file_ids) >= RETRIEVAL_FULL_DOC_THRESHOLD:
            return top_file
        return None

    def _load_full_document(self, file_id: int, sources: List[Dict]) -> Optional[str]:
        """Carga el texto completo del documento dominante (local o S3)."""
        s3_key = None
        for s in sources:
            if s.get("file_id") == file_id and s.get("s3_key_processed"):
                s3_key = s["s3_key_processed"]
                break
        if not s3_key:
            return None

        local_name = os.path.basename(s3_key)
        local_path = os.path.join(PROCESSED_DIR, local_name)
        if not os.path.exists(local_path):
            os.makedirs(PROCESSED_DIR, exist_ok=True)
            if not s3_service.download_file(s3_key, local_path):
                LOGGER.warning(f"[RETRIEVAL] No se pudo bajar doc completo {s3_key}")
                return None
        try:
            with open(local_path, "r", encoding="utf-8") as f:
                return f.read().strip()
        except Exception as e:
            LOGGER.warning(f"[RETRIEVAL] Error leyendo doc completo: {e}")
            return None
