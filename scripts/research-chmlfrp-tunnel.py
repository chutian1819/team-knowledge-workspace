#!/usr/bin/env python3
"""Supervise platform-only ChmlFrp tunnels in the current macOS login session.

No provider resources or DNS records are created/changed. Optional standby
profiles must already serve the SAME public URL; otherwise keep one profile.
"""
import argparse
import datetime as dt
import fcntl
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request

LABEL = 'local.research.chmlfrp'
RUNTIME = Path.home() / 'Library/Application Support/ResearchChmlFrp'
PLIST = Path.home() / 'Library/LaunchAgents' / (LABEL + '.plist')
PUBLIC_URL = 'https://team-aiorigin.owo.lat'
LOCAL_URL = 'http://127.0.0.1:8091'
SOURCE_CLIENT = 'ChmlFrp-0.70.1_261019_darwin_arm64/frpc'
DEFAULTS = dict(interval_seconds=15, failure_threshold=3, startup_grace_seconds=20,
                recovery_cooldown_seconds=60, max_cooldown_seconds=300,
                stable_reset_seconds=300,
                profiles=[dict(name='primary', config='frpc.toml')])


def load_config(folder):
    path = folder / 'watchdog.json'
    value = json.loads(path.read_text()) if path.exists() else {}
    if not isinstance(value, dict) or set(value) - set(DEFAULTS):
        raise ValueError('watchdog.json 含未知配置项')
    config = dict(DEFAULTS, **value)
    limits = dict(interval_seconds=(5, 300), failure_threshold=(2, 10),
                  startup_grace_seconds=(5, 300), recovery_cooldown_seconds=(15, 1800),
                  max_cooldown_seconds=(30, 3600), stable_reset_seconds=(60, 3600))
    for key, (low, high) in limits.items():
        if type(config[key]) is not int or not low <= config[key] <= high:
            raise ValueError('watchdog.json 时间/阈值不在允许范围: ' + key)
    if config['max_cooldown_seconds'] < config['recovery_cooldown_seconds']:
        raise ValueError('max_cooldown_seconds 不能小于 recovery_cooldown_seconds')
    profiles = config['profiles']
    if not isinstance(profiles, list) or not 1 <= len(profiles) <= 4:
        raise ValueError('必须配置 1–4 个已开通的隧道')
    names, files = set(), set()
    for profile in profiles:
        if not isinstance(profile, dict) or set(profile) - {'name', 'config', 'same_public_url_verified'}:
            raise ValueError('隧道配置项错误')
        name, filename = profile.get('name', ''), profile.get('config', '')
        if not re.fullmatch(r'[a-z0-9_-]{1,40}', name) or name in names:
            raise ValueError('隧道名称必须唯一并仅含小写字母、数字、下划线或短横线')
        if not re.fullmatch(r'[a-zA-Z0-9_-]+\.toml', filename) or filename in files:
            raise ValueError('隧道配置必须是当前目录内唯一的 TOML 文件')
        if len(profiles) > 1 and profile.get('same_public_url_verified') is not True:
            raise ValueError('备用切换须先验证每个节点均可承载固定域名，不能只更换 Frpc 地址')
        target = folder / filename
        if not target.is_file() or target.is_symlink():
            raise ValueError('缺少隧道配置文件: ' + filename)
        names.add(name)
        files.add(filename)
    return config


def save_status(state, **extra):
    data = dict(state=state, url=PUBLIC_URL, provider='ChmlFrp',
                updated_at=dt.datetime.now(dt.timezone.utc).isoformat(), **extra)
    # Client-profile recovery does not change the provider's DNS target.
    # Keep this explicit even if a future configuration lists multiple clients.
    data['dns_failover_configured'] = False
    data['dns_failover_blocked_reason'] = (
        '未验证可长期使用的 ChmlFrp 管理 API 认证；备用节点与 DNS 切换尚未配置。')
    target = RUNTIME / 'status.json'
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    temporary.chmod(0o600)
    temporary.replace(target)


def healthy(url):
    try:
        request = urllib.request.Request(url + '/api/v1/auth/config',
                                         headers={'X-Forwarded-Proto': 'https'})
        with urllib.request.urlopen(request, timeout=5) as response:
            if response.status != 200:
                return False
            raw = response.read(65537)
            if len(raw) > 65536:
                return False
            payload = json.loads(raw)
        return isinstance(payload, dict) and payload.get('registration_mode') in ('invite_register', 'invite_only')
    except Exception:
        return False


class RecoveryPolicy:
    """Pure state machine: never restart a healthy tunnel or a failed backend."""
    def __init__(self, config, now):
        self.config = config
        self.active = 0
        self.failures = 0
        self.recoveries = 0
        self.retry_at = now + config['startup_grace_seconds']
        self.healthy_since = None

    def observe(self, now, local_ok, public_ok, process_alive):
        if not local_ok:
            self.failures = 0
            self.healthy_since = None
            return 'backend_unavailable'
        if public_ok and process_alive:
            self.failures = 0
            if self.healthy_since is None:
                self.healthy_since = now
            if now - self.healthy_since >= self.config['stable_reset_seconds']:
                self.recoveries = 0
            return 'connected'
        self.healthy_since = None
        self.failures += 1
        # An exited client is certain failure; do not wait three probe cycles.
        if now < self.retry_at or (process_alive and self.failures < self.config['failure_threshold']):
            return 'degraded'
        # First repair is an in-place restart. If it fails, try the next
        # preprovisioned profile. Stay on a working standby (no flapping back).
        action = 'restart'
        if self.recoveries and len(self.config['profiles']) > 1:
            self.active = (self.active + 1) % len(self.config['profiles'])
            action = 'switch'
        cooldown = min(self.config['max_cooldown_seconds'],
                       self.config['recovery_cooldown_seconds'] * 2 ** min(self.recoveries, 8))
        self.retry_at = now + cooldown
        self.failures = 0
        self.recoveries += 1
        return action


def logger_for(name, filename):
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = RotatingFileHandler(RUNTIME / filename, maxBytes=5 * 1024 * 1024,
                                  backupCount=2, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
    logger.addHandler(handler)
    return logger


def start_client(profile, client_log):
    child = subprocess.Popen([str(RUNTIME / 'frpc'), '-c', str(RUNTIME / profile['config'])],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, cwd=str(RUNTIME))
    def drain():
        try:
            while True:
                # Bound each read so a malformed/unbroken client line cannot
                # consume unbounded RAM or bypass the log-size cap.
                line = child.stdout.readline(8192)
                if not line:
                    break
                client_log.info('%s', line.decode('utf-8', errors='replace').rstrip())
        finally:
            child.stdout.close()
    thread = threading.Thread(target=drain, daemon=True)
    thread.start()
    return child, thread


def stop_client(child, thread):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)
    thread.join(timeout=5)


def running():
    return subprocess.run(['launchctl', 'print', f'gui/{os.getuid()}/{LABEL}'],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def bound_launch_logs():
    # launchd owns these descriptors. Truncate in place on each process start,
    # before parsing configuration, so repeated startup failures stay bounded.
    for name in ('launch.log', 'launch-error.log'):
        path = RUNTIME / name
        if path.is_file() and path.stat().st_size > 5 * 1024 * 1024:
            with path.open('r+') as handle:
                handle.truncate(0)


def run(stop_event=None):
    os.umask(0o077)
    RUNTIME.mkdir(parents=True, exist_ok=True, mode=0o700)
    bound_launch_logs()
    lock = (RUNTIME / 'watchdog.lock').open('a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return 0
    config = load_config(RUNTIME)
    log = logger_for('watchdog', 'watchdog.log')
    client_log = logger_for('frpc', 'frpc.log')
    stopping = stop_event if stop_event is not None else threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    # Parent stays alive during client replacement, preserving idle-sleep block.
    awake = subprocess.Popen(['/usr/bin/caffeinate', '-i', '-w', str(os.getpid())])
    child = thread = None
    policy = RecoveryPolicy(config, time.monotonic())
    previous = None
    try:
        child, thread = start_client(config['profiles'][0], client_log)
        save_status('connecting', pid=child.pid, active_profile=config['profiles'][0]['name'])
        while not stopping.is_set():
            local_ok = healthy(LOCAL_URL)
            public_ok = healthy(PUBLIC_URL) if local_ok else False
            if stopping.is_set():
                break
            now = time.monotonic()
            action = policy.observe(now, local_ok, public_ok, child.poll() is None)
            profile = config['profiles'][policy.active]
            if action in ('restart', 'switch'):
                log.warning('%s profile=%s attempt=%d', action, profile['name'], policy.recoveries)
                stop_client(child, thread)
                if stopping.is_set():
                    break
                child, thread = start_client(profile, client_log)
                public_ok = False  # Replacement has not passed a probe yet.
            state = 'recovering' if action in ('restart', 'switch') else action
            if state != previous:
                log.info('state=%s profile=%s', state, profile['name'])
                previous = state
            free = shutil.disk_usage(RUNTIME).free
            save_status(state, pid=child.pid, active_profile=profile['name'],
                        available_profiles=len(config['profiles']),
                        public_https_verified=public_ok, local_backend_verified=local_ok,
                        consecutive_failures=policy.failures, recovery_attempts=policy.recoveries,
                        next_recovery_in_seconds=max(0, round(policy.retry_at - now)),
                        host_free_bytes=free, host_storage_warning=free < 20 * 1024 ** 3)
            stopping.wait(config['interval_seconds'])
        return 0
    finally:
        if child is not None:
            stop_client(child, thread)
        awake.terminate()
        awake.wait(timeout=5)
        save_status('stopped')
        lock.close()


def prepare():
    root = Path(__file__).resolve().parents[1]
    source = root / '.research-private/chmlfrp'
    config = load_config(source)
    binary = source / SOURCE_CLIENT
    if not binary.is_file():
        raise RuntimeError('缺少官方 Frpc 客户端')
    # Verify every source before touching a running installation. Never print
    # validation output: Frpc may include private configuration in diagnostics.
    for profile in config['profiles']:
        result = subprocess.run([str(binary), 'verify', '-c', str(source / profile['config'])],
                                capture_output=True, timeout=15)
        if result.returncode:
            raise RuntimeError('Frpc 配置校验失败: ' + profile['name'])
    return source, binary, config


def install(source, binary, config):
    RUNTIME.mkdir(parents=True, exist_ok=True, mode=0o700)
    RUNTIME.chmod(0o700)
    pairs = [(binary, RUNTIME / 'frpc'), (Path(__file__).resolve(), RUNTIME / 'tunnel.py')]
    pairs += [(source / p['config'], RUNTIME / p['config']) for p in config['profiles']]
    for original, destination in pairs:
        temporary = destination.with_suffix(destination.suffix + '.new')
        shutil.copy2(original, temporary)
        temporary.chmod(0o700 if destination.name == 'frpc' else 0o600)
        temporary.replace(destination)
    config_path = RUNTIME / 'watchdog.json'
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + '\n')
    config_path.chmod(0o600)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    with PLIST.open('wb') as handle:
        plistlib.dump(dict(Label=LABEL,
            ProgramArguments=['/usr/bin/python3', str(RUNTIME / 'tunnel.py'), 'run'],
            WorkingDirectory=str(RUNTIME), RunAtLoad=True, KeepAlive=True,
            ThrottleInterval=30, Umask=0o077,
            StandardOutPath=str(RUNTIME / 'launch.log'),
            StandardErrorPath=str(RUNTIME / 'launch-error.log')), handle)
    PLIST.chmod(0o600)


def unload():
    if running():
        subprocess.run(['launchctl', 'bootout', f'gui/{os.getuid()}/{LABEL}'], check=True)
        deadline = time.monotonic() + 30
        while running():
            if time.monotonic() >= deadline:
                raise RuntimeError('隧道仍在退出，请稍后再启动。')
            time.sleep(0.25)


def start(replace=False):
    if running() and not replace:
        status()
        print('更新守护程序请执行 restart。')
        return
    if not healthy(LOCAL_URL):
        raise RuntimeError('请先启动平台及限制公开注册的公网网关。')
    source, binary, config = prepare()
    if replace:
        unload()
    install(source, binary, config)
    subprocess.run(['launchctl', 'bootstrap', f'gui/{os.getuid()}', str(PLIST)], check=True)
    print('ChmlFrp 自动守护已启动：' + PUBLIC_URL)
    print('每 ' + str(config['interval_seconds']) + ' 秒检测；连续失败后自愈。备用节点数量：' + str(len(config['profiles']) - 1))


def restart():
    start(replace=True)


def stop():
    unload()
    PLIST.unlink(missing_ok=True)
    if RUNTIME.exists():
        save_status('stopped')
    print('ChmlFrp 公网入口已关闭；本机平台、文件和证书保留。')


def status():
    print('固定访问地址：' + PUBLIC_URL)
    if not running():
        print('状态：隧道未启动。')
        return
    print('状态：' + ('HTTPS 访问正常' if healthy(PUBLIC_URL) else '公网暂不可达，请查看 watchdog.log'))
    path = RUNTIME / 'status.json'
    if path.exists():
        value = json.loads(path.read_text())
        print('守护状态：' + str(value.get('state')) + '；备用节点：' +
              str(max(0, value.get('available_profiles', 1) - 1)))
        if value.get('dns_failover_configured') is not True:
            print('跨节点 DNS 自动切换：未启用；当前运行 Frpc 故障自愈。')
    print('Mac 需保持开机、联网、用户已登录，且 Colima 和平台正在运行。')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('start', 'restart', 'stop', 'status', 'run', 'check'))
    args = parser.parse_args()
    try:
        if args.action == 'check':
            _, _, config = prepare()
            print('配置校验通过；可用隧道配置：' + str(len(config['profiles'])))
            result = 0
        else:
            result = globals()[args.action]()
        sys.exit(result if isinstance(result, int) else 0)
    except Exception as error:
        print('操作未完成：' + str(error), file=sys.stderr)
        sys.exit(1)
