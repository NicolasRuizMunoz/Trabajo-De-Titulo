"""
RAG orchestration — retrieval + generación, sin HTTP inter-servicios.

Dos entradas:
  - generate_answer(query, sources): solo generación (retrocompatible).
  - rag_query(query, ...): pipeline completo retrieval + generación, con tiempos.
    Esta es la entrada que usa el pipeline de evaluación (evaluator.py).
"""
import time
import logging
from typing import List, Dict, Optional

from app.config import MAX_SOURCES, MAX_CHARS_PER_CHUNK
from app.services.rag.prompt import build_system_prompt, build_user_prompt
from app.services.rag.model_client import generate_text, ModelBackendError
from app.services.rag.retrieval import RetrievalStrategy

LOGGER = logging.getLogger(__name__)


def _to_prompt_sources(sources: List[Dict]) -> List[Dict]:
    """Adapta los sources de RetrievalStrategy al formato que espera prompt.py."""
    out = []
    for s in sources:
        out.append({
            "file_name": s.get("file_id"),
            "score": s.get("score", 0.0),
            "uri": s.get("vector_id", ""),
            "fragment": s.get("content_text", ""),
            "s3_key_processed": s.get("s3_key_processed"),
        })
    return out


async def generate_answer(query: str, sources: List[Dict]) -> Optional[str]:
    """Solo generación: arma prompts desde query + sources y llama a OpenAI.

    Retrocompatible — los sources vienen ya en formato prompt (fragment/file_name).
    Devuelve la respuesta o None si falla el backend.
    """
    top = sources[:MAX_SOURCES]
    sys_prompt = build_system_prompt()
    user_prompt = build_user_prompt(query=query, sources=top, max_chars_per_chunk=MAX_CHARS_PER_CHUNK)
    try:
        return await generate_text(system_prompt=sys_prompt, user_prompt=user_prompt)
    except ModelBackendError as e:
        LOGGER.warning(f"[RAG] OpenAI no disponible: {e}")
        return None


async def rag_query(
    query: str,
    mode: str = None,
    k: int = None,
    model_name: str = None,
    organization_id: Optional[int] = None,
    full_doc_fallback: bool = True,
    generate: bool = True,
) -> Dict:
    """Pipeline RAG completo: recuperación + (opcional) generación.

    Devuelve dict con:
      - answer, sources
      - retrieval_time_ms, generation_time_ms
      - mode, k, model, full_doc_triggered

    generate=False permite medir solo la recuperación (métricas Recall/MRR/etc.)
    sin gastar llamadas al LLM.
    """
    strategy = RetrievalStrategy(model_name=model_name)
    ret = strategy.retrieve(
        query=query,
        mode=mode,
        k=k,
        organization_id=organization_id,
        full_doc_fallback=full_doc_fallback,
    )

    answer = None
    generation_time_ms = 0.0
    if generate and ret["sources"]:
        prompt_sources = _to_prompt_sources(ret["sources"])
        t0 = time.perf_counter()
        answer = await generate_answer(query, prompt_sources)
        generation_time_ms = (time.perf_counter() - t0) * 1000.0

    return {
        "answer": answer,
        "sources": ret["sources"],
        "retrieval_time_ms": ret["retrieval_time_ms"],
        "generation_time_ms": generation_time_ms,
        "mode": ret["mode"],
        "k": ret["k"],
        "model": ret["model"],
        "full_doc_triggered": ret["full_doc_triggered"],
    }
