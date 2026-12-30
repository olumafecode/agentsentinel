# RAG explanation service

Explains a decision after the gateway has made and enforced it. The service retrieves the sections of the bank's policy documents that bear on the decision, asks a language model to explain the decision from them, and checks that every section the explanation cites was retrieved. When the explanation cannot be trusted, or there is none, it answers with a fixed fallback instead. An explanation never changes the decision it explains (ADR-004).

| | |
|---|---|
| First built in | Sprint 2 |
| Stories | US-06a (US-06a.2 ingestion, US-06a.3 the service, US-06a.4 citation checks), called by the gateway from US-06a.5 |
| Requirements | FR-12, FR-13; NFR-02, NFR-07, NFR-08 |
| Decision records | [ADR-004](../../docs/adr/ADR-004-rag-explains-after-decision.md), [ADR-005](../../docs/adr/ADR-005-postgresql-pgvector.md), [ADR-007](../../docs/adr/ADR-007-external-llm-adapter.md), [ADR-019](../../docs/adr/ADR-019-explanation-service.md) |

## What is in it

| Path | Contents |
|---|---|
| `src/rag_service/corpus.py` | Reads `data/policy-documents` into one passage per section, refuses a document out of format, and reads the README's table of supporting sections for the fallback |
| `src/rag_service/embeddings.py` | bge-small through fastembed, and the hash stand-in used by the tests |
| `src/rag_service/index.py` | The vector search, in PostgreSQL with pgvector or in memory, and `ingest`, which stores the sections |
| `src/rag_service/lexical.py` | The BM25 keyword index |
| `src/rag_service/retrieval.py` | The query built from a decision, and the fusion of the two rankings |
| `src/rag_service/prompts.py` | What the language model is told |
| `src/rag_service/llm.py` | The OpenAI-compatible client (Groq by default) and the mock |
| `src/rag_service/citations.py` | Tidies an explanation and checks its citations |
| `src/rag_service/explain.py` | Puts it together, with the fallback |
| `src/rag_service/migrate.py`, `migrations/` | Creates the `rag` schema and the `rag_service` role |
| `src/rag_service/main.py` | The HTTP service |
| `src/rag_service/__main__.py` | The `migrate`, `ingest`, `setup` and `download-model` commands |

## Endpoints

| Method and path | What it does |
|---|---|
| `POST /v1/explain` | Explains one decision |
| `GET /healthz` | Liveness: the process is up |
| `GET /readyz` | Readiness: the stored policy sections are the packaged ones, embedded with the configured model. Also reports the language model, which readiness does not depend on |
| `GET /docs` | Interactive API documentation |

`POST /v1/explain` needs `RAG_SERVICE_KEY` in the `X-Service-Key` header, and only the gateway has it: on Render every service has a public address, and this one holds the language model provider's key (US-11a, ADR-009). Without the key, or with a wrong one, the answer is HTTP 401 with `missing_service_key` or `invalid_service_key`. The health checks and `/docs` need no key. In Docker Compose the service also publishes no port, so only services in the stack can reach it, and only the gateway calls it (ADR-019).

## Explaining a decision

The body is an `ExplainRequest` from `libs/sentinel-contracts`: the decision, its reason codes with the most important first, the decision's own sentence, the sentence of every check that objected, and the tool and task.

```json
{
  "correlation_id": "3f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e",
  "decision": "HUMAN_REVIEW",
  "reason_codes": ["REFUND_OVER_LIMIT"],
  "summary": "Refunds above 200.00 USD need a person's approval.",
  "findings": ["Refunds above 200.00 USD need a person's approval."],
  "tool_name": "issue_refund",
  "task_type": "refund_request"
}
```

The answer is an `Explanation`. `evidence` is the `ExplanationEvidence` the gateway stores; `source` says whether the language model wrote it (`llm`) or it is the fallback, and `retrieved` lists the sections found for the decision, best match first. Without `GROQ_API_KEY` the answer is the fallback:

```json
{
  "evidence": {
    "correlation_id": "3f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e",
    "plain_english_reason": "The action was held for a person's approval. Refunds above 200.00 USD need a person's approval. The policy sections behind this decision are RAP-3.3 and RAP-4.1.",
    "evidence_ids": ["RAP-3.3", "RAP-4.1"],
    "provider_model_version": "fallback-1.0",
    "generated_at": "2026-11-29T15:00:02Z"
  },
  "source": "fallback",
  "fallback_reason": "llm_not_configured",
  "retrieved": ["RAP-6.2", "RAP-3.2", "RAP-6.3", "RAP-4.1", "RAP-3.3"],
  "corpus_sha256": "535fda05900e80540785a1b1b799922abd0da5c71befc772179a9dd74f895c06"
}
```

This one came from the hash stand-in, so bge-small may retrieve other sections. With a key, `source` is `llm`, `fallback_reason` is empty, `provider_model_version` is `groq/openai/gpt-oss-20b`, and `evidence_ids` are the sections the model cited, all of them among `retrieved`.

How an explanation is made:

1. The query is the decision in words, its reason codes, its sentences, the tool and the task. The sections are ranked by vector similarity and by BM25, and the two rankings are fused with reciprocal rank fusion. The best five are retrieved. The table of supporting sections in `data/policy-documents/README.md` is not used here, so that the citation sample of NFR-07 measures what retrieval finds.
2. The language model is given the decision and the five sections, and told to explain the decision from them in two to four sentences, citing each section it relies on as `[RAP-3.3]`.
3. Every section ID in the text counts as a citation, after a non-breaking hyphen or other dash in an ID is written as a plain hyphen. An explanation that cites none, or cites a section that was not retrieved, is rejected whole. The service logs the sections it cited and those retrieved, not its text.
4. The fallback is used whenever there is no trustworthy explanation. It states the decision and its sentence, and cites the sections the table of supporting sections names for the reason codes. `fallback_reason` says why it was used:

| `fallback_reason` | When |
|---|---|
| `llm_not_configured` | No `GROQ_API_KEY` is set |
| `llm_unavailable` | The language model failed, timed out after 8 seconds, was rate limited or answered with no text |
| `retrieval_unavailable` | The policy sections could not be searched, such as while the database is down |
| `no_citation` | The explanation cited no section |
| `citation_not_retrieved` | The explanation cited a section that was not retrieved for it |

Whatever fails inside the service, a valid request gets an explanation. Only a body that is not a decision to explain is refused, in the same form as the risk engine's errors:

| Status | Code | When |
|---|---|---|
| 400 | `invalid_json` | The body is not JSON |
| 413 | `body_too_large` | The body is larger than 64 KB |
| 422 | `invalid_request` | The body is not a valid `ExplainRequest`, or asks to explain an action allowed within policy; the message names the fields |

## The language model

By default the service calls `openai/gpt-oss-20b` on Groq's free plan, which needs no card. Create a key at console.groq.com, put it in `.env` as `GROQ_API_KEY`, and restart the service; `/readyz` then reports `"llm": "groq/openai/gpt-oss-20b"`. The key stays in `.env`, which git ignores.

On 23 December 2026 the free plan allowed each model 10 requests and 8,000 tokens a minute, and 100 requests and 200,000 tokens a day. That is less than when ADR-019 was written. A prompt is about 800 to 1,000 tokens, so expect a handful of explanations a minute and at most a hundred a day; past that, Groq refuses the request and the fallback is used. Requests are not retried (ADR-019).

`RAG_LLM_PROVIDER=mock` uses the mock instead, which needs no network: it states the decision and cites the best section retrieved. Any other OpenAI-compatible provider needs only `RAG_LLM_BASE_URL`, `RAG_LLM_MODEL` and its key in `GROQ_API_KEY`; set `RAG_LLM_REASONING_EFFORT` to empty for a model that does not reason.

## Run it

From the repository root, after `py -m pip install -r requirements-dev.txt`:

```
py -m pip install --no-deps -e libs/sentinel-contracts -e libs/sentinel-telemetry -e services/rag-service
py -m rag_service download-model
$env:RAG_SERVICE_KEY = "<a key of at least 32 characters>"
py -m uvicorn rag_service.main:create_app --factory --port 8003
```

`download-model` fetches bge-small (about 67 MB) into the model cache once. Without `RAG_DATABASE_URL` the sections are searched in memory, so no database is needed. Then open http://localhost:8003/docs.

| Setting | Default | Meaning |
|---|---|---|
| `RAG_SERVICE_KEY` | none: the HTTP service does not start without it | The key the gateway sends in `X-Service-Key`, at least 32 characters. The setup command does not need it. Docker Compose and Kubernetes take it from `.env` |
| `RAG_POLICY_DIR` | the repository's `data/policy-documents` | Folder with the policy documents and their README |
| `RAG_DATABASE_URL` | empty: search in memory | PostgreSQL with the `rag` schema, connecting as `rag_service` |
| `RAG_EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | Embedding model, or `hash` for the stand-in |
| `RAG_MODEL_CACHE_DIR` | `~/.cache/agentsentinel/fastembed` | Where the embedding model is kept |
| `RAG_EMBEDDING_THREADS` | `1` | Threads for the embedding model, 1 to 16 |
| `RAG_LLM_PROVIDER` | `groq` | `groq` for an OpenAI-compatible provider, or `mock` |
| `GROQ_API_KEY` | empty: every explanation is the fallback | The provider's key |
| `RAG_LLM_BASE_URL` | `https://api.groq.com/openai/v1` | The provider's API |
| `RAG_LLM_MODEL` | `openai/gpt-oss-20b` | The model |
| `RAG_LLM_TIMEOUT_SECONDS` | `8` | How long to wait for the model, at most 30 |
| `RAG_LLM_MAX_TOKENS` | `1024` | Most tokens the model may produce, its reasoning included; 64 to 8192 |
| `RAG_LLM_REASONING_EFFORT` | `low` | `low`, `medium` or `high`, or empty for a model that does not reason |
| `RAG_TOP_K` | `5` | Sections retrieved for each decision, 1 to 20 |

## Storing the sections in PostgreSQL

```
py -m rag_service migrate    # create or update the rag schema and the rag_service role
py -m rag_service ingest     # store the sections and their embeddings
py -m rag_service setup      # both
```

`migrate` needs `RAG_ADMIN_DATABASE_URL`, an account that may create schemas, roles and the `vector` extension, and `RAG_DB_PASSWORD`, the service role's password, at least 16 characters. It need not be a superuser: an account that may create roles, such as Render's default user, can run it again and again. A role that exists only has its password set, and `migrate` stops if the role has a right it must not have, such as SUPERUSER or CREATEDB (ADR-027). `ingest` needs `RAG_DATABASE_URL`. Both are safe to run again: `migrate` applies only what is missing, and `ingest` changes nothing when the stored sections are already the packaged corpus embedded with the configured model. When the documents or the model change, `ingest` replaces what was stored, and the service is not ready until it has.

## In Docker

`docker compose up --build --wait` builds the image and starts it with the rest of the stack. The one-shot `rag-setup` runs `setup` first, and `rag-service` starts once it has finished. To check it from inside:

```
docker compose exec rag-service python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8003/readyz').read())"
```

The image downloads the embedding model while it is built and never at start. On a machine that cannot reach the download, build with the stand-in instead:

```
docker compose build --build-arg RAG_EMBEDDING_MODEL=hash rag-setup
```

Building again without the argument goes back to bge-small, and the next `rag-setup` stores the sections again with it.

## Tests

From the repository root: `py -m pytest services/rag-service -q`. Every test runs with the hash stand-in and a scripted or mock language model, so none downloads a model or calls a provider. The PostgreSQL tests need `AUDIT_TEST_DATABASE_URL`, as for the audit trail, and are skipped without it.

`test_retrieval.py` fails if fewer than 90% of 23 realistic decisions find a section the table of supporting sections names for them among the five retrieved. To run it with the real model, in PowerShell:

```
$env:RAG_TEST_EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
py -m pytest services/rag-service/tests/test_retrieval.py -q
Remove-Item Env:RAG_TEST_EMBEDDING_MODEL
```

## Credits

The embedding, keyword search, rank fusion, Groq client and prompt rules are adapted from the Veridane Policy Assistant ([olumafecode/AI_Engr_RAG_Prjt](https://github.com/olumafecode/AI_Engr_RAG_Prjt)), the Scrum Master's AI Engineering course project, which answers questions about the same fictional bank's policies. Each adapted module names the file it came from. Here pgvector replaces Chroma and FastAPI replaces Flask, each policy section is one passage, and explanations are checked against the sections retrieved, with a fallback when they fail.
