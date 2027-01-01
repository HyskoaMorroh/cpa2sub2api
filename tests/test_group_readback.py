from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import contextlib
import io
import tempfile
import unittest
from unittest.mock import Mock, patch

import build_sub2api_release as release
import web_transfer as web


def group(n, name=None, **updates):
    row = dict(id=n, name=name or ('local-%d' % n), status='active', platform='openai')
    row.update(updates)
    return row


def managed(n=1, ids=(2, 3)):
    marker = dict(section='codex-api-key', base_url='https://example.invalid', key_sha256=('%064x' % n))
    return dict(id=n, type='apikey', name='fixture-%d' % n, platform='openai', priority=1, concurrency=2,
                status='active', schedulable=True, credentials={'base_url': marker['base_url']},
                group_ids=list(ids), extra={'cpa2sub2api_source': marker})


def plan_for(row):
    wanted = deepcopy(row)
    for field in ('id', 'group_ids', 'groups', 'account_groups'):
        wanted.pop(field, None)
    return [dict(identity=release._marker_identity(row), group='demo', account=wanted)]


class SimulatedAdmin:
    base = 'https://fixture.invalid'

    def __init__(self, *rows):
        self.rows = list(rows) or [managed()]
        self.catalog = [group(2), group(3), group(4, release._group_name('demo'))]
        self.changes = []
        self.writes = self.reads = self.exports = 0
        self.on_read = {}

    def accounts(self):
        self.reads += 1
        if self.reads in self.on_read:
            self.on_read[self.reads](self)
        return deepcopy(self.rows)

    def groups(self):
        return deepcopy(self.catalog)

    def ungrouped_ids(self):
        return {r['id'] for r in self.rows if r.get('group_ids') == []}

    def call(self, method, path, body=None):
        if (method, path) == ('GET', '/admin/accounts/data'):
            self.exports += 1
            return 403, None, {}
        self.changes.append((method, path, deepcopy(body)))
        self.writes += 1
        if (method, path) == ('POST', '/admin/groups'):
            self.catalog.append(group(9, body['name']))
            return 200, {'id': 9}, {}
        if (method, path) == ('POST', '/admin/accounts/bulk-update'):
            for row in self.rows:
                if row['id'] in body['account_ids']:
                    row.update({k: v for k, v in body.items() if k in ('group_ids', 'priority')})
        elif method == 'PUT' and path.startswith('/admin/accounts/'):
            next(r for r in self.rows if r['id'] == int(path.split('/')[-1])).update(body)
        elif method == 'DELETE' and path.startswith('/admin/accounts/'):
            self.rows = [r for r in self.rows if r['id'] != int(path.split('/')[-1])]
        else:
            raise AssertionError('Unexpected mock request')
        return 200, {}, {}


class GroupReadback(unittest.TestCase):
    def pages(self, *responses):
        client = object.__new__(release.AdminClient)
        client.call = Mock(side_effect=[(200, d, {}) if isinstance(d, dict) else d for d in responses])
        return client

    def test_paginates_all_groups_including_inactive(self):
        items = [group(1), group(2, status='inactive')]
        client = self.pages(dict(items=items[:1], total=2, page=1), dict(items=items[1:], total=2, page=2))
        self.assertEqual(client.groups(), items)
        self.assertEqual(client.call.call_args_list[1].args, ('GET', '/admin/groups?page=2&page_size=200'))
        self.assertEqual(self.pages(dict(items=[], total=0)).accounts(), [])

    def test_reject_malformed_or_incomplete_pages(self):
        row = {'id': 1}
        for reply in [dict(items=[row], total=True), dict(items=[row], total=-1), dict(items=[row], total=0),
                      dict(items=[row, row], total=2), dict(items=[row], total=1, page=True), {},
                      dict(items=['invalid'], total=1), dict(items=[{'id': True}], total=1), (503, None, {})]:
            with self.subTest(reply=reply), self.assertRaises(release.SyncError):
                self.pages(reply).accounts()
        for reply in [dict(items=[], total=2), dict(items=[row], total=2), dict(items=[{'id': 2}], total=3),
                      dict(items=[{'id': 2}], total=2, page=1), (401, None, {})]:
            with self.subTest(reply=reply), self.assertRaises(release.SyncError):
                self.pages(dict(items=[row], total=2), reply).groups()

    def test_filter_must_not_return_bound_accounts(self):
        for fields in [dict(group_ids=[2]), dict(groups=[{'id': 2}]), dict(account_groups=None)]:
            with self.subTest(fields=fields), self.assertRaises(release.SyncError):
                self.pages(dict(items=[dict(id=1, **fields)], total=1)).ungrouped_ids()
        client = self.pages(dict(items=[{'id': 1}], total=1))
        self.assertEqual(client.ungrouped_ids(), {1})
        self.assertIn('&group=ungrouped&lite=1', client.call.call_args.args[1])

    def test_omission_requires_two_consistent_readbacks_and_no_conflict(self):
        rows = [dict(id=1), dict(id=2, groups=[], account_groups=[]), dict(id=3, group_ids=[])]
        old = deepcopy(rows)
        got, info = release._resolve_account_groups(rows, [], {1, 2, 3}, {1, 2, 3})
        self.assertEqual([r['group_ids'] for r in got], [[], [], []])
        self.assertEqual((info['confirmed_omissions'], info['unknown']), (2, 0))
        self.assertEqual(rows, old)
        for left, right in [(set(), set()), ({1}, {2}), ({1, 8}, {1, 8})]:
            with self.subTest(left=left, right=right):
                got, info = release._resolve_account_groups(rows, [], left, right)
                self.assertIsNone(got[0]['group_ids'])
                self.assertTrue(info['issues'])

    def test_nested_memberships_are_checked_by_id(self):
        nested = dict(id=7, group_ids=[2, 3], groups=[dict(id=3), dict(id=2)],
                      account_groups=[dict(group_id=2, account_id=7, group=dict(id=2)), dict(group_id=3)])
        self.assertIsNone(release._membership_problem(nested, {2, 3}))
        for fields, expected in [(dict(group_ids=[2, 2]), 'duplicate'), (dict(group_ids=[8]), 'unknown_group'),
                                 (dict(group_ids=None), 'invalid'), (dict(group_ids=[False]), 'invalid'),
                                 (dict(groups=[]), 'conflicting_nested'), (dict(groups=None), 'conflicting_nested'),
                                 (dict(account_groups=[dict(group_id=2, account_id=8), dict(group_id=3)]), 'conflicting_nested'),
                                 (dict(account_groups=[dict(group_id=2, group=dict(id=1)), dict(group_id=3)]), 'conflicting_nested')]:
            with self.subTest(fields=fields):
                self.assertEqual(release._membership_problem({**nested, **fields}, {2, 3}), expected)


class GuardedWrites(unittest.TestCase):
    def setUp(self):
        out = tempfile.TemporaryDirectory()
        self.addCleanup(out.cleanup)
        self.out = out.name
        self.plan = plan_for(managed())

    def sync(self, admin, apply=True):
        return release.sync(admin, self.plan, apply=apply, backup_dir=self.out, adopt=False, log=lambda *_: None)

    def test_append_preserves_operator_groups_without_resending_credentials(self):
        admin = SimulatedAdmin()
        receipt = self.sync(admin)
        self.assertEqual(receipt['phase'], 'complete')
        self.assertEqual(admin.changes, [('PUT', '/admin/accounts/1',
                         dict(group_ids=[2, 3, 4], confirm_mixed_channel_risk=True))])
        self.assertEqual(receipt['group_membership_verify']['missing_bindings'], 0)

    def test_first_assignment_uses_limited_bulk_payload(self):
        admin = SimulatedAdmin(managed(ids=()))
        self.assertEqual(self.sync(admin)['phase'], 'complete')
        self.assertEqual(admin.changes, [('POST', '/admin/accounts/bulk-update',
                         dict(account_ids=[1], group_ids=[4], confirm_mixed_channel_risk=True))])

    def test_missing_group_created_once_then_rechecked(self):
        admin = SimulatedAdmin()
        admin.catalog.pop()
        self.assertEqual(self.sync(admin)['phase'], 'complete')
        self.assertEqual(admin.rows[0]['group_ids'], [2, 3, 9])
        self.assertEqual(admin.reads, 3)

    def test_invalid_plan_group_blocks_before_export(self):
        for field, value, issue in [('platform', 'other', 'platform_mismatch'), ('status', 'inactive', 'not_active')]:
            with self.subTest(field=field):
                admin = SimulatedAdmin()
                admin.catalog[-1][field] = value
                info = self.sync(admin, False)['plan']
                self.assertTrue(info['group_review_required'])
                self.assertEqual(list(info['unavailable_plan_groups'].values()), [issue])
                self.assertEqual(info['missing_groups'], [])
                with self.assertRaises(release.SyncError):
                    self.sync(admin)
                self.assertEqual((admin.exports, admin.writes), (0, 0))

    def test_unresolved_matched_or_deleted_accounts_block(self):
        for index, key in [(0, 'unknown_group_membership'), (1, 'unknown_delete_membership')]:
            admin = SimulatedAdmin(managed(), managed(2))
            admin.rows[index].pop('group_ids')
            self.assertEqual(self.sync(admin, False)['plan'][key], 1)
            with self.assertRaises(release.SyncError):
                self.sync(admin)
            self.assertFalse(admin.changes)

    def test_unstable_filter_blocks_even_known_rows(self):
        admin = SimulatedAdmin()
        admin.ungrouped_ids = Mock(side_effect=[set(), {77}])
        with self.assertRaises(release.SyncError):
            self.sync(admin)
        self.assertEqual(admin.exports, 0)

    def test_changed_binding_defers_update(self):
        admin = SimulatedAdmin()
        admin.on_read[2] = lambda x: x.rows[0].update(group_ids=[3])
        self.assertEqual(self.sync(admin)['phase'], 'failed')
        self.assertFalse(admin.changes)

    def test_readback_detects_loss_of_preexisting_groups(self):
        admin = SimulatedAdmin()
        admin.on_read[3] = lambda x: x.rows[0].update(group_ids=[4])
        receipt = self.sync(admin)
        self.assertEqual(receipt['phase'], 'verify_failed')
        self.assertEqual(receipt['group_membership_verify']['missing_bindings'], 1)

    def test_readback_error_never_reports_success(self):
        admin = SimulatedAdmin()
        admin.on_read[3] = Mock(side_effect=release.SyncError('fixture'))
        self.assertEqual(self.sync(admin)['phase'], 'verify_failed')
        self.assertEqual(admin.writes, 1)

    def test_delete_only_rechecks_binding(self):
        for changed in (False, True):
            admin = SimulatedAdmin(managed(ids=(4,)), managed(2))
            if changed:
                admin.on_read[2] = lambda x: x.rows[1].update(group_ids=[2])
            result = self.sync(admin)
            if changed:
                self.assertEqual(result['deferred_delete_ids'], [2])
                self.assertEqual(result['phase'], 'verify_failed')
                self.assertFalse(admin.changes)
            else:
                self.assertEqual(result['phase'], 'complete')
                self.assertEqual(result['done']['deleted'], 1)

    def test_old_preview_without_diagnostics_is_printable(self):
        data = self.sync(SimulatedAdmin(), False)
        for key in ('group_review_required', 'unknown_delete_membership', 'group_readback_stable',
                    'unknown_group_membership', 'unavailable_plan_groups'):
            data['plan'].pop(key)
        data.pop('group_membership_readback')
        release._print_sync(data, log=lambda *_: None)

    def test_config_preview_refuses_confirmation_when_unresolved(self):
        work = web.Workbench({}, 'unused', self.out)
        admin = SimulatedAdmin(managed(ids=(77,)))
        doc = dict(format=release.SITE_IMPORT_FORMAT, source=dict(enforce_concurrency=False))
        with patch.object(web.transfer, 'version', return_value='fixture'), \
             patch.object(release, 'verify_contract', return_value={'target_ref': 'fixture'}), \
             patch.object(release, '_read_direct_cpa_document', return_value={}), \
             patch('official_cpa_runtime.available', return_value=False), \
             patch.object(release, 'read_site_import', return_value=self.plan), \
             patch.object(release, 'sync', return_value={'plan': {'group_review_required': True}}), \
             self.assertRaisesRegex(web.transfer.TransferError, '未生成同步确认票据'):
            work.prepare(admin, doc)
        self.assertFalse(work.proposals)
        self.assertFalse(admin.changes)

    def test_two_targets_stop_on_first_verification_failure(self):
        first, second = SimulatedAdmin(), SimulatedAdmin()
        first.on_read[3] = Mock(side_effect=release.SyncError('fixture'))
        targets = [dict(name=n, slug=n, client=x) for n, x in [('a', first), ('b', second)]]
        args = SimpleNamespace(sync=True, prune_foreign=False, no_adopt=True, keep_state=False,
                               overload_cooldown_minutes=0, concurrency=0, allow_mass_delete=False)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(release.SyncError):
            release.sync_targets(targets, self.plan, args, {}, set(), self.out)
        self.assertEqual(first.writes, 1)
        self.assertEqual(second.reads, 0)
        self.assertFalse(second.changes)
