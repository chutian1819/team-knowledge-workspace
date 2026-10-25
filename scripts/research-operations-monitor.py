#!/usr/bin/env python3
"""Install a read-only 15-minute capacity/guard inventory in macOS launchd."""
import argparse
import datetime as dt
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import time

LABEL = 'local.research.operations'
RUNTIME = Path.home() / 'Library/Application Support/ResearchOperations'
PLIST = Path.home() / 'Library/LaunchAgents' / (LABEL + '.plist')
TUNNEL_STATUS = Path.home() / 'Library/Application Support/ResearchChmlFrp/status.json'


def run(collector=None):
    os.umask(0o077)
    RUNTIME.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in ('launch.log', 'launch-error.log'):
        path = RUNTIME / name
        if path.is_file() and path.stat().st_size > 1024 * 1024:
            with path.open('r+') as handle:
                handle.truncate(0)
    with (RUNTIME / 'monitor.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        if collector is None:
            path = Path(__file__).with_name('research-storage-audit.py')
            spec = importlib.util.spec_from_file_location('research_storage_audit', path)
            storage = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(storage)
            collector = storage.collect
        report = collector()
        if TUNNEL_STATUS.is_file():
            try:
                tunnel = json.loads(TUNNEL_STATUS.read_text())
                report['tunnel'] = tunnel
                updated = dt.datetime.fromisoformat(tunnel['updated_at'])
                age = (dt.datetime.now(dt.timezone.utc) - updated).total_seconds()
                report['tunnel_status_age_seconds'] = max(0, round(age))
                if age > 120:
                    report['warnings'].append('隧道守护状态超过 2 分钟未更新。')
                if tunnel.get('state') != 'connected':
                    report['warnings'].append('隧道状态异常：' + str(tunnel.get('state')))
            except (ValueError, KeyError, TypeError):
                report['warnings'].append('无法解析隧道守护状态。')
        else:
            report['warnings'].append('未找到隧道守护状态。')
        report['next_check_after_seconds'] = 900
        report['monitor_policy'] = '只读检查，无自动删镜像/卷、无自动扩盘、无自动重启数据库。隧道自愈由独立15秒守护负责。'
        target = RUNTIME / 'status.json'
        temporary = target.with_suffix('.tmp')
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        previous = {}
        if target.exists():
            try:
                previous = json.loads(target.read_text())
            except ValueError:
                pass
        changed = any(previous.get(k) != report.get(k) for k in ('warnings', 'errors'))
        if changed:
            log = RUNTIME / 'events.jsonl'
            if log.exists() and log.stat().st_size > 1024 * 1024:
                log.replace(RUNTIME / 'events.previous.jsonl')
            with log.open('a') as handle:
                handle.write(json.dumps({k: report[k] for k in ('checked_at', 'warnings', 'errors')}, ensure_ascii=False) + '\n')
        temporary.replace(target)
        return 1 if report['errors'] else 0


def installed():
    return subprocess.run(['launchctl', 'print', f'gui/{os.getuid()}/{LABEL}'],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def install():
    os.umask(0o077)
    RUNTIME.mkdir(parents=True, exist_ok=True, mode=0o700)
    RUNTIME.chmod(0o700)
    source = Path(__file__).resolve().parent
    for filename in ('research-operations-monitor.py', 'research-storage-audit.py'):
        destination = RUNTIME / filename
        temporary = destination.with_suffix('.new')
        shutil.copy2(source / filename, temporary)
        temporary.chmod(0o600)
        temporary.replace(destination)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    with PLIST.open('wb') as handle:
        plistlib.dump(dict(Label=LABEL,
            ProgramArguments=['/usr/bin/python3', str(RUNTIME / 'research-operations-monitor.py'), 'run'],
            WorkingDirectory=str(RUNTIME), StartInterval=900, RunAtLoad=True,
            ProcessType='Background', LowPriorityIO=True, Umask=0o077,
            EnvironmentVariables=dict(PATH='/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'),
            StandardOutPath=str(RUNTIME / 'launch.log'),
            StandardErrorPath=str(RUNTIME / 'launch-error.log')), handle)
    PLIST.chmod(0o600)
    if installed():
        subprocess.run(['launchctl', 'bootout', f'gui/{os.getuid()}/{LABEL}'], check=True)
        deadline = time.monotonic() + 20
        while installed():
            if time.monotonic() >= deadline:
                raise RuntimeError('旧检查任务仍在退出')
            time.sleep(0.25)
    subprocess.run(['launchctl', 'bootstrap', f'gui/{os.getuid()}', str(PLIST)], check=True)
    print('每 15 分钟只读容量检查已启用：' + str(RUNTIME / 'status.json'))


def stop():
    if installed():
        subprocess.run(['launchctl', 'bootout', f'gui/{os.getuid()}/{LABEL}'], check=True)
    PLIST.unlink(missing_ok=True)
    print('定期只读检查已停止；保留最近检查结果。')


def status():
    path = RUNTIME / 'status.json'
    if not path.exists():
        print('尚无检查结果。')
        return 1
    report = json.loads(path.read_text())
    print(json.dumps({key: report.get(key) for key in ('checked_at', 'host', 'docker_disk', 'warnings', 'errors', 'tunnel_status_age_seconds')}, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('install', 'run', 'status', 'stop'))
    args = parser.parse_args()
    try:
        code = globals()[args.action]()
        sys.exit(code if isinstance(code, int) else 0)
    except Exception as error:
        print('检查未完成：' + type(error).__name__, file=sys.stderr)
        sys.exit(1)
