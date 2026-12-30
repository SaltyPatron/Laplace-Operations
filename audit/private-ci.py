#!/usr/bin/env python3
"""Check the selected repositories without resolving runner expressions or using the network."""
from pathlib import Path
import re
import sys

import yaml

BLOCKED = re.compile(
    r'(?:upload|download)-artifact|actions/cache(?:/[^@\s]+)?@|action-gh-release|release-action@|'
    r'gh\s+(?:release\s+(?:create|upload|download)|run\s+download)|'
    r'uploads\.github\.com|LAPLACE_ARTIFACT_UPLOAD|/releases/[^/\s]+/assets\b',
    re.I)


def inspect(root):
    directory = root / '.github'
    workflows = sorted((directory / 'workflows').glob('*.y*ml'))
    if not workflows:
        raise ValueError(f'{root}: no workflows to check')
    count = 0
    for path in workflows + sorted((directory / 'actions').rglob('action.y*ml')):
        raw = path.read_text(encoding='utf-8')
        doc = yaml.safe_load(raw)
        if BLOCKED.search(raw) or BLOCKED.search(str(doc)):
            raise ValueError(f'{path}: external artifact or release transfer')
        if path not in workflows:
            continue
        for name, job in doc['jobs'].items():
            if 'uses' in job:
                source = job['uses']
                if not source.startswith('./.github/workflows/') or root / source not in workflows:
                    raise ValueError(f'{path}/{name}: unchecked workflow {source}')
                continue
            labels = job.get('runs-on')
            if isinstance(labels, dict):
                labels = labels.get('labels')
            if isinstance(labels, str):
                labels = [labels]
            if not isinstance(labels, list) or 'self-hosted' not in labels:
                raise ValueError(f'{path}/{name}: no literal self-hosted requirement')
            count += 1
    print(f'{root}: {len(workflows)} workflows, {count} self-hosted jobs')


if __name__ == '__main__':
    for repo in sys.argv[1:] or ['.']:
        inspect(Path(repo))
