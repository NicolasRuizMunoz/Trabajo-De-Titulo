# Plan de Implementación — Pipeline RAG Experimental

> **Este archivo es la fuente de verdad del progreso.**
> Cada ítem se marca `[x]` al completarse. Al final del documento hay una sección
> **ESTADO ACTUAL / RETOMAR AQUÍ** que se actualiza con lo último hecho y lo
> próximo que sigue, para poder continuar tras cerrar una ventana de trabajo.

---

## Objetivo

Implementar todos los elementos técnicos pendientes para poder ejecutar las
**36 configuraciones experimentales** (4 modelos × 3 modos de búsqueda × 3 valores de k)
y registrar logs de métricas de:
- **Tiempo de cómputo** (procesamiento de archivos, embedding, retrieval, generación)
- **Recuperación** (Recall@k, Hit Rate@k, MRR, nDCG@k)
- **Generación** (RAGAS: Faithfulness, Answer Relevance, Context Precision)

---

## Decisiones confirmadas

| Tema | Decisión |
|---|---|
| **Ground truth** | Generación sintética con GPT. Script recibe los archivos que componen la base, los chunkea y genera 2-3 preguntas por chunk. Output JSON editable manualmente. |
| **RAGAS** | Librería de evaluación que usa un LLM como juez para medir calidad de la respuesta generada (faithfulness, answer relevance, context precision). Complementa las métricas de recuperación (que son matemáticas/deterministas). |
| **OpenSearch** | Vía Docker, local, para experimentación. |
| **Ambiente** | Completamente separado del ambiente productivo. Se reusan los servicios e interactúa por endpoints existentes, pero sin limitarse por restricciones de producción. |
| **Métricas de tiempo** | Registrar tiempo de chunking, embedding, retrieval y generación por experimento. |

---

## Configuraciones experimentales

```
4 modelos × 3 modos × 3 valores de k = 36 configuraciones

Modelos:
  - sentence-transformers/distiluse-base-multilingual-cased-v2
  - sentence-transformers/paraphrase-multilingual-mpnet-base-v2
  - intfloat/multilingual-e5-base
  - BAAI/bge-m3

Modos de búsqueda:  bm25 | vector | hybrid
Valores de k:       3 | 5 | 10
```

---

## Parámetros fijos (variables controladas)

| Parámetro | Valor |
|---|---|
| Chunking | 200 tokens, 40 de overlap |
| Modelo generativo | GPT-4o-mini |
| Índice vectorial | HNSW + similitud coseno |
| Búsqueda léxica | BM25 |
| Búsqueda híbrida | Normalización min-max (BM25 + vectorial) |

---

# BLOQUE F — Infraestructura local (PRIMERO)

- [x] **F1** — `docker-compose.dev.yml` con OpenSearch 2.13 + Dashboards + MySQL 8 local
- [x] **F2** — `.env.dev.example` con toda la config experimental, separada de producción
- [x] **F3** — Verificado: OpenSearch green, índice KNN/HNSW creado + búsqueda KNN OK, índice borrado. MySQL healthy con DB `labfin`.

**Procedimiento:**
1. Crear `docker-compose.dev.yml` en la raíz con servicios `opensearch` (puerto 9200) y `mysql` (puerto 3306).
2. Deshabilitar seguridad de OpenSearch para dev (`DISABLE_SECURITY_PLUGIN=true`).
3. Levantar con `docker compose -f docker-compose.dev.yml up -d`.
4. Probar `curl http://localhost:9200` (o `Invoke-RestMethod` en PowerShell).

---

# BLOQUE A — OpenSearch (Vector Store unificado)

- [x] **A1** — `opensearch-py`, `tiktoken`, `sentence-transformers`, `ragas`, `datasets` en `requirements.txt`
- [x] **A2** — Variables OpenSearch + chunking + retrieval en `config.py`
- [x] **A3** — Clase `OpenSearchStore` en `services/vector_store_opensearch.py`
- [x] **A4** — `create_index()` con mapping dual: `content_text` (BM25, analizador español) + `embedding` (HNSW coseno, engine lucene)
- [x] **A5** — `add_chunks()` (bulk indexing idempotente por `vector_id`)
- [x] **A6** — `search_bm25()`
- [x] **A7** — `search_vector()` (knn HNSW, con filtro por org)
- [x] **A8** — `search_hybrid()` con normalización min-max + fusión ponderada (alpha)
- [x] **A9** — `delete_index()` / `delete_org()` / `count()`

**Procedimiento:**
1. El índice debe contener AMBOS campos para que los 3 modos operen sobre el mismo índice.
2. Mapping `embedding`: `type: knn_vector`, `dimension: <dim del modelo>`, `method: hnsw`, `space_type: cosinesimil`.
3. El modo se elige por el tipo de query, NO por índices separados.
4. La dimensión del índice depende del modelo → un índice por modelo experimental (ej. `eval_distiluse`, `eval_e5`, etc.).

---

# BLOQUE B — Modelos de embedding

- [x] **B1** — `MODEL_REGISTRY` con los 4 modelos en `factory.py`; cache por nombre (permite cambiar de modelo en el mismo proceso)
- [x] **B2** — Prefijos configurables por modelo (`query_prefix`/`passage_prefix`); e5 con `query:`/`passage:`, resto sin prefijo. `SentenceTransformerEmbedder` generalizado.
- [x] **B3** — `EMBED_MODEL` documentada en `config.py` + `.env.dev.example`; `list_experimental_models()` para el runner
- [x] **B4** — `expected_dim` en registry (512/768/768/1024); dim real se valida al cargar el modelo

**Procedimiento:**
1. El factory ya existe — extender la lógica de prefijos.
2. `use_e5_prefix` actual solo cubre e5. Generalizar a una tabla de config por modelo.
3. La dimensión la reporta el propio modelo al cargar (`probe.shape[1]`).

---

# BLOQUE C — Pipeline de ingestión

- [x] **C1** — Módulo `chunking.py` con tiktoken (cl100k_base), 200/40 tokens reales. Reutilizable en ingestión y ground truth.
- [x] **C2** — `index_file()` reactiva embeddings → indexa en OpenSearch (índice por modelo)
- [x] **C3** — Persiste chunks en MySQL `document_chunks` con `vector_id={file_id}:{i}` consistente
- [x] **C4** — `rebuild_org_index()` funcional: borra org + reindexa todos los archivos para un modelo
- [x] **C5** — `index_file()` devuelve dict con `chunk_time_ms` y `embed_time_ms`. Llamador en `file.py` ajustado.

**Procedimiento:**
1. Usar un tokenizer real (tiktoken o el del modelo) para contar tokens, no `text.split()`.
2. `index_service.py` actualmente tiene embeddings desactivados — reactivar usando `OpenSearchStore` en lugar de FAISS.
3. `vector_id` formato `{file_id}:{chunk_index}` (ya existe ese formato).

---

# BLOQUE D — Estrategia de recuperación (retrieval)

- [x] **D1** — `RetrievalStrategy` en `services/rag/retrieval.py`
- [x] **D2** — Recibe `query`, `mode` (bm25/vector/hybrid), `k`, `model_name` → chunks ordenados
- [x] **D3** — Fallback a documento completo (umbral de dominancia de file_id en top-k, baja doc de S3)
- [x] **D4** — `rag_service.rag_query()` orquesta retrieval + generación con tiempos; `generate_answer()` retrocompatible. Chat productivo NO se rompió.
- [x] **D5** — `retrieval_time_ms` y `generation_time_ms` registrados en `rag_query()`

**Procedimiento:**
1. La estrategia se sitúa entre el motor de búsqueda y el generador.
2. `mode` y `k` son parámetros en tiempo de query (no requieren reindexar).
3. El umbral de dominancia para el fallback de documento completo es configurable.

---

# BLOQUE E — Pipeline de evaluación experimental (INFRAESTRUCTURA)

> **IMPORTANTE**: Todo está DESARROLLADO por mí. La generación de ground truth,
> ejecución de pruebas y evaluación real ocurren FUERA de este ciclo (posterior).

- [x] **E1** — `evaluation/ground_truth_generator.py` — completo. `--input`/`--manifest`, chunkea con `app.services.chunking`, GPT genera N preguntas/chunk, escribe `ground_truth.json` + `ground_truth_docs.json` (manifiesto file_id↔path).

- [x] **E2** — Formato GT: `{query_id, query, relevant_chunks[], source_doc, file_id, chunk_text}`

- [x] **E3** — `evaluation/evaluator.py` — evalúa una config (modelo, modo, k) vía `rag_query`. Métricas + tiempos + RAGAS opcional.

- [x] **E4** — **Recall@k** (`evaluation/metrics.py`)

- [x] **E5** — **Hit Rate@k** (`evaluation/metrics.py`)

- [x] **E6** — **MRR** (`evaluation/metrics.py`)

- [x] **E7** — **nDCG@k** binario (`evaluation/metrics.py`)

- [x] **E8** — **RAGAS** en evaluator (faithfulness, answer_relevancy, context_precision); degrada con warning si no está instalado.

- [x] **E9** — Tiempos: retrieval+generación por query (evaluator); chunking+embedding (index_corpus → `results/indexing_times.json`).

- [x] **E10** — `evaluation/run_experiments.py` — loop 36 configs, CSV incremental con flush por config. + `evaluation/index_corpus.py` (paso previo: indexa corpus por modelo).

- [x] **E11** — `evaluation/results/` creado. CSV con todas las columnas (config + métricas + tiempos + timestamp).

- [x] **E12** — `evaluation/README.md` con flujo completo de 3 pasos y tabla de métricas.

- [x] **E-VERIF** — Imagen backend construida (Python 3.11, sin conflictos de deps). Backend arranca (health OK, tablas creadas). TODOS los módulos importan dentro del contenedor: vector_store, factory (4 modelos), chunking, index_service, retrieval, rag_service, evaluation/*, RAGAS 0.1.9 + PyTorch 2.12.0, y conexión real a OpenSearch 2.13.0. Métricas validadas con caso conocido.

**Procedimiento de desarrollo (este ciclo):**
1. Implementar `ground_truth_generator.py` con CLI completa.
2. Implementar `evaluator.py` con todas las métricas (recuperación + RAGAS + tiempos).
3. Implementar `run_experiments.py` con el loop de 36 configs.
4. Documentar todo en `evaluation/README.md`.

**Procedimiento de ejecución (próximo ciclo, fuera de este plan):**
1. Ejecutar `ground_truth_generator.py` manualmente con tus documentos.
2. Revisar/editar el JSON generado.
3. Ejecutar `run_experiments.py` para generar resultados.
4. Analizar resultados y escribir conclusions en la tesis.

**Conclusión**: Al terminar este ciclo, tendrás **todos los scripts listos y funcionales**,
sin haber ejecutado nada aún. Los scripts pueden ser ejecutados inmediatamente después o
semanas después — solo necesitan el pipeline (F-D) funcional.

---

## Orden de implementación

```
F (infra) → A (opensearch store) → B (embeddings) → C (ingestión)
  → D (retrieval) → E (evaluación)
```

---

## Dependencias nuevas a instalar

```
opensearch-py
tiktoken          # conteo real de tokens para chunking
ragas             # evaluación de generación
datasets          # requerido por ragas
sentence-transformers   # (verificar si ya está; los 4 modelos lo usan)
```

---

# ════════════════════════════════════════════════════════════
# ESTADO ACTUAL / RETOMAR AQUÍ
# ════════════════════════════════════════════════════════════

> **Esta sección se actualiza al final de cada sesión de trabajo.**
> Cuando queden pocos créditos (3-5%), gastarlos en dejar aquí EXACTAMENTE
> qué fue lo último que se hizo y qué sigue.

**Última actualización:** 2026-05-28 (TODO el desarrollo completado y verificado)

**Estado global:** ✅ COMPLETO. Bloques F/A/B/C/D/E + E-VERIF. Listo para ejecución manual.

**Último ítem completado:** E-VERIF — backend construido y todos los módulos
importan dentro del contenedor; OpenSearch + RAGAS + métricas verificados.

**Próximo paso concreto (EJECUCIÓN MANUAL — fuera de este ciclo de desarrollo):**
1. Poner `OPENAI_API_KEY` en `backend/monolith/.env`.
2. Elegir el corpus de documentos.
3. Seguir los 3 pasos de `evaluation/README.md`:
   - Paso 1: `ground_truth_generator.py` (genera GT) → revisar el JSON.
   - Paso 2: `index_corpus.py` (indexa en los 4 modelos; descarga ~varios GB).
   - Paso 3: `run_experiments.py [--ragas]` → `results/experiments.csv`.

**Notas / contexto para retomar:**
- DECISIÓN: el backend corre DENTRO de Docker (Python 3.11). El sistema tiene
  Python 3.14 donde torch/sentence-transformers/ragas no instalan. Por eso se
  agregó el servicio `backend` a `docker-compose.dev.yml` con código montado.
- `.env` creado en `backend/monolith/` desde `.env.dev.example`. Hosts apuntan a
  nombres de servicio Docker (`mysql`, `opensearch`), NO localhost.
- OpenSearch + MySQL YA corren y verificados (F3). El contenedor `backend` aún
  no se ha construido.
- Claves OpenAI/AWS en `.env` están VACÍAS — llenar antes de ejecutar generación
  real (E necesita OPENAI_API_KEY para ground truth y RAGAS).
- Reutilizar `app.services.chunking.chunk_text` en E1 para que los chunk IDs del
  ground truth coincidan con los indexados.
- `rag_query(generate=False)` permite medir solo recuperación sin gastar LLM.
- Modelos: `factory.list_experimental_models()` devuelve los 4.
- IMPORTANTE: la EJECUCIÓN real (generar GT, correr 36 configs) va FUERA de este
  ciclo. Aquí solo se desarrollan los scripts, sin ejecutarlos sobre datos.
