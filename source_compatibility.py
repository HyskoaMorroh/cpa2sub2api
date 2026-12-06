"""Conservative structural compatibility proofs over downloaded Go source.

This parser never imports or executes upstream code. Identifiers and literals
come from the source; unrecognized declaration/statement shapes stay blocked.
"""
import ast
import hashlib
import re

_TOKEN_CACHE = {}
_TOKEN_CACHE_LIMIT = 64
_IDENTIFIER_CHARS = re.compile(r"\w+")
_NUMBER_CHARS = re.compile(r"[\w.]+")


class SourceShapeError(ValueError):
    pass


def go_tokens(text):
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    cached = _TOKEN_CACHE.get(digest)
    if cached is not None:
        return list(cached)
    tokens, position = [], 0
    operators = {
        ".": ("...",), "<": ("<<=", "<=", "<<", "<-"), ">": (">>=", ">=", ">>"),
        "&": ("&^=", "&&", "&^", "&="), ":": (":=",), "=": ("==",), "!": ("!=",),
        "|": ("||", "|="), "+": ("++", "+="), "-": ("--", "-="), "*": ("*=",),
        "/": ("/=",), "%": ("%=",), "^": ("^=",),
    }
    while position < len(text):
        char = text[position]
        if char.isspace():
            if char == "\n":
                tokens.append("\n")
            position += 1
        elif text.startswith("//", position):
            end = text.find("\n", position + 2)
            position = len(text) if end < 0 else end
        elif text.startswith("/*", position):
            end = text.find("*/", position + 2)
            if end < 0:
                raise SourceShapeError("unterminated source comment")
            if "\n" in text[position:end]:
                tokens.append("\n")
            position = end + 2
        elif char in ('"', "'", "`"):
            start, quote = position, char
            position += 1
            while position < len(text):
                current = text[position]
                position += 1
                if current == quote:
                    break
                if current == "\\" and quote != "`":
                    position += 1
            else:
                raise SourceShapeError("unterminated source literal")
            tokens.append(text[start:position])
        elif char.isalpha() or char == "_":
            start = position
            position = _IDENTIFIER_CHARS.match(text, position).end()
            tokens.append(text[start:position])
        elif char.isdigit():
            start = position
            position = _NUMBER_CHARS.match(text, position).end()
            tokens.append(text[start:position])
        else:
            operator = char
            for value in operators.get(char, ()):
                if text.startswith(value, position):
                    operator = value
                    break
            tokens.append(operator)
            position += len(operator)
    _TOKEN_CACHE[digest] = tuple(tokens)
    while len(_TOKEN_CACHE) > _TOKEN_CACHE_LIMIT:
        _TOKEN_CACHE.pop(next(iter(_TOKEN_CACHE)))
    return tokens


def compact(tokens):
    if type(tokens) is tuple and "\n" not in tokens:
        return tokens
    return tuple(token for token in tokens if token != "\n")


def _semantic_tokens(tokens):
    """Preserve Go's newline semicolon semantics while ignoring whitespace."""
    keywords = {"break", "default", "func", "interface", "select", "case", "defer", "go", "map", "struct", "chan", "else", "goto", "package", "switch", "const", "fallthrough", "if", "range", "type", "continue", "for", "import", "return", "var"}
    terminated = {"break", "continue", "fallthrough", "return", "++", "--", ")", "]", "}"}
    result = []
    for token in tokens:
        if token != "\n":
            if token == "}" and result and result[-1] == ";":
                result.pop()
            result.append(token)
        elif result:
            previous = result[-1]
            if (previous in terminated or previous.startswith(('"', "'", "`")) or previous[:1].isdigit()
                    or (re.fullmatch(r"[^\W\d]\w*", previous) and previous not in keywords)):
                result.append(";")
    return tuple(result)


def _end(tokens, start):
    pairs, stack = {"(": ")", "[": "]", "{": "}"}, []
    for index in range(start, len(tokens)):
        value = tokens[index]
        if value in pairs:
            stack.append(pairs[value])
        elif value in pairs.values():
            if not stack or stack.pop() != value:
                raise SourceShapeError("unbalanced source declaration")
            if not stack:
                return index
    raise SourceShapeError("unbalanced source declaration")


def _lines(tokens):
    start, index, result = 0, 0, []
    while index < len(tokens):
        if tokens[index] in ("(", "[", "{"):
            index = _end(tokens, index)
        elif tokens[index] in ("\n", ";"):
            if compact(tokens[start:index]):
                result.append(compact(tokens[start:index]))
            start = index + 1
        index += 1
    if compact(tokens[start:]):
        result.append(compact(tokens[start:]))
    return result


def go_declarations(text):
    tokens, result, index = go_tokens(text), {}, 0
    while index < len(tokens):
        if tokens[index] in ("\n", ";"):
            index += 1
            continue
        start, kind = index, tokens[index]
        if kind not in ("package", "import", "const", "var", "type", "func"):
            raise SourceShapeError("unrecognized top-level source declaration")
        if kind == "func":
            cursor = index + 1
            receiver, receiver_name = "", ""
            if tokens[cursor] == "(":
                last = _end(tokens, cursor)
                declaration = compact(tokens[cursor + 1:last])
                if len(declaration) < 2:
                    raise SourceShapeError("unrecognized receiver")
                receiver_name, receiver = declaration[0], "".join(declaration[1:]).lstrip("*")
                cursor = last + 1
            name = tokens[cursor]
            cursor += 1
            while cursor < len(tokens) and tokens[cursor] != "{":
                if tokens[cursor] in ("(", "["):
                    cursor = _end(tokens, cursor)
                cursor += 1
            if cursor >= len(tokens):
                raise SourceShapeError("source function has no body")
            end = _end(tokens, cursor)
            key = "func:" + receiver + ":" + name
            value = dict(kind=kind, name=name, receiver=receiver, receiver_name=receiver_name,
                         header=compact(tokens[start:cursor]), body=tuple(tokens[cursor + 1:end]),
                         tokens=compact(tokens[start:end + 1]))
        else:
            cursor = index + 1
            while cursor < len(tokens) and tokens[cursor] not in ("\n", ";"):
                if tokens[cursor] in ("(", "[", "{"):
                    cursor = _end(tokens, cursor)
                cursor += 1
            end = cursor - 1
            raw = compact(tokens[start:end + 1])
            name = raw[1] if len(raw) > 1 else ""
            key = kind + ":" + (name if kind == "type" else str(sum(v["kind"] == kind for v in result.values())))
            value = dict(kind=kind, name=name, receiver="", receiver_name="", header=raw, body=(), tokens=raw)
            if kind == "type" and len(raw) > 3 and raw[2:4] == ("struct", "{"):
                brace = tokens.index("{", start, end + 1)
                value["header"] = compact(tokens[start:brace])
                value["body"] = tuple(tokens[brace + 1:_end(tokens, brace)])
        if key in result:
            raise SourceShapeError("duplicate source declaration")
        value["source_tokens"] = tuple(tokens[start:end + 1])
        result[key] = value
        index = end + 1
    return result


def _fields(declaration):
    result = {}
    for line in _lines(declaration["body"]):
        if len(line) < 2 or not re.fullmatch(r"[^\W\d]\w*", line[0]):
            raise SourceShapeError("unrecognized struct field")
        if line[0] in result:
            raise SourceShapeError("duplicate struct field")
        result[line[0]] = line
    return result


def _shadows_observer_constants(declarations):
    names = {"true", "false", "nil", "bool", "string"}
    for value in declarations.values():
        if value["kind"] == "type" and value["name"] in names:
            return True
        if value["kind"] not in ("var", "const"):
            continue
        raw = list(value["source_tokens"])
        body = raw[2:_end(raw, 1)] if raw[1:2] == ["("] else raw[1:]
        for line in _lines(body):
            declared, index = {line[0]}, 1
            while index + 1 < len(line) and line[index] == ",":
                declared.add(line[index + 1]); index += 2
            if declared.intersection(names):
                return True
    return False


def _optional_field(field, new_type=False):
    tags = [token for token in field if token.startswith("`")]
    if tags:
        tag = tags[-1]
        serialized = re.findall(r'(?:yaml|json):"([^"\n]*)"', tag)
        bindings = re.findall(r'binding:"([^"\n]*)"', tag)
        return bool(serialized) and not any("required" in value.split(",") for value in bindings) and (new_type or all("omitempty" in value.split(",")[1:] for value in serialized))
    return len(field) == 2 and field[0][:1].islower() and field[1] in ("bool", "string", "int", "int64", "uint", "uint64")


def _failure_classifiers(declarations):
    """Discover classifiers whose second result is an explicit JSON failure.

    The unchanged caller must reject protocol error/incomplete details and
    reject the second result before accepting the first. An arbitrary pair of
    booleans (for example an authentication allow flag) is not this role.
    """
    result = set()
    for function in declarations.values():
        if function["kind"] != "func": continue
        body = " ".join(compact(function["body"]))
        failure_guard = re.search(r'if (\w+) \[ "error" \] != nil \|\| \1 \[ "incomplete_details" \] != nil \{ return false \}', body)
        if failure_guard is None: continue
        for match in re.finditer(r'(\w+) , (\w+) := (\w+) \(', body):
            first, second, callee = match.groups()
            guards = r'\w+ \) ' + re.escape("if " + second + " { return false } if " + first + " { return true }")
            if failure_guard.start() < match.start() and re.match(guards, body[match.end():].lstrip()):
                result.add("func::" + callee)
    return result


def _failure_extension(before, after):
    header = before["header"]
    # The two named boolean results are source-discovered. Only the second
    # result's existing true branch may acquire additional literal labels.
    if len(header) < 6 or header[-6:] != ("(", header[-5], ",", header[-3], "bool", ")"):
        return False
    failed = header[-3]
    def profile(body):
        tokens, output, labels, seen = list(_semantic_tokens(body)), [], [], {}
        scopes, stack, pending = {}, [], False
        for position, token in enumerate(tokens):
            if token == "switch":
                pending = True
            elif token == "{":
                stack.append(position if pending else None)
                pending = False
            elif token == "}":
                if not stack: return None
                stack.pop()
            elif token == "case":
                scope = next((value for value in reversed(stack) if value is not None), None)
                if scope is None: return None
                scopes[position] = scope
        index = 0
        while index < len(tokens):
            if tokens[index] != "case":
                output.append(tokens[index]); index += 1; continue
            stop = index + 1
            while stop < len(tokens) and tokens[stop] != ":":
                stop += 1
            choices = tokens[index + 1:stop]
            if not choices or stop == len(tokens) or any(not value.startswith('"') for value in choices[::2]) or any(value != "," for value in choices[1::2]):
                return None
            literals = tuple(choices[::2])
            existing = seen.setdefault(scopes[index], set())
            if existing.intersection(literals) or len(set(literals)) != len(literals):
                return None
            existing.update(literals)
            last = stop + 1
            while last < len(tokens) and tokens[last] not in ("case", "default", "}"):
                last += 1
            branch = tuple(tokens[stop + 1:last])
            if branch in ((failed, "=", "true"), (failed, "=", "true", ";")):
                output.extend(("case", "<source-failure-labels>", ":")); labels.append(literals)
            else:
                output.extend(tokens[index:stop + 1])
            index = stop + 1
        return tuple(output), labels
    old, new = profile(before["body"]), profile(after["body"])
    return bool(old and new and old[0] == new[0] and len(old[1]) == len(new[1]) and old[1]
                and all(set(a).issubset(b) for a, b in zip(old[1], new[1])))


def _neutral_observer(function, fields):
    """Accept a small side-effect-free getter grammar and prove zero neutrality."""
    receiver, tokens = function["receiver_name"], list(function["body"])
    if not receiver or not fields:
        return False
    header = function["header"]
    try:
        receiver_end = _end(header, 1)
        parameters = receiver_end + 2
        parameters_end = _end(header, parameters)
    except (SourceShapeError, IndexError):
        return False
    if (header[parameters:parameters_end + 1] != ("(", ")")
            or header[parameters_end + 1:] not in (("bool",), ("string",), ("map", "[", "string", "]", "string"))):
        return False
    clean = list(compact(tokens))
    allowed, locals_seen = {receiver, "if", "return", "nil", "true", "false", "map", "string", "bool"}, set()
    observed = False
    for index, token in enumerate(clean):
        if token == receiver:
            if clean[index + 1:index + 2] != ["."] or index + 2 >= len(clean) or clean[index + 2] not in fields:
                return False
            observed = True
            if index + 3 < len(clean) and clean[index + 3] in ("=", ":=", "++", "--", "+=", "-="):
                return False
        elif re.fullmatch(r"[^\W\d]\w*", token) and token not in allowed and token not in locals_seen:
            if token in fields and index >= 2 and clean[index - 2:index] == [receiver, "."]:
                continue
            if index + 1 < len(clean) and clean[index + 1] == ":=":
                locals_seen.add(token)
            else:
                return False
        if token in ("go", "defer", "for", "switch", "select", "<-") or (token == "(" and index > 0 and re.fullmatch(r"\w+", clean[index - 1])):
            return False
    if not observed:
        return False
    # Evaluate only the zero-value path. The static check above covers skipped
    # branches too; map construction is local and cannot call upstream code.
    values = {name: False if field[1] == "bool" else "" if field[1] == "string" else 0 for name, field in fields.items()}
    environment = {}
    def expression(parts):
        if parts[:1] == ["map"]:
            return {"source-map": True}
        rendered, cursor = [], 0
        while cursor < len(parts):
            value = parts[cursor]
            if value == receiver and parts[cursor + 1:cursor + 2] == ["."]:
                rendered.append(repr(values[parts[cursor + 2]])); cursor += 3; continue
            if value in environment:
                rendered.append(repr(environment[value]))
            elif value in {"true": True, "false": False, "nil": None}:
                rendered.append(repr({"true": True, "false": False, "nil": None}[value]))
            elif value in ("&&", "||", "!"):
                rendered.append({"&&": "and", "||": "or", "!": "not"}[value])
            elif value in ("(", ")", "==", "!=") or value.startswith('"'):
                rendered.append(value)
            else:
                raise SourceShapeError("unrecognized observer expression")
            cursor += 1
        def interpret(node):
            if isinstance(node, ast.Constant) and (node.value is None or type(node.value) in (bool, str, int)):
                return node.value
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
                return not interpret(node.operand)
            if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
                values = [interpret(value) for value in node.values]
                return all(values) if isinstance(node.op, ast.And) else any(values)
            if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.NotEq)):
                equal = interpret(node.left) == interpret(node.comparators[0])
                return equal if isinstance(node.ops[0], ast.Eq) else not equal
            raise SourceShapeError("unsupported observer expression")
        return interpret(ast.parse(" ".join(rendered), mode="eval").body)
    def statements(body):
        index = 0
        while index < len(body):
            if body[index] in ("\n", ";"):
                index += 1; continue
            if body[index] == "if":
                start = index + 1; brace = start
                while brace < len(body) and body[brace] != "{": brace += 1
                if brace == len(body): raise SourceShapeError("observer condition has no body")
                end = _end(body, brace)
                if expression(list(compact(body[start:brace]))):
                    returned, value = statements(body[brace + 1:end])
                    if returned: return True, value
                index = end + 1; continue
            end = index
            while end < len(body) and body[end] not in ("\n", ";"):
                if body[end] in ("(", "[", "{"): end = _end(body, end)
                end += 1
            line = list(compact(body[index:end]))
            if line[:1] == ["return"]:
                return True, expression(line[1:])
            if len(line) > 2 and line[1] == ":=":
                environment[line[0]] = expression(line[2:])
            else:
                raise SourceShapeError("unrecognized observer statement")
            index = end + 1
        return False, None
    try:
        returned, value = statements(tokens)
        return returned and (value is None or value is False or value == "")
    except (SourceShapeError, SyntaxError, TypeError, KeyError, ValueError):
        return False


def compatible_go_changes(before_texts, after_texts, changed):
    """Return explicit proof metadata or None for any unrecognized change."""
    try:
        pairs, added_fields, added_types, references, runtime_changes = [], {}, {}, set(), set()
        for path in changed:
            if not path.endswith(".go"):
                return None
            before, after = go_declarations(before_texts[path]), go_declarations(after_texts[path])
            if _shadows_observer_constants(before) or _shadows_observer_constants(after): return None
            if not set(before).issubset(after): return None
            pairs.append((before, after))
            for key, old in before.items():
                new = after[key]
                if old["kind"] == "type" and old["body"] and old["header"][-1:] == ("struct",):
                    if old["header"] != new["header"]: return None
                    old_fields, new_fields = _fields(old), _fields(new)
                    if any(new_fields.get(name) != value for name, value in old_fields.items()): return None
                    extra = {name: value for name, value in new_fields.items() if name not in old_fields}
                    if any(not _optional_field(value) for value in extra.values()): return None
                    if extra:
                        if old["name"] in added_fields: return None
                        added_fields[old["name"]] = extra
                        references.update(token for field in extra.values() for token in field[1:] if re.fullmatch(r"[A-Z]\w*", token))
                elif old["kind"] != "func" and old["tokens"] != new["tokens"]:
                    return None
            for key in set(after) - set(before):
                value = after[key]
                if value["kind"] == "type":
                    fields = _fields(value)
                    if not fields or value["header"][-1:] != ("struct",) or any(not _optional_field(field, True) for field in fields.values()): return None
                    added_types[value["name"]] = fields
                elif value["kind"] != "func": return None
        if not set(added_types).issubset(references): return None
        classifiers = set().union(*(_failure_classifiers(before) for before, _ in pairs)) if pairs else set()
        for before, after in pairs:
            for key, old in before.items():
                if old["kind"] != "func": continue
                new = after[key]
                if old["header"] != new["header"]: return None
                if _semantic_tokens(old["body"]) != _semantic_tokens(new["body"]):
                    if key not in classifiers or not _failure_extension(old, new): return None
                    runtime_changes.add("failure_classification_extended")
            for key in set(after) - set(before):
                value = after[key]
                if value["kind"] == "func":
                    if not _neutral_observer(value, added_fields.get(value["receiver"], {})): return None
                    runtime_changes.add("zero_default_error_observers_added")
        return {"runtime_changes": sorted(runtime_changes), "proof_scope": "existing declarations preserved; optional source fields, neutral observers and monotonic failure labels only"}
    except (SourceShapeError, IndexError, KeyError, ValueError, RecursionError):
        return None
