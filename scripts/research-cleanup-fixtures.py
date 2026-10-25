#!/usr/bin/env python3
"""Archive explicitly labelled acceptance fixtures, with a private backup and exact-row guards.

Defaults to an inventory only. --apply creates a verified database dump and
row-level restore SQL before changing anything. Original uploaded files, real
research libraries, user accounts, models and regression tests are preserved.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SOFT = {"knowledge_bases": "name", "organizations": "name", "sessions": "title", "custom_agents": "name"}
# Real public research sources: a demo label does not make these synthetic.
PRESERVED_KBS = {"5f053b86-ee3e-54b0-bcc8-e389cf8080af"}
# Browser-run fixture sessions whose automatic titles lost the acceptance prefix.
EVIDENCED_SESSIONS = {"c3650803-30dd-442c-bf98-bec1e86a6de3", "8819bb0a-b6f5-4600-bbd4-846086d061c8"}
# .research-state.json qa.bookmark_job_id and research-live-acceptance.py's
# bookmarks() identify this exact synthetic example.com import. Its job and
# inbox were removed by the earlier fixture cleanup. Never select by tenant alone.
EVIDENCED_CAPTURE_DEAD_LETTER = {
    "id": 1, "tenant_id": 10000,
    "job_id": "10772686-1a65-4bd1-89ef-d35cf1245fc4",
    "knowledge_base_id": "b579378a-8b5e-56bd-b21d-1084dbc71ff9",
}


def sql(query):
    r = subprocess.run(["docker", "exec", "-i", "context-workspace-postgres", "sh", "-c",
        'exec psql -X -q -t -A -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'],
        input=query, text=True, capture_output=True, check=False)
    if r.returncode:
        raise RuntimeError("Database operation failed; no SQL or credentials printed")
    return [json.loads(x) for x in r.stdout.splitlines() if x.strip()]


def literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def is_fixture(table, row):
    if table == "knowledge_bases" and row["id"] in PRESERVED_KBS:
        return False
    if table == "sessions" and row["id"] in EVIDENCED_SESSIONS:
        return True
    name = row.get(SOFT.get(table, "name"), "")
    return bool(re.search(r"验收|^演示 ·", name))


def archived_parent_ids(table, selected):
    """Include parents archived in this transaction, not only previous runs."""
    ids = [literal(item["row"]["id"]) for item in selected.get(table, [])]
    selected_clause = " OR id IN (" + ",".join(ids) + ")" if ids else ""
    return f"SELECT id FROM {table} WHERE deleted_at IS NOT NULL{selected_clause}"


def related_predicates(selected):
    kbs = archived_parent_ids("knowledge_bases", selected)
    orgs = archived_parent_ids("organizations", selected)
    agents = archived_parent_ids("custom_agents", selected)
    fixture = EVIDENCED_CAPTURE_DEAD_LETTER
    dead_letter = (
        f"id={literal(fixture['id'])} AND tenant_id={literal(fixture['tenant_id'])} "
        f"AND task_type='research:capture' AND payload->>'id'={literal(fixture['job_id'])} "
        f"AND payload->>'tenant_id'={literal(fixture['tenant_id'])} "
        f"AND NOT EXISTS (SELECT 1 FROM research_capture_jobs WHERE id={literal(fixture['job_id'])}) "
        f"AND NOT EXISTS (SELECT 1 FROM knowledge_bases WHERE id={literal(fixture['knowledge_base_id'])} AND deleted_at IS NULL)"
    )
    return {
        "organization_tenant_members": f"organization_id IN ({orgs})",
        "organization_join_requests": f"organization_id IN ({orgs})",
        "kb_shares": f"knowledge_base_id IN ({kbs}) OR organization_id IN ({orgs})",
        "agent_shares": f"agent_id IN ({agents}) OR organization_id IN ({orgs})",
        "research_inboxes": f"knowledge_base_id IN ({kbs})",
        "user_kb_pins": f"kb_id IN ({kbs})",
        "task_dead_letters": dead_letter,
    }


def inventory(keep_only_one=False, related_only=False):
    selected = {}
    for table in [*SOFT, "research_writing_packages"]:
        where = " WHERE deleted_at IS NULL" if table in SOFT else ""
        rows = sql(f"SELECT json_build_object('row',to_jsonb(t),'digest',md5(to_jsonb(t)::text)) FROM {table} t{where} ORDER BY id;")
        selected[table] = [item for item in rows if (keep_only_one and (table != "knowledge_bases" or item["row"]["id"] not in PRESERVED_KBS)) or is_fixture(table, item["row"])]
    package_ids = [literal(x["row"]["id"]) for x in selected["research_writing_packages"]]
    selected["research_writing_rules"] = sql("SELECT json_build_object('row',to_jsonb(t),'digest',md5(to_jsonb(t)::text)) FROM research_writing_rules t WHERE package_id IN (" + ",".join(package_ids or ["NULL"]) + ") ORDER BY id;")
    kb_ids = [literal(x["row"]["id"]) for x in selected["knowledge_bases"]]
    selected["research_writing_learning_settings"] = sql("SELECT json_build_object('row',to_jsonb(t),'digest',md5(to_jsonb(t)::text)) FROM research_writing_learning_settings t WHERE enabled = true AND knowledge_base_id IN (" + ",".join(kb_ids or ["NULL"]) + ");")
    if related_only:
        selected = {}
    # Remove grant/member rows whose parent has been or will be archived. Some legacy
    # organization endpoints authenticate against membership without loading
    # the parent; retaining these links would keep old member URLs usable.
    for table, predicate in related_predicates(selected).items():
        selected[table] = sql(f"SELECT json_build_object('row',to_jsonb(t),'digest',md5(to_jsonb(t)::text)) FROM {table} t WHERE {predicate};")
    return selected


def identity(table, row):
    keys = ["caller_tenant_id", "created_by", "page_id"] if table == "research_writing_learning_settings" else ["id"]
    if table == "research_inboxes":
        keys = ["tenant_id", "user_id"]
    if table == "user_kb_pins":
        keys = ["tenant_id", "user_id", "kb_id"]
    return " AND ".join(k + "=" + literal(row[k]) for k in keys)


def guard(table, item):
    where = identity(table, item["row"])
    return f"PERFORM 1 FROM {table} t WHERE {where} AND md5(to_jsonb(t)::text)={literal(item['digest'])} FOR UPDATE; IF NOT FOUND THEN RAISE EXCEPTION 'Fixture changed; abort'; END IF;"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--related-only", action="store_true", help="Archive links of already deleted parents and the explicitly evidenced synthetic dead-letter")
    parser.add_argument("--keep-only-one", action="store_true", help="Explicitly archive every other KB, all conversations, teams, custom agents and packages; requires user authorization")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    selected = inventory(args.keep_only_one, args.related_only)
    summary = {table: len(rows) for table, rows in selected.items()}
    report = {"counts": summary, "mode": "inventory", "preserved_real_library_ids": sorted(PRESERVED_KBS),
        "scope": "related_only" if args.related_only else ("keep_only_one" if args.keep_only_one else "labelled_only"),
        "excluded": ["retained library source files", "accounts", "model configuration", "regression tests"],
        "items": {table: [{"id": item["row"].get("id"), "name": item["row"].get(SOFT.get(table, "name"), "")} for item in rows]
                  for table, rows in selected.items() if table in SOFT or table == "research_writing_packages"}}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if not args.apply:
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({"mode": "inventory", "counts": summary}, ensure_ascii=False)); return
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    folder = ROOT / ".research-backups" / ("prelaunch-cleanup-" + stamp)
    folder.mkdir(mode=0o700)
    dump = folder / "database.dump"
    with dump.open("wb") as f:
        subprocess.run(["docker", "exec", "context-workspace-postgres", "sh", "-c",
            'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc'], stdout=f, check=True)
    with dump.open("rb") as f:
        subprocess.run(["docker", "exec", "-i", "context-workspace-postgres", "pg_restore", "--list"], stdin=f, stdout=subprocess.DEVNULL, check=True)
    (folder / "rows.json").write_text(json.dumps(selected, ensure_ascii=False, indent=2))
    changes, restores = [], []
    for table, rows in selected.items():
        for item in rows:
            row = item["row"]; where = identity(table, row)
            if table in SOFT:
                changes.append(f"UPDATE {table} SET deleted_at=CURRENT_TIMESTAMP WHERE {where};")
                restores.append(f"UPDATE {table} SET deleted_at=NULL WHERE {where};")
            elif table == "research_writing_learning_settings":
                changes.append(f"UPDATE {table} SET enabled=false,updated_at=CURRENT_TIMESTAMP WHERE {where};")
                restores.append(f"UPDATE {table} SET enabled=true,updated_at={literal(row['updated_at'])} WHERE {where};")
            else:
                changes.append(f"DELETE FROM {table} WHERE {where};")
                payload = literal(json.dumps(row, ensure_ascii=False))
                restores.append(f"INSERT INTO {table} SELECT * FROM json_populate_record(NULL::{table},{payload}::json) ON CONFLICT DO NOTHING;")
    # Database rows are atomically archived; no filesystem or background file deletion.
    guards = "\n".join(guard(table, item) for table, rows in selected.items() for item in rows)
    query = "BEGIN; SET LOCAL lock_timeout='5s'; DO $guard$ BEGIN\n" + guards + "\nEND $guard$;\n" + "\n".join(changes) + "\nCOMMIT;"
    (folder / "restore.sql").write_text("-- Run only after reviewing this exact archive. Does not touch source files.\nBEGIN;\n" + "\n".join(restores) + "\nCOMMIT;\n")
    before = hashlib.sha256(dump.read_bytes()).hexdigest()
    sql(query)
    report.update(mode="archived", backup=str(folder), database_sha256=before,
        physical_files_deleted=False, restore_sql=str(folder / "restore.sql"),
        remaining_fixture_counts={t: len(v) for t,v in inventory(args.keep_only_one, args.related_only).items()})
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({k:report[k] for k in ("mode", "counts", "backup", "remaining_fixture_counts")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
