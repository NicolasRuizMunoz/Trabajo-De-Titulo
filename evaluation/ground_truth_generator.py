#!/usr/bin/env python
"""
Generador de Ground Truth sintético para el pipeline RAG experimental.

╔══════════════════════════════════════════════════════════════════════════╗
║  EJECUCIÓN MANUAL — fuera del ciclo de desarrollo.                         ║
║  Este script está LISTO pero se ejecuta cuando TÚ decidas, apuntando a     ║
║  tus documentos. Requiere OPENAI_API_KEY en el entorno.                    ║
╚══════════════════════════════════════════════════════════════════════════╝

Qué hace:
  1. Lee cada documento (PDF/DOCX/TXT/CSV/XLSX/PPTX) que le indiques.
  2. Lo chunkea con EXACTAMENTE los mismos parámetros que la ingestión
     (app.services.chunking → 200 tokens / 40 overlap). Esto garantiza que los
     chunk IDs del ground truth coincidan con los que se indexan en OpenSearch.
  3. Por cada chunk, pide a GPT que genere N preguntas que ese chunk responde.
  4. Guarda un JSON editable: cada query con su(s) chunk(s) relevante(s).

El JSON resultante es el punto de partida — puedes revisarlo y corregirlo a mano
antes de correr los experimentos.

IMPORTANTE — correspondencia de IDs:
  El generador asigna a cada documento un file_id (por defecto incremental desde
  --start-file-id). Para que el ground truth sirva, esos MISMOS archivos deben
  indexarse en OpenSearch con los MISMOS file_id (ver evaluation/README.md).

Uso:
  python evaluation/ground_truth_generator.py --input docs/licitaciones/
  python evaluation/ground_truth_generator.py --input a.pdf b.pdf --output gt.json
  python evaluation/ground_truth_generator.py --manifest corpus.txt --questions 3
"""
import argparse
import json
import logging
import os
import sys
from typing import List, Dict

# Permite importar app.* cuando se corre dentro del contenedor backend (/app).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services.chunking import chunk_text  # noqa: E402
from app.services import file_processing_service as fps  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
LOGGER = logging.getLogger("gt_generator")

SUPPORTED_EXT = set(fps._EXTRACTORS.keys())


def extract_text(path: str) -> str:
    """Extrae texto de un archivo reusando los extractores del backend."""
    _, ext = os.path.splitext(path)
    ext = ext.lower().lstrip(".")
    extractor = fps._EXTRACTORS.get(ext)
    if extractor is None:
        raise ValueError(f"Formato no soportado: .{ext}")
    raw = extractor(path)
    return fps._clean_and_normalize_text(raw)


def collect_files(inputs: List[str], manifest: str) -> List[str]:
    """Resuelve la lista de archivos desde --input (archivos/carpetas) o --manifest."""
    files: List[str] = []
    if manifest:
        with open(manifest, "r", encoding="utf-8") as f:
            for line in f:
                p = line.strip()
                if p and not p.startswith("#"):
                    files.append(p)
    for item in inputs or []:
        if os.path.isdir(item):
            for root, _, names in os.walk(item):
                for n in names:
                    ext = os.path.splitext(n)[1].lower().lstrip(".")
                    if ext in SUPPORTED_EXT:
                        files.append(os.path.join(root, n))
        elif os.path.isfile(item):
            files.append(item)
        else:
            LOGGER.warning(f"No existe: {item}")
    return files


def generate_questions_for_chunk(client, model: str, chunk: str, n: int) -> List[str]:
    """Pide a GPT n preguntas que el chunk responde. Devuelve lista de strings."""
    system = (
        "Eres un generador de preguntas para evaluar un sistema de recuperación de "
        "información sobre licitaciones. Dado un fragmento de texto, genera preguntas "
        "naturales, específicas y autocontenidas que SE RESPONDAN con ese fragmento. "
        "Responde SOLO con un objeto JSON: {\"questions\": [\"...\", \"...\"]}."
    )
    user = f"Genera exactamente {n} preguntas para este fragmento:\n\n{chunk}"
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        temperature=0.4,
        response_format={"type": "json_object"},
    )
    raw = resp.choices[0].message.content or "{}"
    try:
        data = json.loads(raw)
        qs = data.get("questions", [])
        return [q.strip() for q in qs if isinstance(q, str) and q.strip()][:n]
    except json.JSONDecodeError:
        LOGGER.warning("Respuesta GPT no parseable, se omite el chunk")
        return []


def main():
    ap = argparse.ArgumentParser(description="Genera ground truth sintético con GPT.")
    ap.add_argument("--input", nargs="*", default=[], help="Archivos o carpetas.")
    ap.add_argument("--manifest", default="", help="Archivo de texto con un path por línea.")
    ap.add_argument("--output", default="evaluation/ground_truth.json", help="JSON de salida.")
    ap.add_argument("--questions", type=int, default=2, help="Preguntas por chunk.")
    ap.add_argument("--start-file-id", type=int, default=1, help="file_id inicial (incremental).")
    ap.add_argument("--max-chunks-per-doc", type=int, default=0,
                    help="Límite de chunks por doc (0 = sin límite). Útil para acotar costo.")
    ap.add_argument("--model", default=os.getenv("OPENAI_MODEL", "gpt-4o-mini"))
    args = ap.parse_args()

    api_key = os.getenv("OPENAI_API_KEY", "")
    if not api_key:
        LOGGER.error("Falta OPENAI_API_KEY en el entorno. Abortando.")
        sys.exit(1)

    files = collect_files(args.input, args.manifest)
    if not files:
        LOGGER.error("No se encontraron archivos. Usa --input o --manifest.")
        sys.exit(1)
    LOGGER.info(f"{len(files)} archivo(s) a procesar.")

    from openai import OpenAI
    client = OpenAI(api_key=api_key)

    ground_truth: List[Dict] = []
    doc_manifest: List[Dict] = []
    qid = 1
    file_id = args.start_file_id

    for path in files:
        try:
            text = extract_text(path)
        except Exception as e:
            LOGGER.warning(f"No se pudo extraer {path}: {e}")
            continue

        chunks = chunk_text(text)
        if args.max_chunks_per_doc > 0:
            chunks = chunks[: args.max_chunks_per_doc]
        LOGGER.info(f"[{os.path.basename(path)}] file_id={file_id} → {len(chunks)} chunks")

        doc_manifest.append({
            "file_id": file_id,
            "path": path,
            "filename": os.path.basename(path),
            "n_chunks": len(chunks),
        })

        for idx, chunk in enumerate(chunks):
            chunk_id = f"{file_id}:{idx}"
            questions = generate_questions_for_chunk(client, args.model, chunk, args.questions)
            for q in questions:
                ground_truth.append({
                    "query_id": f"q{qid:05d}",
                    "query": q,
                    "relevant_chunks": [chunk_id],
                    "source_doc": os.path.basename(path),
                    "file_id": file_id,
                    "chunk_text": chunk[:500],
                })
                qid += 1
        file_id += 1

    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(ground_truth, f, ensure_ascii=False, indent=2)

    manifest_path = os.path.splitext(args.output)[0] + "_docs.json"
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(doc_manifest, f, ensure_ascii=False, indent=2)

    LOGGER.info(f"✓ {len(ground_truth)} queries → {args.output}")
    LOGGER.info(f"✓ Manifiesto de documentos (file_id ↔ path) → {manifest_path}")
    LOGGER.info("Revisa/edita el JSON antes de correr los experimentos.")


if __name__ == "__main__":
    main()
