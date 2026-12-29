"""Read only Compose header settings. Never print arbitrary values or paths."""
import argparse
import json
from pathlib import Path
import sys
import yaml


class UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        keys = [self.construct_object(k) for k, _ in node.value if k.tag != 'tag:yaml.org,2002:merge']
        if len(keys) != len(set(keys)):
            raise ValueError('duplicate')
        return super().construct_mapping(node, deep)


def inspect(text):
    service = yaml.load(text, Loader=UniqueLoader)['services']['sub2api']
    env = service.get('environment') or {}
    if isinstance(env, list):
        pairs = [entry.partition('=') for entry in env]
        env = {k: v if sep else None for k, sep, v in pairs}
        if len(env) != len(pairs):
            raise ValueError('duplicate')
    if not isinstance(env, dict):
        raise ValueError('bad environment')
    prefix = 'SECURITY_RESPONSE_HEADERS_'
    def field(name):
        key = prefix + name
        if key not in env:
            return ''
        raw = env[key]
        if raw is None or '$' in str(raw):
            return None
        return str(raw).lower().strip()
    enabled = field('ENABLED')
    def membership(key, header):
        value = field(key)
        if value is None:
            return None
        return header in [part.strip() for part in value.split(',')]
    result = {'scope': 'compose-environment-only', 'env_file': bool(service.get('env_file')),
              'enabled': enabled if enabled in ('true', 'false') else 'unknown'}
    for header in ('x-cpa-route-id', 'x-cpa-image-retried'):
        result[header] = {'additional_allowed': membership('ADDITIONAL_ALLOWED', header),
                          'force_remove': membership('FORCE_REMOVE', header)}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('compose', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(inspect(args.compose.read_text(encoding='utf-8-sig')), indent=2))
    except Exception:
        print('Unreadable or ambiguous Sub2API Compose settings. No configuration printed.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
