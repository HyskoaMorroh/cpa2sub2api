"""Read-only comparison/audit of Sub2API account and group snapshots.

Returns counts, opaque runtime hashes/route ids and local row ordinals only.
No network access and no credential values. The CLI reads local JSON snapshots
and can check ``extra.cpa2sub2api_official_runtime.source_sha256`` against an
expected source (explicit sha256, generated-release plan, or config.yaml).
"""
from collections import Counter, defaultdict
import argparse
import hashlib
import json
import re
import sys
from urllib.parse import urlsplit

from build_sub2api_release import _account_group_ids, _marker_identity

_RUNTIME_MARKER = "cpa2sub2api_official_runtime"
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_ROUTE_ID_HEX = re.compile(r"^[0-9a-f]{40}$")


def _index(accounts):
    if not isinstance(accounts, (list, tuple)):
        raise ValueError('account snapshot must be a list')
    rows = defaultdict(list)
    unmanaged = 0
    for row in accounts:
        try:
            identity = _marker_identity(row) if isinstance(row, dict) else None
        except (AttributeError, TypeError, ValueError):
            identity = None
        if identity is None:
            unmanaged += 1
        else:
            try:
                rows[identity].append(row)
            except TypeError:
                unmanaged += 1
    return rows, unmanaged


def _named_groups(row, groups):
    ids = _account_group_ids(row, groups) if isinstance(groups, dict) else None
    if ids is None:
        return None
    names = [groups[i] for i in ids]
    return sorted(names) if all(isinstance(name, str) for name in names) else None


def _group_audit(x, y, maps, unique, *, duplicates_a=0, duplicates_b=0,
                 unmanaged_a=0, unmanaged_b=0):
    """Report group roster and per-account membership drift without identifiers."""
    left, right = (set(mapping.values()) for mapping in maps)
    numbers = {name: n for n, name in enumerate(sorted(left | right), 1)}

    def refs(names):
        return sorted(numbers[name] for name in names)

    report = {'missing_group_A': refs(right - left), 'missing_group_B': refs(left - right),
              'matched_equal': 0, 'unknown': [], 'changes': [],
              'unpaired': {'only_A': len(x.keys() - y.keys()),
                           'only_B': len(y.keys() - x.keys()),
                           'duplicate_A': duplicates_a, 'duplicate_B': duplicates_b,
                           'unmanaged_A': unmanaged_a, 'unmanaged_B': unmanaged_b}}
    for ordinal, key in enumerate(unique, 1):
        a = _named_groups(x[key][0], maps[0])
        b = _named_groups(y[key][0], maps[1])
        row = {'ordinal': ordinal, 'account_ref': _route_for_identity(key)[:16]}
        unknown = [side for side, names in [('A', a), ('B', b)]
                   if names is None or len(names) != len(set(names))]
        if unknown:
            report['unknown'].append(dict(row, sides=unknown))
            continue
        if a == b:
            report['matched_equal'] += 1
            continue
        only_a, only_b = set(a) - set(b), set(b) - set(a)
        report['changes'].append(dict(row, missing_group_A=refs(only_b - left),
                                      missing_group_B=refs(only_a - right),
                                      missing_member_A=refs(only_b & left),
                                      missing_member_B=refs(only_a & right)))
    return report


def _runtime_marker(row):
    extra = row.get('extra') if isinstance(row, dict) else None
    marker = extra.get(_RUNTIME_MARKER) if isinstance(extra, dict) else None
    return marker if isinstance(marker, dict) else {}


def _runtime_text(marker, key):
    value = marker.get(key)
    return value if isinstance(value, str) else None


def _fields(row, groups):
    cred = row.get('credentials')
    if not isinstance(cred, dict):
        cred = {}
    extra = row.get('extra')
    if not isinstance(extra, dict):
        extra = {}
    info = {key:row.get(key) for key in ('platform','type','concurrency','priority','load_factor',
             'rate_multiplier','status','schedulable','auto_pause_on_expired','expires_at','quota_dimension')}
    info.update({key:cred.get(key) for key in ('base_url','model_mapping','model_whitelist',
        'header_override_enabled','header_overrides','custom_error_codes_enabled',
        'custom_error_codes','temp_unschedulable_enabled','temp_unschedulable_rules')})
    info['group_names'] = _named_groups(row, groups)
    info['credential_present'] = (row.get('credentials_status') or {}).get('has_api_key') if isinstance(row.get('credentials_status'),dict) else None
    info['source_priority'] = extra.get('cpa_source_priority')
    runtime = _runtime_marker(row)
    info['runtime_source_sha256'] = _runtime_text(runtime, 'source_sha256')
    info['runtime_route_id'] = _runtime_text(runtime, 'route_id')
    return info


def _valid_sha256(value):
    return isinstance(value, str) and bool(_SHA256_HEX.fullmatch(value.lower()))


def _expected_source(planned, explicit):
    """Return (sha256 or None, origin, plan sources). Explicit always wins."""
    sources = set()
    for row in planned:
        source = _runtime_text(_runtime_marker(row), 'source_sha256')
        if _valid_sha256(source):
            sources.add(source.lower())
    sources = sorted(sources)
    if explicit is not None:
        value = explicit.strip().lower() if isinstance(explicit, str) else ''
        if not _SHA256_HEX.fullmatch(value):
            raise ValueError('expected_source_sha256 must be 64 hexadecimal characters')
        return value, 'argument', sources
    if len(sources) == 1:
        return sources[0], 'plan', sources
    return None, ('plan_conflict' if sources else None), sources


def _route_for_identity(identity):
    # Same canonical json digest and 40-character prefix as
    # official_cpa_runtime.build_plan; kept local so this read-only audit does
    # not import the runtime/relay package.
    payload = json.dumps(list(identity), ensure_ascii=False, sort_keys=True,
                         separators=(',', ':'), allow_nan=False).encode('utf-8')
    return hashlib.sha256(payload).hexdigest()[:40]


def _runtime_source_summary(rows, expected):
    """Count managed/runtime-marked rows by source_sha256 and route_id.

    Only opaque identifiers and counts are returned. ``source_matched``,
    ``source_stale`` and ``source_not_matching`` are None without an expected
    source; ``source_not_matching`` also counts audited rows with no readable
    runtime source so it is exactly the number needing attention.
    """
    summary = {
        'accounts': len(rows),
        'managed': 0,
        'runtime_marked': 0,
        'audited': 0,
        'source_present': 0,
        'source_matched': None if expected is None else 0,
        'source_stale': None if expected is None else 0,
        'source_missing': 0,
        'source_not_matching': None if expected is None else 0,
        'route_present': 0,
        'route_missing': 0,
        'route_identity_mismatch': 0,
        'route_identity_unverified': 0,
        'observed_sources': {},
    }
    sources = Counter()
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            identity = _marker_identity(row)
        except (AttributeError, TypeError, ValueError):
            identity = None
        if identity is not None:
            summary['managed'] += 1
        marker = _runtime_marker(row)
        if marker:
            summary['runtime_marked'] += 1
        if identity is None and not marker:
            continue
        summary['audited'] += 1
        source = _runtime_text(marker, 'source_sha256')
        route = _runtime_text(marker, 'route_id')
        if _valid_sha256(source):
            source = source.lower()
            summary['source_present'] += 1
            sources[source] += 1
            if expected is not None:
                if source == expected:
                    summary['source_matched'] += 1
                else:
                    summary['source_stale'] += 1
        else:
            summary['source_missing'] += 1
        if isinstance(route, str) and _ROUTE_ID_HEX.fullmatch(route.lower()):
            summary['route_present'] += 1
            if identity is None:
                summary['route_identity_unverified'] += 1
            elif route.lower() != _route_for_identity(identity):
                summary['route_identity_mismatch'] += 1
        else:
            summary['route_missing'] += 1
    if expected is not None:
        summary['source_not_matching'] = summary['source_stale'] + summary['source_missing']
    summary['observed_sources'] = dict(sorted(sources.items()))
    return summary


def compare(left, right, planned=(), *, expected_source_sha256=None):
    if (not isinstance(left, (tuple, list)) or len(left) != 2
            or not isinstance(right, (tuple, list)) or len(right) != 2):
        raise ValueError('snapshot must contain account rows and groups')
    if planned is None:
        planned = ()
    if not isinstance(planned, (list, tuple)):
        raise ValueError('planned accounts must be a list')
    (a, ag), (b, bg) = left, right
    if not isinstance(ag, list) or not isinstance(bg, list):
        raise ValueError('snapshot groups must be a list')
    expected, expected_from, plan_sources = _expected_source(planned, expected_source_sha256)
    x, ux = _index(a)
    y, uy = _index(b)
    plan, _ = _index(planned)
    group_maps=[]
    for group_list in (ag,bg):
        if any(not isinstance(item, dict) for item in group_list):
            raise ValueError('invalid or ambiguous group names')
        mapping={item['id']:item['name'] for item in group_list
                 if isinstance(item.get('name'), str) and item['name'].strip() and type(item.get('id')) is int and item['id'] > 0}
        if len(mapping)!=len(group_list) or len(set(mapping.values()))!=len(mapping):
            raise ValueError('invalid or ambiguous group names')
        group_maps.append(mapping)
    unique = [k for k in x if len(x[k])==1 and len(y.get(k,()))==1]
    fields=defaultdict(Counter)
    delta=[]
    by_type=Counter()
    routes=Counter()
    plan_diffs=Counter()
    for index,k in enumerate(unique,1):
        r,s=x[k][0],y[k][0]
        ar,br=_fields(r,group_maps[0]),_fields(s,group_maps[1])
        changes=[]
        for field,lval in ar.items():
            rval=br[field]
            if field == 'group_names' and (lval is None or rval is None):
                state='unknown'
            else:
                state='unknown' if lval is None and rval is None else 'different' if lval!=rval else 'equal'
            fields[field][state]+=1
            if state=='different':changes.append(field)
        if changes:delta.append({'ordinal':index,'fields':changes})
        extra = r.get('extra')
        source = extra.get('cpa2sub2api_source') if isinstance(extra, dict) else None
        section = source.get('section', 'unknown') if isinstance(source, dict) else 'unknown'
        if not isinstance(section, str) or not section:
            section = 'unknown'
        by_type[section]+=1
        for target,item in [('A',ar),('B',br)]:
            try:
                parsed=urlsplit(str(item['base_url'] or ''))
            except ValueError:
                parsed=urlsplit('')
            if parsed.scheme=='https' and parsed.hostname=='api.chiangma.com' and parsed.path.startswith('/r/'):
                routes[target+'_shared_https']+=1
            if item['status']=='active':routes[target+'_active']+=1
            if item['schedulable'] is True:routes[target+'_schedulable']+=1
            if len(plan.get(k,()))==1:
                wanted=plan[k][0]
                wanted_credentials = wanted.get('credentials')
                if not isinstance(wanted_credentials, dict):
                    wanted_credentials = {}
                for f in ['base_url','model_mapping','header_overrides']:
                    if wanted_credentials.get(f)!=item[f]:plan_diffs[target+'_'+f]+=1
                wanted_extra = wanted.get('extra') if isinstance(wanted.get('extra'), dict) else {}
                wanted_runtime = wanted_extra.get(_RUNTIME_MARKER)
                if not isinstance(wanted_runtime, dict):
                    wanted_runtime = {}
                if wanted_runtime.get('source_sha256') != item['runtime_source_sha256']:
                    plan_diffs[target+'_runtime_source_sha256'] += 1
                if wanted_runtime.get('route_id') != item['runtime_route_id']:
                    plan_diffs[target+'_runtime_route_id'] += 1
                if wanted_extra.get('cpa2sub2api_desired_status')!=item['status']:
                    plan_diffs[target+'_status']+=1
    runtime_source = {
        'expected_source_sha256': expected,
        'expected_source_from': expected_from,
        'plan_sources': plan_sources,
        'A': _runtime_source_summary(a, expected),
        'B': _runtime_source_summary(b, expected),
    }
    return dict(only_A=len(x.keys()-y.keys()),only_B=len(y.keys()-x.keys()),
            duplicates_A=sum(len(v)>1 for v in x.values()),duplicates_B=sum(len(v)>1 for v in y.values()),
            unmanaged_A=ux,unmanaged_B=uy,matched=len(unique),by_type=dict(by_type),
            compared_fields={k:dict(v) for k,v in fields.items()},
            runtime_key_fingerprint='not_verified',routes=dict(routes),
            runtime_source=runtime_source,
            group_audit=_group_audit(x, y, group_maps, unique,
                                     duplicates_a=sum(len(v) > 1 for v in x.values()),
                                     duplicates_b=sum(len(v) > 1 for v in y.values()),
                                     unmanaged_a=ux, unmanaged_b=uy),
            differences=delta,plan_only=len(plan.keys()-(x.keys()|y.keys())),
            shared_not_in_plan=len(set(unique)-plan.keys()),plan_differences=dict(plan_diffs))


def _load_json(path, label):
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            return json.load(handle)
    except OSError as error:
        raise ValueError('cannot read %s (%s)' % (label, type(error).__name__)) from None
    except ValueError:
        raise ValueError('%s is not valid JSON' % label) from None


def _snapshot_rows(document, kind):
    """Accept a bare row list or the usual Sub2API/export wrapper objects."""
    if isinstance(document, list):
        return document
    if isinstance(document, dict):
        value = document.get(kind)
        if isinstance(value, list):
            return value
        data = document.get('data')
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get('items'), list):
            return data['items']
    raise ValueError('%s snapshot must contain a JSON list or a %s list' % (kind, kind))


def _planned_account_rows(rows):
    """Accept both generated-release account rows and direct_plan items."""
    if rows and all(isinstance(row, dict) and isinstance(row.get('account'), dict) for row in rows):
        return [row['account'] for row in rows]
    return rows


def _expected_source_from_config(path):
    # Parsing and canonical digest match direct_plan/build_plan so the value is
    # directly comparable with accounts' cpa2sub2api_official_runtime.source_sha256.
    from build_sub2api_release import _read_direct_cpa_document
    from official_cpa_runtime import digest
    return digest(_read_direct_cpa_document(path))


def _build_parser():
    parser = argparse.ArgumentParser(
        description='Read-only Sub2API account snapshot comparison and official runtime source audit. '
                    'Prints JSON only; no network access and no credential values.')
    parser.add_argument('--left', required=True,
                        help='account snapshot JSON (list, or object with accounts/items list)')
    parser.add_argument('--right', default='',
                        help='second account snapshot JSON; omit to audit --left alone')
    parser.add_argument('--left-groups', default='', help='group snapshot JSON for --left')
    parser.add_argument('--right-groups', default='', help='group snapshot JSON for --right (pair with --left-groups)')
    parser.add_argument('--planned', default='',
                        help='generated-release/plan JSON; its runtime markers supply the expected source')
    parser.add_argument('--expected-source-sha256', default='',
                        help='expected canonical source_sha256 (64 hex characters)')
    parser.add_argument('--expected-source-config', default='',
                        help='compute the expected canonical source_sha256 from this config.yaml (read-only)')
    parser.add_argument('--fail-on-stale', action='store_true',
                        help='exit 1 when any audited account does not carry the expected runtime source')
    return parser


def main(argv=None):
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.expected_source_sha256 and args.expected_source_config:
        parser.error('use only one of --expected-source-sha256 and --expected-source-config')
    if args.right and bool(args.left_groups) != bool(args.right_groups):
        parser.error('provide both --left-groups and --right-groups, or neither, when comparing two snapshots')
    if not args.right and args.right_groups:
        parser.error('--right-groups requires --right')
    try:
        expected = args.expected_source_sha256.strip() or None
        if expected is None and args.expected_source_config:
            expected = _expected_source_from_config(args.expected_source_config)
        left = _snapshot_rows(_load_json(args.left, '--left'), 'accounts')
        if args.right:
            right = _snapshot_rows(_load_json(args.right, '--right'), 'accounts')
            left_groups = _snapshot_rows(_load_json(args.left_groups, '--left-groups'), 'groups') if args.left_groups else []
            right_groups = _snapshot_rows(_load_json(args.right_groups, '--right-groups'), 'groups') if args.right_groups else []
        else:
            right = left
            left_groups = _snapshot_rows(_load_json(args.left_groups, '--left-groups'), 'groups') if args.left_groups else []
            right_groups = left_groups
        planned = (_planned_account_rows(_snapshot_rows(_load_json(args.planned, '--planned'), 'accounts'))
                   if args.planned else ())
        result = compare((left, left_groups), (right, right_groups), planned,
                         expected_source_sha256=expected)
        if not args.right or not args.left_groups:
            result['group_audit'] = {'unavailable': 'requires_two_account_and_group_snapshots'}
    except (OSError, ValueError, RuntimeError) as error:
        print('[error] %s' % error, file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    if args.fail_on_stale:
        runtime_source = result.get('runtime_source') or {}
        if not runtime_source.get('expected_source_sha256'):
            print('[error] --fail-on-stale requires an expected source from --expected-source-sha256, '
                  '--expected-source-config, or --planned runtime markers', file=sys.stderr)
            return 2
        if any((runtime_source.get(side) or {}).get('source_not_matching') for side in ('A', 'B')):
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
