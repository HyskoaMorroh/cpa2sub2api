"""Select a reviewed native source context for the observed deployed commit.

No account mutation occurs here. Runtime caches are separate from the ordinary
source CURRENT pointers, and a prior bundle is never relabelled or rewritten.
"""
import copy
import hashlib
import os
from pathlib import Path
import re
import shutil
import uuid

import admin_io
import dynamic_source_contract as dynamic
import native_export
import tool


class NativeRuntimeError(ValueError):
    pass


def _filesystem_path(value):
    value = os.path.abspath(os.fspath(value))
    if os.name == "nt" and not value.startswith("\\\\?\\"):
        value = "\\\\?\\UNC\\" + value[2:] if value.startswith("\\\\") else "\\\\?\\" + value
    return Path(value)


def bundle_target_ref(bundle):
    frozen = native_export.validate_calibration_payload(bundle)
    report = frozen["plan"]["config"]["dynamic_contract"]
    core = report["contracts"]["sub2api"]
    binding = frozen["native_contract"]["source_binding"]
    ref = report.get("target_ref") or core.get("ref")
    if (not isinstance(ref, str) or ref != core.get("ref")
            or not re.fullmatch(r"HEAD|v\d+\.\d+\.\d+(?:[-+][A-Za-z0-9_.-]+)?|[0-9a-f]{40}", ref)
            or core.get("commit") != binding.get("commit")
            or core.get("contract_id") != (binding.get("core_target_identity") or {}).get("contract_id")):
        raise NativeRuntimeError("native_bundle_source_ref_unverified")
    return ref


def runtime_cache_root(settings, target_commit):
    if not isinstance(settings, dict) or not isinstance(target_commit, str) or not re.fullmatch(r"[0-9a-f]{40}", target_commit):
        raise NativeRuntimeError("native_runtime_cache_identity_invalid")
    base = Path(settings.get("dynamic_contract_cache_dir") or Path(__file__).parent / ".upstream_cache").resolve()
    target = base / "native-runtime-contexts" / target_commit
    if not target.resolve().is_relative_to(base):
        raise NativeRuntimeError("native_runtime_cache_path_invalid")
    return str(_filesystem_path(admin_io.private_directory(target)))


def _controller_payload(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("accounts"), list) or not isinstance(payload.get("proxies"), list) or not isinstance(payload.get("groups"), dict):
        raise NativeRuntimeError("native_runtime_bundle_payload_invalid")
    result = copy.deepcopy(payload)
    names = [row.get("name") for row in result["accounts"] if isinstance(row, dict)]
    if len(names) != len(result["accounts"]) or any(not isinstance(name, str) or not name for name in names) or len(set(names)) != len(names):
        raise NativeRuntimeError("native_runtime_bundle_payload_invalid")
    for row in result["accounts"]:
        extra = row.get("extra")
        metadata = extra.get("upstream_model_metadata") if isinstance(extra, dict) else None
        if isinstance(metadata, dict):
            metadata.pop("synced_at", None)  # Catalogue freshness only; retain all advertised model limits.
    result["accounts"].sort(key=lambda row: row["name"])
    result["proxies"].sort(key=lambda row: native_export.canonical_json_sha256(row))
    return result


def assert_current_bundle_payload(plan, bundle):
    """Caller validates the seal first; changed compiler output requires a new export."""
    try:
        current = _controller_payload(tool.local_payload_for_plan(plan))
        previous = _controller_payload(bundle["local_payload"])
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        if isinstance(error, NativeRuntimeError):
            raise
        raise NativeRuntimeError("native_runtime_current_payload_unavailable") from None
    if native_export.canonical_json_sha256(current) != native_export.canonical_json_sha256(previous):
        raise NativeRuntimeError("native_runtime_current_payload_requires_new_export")


def prepare_bundle_context(settings, bundle, offline=False):
    """Refresh the bundle's sealed target ref in our own cache, never its saved path."""
    if not isinstance(settings, dict) or type(offline) is not bool:
        raise NativeRuntimeError("native_runtime_context_invalid")
    frozen = native_export.validate_calibration_payload(bundle)
    import runtime_fidelity
    runtime_fidelity.require_equivalent_plan(frozen["plan"], frozen["cpa_config_snapshot"])
    ref = bundle_target_ref(frozen)
    binding = frozen["native_contract"]["source_binding"]
    runtime_settings = copy.deepcopy(settings)
    runtime_settings["sub2api_source_ref"] = ref
    cache_root = runtime_cache_root(runtime_settings, binding["commit"])
    report = dynamic.refresh(runtime_settings, cache_root=cache_root, offline=offline)
    dynamic.assert_reviewed(report)
    dynamic.assert_current(report)
    core = report["contracts"]["sub2api"]
    if (core.get("commit") != binding["commit"] or core.get("ref") != ref
            or core.get("contract_id") != binding["core_target_identity"]["contract_id"]):
        raise NativeRuntimeError("native_runtime_bundle_source_changed")
    report["target_ref"] = ref
    runtime_settings["dynamic_contract"] = report
    plan, text, _, _ = tool.build_local_plan(runtime_settings)
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != frozen["source_sha256"]:
        raise NativeRuntimeError("native_runtime_bundle_source_changed")
    runtime_fidelity.require_equivalent_plan(plan, text)
    if plan.get("config_incomplete"):
        raise NativeRuntimeError("native_runtime_source_structure_incomplete")
    assert_current_bundle_payload(plan, frozen)
    proof = dynamic.refresh_native_contract(runtime_settings, dynamic_report=report, offline=offline)
    if (proof.get("supported") is not True
            or native_export.native_contract_sha256(proof) != native_export.native_contract_sha256(frozen["native_contract"])):
        raise NativeRuntimeError("native_runtime_bundle_proof_changed")
    return {"settings": runtime_settings, "plan": plan, "text": text, "proof": proof}


def _copy_snapshot(cache_root, kind, snapshot):
    source = _filesystem_path(snapshot["root"])
    cache_root = _filesystem_path(cache_root)
    parent = cache_root / "dynamic-contracts" / kind / snapshot["commit"]
    generation = uuid.uuid4().hex
    target = parent / generation
    target.mkdir(parents=True)
    for relative in snapshot["files"]:
        destination = target.joinpath(*relative.split("/"))
        if not destination.resolve().is_relative_to(target.resolve()):
            raise NativeRuntimeError("native_source_snapshot_path_invalid")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source.joinpath(*relative.split("/")), destination)
    manifest = {key: copy.deepcopy(value) for key, value in snapshot.items() if key != "root"}
    dynamic._publish_json(target / "manifest.json", manifest)
    dynamic._publish_json(parent / "CURRENT.json", generation)
    loaded = dynamic.load_snapshot(str(cache_root), kind, snapshot["commit"])
    if loaded is None or loaded.get("contract_id") != snapshot.get("contract_id"):
        raise NativeRuntimeError("native_source_snapshot_copy_unverified")
    return loaded


def _copy_comparison_baselines(report, runtime_root):
    reviewed = dynamic.load_reviewed_bundle().get("contracts", {})
    needed = []
    for kind, contract in report["contracts"].items():
        seed = reviewed.get(kind)
        comparison = report.get("comparisons", {}).get(kind) or {}
        changed_from_seed = isinstance(seed, dict) and any(
            isinstance(seed.get(field), dict) and isinstance(contract.get(field), dict)
            and seed[field] != contract[field] for field in ("files", "derived"))
        needs_source_bytes = changed_from_seed and dynamic.compare_reviewed(seed, contract).get("status") != "verified_reviewed"
        if comparison.get("compatibility_evidence") or needs_source_bytes:
            needed.append(kind)
    for kind in needed:
        seed = reviewed.get(kind)
        if not isinstance(seed, dict):
            raise NativeRuntimeError("native_source_comparison_baseline_unavailable")
        baseline = dynamic.load_snapshot(report["cache_root"], kind, seed.get("commit"))
        if (not isinstance(baseline, dict) or baseline.get("source_objects_verified") is not True
                or any(baseline.get(field) != seed.get(field) for field in ("repo", "commit", "contract_id"))
                or dynamic.compare_reviewed(seed, baseline).get("status") != "verified_reviewed"):
            raise NativeRuntimeError("native_source_comparison_baseline_unverified")
        _copy_snapshot(runtime_root, kind, baseline)


def _clone_runtime_report(report, selected, settings):
    """Make the selected tag a legal core cache entry without touching defaults."""
    runtime_root = Path(runtime_cache_root(settings, selected["commit"]))
    result = copy.deepcopy(report)
    contracts = {}
    for kind, contract in report["contracts"].items():
        snapshot = selected if kind == "sub2api" else dynamic.load_snapshot(report["cache_root"], kind, contract["commit"])
        if snapshot is None or snapshot.get("contract_id") != (selected if kind == "sub2api" else contract).get("contract_id"):
            raise NativeRuntimeError("native_source_snapshot_unavailable")
        contracts[kind] = _copy_snapshot(runtime_root, kind, snapshot)
    _copy_comparison_baselines(report, runtime_root)
    comparison = dynamic.compare_reviewed(report["contracts"]["sub2api"], selected)
    if comparison.get("status") != "verified_reviewed":
        raise NativeRuntimeError("native_runtime_core_not_equivalent")
    for kind, snapshot in contracts.items():
        dynamic._publish_json(runtime_root / "dynamic-contracts" / kind / "REVIEWED.json", snapshot["commit"])
    result["contracts"] = contracts
    result["cache_root"] = str(runtime_root)
    result["target_ref"] = selected["ref"]
    result["comparisons"]["sub2api"] = comparison
    provenance = result["provenance"]["sub2api"]
    provenance.update(commit=selected["commit"], contract_id=selected["contract_id"], repo=selected["repo"])
    if "ref" in provenance:
        provenance["ref"] = selected["ref"]
    if isinstance(result.get("candidates"), dict) and "sub2api" in result["candidates"]:
        result["candidates"]["sub2api"] = copy.deepcopy(contracts["sub2api"])
    result["contract_id"] = dynamic._report_id(result)
    dynamic.assert_reviewed(result)
    dynamic.assert_current(result)
    return result


def prepare_runtime_context(settings, api, plan, text, expected_bundle=None):
    if not isinstance(settings, dict) or not isinstance(plan, dict) or not isinstance(text, str):
        raise NativeRuntimeError("native_runtime_context_invalid")
    report = copy.deepcopy(plan["config"]["dynamic_contract"])
    dynamic.assert_current(report)
    dynamic.assert_reviewed(report)
    source_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if (plan.get("meta") or {}).get("config_sha256") != source_sha:
        raise NativeRuntimeError("native_runtime_source_digest_changed")
    import runtime_fidelity
    runtime_fidelity.require_equivalent_plan(plan, text)
    frozen = None
    if expected_bundle is not None:
        frozen = native_export.validate_calibration_payload(expected_bundle)
        runtime_fidelity.require_equivalent_plan(frozen["plan"], frozen["cpa_config_snapshot"])
        bundle_target_ref(frozen)
        if frozen["source_sha256"] != source_sha:
            raise NativeRuntimeError("native_runtime_bundle_source_changed")
        assert_current_bundle_payload(plan, frozen)
    identity_plan = copy.deepcopy(plan)
    evidence = tool._replacement_target_identity(api, identity_plan)
    if evidence.get("verified") is not True or not re.fullmatch(r"[0-9a-f]{40}", str(evidence.get("commit", ""))):
        raise NativeRuntimeError("native_runtime_identity_unverified")
    core = report["contracts"]["sub2api"]
    if frozen is not None and evidence["commit"] != frozen["native_contract"]["source_binding"]["commit"]:
        raise NativeRuntimeError("native_runtime_bundle_requires_new_online_export")
    if evidence["commit"] != core["commit"]:
        binding = identity_plan["config"].get("_replacement_target_binding") or {}
        selected = binding.get("target_contract") or {}
        if (binding.get("verified") is not True or binding.get("binding_mode") != "official_tag_source_equivalence"
                or binding.get("target_commit") != evidence["commit"] or selected.get("commit") != evidence["commit"]
                or selected.get("repo") != core.get("repo") or selected.get("ref") != binding.get("tag")
                or not isinstance(selected.get("root"), str)):
            raise NativeRuntimeError("native_runtime_tag_binding_unverified")
        if dynamic.compare_reviewed(core, selected).get("status") != "verified_reviewed":
            raise NativeRuntimeError("native_runtime_core_not_equivalent")
        report = _clone_runtime_report(report, selected, settings)
    else:
        report["target_ref"] = core["ref"]
    runtime_settings = copy.deepcopy(settings)
    runtime_settings["dynamic_contract"] = report
    runtime_plan, runtime_text, _, _ = tool.build_local_plan(runtime_settings)
    if runtime_text != text:
        raise NativeRuntimeError("native_runtime_source_or_plan_changed")
    runtime_fidelity.require_equivalent_plan(runtime_plan, runtime_text)
    if runtime_plan.get("config_incomplete"):
        raise NativeRuntimeError("native_runtime_source_structure_incomplete")
    if frozen is not None:
        assert_current_bundle_payload(runtime_plan, frozen)
    runtime_plan["config"].pop("_replacement_target_binding", None)
    runtime_plan["config"].pop("_replacement_target_evidence", None)
    proof = dynamic.refresh_native_contract(runtime_settings, dynamic_report=report, offline=False)
    if (proof.get("supported") is not True or (proof.get("source_binding") or {}).get("commit") != evidence["commit"]
            or ((proof.get("source_binding") or {}).get("core_target_identity") or {}).get("contract_id") != report["contracts"]["sub2api"]["contract_id"]):
        raise NativeRuntimeError("native_runtime_source_proof_unavailable")
    final_evidence = tool._replacement_target_identity(api, runtime_plan)
    if final_evidence.get("verified") is not True or final_evidence.get("commit") != proof["source_binding"]["commit"]:
        raise NativeRuntimeError("native_runtime_changed_during_source_preparation")
    if frozen is not None:
        if (native_export.native_contract_sha256(proof) != native_export.native_contract_sha256(frozen["native_contract"])
                or report["target_ref"] != bundle_target_ref(frozen)):
            raise NativeRuntimeError("native_runtime_bundle_proof_changed")
    return {"settings": runtime_settings, "plan": runtime_plan, "text": runtime_text,
            "proof": proof, "evidence": final_evidence}
