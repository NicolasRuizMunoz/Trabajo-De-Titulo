#!/usr/bin/env python
"""
Indexa el corpus experimental en OpenSearch, un índice por modelo.

╔══════════════════════════════════════════════════════════════════════════╗
║  EJECUCIÓN MANUAL — fuera del ciclo de desarrollo.                         ║
║  Paso previo a correr los experimentos. Requiere OpenSearch corriendo.     ║
╚══════════════════════════════════════════════════════════════════════════╝

Lee el manifiesto de documentos (ground_truth_docs.json, que produce
ground_truth_generator.py) y, por cada modelo experimental, indexa todos los
chunks en su índice OpenSearch correspondiente.

Punto clave: usa los MISMOS file_id del manifiesto y el MISMO chunking que el
ground truth, así los vector_id ({file_id}:{chunk_index}) coinciden exactamente
con los relevant_chunks del ground_truth.json → las métricas son válidas.

NO depende de S3 ni de MySQL: indexa directo a OpenSearch desde los archivos
locales. Es un atajo deliberado del ambiente experimental.

Registra tiempos de chunking y embedding por modelo (parte de las métricas de
tiempo de cómputo del estudio).

Uso:
  # Indexa el corpus en los 4 modelos:
  python evaluation/index_corpus.py --manifest evaluation/ground_truth_docs.json

  # Solo un modelo:
  python evaluation/index_corpus.py --manifest gt_docs.json \
      --models intfloat/multilingual-e5-base
"""
import argparse
import json
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services.chunking import chunk_text  # noqa: E402
from app.services import file_processing_service as fps  # noqa: E402
from app.services.embedding.factory import get_embedder, list_experimental_models  # noqa: E402
from app.services.vector_store_opensearch import OpenSearchStore, model_to_index  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
LOGGER = logging.getLogger("index_corpus")


def extract_text(path: str) -> str:
    _, ext = os.path.splitext(path)
    ext = ext.lower().lstrip(".")
    extractor = fps._EXTRACTORS.get(ext)
    if extractor is None:
        raise ValueError(f"Formato no soportado: .{ext}")
    return fps._clean_and_normalize_text(extractor(path))


def index_for_model(manifest, model_name: str, organization_id: int, recreate: bool) -> dict:
    """Indexa todo el corpus para un modelo. Devuelve métricas de tiempo."""
    embedder = get_embedder(model_name)
    store = OpenSearchStore(index_name=model_to_index(model_name), dim=embedder.dim)
    store.create_index(recreate=recreate)

    total_chunks = 0
    total_chunk_ms = 0.0
    total_embed_ms = 0.0

    for doc in manifest:
        path = doc["path"]
        file_id = doc["file_id"]
        if not os.path.exists(path):
            LOGGER.warning(f"No existe {path} — se omite (file_id={file_id})")
            continue
        try:
            text = extract_text(path)
        except Exception as e:
            LOGGER.warning(f"No se pudo extraer {path}: {e}")
            continue

        t0 = time.perf_counter()
        chunks = chunk_text(text)
        total_chunk_ms += (time.perf_counter() - t0) * 1000.0
        if not chunks:
            continue

        t0 = time.perf_counter()
        vectors = embedder.embed_passages(chunks)
        total_embed_ms += (time.perf_counter() - t0) * 1000.0

        os_docs = []
        for i, (chunk, vec) in enumerate(zip(chunks, vectors)):
            os_docs.append({
                "vector_id": f"{file_id}:{i}",
                "content_text": chunk,
                "embedding": vec.tolist(),
                "file_id": file_id,
                "organization_id": organization_id,
                "chunk_index": i,
                "s3_key_processed": None,
            })
        store.add_chunks(os_docs)
        total_chunks += len(chunks)

    LOGGER.info(
        f"[{model_name}] {total_chunks} chunks → {store.index_name} "
        f"(chunk={total_chunk_ms:.1f}ms, embed={total_embed_ms:.1f}ms)"
    )
    return {
        "model": model_name,
        "index": store.index_name,
        "n_chunks": total_chunks,
        "chunk_time_ms": total_chunk_ms,
        "embed_time_ms": total_embed_ms,
    }


def main():
    ap = argparse.ArgumentParser(description="Indexa el corpus en OpenSearch por modelo.")
    ap.add_argument("--manifest", required=True, help="ground_truth_docs.json (file_id ↔ path).")
    ap.add_argument("--models", nargs="*", default=None, help="Default: los 4 del registry.")
    ap.add_argument("--org", type=int, default=1, help="organization_id a asignar (default 1).")
    ap.add_argument("--recreate", action="store_true", help="Recrear índices desde cero.")
    ap.add_argument("--report", default="evaluation/results/indexing_times.json")
    args = ap.parse_args()

    with open(args.manifest, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    models = args.models or list_experimental_models()
    LOGGER.info(f"Indexando {len(manifest)} docs en {len(models)} modelo(s).")

    report = []
    for model in models:
        report.append(index_for_model(manifest, model, args.org, args.recreate))

    os.makedirs(os.path.dirname(args.report) or ".", exist_ok=True)
    with open(args.report, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    LOGGER.info(f"✓ Tiempos de indexación → {args.report}")


if __name__ == "__main__":
    main()
