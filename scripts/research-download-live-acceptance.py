#!/usr/bin/env python3
"""Validate real downloads as a Viewer in an isolated QA team workspace.

Uses existing synthetic owner/colleague credentials from .research-state.json.
Creates only new QA workspaces, KBs and shares; never prints credentials or
changes business content. ZIP bytes and their offline manifests are verified.
"""
import argparse
import datetime as dt
import hashlib
import io
import json
import os
import secrets
from pathlib import Path
import time
import urllib.error
import urllib.request
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[1]


class Suite:
    def __init__(self, base, output, resume=False):
        self.base = base.rstrip('/') + '/api/v1'
        self.out = output
        self.out.mkdir(parents=True, exist_ok=resume)
        state = json.loads((ROOT / '.research-state.json').read_text())
        self.actors = {key: dict(state['actors'][key]) for key in ('owner', 'colleague')}
        for actor in self.actors.values():
            assert actor['email'].endswith('@example.invalid'), 'Synthetic QA accounts required'
        self.fixtures = {'run_id': uuid.uuid4().hex[:10]}
        self.report = {'suite': 'live-readonly-team-downloads', 'base_url': base,
                       'synthetic_fixtures': True, 'mocked_requests': False,
                       'started_at': dt.datetime.now(dt.timezone.utc).isoformat(), 'checks': [], 'archives': []}
        self.expected = {}
        self.headers = {}
        if resume:
            self.fixtures = json.loads((self.out / 'fixtures.json').read_text())
            self.report = json.loads((self.out / 'report.json').read_text())
            private = ROOT / ('.research-download-owner-' + self.fixtures['run_id'] + '.json')
            if private.exists():
                self.actors['owner'] = json.loads(private.read_text())
            for index, item in enumerate(self.fixtures['files']):
                body = f'# 合成下载资料 {index}\n\n证据标记 DOWNLOAD-{self.fixtures["run_id"]}-{index}\n用途：验证离线读取及文件字节。\n'.encode()
                self.expected[item['id']] = {'bytes': body, 'folder': item['folder_path'], 'filename': item['file_name'], 'marker': f'DOWNLOAD-{self.fixtures["run_id"]}-{index}'}
            for index, identifier in enumerate(self.fixtures['notes']):
                content = f'# 离线笔记 {index:02d}\n\nNOTE-{self.fixtures["run_id"]}-{index:02d}\n这份原生草稿无需模型，也应完整导出。\n'
                self.expected[identifier] = {'bytes': content.encode(), 'folder': '', 'filename': f'离线笔记-{index:02d}.md', 'marker': f'NOTE-{self.fixtures["run_id"]}-{index:02d}'}
            self.report.pop('error', None)

    def save(self):
        (self.out / 'fixtures.json').write_text(json.dumps(self.fixtures, ensure_ascii=False, indent=2) + '\n')
        (self.out / 'report.json').write_text(json.dumps(self.report, ensure_ascii=False, indent=2) + '\n')

    def passed(self, name, **details):
        self.report['checks'].append({'name': name, 'status': 'passed', **details})
        self.save()
        print('PASS ' + name, flush=True)

    def call(self, actor, method, path, body=None, expected=(200, 201), binary=False, tenant=None, multipart=None):
        auth = self.actors[actor]
        tid = tenant or auth['active_tenant']['id']
        headers = {'Authorization': 'Bearer ' + auth['token'], 'X-Tenant-ID': str(tid)}
        data = None
        if body is not None:
            headers['Content-Type'] = 'application/json'
            data = json.dumps(body, ensure_ascii=False).encode()
        if multipart:
            filename, content, fields = multipart
            boundary = 'qa-download-' + uuid.uuid4().hex
            data = bytearray()
            for key, value in fields.items():
                data.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
            data.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\nContent-Type: text/plain\r\n\r\n'.encode())
            data.extend(content)
            data.extend(f'\r\n--{boundary}--\r\n'.encode())
            headers['Content-Type'] = 'multipart/form-data; boundary=' + boundary
        request = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                status, raw = response.status, response.read()
                self.headers = dict(response.headers)
        except urllib.error.HTTPError as error:
            status, raw = error.code, error.read()
        if status not in expected:
            message = ''
            try:
                value = json.loads(raw)
                message = value.get('error') or value.get('message') or ''
                if isinstance(message, dict):
                    message = message.get('message', '')
            except (ValueError, TypeError):
                pass
            raise AssertionError(f'{method} {path.split("?")[0]}: HTTP {status}; {str(message)[:240]}')
        if binary:
            return raw
        value = json.loads(raw) if raw else {}
        return value.get('data', value)

    def login(self, actor):
        auth = self.actors[actor]
        request = urllib.request.Request(self.base + '/auth/login',
            data=json.dumps({key: auth[key] for key in ('email', 'password')}).encode(),
            headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(request, timeout=30) as response:
            value = json.load(response)
        auth.update({key: value[key] for key in ('token', 'active_tenant', 'user', 'memberships')})
        return value

    def setup(self):
        try:
            self.login('owner')
        except urllib.error.HTTPError as error:
            if error.code != 401:
                raise
            # Do not reset an existing account's password. Use a fresh,
            # isolated synthetic fixture owner when old QA credentials expire.
            run = self.fixtures['run_id']
            record = {'email': 'research-download-owner-' + run + '@example.invalid',
                      'username': '下载验收负责人-' + run, 'password': 'Qa9!' + secrets.token_urlsafe(20)}
            request = urllib.request.Request(self.base + '/auth/register',
                data=json.dumps(record, ensure_ascii=False).encode(),
                headers={'Content-Type': 'application/json'})
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    assert response.status in (200, 201)
            except urllib.error.HTTPError as failure:
                payload = json.loads(failure.read())
                message = payload.get('message') or payload.get('error') or 'registration rejected'
                if isinstance(message, dict):
                    message = message.get('message', 'registration rejected')
                raise AssertionError(f'Fresh synthetic owner registration: HTTP {failure.code}; {message}') from None
            self.actors['owner'] = record
            self.login('owner')
            private = ROOT / ('.research-download-owner-' + run + '.json')
            fd = os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as handle:
                json.dump(self.actors['owner'], handle, ensure_ascii=False)
        self.login('colleague')
        run = self.fixtures['run_id']
        receiver = self.call('owner', 'POST', '/tenants', {'name': '下载验收只读工作区-' + run,
                             'description': 'Isolated synthetic Viewer download acceptance'})
        self.fixtures['recipient_tenant_id'] = receiver['id']
        self.save()
        invitation = self.call('owner', 'POST', f'/tenants/{receiver["id"]}/invitations',
            {'email': self.actors['colleague']['email'], 'role': 'viewer', 'message': 'Synthetic download acceptance'}, tenant=receiver['id'])
        if invitation.get('status') == 'pending':
            self.call('colleague', 'POST', f'/me/invitations/{invitation["id"]}/accept', {})
        logged_in = self.login('colleague')
        role = next(member['role'] for member in logged_in['memberships'] if member['tenant_id'] == receiver['id'])
        assert role == 'viewer', 'Recipient must have the actual tenant Viewer role'
        self.actors['colleague']['active_tenant'] = {'id': receiver['id']}
        org = self.call('owner', 'POST', '/organizations', {'name': '下载验收团队-' + run, 'description': 'Synthetic files only'})
        self.fixtures['organization_id'] = org['id']
        self.save()
        self.call('owner', 'POST', '/organizations/join', {'invite_code': org['invite_code']}, tenant=receiver['id'])
        models = self.call('owner', 'GET', '/models')
        if isinstance(models, dict):
            models = models.get('models', [])
        embedding = next((model for model in models if model.get('type') == 'Embedding' and model.get('source') == 'local'), None)
        indexing = {'vector_enabled': bool(embedding), 'keyword_enabled': bool(embedding),
                    'wiki_enabled': not bool(embedding), 'graph_enabled': False}
        kb = self.call('owner', 'POST', '/knowledge-bases', {
            'name': '团队下载实际验收-' + run, 'description': 'Synthetic documents for deployed download acceptance',
            'type': 'document', 'embedding_model_id': embedding['id'] if embedding else '', 'summary_model_id': '',
            'indexing_strategy': indexing, 'wiki_config': {'research_only': not bool(embedding)}})
        self.fixtures['kb_id'] = kb['id']
        share = self.call('owner', 'POST', f'/knowledge-bases/{kb["id"]}/shares',
                          {'organization_id': org['id'], 'permission': 'viewer', 'allow_download': True})
        self.fixtures['share_id'] = share['id']
        self.save()
        detail = self.call('colleague', 'GET', f'/knowledge-bases/{kb["id"]}')
        assert detail.get('my_permission') == 'viewer', 'The KB grant must remain Viewer'
        assert detail.get('can_download') is True
        self.passed('viewer_account_and_separate_download_grant', tenant_role=role,
                    kb_permission=detail['my_permission'], can_download=detail['can_download'])

    def seed(self):
        kb = self.fixtures['kb_id']
        config = json.dumps({'summary_enabled': False, 'graph_enabled': False,
                             'question_generation_config': {'enabled': False}})
        uploads = [('', '根目录说明.md'), ('项目资料', '方案.txt'), ('项目资料/子目录', '决策.md'),
                   ('项目资料2', '边界.txt'), ('其他资料', '补充.txt')]
        self.fixtures['files'] = []
        for index, (folder, filename) in enumerate(uploads):
            body = f'# 合成下载资料 {index}\n\n证据标记 DOWNLOAD-{self.fixtures["run_id"]}-{index}\n用途：验证离线读取及文件字节。\n'.encode()
            fields = {'fileName': (folder + '/' if folder else '') + filename, 'process_config': config}
            item = self.call('owner', 'POST', f'/knowledge-bases/{kb}/knowledge/file',
                             multipart=(filename, body, fields))
            self.expected[item['id']] = {'bytes': body, 'folder': folder, 'filename': filename, 'marker': f'DOWNLOAD-{self.fixtures["run_id"]}-{index}'}
            self.fixtures['files'].append({'id': item['id'], 'folder_path': folder, 'file_name': filename})
            self.save()
        self.fixtures['notes'] = []
        for index in range(36):
            content = f'# 离线笔记 {index:02d}\n\nNOTE-{self.fixtures["run_id"]}-{index:02d}\n这份原生草稿无需模型，也应完整导出。\n'
            note = self.call('owner', 'POST', f'/knowledge-bases/{kb}/knowledge/manual',
                             {'title': f'离线笔记-{index:02d}', 'content': content, 'status': 'draft'})
            self.expected[note['id']] = {'bytes': content.encode(), 'folder': '', 'filename': f'离线笔记-{index:02d}.md', 'marker': f'NOTE-{self.fixtures["run_id"]}-{index:02d}'}
            self.fixtures['notes'].append(note['id'])
        self.save()
        self.wait_seed()

    def wait_seed(self):
        kb = self.fixtures['kb_id']
        end = time.monotonic() + 180
        while time.monotonic() < end:
            states = [self.call('owner', 'GET', '/knowledge/' + entry['id'])['parse_status'] for entry in self.fixtures['files']]
            if all(state == 'completed' for state in states):
                break
            if 'failed' in states:
                raise AssertionError('Real uploaded fixture parsing failed')
            time.sleep(2)
        assert all(state == 'completed' for state in states), 'Uploaded files did not finish parsing'
        folders = self.call('colleague', 'GET', f'/knowledge-bases/{kb}/knowledge/folders')
        assert folders['total_document_count'] == 41
        page = self.call('colleague', 'GET', f'/knowledge-bases/{kb}/knowledge?page=1&page_size=30')
        rows = page if isinstance(page, list) else page.get('data', page.get('knowledges', []))
        assert len(rows) == 30
        self.passed('real_files_nested_folders_and_more_than_one_page', documents=41, first_page_documents=len(rows), native_drafts=36)

    def verify_archive(self, filename, data, expected_ids, mode):
        target = self.out / filename
        target.write_bytes(data)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            assert archive.testzip() is None
            for name in archive.namelist():
                assert not name.startswith('/') and '..' not in Path(name).parts
            manifest = json.loads(archive.read('manifest.json'))
            records = {row['id']: row for row in manifest['documents']}
            assert set(records) == set(expected_ids), 'Archive membership differs from requested scope'
            for identifier, row in records.items():
                expected = self.expected[identifier]
                if row.get('original'):
                    raw = archive.read(row['original'])
                    assert hashlib.sha256(raw).digest() == hashlib.sha256(expected['bytes']).digest(), 'Original bytes changed'
                    assert row.get('folder_path', '') == expected['folder']
                elif mode == 'originals':
                    raise AssertionError('Expected original missing from archive')
                if mode == 'agent':
                    markdown = archive.read(row['markdown']).decode('utf-8')
                    assert expected['marker'] in markdown, 'Offline Markdown missing native text'
            if mode == 'agent':
                assert 'manifest.json' in archive.read('AGENT_README.md').decode()
                extraction = self.out / filename.removesuffix('.zip')
                extraction.mkdir()
                archive.extractall(extraction)
            summary = {'file': filename, 'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data),
                       'documents': len(records), 'scope': manifest.get('scope'), 'mode': mode}
            self.report['archives'].append(summary)
            self.save()
            return summary

    def export(self, name, options, ids):
        kb = self.fixtures['kb_id']
        root = f'/knowledgebase/{kb}/research'
        job = self.call('colleague', 'POST', root + '/asset-exports', options)
        self.fixtures.setdefault('exports', {})[name] = job['id']
        self.save()
        end = time.monotonic() + 240
        while time.monotonic() < end:
            status = self.call('colleague', 'GET', root + '/exports/' + job['id'])
            if status['status'] == 'ready':
                break
            if status['status'] == 'failed':
                raise AssertionError('Export failed: ' + status.get('error', 'unknown'))
            time.sleep(1)
        assert status['status'] == 'ready', 'Export timed out'
        data = self.call('colleague', 'GET', root + '/exports/' + job['id'] + '/download', binary=True)
        assert 'attachment' in self.headers.get('Content-Disposition', '')
        result = self.verify_archive(name + '.zip', data, ids, options['mode'])
        self.passed(name, **result)

    def test_downloads(self):
        files = self.fixtures['files']
        selected = [files[0]['id'], files[2]['id']]
        folder = [files[1]['id'], files[2]['id']]
        all_ids = list(self.expected)
        self.export('selected-files', {'scope': 'selected', 'ids': selected, 'mode': 'originals'}, selected)
        self.export('folder-with-descendants', {'scope': 'folder', 'folder_path': '项目资料', 'mode': 'originals'}, folder)
        self.export('entire-knowledge-base', {'scope': 'all', 'mode': 'originals'}, all_ids)
        self.export('agent-offline-package', {'scope': 'all', 'mode': 'agent'}, all_ids)
        raw = self.call('colleague', 'GET', '/knowledge/' + files[0]['id'] + '/download', binary=True)
        assert raw == self.expected[files[0]['id']]['bytes']
        self.passed('single_original_download_by_viewer')

    def test_acl(self):
        kb, share = self.fixtures['kb_id'], self.fixtures['share_id']
        first = self.fixtures['files'][0]['id']
        self.call('colleague', 'PUT', '/knowledge/' + first, {'title': 'must not overwrite'}, expected=(403,))
        self.call('colleague', 'POST', f'/knowledge-bases/{kb}/knowledge/manual',
                  {'title': 'must not create', 'content': 'blocked', 'status': 'draft'}, expected=(403,))
        self.passed('viewer_download_does_not_grant_edit_or_upload')
        self.call('owner', 'PUT', f'/knowledge-bases/{kb}/shares/{share}', {'permission': 'viewer', 'allow_download': False})
        root = f'/knowledgebase/{kb}/research'
        self.call('colleague', 'POST', root + '/asset-exports', {'scope': 'all', 'mode': 'agent'}, expected=(403,))
        old = self.fixtures['exports']['agent-offline-package']
        self.call('colleague', 'GET', root + '/exports/' + old + '/download', expected=(403,), binary=True)
        self.call('colleague', 'GET', '/knowledge/' + first + '/download', expected=(403,), binary=True)
        detail = self.call('colleague', 'GET', f'/knowledge-bases/{kb}')
        assert detail['can_download'] is False and detail['my_permission'] == 'viewer'
        self.passed('revocation_blocks_new_exports_old_packages_and_originals')
        self.call('owner', 'PUT', f'/knowledge-bases/{kb}/shares/{share}', {'permission': 'viewer', 'allow_download': True})
        data = self.call('colleague', 'GET', root + '/exports/' + old + '/download', binary=True)
        assert zipfile.is_zipfile(io.BytesIO(data))
        self.passed('download_restored_without_editor_permission')

    def offline_read(self):
        directory = self.out / 'agent-offline-package'
        manifest = json.loads((directory / 'manifest.json').read_text())
        sources = []
        for document in manifest['documents']:
            body = (directory / document['markdown']).read_text()
            sources.append({'id': document['id'], 'title': document['title'],
                            'source_url': document['source_url'], 'readable_characters': len(body)})
            assert self.expected[document['id']]['marker'] in body
        assert len(sources) == 41
        (self.out / 'offline-agent-read-report.json').write_text(json.dumps({'network_requests': 0,
            'documents_read': len(sources), 'sources': sources}, ensure_ascii=False, indent=2) + '\n')
        self.passed('standalone_offline_reader_reads_all_text_and_provenance', documents_read=41, network_requests=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:8090')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--wait-for-deployment', type=Path,
                        help='Prepare fixtures, then start downloads only after this deployment marker exists')
    parser.add_argument('--resume', action='store_true', help='Resume this run using its persisted synthetic fixtures')
    args = parser.parse_args()
    suite = Suite(args.base_url, args.output, resume=args.resume)
    try:
        if args.resume:
            suite.login('owner')
            suite.login('colleague')
            suite.actors['colleague']['active_tenant'] = {'id': suite.fixtures['recipient_tenant_id']}
            suite.wait_seed()
        else:
            suite.setup()
            suite.seed()
        if args.wait_for_deployment:
            print('Fixtures ready; waiting for the updated services', flush=True)
            deadline = time.monotonic() + 900
            while not args.wait_for_deployment.exists() and time.monotonic() < deadline:
                time.sleep(1)
            assert args.wait_for_deployment.exists(), 'Deployment marker was not created'
            detail = suite.call('colleague', 'GET', '/knowledge-bases/' + suite.fixtures['kb_id'])
            assert detail['can_download'] is True and detail['my_permission'] == 'viewer'
            suite.passed('updated_service_reconfirms_viewer_download_permission')
        suite.test_downloads()
        suite.test_acl()
        suite.offline_read()
        suite.report['status'] = 'passed'
    except Exception as error:
        suite.report['status'] = 'failed'
        suite.report['error'] = str(error)
        raise
    finally:
        suite.report['finished_at'] = dt.datetime.now(dt.timezone.utc).isoformat()
        suite.save()


if __name__ == '__main__':
    main()
