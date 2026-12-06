"""Prove exact source-visible model names and their credential wire bindings.

The audit works on parsed source records and generated/read-back records. Its
public result contains only counts and hashes, never model names or secrets.
Declared relations and actual consumer bindings are audited separately. Only
OpenAI-compatible aliases are pools; ordinary CPA Claude aliases are scalar.
"""
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path


class ModelFidelityError(ValueError):
    pass




def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
        separators=(",", ":"), allow_nan=False).encode("utf8")).hexdigest()


def _token_group(tokens, start):
    pairs = {"(": ")", "[": "]", "{": "}"}
    opening = tokens[start]
    closing = pairs[opening]
    depth = 1
    for index in range(start + 1, len(tokens)):
        if tokens[index] == opening:
            depth += 1
        elif tokens[index] == closing:
            depth -= 1
            if depth == 0:
                return list(tokens[start + 1:index]), index + 1
    raise ModelFidelityError("source alias syntax is incomplete")


def _model_getter_roles(declarations):
    """Locate getter roles through YAML tags, independent of method names."""
    fields = {}
    for declaration in declarations.values():
        if declaration["kind"] != "type" or not declaration["header"] or declaration["header"][-1] != "struct":
            continue
        body = [token for token in declaration["body"] if token != "\n"]
        tagged = {}
        for index, token in enumerate(body):
            role = re.search(r'(?:yaml|json):"(name|alias)(?:,[^"]*)?"', token) if token.startswith("`") else None
            if role and index >= 2 and body[index - 1] == "string":
                tagged[body[index - 2]] = role.group(1)
        if {"name", "alias"} <= set(tagged.values()):
            fields[declaration["name"]] = tagged
    candidates = defaultdict(set)
    for declaration in declarations.values():
        tagged = fields.get(declaration.get("receiver"))
        body = [token for token in declaration["body"] if token != "\n"]
        if (tagged and declaration["header"][-1:] == ("string",) and len(body) == 4
                and body[:3] == ["return", declaration["receiver_name"], "."] and body[3] in tagged):
            candidates[declaration["name"]].add(tagged[body[3]])
    return {method: next(iter(roles)) for method, roles in candidates.items() if len(roles) == 1}


def _scalar_compiler(declaration, getter_roles):
    """Recognize data flow and statement ordering, not a source-body string."""
    tokens = [token for token in declaration["body"] if token != "\n"]
    try:
        output = tokens[1]
        if tokens[:7] != ["if", output, "==", "nil", "{", "return", "}"]:
            return False
        helper = tokens[7]
        if tokens[8:11] != [":=", "func", "("]:
            return False
        params, position = _token_group(tokens, 10)
        if len(params) == 4 and params[1] == "," and params[3] == "string":
            key, value = params[0], params[2]
        elif len(params) == 5 and params[1:3] == ["string", ","] and params[4] == "string":
            key, value = params[0], params[3]
        else:
            return False
        closure, position = _token_group(tokens, position)
        string_package = closure[2]
        normalization = [key, "=", string_package, ".", "ToLower", "(", string_package, ".", "TrimSpace", "(", key, ")", ")"]
        if closure[:len(normalization)] != normalization:
            return False
        rest = closure[len(normalization):]
        empty_guard = ["if", key, "==", '""', "{", "return", "}"]
        if rest[:len(empty_guard)] != empty_guard:
            return False
        rest = rest[len(empty_guard):]
        exists = rest[3]
        guarded_assignment = ["if", "_", ",", exists, ":=", output, "[", key, "]", ";", "!", exists,
                              "{", output, "[", key, "]", "=", value, "}"]
        if rest != guarded_assignment:
            return False
        loop = tokens[position:]
        index, models = loop[1], loop[4]
        if loop[:6] != ["for", index, ":=", "range", models, "{"]:
            return False
        body, ending = _token_group(loop, 5)
        if ending != len(loop):
            return False
        variables = {}
        for _ in range(2):
            variable, method = body[0], body[11]
            expected = [variable, ":=", string_package, ".", "TrimSpace", "(", models, "[", index, "]", ".", method, "(", ")", ")"]
            role = getter_roles.get(method)
            if body[:15] != expected or role not in ("name", "alias") or role in variables:
                return False
            variables[role] = variable
            body = body[15:]
        alias, name = variables["alias"], variables["name"]
        guard = ["if", alias, "==", '""', "||", name, "==", '""', "{", "continue", "}"]
        alternate = ["if", name, "==", '""', "||", alias, "==", '""', "{", "continue", "}"]
        if body[:11] not in (guard, alternate):
            return False
        body = body[11:]
        def consume(arguments):
            nonlocal body
            call = [helper, "("] + arguments + [")"]
            if body[:len(call)] != call:
                return False
            body = body[len(call):]
            return True
        if not consume([alias, ",", name]):
            return False
        suffix_package = body[2]
        suffix_method, suffix_selector = body[4], body[9]
        if not consume([suffix_package, ".", suffix_method, "(", alias, ")", ".", suffix_selector, ",", name]):
            return False
        if not consume([name, ",", name]):
            return False
        if not consume([suffix_package, ".", suffix_method, "(", name, ")", ".", suffix_selector, ",", name]):
            return False
        header = list(declaration["header"])
        return (not body and [output, "map", "[", "string", "]", "string"] == header[header.index(output):header.index(output) + 6]
                and [models, "[", "]"] == header[header.index(models):header.index(models) + 3])
    except (IndexError, KeyError, ValueError, ModelFidelityError):
        return False


def _claude_compiler_used(declarations, compiler):
    for declaration in declarations.values():
        body = [token for token in declaration["body"] if token != "\n"]
        for index in range(len(body) - 2):
            if body[index:index + 3] != ["case", '"claude"', ":"]:
                continue
            end = next((n for n in range(index + 3, len(body)) if body[n] in ("case", "default")), len(body))
            if any(body[n:n + 2] == [compiler, "("] for n in range(index + 3, end - 1)):
                return True
    return False


def _case_segment(body, value):
    for index in range(len(body) - 2):
        if body[index:index + 3] == ["case", json.dumps(value), ":"]:
            end = next((n for n in range(index + 3, len(body)) if body[n] in ("case", "default")), len(body))
            return body[index + 3:end]
    return []


def _compat_predicate(declaration):
    body = [token for token in declaration["body"] if token != "\n"]
    if declaration["header"][-1:] != ("bool",):
        return False
    def condition(expr):
        if len(expr) != 15:
            return None
        package, auth = expr[0], expr[8]
        expected = [package, ".", "EqualFold", "(", package, ".", "TrimSpace", "(", auth, ".", "Provider", ")", ",", '"openai-compatibility"', ")"]
        return (package, auth) if expr == expected else None
    if body[:1] == ["return"]:
        return condition(body[1:]) is not None
    # Initial negative eligibility guards can only reduce this provider set.
    while body[:1] == ["if"]:
        opening = body.index("{")
        block, end = _token_group(body, opening)
        resolved = condition(body[1:opening])
        if resolved is not None:
            if block != ["return", "true"]:
                return False
            package, auth = resolved
            rest = body[end:]
            return rest == ["if", auth, ".", "Attributes", "==", "nil", "{", "return", "false", "}",
                            "return", package, ".", "TrimSpace", "(", auth, ".", "Attributes", "[", '"compat_name"', "]", ")", "!=", '""']
        if block != ["return", "false"]:
            return False
        body = body[end:]
    return False


def _guarded_scalar_lookup(declaration):
    if declaration["header"][-1:] != ("string",):
        return False
    body = [token for token in declaration["body"] if token != "\n"]
    for index in range(len(body) - 17):
        if body[index] != "if" or body[index + 2] != ":=":
            continue
        value, package, mapping, key = body[index + 1], body[index + 3], body[index + 7], body[index + 9]
        condition = ["if", value, ":=", package, ".", "TrimSpace", "(", mapping, "[", key, "]", ")", ";", value, "!=", '""', "{"]
        if body[index:index + 17] != condition:
            continue
        result, _ = _token_group(body, index + 16)
        if result == ["return", value] or (result[:1] == ["return"] and result[-3:] == [",", value, ")"]):
            return True
    return False


def _runtime_alias_consumers(declarations):
    """Trace the scalar lookup and the separately gated compatible pool."""
    functions = {value["name"]: value for value in declarations.values() if value["kind"] == "func"}
    lookups = {name for name, value in functions.items() if _guarded_scalar_lookup(value)}
    predicates = {name for name, value in functions.items() if _compat_predicate(value)}
    scalar, pools = set(), set()
    for name, declaration in functions.items():
        body = [token for token in declaration["body"] if token != "\n"]
        header = declaration["header"]
        if header[-1:] == ("string",) and _case_segment(body, "claude"):
            segment = _case_segment(body, "claude")
            typed_branch = any(segment[index:index + 1] == ["="] and index + 2 < len(segment)
                and segment[index + 1] in functions and functions[segment[index + 1]]["header"][-1:] == ("string",)
                and segment[index + 2] == "(" for index in range(len(segment)))
            for index in range(len(body) - 4):
                if body[index:index + 1] == ["if"] and body[index + 2:index + 3] == [":="] and body[index + 3] in lookups:
                    value = body[index + 1]
                    opening = body.index("{", index)
                    block, _ = _token_group(body, opening)
                    if typed_branch and block == ["return", value]:
                        scalar.add(name)
        if tuple(header[-3:]) == ("[", "]", "string") and body[:2] == ["if", "!"] and body[2] in predicates:
            opening = body.index("{")
            block, _ = _token_group(body, opening)
            if block == ["return", "nil"]:
                pools.add(name)
    dispatch = set()
    for name, declaration in functions.items():
        body = [token for token in declaration["body"] if token != "\n"]
        for index in range(len(body) - 4):
            if body[index:index + 1] != ["if"] or body[index + 2:index + 3] != [":="] or body[index + 3] not in pools:
                continue
            pool = body[index + 1]
            opening = body.index("{", index)
            _, end = _token_group(body, opening)
            if body[end:end + 2] != ["else", "{"]:
                continue
            branch, _ = _token_group(body, end + 1)
            for cursor in range(len(branch) - 4):
                called = branch[cursor + 2]
                if branch[cursor + 3:cursor + 4] == ["."] and cursor + 4 < len(branch):
                    called = branch[cursor + 4]
                if branch[cursor + 1:cursor + 2] == [":="] and called in scalar:
                    resolved = branch[cursor]
                    if any(branch[n:n + 5] == ["[", "]", "string", "{", resolved] for n in range(len(branch) - 4)):
                        dispatch.add(name)
    if not scalar or not pools or not dispatch:
        raise ModelFidelityError("source scalar dispatch or compatible pool provider guard is unverified")
    return {"scalar_lookup": sorted(lookups), "scalar_resolver": sorted(scalar),
            "compatible_pool": sorted(pools), "dispatch": sorted(dispatch)}


def derive_source_alias_contract(text, identity, model_sources=None):
    """Prove the ordinary Claude scalar consumer from verified source bytes.

    Home is runtime-only and may dispatch an explicit upstream model. This
    proof deliberately makes no assertion about an external Home dispatcher.
    """
    if not isinstance(text, str) or not isinstance(identity, dict):
        raise ModelFidelityError("source alias consumer is unavailable")
    raw = text.encode("utf8")
    blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    source_paths = [path for path, digest in (identity.get("files") or {}).items()
                    if digest == hashlib.sha256(raw).hexdigest()
                    and (identity.get("git_blobs") or {}).get(path) == blob]
    if (identity.get("repo") != "router-for-me/CLIProxyAPI" or identity.get("source_objects_verified") is not True
            or not re.fullmatch(r"[0-9a-f]{40}", str(identity.get("commit", "")))
            or not re.fullmatch(r"[0-9a-f]{64}", str(identity.get("contract_id", "")))
            or len(source_paths) != 1):
        raise ModelFidelityError("source alias consumer bytes are unverified")
    from source_compatibility import go_declarations, SourceShapeError
    try:
        primary = go_declarations(text)
        declarations = dict(primary)
        source_hashes = {}
        for path, content in (model_sources or {}).items():
            encoded = content.encode("utf8")
            if ((identity.get("files") or {}).get(path) != hashlib.sha256(encoded).hexdigest()
                    or (identity.get("git_blobs") or {}).get(path) != hashlib.sha1(b"blob " + str(len(encoded)).encode() + b"\0" + encoded).hexdigest()):
                raise ModelFidelityError("source model getter bytes are unverified")
            source_hashes[path] = hashlib.sha256(encoded).hexdigest()
            declarations.update({path + ":" + key: value for key, value in go_declarations(content).items()})
        roles = _model_getter_roles(declarations)
        matches = [declaration["name"] for declaration in primary.values() if declaration["kind"] == "func"
                   and _scalar_compiler(declaration, roles) and _claude_compiler_used(primary, declaration["name"])]
        consumers = _runtime_alias_consumers(primary)
    except SourceShapeError:
        raise ModelFidelityError("source alias declarations are unknown") from None
    if len(matches) != 1:
        raise ModelFidelityError("source Claude duplicate alias semantics are unverified")
    binding = {key: identity[key] for key in ("repo", "commit", "contract_id")}
    binding.update(source_objects_verified=True, source_file=source_paths[0],
                   source_sha256=hashlib.sha256(raw).hexdigest(), git_blob=blob, model_getter_sources=source_hashes)
    proof = {"format": "source-model-alias-contract/1", "verified": True,
             "claude_duplicate_alias": "first-explicit-alias", "scope": "ordinary-cpa",
             "source_binding": binding, "consumer_symbols": dict(compiler=matches[0], **consumers)}
    proof["proof_sha256"] = _digest(proof)
    return proof


def reviewed_source_alias_contract(report=None):
    """Read an existing verified CPA snapshot; never fetch a provider or source."""
    import dynamic_source_contract
    bundled = report is None
    report = report if report is not None else dynamic_source_contract.load_reviewed_bundle()
    contract = (report.get("contracts") or {}).get("cpa") if isinstance(report, dict) else None
    if not isinstance(contract, dict) or contract.get("source_objects_verified") is not True:
        raise ModelFidelityError("verified source alias contract is missing")
    # Snapshot paths include commit/generation directories and source paths.
    # Normalize the root before those suffixes exceed Windows' legacy limit.
    from native_runtime import _filesystem_path
    cache_root = str(_filesystem_path(report.get("cache_root") or Path(__file__).parent / ".upstream_cache"))
    root = _filesystem_path(contract["root"]) if contract.get("root") else None
    # Only the shipped seed may name a generation created on another machine.
    if root is not None and (not bundled or root.exists()):
        # Use the exact generation named by the reviewed contract.  The
        # commit-level CURRENT pointer may have advanced to a newer generation
        # after a cache refresh even though the report remains valid.
        try:
            manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
            texts = dynamic_source_contract._read_bound_source_files(
                root, manifest["files"], manifest.get("git_blobs") or {})
        except FileNotFoundError as error:
            raise ModelFidelityError("source alias snapshot files are missing") from error
        snapshot = dict(manifest, root=str(root))
    else:
        loaded = dynamic_source_contract.load_snapshot(cache_root, "cpa", contract["commit"], include_texts=True)
        snapshot, texts = loaded if isinstance(loaded, tuple) and len(loaded) == 2 else (None, {})
    if not isinstance(snapshot, dict):
        raise ModelFidelityError("verified source alias snapshot unavailable in local cache")
    if any(snapshot.get(key) != contract.get(key)
           for key in ("repo", "commit", "contract_id", "files", "git_blobs", "source_objects_verified")):
        raise ModelFidelityError("source alias snapshot identity changed")
    getter_sources = {}
    for relative in snapshot["files"]:
        if relative.endswith(".go"):
            content = texts[relative]
            if re.search(r'(?:yaml|json):"alias(?:,[^"]*)?"', content):
                getter_sources[relative] = content
    from source_compatibility import go_declarations, SourceShapeError
    declarations = {path + ":" + key: value for path, content in getter_sources.items()
                    for key, value in go_declarations(content).items()}
    roles = _model_getter_roles(declarations)
    candidates = []
    for path, content in texts.items():
        if not path.endswith(".go") or not re.search(r"map\s*\[\s*string\s*\]\s*string", content):
            continue
        try:
            primary = go_declarations(content)
        except SourceShapeError:
            continue
        if any(item["kind"] == "func" and _scalar_compiler(item, roles)
               and _claude_compiler_used(primary, item["name"]) for item in primary.values()):
            candidates.append(path)
    if len(candidates) != 1:
        raise ModelFidelityError("source alias compiler role is missing or ambiguous")
    path = candidates[0]
    return derive_source_alias_contract(texts[path], snapshot, {key: value for key, value in getter_sources.items() if key != path})


def _alias_policy(record, settings):
    section = record.get("source_section") or record.get("section")
    if section == "openai-compatibility":
        return "pool"
    if section != "claude-api-key":
        raise ModelFidelityError("duplicate aliases for this source provider are unverified")
    proof = settings.get("source_model_alias_contract")
    if proof is None:
        proof = reviewed_source_alias_contract(settings.get("dynamic_contract"))
    if (not isinstance(proof, dict) or proof.get("verified") is not True
            or proof.get("format") != "source-model-alias-contract/1" or proof.get("scope") != "ordinary-cpa"
            or proof.get("claude_duplicate_alias") != "first-explicit-alias"
            or proof.get("proof_sha256") != _digest({k: v for k, v in proof.items() if k != "proof_sha256"})):
        raise ModelFidelityError("Claude duplicate alias proof is invalid")
    current = (settings.get("dynamic_contract") or {}).get("contracts", {}).get("cpa")
    if current and any(proof["source_binding"].get(key) != current.get(key) for key in ("repo", "commit", "contract_id")):
        raise ModelFidelityError("Claude alias proof does not match the active source contract")
    return "first-explicit-alias"


def source_identity(record):
    values = [record.get("source_section") or record.get("section"), record.get("platform"),
              record.get("type"), record.get("base_url"), record.get("api_key")]
    return hashlib.sha256(json.dumps(values, ensure_ascii=True, sort_keys=True,
        separators=(",", ":")).encode("utf8")).hexdigest()


def _excluded(model, patterns):
    return any(re.fullmatch(".*".join(re.escape(part) for part in pattern.strip().casefold().split("*")),
                            model.casefold(), flags=re.DOTALL) is not None
               for pattern in patterns if pattern.strip())


def _prefix(settings):
    force = settings.get("source_force_model_prefix", False)
    if type(force) is not bool:
        raise ModelFidelityError("source force-model-prefix must be a boolean")
    contract = settings.get("source_model_prefix_contract")
    if contract is None:
        contract = {"separator": "/", "retain_unprefixed_if_prefix_equals_model": True,
                    "deduplicate": "first"}
    if (not isinstance(contract, dict) or not isinstance(contract.get("separator"), str)
            or not contract["separator"] or type(contract.get("retain_unprefixed_if_prefix_equals_model")) is not bool
            or contract.get("deduplicate") != "first"):
        raise ModelFidelityError("source prefix presentation contract is unverified")
    preserve = contract.get("preserve_already_prefixed", False)
    if type(preserve) is not bool:
        raise ModelFidelityError("source prefix presentation contract is unverified")
    return force, contract["separator"], contract["retain_unprefixed_if_prefix_equals_model"], preserve


def target_alias_rows(models, excluded=(), keep_plain=False):
    """Project CPA registrations to public Sub2API IDs within this credential."""
    isolated, paired, bare = set(), {}, set()
    for row in models:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            continue
        name = row["name"].strip()
        alias = str(row.get("alias") or "").strip()
        if not alias or alias == name:
            bare.add(name)
        elif row.get("force-mapping") is True:
            if not keep_plain and alias.lower().endswith(("-agt", "-any")):
                if not _excluded(alias, excluded):
                    isolated.add(name)
            else:
                paired.setdefault(name, row)
    hidden = isolated - paired.keys()
    result = [row for row in models if not (isinstance(row, dict) and isinstance(row.get("name"), str)
              and row["name"].strip() in hidden and str(row.get("alias") or "").strip() in ("", row["name"].strip()))]
    # Append new plain names after all explicit declarations so they never own
    # a collision ahead of an explicitly configured public ID.
    for name, row in paired.items():
        if name not in bare and not _excluded(name, excluded):
            result.append(dict(row, alias="", **{"force-mapping": False}))
    return result


def base_relations(record, settings, declared=False):
    models, patterns = record.get("models_raw") or [], record.get("excluded") or []
    if not isinstance(models, list) or not isinstance(patterns, list) or any(not isinstance(p, str) for p in patterns):
        raise ModelFidelityError("source model/exclusion list is malformed")
    if not declared:
        models = target_alias_rows(models, patterns, settings.get("keep_forced_alias_plain") is True)
    if (not declared and (record.get("source_section") or record.get("section")) == "claude-api-key"
            and any("(" in str(model.get(field) or "") or ")" in str(model.get(field) or "")
                    for model in models if isinstance(model, dict) for field in ("name", "alias"))):
        raise ModelFidelityError("source suffix alias semantics are not verified")
    base = defaultdict(set)
    order = []
    for model in models:
        if (not isinstance(model, dict) or not isinstance(model.get("name"), str) or not model["name"].strip()
                or (model.get("alias") is not None and not isinstance(model["alias"], str))):
            raise ModelFidelityError("source model declaration is malformed")
        wire = model["name"].strip()
        alias = str(model.get("alias") or wire).strip()
        if _excluded(alias, patterns):
            continue
        if alias not in base:
            order.append(alias)
        base[alias].add(wire)
    grouped = defaultdict(set)
    for alias, wires in base.items():
        grouped[alias.lower()].update(wires)
    if not declared:
        # Direct-name entries can collide with a later explicit alias even
        # when raw alias keys themselves are distinct. Match the whole scalar
        # compiler, not merely the duplicate-alias special case.
        compiled = {}
        for model in models:
            alias, wire = str(model.get("alias") or "").strip(), model["name"].strip()
            if alias:
                compiled.setdefault(alias.lower(), wire)
                compiled.setdefault(wire.lower(), wire)
        scalar = {alias: {compiled.get(alias.lower(), alias)} for alias in order}
        if any(len(wires) > 1 for wires in grouped.values()) or scalar != base:
            if _alias_policy(record, settings) == "first-explicit-alias":
                base = scalar
    return order, base


def expected_relations(record, settings, declared=False):
    prefix = record.get("prefix") or ""
    if not isinstance(prefix, str):
        raise ModelFidelityError("source model prefix is malformed")
    prefix = prefix.strip()
    force, separator, retain, preserve = _prefix(settings)
    order, base = base_relations(record, settings, declared=declared)
    # Genuine compatible pools keep all wires; Claude's scalar bindings are
    # already resolved by the proved consumer above.
    # Prefix expansion resolves collisions between distinct base aliases by
    # first catalogue appearance; never collapse the pool within that alias.
    owners, result = {}, set()
    for alias in order:
        exposed = []
        already_prefixed = bool(prefix and preserve and alias.startswith(prefix + separator))
        if not prefix or not force or (retain and prefix == alias) or already_prefixed:
            exposed.append(alias)
        if prefix and not already_prefixed:
            exposed.append(prefix + separator + alias)
        for name in exposed:
            if name in owners and owners[name] != alias:
                continue
            owners[name] = alias
            result.update((name, wire) for wire in base[alias])
    return result


def audit_records(source_records, converted_records, settings):
    if (not isinstance(source_records, list) or not isinstance(converted_records, list)
            or any(not isinstance(row, dict) for row in source_records + converted_records)):
        raise ModelFidelityError("source and converted records must be object lists")
    expected, actual = defaultdict(set), defaultdict(set)
    declared_expected, declared_actual = defaultdict(set), defaultdict(set)
    raw_expected, raw_actual = defaultdict(set), defaultdict(set)
    pools = set()
    for row in source_records:
        identity = source_identity(row)
        relations = expected_relations(row, settings)
        expected[identity].update(relations)
        declared_expected[identity].update(expected_relations(row, settings, declared=True))
        raw_expected[identity].add(_digest(row.get("models_raw") or []))
        grouped = defaultdict(set)
        for alias, wire in relations:
            grouped[alias].add(wire)
        if any(len(wires) > 1 for wires in grouped.values()):
            pools.add(identity)
    for row in converted_records:
        identity = source_identity(row)
        mapping = row.get("_conversion_model_mapping")
        if not isinstance(mapping, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in mapping.items()):
            raise ModelFidelityError("converted model mapping is unavailable or malformed")
        actual[identity].update(mapping.items())
        declared_actual[identity].update(expected_relations(row, settings, declared=True))
        raw_actual[identity].add(_digest(row.get("models_raw") or []))
    missing = sum(len(relations - actual.get(identity, set())) for identity, relations in expected.items())
    extra = sum(len(relations - expected.get(identity, set())) for identity, relations in actual.items())
    missing_ids, extra_ids = set(expected) - set(actual), set(actual) - set(expected)
    expected_public = {alias for relations in expected.values() for alias, _ in relations}
    actual_public = {alias for relations in actual.values() for alias, _ in relations}
    normalized = lambda values: sorted((identity, sorted(relations)) for identity, relations in values.items())
    fingerprint = lambda values: hashlib.sha256(json.dumps(normalized(values), ensure_ascii=True,
        separators=(",", ":")).encode("utf8")).hexdigest()
    raw_mismatches = sum(raw_expected.get(identity, set()) != raw_actual.get(identity, set())
                         for identity in set(raw_expected) | set(raw_actual))
    return {"format": "source-model-fidelity/1", "ok": not (missing or extra or missing_ids or extra_ids or raw_mismatches),
            "source_credentials": len(expected), "converted_credentials": len(actual),
            "source_records": len(source_records), "converted_records": len(converted_records),
            "expected_relations": sum(map(len, expected.values())), "actual_relations": sum(map(len, actual.values())),
            "expected_presented_models": len(expected_public), "actual_presented_models": len(actual_public),
            "missing_relations": missing, "extra_relations": extra,
            "missing_presented_models": len(expected_public - actual_public),
            "extra_presented_models": len(actual_public - expected_public),
            "missing_credential_identities": len(missing_ids), "extra_credential_identities": len(extra_ids),
            "source_pool_conflict_records": len(pools),
            "expected_declared_relations": sum(map(len, declared_expected.values())),
            "actual_declared_relations": sum(map(len, declared_actual.values())),
            "raw_model_declaration_mismatches": raw_mismatches,
            "declared_expected_sha256": fingerprint(declared_expected),
            "declared_actual_sha256": fingerprint(declared_actual),
            "expected_sha256": fingerprint(expected), "actual_sha256": fingerprint(actual)}
