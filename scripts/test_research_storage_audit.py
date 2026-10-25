import importlib.util
from pathlib import Path
import unittest
spec = importlib.util.spec_from_file_location('storage', Path(__file__).with_name('research-storage-audit.py'))
storage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(storage)


class StorageTests(unittest.TestCase):
    def test_candidates_protect_containers_release_aliases_and_other_projects(self):
        images = [dict(id='running', tags=['context-workspace/app:old']),
                  dict(id='stopped', tags=['context-workspace/app:old2']),
                  dict(id='current', tags=['context-workspace/app:0.1.0']),
                  dict(id='foreign', tags=['another/app:old']),
                  dict(id='shared', tags=['context-workspace/app:old3','another/app:old']),
                  dict(id='unknown', tags=[]),
                  dict(id='candidate', tags=['context-workspace/app:qa-20261023'])]
        self.assertEqual([x['id'] for x in storage.candidate_images(images, {'running','stopped'})], ['candidate'])

    def test_df_space_uses_real_bytes(self):
        result = storage.parse_df('Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/vdb1 1024 900 124 88% /var/lib/docker\n')
        self.assertEqual(result['free_bytes'], 124 * 1024)
        self.assertEqual(result['used_percent'], 88)


if __name__ == '__main__':
    unittest.main()
