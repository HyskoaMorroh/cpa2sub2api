import contextlib
import io
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

import yaml

from account_parity import compare, main
from build_sub2api_release import _marker_identity, _read_direct_cpa_document
from official_cpa_runtime import digest


def sample():
    return {"extra": {"cpa2sub2api_source": {"section": "codex-api-key", "base_url": "https://example.invalid", "key_sha256": "a" * 64}},
            "credentials": {"base_url": "https://example.invalid/r/sample", "model_mapping": {"sample": "sample"}},
            "group_ids": [10], "concurrency": 2, "priority": 4, "status": "active", "schedulable": True,
            "credentials_status": {"has_api_key": True}}


def runtime_sample(source="1" * 64, route=None, key_sha="a" * 64):
    row = sample()
    row["extra"]["cpa2sub2api_source"]["key_sha256"] = key_sha
    identity = _marker_identity(row)
    if route is None:
        route = digest(list(identity))[:40]
    row["extra"]["cpa2sub2api_official_runtime"] = {
        "format": 1, "source_sha256": source, "route_id": route,
        "source": {"section": "codex-api-key"},
    }
    return row


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


class Parity(unittest.TestCase):
    def test_group_names_and_redaction(self):
        a=sample(); b=deepcopy(a); b["group_ids"]=[20]
        out=compare(([a],[{"id":10,"name":"one"}]),([b],[{"id":20,"name":"one"}]))
        self.assertEqual(out["matched"],1)
        self.assertEqual(out["differences"],[])
        self.assertEqual(out["compared_fields"]["credential_present"],{"equal":1})
        self.assertEqual(out["compared_fields"]["load_factor"],{"unknown":1})
        self.assertEqual(out["runtime_key_fingerprint"],"not_verified")
        self.assertNotIn("a"*64,str(out))

    def test_missing_group_and_missing_member_are_distinct(self):
        a, b = sample(), sample()
        a['group_ids'] = [10, 11]
        b['group_ids'] = [21, 22]
        left = [{'id': 10, 'name': 'private-a'}, {'id': 11, 'name': 'private-b'},
                {'id': 12, 'name': 'private-c'}]
        right = [{'id': 20, 'name': 'private-b'}, {'id': 21, 'name': 'private-c'},
                 {'id': 22, 'name': 'private-d'}]
        before = deepcopy((a, b, left, right))
        audit = compare(([a], left), ([b], right))['group_audit']
        self.assertEqual((a, b, left, right), before)
        self.assertNotIn('private-', str(audit))
        change, = audit['changes']
        self.assertEqual(change['missing_group_B'], [1])
        self.assertEqual(change['missing_member_B'], [2])
        self.assertEqual(change['missing_member_A'], [3])
        self.assertEqual(change['missing_group_A'], [4])

    def test_equal_totals_different_members_and_order(self):
        a, b = runtime_sample(), runtime_sample(key_sha='b' * 64)
        b['group_ids'] = []
        c, d = deepcopy(a), deepcopy(b)
        c['group_ids'], d['group_ids'] = [], [10]
        groups = [{'id': 10, 'name': 'common'}]
        rows = compare(([a,b], groups), ([d,c], groups))['group_audit']['changes']
        self.assertEqual([row['missing_member_B'] for row in rows], [[1], []])
        self.assertEqual([row['missing_member_A'] for row in rows], [[], [1]])
        self.assertNotEqual(rows[0]['account_ref'], rows[1]['account_ref'])

    def test_unresolved_membership_is_not_permission_drift(self):
        for value in (None, [12], [True], [10,10]):
            a, b = sample(), sample()
            a['group_ids'] = value
            groups = [{'id': 10, 'name': 'common'}]
            audit = compare(([a], groups), ([b], groups))['group_audit']
            self.assertEqual(audit['unknown'][0]['sides'], ['A'])
            self.assertFalse(audit['changes'])

    def test_nested_disagreement_is_unknown_in_summary_and_audit(self):
        a, b = sample(), sample()
        a['groups'] = []
        groups = [{'id': 10, 'name': 'operator'}]
        result = compare(([a], groups), ([b], groups))
        self.assertEqual(result['compared_fields']['group_names'], {'unknown': 1})
        self.assertEqual(result['group_audit']['unknown'][0]['sides'], ['A'])
        self.assertFalse(result['differences'])
        self.assertFalse(result['group_audit']['changes'])

    def test_empty_group_not_assigned(self):
        audit = compare(([], [{'id': 1, 'name': 'empty'}]), ([], []))['group_audit']
        self.assertEqual(audit['missing_group_B'], [1])
        self.assertFalse(audit['changes'])

    def test_separate_scope(self):
        a=sample(); b=deepcopy(a); b["concurrency"]=1; b["group_ids"]=[]; b["credentials"]["model_mapping"]={}
        out=compare(([a],[{"id":10,"name":"one"}]),([b],[]))
        self.assertEqual(set(out["differences"][0]["fields"]),{"concurrency","group_names","model_mapping"})
        self.assertNotIn("example.invalid",str(out))

    def test_duplicate(self):
        out=compare(([sample(),sample()],[]),([sample()],[]))
        self.assertEqual(out["duplicates_A"],1)
        self.assertEqual(out["matched"],0)

    def test_missing(self):
        out=compare(([sample()],[]),([],[]))
        self.assertEqual(out["only_A"],1)
        self.assertEqual(out["matched"],0)

    def test_ambiguous_groups(self):
        with self.assertRaises(ValueError):
            compare(([],[{"id":1,"name":"one"},{"id":2,"name":"one"}]),([],[]))

    def test_malformed_rows_and_credentials_are_counted_without_echoing_values(self):
        a=sample(); a["credentials"] = "private-malformed-value"
        a["base_url"] = "https://[invalid"
        out=compare(([None,a],[]),([sample()],[]))
        self.assertEqual(out["unmanaged_A"],1)
        self.assertEqual(out["matched"],1)
        self.assertEqual(out["by_type"],{"codex-api-key":1})
        self.assertNotIn("private-malformed-value",str(out))
        self.assertNotIn("invalid",str(out))

    def test_invalid_snapshot_shape_fails_with_a_safe_message(self):
        with self.assertRaisesRegex(ValueError, "snapshot must contain account rows and groups"):
            compare({"credentials": "private"},([],[]))

    def test_runtime_marker_fields_are_compared_and_plan_supplies_expected_source(self):
        a = runtime_sample("1" * 64)
        b = deepcopy(a)
        b["extra"]["cpa2sub2api_official_runtime"].update(source_sha256="2" * 64, route_id="f" * 40)
        plan = deepcopy(a)
        plan["extra"]["cpa2sub2api_official_runtime"]["source_sha256"] = "3" * 64
        out = compare(([a], [{"id": 10, "name": "one"}]), ([b], [{"id": 10, "name": "one"}]), [plan])
        self.assertIn("runtime_source_sha256", out["differences"][0]["fields"])
        self.assertIn("runtime_route_id", out["differences"][0]["fields"])
        self.assertEqual(out["compared_fields"]["runtime_source_sha256"], {"different": 1})
        self.assertEqual(out["compared_fields"]["runtime_route_id"], {"different": 1})
        runtime = out["runtime_source"]
        self.assertEqual(runtime["expected_source_sha256"], "3" * 64)
        self.assertEqual(runtime["expected_source_from"], "plan")
        self.assertEqual(runtime["plan_sources"], ["3" * 64])
        self.assertEqual(runtime["A"]["source_stale"], 1)
        self.assertEqual(runtime["B"]["source_stale"], 1)
        self.assertEqual(runtime["B"]["route_identity_mismatch"], 1)
        self.assertEqual(out["plan_differences"]["A_runtime_source_sha256"], 1)
        self.assertEqual(out["plan_differences"]["B_runtime_route_id"], 1)

    def test_explicit_expected_source_reports_stale_missing_and_route_mismatch(self):
        expected = "e" * 64
        rows = [
            runtime_sample(expected, key_sha="1" * 64),
            runtime_sample("0" * 64, key_sha="2" * 64),
            sample(),
            runtime_sample(expected, route="f" * 40, key_sha="4" * 64),
        ]
        rows[2]["extra"]["cpa2sub2api_source"]["key_sha256"] = "3" * 64
        out = compare((rows, []), (deepcopy(rows), []), expected_source_sha256=expected)
        runtime = out["runtime_source"]
        self.assertEqual(runtime["expected_source_from"], "argument")
        self.assertEqual(runtime["expected_source_sha256"], expected)
        for side in ("A", "B"):
            summary = runtime[side]
            self.assertEqual((summary["accounts"], summary["managed"], summary["audited"],
                              summary["runtime_marked"]), (4, 4, 4, 3))
            self.assertEqual((summary["source_present"], summary["source_matched"],
                              summary["source_stale"], summary["source_missing"],
                              summary["source_not_matching"]), (3, 2, 1, 1, 2))
            self.assertEqual(summary["observed_sources"], {expected: 2, "0" * 64: 1})
            self.assertEqual((summary["route_present"], summary["route_missing"],
                              summary["route_identity_mismatch"],
                              summary["route_identity_unverified"]), (3, 1, 1, 0))
        self.assertEqual(out["differences"], [])

    def test_without_expected_source_counts_are_not_claimed(self):
        row = runtime_sample("0" * 64)
        out = compare(([row], []), ([row], []))
        runtime = out["runtime_source"]
        self.assertIsNone(runtime["expected_source_sha256"])
        self.assertIsNone(runtime["expected_source_from"])
        for side in ("A", "B"):
            self.assertIsNone(runtime[side]["source_matched"])
            self.assertIsNone(runtime[side]["source_stale"])
            self.assertIsNone(runtime[side]["source_not_matching"])
            self.assertEqual(runtime[side]["source_missing"], 0)
            self.assertEqual(runtime[side]["observed_sources"], {"0" * 64: 1})

    def test_invalid_expected_source_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "expected_source_sha256"):
            compare(([sample()], []), ([sample()], []), expected_source_sha256="02ab9d5d")

    def test_conflicting_plan_sources_are_reported_not_silently_selected(self):
        first = runtime_sample("1" * 64, key_sha="1" * 64)
        second = runtime_sample("2" * 64, key_sha="2" * 64)
        out = compare(([first], []), ([first], []), [first, second])
        runtime = out["runtime_source"]
        self.assertIsNone(runtime["expected_source_sha256"])
        self.assertEqual(runtime["expected_source_from"], "plan_conflict")
        self.assertEqual(runtime["plan_sources"], ["1" * 64, "2" * 64])

    def test_cli_audits_single_snapshot_against_config_and_planned_source(self):
        config = {"codex-api-key": [{"api-key": "fixture-key", "base-url": "https://fixture.invalid",
                                      "models": [{"name": "gpt-fixture"}]}]}
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            config_path = folder / "config.yaml"
            config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
            expected = digest(_read_direct_cpa_document(str(config_path)))
            stale = runtime_sample("0" * 64, key_sha="2" * 64)
            good = runtime_sample(expected, key_sha="1" * 64)
            accounts_path = folder / "accounts.json"
            accounts_path.write_text(json.dumps({"data": {"items": [good, stale]}}), encoding="utf-8")

            code, stdout, stderr = run_cli(["--left", str(accounts_path),
                                            "--expected-source-config", str(config_path),
                                            "--fail-on-stale"])
            self.assertEqual(code, 1, stderr)
            out = json.loads(stdout)
            runtime = out["runtime_source"]
            self.assertEqual(runtime["expected_source_sha256"], expected)
            self.assertEqual(runtime["expected_source_from"], "argument")
            self.assertEqual(runtime["A"]["source_matched"], 1)
            self.assertEqual(runtime["A"]["source_stale"], 1)
            self.assertEqual(runtime["A"]["source_not_matching"], 1)
            self.assertEqual(runtime["A"]["accounts"], 2)
            self.assertNotIn("fixture-key", stdout)
            self.assertNotIn("fixture.invalid", stdout)
            self.assertNotIn("example.invalid", stdout)

            plan_path = folder / "plan.json"
            plan_path.write_text(json.dumps({"accounts": [good]}), encoding="utf-8")
            stale_path = folder / "stale.json"
            stale_path.write_text(json.dumps([stale]), encoding="utf-8")
            code, stdout, stderr = run_cli(["--left", str(stale_path), "--planned", str(plan_path),
                                            "--fail-on-stale"])
            self.assertEqual(code, 1, stderr)
            runtime = json.loads(stdout)["runtime_source"]
            self.assertEqual(runtime["expected_source_sha256"], expected)
            self.assertEqual(runtime["expected_source_from"], "plan")
            self.assertEqual(runtime["A"]["source_stale"], 1)

            plan_items_path = folder / "plan-items.json"
            plan_items_path.write_text(json.dumps([
                {"identity": list(_marker_identity(good)), "account": good,
                 "group": "Codex", "section": "codex-api-key"},
            ]), encoding="utf-8")
            code, stdout, stderr = run_cli(["--left", str(accounts_path),
                                            "--planned", str(plan_items_path),
                                            "--fail-on-stale"])
            self.assertEqual(code, 1, stderr)
            self.assertEqual(json.loads(stdout)["runtime_source"]["expected_source_from"], "plan")

            only_good_path = folder / "good.json"
            only_good_path.write_text(json.dumps([good]), encoding="utf-8")
            code, stdout, stderr = run_cli(["--left", str(only_good_path),
                                            "--expected-source-sha256", expected,
                                            "--fail-on-stale"])
            self.assertEqual(code, 0, stderr)
            self.assertEqual(json.loads(stdout)["runtime_source"]["A"]["source_not_matching"], 0)

    def test_cli_fail_on_stale_requires_an_expected_source(self):
        with tempfile.TemporaryDirectory() as folder:
            accounts_path = Path(folder) / "accounts.json"
            accounts_path.write_text(json.dumps([runtime_sample("0" * 64)]), encoding="utf-8")
            code, stdout, stderr = run_cli(["--left", str(accounts_path), "--fail-on-stale"])
        self.assertEqual(code, 2)
        self.assertIn("fail-on-stale requires an expected source", stderr)
        self.assertEqual(json.loads(stdout)["runtime_source"]["expected_source_sha256"], None)

    def test_cli_rejects_a_bad_snapshot_shape(self):
        with tempfile.TemporaryDirectory() as folder:
            accounts_path = Path(folder) / "accounts.json"
            accounts_path.write_text(json.dumps({"credentials": "private"}), encoding="utf-8")
            code, stdout, stderr = run_cli(["--left", str(accounts_path)])
        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        self.assertIn("snapshot", stderr)
