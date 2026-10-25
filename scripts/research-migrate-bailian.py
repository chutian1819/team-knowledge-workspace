#!/usr/bin/env python3
"""Privileged, staged PostgreSQL embedding migration for the research deployment.

Uses the running application's production model constructor via its debug API.
No credentials or document text are printed. All new vectors are computed before
one guarded transaction updates derived vectors and publishes the model binding.
This maintenance command needs local Docker/database-owner access; it is not an
application API or a way to grant another workspace access to a knowledge base.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
MODEL = "builtin-bailian-qwen37-embedding"
RERANK = "builtin-bailian-qwen37-rerank"
DIMENSION = 2560


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def private_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix(".partial")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as target:
        json.dump(value, target, ensure_ascii=False, separators=(",", ":"))
        target.flush()
        os.fsync(target.fileno())
    temporary.replace(path)


def psql(query, error_file=None):
    result = subprocess.run([
        "docker", "exec", "-i", "context-workspace-postgres", "sh", "-c",
        'exec psql -X -q -t -A -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
    ], input=query, capture_output=True, text=True, timeout=90)
    if result.returncode:
        if error_file:
            private_json(error_file, {"stderr": result.stderr})
        raise RuntimeError("Database guard or publication failed; transaction rolled back (details withheld)")
    return result.stdout.strip()


def digest_query(table, where, remove=()):
    expr = "to_jsonb(t)"
    if remove:
        expr += " - ARRAY[" + ",".join(literal(x) for x in remove) + "]::text[]"
    return ("SELECT md5(coalesce(string_agg(md5((" + expr + ")::text),'' ORDER BY t.id),'')) "
            "FROM " + table + " t WHERE " + where)


def conditions(kb):
    bound = "knowledge_base_id=" + literal(kb)
    return {
        "knowledge_bases": "id=" + literal(kb),
        "knowledges": bound,
        "chunks": bound,
        "embeddings": bound,
        "research_source_versions": "knowledge_id IN (SELECT id FROM knowledges WHERE " + bound + ")",
    }


def fingerprints(kb, protected=False):
    remove = {"knowledge_bases": ("embedding_model_id", "updated_at"),
              "knowledges": ("embedding_model_id",)} if protected else {}
    return {table: psql(digest_query(table, where, remove.get(table, ())) + ";")
            for table, where in conditions(kb).items() if not (protected and table == "embeddings")}


def files():
    result = subprocess.run(["docker", "exec", "context-workspace-app", "sh", "-c",
                             "find /data/files -type f -exec sha256sum {} \\;"],
                            capture_output=True, text=True, check=True, timeout=60)
    return {line[66:]: line[:64] for line in result.stdout.splitlines() if len(line) > 66}


def backup_verified(path):
    spec = importlib.util.spec_from_file_location("researchctl", ROOT / "scripts/researchctl.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.verify(path)


def prepare(kb_id, stage, backup):
    require(not (stage / "snapshot.json").exists(), "Stage already exists; use a new stage directory")
    backup_verified(backup)
    kb = json.loads(psql("SELECT row_to_json(k) FROM knowledge_bases k WHERE id=" + literal(kb_id) + " AND deleted_at IS NULL;"))
    require(kb["type"] == "document" and not kb.get("vector_store_id"), "Only the built-in PostgreSQL document store is supported")
    require((kb.get("indexing_strategy") or {}).get("vector_enabled"), "Knowledge base has no vector index")
    require(kb["embedding_model_id"] != MODEL, "Knowledge base already uses the target model")
    tenant = json.loads(psql("SELECT json_build_object('id',id,'retrieval_config',retrieval_config,'retriever_engines',retriever_engines) FROM tenants WHERE id=" + str(int(kb["tenant_id"])) + ";"))
    runtime_env = json.loads(subprocess.run(["docker", "inspect", "context-workspace-app", "--format",
                                             "{{json .Config.Env}}"], capture_output=True, text=True, check=True).stdout)
    driver = next((x.split("=", 1)[1] for x in runtime_env if x.startswith("RETRIEVE_DRIVER=")), "")
    engines = (tenant["retriever_engines"] or {}).get("engines") or []
    require(driver == "postgres" and all(e.get("retriever_engine_type") == "postgres" for e in engines),
            "Only a PostgreSQL-only retriever deployment is supported")
    docs = json.loads(psql("SELECT coalesce(json_agg(json_build_object('id',id,'parse_status',parse_status,'embedding_model_id',embedding_model_id)),'[]') FROM knowledges WHERE knowledge_base_id=" + literal(kb_id) + " AND deleted_at IS NULL;"))
    require(docs and all(d["parse_status"] in ("completed", "ready") for d in docs), "Wait until all documents finish parsing")
    entries = json.loads(psql("SELECT coalesce(json_agg(x ORDER BY x.id),'[]') FROM (SELECT id,source_id,source_type,chunk_id,knowledge_id,content,dimension,is_enabled FROM embeddings WHERE knowledge_base_id=" + literal(kb_id) + ") x;"))
    require(entries and all(e["source_type"] == 0 for e in entries), "Expected existing text chunk indexes")
    require({e["knowledge_id"] for e in entries}.issubset({d["id"] for d in docs}), "Index references a non-active document")
    require(all(e["content"].strip() and "base64," not in e["content"] and len(e["content"]) <= 20000
                and len(e["content"].encode()) <= 65536 for e in entries), "Input needs the native image/truncation preprocessing; no changes made")
    missing = int(psql("SELECT count(*) FROM chunks c WHERE knowledge_base_id=" + literal(kb_id) + " AND chunk_type IN ('text','image_ocr','image_caption') AND btrim(content)<>'' AND (index_status<>'ready' OR NOT EXISTS (SELECT 1 FROM embeddings e WHERE e.chunk_id=c.id AND e.source_id=c.id AND e.source_type=0));"))
    require(missing == 0, "Some original text chunks have no ready index; rebuild before migrating")
    model_checks = json.loads(psql("SELECT json_object_agg(id,md5(to_jsonb(m)::text)) FROM models m WHERE id IN (" + literal(MODEL) + "," + literal(RERANK) + ") AND deleted_at IS NULL AND status='active';"))
    require(set(model_checks) == {MODEL, RERANK}, "Target model is unavailable")
    snapshot = {"kb": kb, "tenant": tenant, "documents": docs, "entries": entries,
                "model_checks": model_checks, "fingerprints": fingerprints(kb_id),
                "protected_fingerprints": fingerprints(kb_id, True), "files": files(),
                "backup": str(backup), "target_model": MODEL, "dimension": DIMENSION}
    private_json(stage / "snapshot.json", snapshot)
    print(json.dumps({"prepared": True, "knowledge_base_id": kb_id, "documents": len(docs),
                      "indexes": len(entries), "old_dimensions": sorted({e["dimension"] for e in entries}),
                      "target_dimension": DIMENSION}), flush=True)


def api():
    spec = importlib.util.spec_from_file_location("acceptance_api", ROOT / "scripts/research-writing-acceptance.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.API(json.loads((ROOT / ".research-state.json").read_text()), "owner")


def validate_vector(vector):
    require(isinstance(vector, list) and len(vector) == DIMENSION and
            all(isinstance(x, (int, float)) and math.isfinite(x) for x in vector) and
            sum(x*x for x in vector) > 0, "Invalid target embedding vector")


def compute(stage, workers):
    snapshot = json.loads((stage / "snapshot.json").read_text())
    require(fingerprints(snapshot["kb"]["id"]) == snapshot["fingerprints"], "Source changed since preparation")
    client = api()
    auth = client.actors["owner"]
    tenant = auth["active_tenant"]
    tenant_id = tenant.get("id") or tenant.get("tenant_id")
    cached = json.loads((stage / "vectors.json").read_text()) if (stage / "vectors.json").exists() else {}

    def embed(entry):
        for attempt in range(4):
            try:
                request = urllib.request.Request(client.base + "/models/" + MODEL + "/debug",
                    data=urllib.parse.urlencode({"input": entry["content"]}).encode(),
                    headers={"Authorization": "Bearer " + auth["token"], "X-Tenant-ID": str(tenant_id),
                             "Content-Type": "application/x-www-form-urlencoded"})
                with urllib.request.urlopen(request, timeout=90) as response:
                    data = json.load(response)["data"]
                require(data.get("ok"), "Production embedding request failed (upstream details withheld)")
                vector = data.get("raw_response")
                validate_vector(vector)
                return str(entry["id"]), vector
            except (urllib.error.URLError, TimeoutError, RuntimeError):
                if attempt == 3:
                    raise RuntimeError("Embedding request failed; previous index is unchanged") from None
                time.sleep(2**attempt)

    for vector in cached.values():
        validate_vector(vector)
    with ThreadPoolExecutor(max_workers=workers) as executor:
        pending = [executor.submit(embed, e) for e in snapshot["entries"] if str(e["id"]) not in cached]
        for future in as_completed(pending):
            identifier, vector = future.result()
            cached[identifier] = vector
            if len(cached) % 20 == 0 or len(cached) == len(snapshot["entries"]):
                private_json(stage / "vectors.json", cached)
                print(json.dumps({"vectors_ready": len(cached), "total": len(snapshot["entries"])}), flush=True)
    private_json(stage / "vectors.json", cached)
    private_json(stage / "vectors-integrity.json", {"sha256": hashlib.sha256((stage / "vectors.json").read_bytes()).hexdigest()})


def publication_sql(snapshot, vectors, commit=False):
    kb = snapshot["kb"]
    kb_id, tenant_id = kb["id"], int(kb["tenant_id"])
    commands = ["BEGIN ISOLATION LEVEL SERIALIZABLE;", "SET LOCAL lock_timeout='5s';",
                "SET LOCAL statement_timeout='60s';",
                "LOCK TABLE knowledge_bases, knowledges, chunks, embeddings, tenants, models, research_source_versions IN SHARE ROW EXCLUSIVE MODE;"]
    for table, where in conditions(kb_id).items():
        actual = digest_query(table, where)
        commands.append("DO $guard$ BEGIN IF (" + actual + ") IS DISTINCT FROM " + literal(snapshot["fingerprints"][table]) +
                        " THEN RAISE EXCEPTION 'migration_snapshot_changed'; END IF; END $guard$;")
    for mid, digest in snapshot["model_checks"].items():
        commands.append("DO $guard$ BEGIN IF (SELECT md5(to_jsonb(m)::text) FROM models m WHERE id=" + literal(mid) +
                        ") IS DISTINCT FROM " + literal(digest) + " THEN RAISE EXCEPTION 'migration_model_changed'; END IF; END $guard$;")
    old_retrieval = json.dumps(snapshot["tenant"]["retrieval_config"], separators=(",", ":"))
    commands.append("DO $guard$ BEGIN IF (SELECT coalesce(retrieval_config,'null'::jsonb) FROM tenants WHERE id=" + str(tenant_id) +
                    ") IS DISTINCT FROM " + literal(old_retrieval) + "::jsonb THEN RAISE EXCEPTION 'migration_retrieval_config_changed'; END IF; END $guard$;")
    commands += ["CREATE TEMP TABLE migration_vectors(id bigint PRIMARY KEY, embedding halfvec(2560) NOT NULL) ON COMMIT DROP;",
                 "COPY migration_vectors(id,embedding) FROM STDIN;"]
    for entry in snapshot["entries"]:
        vector = vectors[str(entry["id"])]
        validate_vector(vector)
        commands.append(str(int(entry["id"])) + "\t" + json.dumps(vector, separators=(",", ":")))
    commands += ["\\.", "UPDATE embeddings e SET embedding=v.embedding,dimension=2560,updated_at=now() FROM migration_vectors v WHERE e.id=v.id AND e.knowledge_base_id=" + literal(kb_id) + ";",
                 "UPDATE knowledges SET embedding_model_id=" + literal(MODEL) + " WHERE knowledge_base_id=" + literal(kb_id) + " AND deleted_at IS NULL;",
                 "UPDATE knowledge_bases SET embedding_model_id=" + literal(MODEL) + ",updated_at=now() WHERE id=" + literal(kb_id) + ";"]
    retrieval = snapshot["tenant"]["retrieval_config"]
    if retrieval is None:
        retrieval = {"embedding_top_k": 50, "vector_threshold": 0.15, "keyword_threshold": 0.3,
                     "rerank_top_k": 10, "rerank_threshold": 0.2}
    retrieval = dict(retrieval, rerank_model_id=RERANK)
    # Mirrors postgres.calculateIndexStorageSize: 2 bytes per dimension plus
    # the existing 2x vector index overhead estimate; no source bytes change.
    storage_delta = sum((DIMENSION - e["dimension"]) * 6 for e in snapshot["entries"])
    commands.append("UPDATE tenants SET retrieval_config=" + literal(json.dumps(retrieval, separators=(",", ":"))) +
                    "::jsonb,storage_used=storage_used+(" + str(storage_delta) + "),updated_at=now() WHERE id=" + str(tenant_id) + ";")
    commands.append("DO $guard$ BEGIN IF (SELECT count(*) FROM embeddings WHERE knowledge_base_id=" + literal(kb_id) +
                    " AND dimension=2560 AND vector_dims(embedding)=2560) <> " + str(len(snapshot["entries"])) +
                    " THEN RAISE EXCEPTION 'migration_vector_count_mismatch'; END IF; END $guard$;")
    commands.append("COMMIT;" if commit else "ROLLBACK;")
    return "\n".join(commands) + "\n"


def publish(stage, commit):
    snapshot = json.loads((stage / "snapshot.json").read_text())
    backup_verified(Path(snapshot["backup"]))
    raw = (stage / "vectors.json").read_bytes()
    require(hashlib.sha256(raw).hexdigest() == json.loads((stage / "vectors-integrity.json").read_text())["sha256"], "Staged vector file changed")
    vectors = json.loads(raw)
    require(set(vectors) == {str(e["id"]) for e in snapshot["entries"]}, "Vector inventory differs from source snapshot")
    # Stop the application only for the brief publication window, after all
    # network/model calls finish. Otherwise an ingestion task that read the old
    # KB model before the transaction could write an old vector after commit.
    if commit:
        subprocess.run(["docker", "stop", "--time", "30", "context-workspace-app"],
                       check=True, capture_output=True, text=True, timeout=45)
    try:
        psql(publication_sql(snapshot, vectors, commit), stage / "publication-error.json")
    finally:
        if commit:
            subprocess.run(["docker", "start", "context-workspace-app"],
                           check=True, capture_output=True, text=True, timeout=30)
    if not commit:
        require(fingerprints(snapshot["kb"]["id"]) == snapshot["fingerprints"], "Dry run changed original index")
    private_json(stage / ("published.json" if commit else "dry-run.json"), {"committed": commit, "indexes": len(vectors)})
    print(json.dumps({"committed": commit, "transaction_rollback_verified": not commit, "indexes": len(vectors)}), flush=True)


def verify(stage):
    snapshot = json.loads((stage / "snapshot.json").read_text())
    protected = fingerprints(snapshot["kb"]["id"], True)
    require(protected == snapshot["protected_fingerprints"], "Source content or history changed")
    current_files = files()
    require(all(current_files.get(p) == digest for p, digest in snapshot["files"].items()), "Original files changed or disappeared")
    kb_id = snapshot["kb"]["id"]
    stats = json.loads(psql("SELECT json_build_object('indexes',count(*),'dimensions',json_agg(DISTINCT dimension),'original_index_ids',json_agg(id ORDER BY id)) FROM embeddings WHERE knowledge_base_id=" + literal(kb_id) + ";"))
    require(stats["indexes"] == len(snapshot["entries"]) and stats["dimensions"] == [DIMENSION], "Target vector inventory is not complete")
    require(stats["original_index_ids"] == sorted(e["id"] for e in snapshot["entries"]), "Index row identities changed")
    model = psql("SELECT embedding_model_id FROM knowledge_bases WHERE id=" + literal(kb_id) + ";")
    wrong = int(psql("SELECT count(*) FROM knowledges WHERE knowledge_base_id=" + literal(kb_id) + " AND deleted_at IS NULL AND embedding_model_id<>" + literal(MODEL) + ";"))
    require(model == MODEL and wrong == 0, "Knowledge base/source model bindings differ")
    report = {"knowledge_base_id": kb_id, "documents": len(snapshot["documents"]), "indexes": stats["indexes"],
              "dimension": DIMENSION, "original_index_ids_preserved": True, "source_chunk_history_fingerprints_preserved": True,
              "original_files_verified": len(snapshot["files"]), "embedding_model_id": MODEL, "rerank_model_id": RERANK,
              "backup": snapshot["backup"]}
    private_json(stage / "verification.json", report)
    print(json.dumps(report, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare", "compute", "publish", "verify"))
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--kb-id")
    parser.add_argument("--backup", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--commit", action="store_true", help="Publish after validation; without this flag publication is rolled back")
    args = parser.parse_args()
    stage = args.stage.resolve()
    require(stage.is_relative_to(ROOT / ".research-private"), "Stage must be inside the ignored .research-private directory")
    require(1 <= args.workers <= 8, "Use 1 to 8 model workers")
    if args.mode == "prepare":
        require(args.kb_id and args.backup, "Preparation requires KB and verified backup paths")
        prepare(str(uuid.UUID(args.kb_id)), stage, args.backup.resolve())
    elif args.mode == "compute":
        compute(stage, args.workers)
    elif args.mode == "publish":
        publish(stage, args.commit)
    else:
        verify(stage)


if __name__ == "__main__":
    main()
