"""
Embedder factory — selección "plug and play" del modelo de embedding.

El modelo activo se controla por la variable de entorno EMBED_MODEL. Cambiar de
modelo = cambiar esa variable, sin tocar código. Cada modelo declara sus prefijos
de query/passage en MODEL_REGISTRY; el resto del pipeline no sabe qué modelo usa.

Modelos experimentales (los 4 del estudio):
  - sentence-transformers/distiluse-base-multilingual-cased-v2   (dim 512)
  - sentence-transformers/paraphrase-multilingual-mpnet-base-v2  (dim 768)
  - intfloat/multilingual-e5-base                                (dim 768)
  - BAAI/bge-m3                                                  (dim 1024)

El singleton se cachea POR nombre de modelo, así run_experiments puede cambiar
de modelo en el mismo proceso sin recargar el anterior innecesariamente.
"""
import logging
from typing import Dict, Optional

from app.services.embedding.base import BaseEmbedder

LOGGER = logging.getLogger(__name__)

# Registro de los modelos soportados y sus convenciones de prefijo.
# dim es informativo/esperado; el real lo reporta el modelo al cargar.
MODEL_REGISTRY: Dict[str, Dict] = {
    "sentence-transformers/distiluse-base-multilingual-cased-v2": {
        "query_prefix": "",
        "passage_prefix": "",
        "expected_dim": 512,
    },
    "sentence-transformers/paraphrase-multilingual-mpnet-base-v2": {
        "query_prefix": "",
        "passage_prefix": "",
        "expected_dim": 768,
    },
    "intfloat/multilingual-e5-base": {
        "query_prefix": "query: ",
        "passage_prefix": "passage: ",
        "expected_dim": 768,
    },
    "BAAI/bge-m3": {
        "query_prefix": "",
        "passage_prefix": "",
        "expected_dim": 1024,
    },
}

# Cache de instancias por nombre de modelo.
_embedders: Dict[str, BaseEmbedder] = {}


def get_embedder(model_name: Optional[str] = None) -> BaseEmbedder:
    """Devuelve el embedder para el modelo dado (o EMBED_MODEL por defecto).

    Cachea por nombre de modelo para permitir cambiar de modelo en el mismo
    proceso (run_experiments itera sobre los 4 modelos).
    """
    from app.config import EMBED_BACKEND, EMBED_MODEL

    name = model_name or EMBED_MODEL
    if name in _embedders:
        return _embedders[name]

    if EMBED_BACKEND != "sentence_transformer":
        raise ValueError(
            f"Backend desconocido EMBED_BACKEND='{EMBED_BACKEND}'. "
            "Soportado: 'sentence_transformer'."
        )

    from app.services.embedding.sentence_transformer import SentenceTransformerEmbedder

    cfg = MODEL_REGISTRY.get(name)
    if cfg is None:
        # Modelo no registrado: heurística e5, sin prefijo para el resto.
        is_e5 = "e5" in name.lower()
        cfg = {
            "query_prefix": "query: " if is_e5 else "",
            "passage_prefix": "passage: " if is_e5 else "",
        }
        LOGGER.warning(
            f"[EMBED_FACTORY] Modelo '{name}' no está en MODEL_REGISTRY — "
            f"usando heurística (e5={is_e5})"
        )

    embedder = SentenceTransformerEmbedder(
        model_name=name,
        query_prefix=cfg["query_prefix"],
        passage_prefix=cfg["passage_prefix"],
    )
    _embedders[name] = embedder
    LOGGER.info(f"[EMBED_FACTORY] Backend=sentence_transformer model={name}")
    return embedder


def list_experimental_models() -> list:
    """Lista los nombres de los modelos experimentales registrados."""
    return list(MODEL_REGISTRY.keys())
