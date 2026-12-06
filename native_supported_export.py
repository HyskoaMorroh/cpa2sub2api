"""Portable, isolated native-supported schema export; never grants call readiness.

Run this module as a separate process. The temporary schema-reader adapters
validate current immutable CPA/Sub2API bytes and preserve the original blocked
report flags. They do not replace any runtime/effect validator or management API.
"""
import argparse
import contextlib
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import threading
import time
from unittest.mock import patch
import uuid

import dynamic_source_contract as dynamic
import model_fidelity
import native_enum_roles
import native_export
from native_runtime import _filesystem_path
import provider_policy
import response_policy
import runtime_config
import tool


def digest_file(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, value):
    with path.open("x", encoding="utf8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def progress(stage, **values):
    print(json.dumps(dict(stage=stage, time=time.time(), **values)), flush=True)


RELEASE_REF = re.compile(r"v\d+\.\d+\.\d+(?:[-+][A-Za-z0-9_.-]+)?")


# The only sources whose bytes this scope compiles. Everything else in
# dynamic.DEFAULT_SOURCES is reference material for the strict entry points.
REQUIRED_SOURCES = ("cpa", "sub2api")


def source_refs(sub2api_ref):
    """Optional official release the target runs; everything else stays HEAD.

    The value is a version the operator reads from the target (or that the
    calibration reports); it is resolved against the official repository at
    run time. No version is stored in this project.
    """
    if sub2api_ref is None:
        return {}
    ref = sub2api_ref if str(sub2api_ref).startswith("v") else "v" + str(sub2api_ref)
    if not RELEASE_REF.fullmatch(ref):
        raise ValueError("native_supported_source_ref_unsupported")
    return {"sub2api": ref}


def allowed_source_ref(kind, ref):
    return ref == "HEAD" or (kind == "sub2api" and isinstance(ref, str) and bool(RELEASE_REF.fullmatch(ref)))


def capture_authority_path(cache, receipt):
    reports = cache / "dynamic-contracts"
    if "authority_format" not in receipt:
        return reports / "last-report.json"
    digest = receipt.get("authority_sha256")
    if receipt["authority_format"] != "sha256-v1" or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("native_supported_current_byte_receipt_invalid")
    return reports / "capture-reports" / (digest + ".json")


def acquire_current_sources(cache, settings=None, receipt_dir=None, refs=None):
    """Fresh official acquisition for the portable default CLI (HEAD unless a release is named)."""
    refs = dict(refs or {})
    if any(not allowed_source_ref(kind, ref) for kind, ref in refs.items()):
        raise ValueError("native_supported_source_ref_unsupported")
    project = Path(__file__).resolve().parent
    paths = sorted(project.glob("*.py")) + [project / "reviewed_dynamic_contracts.json"]
    def seal():
        return {path.name: digest_file(path) for path in paths if path.is_file()}
    before = seal()
    progress("official_current_source_acquisition_started")
    settings = tool.latest_official_source_settings(tool.load_settings() if settings is None else copy.deepcopy(settings))
    settings["dynamic_contract_cache_dir"] = str(cache.resolve())
    for kind, ref in refs.items():
        settings["dynamic_contract_sources"][kind]["ref"] = ref
    report = dynamic.refresh(settings, cache_root=str(cache.resolve()), offline=False)
    # refresh publishes these canonical bytes; another capture may already own last-report.json.
    source_bytes = dynamic._canonical(report)
    sources, unavailable = {}, []
    for kind, default in dynamic.DEFAULT_SOURCES.items():
        observed = report.get("provenance", {}).get(kind, {})
        candidates = (report.get("candidates", {}).get(kind), report.get("contracts", {}).get(kind))
        current = next((item for item in candidates if isinstance(item, dict)
                        and item.get("repo") == default["repo"] and item.get("ref") == refs.get(kind, "HEAD")
                        and item.get("commit") == observed.get("commit")), None)
        if current is None:
            if kind in REQUIRED_SOURCES:
                raise ValueError("native_supported_current_source_unavailable")
            # Reference projects feed no exported field; record and continue.
            unavailable.append(kind)
            continue
        actual = dynamic.load_snapshot(str(cache.resolve()), kind, current["commit"])
        if (not actual or actual.get("source_objects_verified") is not True
                or actual.get("contract_id") != current["contract_id"]):
            if kind in REQUIRED_SOURCES:
                raise ValueError("native_supported_current_source_bytes_invalid")
            unavailable.append(kind)
            continue
        if kind in REQUIRED_SOURCES:
            sources[kind] = {key: copy.deepcopy(actual[key]) for key in ("repo", "ref", "commit", "contract_id")}
    after = seal()
    if before != after:
        raise ValueError("native_supported_source_compiler_changed_during_acquisition")
    receipt = {"mode": "portable-official-current-byte-capture", "capture_completed": True,
        "source_bytes_current_verified": True, "source_refresh_passed": False,
        "target_or_model_requests": 0, "authority_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "authority_format": "sha256-v1",
        "source_ready": report.get("status") == "verified" and report.get("block_import") is False,
        "runtime_equivalent": False, "sources": sources,
        "reference_sources_unavailable": sorted(unavailable),
        "code_before": before, "code_after": after, "code_inputs_unchanged": True}
    receipt_root = cache if receipt_dir is None else Path(receipt_dir).resolve()
    receipt_root.mkdir(parents=True, exist_ok=True)
    receipt_path = receipt_root / ("native-supported-capture-" + uuid.uuid4().hex + ".json")
    dynamic._publish_json(capture_authority_path(cache, receipt), report)
    write_json(receipt_path, receipt)
    progress("official_current_source_acquisition_completed", source_ready=receipt["source_ready"])
    return receipt_path


def acquire_current_schema_scope(settings=None, cache=None, receipt_dir=None, refs=None):
    """Fresh default source acquisition reusable by the supported lifecycle."""
    selected = tool.load_settings() if settings is None else copy.deepcopy(settings)
    selected_cache = Path(tool.project_path(selected.get("dynamic_contract_cache_dir") or ".native-supported-cache")) if cache is None else Path(cache)
    selected_cache = selected_cache.resolve()
    selected_cache.mkdir(parents=True, exist_ok=True)
    receipt_path = acquire_current_sources(selected_cache, selected, receipt_dir, refs)
    return CurrentSchemaScope(selected_cache, receipt_path), receipt_path


class CurrentSchemaScope:
    def __init__(self, cache, receipt):
        self.cache = cache.resolve()
        self.receipt = json.loads(receipt.read_text(encoding="utf8"))
        self.authority_path = capture_authority_path(self.cache, self.receipt)
        self.authority_bytes = self.authority_path.read_bytes()
        if (self.receipt.get("capture_completed") is not True
                or self.receipt.get("source_bytes_current_verified") is not True
                or self.receipt.get("code_inputs_unchanged") is not True
                or self.receipt.get("target_or_model_requests") != 0
                or self.receipt.get("authority_sha256") != hashlib.sha256(self.authority_bytes).hexdigest()):
            raise ValueError("native_supported_current_byte_receipt_invalid")
        self.original_report = json.loads(self.authority_bytes)
        self.current, self.texts, self.raw_manifest_hashes = {}, {}, {}
        for kind in ("cpa", "sub2api"):
            spec = self.receipt["sources"][kind]
            contract, texts = self.read_source(kind, spec)
            self.current[kind], self.texts[kind] = contract, texts
        self.report = copy.deepcopy(self.original_report)
        self.report["cache_root"] = str(self.cache)
        for kind, contract in self.current.items():
            self.report["contracts"][kind] = contract
        self.report["contract_id"] = dynamic._report_id(self.report)
        self.report_digest = dynamic._digest(dynamic._canonical(self.report))
        self.bound_reports = {self.report_digest: self.report}
        self.response_obligations = {}
        core = self.current["sub2api"]
        progress("native_enum_schema_started")
        self.enums = native_enum_roles.derive_enum_roles(self.texts["sub2api"], core["derived"],
                                                        self.texts["sub2api"], core["derived"])
        self.enums.update(source_binding={"repo": core["repo"], "commit": core["commit"], "contract_id": core["contract_id"]},
                          current_source_anchor=True, full_source_ready=False)
        progress("native_enum_schema_completed")
        identity = dynamic._native_identity(core, core["files"], core["git_blobs"])
        progress("native_import_schema_started")
        self.native = native_export.derive_native_contract(self.texts["sub2api"], identity)
        native_export._require_contract(self.native)
        progress("native_import_schema_completed")

    def read_source(self, kind, spec, *, rederive=True):
        progress("source_bytes_started", kind=kind)
        if (spec.get("repo") != dynamic.DEFAULT_SOURCES[kind]["repo"] or not allowed_source_ref(kind, spec.get("ref"))
                or not re.fullmatch(r"[0-9a-f]{40}", str(spec.get("commit", "")))):
            raise ValueError("native_supported_official_current_source_required")
        base = _filesystem_path(self.cache) / "dynamic-contracts" / kind / spec["commit"]
        generation = json.loads((base / "CURRENT.json").read_text(encoding="utf8"))
        if not isinstance(generation, str) or not re.fullmatch(r"[0-9a-f]{32}", generation):
            raise ValueError("native_supported_source_generation_invalid")
        root = base / generation
        raw = (root / "manifest.json").read_bytes()
        manifest = json.loads(raw)
        if (manifest.get("repo") != spec["repo"] or manifest.get("commit") != spec["commit"]
                or manifest.get("ref") != spec["ref"] or manifest.get("source_objects_verified") is not True
                or dynamic._contract_id(manifest) != spec["contract_id"]):
            raise ValueError("native_supported_manifest_identity_invalid")
        texts = {}
        for name, expected in manifest["files"].items():
            path = (root / name).resolve()
            if not path.is_relative_to(root.resolve()):
                raise ValueError("native_supported_source_path_escaped")
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != expected:
                raise ValueError("native_supported_source_bytes_changed")
            blob = hashlib.sha1(("blob %d\0" % len(content)).encode() + content).hexdigest()
            if blob != manifest["git_blobs"].get(name):
                raise ValueError("native_supported_source_git_blob_changed")
            texts[name] = content.decode("utf8")
        self.raw_manifest_hashes[kind] = hashlib.sha256(raw).hexdigest()
        progress("source_bytes_completed", kind=kind, files=len(texts))
        contract = copy.deepcopy(manifest)
        # Recompile facts from the verified current bytes with the current
        # parser. A parser fix does not rewrite cached source authority flags.
        if rederive:
            progress("source_schema_started", kind=kind)
            contract["derived"] = dynamic.derive(kind, texts)
            progress("source_schema_completed", kind=kind)
        contract["contract_id"] = dynamic._contract_id(contract)
        contract["root"] = str(root)
        return contract, texts

    def admission(self, report):
        value = dynamic._digest(dynamic._canonical(report))
        if value not in self.bound_reports:
            raise ValueError("native_supported_schema_report_changed")
        return True

    def bind_source_report(self, report):
        """Admit a sealed bundle's owning facts without rewriting its flags."""
        if (not isinstance(report, dict) or dynamic._report_id(report) != report.get("contract_id")
                or report.get("offline") is not False or report.get("block_import") is not True
                or report.get("required_sources_verified") is not False or report.get("status") != "blocked"):
            raise ValueError("native_supported_bound_report_scope_invalid")
        for kind in ("cpa", "sub2api"):
            contract = report.get("contracts", {}).get(kind)
            actual = self.current[kind]
            if (not isinstance(contract, dict) or dynamic._contract_id(contract) != contract.get("contract_id")
                    or any(contract.get(key) != actual.get(key) for key in
                           ("repo", "commit", "contract_id", "files", "git_blobs", "source_objects_verified", "derived"))):
                raise ValueError("native_supported_bound_source_facts_changed:" + kind)
        value = dynamic._digest(dynamic._canonical(report))
        self.bound_reports[value] = copy.deepcopy(report)
        return report

    def verify_unchanged(self):
        if self.authority_path.read_bytes() != self.authority_bytes:
            raise ValueError("native_supported_current_authority_changed")
        for kind in ("cpa", "sub2api"):
            spec = self.receipt["sources"][kind]
            before = self.raw_manifest_hashes[kind]
            _, texts = self.read_source(kind, spec, rederive=False)
            if self.raw_manifest_hashes[kind] != before or texts != self.texts[kind]:
                raise ValueError("native_supported_schema_source_changed")

    @contextlib.contextmanager
    def compilation(self):
        if threading.active_count() != 1:
            raise ValueError("native_supported_export_requires_isolated_process")
        owner = threading.get_ident()
        original_loader = dynamic.load_snapshot
        original_finalizer = tool.finalize_response_account
        def reader(cache, kind, commit, *args, include_texts=False, **kwargs):
            if threading.get_ident() != owner:
                raise ValueError("native_supported_schema_reader_crossed_thread")
            if (kind in self.current and commit == self.current[kind]["commit"]
                    and _filesystem_path(cache).resolve() == _filesystem_path(self.cache).resolve()):
                value = copy.deepcopy(self.current[kind])
                return (value, copy.deepcopy(self.texts[kind])) if include_texts else value
            return original_loader(cache, kind, commit, *args, include_texts=include_texts, **kwargs)
        @contextlib.contextmanager
        def scope(report):
            self.admission(report)
            sealed = dynamic._freeze_source(report)
            try:
                yield sealed
            finally:
                self.admission(report)
                self.admission(sealed)
        def provider_sources(report):
            self.admission(report)
            if any(self.original_report.get("comparisons", {}).get(kind, {}).get("status") != "verified_reviewed"
                   for kind in ("cpa", "sub2api")):
                raise ValueError("native_supported_provider_schema_comparison_unverified")
            return self.current["cpa"], self.current["sub2api"]
        def structural_response(record, account, settings, **options):
            self.admission(settings["dynamic_contract"])
            policy = response_policy.policy_for_record(record, settings)
            if policy.get("reason"):
                # A JSON projection does not establish an executable response
                # rewrite. Preserve the credential/model DTO unchanged and
                # retain the exact obligation for calibration/call evidence.
                self.response_obligations[record["name"]] = copy.deepcopy(policy)
                return
            return original_finalizer(record, account, settings, **options)
        with patch.object(dynamic, "assert_reviewed", side_effect=self.admission), \
             patch.object(dynamic, "source_validation_scope", side_effect=scope), \
             patch.object(dynamic, "load_snapshot", side_effect=reader), \
             patch.object(native_enum_roles, "reviewed_contract", side_effect=lambda *_args, **_kwargs: copy.deepcopy(self.enums)), \
             patch.object(provider_policy, "_verified_contracts", side_effect=provider_sources), \
             patch.object(tool, "finalize_response_account", side_effect=structural_response):
            yield
        self.verify_unchanged()


def source_identity(records):
    return sorted((str(row.get("section")), hashlib.sha256(str(row.get("api_key")).encode()).hexdigest(),
                   hashlib.sha256(str(row.get("base_url")).encode()).hexdigest()) for row in records)


def export(config, cache, capture_receipt, output):
    config, output = config.resolve(), output.resolve()
    if output.exists() and any(output.iterdir()):
        raise FileExistsError("native_supported_output_must_be_new_or_empty")
    output.mkdir(parents=True, exist_ok=True)
    raw = config.read_bytes()
    source_text = raw.decode("utf-8-sig")
    scope = CurrentSchemaScope(cache, capture_receipt)
    settings = tool.load_settings()
    settings.update(config_path=str(config), dynamic_contract_cache_dir=str(scope.cache), dynamic_contract=scope.report,
                    source_model_metadata_synced_at=datetime.fromtimestamp(config.stat().st_mtime, timezone.utc).isoformat(timespec="seconds"))
    started = time.monotonic()
    with scope.compilation():
        progress("source_plan_compile_started")
        document = tool._replacement_source_document(source_text)
        schema_issues = dynamic.validate_document(document, scope.report)
        if schema_issues:
            write_json(output / "source-schema-issues.json", schema_issues)
            raise ValueError("native_supported_source_document_requires_schema_fix")
        plan, text, _, warnings = tool.build_local_plan(settings, source_text=source_text)
        progress("source_plan_compile_completed", records=len(plan.get("accounts_raw", [])))
        if plan.get("source_structure_incomplete"):
            raise ValueError("native_supported_source_records_incomplete")
        normalized = dynamic.normalize_document(document, scope.report)
        collection, shape_issues = tool._local_source_for_collection(normalized)
        raw_records, omitted = tool.collect(collection)
        if shape_issues or omitted or source_identity(raw_records) != source_identity(plan["source_accounts_raw"]):
            raise ValueError("native_supported_source_key_endpoint_identity_changed")
        model_audit = model_fidelity.audit_records(plan["source_accounts_raw"], plan["accounts_raw"], plan["config"])
        if model_audit.get("ok") is not True:
            raise ValueError("native_supported_source_models_changed")
        progress("native_dto_projection_started")
        local = tool.local_payload_for_plan(plan)
        projection = native_export._project_native_exports(plan, local, scope.native, text)
        progress("native_dto_projection_completed", accounts=len(projection["native_data"]["accounts"]))
        companion = projection["calibration_payload"]
        companion["type"] = "cpa2sub2api-native-supported-diagnostic-calibration"
        companion.update(full_runtime_equivalent=False, production_apply_authorized=False,
                         requires_supported_scope_calibration=True, source_ready=False)
        native = projection["native_data"]
        runtime_requirements = runtime_config.compile_options_report(document, scope.current["cpa"], scope.current["sub2api"])
    if config.read_bytes() != raw:
        raise ValueError("native_supported_input_config_changed")
    (output / "source-original.config.yaml").write_bytes(raw)
    write_json(output / "native-frontend-import.expired-staging.json", native)
    write_json(output / "native-supported-calibration.diagnostic.json", companion)
    write_json(output / "source-full-plan.private.json", plan)
    write_json(output / "source-local-accounts.private.json", local)
    write_json(output / "native-import-schema.current.json", scope.native)
    write_json(output / "source-model-identity-audit.json", model_audit)
    runtime_requirements.update(applied_to_target=False, requires_target_configuration_reload=True,
                                source_ready=False, runtime_equivalent=False)
    write_json(output / "native-runtime-requirements.not-applied.json", runtime_requirements)
    (output / "native-runtime-env.not-applied.txt").write_text(
        "\n".join(str(row["env_key"]) + "=" + str(row["value"]) for row in runtime_requirements["options"]) + "\n", encoding="utf8")
    issues = plan["runtime_fidelity"].get("issues", [])
    coverage = {"mode": "native-supported-schema-projection", "source_bytes_current_verified": True,
        "full_source_ready": False, "runtime_equivalent": False, "all_native_supported_complete": False,
        "accounts": len(plan["accounts_raw"]), "source_records": len(plan["source_accounts_raw"]),
        "native_accounts": len(native["accounts"]), "source_key_endpoint_identity_preserved": True,
        "model_identity_preserved": True, "model_audit": model_audit,
        "native_web_format_validated": True, "all_native_accounts_expired_staging": True,
        "requires_supported_scope_calibration": True, "runtime_issues": issues,
        "source_metadata_unknowns": scope.original_report.get("comparisons", {}).get("cpamp", {}).get("unknown_nodes", []),
        "field_transfer": [{"name": account["name"], "native_import_fields": sorted(account),
            "calibration_fields": sorted(item["release_dto"]),
            "source_state": {key: item["release_dto"].get(key) for key in ("status", "schedulable", "expires_at")},
            "group_ref": item["group_ref"], "proxy_pending_calibration": bool(item["release_dto"].get("proxy_key"))}
            for account, item in zip(native["accounts"], companion["calibration_accounts"])],
        "native_schema_source_binding": scope.native["source_binding"],
        "source_verification_checked_at": scope.original_report.get("checked_at"),
        "source_fresh_for_effects": time.time() - scope.original_report.get("checked_at", 0) <= scope.original_report.get("plan_max_age_seconds", 0),
        "runtime_configuration": runtime_requirements,
        "response_effect_obligations": scope.response_obligations,
        "source_configuration_schema_validated": True, "warnings": warnings}
    write_json(output / "supported-unverified-native-gap-matrix.json", coverage)
    receipt = {"scope": "current-source schema projection only", "source_config_sha256": hashlib.sha256(raw).hexdigest(),
        "current_capture_authority_sha256": hashlib.sha256(scope.authority_bytes).hexdigest(),
        "native_schema_sha256": native_export.native_contract_sha256(scope.native), "model_or_management_requests": 0,
        "runtime_equivalent": False, "source_ready": False, "normal_call_ready": False,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "files": {path.name: digest_file(path) for path in sorted(output.iterdir()) if path.is_file()}}
    write_json(output / "delivery-receipt.json", receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description="Native-supported schema export; output is expired staging, requiring companion calibration.")
    parser.add_argument("--config", type=Path, default=Path(__file__).resolve().parent / "config.yaml")
    parser.add_argument("--source-cache", type=Path)
    parser.add_argument("--capture-receipt", type=Path, help="Advanced schema replay; no fresh-HEAD or call readiness is implied.")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--sub2api-ref", help="Official Sub2API release the target runs (for example the version its "
                        "admin page shows). Default: latest commit of the default branch.")
    args = parser.parse_args()
    sys.dont_write_bytecode = True
    if args.source_cache is None:
        settings = tool.load_settings()
        args.source_cache = Path(tool.project_path(settings.get("dynamic_contract_cache_dir") or ".native-supported-cache"))
    args.source_cache = args.source_cache.resolve()
    args.source_cache.mkdir(parents=True, exist_ok=True)
    if args.capture_receipt is None:
        args.capture_receipt = acquire_current_sources(args.source_cache, refs=source_refs(args.sub2api_ref))
    def network_guard(event, values):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.bind"}:
            raise PermissionError("native_supported_export_has_no_network_or_model_calls")
    sys.addaudithook(network_guard)
    result = export(args.config, args.source_cache, args.capture_receipt, args.output)
    print(json.dumps({key: result[key] for key in ("scope", "elapsed_seconds", "normal_call_ready", "runtime_equivalent")}))


if __name__ == "__main__":
    main()
