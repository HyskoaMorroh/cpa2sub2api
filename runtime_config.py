"""Apply source-derived native global options to existing deployment files.

No option, model, service name or source getter is selected here. The caller
supplies options proved by the current source contracts. Other services and
credential values remain byte-for-byte intact.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import uuid
from decimal import Decimal

import yaml


class RuntimeConfigError(ValueError):
    pass


def _duration_value(value):
    """The duration units are Go's public syntax, not a project default."""
    if not isinstance(value, str) or not value:
        raise RuntimeConfigError("source session duration must be a string")
    units = {"ns": Decimal("0.000000001"), "us": Decimal("0.000001"),
             "µs": Decimal("0.000001"), "μs": Decimal("0.000001"),
             "ms": Decimal("0.001"), "s": Decimal(1), "m": Decimal(60), "h": Decimal(3600)}
    negative = value.startswith("-")
    expression = value[1:] if value.startswith(("+", "-")) else value
    if expression == "0":
        return Decimal(0)
    offset, total = 0, Decimal(0)
    for match in re.finditer(r"(\d+(?:\.\d*)?|\.\d+)(ns|us|µs|μs|ms|s|m|h)", expression):
        if match.start() != offset:
            raise RuntimeConfigError("source duration syntax is unsupported")
        # Go durations store whole nanoseconds and discard a sub-nanosecond
        # fraction for each segment before adding the segments.
        total += Decimal(int(Decimal(match.group(1)) * units[match.group(2)] * Decimal(1000000000))) / Decimal(1000000000)
        offset = match.end()
    if offset != len(expression) or total * Decimal(1000000000) > Decimal(2**63 - 1) + int(negative):
        raise RuntimeConfigError("source duration syntax or Go duration range is unsupported")
    return -total if negative else total


def _duration_seconds(value):
    total = _duration_value(value)
    if total <= 0 or total != total.to_integral_value():
        raise RuntimeConfigError("source duration cannot be represented by native integer seconds")
    return int(total)


def _compile_session_options(document, cpa_contract, native_contract):
    """Compile only explicitly configured options with a verified native role."""
    if not isinstance(document, dict):
        raise RuntimeConfigError("source configuration must be an object")
    cpa = cpa_contract.get("derived", {})
    native = native_contract.get("derived", {})
    options = native.get("native_config_options") or native.get("native_option_roles", {}).get("native_config_options", {})
    role = options.get("roles", {}).get("session_affinity_ttl", {})
    source_options = cpa.get("source_config_options", {})
    source_role = source_options.get("roles", {}).get("session_affinity_ttl", {})
    # Find the source-declared role by semantic tokens; never assume a Go
    # identifier, source file or exact YAML spelling. Ambiguity fails closed.
    candidates = []
    for path, typ in cpa.get("config_field_paths", {}).items():
        if "[]" in path or typ != "string":
            continue
        words = set(re.findall(r"[a-z]+", path.lower()))
        if {"session", "affinity"} <= words and words & {"ttl", "duration", "lifetime"}:
            candidates.append(path)
    if source_role.get("verified") is True and source_options.get("verified") is True:
        candidates = [source_role["field_path"]]
    if not candidates:
        return []
    if cpa_contract.get("source_objects_verified") is True and (
            source_options.get("verified") is not True or source_role.get("verified") is not True):
        raise RuntimeConfigError("source session duration lacks a verified getter and expiry consumer")
    if len(candidates) != 1:
        raise RuntimeConfigError("source session duration role is ambiguous")
    path = cpa.get("canonical_field_aliases", {}).get(candidates[0], candidates[0])
    paths = [path.split("."), candidates[0].split(".")]
    if source_role.get("verified") is True:
        paths = [item.split(".") for item in source_role.get("aliases", []) + source_role.get("canonical_paths", []) + [candidates[0]]]
    paths = list(dict.fromkeys(tuple(pieces) for pieces in paths))
    found = []
    for pieces in paths:
        value = document
        for part in pieces:
            if not isinstance(value, dict) or part not in value:
                break
            value = value[part]
        else:
            found.append((list(pieces), value))
    if not found and source_role.get("verified") is not True:
        if native_contract.get("source_objects_verified") and cpa_contract.get("source_objects_verified"):
            raise RuntimeConfigError("omitted source session duration lacks a verified default consumer")
        return []
    if found and any(value != found[0][1] for _, value in found):
        raise RuntimeConfigError("source session duration aliases conflict")
    if (options.get("verified") is not True or role.get("verified") is not True
            or not native_contract.get("source_objects_verified") or not cpa_contract.get("source_objects_verified")
            or not role.get("env_key")):
        raise RuntimeConfigError("native global session option lacks verified source consumers")
    default = source_role.get("default_seconds")
    has_default = (source_options.get("verified") is True and source_role.get("verified") is True
                   and type(default) is int and default > 0)
    explicit = bool(found)
    default_applied = not explicit
    if not found:
        if not has_default or source_role.get("omitted_value_behavior") != "use_default":
            raise RuntimeConfigError("omitted source duration default is unverified")
        seconds = default
    elif has_default:
        value = found[0][1]
        if not isinstance(value, str):
            raise RuntimeConfigError("source session duration must be a string")
        if source_role.get("trim_space") is True:
            value = value.strip()
        try:
            duration = _duration_value(value)
        except RuntimeConfigError:
            behavior = "empty_value_behavior" if not value else "invalid_value_behavior"
            if source_role.get(behavior) != "use_default":
                raise
            duration = Decimal(default)
            default_applied = True
        if duration <= 0:
            if source_role.get("nonpositive_value_behavior") != "use_default":
                raise RuntimeConfigError("nonpositive source duration behavior is unverified")
            duration = Decimal(default)
            default_applied = True
        if duration != duration.to_integral_value():
            raise RuntimeConfigError("source duration cannot be represented by native integer seconds")
        seconds = int(duration)
    else:
        seconds = _duration_seconds(found[0][1])
    return [{"env_key": role["env_key"], "value": seconds, "verified": True,
             "source_path": found[0][0] if found else candidates[0].split("."), "explicit_source_value": explicit,
             "source_default_applied": default_applied, "scope": role["scope"],
             "source_binding": {"cpa": cpa_contract["contract_id"], "sub2api": native_contract["contract_id"]},
             "all_paths_configurable": role.get("all_paths_configurable") is True,
             "fixed_consumers": role.get("fixed_consumers", [])}]


def _source_scalar(document, role):
    paths=list(dict.fromkeys(role.get("aliases",[])+role.get("canonical_paths",[])+[role["field_path"]]))
    found=[]
    for path in paths:
        value=document
        for part in path.split("."):
            if not isinstance(value,dict) or part not in value:break
            value=value[part]
        else:found.append((path,value))
    if found and any(type(value) is not int for _,value in found):
        raise RuntimeConfigError("source runtime scalar must be a Go integer")
    if found and any(value!=found[0][1] for _,value in found):
        raise RuntimeConfigError("source runtime scalar aliases conflict")
    value=found[0][1] if found else role.get("default_value")
    if type(value) is not int or not -(1<<63)<=value<(1<<63):
        raise RuntimeConfigError("source runtime scalar default or integer range is unverified")
    return value,bool(found),found[0][0] if found else role["field_path"]


def compile_options_report(document, cpa_contract, native_contract):
    """Compile independently proved native controls and retain their limits."""
    if not isinstance(document,dict):raise RuntimeConfigError("source configuration must be an object")
    result={"options":_compile_session_options(document,cpa_contract,native_contract),"limitations":[]}
    source=cpa_contract.get("derived",{}).get("source_config_options",{}).get("roles",{})
    native=native_contract.get("derived",{}).get("native_config_options",{})
    native_roles=native.get("roles",{})
    def limitation(kind,code,**extra):
        result["limitations"].append(dict(role=kind,code=code,classification="native_intrinsic_limit",**extra))
    for kind in ("request_body_limit","stream_keepalive_interval","nonstream_keepalive_interval"):
        role=source.get(kind)
        if not role:continue
        if role.get("verified") is not True or cpa_contract.get("source_objects_verified") is not True:
            limitation(kind,"source_runtime_scalar_role_unverified")
            result["limitations"][-1]["classification"]="proof_gap"
            continue
        value,explicit,path=_source_scalar(document,role)
        native_role=native_roles.get(kind,{})
        evidence={"source_path":path.split("."),"explicit_source_value":explicit,
                  "source_binding":{"cpa":cpa_contract.get("contract_id"),"sub2api":native_contract.get("contract_id")}}
        if kind=="request_body_limit" and value<=0:
            limitation(kind,"native_request_body_unlimited_unrepresentable",**evidence)
            continue
        if (native.get("verified") is not True or native_role.get("verified") is not True
                or native_contract.get("source_objects_verified") is not True or not native_role.get("fields")):
            limitation(kind,"native_runtime_scalar_consumer_unverified",**evidence)
            result["limitations"][-1]["classification"]="proof_gap"
            continue
        effective=value if kind=="request_body_limit" else max(0,value)
        for field in native_role["fields"]:
            if (field.get("verified") is not True or not re.fullmatch(r"[A-Z][A-Z0-9_]*",field.get("env_key",""))
                    or not field.get("consumer_evidence")):
                raise RuntimeConfigError("native scalar configuration field lacks a source-bound consumer")
            minimum,maximum=field.get("minimum"),field.get("maximum")
            permitted_zero=effective==0 and field.get("zero_allowed") is True
            if not permitted_zero and (type(minimum) is not int or effective<minimum or type(maximum) is int and effective>maximum):
                limitation(kind,"native_request_body_value_outside_consumer_range" if kind=="request_body_limit"
                    else "native_nonstream_keepalive_value_outside_consumer_range" if kind=="nonstream_keepalive_interval"
                    else "native_stream_keepalive_value_outside_consumer_range",native_path=field.get("path"),
                    configured_value=value,minimum=minimum,maximum=maximum,**evidence)
                continue
            result["options"].append(dict(env_key=field["env_key"],value=effective,verified=True,
                source_path=path.split("."),explicit_source_value=explicit,source_default_applied=not explicit,
                source_binding=evidence["source_binding"],scope=field["scope"],native_path=field["path"],
                consumer_evidence=field["consumer_evidence"],source_consumer_evidence=role.get("consumer_evidence",[]),
                all_paths_configurable=False,role=kind))
        if kind=="request_body_limit" and native_role.get("fixed_decoded_body_limits"):
            limitation(kind,"native_request_body_fixed_decoding_limits",fixed_decoded_body_limits=native_role["fixed_decoded_body_limits"],
                configured_value=value,scope="compressed request decoding remains constrained by native fixed consumers",**evidence)
        if kind=="stream_keepalive_interval":
            limitation(kind,"native_stream_keepalive_timing_format_and_ws_scope_unverified",
                scope="SSE interval controls only; before-first-token timing, heartbeat bytes and WebSocket Ping paths are separate",**evidence)
        if kind=="nonstream_keepalive_interval":
            limitation(kind,"native_nonstream_keepalive_image_only_scope_limit",
                scope="image JSON interval only; other nonstream endpoints, start timing and heartbeat bytes are separate",**evidence)
    _compile_attempt_limit(document,cpa_contract,native_contract,source,native,result,limitation)
    keys=[row["env_key"] for row in result["options"]]
    if len(keys)!=len(set(keys)):raise RuntimeConfigError("native runtime configuration roles collide")
    return result


def _compile_attempt_limit(document, cpa_contract, native_contract, source, native, result, limitation):
    """Source cap on distinct credentials per round -> native account-switch limits.

    Trying N credentials is one first choice plus N-1 switches. The additional
    retry rounds of the source and the wait between them have no native
    counterpart and are reported, as are the two values the native limits
    cannot express.
    """
    kind="credential_attempt_limit";role=source.get(kind)
    if not role:return
    def gap(code,**extra):
        limitation(kind,code,**extra)
        result["limitations"][-1]["classification"]="proof_gap"
    if role.get("verified") is not True or cpa_contract.get("source_objects_verified") is not True:
        return gap("source_runtime_scalar_role_unverified")
    value,explicit,path=_source_scalar(document,role)
    native_role=native.get("roles",{}).get(kind,{})
    evidence={"source_path":path.split("."),"explicit_source_value":explicit,
              "source_binding":{"cpa":cpa_contract.get("contract_id"),"sub2api":native_contract.get("contract_id")}}
    if value<=0:
        return limitation(kind,"native_unlimited_credential_attempts_unrepresentable",configured_value=value,**evidence)
    fields=native_role.get("fields") or []
    if (native.get("verified") is not True or native_role.get("verified") is not True
            or native_contract.get("source_objects_verified") is not True or not fields):
        return gap("native_runtime_scalar_consumer_unverified",**evidence)
    if value==1:
        return limitation(kind,"native_single_credential_attempt_unrepresentable",configured_value=value,**evidence)
    for field in fields:
        if (field.get("verified") is not True or not re.fullmatch(r"[A-Z][A-Z0-9_]*",field.get("env_key",""))
                or not field.get("consumer_evidence") or type(field.get("minimum")) is not int or value-1<field["minimum"]):
            raise RuntimeConfigError("native scalar configuration field lacks a source-bound consumer")
        result["options"].append(dict(env_key=field["env_key"],value=value-1,verified=True,source_value=value,
            source_path=path.split("."),explicit_source_value=explicit,source_default_applied=not explicit,
            source_binding=evidence["source_binding"],scope=field["scope"],native_path=field["path"],
            consumer_evidence=field["consumer_evidence"],source_consumer_evidence=role.get("consumer_evidence",[]),
            all_paths_configurable=False,role=kind))
    limitation(kind,"native_retry_rounds_and_wait_have_no_account_switch_equivalent",configured_value=value,
        scope="one pass of account switches; additional source retry rounds and the wait between rounds are separate",**evidence)


def compile_options(document, cpa_contract, native_contract):
    """Backward-compatible option list; exports retain limitations separately."""
    return compile_options_report(document,cpa_contract,native_contract)["options"]


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _normal_repo(value):
    parts = str(value).split("@")[0].split(":")[0].lower().split("/")
    return "/".join(re.sub(r"[-_]", "", part) for part in parts[-2:])


def _mapping(node):
    if not isinstance(node, yaml.MappingNode):
        raise RuntimeConfigError("deployment mapping is malformed")
    values = {}
    for key, value in node.value:
        if not isinstance(key, yaml.ScalarNode) or key.value in values:
            raise RuntimeConfigError("deployment mapping keys are ambiguous")
        values[key.value] = value
    return values


def _text(data):
    try:
        return data.decode("utf-8-sig"), data.startswith(b"\xef\xbb\xbf"), "\r\n" if b"\r\n" in data else "\n"
    except UnicodeError:
        raise RuntimeConfigError("existing deployment files must be UTF-8") from None


def _bytes(text, bom):
    return (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8")


def prepare_existing(directory, native_repository, options):
    """Prepare a private transaction, without modifying deployment files."""
    root = Path(directory).resolve()
    paths = [root / ".env", root / "docker-compose.yml"]
    if any(not p.is_file() or p.is_symlink() for p in paths):
        raise RuntimeConfigError("both existing ordinary deployment files are required")
    before = {str(p): p.read_bytes() for p in paths}
    env, env_bom, env_nl = _text(before[str(paths[0])])
    compose, compose_bom, compose_nl = _text(before[str(paths[1])])
    try:
        document = yaml.compose(compose)
        services = _mapping(_mapping(document).get("services"))
    except (yaml.YAMLError, AttributeError):
        raise RuntimeConfigError("existing Compose syntax is unsupported") from None
    matches = []
    for name, node in services.items():
        fields = _mapping(node)
        image = fields.get("image")
        if isinstance(image, yaml.ScalarNode) and _normal_repo(image.value) == _normal_repo(native_repository):
            matches.append((name, node, fields))
    if len(matches) != 1:
        raise RuntimeConfigError("native deployment service is absent or ambiguous")
    name, service, fields = matches[0]
    environment = fields.get("environment")
    replacements, additions, changes = [], [], []
    entries = {}
    if isinstance(environment, yaml.SequenceNode):
        for item in environment.value:
            if not isinstance(item, yaml.ScalarNode) or "=" not in item.value:
                raise RuntimeConfigError("Compose environment list is unsupported")
            key = item.value.split("=", 1)[0]
            if key in entries:
                raise RuntimeConfigError("duplicate native environment option")
            entries[key] = item
    elif isinstance(environment, yaml.MappingNode):
        entries = _mapping(environment)
    elif environment is not None:
        raise RuntimeConfigError("Compose environment form is unsupported")
    # This namespace is reserved for this writer. Remove a retired generated
    # option only when both existing files still contain its exact wiring.
    intended = {option.get("env_key") for option in options}
    generated = re.findall(r"(?m)^CPA2SUB2API_([A-Z][A-Z0-9_]*)=[^\r\n]*", env)
    if len(generated) != len(set(generated)):
        raise RuntimeConfigError("duplicate generated deployment variable")
    for key in sorted(set(generated) - intended):
        variable = "CPA2SUB2API_" + key
        item = entries.get(key)
        expression = item.value.split("=", 1)[1] if isinstance(environment, yaml.SequenceNode) and item is not None else getattr(item, "value", None)
        reference = re.fullmatch(r"\$\{" + re.escape(variable) + r":-([^{}\r\n]+)\}", expression or "")
        value = re.search(r"(?m)^" + re.escape(variable) + r"=([^\r\n]*)", env)
        def references(node):
            if isinstance(node, yaml.ScalarNode):
                return [(node, match) for match in re.finditer(r"\$\{" + re.escape(variable) + r"(?=[}:?+\-])", node.value)]
            if isinstance(node, yaml.SequenceNode):
                return [entry for child in node.value for entry in references(child)]
            if isinstance(node, yaml.MappingNode):
                return [entry for pair in node.value for child in pair for entry in references(child)]
            return []
        uses = references(document)
        if (not isinstance(item, yaml.ScalarNode) or not isinstance(expression, str)
                or reference is None or value is None or reference.group(1) != value.group(1)
                or len(uses) != 1 or uses[0][0] is not item
                or item.start_mark.line != item.end_mark.line or getattr(environment, "flow_style", False)):
            raise RuntimeConfigError("retired generated deployment wiring changed; preserved")
        start = compose.rfind("\n", 0, item.start_mark.index) + 1
        end = compose.find("\n", item.end_mark.index)
        end = len(compose) if end < 0 else end + 1
        replacements.append((start, end, ""))
        env = re.sub(r"(?m)^" + re.escape(variable) + r"=[^\r\n]*(?:\r?\n|$)", "", env)
        changes.append({"env_key": key, "variable": variable,
                        "action": "remove_managed_override", "scope": "retired generated option"})
    seen = set()
    for option in options:
        key, value = option.get("env_key"), option.get("value")
        if (option.get("verified") is not True or not option.get("source_binding")
                or not isinstance(key, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key)
                or key in seen or isinstance(value, bool) or not isinstance(value, (str, int, float))
                or not re.fullmatch(r"[-+A-Za-z0-9_.:/]+", str(value))):
            raise RuntimeConfigError("native global option lacks a verified scalar contract")
        seen.add(key)
        variable = "CPA2SUB2API_" + key
        env_line = variable + "=" + str(value)
        pattern = re.compile(r"(?m)^" + re.escape(variable) + r"=[^\r\n]*")
        occurrences = list(pattern.finditer(env))
        if len(occurrences) > 1:
            raise RuntimeConfigError("duplicate generated deployment variable")
        if occurrences:
            env = pattern.sub(env_line, env)
        else:
            env = env.rstrip("\r\n") + env_nl + env_line + env_nl
        expression = "${" + variable + ":-" + str(value) + "}"
        item = entries.get(key)
        if item is not None:
            if item.start_mark.line != item.end_mark.line:
                raise RuntimeConfigError("multiline native environment option is unsupported")
            if isinstance(environment, yaml.SequenceNode):
                replacement = key + "=" + expression
                replacements.append((item.start_mark.index, item.end_mark.index, replacement))
            else:
                replacements.append((item.start_mark.index, item.end_mark.index, json.dumps(expression)))
        else:
            additions.append((key, expression))
        changes.append({"env_key": key, "variable": variable, "value": value, "action": "set",
                        "source_path": option.get("source_path"), "scope": option.get("scope")})
    for start, end, replacement in sorted(replacements, reverse=True):
        compose = compose[:start] + replacement + compose[end:]
    if additions:
        # Resolve marks again after replacements; untouched comments survive.
        tree = yaml.compose(compose)
        node = _mapping(_mapping(tree)["services"])[name]
        current = _mapping(node).get("environment")
        lines = compose.splitlines(keepends=True)
        if current is None:
            insertion = node.start_mark.line
            indent = " " * (node.start_mark.column)
            block = indent + "environment:" + compose_nl
            block += "".join(indent + "  - " + k + "=" + v + compose_nl for k, v in additions)
        else:
            insertion = current.end_mark.line
            indent = " " * current.start_mark.column
            if isinstance(current, yaml.SequenceNode):
                block = "".join(indent + "- " + k + "=" + v + compose_nl for k, v in additions)
            else:
                block = "".join(indent + k + ": " + json.dumps(v) + compose_nl for k, v in additions)
        lines.insert(insertion, block)
        compose = "".join(lines)
    # Parse our result and confirm every intended option reached exactly once.
    try:
        after_doc = yaml.safe_load(compose)
        values = after_doc["services"][name]["environment"]
        resolved = dict(v.split("=", 1) for v in values) if isinstance(values, list) else (values or {})
        if any((c["env_key"] in resolved if c["action"] == "remove_managed_override" else
                resolved.get(c["env_key"]) != "${" + c["variable"] + ":-" + str(c["value"]) + "}") for c in changes):
            raise RuntimeConfigError("generated native global options did not round trip")
    except (yaml.YAMLError, KeyError, TypeError):
        raise RuntimeConfigError("generated deployment configuration did not round trip") from None
    after = {str(paths[0]): _bytes(env, env_bom), str(paths[1]): _bytes(compose, compose_bom)}
    return {"directory": str(root), "service": name, "changes": changes,
            "changed_files": [p for p in before if before[p] != after[p]],
            "before_sha256": {p: _digest(v) for p, v in before.items()},
            "_before": before, "_after": after}


def summary(plan):
    """A credential-free view suitable for CLI reports."""
    return {k: v for k, v in plan.items() if not k.startswith("_")}


def apply_existing(plan, backup_directory):
    """Write only the two existing files, preserving a private rollback record."""
    import admin_io
    for path, expected in plan["before_sha256"].items():
        if _digest(Path(path).read_bytes()) != expected:
            raise RuntimeConfigError("deployment files changed after preparation")
    if not plan["changed_files"]:
        return dict(summary(plan), backup_path=None, applied=True, restart_required=False)
    private = Path(admin_io.private_directory(backup_directory))
    backup = private / ("runtime-config-" + uuid.uuid4().hex + ".json")
    admin_io.durable_json(str(backup), {"before_sha256": plan["before_sha256"],
                                     "original_text": {p: v.decode("utf-8") for p, v in plan["_before"].items()}})
    written = []
    try:
        for path in plan["changed_files"]:
            if _digest(Path(path).read_bytes()) != plan["before_sha256"][path]:
                raise RuntimeConfigError("deployment files changed before replacement")
            handle, pending = tempfile.mkstemp(prefix="runtime-", dir=str(private))
            try:
                with os.fdopen(handle, "wb") as stream:
                    stream.write(plan["_after"][path]); stream.flush(); os.fsync(stream.fileno())
                os.replace(pending, path)
            finally:
                if os.path.exists(pending): os.unlink(pending)
            written.append(path)
        if any(Path(p).read_bytes() != plan["_after"][p] for p in plan["changed_files"]):
            raise RuntimeConfigError("deployment write readback mismatch")
    except Exception:
        for path in written:
            # Do not overwrite another writer during rollback.
            if Path(path).read_bytes() == plan["_after"][path]:
                Path(path).write_bytes(plan["_before"][path])
        raise
    return dict(summary(plan), backup_path=str(backup), applied=True,
                restart_required=bool(written))


def write_for_plan(plan, source_text, output_directory):
    """Generate global-option requirements alongside every account export.

    If matching deployment files already exist next to this project, update
    them through the same source-derived plan. Never create new host configs
    or restart any service. A different host must apply its requirements.
    """
    import admin_io
    contracts = plan.get("config", {}).get("dynamic_contract", {}).get("contracts", {})
    document = yaml.safe_load(source_text)
    compiled = compile_options_report(document, contracts.get("cpa", {}), contracts.get("sub2api", {}))
    options = compiled["options"]
    report = {"source_sha256": _digest(source_text.encode("utf-8")), "options": options,
              "limitations": compiled["limitations"], "complete_native_runtime_equivalence": False,
              "server_restart_performed": False, "deployment_files_created": False,
              "configuration_controlled_only": True, "live_runtime_verified": False}
    policy = (plan.get("config", {}).get("conversion_policy") or {}).get("runtime_file_policy", "report")
    if policy not in ("report", "update_existing"):
        raise RuntimeConfigError("runtime file generation policy is invalid")
    report["runtime_file_policy"] = policy
    directory = Path(__file__).resolve().parent.parent
    env_path = directory / ".env"
    managed_options_present = (env_path.is_file() and re.search(
        r"(?m)^CPA2SUB2API_[A-Z][A-Z0-9_]*=", _text(env_path.read_bytes())[0]) is not None)
    if options or managed_options_present:
        if policy == "update_existing" and (directory / ".env").is_file() and (directory / "docker-compose.yml").is_file():
            transaction = prepare_existing(directory, contracts["sub2api"]["repo"], options)
            receipt = apply_existing(transaction, Path(__file__).resolve().parent / "out" / "runtime-config-backups")
            report["existing_files"] = receipt
            report["deployment_files_changed"] = bool(receipt["changed_files"])
            # Matching local files do not prove that the remote process has
            # loaded them, including a second export before the first reload.
            report["runtime_reload_unverified"] = True
            report["server_reload_required"] = True
        else:
            report["existing_files"] = None
            report["deployment_files_changed"] = False
            report["runtime_reload_unverified"] = True
            report["server_reload_required"] = True
            report["reason"] = "global_options_require_matching_existing_host_configuration_and_reload"
    else:
        report["deployment_files_changed"] = False
        report["runtime_reload_unverified"] = False
        report["server_reload_required"] = False
    private = Path(admin_io.private_directory(output_directory))
    pending_path = Path(__file__).resolve().parent / "out" / "runtime-config-backups" / "runtime-reload-pending.json"
    existing_receipt = report.get("existing_files")
    if isinstance(existing_receipt, dict) and existing_receipt.get("changed_files"):
        admin_io.durable_json(str(Path(admin_io.private_directory(pending_path.parent)) / pending_path.name),
            {"format": 1, "pending": True, "source_sha256": report["source_sha256"],
             "deployment_directory": report["existing_files"]["directory"]})
    elif pending_path.is_file():
        try:
            pending = json.loads(pending_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise RuntimeConfigError("runtime reload state is invalid") from None
        if not isinstance(pending, dict) or pending.get("format") != 1 or type(pending.get("pending")) is not bool:
            raise RuntimeConfigError("runtime reload state is invalid")
        if pending["pending"]:
            report["runtime_reload_unverified"] = True
            report["server_reload_required"] = True
    path = private / "native-runtime-requirements.json"
    admin_io.durable_json(str(path), report)
    return dict(report, report_path=str(path))
