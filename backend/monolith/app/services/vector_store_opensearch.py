"""
OpenSearch vector store — store unificado para el pipeline RAG experimental.

UN SOLO ÍNDICE por modelo de embedding contiene AMBOS campos:
  - content_text : type=text   → búsqueda léxica BM25
  - embedding    : knn_vector  → búsqueda vectorial HNSW (coseno)

Los tres modos de búsqueda (bm25 | vector | hybrid) operan sobre el mismo
índice; el modo se elige en tiempo de query, NO con índices separados. Esto es
la pieza "plug and play" del lado del motor de búsqueda.

La dimensión del campo vectorial depende del modelo, por eso hay un índice por
modelo experimental:  {prefix}_{slug_modelo}  (ej. eval_e5-base, eval_bge-m3).

Normalización híbrida: min-max sobre cada lista de resultados (BM25 y vectorial)
por separado, luego suma ponderada. Esto evita que las escalas dispares de BM25
(0..∞) y coseno (0..1) sesguen la combinación.
"""
import logging
import re
from typing import List, Dict, Tuple, Optional

from opensearchpy import OpenSearch, helpers

from app.config import (
    OPENSEARCH_HOST,
    OPENSEARCH_PORT,
    OPENSEARCH_USE_SSL,
    OPENSEARCH_VERIFY_CERTS,
    OPENSEARCH_USER,
    OPENSEARCH_PASSWORD,
    OPENSEARCH_INDEX_PREFIX,
)

LOGGER = logging.getLogger(__name__)

# Cliente singleton — se reusa entre llamadas.
_client: Optional[OpenSearch] = None


def get_client() -> OpenSearch:
    """Devuelve el cliente OpenSearch singleton, creándolo en la primera llamada."""
    global _client
    if _client is not None:
        return _client

    http_auth = None
    if OPENSEARCH_USER:
        http_auth = (OPENSEARCH_USER, OPENSEARCH_PASSWORD)

    _client = OpenSearch(
        hosts=[{"host": OPENSEARCH_HOST, "port": OPENSEARCH_PORT}],
        http_auth=http_auth,
        use_ssl=OPENSEARCH_USE_SSL,
        verify_certs=OPENSEARCH_VERIFY_CERTS,
        ssl_show_warn=False,
        timeout=30,
        max_retries=3,
        retry_on_timeout=True,
    )
    LOGGER.info(
        f"[OPENSEARCH] Cliente conectado a {OPENSEARCH_HOST}:{OPENSEARCH_PORT} "
        f"(ssl={OPENSEARCH_USE_SSL})"
    )
    return _client


def model_to_index(model_name: str) -> str:
    """Deriva el nombre de índice desde el nombre del modelo.

    'intfloat/multilingual-e5-base' -> 'eval_multilingual-e5-base'
    Reglas OpenSearch: minúsculas, sin '/', sin caracteres especiales.
    """
    slug = model_name.split("/")[-1].lower()
    slug = re.sub(r"[^a-z0-9_-]", "-", slug)
    return f"{OPENSEARCH_INDEX_PREFIX}_{slug}"


class OpenSearchStore:
    """Vector store unificado sobre un índice OpenSearch.

    Una instancia = un índice = un modelo de embedding (por su dimensión).
    """

    def __init__(self, index_name: str, dim: int):
        self.client = get_client()
        self.index_name = index_name
        self.dim = dim

    # ── A4: creación de índice con mapping dual (texto + vector) ──────────────
    def create_index(self, recreate: bool = False) -> None:
        """Crea el índice con campos content_text (BM25) y embedding (HNSW).

        recreate=True borra el índice existente antes de crearlo.
        """
        exists = self.client.indices.exists(index=self.index_name)
        if exists and not recreate:
            LOGGER.info(f"[OPENSEARCH] Índice '{self.index_name}' ya existe — no se recrea")
            return
        if exists and recreate:
            self.client.indices.delete(index=self.index_name)
            LOGGER.info(f"[OPENSEARCH] Índice '{self.index_name}' borrado para recrear")

        body = {
            "settings": {
                "index": {
                    "knn": True,
                    "number_of_shards": 1,
                    "number_of_replicas": 0,
                },
                "analysis": {
                    # Analizador español para BM25 (stemming + stopwords).
                    "analyzer": {
                        "es_analyzer": {
                            "type": "spanish",
                        }
                    }
                },
            },
            "mappings": {
                "properties": {
                    "content_text": {"type": "text", "analyzer": "es_analyzer"},
                    "embedding": {
                        "type": "knn_vector",
                        "dimension": self.dim,
                        "method": {
                            "name": "hnsw",
                            "space_type": "cosinesimil",
                            "engine": "lucene",
                            "parameters": {"ef_construction": 256, "m": 16},
                        },
                    },
                    "file_id": {"type": "integer"},
                    "organization_id": {"type": "integer"},
                    "chunk_index": {"type": "integer"},
                    "vector_id": {"type": "keyword"},
                    "s3_key_processed": {"type": "keyword"},
                }
            },
        }
        self.client.indices.create(index=self.index_name, body=body)
        LOGGER.info(
            f"[OPENSEARCH] Índice '{self.index_name}' creado (dim={self.dim}, hnsw/cosinesimil)"
        )

    # ── A5: bulk indexing de chunks + vectores ────────────────────────────────
    def add_chunks(self, chunks: List[Dict]) -> int:
        """Indexa una lista de chunks en bulk.

        Cada chunk: {vector_id, content_text, embedding(list[float]),
                     file_id, organization_id, chunk_index, s3_key_processed}
        Usa vector_id como _id para idempotencia (reindexar sobreescribe).
        """
        actions = []
        for c in chunks:
            actions.append(
                {
                    "_index": self.index_name,
                    "_id": c["vector_id"],
                    "_source": {
                        "content_text": c["content_text"],
                        "embedding": c["embedding"],
                        "file_id": c.get("file_id"),
                        "organization_id": c.get("organization_id"),
                        "chunk_index": c.get("chunk_index"),
                        "vector_id": c["vector_id"],
                        "s3_key_processed": c.get("s3_key_processed"),
                    },
                }
            )
        if not actions:
            return 0
        success, errors = helpers.bulk(self.client, actions, refresh=True)
        if errors:
            LOGGER.warning(f"[OPENSEARCH] {len(errors)} errores en bulk indexing")
        LOGGER.info(f"[OPENSEARCH] Indexados {success} chunks en '{self.index_name}'")
        return success

    # ── A6: búsqueda léxica BM25 ───────────────────────────────────────────────
    def search_bm25(
        self, query_text: str, k: int = 5, organization_id: Optional[int] = None
    ) -> List[Tuple[float, Dict]]:
        """Búsqueda léxica BM25 sobre content_text."""
        must = [{"match": {"content_text": query_text}}]
        body = {"size": k, "query": self._with_org_filter(must, organization_id)}
        resp = self.client.search(index=self.index_name, body=body)
        return self._parse_hits(resp)

    # ── A7: búsqueda vectorial HNSW ────────────────────────────────────────────
    def search_vector(
        self, query_vec: List[float], k: int = 5, organization_id: Optional[int] = None
    ) -> List[Tuple[float, Dict]]:
        """Búsqueda vectorial KNN (HNSW + coseno)."""
        knn = {"embedding": {"vector": query_vec, "k": k}}
        if organization_id is not None:
            knn["embedding"]["filter"] = {"term": {"organization_id": organization_id}}
        body = {"size": k, "query": {"knn": knn}}
        resp = self.client.search(index=self.index_name, body=body)
        return self._parse_hits(resp)

    # ── A8: búsqueda híbrida con normalización min-max ─────────────────────────
    def search_hybrid(
        self,
        query_text: str,
        query_vec: List[float],
        k: int = 5,
        organization_id: Optional[int] = None,
        alpha: float = 0.5,
    ) -> List[Tuple[float, Dict]]:
        """Búsqueda híbrida: combina BM25 + vectorial con normalización min-max.

        alpha pondera el aporte vectorial: score = alpha*vec_norm + (1-alpha)*bm25_norm
        Se recuperan más candidatos (k*4) de cada lado para una fusión más estable.
        """
        pool = max(k * 4, 20)
        bm25_hits = self.search_bm25(query_text, k=pool, organization_id=organization_id)
        vec_hits = self.search_vector(query_vec, k=pool, organization_id=organization_id)

        bm25_norm = self._minmax_norm(bm25_hits)
        vec_norm = self._minmax_norm(vec_hits)

        # Fusionar por vector_id.
        combined: Dict[str, Dict] = {}
        for score, meta in bm25_norm:
            vid = meta["vector_id"]
            combined[vid] = {"meta": meta, "bm25": score, "vec": 0.0}
        for score, meta in vec_norm:
            vid = meta["vector_id"]
            if vid in combined:
                combined[vid]["vec"] = score
            else:
                combined[vid] = {"meta": meta, "bm25": 0.0, "vec": score}

        fused = [
            (alpha * v["vec"] + (1 - alpha) * v["bm25"], v["meta"])
            for v in combined.values()
        ]
        fused.sort(key=lambda x: x[0], reverse=True)
        return fused[:k]

    # ── A9: borrado de índice / por organización ───────────────────────────────
    def delete_index(self) -> None:
        if self.client.indices.exists(index=self.index_name):
            self.client.indices.delete(index=self.index_name)
            LOGGER.info(f"[OPENSEARCH] Índice '{self.index_name}' borrado")

    def delete_org(self, organization_id: int) -> int:
        """Borra todos los chunks de una organización (sin borrar el índice)."""
        if not self.client.indices.exists(index=self.index_name):
            return 0
        resp = self.client.delete_by_query(
            index=self.index_name,
            body={"query": {"term": {"organization_id": organization_id}}},
            refresh=True,
        )
        deleted = resp.get("deleted", 0)
        LOGGER.info(f"[OPENSEARCH] Borrados {deleted} chunks de org={organization_id}")
        return deleted

    def count(self, organization_id: Optional[int] = None) -> int:
        if not self.client.indices.exists(index=self.index_name):
            return 0
        body = None
        if organization_id is not None:
            body = {"query": {"term": {"organization_id": organization_id}}}
        return self.client.count(index=self.index_name, body=body).get("count", 0)

    # ── helpers internos ───────────────────────────────────────────────────────
    @staticmethod
    def _with_org_filter(must: List[Dict], organization_id: Optional[int]) -> Dict:
        if organization_id is None:
            return {"bool": {"must": must}}
        return {
            "bool": {
                "must": must,
                "filter": [{"term": {"organization_id": organization_id}}],
            }
        }

    @staticmethod
    def _parse_hits(resp: Dict) -> List[Tuple[float, Dict]]:
        out = []
        for h in resp.get("hits", {}).get("hits", []):
            out.append((float(h["_score"]), h["_source"]))
        return out

    @staticmethod
    def _minmax_norm(hits: List[Tuple[float, Dict]]) -> List[Tuple[float, Dict]]:
        """Normaliza scores de una lista a [0, 1] con min-max."""
        if not hits:
            return []
        scores = [s for s, _ in hits]
        lo, hi = min(scores), max(scores)
        rng = hi - lo
        if rng < 1e-12:
            # Todos iguales → todos a 1.0 (evita división por cero).
            return [(1.0, m) for _, m in hits]
        return [((s - lo) / rng, m) for s, m in hits]
