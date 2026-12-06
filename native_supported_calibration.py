"""Restore source state on a native-supported web import using current schemas.

The explicit supported scope keeps the strict full-equivalence entry unchanged.
It validates the exact projection, source records and model declarations, checks
official HEAD and deployment identity, then reuses the update/readback engine.
It never imports accounts, deletes accounts, or sends model requests.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import re
import sys
import time
import traceback
from unittest.mock import patch

import admin_io
import dynamic_source_contract as dynamic
import model_fidelity
import native_calibration
import native_export
from native_supported_export import CurrentSchemaScope, acquire_current_schema_scope, source_refs, source_identity
import tool


def validate_bundle(bundle):
    if not isinstance(bundle, dict):
        raise ValueError("native_supported_bundle_invalid")
    expected_flags = {
        "type": "cpa2sub2api-native-supported-diagnostic-calibration",
        "full_runtime_equivalent": False, "production_apply_authorized": False,
        "requires_supported_scope_calibration": True, "source_ready": False,
    }
    if any(type(bundle.get(k)) is not type(v) or bundle.get(k) != v
           for k, v in expected_flags.items()):
        raise ValueError("explicit_native_supported_scope_required")
    rebuilt = native_export._project_native_exports(
        bundle["plan"], bundle["local_payload"], bundle["native_contract"],
        bundle["cpa_config_snapshot"], generation_id=bundle["generation_id"],
        exported_at=bundle["native_data"]["exported_at"])["calibration_payload"]
    rebuilt.update(expected_flags)
    if native_export.canonical_json_sha256(bundle) != native_export.canonical_json_sha256(rebuilt):
        raise ValueError("native_supported_bundle_binding_changed")
    return copy.deepcopy(rebuilt)


def bundle_sub2api_ref(bundle, given=None):
    """The Sub2API release a bundle was compiled for (None = default branch).

    The export records it, so calibration and synchronisation need no
    repeated option; an explicit value must agree with the bundle.
    """
    try:
        bound = bundle["plan"]["config"]["dynamic_contract"]["contracts"]["sub2api"]["ref"]
    except (KeyError, TypeError):
        bound = None
    bound = bound if isinstance(bound, str) and bound != "HEAD" else None
    if given is not None:
        wanted = source_refs(given)["sub2api"]
        if wanted != bound:
            raise ValueError("native_supported_ref_differs_from_bundle")
    return bound


def source_text(path):
    """The config exactly as the export read it: raw bytes, BOM dropped.

    Text-mode reading would turn CRLF into LF and make a file saved with
    Windows line endings look changed since the export.
    """
    return Path(path).read_bytes().decode("utf-8-sig")


class SupportedAuthority:
    def __init__(self, scope, bundle, source_path, api, output):
        self.scope, self.bundle = scope, bundle
        self.source_path, self.api, self.output = Path(source_path), api, Path(output)
        self.head_checked_at = 0
        self.writing = False
        self.head_moved = {}
        self.head_superseded = {}
        self.release_bindings = {}
        self.release_tag_commits = {}
        self.target_origin = api.base
        self.identity_plan = copy.deepcopy(bundle["plan"])
        self.identity_plan["config"]["dynamic_contract"] = scope.report
        self.plan_digest = native_export.canonical_json_sha256(bundle["plan"])
        self.validated_source_digest = None

    def validate_plan(self, plan, text):
        source_digest = hashlib.sha256(text.encode("utf8")).hexdigest()
        if (native_export.canonical_json_sha256(plan) != self.plan_digest or
                source_digest != self.bundle["source_sha256"]):
            raise ValueError("native_supported_plan_or_source_changed")
        if native_export.native_contract_sha256(self.bundle["native_contract"]) != native_export.native_contract_sha256(self.scope.native):
            raise ValueError("native_supported_current_schema_changed")
        # Facts are compiled from immutable in-memory source bytes. Repeat the
        # identity checks at every write; parse/audit an unchanged document once.
        if source_digest == self.validated_source_digest:
            return
        document = tool._replacement_source_document(text)
        if dynamic.validate_document(document, self.scope.report):
            raise ValueError("native_supported_source_schema_invalid")
        normalized = dynamic.normalize_document(document, self.scope.report)
        collection, issues = tool._local_source_for_collection(normalized)
        records, omitted = tool.collect(collection)
        if issues or omitted or source_identity(records) != source_identity(plan["source_accounts_raw"]):
            raise ValueError("native_supported_source_identity_changed")
        audit = model_fidelity.audit_records(plan["source_accounts_raw"], plan["accounts_raw"], plan["config"])
        if audit.get("ok") is not True:
            raise ValueError("native_supported_source_models_changed")
        self.validated_source_digest = source_digest

    def current_heads(self):
        now = time.time()
        max_age = self.scope.original_report.get("plan_max_age_seconds", dynamic.DEFAULT_PLAN_MAX_AGE)
        if 0 <= now - self.head_checked_at < max_age:
            return
        observed = {}
        bound_refs = getattr(self.scope, "receipt", {}).get("sources", {})
        for kind, contract in self.scope.current.items():
            # An export compiled for a named official release stays current
            # while that release tag still names the compiled commit.
            ref = bound_refs.get(kind, {}).get("ref") or "HEAD"
            try:
                revision = dynamic.resolve_revision({"repo": contract["repo"], "ref": ref})
            except Exception:
                if not self.writing:
                    raise
                # The batch was admitted against the HEAD verified before its
                # first write. Stopping now would strand prepared accounts.
                self.head_moved[kind] = {"commit": None, "reason": "head_lookup_unavailable"}
                continue
            if revision["commit"] != contract["commit"]:
                if kind == "sub2api" and hasattr(self, "api"):
                    # What decides the target's behavior is the build it runs,
                    # not the default branch. verify_target() refuses unless
                    # that build has exactly the schema files of this export.
                    self.verify_target()
                    self.head_superseded[kind] = {"commit": revision["commit"],
                                                  "reason": "target_runs_export_schema"}
                elif not self.writing:
                    raise ValueError("native_supported_official_head_changed_regenerate")
                else:
                    self.head_moved[kind] = {"commit": revision["commit"], "reason": "head_moved_after_writes_began"}
            observed[kind] = revision
        self.head_checked_at = time.time()
        admin_io.durable_json(str(self.output / "native-supported-current-heads.json"), {
            "checked_at": self.head_checked_at, "observed": observed,
            "moved_during_calibration": copy.deepcopy(self.head_moved),
            "newer_head_not_run_by_target": copy.deepcopy(self.head_superseded),
            "source_report_sha256": hashlib.sha256(self.scope.authority_bytes).hexdigest(),
            "full_source_ready": False, "model_requests": 0,
        })

    def writes_started(self):
        """The engine's first write is next: finish this admitted batch."""
        self.writing = True

    def __call__(self):
        return self.check()

    def check(self):
        if self.api.base != self.target_origin:
            raise ValueError("native_supported_target_changed")
        self.current_heads()
        # The scope owns frozen source texts and does the complete byte replay
        # before compilation and on exit. Reopening thousands of source files
        # per account write would not change the pinned execution facts.
        if self.scope.authority_path.read_bytes() != self.scope.authority_bytes:
            raise ValueError("native_supported_source_authority_changed")
        self.validate_plan(self.bundle["plan"], source_text(self.source_path))
        return self.verify_target()

    def verify_target(self):
        # The strict entry still requires the complete reviewed report. This
        # explicit scope binds only the already verified owning native schema.
        config = self.identity_plan["config"]
        if hasattr(self.api, "set_source_context"):
            self.api.set_source_context(config)
        route = self.scope.current["sub2api"]["derived"]["management_routes"]["version"]
        import admin_route_contract
        path = route["full_path"]
        if route.get("method") != "GET" or admin_route_contract.safe_path(path) != path:
            raise ValueError("native_supported_version_route_invalid")
        response = (self.api._role_call("version") if hasattr(self.api, "_role_call") else
                    self.api._call("GET", path))
        if isinstance(response, dict) and (response.get("error") or
                "code" in response and (type(response["code"]) is not int or response["code"] != 0)):
            raise ValueError("native_supported_runtime_version_error_envelope")
        identity = tool._unwrap_one(response)
        if not isinstance(identity, dict):
            raise ValueError("native_supported_runtime_identity_invalid")
        version, commit = identity.get("version"), identity.get("commit")
        binding_mode = "runtime_reported_commit"
        stamp = (re.fullmatch(r"v?\d+\.\d+\.\d+(?:-[A-Za-z0-9_.-]+)?\+git\.([0-9a-f]{40})", version)
                 if isinstance(version, str) else None)
        if (isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit) and
                stamp and commit != stamp.group(1)):
            raise ValueError("native_supported_runtime_revision_conflict")
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            if stamp:
                commit, binding_mode = stamp.group(1), "runtime_version_build_metadata"
            elif isinstance(version, str) and re.fullmatch(r"v?\d+\.\d+\.\d+(?:[-+][A-Za-z0-9_.-]+)?", version):
                # The running build is identified once per reported version.
                # This check repeats for the whole batch; asking the official
                # repository each time let one failed lookup strand a batch
                # that was already admitted against this very build.
                tag = "v" + version.removeprefix("v")
                if tag not in self.release_tag_commits:
                    source = self.scope.current["sub2api"]
                    self.release_tag_commits[tag] = dynamic.resolve_revision(
                        {"repo": source["repo"], "ref": tag})["commit"]
                commit, binding_mode = self.release_tag_commits[tag], "official_tag_exact_current_commit"
            else:
                raise ValueError("native_supported_runtime_revision_missing")
        export_commit = self.scope.current["sub2api"]["commit"]
        schema_binding = {"mode": "same_commit", "files_compared": 0}
        if commit != export_commit:
            schema_binding = self.release_schema_binding(commit, version)
        evidence = {"verified": True, "scope": "native-supported schema",
                    "commit": commit, "observed_identity": copy.deepcopy(identity),
                    "binding_mode": binding_mode, "export_schema_commit": export_commit,
                    "schema_binding": schema_binding,
                    "binary_provenance_independently_verified": False}
        config["_replacement_target_evidence"] = copy.deepcopy(evidence)
        admin_io.durable_json(str(self.output / "native-supported-target-identity.json"), evidence)
        return evidence

    def release_schema_binding(self, commit, version=None):
        """Admit a target that runs another official commit of the same schema.

        Official releases are tagged commits; the default branch moves past
        them within minutes. The export stays exact for such a target only
        when every Sub2API source file it was compiled from is the same Git
        blob in the target's commit. The tree is read from the official
        repository on demand, once per target commit and process.
        """
        if commit in self.release_bindings:
            return copy.deepcopy(self.release_bindings[commit])
        source = self.scope.current["sub2api"]
        try:
            entries, _ = dynamic._public_git_tree({"repo": source["repo"]}, {"commit": commit})
        except dynamic.ContractError:
            raise ValueError("native_supported_runtime_revision_schema_unavailable") from None
        changed = [name for name, blob in source["git_blobs"].items()
                   if entries.get(name, {}).get("type") != "blob" or entries[name]["sha"] != blob]
        if changed:
            release = (isinstance(version, str) and
                       re.fullmatch(r"v?\d+\.\d+\.\d+(?:[-+][A-Za-z0-9_.-]+)?", version))
            admin_io.durable_json(str(self.output / "native-supported-target-schema-drift.json"), {
                "target_commit": commit, "export_schema_commit": source["commit"],
                "changed_file_count": len(changed), "changed_files": changed[:200],
                "regenerate_with_sub2api_ref": "v" + version.removeprefix("v") if release else None,
                "model_requests": 0,
            })
            raise ValueError("native_supported_runtime_revision_differs_from_current_schema")
        binding = {"mode": "official_commit_schema_files_identical",
                   "files_compared": len(source["git_blobs"])}
        self.release_bindings[commit] = binding
        return copy.deepcopy(binding)

    def proxies(self, frozen, preview):
        import proxy_contract
        contract = proxy_contract.derive_proxy_contract(
            self.scope.texts["sub2api"], self.scope.current["sub2api"], self.scope.native)
        if contract.get("verified") is not True:
            raise ValueError("native_supported_proxy_schema_unverified")
        before = proxy_contract.read_snapshot(self.api, contract)
        prepared = proxy_contract.prepare(frozen["plan"], before, contract)
        if preview and prepared["create"]:
            raise ValueError("native_supported_proxy_creation_required_before_complete_preview")
        proxy_path = self.output / "native-supported-proxy-preparation.private.json"
        evidence = {"before": before, "source_sha256": frozen["source_sha256"], "events": []}
        if not preview:
            admin_io.durable_json(str(proxy_path), evidence)
        def event(row):
            evidence["events"].append(copy.deepcopy(row))
            admin_io.durable_json(str(proxy_path), evidence)
        identifiers = (dict(prepared["reuse"]) if preview else
                       proxy_contract.ensure(self.api, prepared, self.check, event))
        current = proxy_contract.read_snapshot(self.api, contract)
        prepared = proxy_contract.prepare(frozen["plan"], current, contract)
        if prepared["create"] or dict(prepared["reuse"]) != identifiers:
            raise ValueError("native_supported_proxy_readback_changed")
        if not preview:
            evidence.update(phase="complete", proxy_ids=identifiers)
            admin_io.durable_json(str(proxy_path), evidence)
        return prepared, identifiers


# The complete authority check canonicalizes a multi-megabyte bundle and plan
# and re-reads the target version. Between whole-batch boundaries (which always
# run it) repeat it at most this often instead of several times per account.
AUTHORITY_INTERVAL_SECONDS = 15.0


def calibration_budget(account_count, seconds=None):
    """Time budget for one batch under the target's own admin write limit.

    Every account needs four guarded writes with exact read-back. The engine's
    fixed default budget only fits a small batch, so scale with the batch
    unless the operator gives an explicit budget.
    """
    if seconds is not None:
        if type(seconds) not in (int, float) or not seconds > 0:
            raise ValueError("native_supported_time_budget_invalid")
        return float(seconds)
    return 900.0 + 60.0 * max(0, int(account_count))


def supported_currency_check(scope, authority):
    """Currency gate for management writes inside the explicit supported scope.

    The strict gate requires every reviewed source (including editor/CLI
    perimeter projects) to be verified. This scope owns only the CPA and
    Sub2API schemas, so a write is current when its report is one this scope
    bound and both official HEADs still equal the compiled commits. Any other
    report is refused; the strict entry points keep the original gate.
    """
    def check(report, *_args, **_kwargs):
        scope.admission(report)
        authority.current_heads()
        return True
    return check


def paused_ids_from_receipt(receipt, bundle):
    """IDs a prior blocked run of this same batch reported as paused staging.

    Expired staging is paused by the target's own expiry handling, which is
    indistinguishable from a manual pause, so each ID still needs explicit
    acknowledgement. Reviewing the blocked receipt and passing it back is that
    acknowledgement; a receipt from another batch or failure is refused.
    """
    ids = receipt.get("paused_staging_ids") if isinstance(receipt, dict) else None
    if (not isinstance(ids, list) or not ids or any(type(aid) is not int or aid <= 0 for aid in ids)
            or len(set(ids)) != len(ids)
            or receipt.get("errors") != ["native_paused_staging_needs_acknowledgement"]
            or receipt.get("generation_id") != bundle.get("generation_id")
            or receipt.get("source_sha256") != bundle.get("source_sha256")):
        raise ValueError("native_supported_pause_receipt_mismatch")
    return list(ids)


def calibrate_supported(api, bundle, scope, source_path, output, *, preview=False,
                        acknowledge_paused_ids=()):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    scope.bind_source_report(bundle["plan"]["config"]["dynamic_contract"])
    with scope.compilation():
        frozen = validate_bundle(bundle)
        authority = SupportedAuthority(scope, frozen, source_path, api, output)
        authority.check()
        with patch.object(dynamic, "assert_current",
                          side_effect=supported_currency_check(scope, authority)):
            receipt = native_calibration._calibrate_native(
                api, frozen, str(output), preview,
                acknowledge_paused_ids=acknowledge_paused_ids, source_path=str(source_path),
                authority_guard=authority, bundle_validator=validate_bundle,
                plan_validator=authority.validate_plan, proxy_context_factory=authority.proxies,
                authority_interval=AUTHORITY_INTERVAL_SECONDS, inventory_guard=True)
        receipt.update(scope="native-supported configuration", full_runtime_equivalent=False,
                       normal_call_verified=False, provider_requests=0,
                       account_configuration_restored=receipt.get("phase") == "complete",
                       runtime_options_applied=False, source_configuration_restored=False,
                       official_head_moved_during_calibration=copy.deepcopy(authority.head_moved),
                       newer_official_head_not_run_by_target=copy.deepcopy(authority.head_superseded),
                       regenerate_recommended=bool(authority.head_moved))
        admin_io.durable_json(str(output / "native-supported-calibration-receipt.json"), receipt)
        return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--source-cache", type=Path, help="可选的官方在线源码缓存")
    parser.add_argument("--capture-receipt", type=Path, help="高级选项：与source-cache配套的已验证采集回执")
    parser.add_argument("--config", type=Path, default=Path(__file__).resolve().parent / "config.yaml")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--target-url")
    parser.add_argument("--admin-key-file", type=Path)
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--ack-paused-staging", action="append", type=int, default=[])
    parser.add_argument("--time-budget-seconds", type=float,
                        help="整批校准的时间预算；默认按账号数量估算")
    parser.add_argument("--ack-paused-receipt", type=Path,
                        help="已核对的上一次阻断回执；确认其中列出的暂存账号暂停均非人工操作")
    parser.add_argument("--sub2api-ref",
                        help="可省略：默认取校准包自身记录的 Sub2API 发行版；填写时须与导出一致")
    args = parser.parse_args(argv)
    if not args.preview and not args.yes:
        parser.error("explicit supported calibration requires --yes; use --preview for read-only checking")
    bundle = json.loads(args.bundle.read_text(encoding="utf8"))
    if args.ack_paused_receipt:
        args.ack_paused_staging = args.ack_paused_staging + paused_ids_from_receipt(
            json.loads(args.ack_paused_receipt.read_text(encoding="utf8")), bundle)
    settings = tool.load_settings()
    if args.capture_receipt:
        if not args.source_cache:
            parser.error("--capture-receipt requires --source-cache")
        scope = CurrentSchemaScope(args.source_cache, args.capture_receipt)
    else:
        scope, _ = acquire_current_schema_scope(settings, args.source_cache,
            receipt_dir=args.output / "current-source-preparation",
            refs=source_refs(bundle_sub2api_ref(bundle, args.sub2api_ref)))
    settings.update(config_path=str(args.config.resolve()), dynamic_contract=scope.report,
                    dynamic_contract_cache_dir=str(scope.cache))
    budget = calibration_budget(len(bundle.get("calibration_accounts") or ()), args.time_budget_seconds)
    settings.update(admin_calibration_phase_seconds=budget, admin_calibration_total_seconds=budget)
    if args.target_url:
        settings["sub2api_base_url"] = args.target_url
    if args.admin_key_file:
        settings["sub2api_admin_key"] = args.admin_key_file.read_text(encoding="utf8").strip()
    receipt = calibrate_supported(tool.Sub2Api(settings), bundle, scope, args.config.resolve(),
        args.output, preview=args.preview, acknowledge_paused_ids=args.ack_paused_staging)
    print(json.dumps({k: receipt.get(k) for k in
        ("scope", "phase", "account_count", "account_configuration_restored", "runtime_options_applied", "normal_call_verified", "provider_requests", "regenerate_recommended")}, ensure_ascii=False))
    return 0 if receipt.get("phase") in ("complete", "preview") else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        # Failure details can contain private origins or paths. Keep them in
        # the requested private evidence folder and print only their type.
        if "--output" in sys.argv:
            try:
                failure_output = Path(sys.argv[sys.argv.index("--output") + 1]).resolve()
                failure_output.mkdir(parents=True, exist_ok=True)
                admin_io.durable_json(str(failure_output / "native-supported-failure.private.json"), {
                    "phase": "blocked", "error_type": type(error).__name__,
                    "reason": str(error), "traceback": traceback.format_exc(),
                    "normal_call_verified": False,
                })
            except (OSError, IndexError, ValueError):
                pass
        print(json.dumps({"phase": "blocked", "error_type": type(error).__name__,
                          "normal_call_verified": False}, ensure_ascii=False))
        raise SystemExit(1)
