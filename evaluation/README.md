# Pipeline de Evaluación RAG Experimental

Scripts para generar ground truth, indexar el corpus y ejecutar las **36
configuraciones experimentales** (4 modelos × 3 modos × 3 valores de k),
registrando métricas de recuperación, generación (RAGAS) y tiempo de cómputo.

> ⚠️ **Todos estos scripts se ejecutan MANUALMENTE**, fuera del ciclo de
> desarrollo. Están listos para usarse cuando tengas tu corpus y una
> `OPENAI_API_KEY` configurada.

---

## Requisitos previos

1. **Infraestructura levantada**:
   ```powershell
   docker compose -f docker-compose.dev.yml up -d
   ```
   Esto arranca OpenSearch (`:9200`), Dashboards (`:5601`), MySQL (`:3307`) y el
   backend (`:8000`).

2. **`.env` configurado** en `backend/monolith/.env` (copiado de `.env.dev.example`).
   Para generación y RAGAS, completar `OPENAI_API_KEY`.

3. **Los scripts corren DENTRO del contenedor backend** (tiene Python 3.11 +
   todas las dependencias). Prefijo de los comandos:
   ```powershell
   docker exec -it rag-dev-backend python evaluation/<script>.py ...
   ```

---

## Flujo completo (orden de ejecución)

### Paso 1 — Generar ground truth (MANUAL, tú eliges los documentos)

```powershell
docker exec -it rag-dev-backend python evaluation/ground_truth_generator.py `
    --input docs/licitaciones/ `
    --questions 2 `
    --output evaluation/ground_truth.json
```

Produce dos archivos:
- `ground_truth.json` — las queries con sus chunks relevantes.
- `ground_truth_docs.json` — el manifiesto `file_id ↔ path` (lo usa el indexador).

**Revisa y edita `ground_truth.json`** si alguna pregunta generada no sirve.

### Paso 2 — Indexar el corpus en OpenSearch (un índice por modelo)

```powershell
docker exec -it rag-dev-backend python evaluation/index_corpus.py `
    --manifest evaluation/ground_truth_docs.json `
    --recreate
```

Indexa los mismos documentos (con los mismos `file_id` y el mismo chunking) en
los 4 índices. Esto descarga los 4 modelos de embedding la primera vez (varios
GB; quedan cacheados en el volumen `hf_cache`). Registra tiempos de indexación en
`results/indexing_times.json`.

### Paso 3 — Correr los experimentos

Solo métricas de recuperación (rápido, sin costo de LLM):
```powershell
docker exec -it rag-dev-backend python evaluation/run_experiments.py `
    --gt evaluation/ground_truth.json
```

Incluyendo RAGAS (genera respuestas con GPT-4o-mini — más lento, con costo):
```powershell
docker exec -it rag-dev-backend python evaluation/run_experiments.py `
    --gt evaluation/ground_truth.json --ragas
```

Resultados → `results/experiments.csv` (una fila por config).

---

## Scripts

| Script | Qué hace |
|---|---|
| `ground_truth_generator.py` | Genera GT sintético con GPT a partir de tus documentos. |
| `index_corpus.py` | Indexa el corpus en OpenSearch, un índice por modelo. |
| `evaluator.py` | Evalúa **una** config (modelo, modo, k). Útil para depurar. |
| `run_experiments.py` | Itera las 36 configs y escribe el CSV de resultados. |
| `metrics.py` | Métricas de recuperación (Recall@k, Hit Rate@k, MRR, nDCG@k). |

---

## Métricas registradas (en `results/experiments.csv`)

**Recuperación** (deterministas, relevancia binaria):
- `recall_at_k` — fracción de chunks relevantes recuperados en top-k.
- `hit_rate_at_k` — 1 si hay al menos un relevante en top-k.
- `mrr` — Mean Reciprocal Rank.
- `ndcg_at_k` — ganancia acumulada descontada normalizada.

**Tiempo de cómputo**:
- `retrieval_time_ms_avg` — ms promedio por query (recuperación).
- `generation_time_ms_avg` — ms promedio por query (generación LLM).
- Tiempos de chunking/embedding (indexación) → `results/indexing_times.json`.

**Generación** (RAGAS, requiere `--ragas` y `OPENAI_API_KEY`):
- `faithfulness` — qué tan soportada está la respuesta por el contexto.
- `answer_relevancy` — qué tan relevante es la respuesta a la pregunta.
- `context_precision` — precisión del contexto recuperado.

---

## Las 36 configuraciones

```
Modelos (4):
  sentence-transformers/distiluse-base-multilingual-cased-v2   (dim 512)
  sentence-transformers/paraphrase-multilingual-mpnet-base-v2  (dim 768)
  intfloat/multilingual-e5-base                                (dim 768)
  BAAI/bge-m3                                                  (dim 1024)

Modos (3):  bm25 | vector | hybrid
k (3):      3 | 5 | 10

→ 4 × 3 × 3 = 36 filas en experiments.csv
```

---

## Notas

- **Correspondencia de IDs**: el `vector_id` es `{file_id}:{chunk_index}`. El GT
  y la indexación usan el mismo manifiesto y el mismo chunking, así que coinciden.
- **k y reindexado**: cambiar k NO requiere reindexar; es un parámetro de query.
- **Costo**: el Paso 1 hace 1 llamada GPT por chunk; el Paso 3 con `--ragas` hace
  varias llamadas por query. Sin `--ragas`, el Paso 3 no usa LLM.
- **Variables controladas**: chunking 200/40, modelo generativo GPT-4o-mini,
  HNSW+coseno, BM25, híbrido min-max. Definidas en `config.py` / `.env`.
