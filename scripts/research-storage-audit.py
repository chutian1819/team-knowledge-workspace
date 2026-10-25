#!/usr/bin/env python3
"""Read-only Mac/Colima/Docker capacity inventory. Never prunes or moves data."""
import argparse
import datetime as dt
import json
from pathlib import Path
import shutil
import subprocess
import sys


def command(arguments, timeout=20):
    return subprocess.check_output(arguments, stderr=subprocess.DEVNULL, text=True, timeout=timeout).strip()


def parse_df(text):
    fields = text.strip().splitlines()[-1].split()
    return dict(total_bytes=int(fields[1]) * 1024, used_bytes=int(fields[2]) * 1024,
                free_bytes=int(fields[3]) * 1024, used_percent=int(fields[4].rstrip('%')))


def candidate_images(images, referenced):
    """Only repository-owned, tagged images; preserve dangling/unattributed work."""
    seen, result = set(), []
    for image in images:
        tags = image.get('tags') or []
        if image['id'] in seen or image['id'] in referenced:
            continue
        seen.add(image['id'])
        if not tags or not all(t.startswith('context-workspace/') for t in tags):
            continue
        # Never propose the current release aliases, even when temporarily
        # unused during a deployment. Historical tags still require review.
        if any(t.rsplit(':', 1)[-1] in ('latest', '0.1.0') for t in tags):
            continue
        result.append(image)
    return result


def collect():
    report = dict(checked_at=dt.datetime.now(dt.timezone.utc).isoformat(), read_only=True,
                  warnings=[], errors=[])
    location = Path('/System/Volumes/Data')
    if not location.exists():
        location = Path.home()
    disk = shutil.disk_usage(location)
    report['host'] = dict(total_bytes=disk.total, used_bytes=disk.used, free_bytes=disk.free,
                          used_percent=round(disk.used / disk.total * 100, 1))
    if disk.free < 20 * 1024 ** 3 or disk.used / disk.total >= 0.85:
        report['warnings'].append('本机空间不足：先释放或迁移历史构建；暂不扩大虚拟磁盘。')
    try:
        context = command(['docker', 'context', 'show'])
        report['docker_context'] = context
        report['docker_system_df'] = command(['docker', 'system', 'df'])
        if context == 'colima':
            report['colima'] = json.loads(command(['colima', 'status', '--json']))
            report['docker_disk'] = parse_df(command(['colima', 'ssh', '--', 'df', '-Pk', '/var/lib/docker']))
            if report['docker_disk']['used_percent'] >= 80:
                report['warnings'].append('Docker 数据盘超过 80%；先检查历史镜像与容器，再安排容量调整。')
        ids = command(['docker', 'ps', '-aq']).split()
        containers = []
        if ids:
            fmt = '{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},"logging":{{json .HostConfig.LogConfig}},"running":{{.State.Running}}}'
            containers = [json.loads(line) for line in command(['docker', 'inspect', '--format', fmt, *ids]).splitlines()]
        report['containers'] = containers
        image_ids = list(dict.fromkeys(command(['docker', 'images', '-aq', '--no-trunc']).split()))
        images = []
        if image_ids:
            fmt = '{"id":{{json .Id}},"tags":{{json .RepoTags}},"bytes":{{.Size}},"created":{{json .Created}}}'
            images = [json.loads(line) for line in command(['docker', 'image', 'inspect', '--format', fmt, *image_ids]).splitlines()]
        report['unused_project_image_review_candidates'] = candidate_images(images, {c['image'] for c in containers})
        report['candidate_note'] = '候选不被任何现存容器引用，但可能承担版本回退；先保留当前版本及最近两次可用回退，再按精确标签人工删除。Size 含共享层，不能相加视为可释放量。'
        report['unbounded_project_logs'] = [c['name'] for c in containers if c['name'].startswith('/context-workspace-') and c['logging']['Type'] == 'json-file' and 'max-size' not in c['logging'].get('Config', {})]
        if report['unbounded_project_logs']:
            report['warnings'].append('现存业务容器尚未应用日志轮转；Compose 更新需重建对应容器后才生效。')
    except (subprocess.SubprocessError, OSError, ValueError, KeyError) as error:
        report['errors'].append(type(error).__name__ + ': 无法取得完整 Docker/Colima 状态，请检查运行环境。')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, help='可选 JSON 清单保存路径；不执行清理')
    arguments = parser.parse_args()
    report = collect()
    payload = json.dumps(report, ensure_ascii=False, indent=2) + '\n'
    if arguments.output:
        arguments.output.parent.mkdir(parents=True, exist_ok=True)
        arguments.output.write_text(payload)
        print(str(arguments.output.resolve()))
    else:
        print(payload, end='')
    return 1 if report['errors'] else 0


if __name__ == '__main__':
    sys.exit(main())
