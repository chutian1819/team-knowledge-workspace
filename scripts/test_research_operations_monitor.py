import datetime as dt
import importlib.util
import json
from pathlib import Path
import plistlib
import tempfile
import unittest
from unittest.mock import patch
spec = importlib.util.spec_from_file_location('monitor', Path(__file__).with_name('research-operations-monitor.py'))
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)


class MonitorTests(unittest.TestCase):
    def report(self):
        return dict(checked_at=dt.datetime.now(dt.timezone.utc).isoformat(), warnings=[], errors=[])

    def test_stale_tunnel_and_atomic_private_inventory(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            tunnel = folder / 'tunnel.json'
            tunnel.write_text(json.dumps(dict(state='connected', updated_at='2020-01-01T00:00:00+00:00')))
            with patch.object(monitor, 'RUNTIME', folder), patch.object(monitor, 'TUNNEL_STATUS', tunnel):
                self.assertEqual(monitor.run(self.report), 0)
                result = json.loads((folder / 'status.json').read_text())
                self.assertEqual(result['next_check_after_seconds'], 900)
                self.assertIn('隧道守护状态超过 2 分钟未更新。', result['warnings'])
                self.assertEqual((folder / 'status.json').stat().st_mode & 0o777, 0o600)
                self.assertFalse((folder / 'status.tmp').exists())
                event_before = (folder / 'events.jsonl').read_text()
                monitor.run(self.report)
                self.assertEqual((folder / 'events.jsonl').read_text(), event_before)

    def test_degraded_state_surfaces_warning_and_errors_return_nonzero(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            tunnel = folder / 'tunnel.json'
            tunnel.write_text(json.dumps(dict(state='recovering', updated_at=dt.datetime.now(dt.timezone.utc).isoformat())))
            report = self.report()
            report['errors'] = ['Docker unavailable']
            with patch.object(monitor, 'RUNTIME', folder), patch.object(monitor, 'TUNNEL_STATUS', tunnel):
                self.assertEqual(monitor.run(lambda: report), 1)
                result = json.loads((folder / 'status.json').read_text())
                self.assertIn('隧道状态异常：recovering', result['warnings'])

    def test_installer_schedules_readonly_script_without_running_docker(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            plist = folder / 'agents/test.plist'
            with patch.object(monitor, 'RUNTIME', folder / 'runtime'), patch.object(monitor, 'PLIST', plist), \
                 patch.object(monitor, 'installed', return_value=False), patch.object(monitor.subprocess, 'run') as command:
                monitor.install()
                config = plistlib.loads(plist.read_bytes())
                self.assertEqual(config['StartInterval'], 900)
                self.assertTrue(config['RunAtLoad'])
                self.assertNotIn('KeepAlive', config)
                self.assertEqual(config['Umask'], 0o077)
                command.assert_called_once()
                self.assertEqual(command.call_args.args[0][:2], ['launchctl', 'bootstrap'])


if __name__ == '__main__':
    unittest.main()
