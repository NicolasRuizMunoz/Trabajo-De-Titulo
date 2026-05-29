#!/usr/bin/env python
"""
Evaluador de una configuración del experimento (modelo × modo × k).

╔══════════════════════════════════════════════════════════════════════════╗
║  EJECUCIÓN MANUAL — fuera del ciclo de desarrollo.                         ║
║  Requiere: pipeline indexado (OpenSearch poblado) + ground_truth.json.     ║
║  RAGAS requiere OPENAI_API_KEY.                                            ║
╚══════════════════════════════════════════════════════════════════════════╝

Para una config dada:
  1. Ejecuta cada query del ground truth vía rag_service.rag_query().
  2. Compara los chunks recuperados (por vector_id) contra relevant_chunks.
  3. Calcula Recall@k, Hit Rate@k, MRR, nDCG@k (promediados sobre queries).
  4. Acumula tiempos de retrieval y generación.
  5. (Opcional) Calcula RAGAS: faithfulness, answer relevance, context precision.

Devuelve un dict con todas las métricas para una fila del CSV de resultados.

Uso directo (una sola config):
  python evaluation/evaluator.py --gt evaluation/ground_truth.json \
      --model intfloat/multilingual-e5-base --mode hybrid --k 5 --ragas
"""
import argparse
import asyncio
import json
import logging
import os
import sys
from statistics import mean
from typing import Dict, List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from evaluation import metrics  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
LOGGER = logging.getLogger("evaluator")


def load_ground_truth(path: str) -> List[Dict]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


async def _run_queries(gt: List[Dict], model: str, mode: str, k: int,
                       organization_id, want_generation: bool) -> List[Dict]:
    """Ejecuta todas las queries del GT y devuelve por-query: recuperados, tiempos, answer."""
    from app.services.rag.rag_service import rag_query

    rows = []
    for item in gt:
        res = await rag_query(
            query=item["query"],
            mode=mode,
            k=k,
            model_name=model,
            organization_id=organization_id,
            full_doc_fallback=False,   # en evaluación medimos retrieval puro de chunks
            generate=want_generation,
        )
        retrieved_ids = [s.get("vector_id") for s in res["sources"]]
        rows.append({
            "query": item["query"],
            "relevant": set(item["relevant_chunks"]),
            "retrieved_ids": retrieved_ids,
            "answer": res.get("answer"),
            "contexts": [s.get("content_text", "") for s in res["sources"]],
            # Referencia textual para context_precision de RAGAS: el chunk_text
            # del ground truth (el fragmento que SÍ responde la query).
            "reference": item.get("chunk_text", ""),
            "retrieval_time_ms": res["retrieval_time_ms"],
            "generation_time_ms": res["generation_time_ms"],
        })
    return rows


def _compute_retrieval_metrics(rows: List[Dict], k: int) -> Dict:
    recalls, hits, mrrs, ndcgs = [], [], [], []
    for r in rows:
        recalls.append(metrics.recall_at_k(r["retrieved_ids"], r["relevant"], k))
        hits.append(metrics.hit_rate_at_k(r["retrieved_ids"], r["relevant"], k))
        mrrs.append(metrics.mrr(r["retrieved_ids"], r["relevant"]))
        ndcgs.append(metrics.ndcg_at_k(r["retrieved_ids"], r["relevant"], k))
    return {
        "recall_at_k": mean(recalls) if recalls else 0.0,
        "hit_rate_at_k": mean(hits) if hits else 0.0,
        "mrr": mean(mrrs) if mrrs else 0.0,
        "ndcg_at_k": mean(ndcgs) if ndcgs else 0.0,
    }


def _compute_ragas(rows: List[Dict]) -> Dict:
    """Calcula métricas RAGAS sobre las respuestas generadas.

    Requiere que las queries se hayan corrido con generación (answer != None).
    """
    try:
        from datasets import Dataset
        from ragas import evaluate
        from ragas.metrics import faithfulness, answer_relevancy, context_precision
    except ImportError as e:
        LOGGER.warning(f"RAGAS no disponible ({e}). Se omiten métricas de generación.")
        return {"faithfulness": None, "answer_relevancy": None, "context_precision": None}

    data = {
        "question": [r["query"] for r in rows],
        "answer": [r["answer"] or "" for r in rows],
        "contexts": [r["contexts"] for r in rows],
        # ground_truth = referencia textual (el chunk del GT que responde la query).
        # context_precision lo usa para juzgar si el contexto recuperado es relevante.
        "ground_truth": [r.get("reference") or "" for r in rows],
    }
    ds = Dataset.from_dict(data)
    result = evaluate(ds, metrics=[faithfulness, answer_relevancy, context_precision])
    df = result.to_pandas()
    return {
        "faithfulness": float(df["faithfulness"].mean()),
        "answer_relevancy": float(df["answer_relevancy"].mean()),
        "context_precision": float(df["context_precision"].mean()),
    }


async def evaluate_config(gt: List[Dict], model: str, mode: str, k: int,
                          organization_id=None, run_ragas: bool = False) -> Dict:
    """Evalúa una config completa y devuelve la fila de métricas."""
    rows = await _run_queries(gt, model, mode, k, organization_id, want_generation=run_ragas)

    result = {
        "model": model,
        "mode": mode,
        "k": k,
        "n_queries": len(rows),
    }
    result.update(_compute_retrieval_metrics(rows, k))

    # Tiempos promedio (ms por query)
    result["retrieval_time_ms_avg"] = mean(r["retrieval_time_ms"] for r in rows) if rows else 0.0
    result["generation_time_ms_avg"] = (
        mean(r["generation_time_ms"] for r in rows) if (rows and run_ragas) else 0.0
    )

    if run_ragas:
        result.update(_compute_ragas(rows))
    else:
        result.update({"faithfulness": None, "answer_relevancy": None, "context_precision": None})

    return result


def main():
    ap = argparse.ArgumentParser(description="Evalúa una configuración del experimento.")
    ap.add_argument("--gt", required=True, help="Ruta a ground_truth.json")
    ap.add_argument("--model", required=True)
    ap.add_argument("--mode", required=True, choices=["bm25", "vector", "hybrid"])
    ap.add_argument("--k", type=int, required=True)
    ap.add_argument("--org", type=int, default=None, help="organization_id (opcional)")
    ap.add_argument("--ragas", action="store_true", help="Calcular también métricas RAGAS (usa LLM).")
    args = ap.parse_args()

    gt = load_ground_truth(args.gt)
    result = asyncio.run(
        evaluate_config(gt, args.model, args.mode, args.k, args.org, run_ragas=args.ragas)
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
