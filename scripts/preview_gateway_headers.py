"""Preview a narrow Sub2API header override without changing Compose or the data volume."""
import argparse
import json
import re
from pathlib import Path
import sys
import yaml

if __package__:
    from .check_gateway_headers import UniqueLoader
else:
    from check_gateway_headers import UniqueLoader


HEADERS = ('x-cpa-route-id', 'x-cpa-image-retried')
PREFIX = 'SECURITY_RESPONSE_HEADERS_'


def plan(compose, config=None, *, trusted_gateway_only=False):
    root = yaml.load(compose, Loader=UniqueLoader)
    service = root['services']['sub2api']
    result = {'scope': 'local-preview-only', 'blockers': []}
    blocked = result['blockers']
    if not trusted_gateway_only:
        blocked.append('gateway-trust-unverified')
    if config is None:
        blocked.append('runtime-config-unknown')
    if service.get('env_file') or service.get('extends') or root.get('include'):
        blocked.append('unresolved-compose-input')
    env = service.get('environment', {})
    if isinstance(env, list):
        pairs = [item.partition('=') for item in env]
        env = {key: value if sep else None for key, sep, value in pairs}
        if len(env) != len(pairs) or any('$' in key for key in env):
            raise ValueError('ambiguous environment')
    if not isinstance(env, dict):
        raise ValueError('invalid environment')
    data = yaml.load(config, Loader=UniqueLoader) if config is not None else {}
    fields = data.get('security', {}).get('response_headers', {})
    if not isinstance(fields, dict):
        raise ValueError('invalid response header settings')
    for mapping in (data, data.get('security', {}), fields):
        if any(not isinstance(key, str) or key != key.lower() or '.' in key for key in mapping):
            blocked.append('ambiguous-config-keys')
            break

    def setting(name, default):
        key = PREFIX + name.upper()
        value = env.get(key, fields.get(name, default))
        if key in env and (value is None or not str(value).strip() or '$' in str(value)):
            blocked.append('unresolved-' + name)
            return default
        if name == 'enabled':
            return str(value).lower() == 'true'
        if key in env and isinstance(value, str):
            value = value.split(',')
        if not isinstance(value, list) or any(not isinstance(x, str) or not re.fullmatch(r'[A-Za-z0-9-]+', x.strip()) for x in value):
            blocked.append('ambiguous-' + name)
            return []
        return [x.strip().lower() for x in value]

    if not setting('enabled', True):
        blocked.append('filter-disabled')
    allowed = setting('additional_allowed', [])
    removed = setting('force_remove', [])
    if set(removed).intersection(HEADERS):
        blocked.append('force-remove-conflict')
    result['missing'] = [header for header in HEADERS if header not in allowed]
    if result['missing'] and set(allowed).difference(HEADERS):
        blocked.append('preserve-custom-allowlist')
    if not blocked and result['missing']:
        result['preview'] = {'services': {'sub2api': {'environment': {
            PREFIX + 'ADDITIONAL_ALLOWED': ','.join(HEADERS)}}}}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('compose', type=Path)
    parser.add_argument('--runtime-config', type=Path)
    parser.add_argument('--trusted-gateway-only', action='store_true',
                        help='Only for a service exclusively backed by a verified, sanitizing gateway')
    args = parser.parse_args()
    try:
        config = args.runtime_config.read_text('utf-8-sig') if args.runtime_config else None
        result = plan(args.compose.read_text('utf-8-sig'), config,
                      trusted_gateway_only=args.trusted_gateway_only)
    except Exception:
        print('Ambiguous or unreadable settings. No values printed.', file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 2 if result['blockers'] else 0


if __name__ == '__main__':
    sys.exit(main())
