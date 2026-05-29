#!/usr/bin/env python
"""
Runner de las 36 configuraciones experimentales.

╔══════════════════════════════════════════════════════════════════════════╗
║  EJECUCIÓN MANUAL — fuera del ciclo de desarrollo.                         ║
║  Requiere: índices OpenSearch poblados (uno por modelo) + ground_truth.    ║
╚══════════════════════════════════════════════════════════════════════════╝

Itera:
  4 modelos × 3 modos (bm25, vector, hybrid) × 3 valores de k (3, 5, 10) = 36

Por cada config llama a evaluator.evaluate_config() y escribe una fila en un CSV
acumulativo. El CSV es la fuente de datos para el análisis de la tesis.

NOTA sobre k: para evitar reindexar, se recuperan los chunks con el k máximo una
vez por (modelo, modo) NO es trivial aquí porque cada k cambia el ranking top-k;
por simplicidad y correctitud se ejecuta cada (modelo, modo, k) por separado.

Uso:
  # Todas las configs, solo métricas de recuperación (sin LLM):
  python evaluation/run_experiments.py --gt evaluation/ground_truth.json

  # Incluyendo RAGAS (genera respuestas con GPT — más lento y con costo):
  python evaluation/run_experiments.py --gt evaluation/ground_truth.json --ragas

  # Subconjunto de modelos/k:
  python evaluation/run_experiments.py --gt gt.json --models intfloat/multilingual-e5-base --ks 5
"""
import argparse
import asyncio
import csv
import datetime
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from evaluation.evaluator import load_ground_truth, evaluate_config  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
LOGGER = logging.getLogger("run_experiments")

DEFAULT_MODES = ["bm25", "vector", "hybrid"]
DEFAULT_KS = [3, 5, 10]

CSV_FIELDS = [
    "timestamp", "model", "mode", "k", "n_queries",
    "recall_at_k", "hit_rate_at_k", "mrr", "ndcg_at_k",
    "retrieval_time_ms_avg", "generation_time_ms_avg",
    "faithfulness", "answer_relevancy", "context_precision",
]


def default_models():
    from app.services.embedding.factory import list_experimental_models
    return list_experimental_models()


async def run_all(gt, models, modes, ks, organization_id, run_ragas, out_csv):
    os.makedirs(os.path.dirname(out_csv) or ".", exist_ok=True)
    write_header = not os.path.exists(out_csv)

    with open(out_csv, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if write_header:
            writer.writeheader()

        total = len(models) * len(modes) * len(ks)
        done = 0
        for model in models:
            for mode in modes:
                for k in ks:
                    done += 1
                    LOGGER.info(f"[{done}/{total}] model={model} mode={mode} k={k}")
                    try:
                        row = await evaluate_config(
                            gt, model, mode, k,
                            organization_id=organization_id, run_ragas=run_ragas,
                        )
                        row["timestamp"] = datetime.datetime.now().isoformat(timespec="seconds")
                        writer.writerow({field: row.get(field) for field in CSV_FIELDS})
                        f.flush()  # persistir tras cada config (resiliencia)
                    except Exception as e:
                        LOGGER.error(f"Falló config model={model} mode={mode} k={k}: {e}")

    LOGGER.info(f"✓ Resultados escritos en {out_csv}")


def main():
    ap = argparse.ArgumentParser(description="Corre las 36 configuraciones del experimento.")
    ap.add_argument("--gt", required=True, help="Ruta a ground_truth.json")
    ap.add_argument("--models", nargs="*", default=None, help="Modelos (default: los 4 del registry).")
    ap.add_argument("--modes", nargs="*", default=DEFAULT_MODES)
    ap.add_argument("--ks", nargs="*", type=int, default=DEFAULT_KS)
    ap.add_argument("--org", type=int, default=None, help="organization_id (opcional).")
    ap.add_argument("--ragas", action="store_true", help="Incluir métricas RAGAS (usa LLM).")
    ap.add_argument("--output", default="evaluation/results/experiments.csv")
    args = ap.parse_args()

    gt = load_ground_truth(args.gt)
    models = args.models or default_models()
    LOGGER.info(f"Configs: {len(models)} modelos × {len(args.modes)} modos × {len(args.ks)} k "
                f"= {len(models) * len(args.modes) * len(args.ks)}")

    asyncio.run(run_all(gt, models, args.modes, args.ks, args.org, args.ragas, args.output))


if __name__ == "__main__":
    main()
