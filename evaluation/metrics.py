"""
Métricas de recuperación — deterministas, sin LLM.

Todas reciben:
  retrieved_ids : List[str]        → IDs de chunks recuperados, EN ORDEN (rank 1..k)
  relevant_ids  : Set[str]/List    → IDs de chunks relevantes (ground truth)

Relevancia binaria (un chunk es relevante o no), tal como define la tesis.
"""
import math
from typing import List, Set


def recall_at_k(retrieved_ids: List[str], relevant_ids: Set[str], k: int) -> float:
    """Fracción de chunks relevantes que aparecen en el top-k."""
    if not relevant_ids:
        return 0.0
    top = set(retrieved_ids[:k])
    hits = len(top & set(relevant_ids))
    return hits / len(relevant_ids)


def hit_rate_at_k(retrieved_ids: List[str], relevant_ids: Set[str], k: int) -> float:
    """1.0 si al menos un chunk relevante está en el top-k, 0.0 si no."""
    if not relevant_ids:
        return 0.0
    top = set(retrieved_ids[:k])
    return 1.0 if (top & set(relevant_ids)) else 0.0


def mrr(retrieved_ids: List[str], relevant_ids: Set[str]) -> float:
    """Reciprocal Rank: 1/rank del primer chunk relevante. 0 si ninguno aparece."""
    rel = set(relevant_ids)
    for i, rid in enumerate(retrieved_ids, start=1):
        if rid in rel:
            return 1.0 / i
    return 0.0


def ndcg_at_k(retrieved_ids: List[str], relevant_ids: Set[str], k: int) -> float:
    """nDCG@k con relevancia binaria.

    DCG = Σ rel_i / log2(i+1)  ;  IDCG = DCG del ranking ideal.
    """
    rel = set(relevant_ids)
    dcg = 0.0
    for i, rid in enumerate(retrieved_ids[:k], start=1):
        if rid in rel:
            dcg += 1.0 / math.log2(i + 1)
    ideal_hits = min(len(rel), k)
    idcg = sum(1.0 / math.log2(i + 1) for i in range(1, ideal_hits + 1))
    return (dcg / idcg) if idcg > 0 else 0.0
