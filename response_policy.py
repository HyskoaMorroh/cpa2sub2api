"""Source-bound model response policy without native field or function tables."""
from __future__ import annotations

import copy
from pathlib import Path
import re

import dynamic_source_contract as d
import native_option_roles as syntax
from source_compatibility import _end


def _parameters(row):
    header = row["header"]
    cursor = _end(header, 1) + 1 if header[1:2] == ("(",) else 1
    start = cursor + 1
    if header[start:start + 1] != ("(",):
        return []
    stop = _end(header, start)
    parts, current, cursor = [], [], start + 1
    while cursor <= stop:
        token = header[cursor] if cursor < stop else ","
        if token in ("(", "[", "{"):
            last = _end(header, cursor)
            current.extend(header[cursor:last + 1])
            cursor = last + 1
            continue
        if token == ",":
            parts.append(current)
            current = []
        else:
            current.append(token)
        cursor += 1
    names, pending = [], []
    for part in parts:
        if not part:
            continue
        pending.append(part[0])
        if len(part) > 1:
            names.extend(pending)
            pending = []
    return names


def _body(row):
    return " ".join(row["body"])


def _data_parameters(row):
    header = row["header"]
    start = header.index(row["name"]) + 1
    returns = header[_end(header, start) + 1:]
    return {name for name, typ in syntax._parameters(row)
            if typ == "[]byte" or typ == "string" and returns == ("string",)}


def _if_regions(row):
    tokens = row["body"]
    for start, token in enumerate(tokens):
        if token != "if":
            continue
        cursor = start + 1
        while cursor < len(tokens) and tokens[cursor] != "{":
            if tokens[cursor] in ("(", "["):
                cursor = _end(tokens, cursor)
            cursor += 1
        if cursor < len(tokens):
            yield tuple(tokens[start + 1:cursor]), cursor, _end(tokens, cursor)


def _plain_expression(tokens):
    tokens = tuple(tokens)
    while tokens[:1] == ("(",) and _end(tokens, 0) == len(tokens) - 1:
        tokens = tokens[1:-1]
    return tokens


def _pure_boolean(tokens, aliases=None):
    """Finite, side-effect-free grammar; unsupported expressions stay unknown."""
    tokens = _plain_expression(tokens)
    if not tokens:
        raise ValueError("empty boolean expression")
    for separator, kind in (("||", "or"), ("&&", "and")):
        parts = syntax._split(tokens, separator)
        if len(parts) > 1:
            return (kind, tuple(_pure_boolean(part, aliases) for part in parts))
    if tokens[0] == "!":
        return ("not", _pure_boolean(tokens[1:], aliases))
    if tokens in (("true",), ("false",)):
        return ("constant", tokens == ("true",))
    selector = r"[^\W\d]\w*(?:\.[^\W\d]\w*)*"
    value = selector + r'|nil|"(?:[^"\\]|\\.)*"|`[^`]*`'
    joined = "".join(tokens)
    if re.fullmatch(selector, joined):
        return (aliases or {}).get(tokens, ("atom", tokens))
    comparison = re.fullmatch("(" + selector + ")([!=]=)(" + value + ")", joined)
    if not comparison:
        raise ValueError("boolean expression has an unsupported atom or call")
    if comparison[3] in ("true", "false"):
        base_tokens = tuple(part for index, part in enumerate(comparison[1].split(".")) for part in ((".", part) if index else (part,)))
        base = (aliases or {}).get(base_tokens, ("atom", base_tokens))
        positive = (comparison[2] == "==") == (comparison[3] == "true")
        return base if positive else ("not", base)
    return ("atom", tokens)


def _boolean_atoms(tree):
    if tree[0] == "atom":
        return {tree[1]}
    if tree[0] == "constant":
        return set()
    if tree[0] == "not":
        return _boolean_atoms(tree[1])
    return set().union(*(_boolean_atoms(item) for item in tree[1]))


def _boolean_value(tree, values):
    if tree[0] == "atom":
        return values[tree[1]]
    if tree[0] == "constant":
        return tree[1]
    if tree[0] == "not":
        return not _boolean_value(tree[1], values)
    evaluated = (_boolean_value(item, values) for item in tree[1])
    return all(evaluated) if tree[0] == "and" else any(evaluated)


def _boolean_guarantee(tree, atom, value, expected):
    atoms = sorted(_boolean_atoms(tree) | {atom})
    if len(atoms) > 8 or atom not in _boolean_atoms(tree):
        return False
    for bits in range(1 << len(atoms)):
        values = {item: bool(bits & (1 << index)) for index, item in enumerate(atoms)}
        if values[atom] == value and _boolean_value(tree, values) != expected:
            return False
    return True


def _stable_identifier(row, name, allowed_writes=(), allowed_methods=()):
    """Reject rebinding and reference/method exposure of a proved value."""
    tokens = row["body"]
    operations = {"=", ":=", "+=", "-=", "*=", "/=", "%=", "++", "--", "&=", "|=", "^="}
    for index, token in enumerate(tokens):
        if token != name:
            continue
        if index and tokens[index - 1] == "&":
            return False
        cursor = index + 1
        while cursor + 1 < len(tokens) and tokens[cursor] == ".":
            cursor += 2
        if cursor < len(tokens) and tokens[cursor] == "(" and "".join(tokens[index:cursor]) not in allowed_methods:
            return False
        if cursor < len(tokens) and tokens[cursor] in operations and cursor not in allowed_writes:
            return False
    writes = [item for item in _assignments(row) if name in item["names"]]
    return all(item["position"] in allowed_writes for item in writes)


def _binding_scope_reaches(row, binding, use):
    return all(start < use < _end(row["body"], start) for start, token in enumerate(row["body"])
               if token == "{" and start < binding < _end(row["body"], start))


def _guarded_use_reachable(row, position):
    tokens = row["body"]
    for index, token in enumerate(tokens):
        if index >= position:
            break
        if token in ("return", "goto", "break", "continue") and _binding_scope_reaches(row, index, position):
            return False
        if token not in ("for", "switch", "select"):
            continue
        cursor = index + 1
        while cursor < len(tokens) and tokens[cursor] != "{":
            if tokens[cursor] in ("(", "["):
                cursor = _end(tokens, cursor)
            cursor += 1
        if cursor >= len(tokens):
            return False
        if cursor < position < _end(tokens, cursor):
            return False
    return True


def _assertion_guard(condition):
    """Bind Go's ok only to a literal field's checked string/map assertion."""
    if ";" not in condition:
        return None
    separator = condition.index(";")
    init = condition[:separator]
    if len(init) < 10 or init[1] != "," or init[3] != ":=":
        return None
    value, ok, bag = init[0], init[2], init[4]
    if (not all(re.fullmatch(r"\w+", item) for item in (value, ok, bag))
            or init[5] != "[" or d._request_literal(init[6]) is None or init[7:10] != ("]", ".", "(")):
        return None
    if init[10:] not in (("string", ")"), ("map", "[", "string", "]", "any", ")")):
        return None
    return ok, value, tuple(condition[separator + 1:])


def _positive_relation_guard(row, position, left, operator, right, allowed_relations=()):
    if not _guarded_use_reachable(row, position):
        return False
    target = tuple(part for index, part in enumerate(left.split(".")) for part in ((".", part) if index else (part,))) + (operator, right)
    allowed = {target, *allowed_relations}
    aliases = {}
    for item in _assignments(row):
        if len(item["names"]) != 1 or item["position"] >= position:
            continue
        name = item["names"][0]
        expression = _plain_expression(item["expression"])
        if (expression in allowed and _binding_scope_reaches(row, item["position"], position)
                and _stable_identifier(row, name, (item["position"],))):
            aliases[(name,)] = ("atom", expression)
    trees, asserted = [], set()
    try:
        for condition, start, stop in _if_regions(row):
            if not start < position < stop:
                continue
            if ";" in condition:
                assertion = _assertion_guard(condition)
                if assertion is None:
                    return False
                ok, value, condition = assertion
                # These names are local to this if initializer. Later writes
                # inside its body invalidate the comparison and its ok value.
                nested_initializers = {item["position"] for nested, nested_start, nested_stop in _if_regions(row)
                    if start < nested_start < nested_stop < stop and _assertion_guard(nested) is not None
                    for item in _assignments(row) if nested_start - len(nested) <= item["position"] < nested_start}
                if any(start < item["position"] < stop and item["position"] not in nested_initializers
                       and (ok in item["names"] or value in item["names"]) for item in _assignments(row)):
                    return False
                assertion_atom = ("assertion", str(start), ok)
                asserted.add(assertion_atom)
                local_aliases = dict(aliases)
                local_aliases[(ok,)] = ("atom", assertion_atom)
            else:
                local_aliases = aliases
            trees.append(_pure_boolean(condition, local_aliases))
        tree = ("and", tuple(trees))
        atoms = _boolean_atoms(tree)
        if target not in atoms or not atoms <= allowed | asserted or len(atoms) > 8:
            return False
        # Positive comparisons and checked type assertions are the complete
        # conditions. Extra false/unknown conditions cannot certify a rewrite.
        for bits in range(1 << len(atoms)):
            values = {item: bool(bits & (1 << index)) for index, item in enumerate(sorted(atoms))}
            if _boolean_value(tree, values) != all(values.values()):
                return False
        return True
    except (ValueError, IndexError, d.ContractError):
        return False


def derive_source_force_contract(texts, derived, source_contract_id=None):
    """Bind effective force flags to declared getters and guarded consumers.

    False means no *forced* rewrite. Other request/response effects remain
    separate obligations; this does not infer them from false metadata.
    """
    inventory, errors = d._request_source_inventory(texts)
    functions = [dict(row, path=path, directory=str(Path(path).parent).replace("\\", "/"))
                 for path, declarations in inventory.items() for row in declarations.values() if row["kind"] == "func"]
    declarations = {}
    members = {}
    from native_enum_roles import _members
    for directory in {row["directory"] for row in functions}:
        selected = {}
        for path, rows in inventory.items():
            if str(Path(path).parent).replace("\\", "/") != directory:
                continue
            # go_structs reads one tagged field per line. The Go lexer has
            # already distinguished field separators from text inside tags.
            declarations_text = [" ".join("\n" if token == ";" else token for token in row["tokens"]) for row in rows.values()
                                 if row["kind"] == "type" and row["name"] in derived.get("model_response_mapping", {}).get("flag_fields", {})]
            if declarations_text:
                selected[path] = "package source\n" + "\n".join(declarations_text)
        try:
            tagged = d.go_structs(selected, preferred_tag="yaml") if selected else {}
        except (ValueError, IndexError, d.ContractError) as error:
            tagged = {}
            errors.append({"directory": directory, "reason": "source_force_tagged_schema_unverified", "detail": str(error)})
        declarations[directory] = {name.rsplit(".", 1)[-1]: fields for name, fields in tagged.items()}
        members[directory] = {row["name"]: _members(row) for path, rows in inventory.items()
            if str(Path(path).parent).replace("\\", "/") == directory for row in rows.values() if row["kind"] == "type"}
    roles = {}
    for model, flag in derived.get("model_response_mapping", {}).get("flag_fields", {}).items():
        info = derived.get("structs", {}).get(model, {}).get(flag, {})
        field = info.get("source_field")
        getters = [row for row in functions if row.get("receiver", "").lstrip("*") == model
                   and info.get("type") == "bool" and isinstance(field, str)
                   and declarations[row["directory"]].get(model, {}).get(flag, {}).get("source_field") == field
                   and declarations[row["directory"]].get(model, {}).get(flag, {}).get("type") == "bool"
                   and re.fullmatch(r"return\s+" + re.escape(row.get("receiver_name") or "") + r"\s*\.\s*" + re.escape(field) + r"\s*;?", _body(row).strip())]
        if len(getters) != 1:
            roles[model] = {"verified": False, "reason": "source_force_flag_getter_unverified"}
            continue
        getter = getters[0]
        carriers = set()
        for row in functions:
            if row["directory"] != getter["directory"]:
                continue
            parameter_types = dict(syntax._parameters(row))
            if model not in parameter_types.values():
                continue
            header = row["header"]
            start = _end(header, 1) + 2 if header[1:2] == ("(",) else 2
            if header[start:start + 1] != ("(",):
                continue
            returns = header[_end(header, start) + 1:]
            if len(returns) != 1:
                continue
            literals = []
            for values, _ in _return_values(row):
                if len(values) != 1:
                    literals = []
                    break
                value = values[0]
                if value[:2] != (returns[0], "{") or _end(value, 1) != len(value) - 1:
                    literals = []
                    break
                fields = {}
                for part in syntax._split(value[2:-1]):
                    if not part:
                        continue
                    if len(part) < 3 or part[1] != ":" or part[0] in fields:
                        fields = {}
                        break
                    fields[part[0]] = tuple(part[2:])
                literals.append(fields)
            if not literals or any(not fields for fields in literals):
                continue
            for slot, typ in members[row["directory"]].get(returns[0], {}).items():
                if typ != "bool":
                    continue
                for receiver, receiver_type in parameter_types.items():
                    expected = (receiver, ".", getter["name"], "(", ")")
                    if (receiver_type == model and list(parameter_types.values()).count(model) == 1
                            and all(fields.get(slot) == expected for fields in literals)
                            and _stable_identifier(row, receiver, allowed_methods=(receiver + "." + getter["name"],))):
                        carriers.add((row["directory"], slot, returns[0]))
        guards, streams, unresolved_consumers = [], [], []
        for directory, slot, carrier_type in carriers:
            for row in functions:
                if row["directory"] != directory:
                    continue
                declared = syntax._parameters(row)
                carrier_pattern = r"\b" + re.escape(carrier_type) + r"\b"
                if (re.search(carrier_pattern, row.get("receiver", ""))
                        or any(re.search(carrier_pattern, typ) and typ != carrier_type for _, typ in declared)):
                    unresolved_consumers.append(row["name"])
                    continue
                parameters = {name for name, typ in declared if typ == carrier_type}
                if not parameters:
                    continue
                if len(parameters) != 1 or not all(_stable_identifier(row, name) for name in parameters):
                    unresolved_consumers.append(row["name"])
                    continue
                regions = list(_if_regions(row))
                early_guard = False
                if row["body"][:1] == ("if",) and regions:
                    condition, start, stop = regions[0]
                    if tuple(token for token in row["body"][start + 1:stop] if token != ";") == ("return",):
                        try:
                            early_guard = any(_boolean_guarantee(_pure_boolean(condition), (name, ".", slot), False, True) for name in parameters)
                        except (ValueError, IndexError, d.ContractError):
                            pass
                if early_guard:
                    guards.append({"source_file": row["path"], "consumer": row["name"], "carrier_field": slot})
                    continue
                guarded = []
                for condition, start, stop in regions:
                    try:
                        if any(_boolean_guarantee(_pure_boolean(condition), (name, ".", slot), False, False) for name in parameters):
                            guarded.append((start, stop))
                    except (ValueError, IndexError, d.ContractError):
                        pass
                calls = _positioned_calls(row)
                writes = [index for index, token in enumerate(row["body"]) if token in ("=", ":=", "+=", "-=", "++", "--")]
                effects = [call["start"] for call in calls] + writes
                if effects and not all(any(start < position < stop for start, stop in guarded) for position in effects):
                    unresolved_consumers.append(row["name"])
                    continue
                if calls and guarded:
                    streams.append({"source_file": row["path"], "consumer": row["name"], "carrier_field": slot})
        roles[model] = {"verified": bool(guards and streams and not unresolved_consumers), "source_flag": flag, "source_field": field,
                        "getter": getter["name"], "getter_source_file": getter["path"],
                        "false_effect": "no_forced_response_model_rewrite", "json_guards": guards,
                        "stream_constructor_guards": streams, "unresolved_consumers": sorted(set(unresolved_consumers))}
    result = {"format": "source-force-response-policy/1", "verified": not errors and any(row.get("verified") for row in roles.values()),
              "models": roles, "source_contract_id": source_contract_id, "errors": errors,
              "scope": "effective force flag getter and consumer guards; not complete request/response equivalence"}
    result["proof_sha256"] = d._digest(d._canonical(result))
    return result


def _calls(row):
    return d._request_calls(row["body"])


def _positioned_calls(row):
    """Keep byte-value use positions so later assignments cannot authorize it."""
    tokens = row["body"]
    result = []
    for index, token in enumerate(tokens):
        if token != "(" or index == 0 or not re.fullmatch(r"\w+", tokens[index - 1]):
            continue
        stop = _end(tokens, index)
        start = index - 1
        while start >= 2 and tokens[start - 1] == "." and re.fullmatch(r"\w+", tokens[start - 2]):
            start -= 2
        matches = d._request_calls(tokens[start:stop + 1])
        if matches:
            result.append(dict(matches[0], start=start, stop=stop))
    return result


def _assignments(row):
    tokens = row["body"]
    result, depth = [], 0
    for index, token in enumerate(tokens):
        if token == "{":
            depth += 1
        elif token == "}":
            depth -= 1
        elif token in ("=", ":="):
            start = index - 1
            while start >= 0 and (re.fullmatch(r"\w+", tokens[start]) or tokens[start] == ","):
                start -= 1
            left = tokens[start + 1:index]
            if not left or start >= 0 and tokens[start] in (".", "]"):
                continue
            # Control keywords are not assignment destinations.
            names = [value for value in left if re.fullmatch(r"\w+", value) and value not in ("if", "var")]
            cursor = index + 1
            while cursor < len(tokens) and tokens[cursor] not in (";", "}"):
                if tokens[cursor] in ("(", "[", "{"):
                    cursor = _end(tokens, cursor)
                cursor += 1
            result.append({"names": names, "expression": tuple(tokens[index + 1:cursor]), "position": index, "depth": depth})
    return result


def _call_assignment(row, call):
    target = call["callee"] + "(" + ",".join("".join(value) for value in call["arguments"]) + ")"
    return [assignment for assignment in _assignments(row) if "".join(assignment["expression"]) == target]


def _setter_result_returned(row, call, *, allow_error_returns=False):
    """A setter that is ignored cannot prove emitted response behavior."""
    for assignment in _call_assignment(row, call):
        if not assignment["names"]:
            continue
        value = assignment["names"][0]
        writes = [item for item in _assignments(row) if value in item["names"]]
        touched = any(other["start"] > assignment["position"] and other["callee"] != call["callee"]
            and any(argument == (value,) for argument in other["arguments"])
            and other["callee"] not in ("len", "cap", "string") for other in _positioned_calls(row))
        returns = _return_values(row)
        if (len(writes) == 1 and not touched
                and all(parts[0] in {(value,), *((name,) for name in _data_parameters(row))}
                    or allow_error_returns and len(parts) > 1 and parts[0] == ("nil",) and parts[1] != ("nil",)
                    for parts, _ in returns)
                and any(parts[0] == (value,) and position > assignment["position"]
                    and _binding_scope_reaches(row, assignment["position"], position)
                    and _guarded_use_reachable(row, position) for parts, position in returns)):
            return True
    return False


def _return_values(row):
    tokens = row["body"]
    values = []
    for index, token in enumerate(tokens):
        if token != "return":
            continue
        parts, current, cursor = [], [], index + 1
        while cursor < len(tokens) and tokens[cursor] not in (";", "}"):
            if tokens[cursor] in ("(", "[", "{"):
                last = _end(tokens, cursor)
                current.extend(tokens[cursor:last + 1])
                cursor = last + 1
                continue
            if tokens[cursor] == ",":
                parts.append(tuple(current))
                current = []
            else:
                current.append(tokens[cursor])
            cursor += 1
        if current:
            parts.append(tuple(current))
        if parts:
            values.append((parts, index))
    return values


def _arg(call, index):
    values = call.get("arguments", [])
    return "".join(values[index]) if 0 <= index < len(values) else None


def derive_native_contract(texts, native, source_contract_id=None):
    """Prove ordinary alias restoration and the passthrough model-field path.

    Full response bytes are never declared equivalent: the native tool-name
    restorer performs byte substitutions, checked against each configured model.
    """
    result = {"verified": False, "by_platform": {}, "source_files": [], "reasons": []}
    inventory, _ = d._request_source_inventory(texts)
    rows = []
    methods = {}
    for path, declarations in inventory.items():
        for declaration in declarations.values():
            if declaration["kind"] != "func":
                continue
            row = dict(declaration, path=path, directory=str(Path(path).parent).replace("\\", "/"))
            rows.append(row)
            methods.setdefault((row["directory"], row["receiver"], row["name"]), []).append(row)
    auth = native.get("anthropic_auth", {})
    passthrough = native.get("passthrough", {}).get("anthropic", {})
    platform, account_type = auth.get("platform"), auth.get("account_type")
    gate = passthrough.get("gate_source")
    keys = passthrough.get("extra_keys")
    if (not all(isinstance(value, str) and value for value in (platform, account_type, gate))
            or passthrough.get("preserves_model_mapping") is not True
            or not isinstance(keys, list) or not keys or any(not isinstance(key, str) or not key for key in keys)):
        return dict(result, reasons=["native_response_passthrough_configuration_roles_unverified"])
    used = set(passthrough.get("model_mapping_source_files", []))
    def method(row, name):
        choices = methods.get((row["directory"], row["receiver"], name), [])
        return choices[0] if len(choices) == 1 else None
    def local_call(row, call):
        callee = call["callee"].split(".")
        if len(callee) == 2 and callee[0] == row["receiver_name"]:
            return method(row, callee[1])
        return None
    def function(row, name):
        choices = methods.get((row["directory"], "", name), [])
        return choices[0] if len(choices) == 1 else None
    def receiver_call(row, call):
        target = local_call(row, call)
        if target is not None:
            return target
        parts = call["callee"].split(".")
        if len(parts) != 2:
            return None
        constructors = [full_call(item["expression"]) for item in _assignments(row)
                        if parts[0] in item["names"]]
        classes = set()
        for constructor in constructors:
            if constructor is None:
                return None
            factory = function(row, constructor["callee"])
            if factory is None:
                return None
            header = factory["header"]
            start = header.index(factory["name"]) + 1
            returns = header[_end(header, start) + 1:]
            if len(returns) != 2 or returns[0] != "*" or not re.fullmatch(r"\w+", returns[1]):
                return None
            classes.add(returns[1])
            used.add(factory["path"])
        if len(classes) != 1:
            return None
        choices = methods.get((row["directory"], next(iter(classes)), parts[1]), [])
        return choices[0] if len(choices) == 1 else None
    imports = {}
    for path, declarations in inventory.items():
        for declaration in declarations.values():
            if declaration["kind"] != "import":
                continue
            tokens = declaration["tokens"]
            for index, token in enumerate(tokens):
                package = d._request_literal(token)
                if not isinstance(package, str):
                    continue
                alias = tokens[index - 1] if index and re.fullmatch(r"\w+", tokens[index - 1]) and tokens[index - 1] != "import" else package.rsplit("/", 1)[-1]
                imports[path, alias] = package
    def imported(row, call, package, names):
        parts = call["callee"].split(".")
        if len(parts) != 2 or imports.get((row["path"], parts[0])) != package or parts[1] not in names:
            return False
        shadows = set(_parameters(row)) | {row["receiver_name"]}
        shadows.update(name for item in _assignments(row) for name in item["names"])
        return parts[0] not in shadows
    def reads_request_context(row, seen=()):
        identity = (row["path"], row["name"])
        if identity in seen or len(seen) > 16:
            return False
        parameters = {name for name, typ in syntax._parameters(row) if typ.endswith(".Context")
                      and imports.get((row["path"], typ.split(".")[0])) == "context"}
        for call in _calls(row):
            if call["callee"] in {name + ".Value" for name in parameters}:
                return True
            target = function(row, call["callee"])
            if target is not None and reads_request_context(target, seen + (identity,)):
                used.add(target["path"])
                return True
        return False

    def borrowed(expression, aliases, row):
        expression = tuple(expression)
        call = full_call(expression)
        if call and call["callee"] == "string":
            return False  # Go's byte-to-string conversion does not expose mutable bytes.
        if call:
            target = function(row, call["callee"])
            if target is not None:
                header = target["header"]
                start = header.index(target["name"]) + 1
                if header[_end(header, start) + 1:] == ("string",):
                    # The nested call is checked separately for input writes;
                    # its returned Go string does not expose mutable bytes.
                    return False
            return any(borrowed(argument, aliases, row) for argument in call["arguments"])
        return bool(set(expression) & aliases)
    def readonly_uses(row, names, before, after=0, seen=()):
        """Reject writes/exposures of the byte values that reach a response.

        Package helpers are checked by their actual declaration, recursively.
        The small primitive table binds complete imported APIs, not suffixes.
        """
        identity = (row["path"], row["name"], tuple(sorted(names)))
        if identity in seen or len(seen) > 16:
            raise d.ContractError("native response byte readonly cycle is unverified")
        seen = seen + (identity,)
        aliases = set(names)
        assignments = [item for item in _assignments(row) if after <= item["position"] < before]
        for item in assignments:
            expression = tuple(item["expression"])
            # Plain aliases, slices and byte assertions keep the backing bytes.
            if expression and expression[0] in aliases and (len(expression) == 1 or expression[1] in ("[", ".")):
                aliases.update(item["names"])
        body = " ".join(row["body"][after:before])
        for name in aliases:
            if re.search(r"\b" + re.escape(name) + r"\s*(?:\[[^]]*\]\s*)+\s*(?:=|\+=|-=|\+\+|--)", body):
                raise d.ContractError("native response byte index or slice mutation is unverified")
        for call in _positioned_calls(row):
            if not after <= call["start"] < before:
                continue
            error_return = False
            for values, position in _return_values(row):
                if not (position < call["start"] and len(values) > 1 and values[0] == ("nil",)
                        and values[1] != ("nil",)):
                    continue
                # This complete return exits the function instead of reaching
                # the later response sink. Error handling is not an exposure
                # on the successful emitted-byte path.
                end = position + 1 + sum(len(value) for value in values) + len(values) - 1
                if call["start"] < end:
                    error_return = True
                    break
            if error_return:
                continue
            slots = [index for index, argument in enumerate(call["arguments"]) if borrowed(argument, aliases, row)]
            if not slots:
                continue
            if call["callee"] in ("string", "len", "cap") and function(row, call["callee"]) is None:
                continue
            if any(imported(row, call, package, names) for package, names in (
                    ("encoding/json", {"Unmarshal"}),
                    ("github.com/tidwall/gjson", {"GetBytes", "ParseBytes", "ValidBytes"}),
                    ("github.com/tidwall/sjson", {"SetBytes", "SetRawBytes", "DeleteBytes"}),
                    ("strings", {"HasPrefix", "HasSuffix", "TrimSpace", "TrimPrefix", "TrimSuffix", "TrimLeft", "TrimRight", "Contains", "ContainsAny", "ReplaceAll", "Replace"}),
                    ("bytes", {"Contains", "ContainsAny", "ReplaceAll"}))):
                used.add(row["path"])
                continue
            target = receiver_call(row, call) or function(row, call["callee"])
            if target is None:
                raise d.ContractError("native response byte exposure callee is unverified")
            params = _parameters(target)
            if any(index >= len(params) for index in slots):
                raise d.ContractError("native response byte exposure argument is unverified")
            used.add(target["path"])
            readonly_uses(target, {params[index] for index in slots}, len(target["body"]), seen=seen)
    def raw_reader(row, seen=()):
        identity = (row["directory"], row["receiver"], row["name"])
        if identity in seen or len(seen) > 10:
            return False
        for call in _calls(row):
            if not _setter_result_returned(row, call, allow_error_returns=True):
                continue
            if imported(row, call, "io", {"ReadAll"}):
                used.add(row["path"])
                return True
            target = function(row, call["callee"])
            if target is not None and raw_reader(target, seen + (identity,)):
                used.add(row["path"])
                return True
        return False
    def full_call(expression):
        expression = tuple(expression)
        if expression and expression[0] == "(" and _end(expression, 0) == len(expression) - 1:
            return full_call(expression[1:-1])
        if expression[:3] == ("[", "]", "byte") and expression[3:4] == ("(",) and _end(expression, 3) == len(expression) - 1:
            return {"callee": "[]byte", "arguments": [expression[4:-1]]}
        calls = d._request_calls(expression)
        if not calls:
            return None
        call = calls[0]
        target = call["callee"] + "(" + ",".join("".join(value) for value in call["arguments"]) + ")"
        return call if "".join(expression) == target else None
    def depth_at(row, before):
        return sum(1 if token == "{" else -1 if token == "}" else 0 for token in row["body"][:before])
    def output_chain(row, expression, before, wanted=None, seen=(), protected=(), parameter_roots=()):
        """Walk finite output expressions and every possible prior byte write.

        Conditional writes since the last enclosing assignment are all checked;
        a later branch cannot hide an unknown earlier model transformation.
        """
        expression = tuple(expression)
        identity = (row["path"], row.get("receiver"), row["name"], tuple(expression), before)
        if identity in seen or len(seen) > 40:
            raise d.ContractError("native response output value cycle is unverified")
        seen = seen + (identity,)
        if len(expression) == 1 and (literal := d._request_literal(expression[0])) is not None:
            if isinstance(literal, str) and all(not line.strip() or line.startswith(":") for line in literal.splitlines()):
                return set(), set()
            raise d.ContractError("native response generated output payload is unverified")
        if len(expression) > 2 and expression[1] == "+" and d._request_literal(expression[0]) in ("data:", "data: "):
            return output_chain(row, expression[2:], before, wanted, seen, protected, parameter_roots)
        if len(expression) == 1 and re.fullmatch(r"\w+", expression[0]):
            name = expression[0]
            assignments = [item for item in _assignments(row) if name in item["names"] and item["position"] < before]
            enclosing = [index for index, item in enumerate(assignments) if item["depth"] <= depth_at(row, before)]
            if not assignments:
                if name in parameter_roots:
                    readonly_uses(row, {name}, before)
                    return set(), {"parameter:" + name}
                raise d.ContractError("native response output origin is unverified")
            assignments = assignments[enclosing[-1]:] if enclosing else assignments
            readonly_uses(row, {name}, before, min(item["position"] for item in assignments))
            transforms, origins = set(), set()
            for item in assignments:
                if item["names"].index(name) != 0:
                    raise d.ContractError("native response output tuple slot is unverified")
                found, roots = output_chain(row, item["expression"], item["position"], wanted, seen, protected, parameter_roots)
                transforms.update(found)
                origins.update(roots)
            return transforms, origins
        call = full_call(expression)
        if call is not None:
            if wanted is not None and call["callee"] == wanted["callee"] and call["arguments"] == wanted["arguments"]:
                return set(), {"rewriter-result"}
            if call["callee"] in ("string", "[]byte") and len(call["arguments"]) == 1:
                return output_chain(row, call["arguments"][0], before, wanted, seen, protected, parameter_roots)
            if call["callee"].endswith((".SetBytes", ".SetRawBytes", ".DeleteBytes", ".Set", ".SetRaw", ".Delete")):
                path = d._request_literal(_arg(call, 1))
                if path is None or any(path == model or model.startswith(path + ".") for model in protected):
                    value = _arg(call, 2)
                    producers = [item for item in _assignments(row) if value in item["names"]]
                    for producer in producers:
                        origin = full_call(producer["expression"])
                        helper = function(row, origin["callee"]) if origin else None
                        if (helper is not None and _data_parameters(helper) and reads_request_context(helper)
                                and origin["arguments"] and d._request_literal(origin["arguments"][-1][0]) == ""):
                            raise d.ContractError("native response group context model restore is unverified")
                    raise d.ContractError("native response output JSON field mutation is unverified")
                if not imported(row, call, "github.com/tidwall/sjson", {"SetBytes", "SetRawBytes", "DeleteBytes", "Set", "SetRaw", "Delete"}):
                    raise d.ContractError("native response JSON operation namespace is unverified")
                return output_chain(row, call["arguments"][0], before, wanted, seen, protected, parameter_roots)
            if parameter_roots and any(imported(row, call, package, {"ReplaceAll"}) for package in ("strings", "bytes")):
                return output_chain(row, call["arguments"][0], before, wanted, seen, protected, parameter_roots)
            if call["callee"].endswith(".Text"):
                scanner = call["callee"].rsplit(".", 1)[0]
                for item in _assignments(row):
                    if scanner not in item["names"]:
                        continue
                    source = full_call(item["expression"])
                    if (source and source["callee"].endswith(".NewScanner")
                            and any(".Body" in "".join(arg) for arg in source["arguments"])
                            and re.search(re.escape(scanner) + r"\s*\.\s*Scan\s*\(", _body(row))):
                        return set(), {"upstream-scanner"}
            target = function(row, call["callee"])
            if target is not None and raw_reader(target):
                return set(), {"upstream-reader"}
            if target is None:
                raise d.ContractError("native response output operation is unverified")
            params = _parameters(target)
            data_slots = [index for index, name in enumerate(params) if name in _data_parameters(target)]
            if not data_slots:
                raise d.ContractError("native response output argument role is unverified")
            transforms, origins = {target["name"]}, set()
            for slot in data_slots:
                if slot >= len(call["arguments"]):
                    raise d.ContractError("native response output argument is unavailable")
                found, roots = output_chain(row, call["arguments"][slot], before, wanted, seen, protected, parameter_roots)
                transforms.update(found)
                origins.update(roots)
            return transforms, origins
        if len(expression) == 3 and expression[1] == ".":
            field = expression[2]
            if re.search(re.escape("".join(expression)) + r"\s*=", "".join(row["body"])):
                raise d.ContractError("native response queued field writes are unverified")
            values = []
            tokens = row["body"]
            for index, token in enumerate(tokens[:-1]):
                if token != field or tokens[index + 1] != ":":
                    continue
                stop = index + 2
                while stop < len(tokens) and tokens[stop] not in (",", "}"):
                    if tokens[stop] in ("(", "[", "{"):
                        stop = _end(tokens, stop)
                    stop += 1
                values.append((tokens[index + 2:stop], index))
            if not values:
                raise d.ContractError("native response queued output origin is unverified")
            transforms, origins = set(), set()
            for value, position in values:
                found, roots = output_chain(row, value, position, wanted, seen, protected, parameter_roots)
                transforms.update(found)
                origins.update(roots)
            return transforms, origins
        raise d.ContractError("native response output expression is unverified")
    def output_values(row):
        return [call for call in _positioned_calls(row) if call["callee"].endswith((".Data", ".WriteString"))]
    def result_emitted(row, wanted, protected):
        for output in output_values(row):
            try:
                _, origins = output_chain(row, output["arguments"][-1], output["start"], wanted, protected=protected)
            except d.ContractError:
                continue
            if "rewriter-result" in origins:
                return True
        return False
    def setter_condition(row, setter, path, target, call, original):
        """Only a full checked gjson wire comparison can guard the setter."""
        sites = [item for item in _positioned_calls(row)
                 if item["callee"] == setter["callee"] and item["arguments"] == setter["arguments"]]
        conditional = False
        for site in sites:
            if (not _guarded_use_reachable(row, site["start"])
                    or "return" in row["body"][:site["start"]]):
                return None
            guards = [condition for condition, start, stop in _if_regions(row) if start < site["start"] < stop]
            if not guards:
                continue
            if len(guards) != 1 or ";" not in guards[0]:
                return None
            condition = guards[0]
            separator = condition.index(";")
            init = condition[:separator]
            if len(init) < 3 or init[1] != ":=":
                return None
            name = init[0]
            getter = full_call(init[2:])
            if (getter is None or not imported(row, getter, "github.com/tidwall/gjson", {"GetBytes"})
                    or len(getter["arguments"]) != 2 or _arg(getter, 1) != setter["arguments"][1][0]
                    or getter["arguments"][0] != setter["arguments"][0]
                    or _arg(getter, 0) not in _data_parameters(row)):
                return None
            bindings = [item for item in _assignments(row) if name in item["names"]]
            if len(bindings) != 1 or not _stable_identifier(row, name, (bindings[0]["position"],), (name + ".Exists",)):
                return None
            expression = list(condition[separator + 1:])
            exists = (name, ".", "Exists", "(", ")")
            matches = [index for index in range(len(expression) - 4) if tuple(expression[index:index + 5]) == exists]
            if len(matches) != 1:
                return None
            index = matches[0]
            expression[index:index + 5] = ["exists"]
            parameters = _parameters(row)
            candidates = [parameter for slot, parameter in enumerate(parameters)
                          if parameter != target and _arg(call, slot) != original and parameter not in _data_parameters(row)]
            if len(candidates) != 1 or not _stable_identifier(row, candidates[0]):
                return None
            atoms = {("exists",), (name, ".", "Str", "==", candidates[0])}
            try:
                tree = _pure_boolean(expression)
                if _boolean_atoms(tree) != atoms:
                    return None
                for bits in range(4):
                    values = {atom: bool(bits & (1 << index)) for index, atom in enumerate(sorted(atoms))}
                    if _boolean_value(tree, values) != all(values.values()):
                        return None
            except (ValueError, IndexError, d.ContractError):
                return None
            conditional = True
        return conditional if sites else None
    ordinary = []
    for row in rows:
        body = _body(row)
        if not re.search(r"\.\s*" + re.escape(gate) + r"\s*\(\s*\)", body):
            continue
        for original, requested in re.findall(r"\b(\w+)\s*:=\s*(\w+)\s*;", body):
            original_writes = [item for item in _assignments(row) if original in item["names"]]
            if (len(original_writes) != 1 or original_writes[0]["expression"] != (requested,)
                    or not _stable_identifier(row, original, (original_writes[0]["position"],))):
                continue
            json_proofs, sse_proofs = [], []
            for call in _calls(row):
                handler = local_call(row, call)
                if handler is None:
                    continue
                params = _parameters(handler)
                original_slots = [index for index in range(len(params)) if _arg(call, index) == original]
                mapped_slots = [index for index in range(len(params)) if _arg(call, index) == requested]
                for oi in original_slots:
                    for mi in mapped_slots:
                        orig, mapped = params[oi], params[mi]
                        if not _stable_identifier(handler, orig) or not _stable_identifier(handler, mapped):
                            continue
                        hbody = _body(handler)
                        for inner in _calls(handler):
                            sites = [call["start"] for call in _positioned_calls(handler) if call["callee"] == inner["callee"] and call["arguments"] == inner["arguments"]]
                            if not any(_positive_relation_guard(handler, site, orig, "!=", mapped) for site in sites):
                                continue
                            helper = local_call(handler, inner)
                            if helper is None:
                                continue
                            hp = _parameters(helper)
                            for setter in _calls(helper):
                                if not imported(helper, setter, "github.com/tidwall/sjson", {"SetBytes"}) or len(setter["arguments"]) < 3:
                                    continue
                                path = d._request_literal(_arg(setter, 1))
                                target = _arg(setter, 2)
                                if path is None or target not in hp:
                                    continue
                                slot = hp.index(target)
                                if (_arg(inner, slot) == orig and _stable_identifier(helper, target)
                                        and _setter_result_returned(helper, setter)
                                        and result_emitted(handler, inner, (path,))):
                                    conditional = setter_condition(helper, setter, path, target, inner, orig)
                                    if conditional is not None:
                                        json_proofs.append({"paths": [path], "handler": handler, "helper": helper, "conditional_wire_match": conditional})
                        for bag, token in re.findall(r'\b(\w+)\s*\[\s*("[^\"]+")\s*\]\s*=\s*' + re.escape(orig) + r"\b", hbody):
                            field = d._request_literal(token)
                            nested = re.search(r"\b" + re.escape(bag) + r'\s*,\s*\w+\s*:=\s*\w+\s*\[\s*("[^\"]+")\s*\]\s*\.\s*\(\s*map', hbody)
                            if nested and field:
                                parent = d._request_literal(nested.group(1))
                                positions = [i for i in range(len(handler["body"]) - 5) if handler["body"][i:i + 6] == (bag, "[", token, "]", "=", orig)]
                                values = [item["names"][0] for item in _assignments(handler) if item["expression"][:4] == (bag, "[", token, "]") and "string" in item["expression"]]
                                difference = (orig, "!=", mapped)
                                if positions and any(any(_positive_relation_guard(handler, pos, orig, "!=", mapped, ((value, "==", mapped),))
                                        and _positive_relation_guard(handler, pos, value, "==", mapped, (difference,)) for value in values) for pos in positions):
                                    sse_proofs.append({"paths": [parent + "." + field], "handler": handler, "conditional_wire_match": True})
            if len(json_proofs) == 1 and len(sse_proofs) == 1:
                ordinary.append({"forward": row, "json": json_proofs[0], "sse": sse_proofs[0]})
    if len(ordinary) != 1:
        return dict(result, reasons=["native_ordinary_response_model_value_chain_unverified"])
    proof = ordinary[0]
    forward = proof["forward"]
    model_paths = set(proof["json"]["paths"] + proof["sse"]["paths"])
    for key in ("json", "sse"):
        used.add(proof[key]["handler"]["path"])
    used.update((forward["path"], proof["json"]["helper"]["path"]))
    # Follow only the actual return branch governed by the dynamic native gate.
    raw = d._go_function_body(texts[forward["path"]], forward["name"])
    branch = re.search(r"if\s+[^{}]*\." + re.escape(gate) + r"\(\)\s*\{", raw)
    if branch is None:
        return dict(result, reasons=["native_passthrough_response_branch_unverified"])
    branch_body = d._brace_body(raw, branch.end() - 1)
    starts = re.findall(r"\breturn\s+" + re.escape(forward["receiver_name"]) + r"\.(\w+)\(", branch_body)
    todo = [method(forward, name) for name in starts]
    visited = set()
    response_rows = []
    while todo and len(visited) < 160:
        row = todo.pop()
        if row is None:
            continue
        identity = (row["directory"], row["receiver"], row["name"])
        if identity in visited:
            continue
        visited.add(identity)
        body = _body(row)
        if re.search(r"\.\s*Data\s*\(", body) or re.search(r"\.\s*WriteString\s*\(", body):
            response_rows.append(row)
        for call in _calls(row):
            target = local_call(row, call)
            if target is not None:
                todo.append(target)
    json_rows = [row for row in response_rows if re.search(r"\.\s*Data\s*\(", _body(row)) and re.search(r"\.\s*Unmarshal\s*\(", _body(row))]
    sse_rows = [row for row in response_rows if re.search(r"\.\s*WriteString\s*\(", _body(row)) and re.search(r"\.\s*Scan\s*\(", _body(row))]
    if len(json_rows) != 1 or len(sse_rows) != 1:
        return dict(result, reasons=["native_passthrough_json_sse_output_chain_unverified"])
    transforms = set()
    for row in json_rows + sse_rows:
        body = _body(row)
        if any(re.search(r'\[\s*"' + re.escape(path.rsplit(".", 1)[-1]) + r'"\s*\]\s*=', body) for path in model_paths):
            return dict(result, reasons=["native_passthrough_writes_response_model"])
        used.add(row["path"])
        for call in _calls(row):
            if call["callee"].endswith((".SetBytes", ".SetRawBytes", ".DeleteBytes")) and d._request_literal(_arg(call, 1)) in model_paths:
                return dict(result, reasons=["native_passthrough_writes_response_model"])
        origins = set()
        for output in output_values(row):
            try:
                found, roots = output_chain(row, output["arguments"][-1], output["start"], protected=model_paths)
            except d.ContractError as error:
                if str(error) == "native response group context model restore is unverified":
                    return dict(result, reasons=["native_response_group_context_model_restore_unverified"],
                        detail=str(error), pending_group_obligations=["source_response_policy_noncomposite_context_writer_scope_unverified"],
                        source_files=sorted(used | {row["path"]}))
                return dict(result, reasons=["native_response_emitted_value_chain_unverified"], detail=str(error))
            transforms.update(found)
            origins.update(roots)
        if not origins & {"upstream-reader", "upstream-scanner"}:
            return dict(result, reasons=["native_response_emitted_upstream_origin_unverified"])
    byte_risks, transformer_files = set(), set()
    pending = list(transforms)
    seen = set()
    while pending and len(seen) < 60:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        choices = [row for row in rows if not row["receiver"] and row["directory"] == forward["directory"] and row["name"] == name]
        if len(choices) != 1:
            return dict(result, reasons=["native_response_byte_transformer_unverified"])
        row = choices[0]
        used.add(row["path"])
        transformer_files.add(row["path"])
        body = _body(row)
        params = _parameters(row)
        data_parameters = _data_parameters(row)
        if data_parameters:
            emitted_parameters = set()
            for values, position in _return_values(row):
                if values[0] == ("nil",) and len(values) > 1 and values[1] != ("nil",):
                    continue  # An error return cannot be a successful payload.
                try:
                    dependencies, origins = output_chain(row, values[0], position, protected=model_paths,
                        parameter_roots=data_parameters)
                except d.ContractError as error:
                    return dict(result, reasons=["native_response_transformer_return_value_unverified"], detail=str(error))
                if not origins & {"parameter:" + name for name in data_parameters}:
                    return dict(result, reasons=["native_response_transformer_replaces_input_payload"])
                emitted_parameters.update(origins)
                pending.extend(dependencies - {name})
            if not emitted_parameters:
                return dict(result, reasons=["native_response_transformer_return_origin_unverified"])
        for call in _calls(row):
            if call["callee"].endswith((".SetBytes", ".SetRawBytes", ".DeleteBytes")):
                path = d._request_literal(_arg(call, 1))
                if path is None or any(path == model or model.startswith(path + ".") for model in model_paths):
                    return dict(result, reasons=["native_response_transformer_model_scope_unverified"])
            elif "." in call["callee"] and any(any(name in argument for name in data_parameters) for argument in call["arguments"]):
                if not call["callee"].endswith((".ReplaceAll", ".Contains", ".ContainsAny")):
                    return dict(result, reasons=["native_response_byte_operation_unverified"])
        if re.search(r"\.\s*(?:ReplaceAll|Replace)\s*\(", body):
            byte_risks.add(row["path"])
        # Follow returned helpers and data-producing byte wrappers only.
        for call in _calls(row):
            if "." not in call["callee"] and any(target["name"] == call["callee"] and not target["receiver"] and target["directory"] == row["directory"] for target in rows):
                pending.append(call["callee"])
    substitutions, arrays, maps = set(), {}, {}
    for path in transformer_files:
        for declaration in inventory[path].values():
            if declaration["kind"] not in ("var", "const"):
                continue
            tokens = declaration["tokens"]
            values = [value for token in tokens if isinstance(value := d._request_literal(token), str) and value]
            if "map" in tokens and "string" in tokens:
                substitutions.update(values)
                maps[(path, declaration["name"])] = values
            elif "[" in tokens and "]" in tokens and "string" in tokens:
                arrays[(path, declaration["name"])] = values
    # A dynamic fake name must retain a source-defined prefix. Merely finding
    # a nearby string array is not evidence that the byte replacement uses it.
    for (path, array), values in arrays.items():
        generators = []
        for row in rows:
            if row["path"] != path:
                continue
            body = _body(row)
            for available in re.findall(r"\bcopy\s*\(\s*(\w+)\s*,\s*" + re.escape(array) + r"\s*\)", body):
                for prefix in re.findall(r"\b(\w+)\s*:=\s*" + re.escape(available) + r"\s*\[", body):
                    for fake, format_token in re.findall(r"\b(\w+)\s*:=\s*\w+\s*\.\s*Sprintf\s*\(\s*(\"[^\"]+\")\s*,\s*" + re.escape(prefix) + r"\b", body):
                        format_value = d._request_literal(format_token)
                        assignments = re.findall(r"\b" + re.escape(fake) + r"\s*(?::=|=)", body)
                        if isinstance(format_value, str) and format_value.startswith("%s") and len(assignments) == 1 and re.search(r"\w+\s*\[[^\]]+\]\s*=\s*" + re.escape(fake) + r"\b", body):
                            generators.append(row)
        if byte_risks and not generators:
            return dict(result, reasons=["native_response_dynamic_byte_prefix_producer_unverified"])
        if generators:
            substitutions.update(values)
            used.update(row["path"] for row in generators)
    if byte_risks and not substitutions:
        return dict(result, reasons=["native_response_byte_substitution_scope_unverified"])
    profile = {"verified": True, "account_types": [account_type],
        "ordinary": {"verified": True, "rewrites_mapped_response_values": True,
            "conditional_on_response_matching_wire": proof["json"]["conditional_wire_match"] or proof["sse"]["conditional_wire_match"],
            "json_paths": proof["json"]["paths"], "sse_paths": proof["sse"]["paths"]},
        "passthrough": {"verified": True, "preserves_request_model_mapping": True,
            "explicit_response_model_rewrite": False, "extra_keys": keys,
            "byte_substitution_candidates": sorted(substitutions), "response_bytes_exact": False,
            "validated_response_model_value_scope": "configured_wire_strings"},
        "per_model_response_policy": False}
    result.update(verified=True, by_platform={platform: profile}, source_files=sorted(used))
    result["source_sha256"] = {path: d._digest(texts[path].encode("utf8")) for path in sorted(used) if path in texts}
    if source_contract_id is not None:
        result["source_contract_id"] = source_contract_id
    result["proof_sha256"] = d._digest(d._canonical(result))
    return result


def reviewed_contract(report):
    """Use the plan's exact selected target snapshot, including deployed refs."""
    d.assert_reviewed(report)
    core = report["contracts"]["sub2api"]
    from native_runtime import _filesystem_path
    cache = _filesystem_path(report.get("cache_root") or Path(__file__).parent / ".upstream_cache")
    bound = d.load_snapshot(str(cache), "sub2api", core["commit"], include_texts=True)
    if not isinstance(bound, tuple) or len(bound) != 2:
        raise d.ContractError("response policy source snapshot is unavailable")
    snapshot, texts = bound
    if any(snapshot.get(key) != core.get(key) for key in ("repo", "commit", "contract_id", "derived")):
        raise d.ContractError("response policy target source identity changed")
    result = derive_native_contract(texts, snapshot["derived"], core["contract_id"])
    source = report.get("contracts", {}).get("cpa", {})
    loaded = d.load_snapshot(str(cache), "cpa", source.get("commit"), include_texts=True)
    if isinstance(loaded, tuple) and len(loaded) == 2 and all(loaded[0].get(key) == source.get(key)
            for key in ("repo", "commit", "contract_id", "derived")):
        result["source_force_mapping"] = derive_source_force_contract(loaded[1], loaded[0]["derived"], source["contract_id"])
    else:
        result["source_force_mapping"] = {"verified": False, "reason": "source_force_snapshot_unverified"}
    result.pop("proof_sha256", None)
    result["proof_sha256"] = d._digest(d._canonical(result))
    return result


def policy_for_record(record, settings, contract=None):
    """Return an independently reproducible native flag recipe or a limitation."""
    selected = record.get("_conversion_model_mapping_base") or {}
    models = [model for model in record.get("models_raw", [])
              if isinstance(model, dict) and isinstance(model.get("name"), str)]
    aliases = [model for model in models
        if (alias := str(model.get("alias") or model["name"]).strip()) != model["name"].strip()
        and selected.get(alias) == model["name"].strip()]
    identities = [model for model in models if str(model.get("alias") or model["name"]).strip() == model["name"].strip()]
    active_boolean = any(value is True for model in models for value in model.values())
    if not models:
        return {"mode": "ordinary", "extra_flags": {}, "required": False}
    report = settings.get("dynamic_contract") or {}
    cpa = report.get("contracts", {}).get("cpa", {}).get("derived", {})
    section = record.get("source_section") or record.get("section")
    account = cpa.get("managed_sections", {}).get(section, {})
    model_types = [info["type"][2:] for info in account.get("fields", {}).values()
                   if info.get("type", "").startswith("[]") and info["type"][2:] in cpa.get("model_response_mapping", {}).get("flag_fields", {})]
    if len(model_types) != 1 or cpa.get("model_response_mapping", {}).get("verified") is not True:
        return ({"required": True, "reason": "source_response_alias_flag_role_unverified"}
                if aliases or active_boolean else {"mode": "ordinary", "extra_flags": {}, "required": False})
    flag = cpa["model_response_mapping"]["flag_fields"][model_types[0]]
    flag_info = cpa.get("structs", {}).get(model_types[0], {}).get(flag, {})
    if flag_info.get("type") != "bool":
        return {"required": True, "reason": "source_response_alias_flag_default_unverified"}
    flag_names = {flag}
    model_fields = [name for name, info in account.get("fields", {}).items() if info.get("type") == "[]" + model_types[0]]
    for model_field in model_fields:
        # The actual managed-provider schema is an array. Source-normalized
        # records retain the section name but omit its outer [] address.
        for prefix in (section, section + "[]"):
            field_path = prefix + "." + model_field + "[]." + flag
            for table in (cpa.get("canonical_field_aliases", {}), cpa.get("canonical_aliases", {})):
                for source, target in table.items():
                    if not isinstance(source, str) or not isinstance(target, str) or not target:
                        continue
                    if source == field_path:
                        flag_names.add(target.rsplit(".", 1)[-1])
                    elif target == field_path or (source.rsplit(".", 1)[0] == field_path.rsplit(".", 1)[0]
                            and target.rsplit(".", 1)[-1] == flag):
                        # A grouped current source address can differ from the
                        # flattened provider address, but its complete legacy
                        # model parent must still match this selected field.
                        flag_names.add(source.rsplit(".", 1)[-1])
    for model in identities:
        present = [model[name] for name in flag_names if name in model]
        if len(present) > 1 and any(value != present[0] or type(value) is not type(present[0]) for value in present[1:]):
            return {"required": True, "reason": "source_response_alias_flag_alias_conflict"}
        if present and type(present[0]) is not bool:
            return {"required": True, "reason": "source_response_alias_flag_value_invalid"}
        if present and present[0] is True:
            return {"required": True, "reason": "source_response_identity_force_scope_unverified"}
    if any(value is True for model in models for name, value in model.items() if name not in flag_names):
        return {"required": True, "reason": "source_response_model_boolean_role_unverified"}
    if not aliases:
        return {"mode": "ordinary", "extra_flags": {}, "required": False}
    force_scope = (contract if contract is not None else settings.get("source_response_policy_contract") or {}).get("source_force_mapping")
    if force_scope is not None and (force_scope.get("verified") is not True
            or force_scope.get("source_contract_id") != report.get("contracts", {}).get("cpa", {}).get("contract_id")
            or force_scope.get("models", {}).get(model_types[0], {}).get("verified") is not True):
        return {"required": True, "reason": "source_response_alias_force_consumer_unverified"}
    # The scalar source consumer chooses the first effective explicit alias;
    # later duplicate declarations do not introduce another response policy.
    duplicate_aliases = len({str(model.get("alias") or model["name"]).strip() for model in aliases}) != len(aliases)
    if duplicate_aliases:
        import model_fidelity
        proof = settings.get("source_model_alias_contract")
        current = report.get("contracts", {}).get("cpa", {})
        if (not isinstance(proof, dict) or proof.get("verified") is not True
                or proof.get("format") != "source-model-alias-contract/1" or proof.get("scope") != "ordinary-cpa"
                or proof.get("claude_duplicate_alias") != "first-explicit-alias"
                or proof.get("proof_sha256") != model_fidelity._digest({key: value for key, value in proof.items() if key != "proof_sha256"})
                or any(proof.get("source_binding", {}).get(key) != current.get(key) for key in ("repo", "commit", "contract_id"))):
            return {"required": True, "reason": "source_response_alias_duplicate_policy_unverified"}
        first = {}
        for model in aliases:
            first.setdefault(str(model.get("alias") or model["name"]).strip(), model)
        aliases = list(first.values())
    values = []
    for model in aliases:
        present = [model[name] for name in flag_names if name in model]
        if len(present) > 1 and any(value != present[0] or type(value) is not type(present[0]) for value in present[1:]):
            return {"required": True, "reason": "source_response_alias_flag_alias_conflict"}
        values.append(present[0] if present else False)
    if any(type(value) is not bool for value in values):
        return {"required": True, "reason": "source_response_alias_flag_value_invalid"}
    modes = set(values)
    native = report.get("contracts", {}).get("sub2api", {}).get("derived", {})
    auth = native.get("openai_auth") or {}
    if auth.get("verified") is True and auth.get("platform") and auth.get("account_type"):
        import native_enum_roles
        try:
            native_identity = native_enum_roles.wire_identity(settings, record.get("platform"), record.get("type"))
        except (ValueError, KeyError, TypeError):
            native_identity = None
        if native_identity == (auth["platform"], auth["account_type"]):
            mapping = native.get("native_openai_response_mapping") or {}
            route = native.get("passthrough", {}).get("openai", {})
            keys = route.get("extra_keys")
            if (record.get("responses_mode") != "force_responses" or mapping.get("verified") is not True
                    or mapping.get("requires_passthrough") is not False or mapping.get("rewrites_all_mapped_models") is not True
                    or not mapping.get("json_paths") or not mapping.get("sse_paths")
                    or route.get("default") is not False or not isinstance(keys, list) or not keys
                    or not all(isinstance(key, str) and key for key in keys)):
                return {"required": True, "reason": "source_response_alias_consumer_unverified"}
            if modes != {True}:
                return {"required": True, "reason": "source_response_alias_condition_cannot_be_preserved"}
            # Ordinary OpenAI Forward has a distinct JSON/SSE consumer. Its
            # checked fields can support local conversion, not full CPA parity.
            return {"mode": "ordinary", "adapter": "native_openai_response_mapping",
                    "extra_flags": dict.fromkeys(keys, False), "required": True,
                    "limitation": "native_response_alias_conditional_and_field_scope"}
    contract = contract if contract is not None else settings.get("source_response_policy_contract") or {}
    if "native_response_group_context_model_restore_unverified" in contract.get("reasons", []):
        return {"required": True, "reason": "source_response_alias_group_context_scope_unverified"}
    platform, account_type = record.get("platform"), record.get("type")
    profile = contract.get("by_platform", {}).get(platform, {})
    if not profile or account_type not in profile.get("account_types", []):
        import native_enum_roles
        try:
            platform, account_type = native_enum_roles.wire_identity(settings, platform, account_type)
        except (ValueError, KeyError, TypeError):
            return {"required": True, "reason": "source_response_alias_consumer_unverified"}
        profile = contract.get("by_platform", {}).get(platform, {})
    if (contract.get("verified") is not True or profile.get("verified") is not True
            or account_type not in profile.get("account_types", [])):
        return {"required": True, "reason": "source_response_alias_consumer_unverified"}
    keys = profile.get("passthrough", {}).get("extra_keys", [])
    if modes == {True} and profile.get("ordinary", {}).get("verified") is not True:
        return {"required": True, "reason": "source_response_alias_ordinary_consumer_unverified"}
    if modes == {True} and profile.get("ordinary", {}).get("verified") is True:
        recipe = {"mode": "ordinary", "extra_flags": {key: False for key in keys}, "required": True}
        ordinary = profile["ordinary"]
        source_paths = set(cpa["model_response_mapping"].get("response_paths", []))
        native_paths = set(ordinary.get("json_paths", []) + ordinary.get("sse_paths", []))
        if ordinary.get("conditional_on_response_matching_wire") is True or source_paths - native_paths:
            recipe["limitation"] = "native_response_alias_conditional_and_field_scope"
        return recipe
    if len(modes) > 1:
        return {"required": True, "reason": "native_response_alias_per_model_policy_unavailable", "native_intrinsic": True}
    passed = profile.get("passthrough", {})
    if passed.get("verified") is not True or passed.get("preserves_request_model_mapping") is not True:
        return {"required": True, "reason": "source_response_alias_condition_cannot_be_preserved"}
    risks = passed.get("byte_substitution_candidates", [])
    wires = [model["name"].strip() for model in record.get("models_raw", []) if isinstance(model, dict) and isinstance(model.get("name"), str)]
    if any(part in wire for part in risks for wire in wires):
        return {"required": True, "reason": "native_response_model_intersects_byte_substitution", "native_intrinsic": True}
    return {"mode": "passthrough", "extra_flags": {key: True for key in keys}, "required": True}


def producer_flags(record, settings):
    marker = record.get("_source_response_policy")
    if marker is None:
        return {}
    expected = policy_for_record(record, settings)
    if expected != marker or expected.get("reason"):
        raise ValueError("source response policy marker does not match its source-bound recipe")
    # Reply requirements cannot choose a request route. Provider policy owns
    # that choice; validate its final DTO after every producer has run.
    return {}


def validate_emitted_policy(record, payload, settings, *, response_groups=None):
    """Bind the actual route, and keep unproved request/group conditions pending.

    This grants no current-source, target-version or write authority. Groups
    are data keyed by observed IDs; a caller's ``verified`` flag is never used.
    """
    marker = record.get("_source_response_policy")
    if marker is None:
        return None
    expected = policy_for_record(record, settings)
    if expected != marker or expected.get("reason") or not expected.get("required"):
        raise ValueError("source_response_policy_marker_changed")
    extra = payload.get("extra")
    if not isinstance(extra, dict) or any(extra.get(key) is not value for key, value in expected.get("extra_flags", {}).items()):
        raise ValueError("source_response_policy_emitted_mode_conflict")
    profile = (settings.get("source_response_policy_contract") or {}).get("by_platform", {}).get(record.get("platform"), {})
    platform, account_type = record.get("platform"), record.get("type")
    if not profile or account_type not in profile.get("account_types", []):
        import native_enum_roles
        platform, account_type = native_enum_roles.wire_identity(settings, platform, account_type)
    if payload.get("platform") != platform or payload.get("type") != account_type:
        raise ValueError("source_response_policy_emitted_identity_conflict")
    report = settings.get("dynamic_contract") or {}
    source_ids = {kind: report.get("contracts", {}).get(kind, {}).get("contract_id") for kind in ("cpa", "sub2api")}
    if expected.get("adapter") == "native_openai_response_mapping":
        # This partial ordinary-route receipt can never authorize a strict
        # export or write, regardless of membership or target observations.
        if extra.get("openai_responses_mode") != record.get("responses_mode"):
            raise ValueError("source_response_policy_emitted_mode_conflict")
        native = report["contracts"]["sub2api"]["derived"]
        mapping_key = native.get("account_credential_roles", {}).get("by_platform", {}).get(
            platform, {}).get(account_type, {}).get("model_mapping")
        selected = record.get("_conversion_model_mapping")
        if not mapping_key or not isinstance(selected, dict) or payload.get("credentials", {}).get(mapping_key) != selected:
            raise ValueError("source_response_policy_emitted_mapping_conflict")
        mapping = native[expected["adapter"]]
        result = {"format": "emitted-source-response-policy/1", "required": True, "verified": False,
                  "blocking": True, "write_authority": False, "mode": expected["mode"], "adapter": expected["adapter"],
                  "protocol": record["responses_mode"],
                  "source_contract_ids": source_ids, "native_identity": {"platform": platform, "type": account_type},
                  "json_paths": list(mapping["json_paths"]), "sse_paths": list(mapping["sse_paths"]),
                  "mapping_sha256": d._digest(d._canonical(selected)), "flags": expected["extra_flags"],
                  "pending": [expected["limitation"]]}
        result["signature"] = d._digest(d._canonical(result))
        return result
    pending = []
    try:
        # A stored profile/verified flag does not prove current source bytes.
        # Recompute this narrow response proof just as request effects below.
        source_response = reviewed_contract(report)
        if (source_response != settings.get("source_response_policy_contract") or source_response.get("verified") is not True
                or source_response.get("source_contract_id") != source_ids["sub2api"]
                or source_response.get("source_force_mapping", {}).get("source_contract_id") != source_ids["cpa"]):
            pending.append("source_response_policy_source_proof_unverified")
    except (d.ContractError, KeyError, TypeError, ValueError, IndexError):
        pending.append("source_response_policy_source_proof_unverified")
    request = d.reviewed_request_behavior_contract(report)
    section = record.get("source_section") or record.get("section")
    rows = request.get("sections", {}).get(section, [])
    if (request.get("verified") is not True or request.get("source_contract_ids") != source_ids
            or not all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) for value in source_ids.values())
            or not rows or any(row.get("required", True) and (row.get("verified") is not True
                or row.get("equivalent") is not True) for row in rows)):
        pending.append("source_response_policy_other_request_effects_unverified")
    native = report.get("contracts", {}).get("sub2api", {}).get("derived", {})
    group_scope = None
    group_membership = None
    try:
        platform_field = d.group_field_name("Platform", report)
        name_field = d.group_field_name("Name", report)
        ids_fields = [name for name, info in native.get("create_account_fields", {}).items()
                      if info.get("source_field") == "GroupIDs" and info.get("type") == "[]int64"]
        if len(ids_fields) != 1:
            raise d.ContractError("group membership field role unavailable")
        ids = payload.get(ids_fields[0])
        group_membership = {"field": ids_fields[0], "ids": copy.deepcopy(ids)}
        if (not isinstance(ids, list) or len(ids) != 1 or any(type(value) is not int or value <= 0 for value in ids)
                or len(set(ids)) != len(ids) or not isinstance(response_groups, dict)
                or any(type(value) is not int or value <= 0 for value in response_groups)
                or set(response_groups) != set(ids)):
            pending.append("source_response_policy_managed_group_membership_unverified")
        else:
            expected_name = "%s-%s" % (settings.get("group_prefix"), record.get("group"))
            groups = list(response_groups.values())
            if any(not isinstance(group, dict) or group.get(name_field) != expected_name
                   or group.get(platform_field) != payload.get("platform") for group in groups):
                pending.append("source_response_policy_foreign_or_mismatched_group")
            elif any(d.validate_observed_group_identity(group, report) for group in groups):
                pending.append("source_response_policy_group_field_value_unverified")
            else:
                projection = {gid: {name_field: group[name_field], platform_field: group[platform_field]}
                              for gid, group in response_groups.items()}
                group_scope = {"ids": ids, "platform_field": platform_field,
                               "platform": payload.get("platform"), "groups_sha256": d._digest(d._canonical(projection)),
                               "validated_source_roles": ["GroupIDs", "Name", "Platform"],
                               "scope": "observed_membership_name_platform_only"}
    except (d.ContractError, KeyError, TypeError, AttributeError):
        pending.append("source_response_policy_group_field_scope_unverified")
    profile = (settings.get("source_response_policy_contract") or {}).get("by_platform", {}).get(payload.get("platform"), {})
    pending.extend(profile.get("pending_group_obligations", []))
    result = {"format": "emitted-source-response-policy/1", "required": True,
              "verified": not pending, "blocking": bool(pending), "mode": expected["mode"],
              "source_contract_ids": source_ids, "group_scope": group_scope,
              "native_identity": {"platform": payload.get("platform"), "type": payload.get("type")},
              "group_membership": group_membership,
              "source_models_sha256": d._digest(d._canonical({"section": section, "models": record.get("models_raw"),
                  "mapping": record.get("_conversion_model_mapping_base")})),
              "flags": {key: extra.get(key) for key in expected.get("extra_flags", {})},
              "pending": sorted(set(pending)), "write_authority": False}
    result["signature"] = d._digest(d._canonical(result))
    return result


def validate_emitted_signature(record, payload, settings, *, response_groups=None):
    """Readback/export guard: recompute after final flags and groups are bound."""
    stored = (payload.get("extra") or {}).get("cpa2sub2api_response_policy")
    actual = validate_emitted_policy(record, payload, settings, response_groups=response_groups)
    if stored != actual:
        raise ValueError("source_response_policy_emitted_signature_changed")
    if actual is not None and actual.get("verified") is not True:
        raise ValueError("source_response_policy_emitted_obligations_pending")
    return actual


def ordinary_flags(settings):
    """Explicit ordinary-route flags use only the selected native gate keys."""
    native = (settings.get("dynamic_contract") or {}).get("contracts", {}).get("sub2api", {}).get("derived", {})
    flags = {}
    for profile in native.get("passthrough", {}).values():
        if not isinstance(profile, dict):
            continue
        keys = profile.get("extra_keys")
        if isinstance(keys, list) and all(isinstance(key, str) and key for key in keys):
            flags.update({key: False for key in keys})
    return flags
