"""Source-bound native file data and an exact, protected calibration bundle.

This module performs no I/O. Native import is a staging step, never a complete
restoration of account state, groups, or capacity.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import json
import re
import uuid

STAGING_MARKER_KEY = "cpa2sub2api_native_staging"
NATIVE_PAYLOAD_FIELDS = frozenset(("type", "version", "exported_at", "proxies", "accounts", "skipped_shadows"))


class NativeExportError(ValueError):
    """A generic code only: never include account identity or credential values."""


def canonical_json_sha256(value):
    try:
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        raise NativeExportError("native_data_not_json") from None
    return hashlib.sha256(raw).hexdigest()


def native_contract_sha256(contract):
    value = {key: item for key, item in contract.items() if key != "native_contract_sha256"}
    return canonical_json_sha256(value)


def _clean_source(text):
    pattern = r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|`[^`]*`|\'(?:\\.|[^\'\\])*\''
    return re.sub(pattern, lambda m: "" if m[0].startswith(("//", "/*")) else m[0], text)


def _paired(text, start, opening, closing):
    depth, index = 1, start + 1
    while index < len(text):
        char = text[index]
        if char in ('"', "'", "`"):
            quote = char
            index += 1
            while index < len(text):
                if text[index] == "\\" and quote != "`":
                    index += 2
                    continue
                if text[index] == quote:
                    break
                index += 1
        elif char == opening:
            depth += 1
        elif char == closing:
            depth -= 1
            if not depth:
                return text[start + 1:index], index + 1
        index += 1
    raise NativeExportError("native_source_structure_unsupported")


def _compact(text):
    return re.sub(r"\s+", "", text)


def _unique(rows, reason):
    if len(rows) != 1:
        raise NativeExportError(reason)
    return rows[0]


def _go_code(tokens):
    # Literal/comment bait cannot manufacture executable declarations or calls.
    return "".join(" __literal__ " if token[:1] in ('"', "'", chr(96)) else token
                   for token in tokens if token not in ("\n", ";"))


def _go_schema(declaration):
    from source_compatibility import _lines
    result = {}
    for line in _lines(declaration["body"]):
        tags = [token for token in line if token.startswith(chr(96))]
        if len(line) < 3 or len(tags) != 1 or not re.fullmatch(r"[A-Z]\w*", line[0]):
            raise NativeExportError("native_schema_unrecognized_field")
        tag = re.search(r'\bjson:"([^"]+)"', tags[0])
        if not tag or tag[1].split(",")[0] in result:
            raise NativeExportError("native_schema_unrecognized_field")
        result[tag[1].split(",")[0]] = {
            "source_field": line[0], "type": "".join(line[1:line.index(tags[0])]),
            "omitempty": "omitempty" in tag[1].split(",")[1:]}
    return result


def _base_schema_types():
    account = {key: "string" for key in ("name", "platform", "type")}
    account.update(notes="*string", credentials="map[string]any", extra="map[string]any", proxy_key="*string",
                   concurrency="int", priority="int", rate_multiplier="*float64", expires_at="*int64",
                   auto_pause_on_expired="*bool")
    proxy = {key: "string" for key in ("proxy_key", "name", "protocol", "host", "username", "password",
                                     "status", "fallback_mode", "backup_proxy_name")}
    proxy.update(port="int", expires_at="*int64", expiry_warn_days="int")
    return account, proxy


def _account_scope(configuration):
    roles = configuration.get("account_credential_roles") or {}
    create = configuration.get("create_account_fields") or {}
    groups = configuration.get("group_write_schema") or {}
    custom = groups.get("custom_bindings") or {}
    platform_binding = ((groups.get("create") or {}).get("platform") or {}).get("binding", "")
    platform_roles = [custom[name] for name in platform_binding.split(",") if name in custom]
    platforms = _unique(platform_roles, "native_account_scope_unverified")
    allowed_platforms = platforms.get("allowed_values")
    allowed_type_match = re.search(r"(?:^|,)oneof=([^,]+)", (create.get("type") or {}).get("binding", ""))
    if (roles.get("verified") is not True or not isinstance(roles.get("by_platform"), dict)
            or platforms.get("verified") is not True
            or not isinstance(allowed_platforms, list) or not allowed_type_match):
        raise NativeExportError("native_account_scope_unverified")
    allowed_types = allowed_type_match[1].split()
    result = {}
    for platform, types in roles["by_platform"].items():
        if platform not in allowed_platforms or not isinstance(types, dict):
            raise NativeExportError("native_account_scope_unverified")
        for kind, fields in types.items():
            if (kind not in allowed_types or not isinstance(fields, dict)
                    or set(fields) != {"api_key", "base_url", "model_mapping"}
                    or any(not isinstance(value, str) or not value for value in fields.values())):
                raise NativeExportError("native_account_scope_unverified")
            result.setdefault(platform, {})[kind] = dict(fields)
    if not result:
        raise NativeExportError("native_account_scope_unverified")
    return result


def _validate_serialization(serialization, configuration):
    account_types, proxy_types = _base_schema_types()
    if not isinstance(serialization, dict) or set(serialization) != {"account", "proxy", "payload"}:
        raise NativeExportError("native_schema_unsupported")
    for role, required in (("account", account_types), ("proxy", proxy_types)):
        schema = serialization[role]
        if not isinstance(schema, dict) or not set(required).issubset(schema):
            raise NativeExportError("native_schema_unsupported")
        for field, info in schema.items():
            if (not isinstance(info, dict) or set(info) != {"source_field", "type", "omitempty"}
                    or not re.fullmatch(r"[A-Z]\w*", str(info["source_field"]))
                    or type(info["omitempty"]) is not bool):
                raise NativeExportError("native_schema_unsupported")
            if field in required:
                if info["type"] != required[field]:
                    raise NativeExportError("native_schema_unsupported")
            else:
                # New scalar account fields are supported only when the same
                # verified create DTO exposes them and the importer forwards
                # them unchanged. New proxy/payload semantics remain closed.
                create = (configuration.get("create_account_fields") or {}).get(field) or {}
                if (role != "account" or not info["omitempty"]
                        or info["type"] not in ("string", "*string", "int", "*int", "int64", "*int64",
                                                "bool", "*bool", "float64", "*float64")
                        or create.get("type") != info["type"] or "required" in create.get("binding", "").split(",")):
                    raise NativeExportError("native_schema_unsupported")
    payload = serialization["payload"]
    expected = {"type": "string", "version": "int", "exported_at": "string", "skipped_shadows": "int"}
    if not isinstance(payload, dict) or set(payload) != NATIVE_PAYLOAD_FIELDS:
        raise NativeExportError("native_schema_unsupported")
    for field, info in payload.items():
        kind = info.get("type") if isinstance(info, dict) else None
        if field in ("accounts", "proxies"):
            if not isinstance(kind, str) or not re.fullmatch(r"\[\][A-Z]\w*", kind):
                raise NativeExportError("native_schema_unsupported")
        elif kind != expected[field]:
            raise NativeExportError("native_schema_unsupported")


def _source_role(declaration):
    return {"path": declaration["path"], "symbol": declaration["name"],
            "receiver": declaration.get("receiver", "")}


def _direct_where(body, predicate, wrappers=()):
    matches = list(re.finditer(r"\.\s*Where\s*\(", body))
    for match in matches:
        arguments, _ = _paired(body, match.end() - 1, "(", ")")
        if re.search(r"\b" + re.escape(predicate) + r"\(", arguments):
            parts = _top_level_arguments(arguments)
            return any(re.fullmatch(re.escape(predicate) + r"\(\w+\)", part) for part in parts)
    # Group queries assemble a predicate slice before passing it to Where.
    # Only a direct append of the expiry predicate to the same slice qualifies;
    # wrapping it in Or or replacing the slice stays unsupported.
    for match in re.finditer(r"(\w+)=append\(", body):
        arguments, end = _paired(body, match.end() - 1, "(", ")")
        parts = _top_level_arguments(arguments)
        variable = match[1]
        if (parts and parts[0] == variable
                and any(re.fullmatch(re.escape(predicate) + r"\(\w+\)", part) for part in parts[1:])):
            suffix = body[end:]
            where = re.search(r"\.Where\(" + re.escape(variable) + r"\.\.\.\)", suffix)
            if not where and wrappers:
                wrapped = re.search(r"\.Where\(([\w.]+)\(" + re.escape(variable) + r"\.\.\.\)\)", suffix)
                if wrapped and wrapped[1].split(".")[-1] in wrappers:
                    where = wrapped
            if where and not re.search(r"\b" + re.escape(variable) + r"=(?!append\()", body[end:end + where.start()]):
                return True
    return False


def _top_level_arguments(args):
    from cpamp_contract import _split
    return [_compact(part) for part in _split(args)]


def _native_go_inventory(files):
    import dynamic_source_contract as d
    from source_compatibility import SourceShapeError
    inventory, errors = d._request_source_inventory(files)
    # Synthetic scheduling fixtures can contain only call statements. Real
    # production functions are always read as declarations; failed files
    # cannot contribute DTO/import/expiry roles.
    functions, structures = [], []
    for path, declarations in inventory.items():
        for declaration in declarations.values():
            row = dict(declaration, path=path)
            if row["kind"] == "func":
                row["code"] = _go_code(row["body"])
                functions.append(row)
            elif row["kind"] == "type" and row["body"]:
                structures.append(row)
    executable = {}
    for path, text in files.items():
        if path.endswith(".go") and not path.endswith("_test.go"):
            try:
                from source_compatibility import go_tokens
                executable[path] = _go_code(go_tokens(text))
            except SourceShapeError:
                continue
    return functions, structures, executable, inventory


def _native_importer(functions, account_schema, create_fields, request, request_schema):
    direct_fields = set(account_schema) - {"proxy_key"}
    candidates = []
    for function in functions:
        body = function["code"]
        if request["name"] not in function["header"]:
            continue
        skip_field = request_schema["skip_default_group_bind"]["source_field"]
        skip = re.search(r"(\w+):=trueif(\w+)\." + re.escape(skip_field) + r"!=nil\{\1=\*\2\."
                         + re.escape(skip_field) + r"\}", body)
        if not skip:
            continue
        for match in re.finditer(r"(\w+):=&?([\w.]+)\{", body):
            fields, _ = _paired(body, match.end() - 1, "{", "}")
            pairs = dict((m[1], (m[2], m[3])) for m in
                         re.finditer(r"(\w+):(\w+)\.(\w+)(?:,|$)", fields))
            source_variables = set()
            for field in direct_fields:
                target = (create_fields.get(field) or {}).get("source_field")
                info = account_schema[field]
                value = pairs.get(target)
                if not target or not value or value[1] != info["source_field"]:
                    break
                source_variables.add(value[0])
            else:
                proxy = (create_fields.get("proxy_id") or {}).get("source_field")
                groups = (create_fields.get("group_ids") or {}).get("source_field")
                # Skip-default-group role is identified by its source request
                # binding below; this constructor member is discovered from
                # the remaining bool passthrough, never used to select a method.
                scalar_fields = dict(re.findall(r"(\w+):(\w+)(?:,|$)", fields))
                if (len(source_variables) != 1 or scalar_fields.get(groups) != "nil"
                        or not proxy or proxy not in scalar_fields
                        or len([field for field, value in scalar_fields.items() if value == skip[1]]) != 1):
                    continue
                calls = re.findall(r"\.(\w+)\([^,{}]+," + re.escape(match[1]) + r"\)", body)
                if len(calls) == 1:
                    candidates.append(dict(function, input_variable=match[1], target_type=match[2],
                                           create_call=calls[0], source_variable=next(iter(source_variables)),
                                           proxy_field=proxy, group_field=groups))
    return _unique(candidates, "native_import_consumer_unsupported")


def _standard_call(inventory, path, expression, module, symbol, caller=None):
    parts = expression.split(".")
    if len(parts) != 2 or parts[1] != symbol:
        return False
    if caller is not None:
        if (re.search(r"(?:\b|var)" + re.escape(parts[0]) + r"(?::=|=)", caller["code"])
                or parts[0] in caller["header"]):
            return False
    from source_compatibility import _lines, _end
    for declaration in inventory.get(path, {}).values():
        if declaration["kind"] != "import":
            continue
        tokens = declaration["source_tokens"]
        body = tokens[2:_end(tokens, 1)] if tokens[1:2] == ("(",) else tokens[1:]
        for line in _lines(body):
            if line[-1:] == ('"' + module + '"',):
                alias = line[0] if len(line) == 2 else module.rsplit("/", 1)[-1]
                if parts[0] == alias:
                    return True
    return False


def _native_expiry(functions, create_fields, update_fields, inventory):
    expiry = (create_fields.get("expires_at") or {}).get("source_field")
    pause = (create_fields.get("auto_pause_on_expired") or {}).get("source_field")
    if (not expiry or not pause or (update_fields.get("expires_at") or {}).get("type") != "*int64"
            or (update_fields.get("auto_pause_on_expired") or {}).get("type") != "*bool"):
        raise NativeExportError("native_expiry_clear_request_unsupported")
    creations, updates = [], []
    for function in functions:
        body = function["code"]
        create = re.search(r"if(\w+)\." + expiry + r"!=nil&&\*\1\." + expiry + r">0\{"
                           r"(\w+):=([\w.]+)\(\*\1\." + expiry + r",0\)(?:\.UTC\(\))?;"
                           r"(\w+)\." + expiry + r"=&\2", body)
        # Semicolons are removed in code; permit token adjacency.
        if not create:
            create = re.search(r"if(\w+)\." + expiry + r"!=nil&&\*\1\." + expiry + r">0\{"
                               r"(\w+):=([\w.]+)\(\*\1\." + expiry + r",0\)(?:\.UTC\(\))?"
                               r"(\w+)\." + expiry + r"=&\2", body)
        update = re.search(r"if(\w+)\." + expiry + r"!=nil\{if\*\1\." + expiry + r"<=0\{"
                           r"(\w+)\." + expiry + r"=nil\}else\{(\w+):=([\w.]+)\(\*\1\." + expiry
                           + r",0\)(?:\.UTC\(\))?\2\." + expiry + r"=&\3", body)
        for match, collection, target_index in ((create, creations, 4), (update, updates, 2)):
            if match:
                source, target = match[1], match[target_index]
                if ("if" + source + "." + pause + "!=nil{" + target + "." + pause + "=*" + source + "." + pause + "}") in body:
                    # The called constructor must be the imported Go time.Unix
                    # primitive, not a same-name local callback.
                    constructor = match[3] if collection is creations else match[4]
                    if _standard_call(inventory, function["path"], constructor, "time", "Unix", function):
                        collection.append(function)
    create = _unique(creations, "native_expiry_update_unsupported")
    update = _unique(updates, "native_expiry_update_unsupported")
    bool_roles = []
    guard = (r"if(\w+)\." + re.escape(pause) + r"&&\1\." + re.escape(expiry)
             + r"!=nil&&!(\w+)\.Before\(\*\1\." + re.escape(expiry) + r"\)\{returnfalse\}")
    for function in functions:
        match = re.search(guard, function["code"])
        if match and function["header"][-1:] == ("bool",):
            before = function["code"][:match.start()]
            now = re.search(re.escape(match[2]) + r":=([\w.]+)\(\)", before)
            if ("returntrue" in before or not now
                    or not _standard_call(inventory, function["path"], now[1], "time", "Now", function)):
                raise NativeExportError("native_expiry_scheduling_unsupported")
            bool_roles.append(function)
    if len(bool_roles) < 2 or len({row["receiver"] for row in bool_roles}) != 1:
        raise NativeExportError("native_expiry_scheduling_unsupported")
    return create, update, bool_roles, expiry, pause


def _native_repository(functions, executable, bool_roles, expiry, pause, inventory):
    # Generated Ent function names are not authority. Classify their SQL
    # primitive and literal column relationships before resolving the caller.
    constants = _go_literal_constants(inventory)
    leaves, combinators = {}, {}
    for row in functions:
        match = re.fullmatch(r"return[\w.]+\(([\w.]+)\((\w+)(?:,(\w+))?\)\)", row["code"])
        if match:
            primitive = match[1].split(".")[-1]
            if primitive not in ("FieldIsNull", "FieldGT", "FieldEQ"):
                continue
            if not _standard_call(inventory, row["path"], match[1], "entgo.io/ent/dialect/sql", primitive, row):
                continue
            from source_compatibility import _end
            argument_start = row["header"].index("(", row["header"].index(row["name"]) + 1)
            arguments = row["header"][argument_start + 1:_end(row["header"], argument_start)]
            if primitive == "FieldIsNull":
                if arguments or match[3] is not None:
                    continue
            elif not arguments or arguments[0] != match[3] or "," in arguments:
                continue
            elif primitive == "FieldEQ" and arguments[1:] != ("bool",):
                continue
            elif primitive == "FieldGT" and not _standard_call(inventory, row["path"], "".join(arguments[1:]), "time", "Time"):
                continue
            definitions = {value for path, value in constants.get(match[2], set())
                           if path.rsplit("/", 1)[0] == row["path"].rsplit("/", 1)[0]}
            role = {('"expires_at"', "FieldIsNull"): "nil_expiry",
                    ('"expires_at"', "FieldGT"): "future_expiry",
                    ('"auto_pause_on_expired"', "FieldEQ"): "expiry_pause"}
            if len(definitions) == 1 and (next(iter(definitions)), primitive) in role:
                leaves.setdefault(row["name"], []).append((role[next(iter(definitions)), primitive], row))
        else:
            match = re.fullmatch(r"return[\w.]+\(([\w.]+)\((\w+)\.\.\.\)\)", row["code"])
            if match and _standard_call(inventory, row["path"], match[1], "entgo.io/ent/dialect/sql", "OrPredicates", row):
                combinators.setdefault(row["name"], []).append(row)
    predicates = []
    predicate_relations = {}
    for row in functions:
        match = re.fullmatch(r"return(\w+)\.(\w+)\(\1\.(\w+)\(\),\1\.(\w+)\((\w+)\),\1\.(\w+)\(false\),?\)", row["code"])
        if not match:
            continue
        choices = [leaves.get(match[index], []) for index in (3, 4, 6)]
        for first in choices[0]:
            if first[0] != "nil_expiry":
                continue
            folder = first[1]["path"].rsplit("/", 1)[0]
            others = [[value for value in choices[index] if value[0] == role and value[1]["path"].rsplit("/", 1)[0] == folder]
                      for index, role in ((1, "future_expiry"), (2, "expiry_pause"))]
            ors = [value for value in combinators.get(match[2], []) if value["path"].rsplit("/", 1)[0] == folder]
            if len(others[0]) == len(others[1]) == len(ors) == 1:
                predicates.append(row)
                predicate_relations[row["path"], row["name"]] = [first[1], others[0][0][1], others[1][0][1], ors[0]]
    predicate = _unique(predicates, "native_expiry_repository_unsupported")
    wrappers = {}
    for row in functions:
        if not re.search(r"for_,(\w+):=range(\w+)\{\1\(\w+\)\}", row["code"]):
            continue
        call = re.search(r"([\w.]+)\.HasNeighborsWith\(", row["code"])
        if call and _standard_call(inventory, row["path"], call[1] + ".HasNeighborsWith",
                                   "entgo.io/ent/dialect/sql/sqlgraph", "HasNeighborsWith"):
            wrappers[row["name"]] = row
    queries = []
    for row in functions:
        if row["path"] == predicate["path"] and re.search(r"\b" + re.escape(predicate["name"]) + r"\(", row["code"]):
            if not _direct_where(row["code"], predicate["name"], wrappers):
                raise NativeExportError("native_expiry_repository_unsupported")
            queries.append(row)
    gateway_paths = set()
    consumed = []
    for query in queries:
        callers = {path for path, code in executable.items() if path != predicate["path"]
                   and re.search(r"\." + re.escape(query["name"]) + r"\(", code)}
        if callers:
            consumed.append(query)
            gateway_paths.update(callers)
    if len(consumed) < 4:
        raise NativeExportError("native_expiry_repository_unsupported")
    if not any(any(re.search(r"\." + re.escape(role["name"]) + r"\(\)", executable[path])
                   for role in bool_roles) for path in gateway_paths):
        raise NativeExportError("native_expiry_gateway_unsupported")
    used_wrappers = {name for name in wrappers if any(re.search(r"\." + re.escape(name) + r"\(", row["code"])
                                                     for row in consumed)}
    related = predicate_relations[predicate["path"], predicate["name"]]
    return predicate, consumed, sorted(gateway_paths), related + [wrappers[name] for name in sorted(used_wrappers)]


def _go_literal_constants(inventory):
    from source_compatibility import _lines, _end
    values = {}
    for path, declarations in inventory.items():
        for declaration in declarations.values():
            if declaration["kind"] != "const":
                continue
            tokens = declaration["source_tokens"]
            body = tokens[2:_end(tokens, 1)] if tokens[1:2] == ("(",) else tokens[1:]
            for line in _lines(body):
                if len(line) >= 3 and "=" in line:
                    equal = line.index("=")
                    value = line[equal + 1:]
                    if len(value) == 1 and (value[0].startswith('"') or value[0].isdigit()):
                        values.setdefault(line[0], set()).add((path, value[0]))
    return values


def _native_header(functions, payload, schema, constants):
    candidates = []
    version_field, type_field = schema["version"]["source_field"], schema["type"]["source_field"]
    for row in functions:
        if payload["name"] not in row["header"]:
            continue
        code = _compact(row["code"])
        match = re.search(r"if(\w+)\." + version_field + r"!=0&&\1\." + version_field + r"!=(\w+)\{return", code)
        if not match:
            continue
        version_literals = {value for _, value in constants.get(match[2], set())}
        types = re.search(r"if" + match[1] + r"\." + type_field + r"!=__literal__&&" + match[1]
                          + r"\." + type_field + r"!=(\w+)&&" + match[1] + r"\." + type_field + r"!=(\w+)\{return", code)
        if not types or version_literals != {"1"}:
            raise NativeExportError("native_schema_unsupported")
        type_values = [{value for _, value in constants.get(symbol, set())} for symbol in (types[1], types[2])]
        if type_values != [{'"sub2api-data"'}, {'"sub2api-bundle"'}]:
            raise NativeExportError("native_schema_unsupported")
        candidates.append(row)
    return _unique(candidates, "native_schema_unsupported")


def _native_probe(functions, inventory, scope, expiry_fields):
    constants = _go_literal_constants(inventory)
    platform_field, type_field = expiry_fields
    probes = []
    guard = (r"if(\w+)\." + re.escape(platform_field) + r"!=([\w.]+)\|\|\1\."
             + re.escape(type_field) + r"!=([\w.]+)\{return\}")
    for row in functions:
        match = re.search(guard, row["code"])
        if not match:
            continue
        values = []
        for symbol in (match[2], match[3]):
            definitions = constants.get(symbol.split(".")[-1], set())
            literals = {value for _, value in definitions}
            if len(literals) != 1:
                raise NativeExportError("native_import_probe_scope_unsupported")
            values.append(json.loads(next(iter(literals))))
        if values[1] in scope.get(values[0], {}):
            raise NativeExportError("native_import_probe_scope_unsupported")
        probes.append(row)
    if not probes:
        raise NativeExportError("native_import_probe_scope_unsupported")
    return probes


def _native_picker(files, functions, structures, executable, importer, payload, constants):
    from cpamp_contract import _Sources, _calls, _object, _code, _string, CPAMPContractError
    sources = _Sources({path: text for path, text in files.items()
                        if path.endswith((".ts", ".tsx", ".js", ".jsx", ".vue"))
                        and not re.search(r"(?:^|/)(?:tests?|__tests__)(?:/|$)|\.(?:test|spec)\.", path)})
    picker_rows = []
    for path, text in sources.text.items():
        code = _code(text)
        if not path.endswith(".vue") or not re.search(r"\bJSON\.parse\s*\(", code):
            continue
        for call in _calls(text):
            if len(call["args"]) != 1 or not call["args"][0].lstrip().startswith("{"):
                continue
            try:
                fields = _object(call["args"][0])
            except CPAMPContractError:
                continue
            if (set(fields) != {"data", "skip_default_group_bind"} or fields["skip_default_group_bind"] != "true"
                    or not re.fullmatch(r"\w+", fields["data"])):
                continue
            arrays = set()
            for name in sources.declarations[path]:
                try:
                    items = sources.array(path, name, mark=False)
                    if items == ["sub2api-data", "sub2api-bundle"]:
                        arrays.add(name)
                except CPAMPContractError:
                    continue
            # Vue routinely omits semicolons. Read literal array boundaries,
            # rather than treating the next declaration as part of its value.
            for declaration in re.finditer(r"\b(?:const|let)\s+(\w+)\s*=\s*\[", code):
                values, _ = _paired(text, declaration.end() - 1, "[", "]")
                try:
                    items = [_string(value) for value in _top_level_arguments(values)]
                except CPAMPContractError:
                    continue
                if items == ["sub2api-data", "sub2api-bundle"]:
                    arrays.add(declaration[1])
            arrays = sorted(arrays)
            versions = re.findall(r"\b(?:const|let)\s+(\w+)\s*=\s*1(?:\s*;|\s*(?=\n|$))", text)
            validation = _compact(code)
            if (len(arrays) == 1 and len(versions) == 1
                    and re.search(re.escape(arrays[0]) + r"\.includes\(\w+\.type", validation)
                    and re.search(r"\w+\.version!==" + re.escape(versions[0]) + r"\b", validation)):
                picker_rows.append((path, call["name"].split(".")[-1], arrays[0], versions[0]))
    picker = _unique(picker_rows, "native_file_picker_ui_unsupported")
    api_candidates = []
    for function in sources.functions():
        if function["name"] != picker[1]:
            continue
        for match in re.finditer(r"\b([\w.]+)\.post(?:<[^;]+?>)?\s*\(", _code(function["body"])):
            args, _ = _paired(function["body"], match.end() - 1, "(", ")")
            parts = _top_level_arguments(args)
            if len(parts) != 2 or parts[0] not in ('"/admin/accounts/data"', "'/admin/accounts/data'"):
                continue
            fields = _object(parts[1])
            if not function["params"]:
                continue
            variable = function["params"][0]
            if fields == {"data": variable + ".data", "skip_default_group_bind": variable + ".skip_default_group_bind"}:
                api_candidates.append(function)
    api = _unique(api_candidates, "native_file_picker_api_unsupported")
    wrappers = [row for row in functions if row["receiver"] == importer["receiver"] and row["name"] != importer["name"]
                and re.search(r"\." + re.escape(importer["name"]) + r"\(", row["code"])]
    wrapper = _unique(wrappers, "native_file_picker_handler_unsupported")
    exports = [row for row in functions if row["receiver"] == importer["receiver"]
               and re.search(r"\b" + re.escape(payload["name"]) + r"\{", row["code"])]
    export = _unique(exports, "native_file_picker_export_unsupported")
    from source_compatibility import _lines
    bindings = []
    for structure in structures:
        for field in _lines(structure["body"]):
            if (len(field) >= 2 and field[0][:1].isupper()
                    and "".join(field[1:]).lstrip("*").split(".")[-1] == importer["receiver"]):
                bindings.append((field[0], structure))
    if not bindings:
        raise NativeExportError("native_file_picker_handler_binding_unsupported")
    routes = []
    for path, text in files.items():
        if not path.endswith(".go") or path.endswith("_test.go"):
            continue
        # Go literals remain present only as parsed route arguments.
        clean = _clean_source(text)
        for verb, handler in (("POST", wrapper["name"]), ("GET", export["name"])):
            for match in re.finditer(r"\b(\w+)\." + verb + r"\s*\(", _code(clean)):
                args, _ = _paired(clean, match.end() - 1, "(", ")")
                parts = _top_level_arguments(args)
                if (parts and parts[0] in ('"/data"', "'/data'") and parts[-1].endswith("." + handler)
                        and parts[-1].rsplit(".", 2)[-2] in {name for name, _ in bindings}):
                    routes.append((path, match[1], verb, parts[-1].rsplit(".", 1)[0]))
    posts = [row for row in routes if row[2] == "POST"]
    gets = [row for row in routes if row[2] == "GET"]
    post, get = _unique(posts, "native_file_picker_route_unsupported"), _unique(gets, "native_file_picker_route_unsupported")
    if (post[0], post[1], post[3]) != (get[0], get[1], get[3]):
        raise NativeExportError("native_file_picker_consumer_unsupported")
    binding = _unique([structure for name, structure in bindings if name == post[3].split(".")[-1]],
                      "native_file_picker_handler_binding_unsupported")
    if not any(value == '"sub2api-data"' for definitions in constants.values() for _, value in definitions):
        raise NativeExportError("native_schema_unsupported")
    return {"picker": {"path": picker[0], "symbol": picker[1], "types_symbol": picker[2], "version_symbol": picker[3]},
            "api": {"path": api["path"], "symbol": api["name"]}, "import_handler": _source_role(wrapper),
            "export_handler": _source_role(export), "route_handler_binding": _source_role(binding),
            "routes": {"path": post[0], "receiver": post[1]}}


def _go_parameters(function):
    from source_compatibility import _end
    from native_option_roles import _split
    header = function["header"]
    start = header.index("(", header.index(function["name"]) + 1)
    result = []
    for part in _split(header[start + 1:_end(header, start)]):
        if len(part) < 2 or not re.fullmatch(r"\w+", part[0]):
            return []
        result.append((part[0], "".join(part[1:])))
    return result


def _bool_parameter(function):
    parameters = _go_parameters(function)
    matches = [(index, name) for index, (name, kind) in enumerate(parameters) if kind == "bool"]
    return matches[0] if len(matches) == 1 else None


def _struct_type_fields(structure):
    from source_compatibility import _lines
    result = {}
    for field in _lines(structure["body"]):
        if len(field) >= 2:
            tag = next((index for index, token in enumerate(field) if token.startswith(chr(96))), len(field))
            result[field[0]] = "".join(field[1:tag])
    return result


def _native_scheduling_interface(files, functions, structures, inventory, bool_roles, roles):
    """Discover a separate state writer through its request, storage and read gate.

    A field absent from CRUD is never promoted into CRUD. The JSON name comes
    from a bound bool request and the actual persisted column/read projection;
    a method name or a caller-provided scheduling flag cannot grant support.
    """
    from source_compatibility import _lines, _end, compact
    from native_option_roles import _calls, _split
    from collections import defaultdict
    methods = defaultdict(list)
    constructors_by_type = defaultdict(list)
    bool_parameters = {}
    for function in functions:
        methods[function["receiver"]].append(function)
        bool_parameters[id(function)] = _bool_parameter(function)
        if function["header"][-2:-1] == ("*",):
            target = function["header"][-1]
            if re.search(r"\breturn&" + re.escape(target) + r"\{", function["code"]):
                constructors_by_type[target].append(function)
    request_schemas = []
    for structure in structures:
        try:
            schema = _go_schema(structure)
        except NativeExportError:
            continue
        if len(schema) == 1 and next(iter(schema.values()))["type"] == "bool":
            request_schemas.append((structure, schema))
    requested_fields = {next(iter(schema)) for _, schema in request_schemas}
    domain = []
    for reader in bool_roles:
        receiver = reader["receiver_name"]
        negative_fields = set()
        tokens = reader["body"]
        for index, token in enumerate(tokens):
            if token != "if":
                continue
            brace = index + 1
            while brace < len(tokens) and tokens[brace] != "{":
                if tokens[brace] in ("(", "["):
                    brace = _end(tokens, brace)
                brace += 1
            if brace >= len(tokens):
                continue
            body = compact(tokens[brace + 1:_end(tokens, brace)])
            if body not in (("return", "false"), ("return", "false", ";")):
                continue
            for part in _split(tokens[index + 1:brace], "||"):
                if len(part) == 4 and part[:3] == ("!", receiver, "."):
                    negative_fields.add(part[3])
        for field in sorted(negative_fields):
            candidates = [row for row in structures if row["name"] == reader["receiver"]
                          and row["path"].rsplit("/", 1)[0] == reader["path"].rsplit("/", 1)[0]
                          and _struct_type_fields(row).get(field) == "bool"]
            if len(candidates) == 1:
                domain.append((reader, candidates[0], field))
    reader, model, domain_field = _unique(domain, "native_scheduling_read_role_unsupported")
    constants = _go_literal_constants(inventory)
    storage = []
    for writer in functions:
        if ".SetField(" not in writer["code"]:
            continue
        import dynamic_source_contract as dynamic
        sql_calls = [call["callee"] for call in dynamic._request_calls(writer["body"])]
        if not any(_standard_call(inventory, writer["path"], call, "entgo.io/ent/dialect/sql/sqlgraph", primitive)
                   for call in sql_calls for primitive in ("UpdateNode", "UpdateNodes")):
            continue
        fields = next((_struct_type_fields(row) for row in structures if row["name"] == writer["receiver"]
                       and row["path"].rsplit("/", 1)[0] == writer["path"].rsplit("/", 1)[0]), {})
        pattern = (r"if(\w+),(\w+):=(\w+)\.(\w+)\.(\w+)\(\)\2\{\w+\.SetField\("
                   r"([\w.]+),([\w.]+),\1\)\}")
        for match in re.finditer(pattern, writer["code"]):
            if not _standard_call(inventory, writer["path"], match[7], "entgo.io/ent/schema/field", "TypeBool"):
                continue
            columns = {value for _, value in constants.get(match[6].split(".")[-1], set())}
            if len(columns) != 1:
                continue
            json_field = json.loads(next(iter(columns)))
            if json_field not in requested_fields:
                continue
            mutation_type = fields.get(match[4], "").lstrip("*")
            getters = [row for row in methods[mutation_type] if row["name"] == match[5]]
            for getter in getters:
                body = re.fullmatch(r"(\w+):=" + re.escape(getter["receiver_name"])
                                    + r"\.(\w+)if\1==nil\{return\}return\*\1,true", getter["code"])
                if not body:
                    continue
                setters = [row for row in methods[mutation_type] if bool_parameters[id(row)]
                           and row["code"] == row["receiver_name"] + "." + body[2] + "=&" + bool_parameters[id(row)][1]]
                for setter in setters:
                    builders = [row for row in methods[writer["receiver"]] if bool_parameters[id(row)]
                                and row["code"] == row["receiver_name"] + "." + match[4] + "." + setter["name"]
                                + "(" + bool_parameters[id(row)][1] + ")return" + row["receiver_name"]]
                    savers = [row for row in methods[writer["receiver"]] if row["name"] != writer["name"]
                              and row["receiver_name"] + "." + writer["name"] in row["code"]]
                    for builder in builders:
                        for saver in savers:
                            constructors = constructors_by_type[builder["receiver"]]
                            storage.append((json_field, writer, getter, setter, builder, saver, constructors))
    candidates = []
    for request, schema in request_schemas:
        json_field, info = next(iter(schema.items()))
        for field, writer, getter, setter, builder, saver, constructors in storage:
            if field != json_field:
                continue
            # The persisted bool must be the bool read by the scheduling gate.
            entity_fields = []
            for entity in structures:
                if entity["path"].rsplit("/", 1)[0] != writer["path"].rsplit("/", 1)[0]:
                    continue
                for line in _lines(entity["body"]):
                    tags = [re.search(r'\bjson:"([^\"]+)"', token) for token in line[2:]]
                    if (len(line) >= 3 and line[1] == "bool"
                            and any(tag and tag[1].split(",")[0] == field for tag in tags)):
                        entity_fields.append(line[0])
            projections = [row for row in functions if any(re.search(
                r"\b(?:\w+\.)?" + re.escape(model["name"]) + r"\{[\s\S]*?\b" + re.escape(domain_field)
                + r":\w+\." + re.escape(entity_field) + r"(?:,|\})", row["code"]) for entity_field in entity_fields)]
            if not projections:
                continue
            for repository in functions:
                parameter = bool_parameters[id(repository)]
                if not parameter or repository["receiver"] in (builder["receiver"], getter["receiver"]):
                    continue
                if not re.search(r"\." + re.escape(builder["name"]) + r"\(" + re.escape(parameter[1]) + r"\)\s*\."
                                 + re.escape(saver["name"]) + r"\(\w+\)", repository["code"]):
                    continue
                used_constructors = [row for row in constructors if re.search(r"\." + re.escape(row["name"]) + r"\(", repository["code"])]
                if len(used_constructors) != 1:
                    continue
                owned_projections = [row for row in projections if row["path"] == repository["path"]]
                if not owned_projections:
                    continue
                for service in methods[roles["update"]["receiver"]]:
                    service_parameter = bool_parameters[id(service)]
                    if not service_parameter:
                        continue
                    if not any(name == repository["name"] and len(args) > parameter[0]
                               and args[parameter[0]] == (service_parameter[1],) for _, name, args in _calls(service["body"])):
                        continue
                    for handler in methods[roles["importer"]["receiver"]]:
                        request_variables = [handler["body"][i + 1] for i in range(len(handler["body"]) - 2)
                                             if handler["body"][i] == "var" and handler["body"][i + 2] == request["name"]]
                        for variable in request_variables:
                            decoder_contexts = [name for name, kind in _go_parameters(handler)
                                                if _standard_call(inventory, handler["path"], kind.lstrip("*"),
                                                                  "github.com/gin-gonic/gin", "Context")]
                            if not any(call["callee"] == name + ".ShouldBindJSON" and call["arguments"] == [("&", variable)]
                                       for call in dynamic._request_calls(handler["body"]) for name in decoder_contexts):
                                continue
                            if not any(name == service["name"] and len(args) > service_parameter[0]
                                       and args[service_parameter[0]] == (variable, ".", info["source_field"])
                                       for _, name, args in _calls(handler["body"])):
                                continue
                            route_path = roles["routes"]["path"]
                            from cpamp_contract import _code, _string
                            text = _clean_source(files[route_path])
                            for route in re.finditer(r"\b" + re.escape(roles["routes"]["receiver"]) + r"\.POST\s*\(", _code(text)):
                                arguments, _ = _paired(text, route.end() - 1, "(", ")")
                                parts = _top_level_arguments(arguments)
                                handler_fields = {name for row in structures if row["name"] == roles["route_handler_binding"]["symbol"]
                                                  and row["path"] == roles["route_handler_binding"]["path"]
                                                  for name, kind in _struct_type_fields(row).items()
                                                  if kind.lstrip("*").split(".")[-1] == handler["receiver"]}
                                if (len(parts) >= 2 and parts[-1].endswith("." + handler["name"])
                                        and parts[-1].rsplit(".", 2)[-2] in handler_fields):
                                    uri = _string(parts[0])
                                    if re.fullmatch(r"/:\w+/[^/]+", uri):
                                        candidates.append({"field": field, "schema": info, "request": _source_role(request),
                                            "handler": _source_role(handler), "service": _source_role(service),
                                            "repository": _source_role(repository), "storage_writer": _source_role(writer),
                                            "mutation_getter": _source_role(getter), "mutation_setter": _source_role(setter),
                                            "builder_setter": _source_role(builder), "save": _source_role(saver),
                                            "update_constructor": _source_role(used_constructors[0]),
                                            "model": _source_role(model), "scheduling_reader": _source_role(reader),
                                            "read_projections": [_source_role(row) for row in owned_projections],
                                            "route": {"path": route_path, "verb": "POST", "uri": uri}})
    # Both bulk and one-row Ent builders may witness the same repository
    # method. Keep the actual used builder path; duplicate API roles close.
    unique = {canonical_json_sha256(item): item for item in candidates}
    found = _unique(list(unique.values()), "native_scheduling_write_interface_unsupported")
    return {found["field"]: found["schema"]}, found


def derive_native_contract(files, source_identity):
    """Discover protocol roles from complete core-verified immutable bytes."""
    unavailable = {"format": "native-web-import-contract/1", "supported": False}
    try:
        if not isinstance(files, dict) or not files or not isinstance(source_identity, dict):
            raise NativeExportError("native_source_set_incomplete")
        identity = {key: copy.deepcopy(source_identity.get(key)) for key in
                    ("repo", "commit", "source_objects_verified", "files", "git_blobs", "core_target_identity", "core_configuration")}
        _validate_source_binding(identity)
        if set(identity["files"]) != set(files):
            raise NativeExportError("native_source_set_incomplete")
        for path, text in files.items():
            if not isinstance(path, str) or not isinstance(text, str):
                raise NativeExportError("native_source_bytes_invalid")
            raw = text.encode("utf-8")
            if (hashlib.sha256(raw).hexdigest() != identity["files"][path]
                    or hashlib.sha1(("blob %d\0" % len(raw)).encode() + raw).hexdigest() != identity["git_blobs"][path]):
                raise NativeExportError("native_source_git_bytes_mismatch")
        configuration = identity["core_configuration"]
        scope = _account_scope(configuration)
        functions, structures, executable, inventory = _native_go_inventory(files)
        payloads = []
        for row in structures:
            if '"accounts' not in "".join(row["body"]) or '"proxies' not in "".join(row["body"]):
                continue
            try:
                schema = _go_schema(row)
            except NativeExportError:
                continue
            if set(schema) == NATIVE_PAYLOAD_FIELDS:
                payloads.append((row, schema))
        payload, payload_schema = _unique(payloads, "native_schema_unsupported")
        schemas, dto_roles = {"payload": payload_schema}, {"payload": _source_role(payload)}
        for role, key in (("account", "accounts"), ("proxy", "proxies")):
            name = payload_schema[key]["type"]
            if not name.startswith("[]"):
                raise NativeExportError("native_schema_unsupported")
            candidates = [row for row in structures if row["name"] == name[2:]]
            local = [row for row in candidates if row["path"].rsplit("/", 1)[0] == payload["path"].rsplit("/", 1)[0]]
            row = _unique(local or candidates, "native_schema_unsupported")
            schemas[role], dto_roles[role] = _go_schema(row), _source_role(row)
        _validate_serialization(schemas, configuration)
        requests = []
        for row in structures:
            if 'json:"skip_default_group_bind"' not in "".join(row["body"]):
                continue
            request_schema = _go_schema(row)
            if (set(request_schema) == {"data", "skip_default_group_bind"}
                    and request_schema["data"]["type"] == payload["name"]
                    and request_schema["skip_default_group_bind"]["type"] == "*bool"):
                requests.append((row, request_schema))
        request, request_schema = _unique(requests, "native_import_request_unsupported")
        create_fields = configuration["create_account_fields"]
        update_fields = configuration["update_account_fields"]
        importer = _native_importer(functions, schemas["account"], create_fields, request, request_schema)
        create, update, bool_roles, expiry, pause = _native_expiry(functions, create_fields, update_fields, inventory)
        predicate, queries, gateways, predicate_wrappers = _native_repository(functions, executable, bool_roles, expiry, pause, inventory)
        constants = _go_literal_constants(inventory)
        header = _native_header(functions, payload, payload_schema, constants)
        probes = _native_probe(functions, inventory, scope,
                               (create_fields["platform"]["source_field"], create_fields["type"]["source_field"]))
        roles = dict(dto_roles, request=_source_role(request), importer=_source_role(importer), header_validator=_source_role(header),
                     create=_source_role(create), update=_source_role(update),
                     expiration_predicate=_source_role(predicate), scheduling=[_source_role(row) for row in bool_roles],
                     queries=[_source_role(row) for row in queries], gateway_paths=gateways,
                     predicate_wrappers=[_source_role(row) for row in predicate_wrappers],
                     probes=[_source_role(row) for row in probes])
        roles.update(_native_picker(files, functions, structures, executable, importer, payload, constants))
        scheduling_fields, scheduling_interface = _native_scheduling_interface(files, functions, structures, inventory, bool_roles, roles)
        roles["scheduling_write_interface"] = scheduling_interface
        calibration = sorted((set(create_fields) | set(update_fields) | set(scheduling_fields) | {"skip_default_group_bind",
                              "upstream_billing_rate_sync_enabled"}) - set(schemas["account"]))
        result = {"format": "native-web-import-contract/1", "supported": True, "data_type": "sub2api-data", "data_version": 1,
                  "account_fields": sorted(schemas["account"]), "proxy_fields": sorted(schemas["proxy"]),
                  "payload_fields": sorted(schemas["payload"]), "calibration_fields": calibration,
                  "calibration_write_fields": scheduling_fields,
                  "serialization_fields": schemas, "account_scope": scope, "source_roles": roles,
                  "used_source_files": sorted(_role_paths(roles)), "source_binding": identity,
                  "staging": {"expires_at": 1, "auto_pause_on_expired": True}, "clear_expiry_value": 0,
                  "requires_post_import_calibration": True, "reasons": []}
        result["native_schema_sha256"] = _schema_digest(result)
        _require_contract(result)
        return result
    except (NativeExportError, TypeError, ValueError, AttributeError, KeyError, IndexError) as error:
        return dict(unavailable, reasons=[str(error) if isinstance(error, NativeExportError) else "native_source_invalid"])


def _role_paths(roles):
    paths = set()
    if isinstance(roles, dict):
        for key, value in roles.items():
            if key == "path":
                paths.add(value)
            elif key == "gateway_paths":
                paths.update(value)
            else:
                paths.update(_role_paths(value))
    elif isinstance(roles, list):
        for value in roles:
            paths.update(_role_paths(value))
    return paths


def _schema_digest(contract):
    return canonical_json_sha256({key: contract.get(key) for key in
        ("account_fields", "proxy_fields", "payload_fields", "calibration_fields", "calibration_write_fields", "serialization_fields",
         "account_scope", "source_roles", "used_source_files")})


def _validate_source_binding(identity):
    if not isinstance(identity, dict):
        raise NativeExportError("native_source_binding_unverified")
    core = identity.get("core_target_identity") or {}
    if (identity.get("repo") != "Wei-Shaw/sub2api" or identity.get("source_objects_verified") is not True
            or not re.fullmatch(r"[0-9a-f]{40}", str(identity.get("commit", "")))
            or not isinstance(identity.get("files"), dict) or not identity["files"]
            or any(not re.fullmatch(r"[0-9a-f]{64}", str(value)) for value in identity["files"].values())
            or not isinstance(identity.get("git_blobs"), dict) or set(identity["git_blobs"]) != set(identity["files"])
            or any(not re.fullmatch(r"[0-9a-f]{40}", str(value)) for value in identity["git_blobs"].values())
            or not isinstance(core, dict) or core.get("kind") != "sub2api" or core.get("repo") != identity["repo"]
            or core.get("commit") != identity["commit"] or not re.fullmatch(r"[0-9a-f]{64}", str(core.get("contract_id", "")))
            or not isinstance(identity.get("core_configuration"), dict)):
        raise NativeExportError("native_source_binding_unverified")


def _require_contract(contract):
    if not isinstance(contract, dict) or contract.get("supported") is not True:
        raise NativeExportError("native_contract_unavailable")
    if (contract.get("format") != "native-web-import-contract/1" or contract.get("data_type") != "sub2api-data"
            or type(contract.get("data_version")) is not int or contract["data_version"] != 1
            or contract.get("staging") != {"expires_at": 1, "auto_pause_on_expired": True}
            or type(contract.get("clear_expiry_value")) is not int or contract["clear_expiry_value"] != 0
            or contract.get("requires_post_import_calibration") is not True):
        raise NativeExportError("native_contract_unsupported")
    identity = contract.get("source_binding")
    _validate_source_binding(identity)
    schemas = contract.get("serialization_fields")
    _validate_serialization(schemas, identity["core_configuration"])
    for key, role in (("account_fields", "account"), ("proxy_fields", "proxy"), ("payload_fields", "payload")):
        if contract.get(key) != sorted(schemas[role]):
            raise NativeExportError("native_schema_unsupported")
    state_schema = contract.get("calibration_write_fields")
    interface = (contract.get("source_roles") or {}).get("scheduling_write_interface") or {}
    if (not isinstance(state_schema, dict) or len(state_schema) != 1
            or set(state_schema) != {interface.get("field")}
            or next(iter(state_schema.values()), {}) != interface.get("schema")
            or any(info.get("type") != "bool" for info in state_schema.values())):
        raise NativeExportError("native_calibration_interface_unsupported")
    configuration = identity["core_configuration"]
    expected_calibration = sorted((set(configuration["create_account_fields"]) | set(configuration["update_account_fields"])
                                   | set(state_schema) | {"skip_default_group_bind", "upstream_billing_rate_sync_enabled"}) - set(schemas["account"]))
    if contract.get("calibration_fields") != expected_calibration:
        raise NativeExportError("native_calibration_interface_unsupported")
    if (contract.get("account_scope") != _account_scope(identity["core_configuration"])
            or not isinstance(contract.get("calibration_fields"), list)
            or contract.get("used_source_files") != sorted(_role_paths(contract.get("source_roles")))
            or not contract["used_source_files"] or not set(contract["used_source_files"]).issubset(identity["files"])
            or contract.get("native_schema_sha256") != _schema_digest(contract)):
        raise NativeExportError("native_schema_unsupported")
    claimed = contract.get("native_contract_sha256")
    if claimed is not None and claimed != native_contract_sha256(contract):
        raise NativeExportError("native_contract_digest_mismatch")


def _validate_native_values(value, schema):
    import math
    for field, item in value.items():
        if field not in schema:
            continue
        kind = schema[field]["type"]
        if kind.startswith("*"):
            if item is None:
                continue
            kind = kind[1:]
        valid = ((kind == "string" and isinstance(item, str))
                 or (kind in ("int", "int64") and type(item) is int)
                 or (kind == "bool" and type(item) is bool)
                 or (kind == "float64" and type(item) in (int, float) and math.isfinite(item))
                 or (kind == "map[string]any" and isinstance(item, dict)))
        if not valid:
            raise NativeExportError("native_serialization_value_invalid")


def build_native_exports(plan, local_payload, native_contract, source_text, *, generation_id=None, exported_at=None):
    """Retain the ordinary complete-behavior admission before projection."""
    _require_contract(native_contract)
    if not isinstance(source_text, str) or not isinstance(plan, dict) or not isinstance(local_payload, dict):
        raise NativeExportError("native_source_invalid")
    if (plan.get("meta") or {}).get("config_sha256") != hashlib.sha256(source_text.encode("utf-8")).hexdigest():
        raise NativeExportError("native_source_digest_mismatch")
    import runtime_fidelity
    try:
        runtime_fidelity.require_plan(plan, source_text)
    except runtime_fidelity.RuntimeFidelityError as error:
        raise NativeExportError(str(error)) from None
    return _project_native_exports(plan, local_payload, native_contract, source_text,
                                   generation_id=generation_id, exported_at=exported_at)


def _project_native_exports(plan, local_payload, native_contract, source_text, *, generation_id=None, exported_at=None):
    """Pure native DTO projection; caller separately owns its admission scope."""
    _require_contract(native_contract)
    if not isinstance(source_text, str) or not isinstance(plan, dict) or not isinstance(local_payload, dict):
        raise NativeExportError("native_source_invalid")
    source_sha = hashlib.sha256(source_text.encode("utf-8")).hexdigest()
    if (plan.get("meta") or {}).get("config_sha256") != source_sha:
        raise NativeExportError("native_source_digest_mismatch")
    import tool
    if local_payload.get("type") != "cpa2sub2api-local-direct-plan" or local_payload.get("version") != 1:
        raise NativeExportError("native_local_payload_invalid")
    records, accounts, proxies = plan.get("accounts_raw"), local_payload.get("accounts"), local_payload.get("proxies")
    if not isinstance(records, list) or not isinstance(accounts, list) or not isinstance(proxies, list):
        raise NativeExportError("native_account_set_invalid")
    if not accounts:
        from smart_sync import assert_complete_empty_source
        try:
            assert_complete_empty_source(plan, source_text)
        except ValueError as error:
            raise NativeExportError("native_complete_empty_source_unverified") from error
    names = [account.get("name") for account in accounts if isinstance(account, dict)]
    record_names = [record.get("name") for record in records if isinstance(record, dict)]
    if (len(names) != len(accounts) or len(record_names) != len(records)
            or any(not isinstance(name, str) or not name for name in names + record_names)
            or len(set(names)) != len(names) or len(set(record_names)) != len(record_names) or set(names) != set(record_names)):
        raise NativeExportError("native_account_set_ambiguous")
    generation_id = uuid.uuid4().hex if generation_id is None else generation_id
    if not isinstance(generation_id, str) or not re.fullmatch(r"[0-9a-f]{32}", generation_id):
        raise NativeExportError("native_generation_invalid")
    exported_at = datetime.now(timezone.utc).isoformat(timespec="seconds") if exported_at is None else exported_at
    if not isinstance(exported_at, str) or not exported_at:
        raise NativeExportError("native_export_timestamp_invalid")
    marker = {"format": 1, "generation_id": generation_id, "source_sha256": source_sha,
              "plan_sha256": canonical_json_sha256(plan), "local_payload_sha256": canonical_json_sha256(local_payload),
              "native_contract_sha256": native_contract_sha256(native_contract)}
    by_name = {record["name"]: record for record in records}
    account_fields = set(native_contract["account_fields"])
    proxy_fields = set(native_contract["proxy_fields"])
    calibration_fields = set(native_contract["calibration_fields"])
    native_proxies, proxy_keys = [], set()
    for proxy in proxies:
        if (not isinstance(proxy, dict) or set(proxy) - proxy_fields
                or not isinstance(proxy.get("proxy_key"), str) or not proxy["proxy_key"] or proxy["proxy_key"] in proxy_keys
                or type(proxy.get("port")) is not int or not 0 < proxy["port"] <= 65535):
            raise NativeExportError("native_proxy_invalid")
        _validate_native_values(proxy, native_contract["serialization_fields"]["proxy"])
        native_proxies.append(copy.deepcopy(proxy))
        proxy_keys.add(proxy["proxy_key"])
    proxies_by_key = {proxy["proxy_key"]: proxy for proxy in native_proxies}
    native_accounts, calibration_accounts = [], []
    for original in accounts:
        if set(original) - account_fields - calibration_fields:
            raise NativeExportError("native_account_unknown_field")
        _validate_native_values(original, native_contract["serialization_fields"]["account"])
        _validate_native_values(original, native_contract["calibration_write_fields"])
        credential_roles = native_contract["account_scope"].get(original.get("platform"), {}).get(original.get("type"))
        if (not credential_roles
                or not isinstance(original.get("credentials"), dict) or not original["credentials"]
                or type(original.get("concurrency")) is not int or original["concurrency"] <= 0
                or type(original.get("priority")) is not int
                or type(original.get("auto_pause_on_expired")) is not bool):
            raise NativeExportError("native_account_invalid")
        extra = original.get("extra") or {}
        if not isinstance(extra, dict) or STAGING_MARKER_KEY in extra:
            raise NativeExportError("native_staging_marker_collision")
        proxy_key = original.get("proxy_key")
        if ((proxy_key is not None and proxy_key not in proxy_keys)
                or (original.get("proxy_id") is not None and not proxy_key)):
            raise NativeExportError("native_proxy_reference_unresolved")
        source_proxy = by_name[original["name"]].get("proxy_url")
        if source_proxy and str(source_proxy).strip().lower() not in ("direct", "none"):
            import proxy_contract
            expected_proxy = (plan.get("proxies") or {}).get(source_proxy)
            if (proxy_key not in proxies_by_key or not expected_proxy
                    or not proxy_contract.same_transport(proxies_by_key[proxy_key], expected_proxy)):
                raise NativeExportError("native_source_proxy_binding_mismatch")
        elif proxy_key is not None:
            raise NativeExportError("native_source_proxy_binding_mismatch")
        group_ref = by_name[original["name"]].get("group")
        if not isinstance(group_ref, str) or group_ref not in (plan.get("groups") or {}):
            raise NativeExportError("native_group_reference_unresolved")
        record = by_name[original["name"]]
        for field in ("platform", "type"):
            if field in record and record[field] != original[field]:
                raise NativeExportError("native_source_account_mismatch")
        for field in ("api_key", "base_url"):
            if field in record and record[field] != original["credentials"].get(credential_roles[field]):
                raise NativeExportError("native_source_account_mismatch")
        if ("_conversion_model_mapping" in record
                and record["_conversion_model_mapping"] != original["credentials"].get(credential_roles["model_mapping"])):
            raise NativeExportError("native_source_model_mapping_mismatch")
        expiry = original.get("expires_at")
        if expiry is not None and type(expiry) is not int:
            raise NativeExportError("native_expiry_invalid")
        native = {key: copy.deepcopy(value) for key, value in original.items() if key in account_fields}
        # Native proxy import uses a lossy transport key and may mutate shared
        # proxy status. Staging has no proxy; calibration uses prepared IDs.
        native.pop("proxy_key", None)
        native["extra"] = copy.deepcopy(extra)
        native["extra"][STAGING_MARKER_KEY] = copy.deepcopy(marker)
        native.update(expires_at=1, auto_pause_on_expired=True)
        prepare, release = copy.deepcopy(original), copy.deepcopy(original)
        prepare["extra"] = copy.deepcopy(native["extra"])
        prepare.update(expires_at=1, auto_pause_on_expired=True)
        release.update(expires_at=expiry if expiry is not None and expiry > 0 else 0)
        for item in (prepare, release):
            item.setdefault("status", "active")
            item.setdefault("schedulable", True)
        release["extra"] = copy.deepcopy(extra)
        # A web file has no observed target group IDs. Recompute after the
        # final projection/flags, while retaining unresolved group obligations.
        try:
            for item in (native, prepare, release):
                tool.finalize_response_account(record, item, plan["config"])
        except ValueError as error:
            raise NativeExportError(str(error)) from None
        native_accounts.append(native)
        calibration_accounts.append({"name": original["name"], "group_ref": group_ref,
                                     "prepare_dto": prepare, "release_dto": release})
    if {item["release_dto"].get("proxy_key") for item in calibration_accounts
            if item["release_dto"].get("proxy_key") is not None} != proxy_keys:
        raise NativeExportError("native_proxy_unused_definition")
    native_data = {"type": native_contract["data_type"], "version": native_contract["data_version"], "exported_at": exported_at,
                   "proxies": [], "accounts": native_accounts}
    native_sha = canonical_json_sha256(native_data)
    bundle = {"type": "cpa2sub2api-native-import-calibration", "version": 1,
              "requires_post_import_calibration": True, "native_export_sha256": native_sha,
              "source_sha256": source_sha, "generation_id": generation_id,
              "marker_key": STAGING_MARKER_KEY, "marker": copy.deepcopy(marker),
              "native_data": copy.deepcopy(native_data), "native_contract": copy.deepcopy(native_contract),
              "plan": copy.deepcopy(plan), "local_payload": copy.deepcopy(local_payload),
              "cpa_config_snapshot": source_text, "calibration_accounts": calibration_accounts}
    return {"native_data": native_data, "calibration_payload": bundle,
            "receipt": {"native_account_count": len(accounts), "native_proxy_count": 0,
                        "calibration_proxy_count": len(proxies), "proxy_binding_mode": "post_import_positive_id",
                        "native_web_import_format": True, "requires_post_import_calibration": True,
                        "all_accounts_expiry_protected": True, "native_export_sha256": native_sha,
                        "source_sha256": source_sha, "generation_id": generation_id}}


def validate_calibration_payload(bundle):
    if not isinstance(bundle, dict):
        raise NativeExportError("native_calibration_invalid")
    try:
        rebuilt = build_native_exports(bundle["plan"], bundle["local_payload"], bundle["native_contract"],
                                       bundle["cpa_config_snapshot"], generation_id=bundle["generation_id"],
                                       exported_at=bundle["native_data"]["exported_at"])["calibration_payload"]
    except (KeyError, TypeError):
        raise NativeExportError("native_calibration_invalid") from None
    if canonical_json_sha256(bundle) != canonical_json_sha256(rebuilt):
        raise NativeExportError("native_calibration_binding_mismatch")
    return copy.deepcopy(rebuilt)
