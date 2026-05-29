"""
Pipeline de ingestión para el RAG experimental.

Por cada archivo:
  1. Descarga el texto procesado (local o S3).
  2. Chunkea con tokens reales (200/40 — variable controlada).
  3. Genera embeddings con el modelo activo (EMBED_MODEL).
  4. Indexa en OpenSearch (índice por modelo: {prefix}_{slug}).
  5. Persiste los chunks en MySQL (document_chunks) para trazabilidad.

Registra tiempos de chunking y embedding (devueltos en el resultado) para las
métricas de tiempo de cómputo del experimento.
"""
import os
import time
import logging
from typing import List, Dict

from sqlalchemy.orm import Session

from app.services import file_service, s3_service
from app.services.chunking import chunk_text
from app.services.embedding.factory import get_embedder
from app.services.vector_store_opensearch import OpenSearchStore, model_to_index
from app.models.document_chunk import DocumentChunk
from app.config import PROCESSED_DIR, EMBED_MODEL

LOGGER = logging.getLogger(__name__)


def _ensure_local_txt(fe) -> str:
    base = f"{fe.organization_id}__{fe.original_filename}"
    txt_name = os.path.splitext(base)[0] + ".txt"
    local_txt = os.path.join(PROCESSED_DIR, txt_name)
    if os.path.exists(local_txt):
        return local_txt
    if not fe.s3_key_processed:
        raise FileNotFoundError("No s3_key_processed for this file")
    os.makedirs(PROCESSED_DIR, exist_ok=True)
    out_path = os.path.join(PROCESSED_DIR, os.path.basename(fe.s3_key_processed).split("/")[-1])
    if not s3_service.download_file(fe.s3_key_processed, out_path):
        raise IOError(f"Could not download {fe.s3_key_processed} from S3")
    return out_path


def index_file(db: Session, file_id: int, model_name: str = None) -> Dict:
    """Chunkea, embebe e indexa un archivo en OpenSearch + MySQL.

    model_name permite forzar un modelo concreto (para run_experiments);
    por defecto usa EMBED_MODEL.

    Devuelve métricas: {n_chunks, chunk_time_ms, embed_time_ms, index_name}.
    """
    model_name = model_name or EMBED_MODEL
    fe = file_service.get_file_by_id_raw(db, file_id)
    if not fe:
        raise ValueError(f"FileEntry {file_id} not found")

    local_txt = _ensure_local_txt(fe)
    with open(local_txt, "r", encoding="utf-8") as f:
        text = f.read().strip()
    if not text:
        LOGGER.warning(f"[INDEX] Texto vacío para file_id={file_id}")
        return {"n_chunks": 0, "chunk_time_ms": 0.0, "embed_time_ms": 0.0, "index_name": None}

    # 1. Chunking (con tiempo)
    t0 = time.perf_counter()
    chunks = chunk_text(text)
    chunk_time_ms = (time.perf_counter() - t0) * 1000.0
    if not chunks:
        return {"n_chunks": 0, "chunk_time_ms": chunk_time_ms, "embed_time_ms": 0.0, "index_name": None}

    # 2. Embeddings (con tiempo)
    embedder = get_embedder(model_name)
    t0 = time.perf_counter()
    vectors = embedder.embed_passages(chunks)
    embed_time_ms = (time.perf_counter() - t0) * 1000.0

    # 3. Indexar en OpenSearch
    index_name = model_to_index(model_name)
    store = OpenSearchStore(index_name=index_name, dim=embedder.dim)
    store.create_index(recreate=False)

    os_docs: List[Dict] = []
    for i, (chunk, vec) in enumerate(zip(chunks, vectors)):
        vector_id = f"{fe.id}:{i}"
        os_docs.append({
            "vector_id": vector_id,
            "content_text": chunk,
            "embedding": vec.tolist(),
            "file_id": fe.id,
            "organization_id": fe.organization_id,
            "chunk_index": i,
            "s3_key_processed": fe.s3_key_processed,
        })
    store.add_chunks(os_docs)

    # 4. Persistir en MySQL para trazabilidad (idempotente: borrar + reinsertar)
    db.query(DocumentChunk).filter(
        DocumentChunk.file_entry_id == fe.id
    ).delete(synchronize_session=False)
    for i, chunk in enumerate(chunks):
        dc = DocumentChunk(
            vector_id=f"{fe.id}:{i}",
            file_entry_id=fe.id,
            organization_id=fe.organization_id,
            content_text=chunk[:2000],
            metadata_json={
                "file_id": fe.id,
                "organization_id": fe.organization_id,
                "chunk_index": i,
                "content_preview": chunk[:300],
                "s3_key_processed": fe.s3_key_processed,
                "model": model_name,
            },
        )
        db.add(dc)
    db.commit()

    LOGGER.info(
        f"[INDEX] file_id={file_id} model={model_name} -> {len(chunks)} chunks "
        f"(chunk={chunk_time_ms:.1f}ms, embed={embed_time_ms:.1f}ms, index={index_name})"
    )
    return {
        "n_chunks": len(chunks),
        "chunk_time_ms": chunk_time_ms,
        "embed_time_ms": embed_time_ms,
        "index_name": index_name,
    }


def rebuild_org_index(db: Session, organization_id: int, model_name: str = None) -> Dict:
    """Reindexa todos los archivos de una organización para un modelo dado.

    Borra los chunks de la org en OpenSearch y los regenera. Devuelve métricas
    agregadas.
    """
    model_name = model_name or EMBED_MODEL
    files = file_service.get_files_by_organization(db, organization_id)

    # Borrar chunks previos de esta org en el índice del modelo.
    embedder = get_embedder(model_name)
    index_name = model_to_index(model_name)
    store = OpenSearchStore(index_name=index_name, dim=embedder.dim)
    store.create_index(recreate=False)
    store.delete_org(organization_id)

    total_chunks = 0
    total_chunk_ms = 0.0
    total_embed_ms = 0.0
    for fe in files:
        try:
            res = index_file(db, fe.id, model_name=model_name)
            total_chunks += res["n_chunks"]
            total_chunk_ms += res["chunk_time_ms"]
            total_embed_ms += res["embed_time_ms"]
        except Exception as e:
            LOGGER.warning(f"[INDEX] Falló file_id={fe.id}: {e}")

    LOGGER.info(
        f"[INDEX] rebuild org={organization_id} model={model_name} -> "
        f"{total_chunks} chunks en {len(files)} archivos"
    )
    return {
        "n_files": len(files),
        "n_chunks": total_chunks,
        "chunk_time_ms": total_chunk_ms,
        "embed_time_ms": total_embed_ms,
        "index_name": index_name,
    }


def delete_file_chunks(db: Session, file_id: int, organization_id: int, model_name: str = None) -> int:
    """Borra los chunks de un archivo en MySQL y en OpenSearch."""
    model_name = model_name or EMBED_MODEL
    n = db.query(DocumentChunk).filter(
        DocumentChunk.organization_id == organization_id,
        DocumentChunk.file_entry_id == file_id,
    ).delete(synchronize_session=False)
    db.commit()

    # Borrar también del índice OpenSearch (por vector_id prefix file_id:*).
    try:
        embedder = get_embedder(model_name)
        store = OpenSearchStore(index_name=model_to_index(model_name), dim=embedder.dim)
        if store.client.indices.exists(index=store.index_name):
            store.client.delete_by_query(
                index=store.index_name,
                body={"query": {"term": {"file_id": file_id}}},
                refresh=True,
            )
    except Exception as e:
        LOGGER.warning(f"[INDEX] No se pudo borrar de OpenSearch file_id={file_id}: {e}")

    LOGGER.info(f"[INDEX] Borrados {n} chunks (MySQL) para file_id={file_id}")
    return n
