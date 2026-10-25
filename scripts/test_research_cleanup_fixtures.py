import importlib.util
import json
from pathlib import Path
import sqlite3
import unittest

spec = importlib.util.spec_from_file_location('cleanup', Path(__file__).with_name('research-cleanup-fixtures.py'))
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)


class CleanupSelectionTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        for table in ('knowledge_bases', 'organizations', 'custom_agents'):
            self.db.execute(f'CREATE TABLE {table} (id TEXT PRIMARY KEY, deleted_at TEXT)')
            self.db.executemany(f'INSERT INTO {table} VALUES (?,?)', [('old', 'deleted'), ('new', None), ('keep', None)])
        schemas = {
            'organization_tenant_members': 'organization_id TEXT',
            'organization_join_requests': 'organization_id TEXT',
            'kb_shares': 'knowledge_base_id TEXT, organization_id TEXT',
            'agent_shares': 'agent_id TEXT, organization_id TEXT',
            'research_inboxes': 'knowledge_base_id TEXT',
            'user_kb_pins': 'kb_id TEXT',
        }
        for table, fields in schemas.items():
            self.db.execute(f'CREATE TABLE {table} (id TEXT PRIMARY KEY, {fields})')
            columns = len(fields.split(','))
            for parent in ('old', 'new', 'keep'):
                self.db.execute(f'INSERT INTO {table} VALUES ({",".join("?" for _ in range(columns + 1))})', [parent] * (columns + 1))
        self.db.execute('CREATE TABLE research_capture_jobs (id TEXT PRIMARY KEY)')
        self.db.execute('CREATE TABLE task_dead_letters (id INTEGER PRIMARY KEY, tenant_id INTEGER, task_type TEXT, payload TEXT)')

    def matching(self, table, predicate):
        return {row[0] for row in self.db.execute(f'SELECT id FROM {table} WHERE {predicate}')}

    def test_single_pass_includes_new_and_previous_parents_but_keeps_live_rows(self):
        selected = {table: [{'row': {'id': 'new'}}] for table in ('knowledge_bases', 'organizations', 'custom_agents')}
        for table, predicate in cleanup.related_predicates(selected).items():
            if table != 'task_dead_letters':
                self.assertEqual(self.matching(table, predicate), {'old', 'new'}, table)
        # Cross-parent associations must be selected if either side is removed.
        self.db.execute("INSERT INTO kb_shares VALUES ('cross-kb', 'new', 'keep'), ('cross-org', 'keep', 'new')")
        self.assertEqual(self.matching('kb_shares', cleanup.related_predicates(selected)['kb_shares']),
                         {'old', 'new', 'cross-kb', 'cross-org'})
        self.assertIsNone(self.db.execute("SELECT deleted_at FROM knowledge_bases WHERE id='new'").fetchone()[0])

    def test_related_only_does_not_select_unarchived_parents(self):
        for table, predicate in cleanup.related_predicates({}).items():
            if table != 'task_dead_letters':
                self.assertEqual(self.matching(table, predicate), {'old'}, table)

    def test_selected_id_is_sql_quoted(self):
        identifier = "new'quoted"
        self.db.execute('INSERT INTO knowledge_bases VALUES (?,NULL)', (identifier,))
        self.db.execute('INSERT INTO research_inboxes VALUES (?,?)', ('quoted', identifier))
        selected = {'knowledge_bases': [{'row': {'id': identifier}}]}
        self.assertEqual(self.matching('research_inboxes', cleanup.related_predicates(selected)['research_inboxes']), {'old', 'quoted'})

    def test_dead_letter_requires_exact_evidence_and_no_live_job_or_parent(self):
        item = cleanup.EVIDENCED_CAPTURE_DEAD_LETTER
        payload = json.dumps({'id': item['job_id'], 'tenant_id': str(item['tenant_id'])})
        self.db.executemany('INSERT INTO task_dead_letters VALUES (?,?,?,?)',
                            [(item['id'], item['tenant_id'], 'research:capture', payload),
                             (item['id'] + 1, item['tenant_id'], 'research:capture', payload)])
        predicate = cleanup.related_predicates({})['task_dead_letters']
        self.assertEqual(self.matching('task_dead_letters', predicate), {item['id']})
        self.db.execute('INSERT INTO research_capture_jobs VALUES (?)', (item['job_id'],))
        self.assertEqual(self.matching('task_dead_letters', predicate), set())
        self.db.execute('DELETE FROM research_capture_jobs')
        self.db.execute('INSERT INTO knowledge_bases VALUES (?,NULL)', (item['knowledge_base_id'],))
        self.assertEqual(self.matching('task_dead_letters', predicate), set())
        self.db.execute('DELETE FROM knowledge_bases WHERE id=?', (item['knowledge_base_id'],))
        self.db.execute('UPDATE task_dead_letters SET tenant_id=tenant_id+1 WHERE id=?', (item['id'],))
        self.assertEqual(self.matching('task_dead_letters', predicate), set())


if __name__ == '__main__':
    unittest.main()
