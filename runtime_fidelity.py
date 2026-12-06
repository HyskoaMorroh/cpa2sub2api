"""Request behavior evidence, separate from model/DTO equality.

The converter records losses at its responsible mapping boundaries.  Source
rule layouts are read from the identity-bound CPA schema, never field-name
whitelists.  Import boundaries reconstruct the proof from the same source.
"""
from collections import OrderedDict
import copy
import hashlib
import json
import re
from threading import RLock


FORMAT = "request-runtime-fidelity/1"
_MEMO = OrderedDict()
_MEMO_LOCK = RLock()
_MEMO_LIMIT = 16


class RuntimeFidelityError(ValueError):
    pass


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
        separators=(",", ":")).encode("utf8")).hexdigest()


def effective(record):
    return not (record.get("disabled") or record.get("_conversion_block_all")
                or record.get("_conversion_zero_weight"))


def unsupported(issues, record, role, code):
    """Record a mapping loss without retaining a key, URL or source value."""
    if not effective(record):
        return
    from model_fidelity import source_identity
    issues.append({"code": code, "role": role,
        "section": record.get("source_section") or record.get("section"),
        "record_identity": _digest(source_identity(record))})


def _lookup(root, path):
    value = root
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _type_name(value):
    return re.sub(r"^(?:\[\]|\*)+", "", str(value))


def _request_rule_layouts(derived):
    """Find typed parameter-rule arrays and their selector/parameter fields."""
    structs = derived.get("structs") or {}
    paths = derived.get("config_field_paths") or {}
    aliases = derived.get("canonical_field_aliases") or {}
    if not all(isinstance(value, dict) for value in (structs, paths, aliases)):
        raise RuntimeFidelityError("runtime_source_rule_schema_invalid")
    rule_types = {}
    for name, fields in structs.items():
        if not isinstance(fields, dict):
            continue
        parameters = [field for field, descriptor in fields.items()
            if isinstance(descriptor, dict) and descriptor.get("type")
            in ("map[string]any", "map[string]interface{}", "[]string")]
        selectors = [field for field, descriptor in fields.items()
            if isinstance(descriptor, dict) and str(descriptor.get("type", "")).startswith("[]")
            and _type_name(descriptor["type"]) in structs
            and any(isinstance(item, dict) and item.get("type") == "string"
                    for item in structs[_type_name(descriptor["type"])].values())]
        if parameters and selectors:
            rule_types[name] = (parameters, selectors)
    layouts = []
    for path, typ in paths.items():
        if "[]" in path or _type_name(typ) not in structs:
            continue
        fields = structs[_type_name(typ)]
        arrays = {field: rule_types[_type_name(descriptor.get("type"))]
            for field, descriptor in fields.items() if isinstance(descriptor, dict)
            and str(descriptor.get("type", "")).startswith("[]")
            and _type_name(descriptor.get("type")) in rule_types}
        # A parameter policy container has rule arrays, rather than a direct
        # account model list or operational counters.
        if arrays:
            layouts.append((path, aliases.get(path, path), arrays))
    return layouts


def _global_rule_issues(document, records, derived):
    if not any(effective(record) for record in records):
        return []
    result, seen = [], set()
    for legacy, canonical, arrays in _request_rule_layouts(derived):
        value = _lookup(document, legacy)
        if value is None:
            value = _lookup(document, canonical)
        if not isinstance(value, dict):
            continue
        for field, (parameter_fields, selector_fields) in arrays.items():
            for index, rule in enumerate(value.get(field) or []):
                if not isinstance(rule, dict):
                    continue  # The owning schema validation rejects bad rows.
                parameters = any(rule.get(name) for name in parameter_fields)
                selectors = any(rule.get(name) for name in selector_fields)
                if not parameters or not selectors:
                    continue
                path = canonical + "." + field + "[%d]" % index
                if path not in seen:
                    seen.add(path)
                    result.append({"code": "source_request_parameter_rule_has_no_native_consumer",
                                   "role": "request_parameter_rule", "path": path})
    return result


def _binding(report):
    contracts = (report or {}).get("contracts") or {}
    result = {}
    for kind in ("cpa", "sub2api"):
        contract = contracts.get(kind) or {}
        identifier = contract.get("contract_id")
        if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{64}", identifier):
            raise RuntimeFidelityError("runtime_source_identity_missing")
        result[kind] = {"contract_id": identifier,
                        "derived_sha256": _digest(contract.get("derived") or {})}
    return result


def _request_behavior_contract(report):
    import dynamic_source_contract as dynamic
    verifier = getattr(dynamic, "reviewed_request_behavior_contract", None)
    if verifier is None:
        return None
    contract = verifier(report)
    if not isinstance(contract, dict) or contract.get("format") != 1:
        raise RuntimeFidelityError("runtime_request_behavior_evidence_invalid")
    return contract


def _configuration_policy(settings):
    value=(settings.get("conversion_policy") or {}).get("native_limitation_policy","strict")
    if value not in ("strict","report"):
        raise RuntimeFidelityError("runtime_native_limitation_policy_invalid")
    return value


def _configuration_scope_verified(contract,report):
    scope=contract.get("configuration_scope",{})
    if not isinstance(scope,dict) or scope.get("verified") is not True:return False
    expected={kind:(report.get("contracts",{}).get(kind) or {}).get("contract_id") for kind in ("cpa","sub2api")}
    if scope.get("source_contract_ids")!=expected:
        raise RuntimeFidelityError("runtime_configuration_scope_identity_invalid")
    return True


def _wire_source_record(settings, record):
    """Keep source identity intact while checking the native enum domain."""
    import native_enum_roles
    if record.get("platform") in native_enum_roles.IR_PLATFORMS and record.get("type") in native_enum_roles.IR_TYPES:
        return native_enum_roles.wire_record(settings, record, source=True)
    return record


def _implicit_issues(records, report, *, policy="strict", document=None):
    contract = _request_behavior_contract(report)
    active = any(effective(record) for record in records)
    if contract is None:
        issues = []
        for record in records:
            unsupported(issues, record, "implicit_request_defaults",
                "source_implicit_request_behavior_evidence_missing")
        return issues, active, None
    sections = contract.get("sections")
    if not isinstance(sections, dict):
        raise RuntimeFidelityError("runtime_request_behavior_sections_invalid")
    configuration_only=policy=="report" and _configuration_scope_verified(contract,report)
    issues = []
    for record in records:
        if not effective(record):
            continue
        section = record.get("source_section") or record.get("section")
        start=len(issues)
        intrinsic=None
        if configuration_only and section in sections:
            native_record=_wire_source_record({"dynamic_contract":report},record)
            native=contract.get("native_account_configuration",{})
            candidate=_native_profile_exclusion_scope(native,contract,"implicit_request_defaults",native_record.get("platform"),native_record.get("type"))
            required_ids=[behavior.get("id") for behavior in sections[section] if isinstance(behavior,dict)
                and behavior.get("required",True) and (behavior.get("verified") is not True or behavior.get("equivalent") is not True)
                and (not behavior.get("target_platforms") or native_record.get("platform") in behavior["target_platforms"])]
            if (candidate is not None and required_ids and all(isinstance(value,str) for value in required_ids)
                    and isinstance(candidate.get("covered_behavior_ids"),list)
                    and all(isinstance(value,str) and value for value in candidate["covered_behavior_ids"])
                    and set(candidate["covered_behavior_ids"])==set(required_ids)):
                intrinsic=candidate
        if contract.get("required", True) and contract.get("verified") is not True:
            before=len(issues)
            unsupported(issues, record, "implicit_request_defaults",
                "source_implicit_runtime_closure_unverified")
            if intrinsic:
                for issue in issues[before:]:issue.update(classification="native_intrinsic",blocking=False,
                    native_reason="source_bound_known_implicit_default_exclusion",native_evidence=intrinsic)
        if section not in sections and contract.get("required", True):
            unsupported(issues, record, "implicit_request_defaults",
                "source_request_behavior_section_evidence_missing")
        for behavior in sections.get(section, []):
            if not isinstance(behavior, dict) or not isinstance(behavior.get("id"), str):
                raise RuntimeFidelityError("runtime_request_behavior_invalid")
            if behavior.get("target_platforms"):
                native_record = _wire_source_record({"dynamic_contract": report}, record)
                if native_record.get("platform") not in behavior["target_platforms"]:
                    continue
            if behavior.get("required", True) and (behavior.get("verified") is not True
                    or behavior.get("equivalent") is not True):
                before=len(issues)
                unsupported(issues, record, behavior["id"],
                    behavior.get("reason") or "source_implicit_request_behavior_has_no_native_consumer")
                if intrinsic:
                    for issue in issues[before:]:issue.update(classification="native_intrinsic",blocking=False,
                        native_reason="source_bound_known_implicit_default_exclusion",native_evidence=intrinsic)
        if configuration_only:
            scope=contract["configuration_scope"]
            derived=(report.get("contracts",{}).get("cpa") or {}).get("derived",{})
            aliases=derived.get("canonical_field_aliases",{})
            rows=_lookup(document or {},section)
            if rows is None:rows=_lookup(document or {},aliases.get(section,section))
            for unknown in scope.get("unknown_source_fields",[]):
                if unknown.get("section")==section and isinstance(rows,list) and any(isinstance(r,dict) and unknown.get("field") in r for r in rows):
                    unsupported(issues,record,unknown.get("field"),unknown.get("reason") or "source_configuration_field_producer_unverified")
    pending=any(i.get("blocking",True) for i in issues)
    return issues, pending, _digest(contract)


def _native_profile_exclusion_scope(native,behavior_contract,role,platform,typ):
    """A type gate only excludes the native feature it actually guards.

    An exemption for a source profile additionally needs source-bound effect
    coverage and a complete consumer/interface exclusion. The current request
    compiler issues no such positive closure proof, so unknown profile losses
    remain blocking instead of inheriting a TLS/mimic feature's type gate.
    """
    if not isinstance(native,dict) or not isinstance(behavior_contract,dict):return None
    scopes=native.get("source_feature_scopes")
    if not isinstance(scopes,dict):return None
    scope=scopes.get(role)
    bindings=behavior_contract.get("source_contract_ids")
    if (not isinstance(scope,dict) or scope.get("verified") is not True
            or not isinstance(bindings,dict) or set(bindings)!={"cpa","sub2api"}
            or any(not isinstance(value,str) or not value for value in bindings.values())
            or native.get("source_contract_id")!=bindings["sub2api"]
            or scope.get("source_contract_ids")!=bindings
            or scope.get("source_consumer_closure_complete") is not True
            or scope.get("native_consumer_closure_complete") is not True
            or scope.get("unaccounted_interfaces")!=[]):return None
    required=scope.get("required_source_effects")
    exclusions=scope.get("exclusions_by_platform_type")
    if not isinstance(exclusions,dict) or not isinstance(exclusions.get(platform),dict):return None
    covered=exclusions[platform].get(typ)
    if (not isinstance(required,list) or not required or not isinstance(covered,list)
            or any(not isinstance(effect,str) or not effect for effect in required+covered)
            or set(required)!=set(covered)):return None
    if role=="cloak" and native.get("configuration_interfaces",{}).get("request_cloaking") is True:return None
    return scope


def _native_limit(issue,record,behavior_contract,settings=None):
    """Only a concrete source/type/interface proof can exempt a mapping loss."""
    if issue.get("code") not in ("source_request_headers_cannot_be_preserved",
            "source_account_request_behavior_has_no_native_consumer",
            "source_response_alias_consumer_unverified","source_response_alias_condition_cannot_be_preserved",
            "native_response_alias_per_model_policy_unavailable", "native_response_model_intersects_byte_substitution",
            "native_response_alias_conditional_and_field_scope"):
        return None
    native=behavior_contract.get("native_account_configuration",{}) if isinstance(behavior_contract,dict) else {}
    if not isinstance(native,dict) or native.get("verified") is not True:return None
    native_record = _wire_source_record(settings, record) if settings is not None else record
    platform,typ=native_record.get("platform"),native_record.get("type")
    if not isinstance(platform,str) or not isinstance(typ,str) or not platform or not typ:return None
    role=issue.get("role");reason=None;evidence={"source_contract_id":native.get("source_contract_id"),"inventory_sha256":native.get("inventory_sha256")}
    if role=="headers":
        header=native.get("header_override",{})
        if header.get("consumer_scope",{}).get("verified") is not True:return None
        eligible=header.get("eligible_account_types",{})
        dropped=record.get("_unsupported_header_names") or []
        blocked=set(header.get("blocked_names",[]))
        if typ not in eligible.get(platform,[]):
            if typ not in header.get("evaluated_account_types",{}).get(platform,[]):return None
            reason="native_header_override_account_type_not_eligible"
        elif dropped and all(str(name).split("(",1)[0].strip().lower() in blocked for name in dropped):
            reason="native_header_override_protected_transport_header"
        if reason:evidence["header_scope"]=header.get("consumer_scope")
    elif role=="fingerprint":
        scope=_native_profile_exclusion_scope(native,behavior_contract,role,platform,typ)
        if scope is None:return None
        gate=native.get("fingerprint_type_gate",{})
        if (gate.get("verified") is True and typ in gate.get("evaluated_account_types",{}).get(platform,[])
                and typ not in gate.get("eligible_account_types",{}).get(platform,[])):
            reason="native_fingerprint_account_type_not_eligible";evidence["type_gate"]=gate;evidence["source_effect_scope"]=scope
    elif role=="cloak":
        scope=_native_profile_exclusion_scope(native,behavior_contract,role,platform,typ)
        if scope is None:return None
        gate=native.get("cloaking_type_gate",{})
        if (gate.get("verified") is True and typ in gate.get("evaluated_account_types",{}).get(platform,[])
                and typ not in gate.get("eligible_account_types",{}).get(platform,[])):
            reason="native_request_cloaking_account_type_not_eligible";evidence["type_gate"]=gate;evidence["source_effect_scope"]=scope
    elif role=="prompt_cache_key":
        scope=native.get("prompt_cache_default_scope",{})
        if (scope.get("verified") is True and scope.get("direct_responses_excluded") is True
                and platform==scope.get("platform") and typ==scope.get("account_type")):
            reason="native_prompt_cache_default_scope_excludes_direct_responses";evidence["payload_scope"]=scope
    elif (role=="response_alias" and native.get("configuration_interfaces",{}).get("response_alias_policy") is False
            and native.get("response_alias_consumer",{}).get("verified") is True
            and typ in native.get("response_alias_consumer",{}).get("eligible_account_types",{}).get(platform,[])):
        reason="native_account_response_alias_policy_configuration_interface_absent"
        evidence["consumer_scope"]=native["response_alias_consumer"]
        if issue.get("code") in ("native_response_alias_per_model_policy_unavailable", "native_response_model_intersects_byte_substitution",
                "native_response_alias_conditional_and_field_scope"):
            profile = native.get("response_model_policy", {}).get("by_platform", {}).get(platform, {})
            if profile.get("verified") is not True:
                return None
            reason = issue["code"]
            evidence["response_policy_scope"] = profile
    if not reason:return None
    return dict(issue,classification="native_intrinsic",blocking=False,native_reason=reason,native_evidence=evidence)


def _projection_issues(records,settings,behavior):
    """Check actual producers against independently established record values.

    Preserving a raw source snapshot does not consume a source property. This
    check catches a producer losing its mandatory/core mapping even when the
    DTO schema itself remains legal.
    """
    if not isinstance(behavior,dict) or not _configuration_scope_verified(behavior,settings.get("dynamic_contract") or {}):return []
    import tool
    import dynamic_source_contract as dynamic
    from model_fidelity import expected_relations
    issues=[]
    native=(settings.get("dynamic_contract") or {}).get("contracts",{}).get("sub2api",{}).get("derived",{})
    credential_roles=native.get("account_credential_roles",{})
    accounts=[]
    native_records=[]
    # Resolve any missing semantic source before entering the pure producer
    # transaction; source downloads and artifact writes stay outside it.
    import native_enum_roles
    native_enum_roles.reviewed_contract(settings)
    with dynamic.source_validation_scope(settings["dynamic_contract"]) as sealed:
        scoped_settings=dict(settings,dynamic_contract=sealed)
        for record in records:
            native_records.append(_wire_source_record(scoped_settings, record))
            try:accounts.append(tool.to_account(record,scoped_settings,{},{},{}))
            except (ValueError,KeyError,TypeError):accounts.append(None)
    for record,account,native_record in zip(records,accounts,native_records):
        if account is None:
            unsupported(issues,record,"native_configuration_producer","native_configuration_producer_failed");continue
        for field in ("platform","type"):
            if account.get(field)!=record.get(field):unsupported(issues,record,field,"native_configuration_producer_lost_core_field")
        if account.get("priority")!=record.get("new_priority"):
            unsupported(issues,record,"priority","native_configuration_producer_lost_priority")
        credentials=account.get("credentials") or {}
        fields=credential_roles.get("by_platform",{}).get(native_record.get("platform"),{}).get(native_record.get("type"),{})
        if credential_roles.get("verified") is not True or set(fields)!={"api_key","base_url","model_mapping"}:
            unsupported(issues,record,"credentials","native_configuration_credential_roles_unverified");continue
        for role in ("api_key","base_url"):
            if record.get(role) and credentials.get(fields[role])!=record[role]:
                unsupported(issues,record,role,"native_configuration_producer_lost_credential_field")
        try:relations=expected_relations(record,settings)
        except ValueError:
            unsupported(issues,record,"models","native_model_producer_evidence_unverified");continue
        mapping=credentials.get(fields["model_mapping"])
        projected=set()
        if isinstance(mapping,dict):
            for alias,wires in mapping.items():
                for wire in wires if isinstance(wires,list) else [wires]:
                    if isinstance(alias,str) and isinstance(wire,str):projected.add((alias,wire))
        if relations and projected!=relations:
            unsupported(issues,record,"models","native_configuration_producer_lost_model_relation")
        import response_policy
        expected_response = response_policy.policy_for_record(record, settings,
            behavior.get("native_account_configuration", {}).get("response_model_policy", {}))
        if expected_response.get("required") and not expected_response.get("reason"):
            if any((account.get("extra") or {}).get(field) is not value for field, value in expected_response.get("extra_flags", {}).items()):
                unsupported(issues, record, "response_alias", "native_configuration_producer_lost_response_policy")
        try:
            header=native.get("header_override",{})
            wanted,dropped=tool.build_local_headers(record.get("headers") or {},native_record.get("platform"),header,account_type=native_record.get("type"))
        except (ValueError,KeyError,TypeError):
            unsupported(issues,record,"headers","native_header_producer_evidence_unverified");continue
        fields=header.get("credential_fields",{})
        if wanted and (credentials.get(fields.get("enabled")) is not True or credentials.get(fields.get("mapping"))!=wanted):
            unsupported(issues,record,"headers","native_configuration_producer_lost_supported_headers")
    return issues


def build_report(document, records, settings, source_text, explicit_issues, *, source_complete=True):
    if type(source_complete) is not bool:
        raise RuntimeFidelityError("runtime_source_completeness_invalid")
    import dynamic_source_contract as dynamic
    report = settings.get("dynamic_contract") or dynamic.load_reviewed_bundle()
    issues = list(explicit_issues)
    policy=_configuration_policy(settings)
    try:
        binding = _binding(report)
    except RuntimeFidelityError:
        # Preserve a diagnostic plan without inventing an authority identifier.
        # An unbound report is never an importable positive proof.
        binding = {"status": "unverified", "missing_identity": True}
        issues.append({"code": "runtime_source_identity_unverified", "role": "source_authority"})
    derived = ((report or {}).get("contracts", {}).get("cpa", {}).get("derived") or {})
    try:
        issues.extend(_global_rule_issues(document, records, derived))
    except (RuntimeFidelityError, KeyError, TypeError):
        issues.append({"code": "runtime_source_rule_schema_unverified", "role": "source_authority"})
    try:
        implicit, pending, implicit_binding = _implicit_issues(records, report,policy=policy,document=document)
    except (ValueError, KeyError, TypeError):
        implicit, implicit_binding = [], None
        pending = any(effective(record) for record in records)
        issues.append({"code": "runtime_implicit_behavior_evidence_unverified", "role": "source_authority"})
    issues.extend(implicit)
    try:behavior=_request_behavior_contract(report)
    except (ValueError,KeyError,TypeError):behavior=None
    if policy=="report" and isinstance(behavior,dict) and _configuration_scope_verified(behavior,report):
        issues.extend(_projection_issues(records,dict(settings,dynamic_contract=report),behavior))
    if policy=="report" and isinstance(behavior,dict) and _configuration_scope_verified(behavior,report):
        from model_fidelity import source_identity
        indexed={_digest(source_identity(record)):record for record in records if effective(record)}
        import native_enum_roles
        import dynamic_source_contract as dynamic
        native_enum_roles.reviewed_contract(settings)
        with dynamic.source_validation_scope(report) as sealed:
            scoped_settings = dict(settings, dynamic_contract=sealed)
            issues=[_native_limit(issue,indexed[issue["record_identity"]],behavior,scoped_settings) or issue
                    if issue.get("record_identity") in indexed else issue for issue in issues]
    unique = {_digest(issue): issue for issue in issues}
    issues = [unique[key] for key in sorted(unique)]
    blocking=[i for i in issues if i.get("blocking",True)]
    native_limits=[i for i in issues if i.get("classification")=="native_intrinsic"]
    runtime_unknown=[i for i in issues if i.get("classification")=="runtime_unverified"]
    complete=source_complete and not blocking and not pending
    equivalent=source_complete and not issues and not pending
    result = {"format": FORMAT, "source_sha256": hashlib.sha256(source_text.encode("utf8")).hexdigest(),
        "contracts": binding, "source_complete": source_complete,
        "effective_records": sum(effective(record) for record in records),
        "implicit_behavior_contract_sha256": implicit_binding,
        "implicit_behavior_evidence_pending": pending, "issues": issues,
        "blocking_issues":blocking,"native_limitations":native_limits,"runtime_unverified":runtime_unknown,
        "native_limitation_policy":policy,"configuration_complete":complete,"runtime_equivalent":equivalent,
        "ok":complete}
    result["proof_sha256"] = _digest(result)
    return result


def require_plan(plan, source_text):
    """Recompute once per source/contract/settings, never trust a saved ok flag."""
    if not isinstance(plan, dict) or not isinstance(source_text, str):
        raise RuntimeFidelityError("runtime_fidelity_plan_invalid")
    proof = plan.get("runtime_fidelity")
    if not isinstance(proof, dict) or proof.get("format") != FORMAT:
        raise RuntimeFidelityError("runtime_fidelity_proof_missing_regenerate_source")
    settings = plan.get("config")
    if not isinstance(settings, dict):
        raise RuntimeFidelityError("runtime_fidelity_settings_invalid")
    import dynamic_source_contract as dynamic
    report = settings.get("dynamic_contract") or dynamic.load_reviewed_bundle()
    try:
        implicit_contract = _request_behavior_contract(report)
    except (ValueError, KeyError, TypeError):
        raise RuntimeFidelityError("runtime_fidelity_source_authority_unverified") from None
    key = (hashlib.sha256(source_text.encode("utf8")).hexdigest(), _digest(settings), _digest(implicit_contract))
    with _MEMO_LOCK:
        expected = _MEMO.get(key)
        if expected is not None:
            _MEMO.move_to_end(key)
    if expected is None:
        import tool
        try:
            rebuilt, _, _, _ = tool.build_local_plan(settings, source_text=source_text)
        except ValueError:
            raise RuntimeFidelityError("runtime_fidelity_source_reconstruction_failed") from None
        expected = rebuilt.get("runtime_fidelity")
        with _MEMO_LOCK:
            _MEMO[key] = copy.deepcopy(expected)
            _MEMO.move_to_end(key)
            while len(_MEMO) > _MEMO_LIMIT:
                _MEMO.popitem(last=False)
    if proof != expected:
        raise RuntimeFidelityError("runtime_fidelity_proof_changed_regenerate_source")
    if expected.get("source_complete") is not True:
        raise RuntimeFidelityError("runtime_fidelity_source_incomplete")
    if expected.get("configuration_complete",expected.get("ok")) is not True:
        raise RuntimeFidelityError("runtime_fidelity_request_behavior_not_equivalent")
    # The source-owning compiler will provide the implicit default closure.
    # Absence remains explicitly pending and cannot be promoted to evidence.
    if expected.get("implicit_behavior_evidence_pending"):
        raise RuntimeFidelityError("runtime_fidelity_implicit_behavior_evidence_pending")
    return copy.deepcopy(expected)


def require_current_plan(plan):
    """Reconstruct diagnostic evidence against the current source bytes."""
    if not isinstance(plan, dict) or not isinstance(plan.get("config"), dict):
        raise RuntimeFidelityError("runtime_fidelity_plan_invalid")
    if not isinstance(plan.get("runtime_fidelity"), dict):
        raise RuntimeFidelityError("runtime_fidelity_proof_missing_regenerate_source")
    import tool
    text, _ = tool.fetch_cpa_text(plan["config"])
    return require_plan(plan, text)


def require_equivalent_plan(plan, source_text):
    """Authorize forward effects only from independently reconstructed equivalence."""
    proof = require_plan(plan, source_text)
    if proof.get("runtime_equivalent") is not True:
        raise RuntimeFidelityError("runtime_fidelity_request_behavior_not_equivalent")
    return proof


def require_current_equivalent_plan(plan):
    """Require equivalent current source before forward output or target effects."""
    proof = require_current_plan(plan)
    if proof.get("runtime_equivalent") is not True:
        raise RuntimeFidelityError("runtime_fidelity_request_behavior_not_equivalent")
    return proof
