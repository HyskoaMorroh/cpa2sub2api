"""Bind stable source roles to the selected native enum producers.

The packaged source is a semantic hint, never current generation authority.
Platform/type values sent to the target come from its independently verified
snapshot and the actual typed account field comparisons in that snapshot.
"""
from __future__ import annotations

import ast
import copy
import json
from pathlib import Path
import re
from collections import OrderedDict

import dynamic_source_contract as d
from source_compatibility import compact, _end, _lines
import native_option_roles as syntax

IR_PLATFORMS = frozenset(("anthropic", "gemini", "openai", "grok"))
IR_TYPES = frozenset(("apikey",))
_MEMO = OrderedDict()


class NativeEnumError(d.ContractError):
    pass


def _hash(value):
    return d._digest(d._canonical(value))


def _namespace(texts, path):
    directory = str(Path(path).parent).replace("\\", "/")
    modules = []
    for name, text in texts.items():
        if name.rsplit("/", 1)[-1] != "go.mod":
            continue
        root = str(Path(name).parent).replace("\\", "/")
        module = re.search(r"^module\s+(\S+)\s*$", text, re.M)
        prefix = "" if root == "." else root + "/"
        if module and (directory == root or directory.startswith(prefix)):
            modules.append((len(prefix), module[1] + "/" + directory[len(prefix):]))
    if modules:
        return max(modules)[1].rstrip("/")
    return directory


def _imports(declarations):
    result = {}
    for declaration in declarations.values():
        if declaration["kind"] != "import":
            continue
        tokens = declaration["source_tokens"]
        for index, token in enumerate(tokens):
            try:
                value = ast.literal_eval(token)
            except (ValueError, SyntaxError):
                continue
            if not isinstance(value, str):
                continue
            previous = tokens[index - 1] if index else ""
            alias = previous if re.fullmatch(r"\w+", previous) and previous != "import" else value.rsplit("/", 1)[-1]
            if alias in result and result[alias] != value:
                raise NativeEnumError("native_enum_import_namespace_ambiguous")
            result[alias] = value
    return result


def _members(row):
    return {part[0]: "".join(part[1:next((i for i, token in enumerate(part) if token.startswith("`")), len(part))])
            for part in _lines(row["body"]) if len(part) >= 2 and re.fullmatch(r"\w+", part[0])}


def _local_names(row):
    names = {name for name, _ in syntax._parameters(row)}
    for assignment in syntax._assignment_rows(row["body"]):
        names.update(token for token in assignment["lhs"] if re.fullmatch(r"\w+", token))
    tokens = row["body"]
    names.update(tokens[i + 1] for i, token in enumerate(tokens[:-1]) if token in ("var", "const"))
    return names


def _atoms(row, fields):
    tokens = compact(row["body"])
    receiver = row.get("receiver_name")
    result = []
    local = _local_names(row)
    for start in range(len(tokens) - 4):
        if tokens[start:start + 2] != (receiver, ".") or tokens[start + 2] not in fields or tokens[start + 3] not in ("==", "!="):
            continue
        at = start + 4
        stop = at + 3 if at + 2 < len(tokens) and tokens[at + 1] == "." else at + 1
        expression = tokens[at:stop]
        if (stop < len(tokens) and tokens[stop] in ("(", "[")) or not expression:
            continue
        if not expression[0].startswith(('"', "`")) and expression[0] in local:
            continue
        result.append({"start": start, "at": at, "stop": stop, "role": fields[tokens[start + 2]], "expression": expression})
    return tokens, result


def _const_dependencies(texts, inventory, names):
    # Parse only files that can declare a referenced constant, not the complete
    # repository again. Go-package/import resolution remains delegated to DCS.
    names = set(names)
    for _ in range(16):
        pattern = re.compile(r"(?:^|[\n;(])\s*(?:const\s+)?(?:" + "|".join(re.escape(name) for name in sorted(names)) + r")(?:\s+\w+)?\s*=") if names else None
        selected = {path: text for path, text in texts.items() if path.endswith(".go") and not path.endswith("_test.go")
                    and path not in inventory and pattern and pattern.search(text)}
        if selected:
            parsed, errors = d._request_source_inventory(selected)
            if errors:
                raise NativeEnumError("native_enum_constant_declarations_unverified")
            inventory.update(parsed)
        before = set(names)
        for declarations in inventory.values():
            for row in declarations.values():
                if row["kind"] != "const":
                    continue
                raw = compact(row["source_tokens"])[1:]
                body = raw[1:_end(raw, 0)] if raw[:1] == ("(",) else raw
                for line in _lines(body):
                    if "=" not in line or line[0] not in names:
                        continue
                    expression = line[line.index("=") + 1:]
                    if len(expression) == 1 and re.fullmatch(r"\w+", expression[0]):
                        names.add(expression[0])
                    elif len(expression) == 3 and expression[1] == ".":
                        names.add(expression[2])
        if not selected and names == before:
            return
    raise NativeEnumError("native_enum_constant_dependency_depth_exceeded")


def _facts(texts, derived):
    roles = derived.get("create_account_fields", {})
    if any(not isinstance(roles.get(role, {}).get("source_field"), str) or roles[role].get("type") != expected
           for role, expected in (("platform", "string"), ("type", "string"), ("credentials", "map[string]any"))):
        raise NativeEnumError("native_enum_account_field_roles_unverified")
    fields = {roles[role]["source_field"]: role for role in ("platform", "type")}
    credential = roles["credentials"]["source_field"]
    declared = derived.get("account_credential_roles", {})
    paths = declared.get("source_files")
    if declared.get("verified") is not True or not isinstance(paths, list) or not paths:
        raise NativeEnumError("native_enum_account_consumers_unverified")
    selected = {path: texts[path] for path in paths if path.endswith(".go") and not path.endswith("_test.go") and path in texts}
    inventory, errors = d._request_source_inventory(selected)
    if errors or not inventory:
        raise NativeEnumError("native_enum_account_declarations_unverified")
    structures, functions = {}, []
    for path, declarations in inventory.items():
        for row in declarations.values():
            if row["kind"] == "type":
                members = _members(row)
                if all(members.get(field) == "string" for field in fields) and members.get(credential) == "map[string]any":
                    entity = (_namespace(texts, path), row["name"])
                    if entity in structures:
                        raise NativeEnumError("native_enum_account_entity_ambiguous")
                    structures[entity] = (path, row)
            elif row["kind"] == "func" and row.get("receiver"):
                functions.append(dict(row, path=path))
    candidates, names = [], set()
    for row in functions:
        entity = (_namespace(texts, row["path"]), row["receiver"].lstrip("*"))
        if entity not in structures:
            continue
        tokens, atoms = _atoms(row, fields)
        if not atoms:
            continue
        for atom in atoms:
            expression = atom["expression"]
            if not expression[0].startswith(('"', "`")):
                names.add(expression[-1])
        candidates.append((row, entity, tokens, atoms))
    _const_dependencies(texts, inventory, names)
    environments = {}
    facts = []
    for row, entity, tokens, atoms in candidates:
        directory = str(Path(row["path"]).parent).replace("\\", "/")
        if directory not in environments:
            environments[directory] = d._source_predicate_environment(texts, inventory, directory)[1]
        constants = environments[directory]
        imports = _imports(inventory[row["path"]])
        skeleton = list(tokens)
        for atom in reversed(atoms):
            skeleton[atom["at"]:atom["stop"]] = ["__native_enum__"]
            skeleton[atom["start"]:atom["start"] + 3] = ["__account__", ".", "__" + atom["role"] + "__"]
        skeleton = ["__account__" if token == row["receiver_name"] else token for token in skeleton]
        shape = _hash({"parameters": [typ for _, typ in syntax._parameters(row)], "body": skeleton})
        for slot, atom in enumerate(atoms):
            expression = atom["expression"]
            reference = "".join(expression)
            try:
                if expression[0].startswith(('"', "`")):
                    value = d._request_literal(expression[0])
                    constant = (entity[0], None)
                    used = set()
                else:
                    value = constants[reference]
                    constant = (imports.get(expression[0]), expression[2]) if len(expression) == 3 else (entity[0], expression[0])
                    used = set(constants._sources[reference])
            except (KeyError, TypeError):
                continue
            if not isinstance(value, str) or not value or constant[0] is None:
                continue
            used.add(row["path"])
            used.add(structures[entity][0])
            facts.append({"role": atom["role"], "value": value, "constant": constant, "entity": entity,
                          "predicate": row["name"], "shape": shape, "slot": slot, "source_files": sorted(used)})
    return facts


def derive_enum_roles(baseline_texts, baseline_derived, target_texts, target_derived):
    baseline, target = _facts(baseline_texts, baseline_derived), _facts(target_texts, target_derived)
    maps = {"platform": {}, "type": {}}
    witnesses = []
    for role, hints in (("platform", IR_PLATFORMS), ("type", IR_TYPES)):
        for canonical in sorted(hints):
            origins = [row for row in baseline if row["role"] == role and row["value"] == canonical]
            matches = []
            for old in origins:
                for new in target:
                    if new["role"] != role or new["entity"] != old["entity"]:
                        continue
                    nominal = old["constant"][1] is not None and new["constant"] == old["constant"]
                    predicate = (new["predicate"] == old["predicate"] and new["shape"] == old["shape"] and new["slot"] == old["slot"]
                                 and new["constant"][0] == old["constant"][0])
                    if nominal or predicate:
                        matches.append(new)
            values = {row["value"] for row in matches}
            if not origins or len(values) != 1:
                raise NativeEnumError("native_enum_semantic_role_ambiguous_or_unavailable")
            maps[role][canonical] = values.pop()
            witnesses.extend(matches)
    if any(len(set(mapping.values())) != len(mapping) for mapping in maps.values()):
        raise NativeEnumError("native_enum_semantic_roles_collide")
    types = re.search(r"(?:^|,)oneof=([^,]+)", target_derived["create_account_fields"]["type"].get("binding", ""))
    platforms = set().union(*(set(value.get("allowed_values", [])) for value in
                            target_derived.get("group_write_schema", {}).get("custom_bindings", {}).values()))
    if not types or set(maps["platform"].values()) - platforms or set(maps["type"].values()) - set(types[1].split()):
        raise NativeEnumError("native_enum_wire_validation_binding_unavailable")
    for role, canonical in (("anthropic_auth", "anthropic"), ("openai_auth", "openai")):
        auth = target_derived.get(role) or {}
        if auth.get("platform") != maps["platform"][canonical] or auth.get("account_type") != maps["type"]["apikey"]:
            raise NativeEnumError("native_enum_auth_consumer_disagrees")
    return {"format": 1, "by_platform": maps["platform"], "by_type": maps["type"],
            "source_files": sorted({path for row in witnesses for path in row["source_files"]}),
            "witnesses": witnesses, "documentation_only": False}


def _snapshot(cache, core):
    loaded = d.load_snapshot(str(cache), "sub2api", core["commit"], include_texts=True)
    if not isinstance(loaded, tuple) or len(loaded) != 2:
        raise NativeEnumError("native_enum_exact_source_snapshot_unavailable")
    snapshot, texts = loaded
    if any(snapshot.get(key) != core.get(key) for key in ("repo", "commit", "contract_id", "derived")):
        raise NativeEnumError("native_enum_target_source_identity_changed")
    return snapshot, texts


def _semantic_source_matches(snapshot, texts, seed):
    # load_snapshot has rehashed every immutable source byte/Git object and
    # checked its manifest against the current parser. The packaged hint was
    # parsed by an earlier compiler; unrelated option/schema expansions must
    # not turn those identical source objects into a missing semantic source.
    if (snapshot.get("go_inventory", {}).get("complete") is not True
            or any(snapshot.get(key) != seed.get(key) for key in ("repo", "commit", "files", "git_blobs"))):
        return False
    try:
        before = _facts(texts, seed["derived"])
        after = _facts(texts, snapshot["derived"])
    except (d.ContractError, KeyError, TypeError):
        return False
    required = ({("platform", value) for value in IR_PLATFORMS}
                | {("type", value) for value in IR_TYPES})
    return (required.issubset({(fact["role"], fact["value"]) for fact in after})
            and sorted(before, key=d._canonical) == sorted(after, key=d._canonical))


def _semantic_snapshot(cache, seed, *, online):
    home = Path(__file__).parent / ".upstream_cache"
    semantic = cache / "native-enum-semantic-sources"
    candidates = list(dict.fromkeys((cache, home, semantic)))
    for root in candidates:
        loaded = d.load_snapshot(str(root), "sub2api", seed["commit"], include_texts=True)
        if not isinstance(loaded, tuple) or len(loaded) != 2:
            continue
        snapshot, texts = loaded
        # The immutable source identity matters for a semantic hint; a HEAD
        # versus exact-ref spelling must not masquerade as current authority.
        if _semantic_source_matches(snapshot, texts, seed):
            return snapshot, texts
    # A newer generation for the same historical commit may now own CURRENT.json.
    # The packaged manifest still binds the exact generation used to establish enum roles.
    pinned = d._verified_source_texts(seed)
    if pinned is not None:
        parsed = dict(seed, derived=d._parse_verified_snapshot(seed, pinned))
        if _semantic_source_matches(parsed, pinned, seed):
            return parsed, pinned
    if not online:
        raise NativeEnumError("native_enum_semantic_source_requires_online_preparation")
    if d._SOURCE_VALIDATION_SCOPE.get() is not None:
        raise NativeEnumError("native_enum_semantic_fetch_forbidden_in_pure_source_scope")
    source = {"repo": seed["repo"], "ref": seed["commit"], "files": sorted(seed["files"]),
              "metadata_files": seed.get("metadata_files", []), "documents": seed.get("document_urls", {})}
    d.fetch_snapshot(str(semantic), "sub2api", source)
    loaded = d.load_snapshot(str(semantic), "sub2api", seed["commit"], include_texts=True)
    if (not isinstance(loaded, tuple) or len(loaded) != 2
            or not _semantic_source_matches(loaded[0], loaded[1], seed)):
        raise NativeEnumError("native_enum_downloaded_semantic_source_mismatch")
    return loaded


def reviewed_contract(settings):
    settings = settings or {}
    report = settings.get("dynamic_contract")
    documentation = report is None
    seed = d.load_reviewed_bundle()["contracts"]["sub2api"]
    binding = settings.get("_replacement_target_binding")
    baseline_cache = Path((report or {}).get("cache_root") or settings.get("dynamic_contract_cache_dir") or Path(__file__).parent / ".upstream_cache")
    if not baseline_cache.is_absolute():
        baseline_cache = Path(__file__).parent / baseline_cache
    if documentation:
        if binding is not None:
            raise NativeEnumError("native_enum_binding_requires_reviewed_report")
        core = seed
    else:
        d.assert_reviewed(report)
        if binding is not None:
            d.verify_target_revision(binding.get("observed_identity"), report, binding=binding)
            core = binding["target_contract"]
        else:
            core = report["contracts"]["sub2api"]
    cache = Path(binding["cache_root"]) if binding is not None else baseline_cache
    key = _hash({"core": core["contract_id"], "hint": seed["contract_id"]})
    if key in _MEMO:
        _MEMO.move_to_end(key)
        result = copy.deepcopy(_MEMO[key])
        result["documentation_only"] = documentation
        return result
    disk_cache = cache / "native-enum-roles" / (key + ".json")
    try:
        cached = json.loads(disk_cache.read_text(encoding="utf-8"))
        if (isinstance(cached, dict) and cached.get("source_binding", {}).get("contract_id") == core["contract_id"]
                and cached.get("semantic_hint_binding", {}).get("contract_id") == seed["contract_id"]):
            _MEMO[key] = copy.deepcopy(cached)
            result = copy.deepcopy(cached)
            result["documentation_only"] = documentation
            return result
    except (OSError, ValueError, TypeError):
        pass
    baseline, baseline_texts = _semantic_snapshot(baseline_cache, seed,
        online=not documentation and settings.get("dynamic_contract_offline") is not True
        and report.get("offline") is not True)
    target, target_texts = (baseline, baseline_texts) if documentation else _snapshot(cache, core)
    result = derive_enum_roles(baseline_texts, baseline["derived"], target_texts, target["derived"])
    result.update(source_binding={"repo": core["repo"], "commit": core["commit"], "contract_id": core["contract_id"]},
                  semantic_hint_binding={"repo": seed["repo"], "commit": seed["commit"], "contract_id": seed["contract_id"],
                                         "verified_source_contract_id": baseline["contract_id"]})
    _MEMO[key] = copy.deepcopy(result)
    while len(_MEMO) > 4:
        _MEMO.popitem(last=False)
    try:
        disk_cache.parent.mkdir(parents=True, exist_ok=True)
        temporary = disk_cache.with_name(disk_cache.name + ".tmp")
        temporary.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
        temporary.replace(disk_cache)
    except (OSError, ValueError, TypeError):
        pass
    result["documentation_only"] = documentation
    return result


def wire_identity(settings, platform, account_type=None, *, canonical=True):
    role = reviewed_contract(settings)
    if canonical:
        if platform not in role["by_platform"] or account_type is not None and account_type not in role["by_type"]:
            raise NativeEnumError("native_enum_unknown_source_role")
        return role["by_platform"][platform], role["by_type"].get(account_type) if account_type is not None else None
    return platform, account_type


def wire_record(settings, record, *, source=True):
    platform, account_type = wire_identity(settings, record.get("platform"), record.get("type"), canonical=source)
    return dict(record, platform=platform, type=account_type)
