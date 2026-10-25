#!/usr/bin/env python3
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import signal
import sys
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('tunnel', Path(__file__).with_name('research-chmlfrp-tunnel.py'))
tunnel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tunnel)


class RecoveryTests(unittest.TestCase):
    def policy(self, profiles=1):
        config = dict(tunnel.DEFAULTS, profiles=[{'name': str(n)} for n in range(profiles)])
        return tunnel.RecoveryPolicy(config, 0)

    def test_transient_failure_does_not_restart_and_success_resets_count(self):
        p = self.policy()
        self.assertEqual(p.observe(25, True, False, True), 'degraded')
        self.assertEqual(p.observe(40, True, False, True), 'degraded')
        self.assertEqual(p.observe(55, True, True, True), 'connected')
        self.assertEqual(p.failures, 0)

    def test_three_failures_restart_then_backoff(self):
        p = self.policy()
        for now in (20, 35):
            self.assertEqual(p.observe(now, True, False, True), 'degraded')
        self.assertEqual(p.observe(50, True, False, True), 'restart')
        self.assertEqual(p.retry_at, 110)
        for now in (65, 80, 95):
            self.assertEqual(p.observe(now, True, False, True), 'degraded')
        self.assertEqual(p.observe(110, True, False, True), 'restart')
        self.assertEqual(p.retry_at, 230)

    def test_failed_backend_never_restarts_tunnel(self):
        p = self.policy(2)
        for now in range(100, 2000, 30):
            self.assertEqual(p.observe(now, False, False, False), 'backend_unavailable')
        self.assertEqual(p.recoveries, 0)
        self.assertEqual(p.active, 0)

    def test_crashed_client_recovers_without_probe_threshold(self):
        p = self.policy()
        self.assertEqual(p.observe(21, True, False, False), 'restart')
        self.assertEqual(p.observe(22, True, False, False), 'degraded')

    def test_failed_repair_switches_and_does_not_fail_back_when_healthy(self):
        p = self.policy(2)
        self.assertEqual(p.observe(21, True, False, False), 'restart')
        self.assertEqual(p.active, 0)
        self.assertEqual(p.observe(81, True, False, False), 'switch')
        self.assertEqual(p.active, 1)
        for now in (90, 100, 390):
            self.assertEqual(p.observe(now, True, True, True), 'connected')
            self.assertEqual(p.active, 1)
        self.assertEqual(p.recoveries, 0)

    def test_broken_standby_returns_to_primary_without_fast_flapping(self):
        p = self.policy(2)
        p.observe(21, True, False, False)
        p.observe(81, True, False, False)
        self.assertEqual(p.observe(201, True, False, False), 'switch')
        self.assertEqual(p.active, 0)
        self.assertEqual(p.retry_at, 441)

    def test_cooldown_is_capped(self):
        p = self.policy()
        for n in range(20):
            now = 1000 * (n + 1)
            p.observe(now, True, False, False)
            self.assertLessEqual(p.retry_at - now, 300)

    def test_grace_prevents_startup_restart(self):
        p = self.policy()
        for now in (0, 5, 10, 19):
            self.assertEqual(p.observe(now, True, False, False), 'degraded')
        self.assertEqual(p.observe(20, True, False, False), 'restart')


class ConfigurationTests(unittest.TestCase):
    def test_status_does_not_confuse_client_profiles_with_dns_failover(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            with patch.object(tunnel, 'RUNTIME', folder):
                tunnel.save_status('connected', available_profiles=2)
            status = json.loads((folder / 'status.json').read_text())
            self.assertIs(status['dns_failover_configured'], False)
            self.assertIn('管理 API 认证', status['dns_failover_blocked_reason'])

    def test_default_single_profile_works_without_optional_config(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            (folder / 'frpc.toml').touch()
            self.assertEqual(len(tunnel.load_config(folder)['profiles']), 1)

    def test_failover_requires_same_public_url_verification(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            for file in ('frpc.toml', 'standby.toml'):
                (folder / file).touch()
            config = {'profiles': [dict(name='primary', config='frpc.toml'),
                                   dict(name='standby', config='standby.toml')]}
            (folder / 'watchdog.json').write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError, '固定域名'):
                tunnel.load_config(folder)
            for p in config['profiles']:
                p['same_public_url_verified'] = True
            (folder / 'watchdog.json').write_text(json.dumps(config))
            self.assertEqual(len(tunnel.load_config(folder)['profiles']), 2)

    def test_path_traversal_and_unknown_options_are_rejected(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            for config in ({'profiles': [dict(name='primary', config='../secret.toml')]},
                           {'dns_update_command': 'anything'}):
                (folder / 'watchdog.json').write_text(json.dumps(config))
                with self.assertRaises(ValueError):
                    tunnel.load_config(folder)

    def test_health_rejects_unsafe_registration_and_unrelated_response(self):
        for body in (b'{"registration_mode":"open"}', b'[]', b'x' * 65537):
            response = unittest.mock.MagicMock()
            response.status = 200
            response.read.return_value = body
            with patch.object(tunnel.urllib.request, 'urlopen') as opened:
                opened.return_value.__enter__.return_value = response
                self.assertFalse(tunnel.healthy('https://example.invalid'))


class SupervisorIntegrationTests(unittest.TestCase):
    def test_real_child_is_replaced_and_shutdown_is_clean_without_network(self):
        class StopAfterFourCycles:
            cycles = 0
            stopped = False
            def is_set(self):
                return self.stopped
            def set(self):
                self.stopped = True
            def wait(self, _seconds):
                self.cycles += 1
                if self.cycles == 4:
                    self.stopped = True

        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            (folder / 'frpc.toml').touch()
            binary = folder / 'frpc'
            binary.write_text('#!' + sys.executable + '\nimport time\nprint("isolated child ready", flush=True)\ntime.sleep(120)\n')
            binary.chmod(0o700)
            children, states = [], []
            real_popen = tunnel.subprocess.Popen
            def isolated_popen(args, **kwargs):
                if args[0] == '/usr/bin/caffeinate':
                    args = [sys.executable, '-c', 'import time; time.sleep(120)']
                child = real_popen(args, **kwargs)
                children.append(child)
                return child
            old_term, old_int = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
            try:
                with patch.object(tunnel, 'RUNTIME', folder), \
                     patch.object(tunnel.subprocess, 'Popen', side_effect=isolated_popen), \
                     patch.object(tunnel, 'healthy', side_effect=[True, False, True, False, True, False, True, True]), \
                     patch.object(tunnel.time, 'monotonic', side_effect=[0, 25, 40, 55, 70]), \
                     patch.object(tunnel, 'save_status', side_effect=lambda state, **_: states.append(state)):
                    self.assertEqual(tunnel.run(StopAfterFourCycles()), 0)
                self.assertEqual(states, ['connecting', 'degraded', 'degraded', 'recovering', 'connected', 'stopped'])
                self.assertEqual(len(children), 3)  # awake helper + two clients
                self.assertTrue(all(child.poll() is not None for child in children))
                self.assertIn('restart profile=primary', (folder / 'watchdog.log').read_text())
            finally:
                signal.signal(signal.SIGTERM, old_term)
                signal.signal(signal.SIGINT, old_int)
                for logger in (tunnel.logging.getLogger('watchdog'), tunnel.logging.getLogger('frpc')):
                    for handler in list(logger.handlers):
                        handler.close()
                        logger.removeHandler(handler)
                for child in children:
                    if child.poll() is None:
                        child.kill()
                        child.wait()


if __name__ == '__main__':
    unittest.main()
