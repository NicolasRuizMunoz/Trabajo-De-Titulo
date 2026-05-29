"""
Chunking basado en tokens reales (tiktoken).

Variable controlada del experimento: 200 tokens por chunk, 40 de overlap.
Se usa el mismo módulo en la ingestión (index_service) y en la generación de
ground truth (evaluation/ground_truth_generator) para garantizar que los chunks
sean IDÉNTICOS — los IDs de chunk del ground truth deben coincidir con los
indexados, o las métricas de recuperación serían inválidas.

tiktoken con el encoding cl100k_base (el de gpt-4o-mini, el modelo generativo
fijo del experimento). No es el tokenizer exacto de cada modelo de embedding,
pero da un conteo de tokens consistente y reproducible para definir los límites
de chunk — que es lo que importa para la comparación entre configuraciones.
"""
import logging
from typing import List

from app.config import CHUNK_MAX_TOKENS, CHUNK_OVERLAP

LOGGER = logging.getLogger(__name__)

_encoder = None


def _get_encoder():
    global _encoder
    if _encoder is None:
        import tiktoken
        _encoder = tiktoken.get_encoding("cl100k_base")
    return _encoder


def chunk_text(
    text: str,
    max_tokens: int = CHUNK_MAX_TOKENS,
    overlap: int = CHUNK_OVERLAP,
) -> List[str]:
    """Divide el texto en chunks de `max_tokens` con `overlap` de solapamiento.

    Trabaja sobre tokens reales (no palabras). Devuelve la lista de textos.
    """
    text = (text or "").strip()
    if not text:
        return []

    enc = _get_encoder()
    tokens = enc.encode(text)
    if not tokens:
        return []

    step = max_tokens - overlap
    if step <= 0:
        raise ValueError(f"overlap ({overlap}) debe ser menor que max_tokens ({max_tokens})")

    chunks: List[str] = []
    i = 0
    while i < len(tokens):
        window = tokens[i : i + max_tokens]
        chunks.append(enc.decode(window))
        i += step
    return chunks


def count_tokens(text: str) -> int:
    """Cuenta tokens de un texto con el mismo encoder del chunking."""
    return len(_get_encoder().encode(text or ""))
