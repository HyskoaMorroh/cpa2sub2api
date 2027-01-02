"""Static, source-linked CPAMP schema/serializer discovery; never executes TS."""
import posixpath
import re
import json


class CPAMPContractError(ValueError):
    pass


class CPAMPMetadataError(CPAMPContractError):
    def __init__(self, message, source_path):
        super().__init__(message)
        self.source_path = source_path


_IDENT = r"[A-Za-z_$][\w$]*"
_MUTATION_OPERATOR = r"(?:\*\*=|>>>=|<<=|>>=|&&=|\|\|=|\?\?=|[+*/%&|^-]=|\+\+|--|=(?!=|>))"


def _mutation_sites(code, reference):
    target = r"\s*\.\s*".join(re.escape(part) for part in reference.split("."))
    operators = r">>>=|===|!==|=>|==|!=|<=|>=|\*\*=|<<=|>>=|&&=|\|\|=|\?\?=|[+*/%&|^-]=|\+\+|--|="
    tokens = list(re.finditer(operators + "|" + _IDENT + r"|[^\s]", code))
    pairs, stack = {}, []
    for index, token in enumerate(tokens):
        value = token.group()
        if value in ("(", "[", "{"):
            stack.append((value, index))
        elif value in (")", "]", "}") and stack:
            opening, start = stack.pop()
            if {"(": ")", "[": "]", "{": "}"}[opening] == value:
                pairs[start] = index; pairs[index] = start
    def bounds(index, direction):
        if not 0 <= index < len(tokens):
            return None
        start = end = index
        value = tokens[index].group()
        if value in (")", "]", "}") and direction < 0:
            start = pairs.get(index, index)
        elif value in ("(", "[", "{") and direction > 0:
            end = pairs.get(index, index)
        elif re.fullmatch(_IDENT, value):
            if direction < 0:
                while start >= 2 and tokens[start - 1].group() == "." and re.fullmatch(_IDENT, tokens[start - 2].group()):
                    start -= 2
            else:
                while end + 2 < len(tokens) and tokens[end + 1].group() == "." and re.fullmatch(_IDENT, tokens[end + 2].group()):
                    end += 2
        return tokens[start].start(), tokens[end].end()
    sites = []
    for index, token in enumerate(tokens):
        value = token.group()
        if not re.fullmatch(_MUTATION_OPERATOR, value) and value != "delete":
            continue
        directions = (1,) if value == "delete" else (-1, 1) if value in ("++", "--") else (-1,)
        for direction in directions:
            span = bounds(index + direction, direction)
            if span and re.search(r"(?<![\w$.])" + target + r"(?![\w$])", code[span[0]:span[1]]):
                sites.append((token.start(), value)); break
    return sites


def _mask_ts(text, mask_strings):
    """Linear comment/string masking that preserves source offsets."""
    out = list(text)
    index, length = 0, len(text)
    while index < length:
        char = text[index]
        if char == "/" and index + 1 < length and text[index + 1] == "/":
            while index < length and text[index] not in "\r\n":
                out[index] = " "
                index += 1
            continue
        if char == "/" and index + 1 < length and text[index + 1] == "*":
            while index < length:
                closing = text[index:index + 2] == "*/"
                out[index] = " "
                index += 1
                if closing:
                    out[index] = " "
                    index += 1
                    break
            continue
        if char in "'\"`":
            quote = char
            if mask_strings:
                out[index] = " "
            index += 1
            while index < length:
                char = text[index]
                if char == "\\":
                    if mask_strings:
                        out[index] = " "
                        if index + 1 < length:
                            out[index + 1] = " "
                    index += 2
                    continue
                if mask_strings:
                    out[index] = " "
                index += 1
                if char == quote:
                    break
            continue
        index += 1
    return "".join(out)


def _clean(text):
    return _mask_ts(text, False)


def _code(text):
    # Remove comments before masking string literals. An apostrophe in a
    # newly added production comment must not shift every later string quote
    # and hide real function calls from the parser.
    return _mask_ts(text, True)


def _execution_code(text):
    """Keep executable template expressions, without treating literal text as code."""
    text = _clean(text)
    output = list(_code(text))
    index = 0
    while index < len(text):
        char = text[index]
        if char in "'\"":
            quote = char; index += 1
            while index < len(text):
                if text[index] == "\\": index += 2; continue
                if text[index] == quote: index += 1; break
                index += 1
        elif char == "`":
            index += 1
            while index < len(text):
                if text[index] == "\\": index += 2; continue
                if text[index] == "`": index += 1; break
                if text[index:index + 2] == "${":
                    start = index + 1
                    end = _end(text, start, "{")
                    output[start + 1:end - 1] = _execution_code(text[start + 1:end - 1])
                    index = end
                else:
                    index += 1
        else:
            index += 1
    return "".join(output)


def _end(text, start, opening=None):
    pairs, stack, quote, escaped = {"(": ")", "[": "]", "{": "}"}, [], None, False
    for index in range(start, len(text)):
        char = text[index]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in "'\"`":
            quote = char
        elif char in pairs:
            stack.append(pairs[char])
        elif char in ")]}":
            if not stack or stack.pop() != char:
                raise CPAMPContractError("unbalanced production TypeScript source")
            if opening and not stack:
                return index + 1
        elif char == ";" and not stack and not opening:
            return index
    raise CPAMPContractError("unterminated production TypeScript expression")


def _split(value):
    parts, begin, stack, quote, escaped = [], 0, [], None, False
    pairs = {"(": ")", "[": "]", "{": "}"}
    for index, char in enumerate(value):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in "'\"`":
            quote = char
        elif char in pairs:
            stack.append(pairs[char])
        elif char in ")]}":
            if not stack or stack.pop() != char:
                raise CPAMPContractError("unbalanced production TypeScript list")
        elif char == "," and not stack:
            parts.append(value[begin:index].strip())
            begin = index + 1
    if quote or stack:
        raise CPAMPContractError("unterminated production TypeScript list")
    parts.append(value[begin:].strip())
    return [part for part in parts if part]


def _string(value):
    value = value.strip()
    if not re.fullmatch(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"", value):
        raise CPAMPContractError("production schema requires a literal string")
    if "\\" in value[1:-1]:
        raise CPAMPContractError("escaped schema strings are unsupported")
    return value[1:-1]


def _object(value):
    value = value.strip()
    if not value.startswith("{"):
        raise CPAMPContractError("production object must be literal")
    end = _end(value, 0, "{")
    fields = {}
    for part in _split(value[1:end - 1]):
        match = re.match(r"\s*('[^']+'|\"[^\"]+\"|" + _IDENT + r")\s*:", part)
        if not match:
            if re.fullmatch(_IDENT, part):
                if part in fields:
                    raise CPAMPContractError("duplicate production object field")
                fields[part] = part
                continue
            raise CPAMPContractError("computed/spread production object fields are unsupported")
        key = match.group(1)
        key = _string(key) if key[:1] in "'\"" else key
        if key in fields:
            raise CPAMPContractError("duplicate production object field")
        fields[key] = part[match.end():].strip()
    return fields


def _calls(text, *, executable=False, accept_name=None):
    code = _execution_code(text) if executable else _code(text)
    for match in re.finditer(r"(?<![\w$.])(" + _IDENT + r"(?:\." + _IDENT + r")*)\s*\(", code):
        name = match.group(1)
        if accept_name is not None and not accept_name(name):
            continue
        start = match.end() - 1
        try:
            end = _end(text, start, "(")
            args = _split(text[start + 1:end - 1])
        except CPAMPContractError:
            continue
        yield {"name": name, "args": args, "start": match.start(), "end": end}


def _params(value):
    return [m.group(1) for part in _split(value)
            for m in [re.match(r"\s*(?:\.\.\.)?(" + _IDENT + r")", part)] if m]


def _arrow(value):
    if value.lstrip().startswith(("{", "[")):
        return None
    masked = _code(value)
    wrapper = bool(re.match(r"\s*" + _IDENT + r"\s*\(", masked))
    level, arrow = [], -1
    pairs_map = {"(": ")", "[": "]", "{": "}"}
    for index, char in enumerate(masked):
        if char in pairs_map:
            level.append(pairs_map[char])
        elif char in ")]}":
            if level and level[-1] == char:
                level.pop()
        elif masked[index:index + 2] == "=>" and (not level or (wrapper and level == [")"])):
            arrow = index
            break
    if arrow < 0:
        return None
    pairs = []
    for m in re.finditer(r"\(", masked[:arrow]):
        try:
            end = _end(value, m.start(), "(")
        except CPAMPContractError:
            continue
        if end <= arrow:
            pairs.append((m.start(), end))
    if pairs:
        start, end = max(pairs, key=lambda item: item[1])
        params = _params(value[start + 1:end - 1])
    else:
        m = re.search(r"(" + _IDENT + r")\s*$", masked[:arrow])
        if not m:
            return None
        params = [m.group(1)]
    start = arrow + 2
    while start < len(value) and value[start].isspace():
        start += 1
    body = value[start:]
    if body.startswith("{"):
        body = body[:_end(body, 0, "{")]
    return params, body


class _Sources:
    def __init__(self, files):
        if not isinstance(files, dict) or not files or any(not isinstance(k, str) or not isinstance(v, str) for k, v in files.items()):
            raise CPAMPContractError("CPAMP production source inventory is invalid")
        self.text = {p.replace("\\", "/"): _clean(v) for p, v in files.items()}
        if len(self.text) != len(files):
            raise CPAMPContractError("duplicate normalized production source path")
        self.declarations, self.imports, self.used, self.shapes = {}, {}, set(), {}
        self._resolve_cache, self._vite_cache = {}, {}
        for path, text in self.text.items():
            code, table = _code(text), {}
            depth, depth_start = 0, 0
            for m in re.finditer(r"\b(?:const|let|var)\s+(" + _IDENT + r")\b[^=;]*=", code):
                depth += code.count("{", depth_start, m.start()) - code.count("}", depth_start, m.start())
                depth_start = m.start()
                try:
                    start = m.end()
                    while start < len(text) and text[start].isspace():
                        start += 1
                    expr = text[start:_end(text, start)]
                    parsed = _arrow(expr)
                except CPAMPContractError:
                    continue
                row = {"path": path, "name": m.group(1), "expr": expr,
                       "body": parsed[1] if parsed else None, "params": parsed[0] if parsed else [],
                       "declaration_kind": code[m.start():m.end()].split(None, 1)[0],
                       "declaration_depth": depth}
                if parsed:
                    prefix = expr[:expr.rfind(parsed[1])].strip()
                    row["params_source"] = prefix.rsplit("=>", 1)[0].strip()
                table.setdefault(row["name"], []).append(row)
            depth, depth_start = 0, 0
            for m in re.finditer(r"\bfunction\s+(" + _IDENT + r")\s*(?:<[^<>]*>)?\s*\(", code):
                depth += code.count("{", depth_start, m.start()) - code.count("}", depth_start, m.start())
                depth_start = m.start()
                try:
                    start = m.end() - 1
                    end = _end(text, start, "(")
                    brace = code.find("{", end)
                    if brace < 0:
                        continue
                    if code[end:brace].strip() == ":":
                        brace = code.find("{", _end(text, brace, "{"))
                    if brace < 0:
                        continue
                    body = text[brace:_end(text, brace, "{")]
                except CPAMPContractError:
                    continue
                row = {"path": path, "name": m.group(1), "expr": body, "body": body,
                       "params": _params(text[start + 1:end - 1]), "params_source": text[start + 1:end - 1],
                       "declaration_kind": "function", "declaration_depth": depth}
                table.setdefault(row["name"], []).append(row)
            self.declarations[path] = table
            imports = {}
            for m in re.finditer(r"\bimport\s+(?!type\b)\{([^}]*)\}\s+from\s*('[^']+'|\"[^\"]+\")", text):
                if not code.startswith("import", m.start()):
                    continue
                for item in _split(m.group(1)):
                    match = re.fullmatch(r"(?:type\s+)?(" + _IDENT + r")(?:\s+as\s+(" + _IDENT + r"))?", item)
                    if match and not item.startswith("type "):
                        imports[match.group(2) or match.group(1)] = (_string(m.group(2)), match.group(1))
            self.imports[path] = imports

    def resolve(self, path, name, seen=None):
        if seen is None:
            key = (path, name)
            if key in self._resolve_cache:
                return self._resolve_cache[key]
            row = self._resolve(path, name, None)
            self._resolve_cache[key] = row
            return row
        return self._resolve(path, name, seen)

    def _resolve(self, path, name, seen):
        if not re.fullmatch(_IDENT, name):
            return None
        seen = set() if seen is None else set(seen)
        identity = (path, name)
        if identity in seen:
            raise CPAMPContractError("recursive production declaration reference")
        seen.add(identity)
        values = self.declarations.get(path, {}).get(name, [])
        if values:
            if len(values) != 1:
                raise CPAMPContractError("ambiguous production declaration: " + name)
            row = values[0]
            if re.fullmatch(_IDENT, row["expr"].strip()):
                return self.resolve(path, row["expr"].strip(), seen)
            return row
        imported = self.imports.get(path, {}).get(name)
        if imported:
            module, original = imported
            if module.startswith("."):
                stem = posixpath.normpath(posixpath.join(posixpath.dirname(path), module))
                options = (stem, stem + ".ts", stem + ".tsx", stem + ".js", stem + ".jsx",
                           stem + "/index.ts", stem + "/index.tsx")
                candidates = [p for p in self.text if p in options]
            elif module.startswith("@/"):
                resolver = _configuration_ancestor(self.text, path, "tsconfig.json")
                if resolver:
                    metadata = set()
                    aliases = _configuration_ts_options(self.text, resolver, metadata)
                    targets = []
                    for alias, destination in aliases.items():
                        match = re.fullmatch("^" + re.escape(alias).replace(r"\*", "(.*)") + "$", module)
                        if match:
                            targets.append(destination.replace("*", match.group(1)) if "*" in alias else destination)
                    if len(set(targets)) != 1 or targets[0] != _configuration_vite_target(
                            self.text, path, module, metadata, self._vite_cache):
                        raise CPAMPContractError("production import compiler/bundler binding is unverified")
                    candidates = [_configuration_local(self.text, targets[0])]
                else:
                    # Old selected-file evidence can still be inspected. Its
                    # configuration compatibility reader requires real resolver
                    # metadata and never admits this fallback as current proof.
                    tail = "/src/" + module[2:]
                    candidates = [p for p in self.text if any(p.endswith(tail + suffix) for suffix in (".ts", ".tsx", ".js", ".jsx", "/index.ts"))]
            else:
                return None
            if not candidates:
                return None
            if len(candidates) != 1:
                raise CPAMPContractError("imported production source is unavailable or ambiguous")
            return self.resolve(candidates[0], original, seen)
        return None

    def callable(self, path, name):
        values = self.declarations.get(path, {}).get(name, [])
        if values and not any(v["body"] is not None or re.fullmatch(_IDENT, v["expr"].strip()) for v in values):
            return None
        row = self.resolve(path, name)
        return row if row and row["body"] is not None else None

    def targets(self, path, name, row):
        imported = self.imports.get(path, {}).get(name)
        aliases = self.declarations.get(path, {}).get(name, [])
        possible = (name == row["name"] and path == row["path"]
                    or imported is not None and imported[1] == row["name"]
                    or path == row["path"] and any(v["expr"].strip() == row["name"] for v in aliases))
        return possible and self.callable(path, name) is row

    def string(self, path, expression, mark=True):
        value = expression.strip()
        if re.fullmatch(_IDENT, value):
            row = self.resolve(path, value)
            if row is None or row["body"] is not None:
                raise CPAMPContractError("production string constant is unavailable")
            if mark:
                self.used.update((path, row["path"]))
            value = row["expr"]
        return _string(value)

    def functions(self):
        for table in self.declarations.values():
            for values in table.values():
                for row in values:
                    if row["body"] is not None:
                        yield row

    def array(self, path, name, seen=None, mark=True):
        seen = set() if seen is None else set(seen)
        row = self.resolve(path, name)
        if not row:
            raise CPAMPContractError("production schema array is unavailable")
        identity = (row["path"], row["name"])
        if identity in seen:
            raise CPAMPContractError("recursive production schema array")
        seen.add(identity)
        value = row["expr"].strip()
        if not value.startswith("["):
            raise CPAMPContractError("production schema array is not literal")
        end = _end(value, 0, "[")
        if value[end:].strip() not in ("", "as const"):
            raise CPAMPContractError("production schema array has unsupported expressions")
        result = []
        for part in _split(value[1:end - 1]):
            if re.fullmatch(r"\.\.\." + _IDENT, part):
                result.extend(self.array(row["path"], part[3:], seen, mark=mark))
            else:
                result.append(_string(part))
        if mark:
            self.used.update((path, row["path"]))
        return list(dict.fromkeys(result))

    def refs(self, path, text):
        result = {}
        names = set()
        for call in _calls(text):
            if "." not in call["name"]:
                names.add(call["name"])
            names.update(arg for arg in call["args"] if re.fullmatch(_IDENT, arg))
        for name in names:
            row = self.callable(path, name)
            if row:
                result[(row["path"], row["name"])] = row
        return list(result.values())

    def shape(self, row):
        identity = (row["path"], row["name"])
        if identity in self.shapes:
            return self.shapes[identity]
        body, code = row["body"], _code(row["body"])
        returned = set(re.findall(r"\breturn\s+(" + _IDENT + r")\s*[;}]", code))
        objects = []
        for name in returned:
            match = re.search(r"\b(?:const|let|var)\s+" + re.escape(name) + r"\b[^=;]*=\s*\{", code)
            if match:
                start = match.end() - 1
                objects.append((name, _object(body[start:_end(body, start, "{")])))
        if not objects:
            for m in re.finditer(r"\breturn\s*\{", code):
                depth = code[:m.start()].count("{") - code[:m.start()].count("}")
                if body.lstrip().startswith("{") and depth != 1:
                    continue
                start = m.end() - 1
                objects.append((None, _object(body[start:_end(body, start, "{")])))
        if not objects:
            # Some serializers build a local payload object and return it
            # through a source-defined helper that preserves the enumerable
            # payload fields (and may attach non-enumerable metadata). Use the
            # local object only when the serializer's final return calls a
            # resolvable production function with that object as an argument.
            returns = list(re.finditer(r"\breturn\b", code))
            if returns:
                call_match = re.match(r"\s*(?:await\s+)?(" + _IDENT + r")\s*\(",
                                      code[returns[-1].end():])
                if call_match:
                    call_start = returns[-1].end() + call_match.start(1)
                    helper = next((call for call in _calls(body)
                                   if call["start"] == call_start), None)
                    helper_known = bool(
                        helper and (
                            self.declarations.get(row["path"], {}).get(helper["name"])
                            or self.imports.get(row["path"], {}).get(helper["name"])))
                    if helper_known:
                        assigned = {}
                        for match in re.finditer(
                                r"\b(?:const|let|var)\s+(" + _IDENT + r")\b[^=;]*=\s*\{",
                                code):
                            start = body.find("{", match.end() - 1)
                            assigned[match.group(1)] = (start, _object(
                                body[start:_end(body, start, "{")]))
                        used = [arg.strip() for arg in helper["args"]
                                if arg.strip() in assigned]
                        if len(used) == 1:
                            objects.append((used[0], assigned[used[0]][1]))
        if not objects:
            # A wrapper may delegate to a same-module base serializer, then
            # delete a bounded set of fields. Only accept an exact forwarding
            # call and pure deletes; additions or transformed arguments would
            # require separate semantic proof.
            for variable in returned:
                assignment = re.search(
                    r"\b(?:const|let|var)\s+" + re.escape(variable)
                    + r"\b[^=;]*=\s*(" + _IDENT + r")\s*\(([^;]*?)\)\s*;",
                    code)
                if not assignment:
                    continue
                base_row = self.callable(row["path"], assignment.group(1))
                base_shape = self.shape(base_row) if base_row else None
                if not base_shape or base_shape["array"]:
                    continue
                forwarded = [part.strip() for part in _split(assignment.group(2))]
                if forwarded != row["params"] or base_row["params"] != row["params"]:
                    continue
                return_positions = list(re.finditer(
                    r"\breturn\s+" + re.escape(variable) + r"\s*[;}]", code))
                if len(return_positions) != 1:
                    continue
                between = _clean(body)[assignment.end():return_positions[0].start()]
                deleted, remainder = set(), between
                delete_pattern = re.compile(
                    r"\bdelete\s+" + re.escape(variable)
                    + r"(?:\s*\.\s*(" + _IDENT + r")|\[\s*(['\"])([^'\"]+)\2\s*\])\s*;")
                for match in list(delete_pattern.finditer(remainder)):
                    key = match.group(1) or match.group(3)
                    if key not in base_shape["expressions"]:
                        raise CPAMPContractError("serializer deletes an unknown field: " + key)
                    deleted.add(key)
                remainder = delete_pattern.sub("", remainder)
                if remainder.strip():
                    continue
                expressions = {key: value for key, value in base_shape["expressions"].items()
                               if key not in deleted}
                if not expressions:
                    continue
                result = {"fields": sorted(expressions), "expressions": expressions,
                          "array": False, "row": base_shape["row"]}
                self.shapes[identity] = result
                return result
        if not objects and not body.lstrip().startswith("{"):
            for m in re.finditer(r"(?:=>\s*\(|^\s*\()\s*\{", code):
                start = m.end() - 1
                objects.append((None, _object(body[start:_end(body, start, "{")])))
        if not objects:
            self.shapes[identity] = None
            return None
        if len(objects) != 1:
            raise CPAMPContractError("ambiguous returned production object")
        variable, expressions = objects[0]
        if variable:
            pattern = r"\b" + re.escape(variable) + r"(?:\.(" + _IDENT + r")|\s*\[([^\]]*)\])\s*=(?!=)\s*"
            for m in re.finditer(pattern, body):
                if not code[m.start():].startswith(variable):
                    continue
                if m.group(1):
                    key = m.group(1)
                else:
                    try:
                        key = self.string(row["path"], m.group(2))
                    except CPAMPContractError:
                        concrete = any(x.group(1) or (x.group(2) or "").strip().startswith(("'", '"')) for x in re.finditer(pattern, body) if code[x.start():].startswith(variable))
                        if not expressions and not concrete and _record_map_key(code, m.group(2).strip()):
                            # Dynamic record maps (e.g. exclusion maps) are not
                            # arrays of concrete provider records. Their raw
                            # values remain the CPA document validator's job.
                            self.shapes[identity] = None
                            return None
                        raise
                # An assignment can end at a closing if-block, without ';'.
                remainder = body[m.end():]
                semicolon = _code(remainder).find(";")
                if semicolon < 0:
                    raise CPAMPContractError("serializer assignment has no statement boundary")
                expressions[key] = remainder[:semicolon].strip()
        if not expressions:
            self.shapes[identity] = None
            return None
        array = bool(re.search(r"\.map\s*\(", code)) and (not body.lstrip().startswith("{") or bool(re.search(r"\breturn\s+[^;{}]*\.map\s*\(", code)))
        result = {"fields": sorted(expressions), "expressions": expressions, "array": array, "row": row}
        self.shapes[identity] = result
        return result


def _literal_object(value):
    try:
        return _object(value)
    except CPAMPContractError:
        return {}


def _record_map_key(code, key):
    if not re.fullmatch(_IDENT, key):
        return False
    for loop in re.finditer(r"Object\.entries\s*\([\s\S]*?\)\s*\.forEach\s*\(\s*\(\s*\[\s*(" + _IDENT + r")\s*,\s*" + _IDENT + r"\s*\]\s*\)\s*=>", code):
        input_key = loop.group(1)
        if key == input_key or re.search(r"\b(?:const|let|var)\s+" + re.escape(key) + r"\b[^=;]*=\s*String\s*\(\s*" + re.escape(input_key) + r"\b", code):
            return True
    return False


def _calls_with_type_arguments(text, accept_name=None):
    code = _code(text)
    pattern = r"(?<![\w$.])(" + _IDENT + r"(?:\." + _IDENT + r")*)\s*(?:<[^<>(){};]*>)?\s*\("
    for match in re.finditer(pattern, code):
        name = match.group(1)
        if accept_name is not None and not accept_name(name):
            continue
        start = match.end() - 1
        try:
            end = _end(text, start, "(")
            arguments = _split(text[start + 1:end - 1])
        except CPAMPContractError:
            continue
        yield {"name": name, "args": arguments, "start": match.start(), "end": end}


def _local_assignments(body):
    result = {}
    for match in re.finditer(r"\b(?:const|let|var)\s+(" + _IDENT + r")\b[^=;]*=\s*", _code(body)):
        try:
            result[match.group(1)] = body[match.end():_end(body, match.end())].strip()
        except CPAMPContractError:
            continue
    return result


def _resolve_alias(expression, outer, local, seen=None):
    expression = expression.strip()
    seen = set() if seen is None else set(seen)
    while re.fullmatch(_IDENT, expression) and (expression in outer or expression in local):
        if expression in seen:
            raise CPAMPContractError("recursive wrapper expression")
        seen.add(expression)
        expression = (local[expression] if expression in local else outer[expression]).strip()
    return expression


def _simple_call(expression):
    expression = expression.strip()
    match = re.match(r"^(" + _IDENT + r")\s*(?:<[^<>(){};]*>)?\s*\(", expression)
    if not match:
        return None
    start = match.end() - 1
    try:
        end = _end(expression, start, "(")
    except CPAMPContractError:
        return None
    if expression[end:].strip():
        return None
    return match.group(1), _split(expression[start + 1:end - 1])


def _ternary_parts(value):
    masked = _code(value)
    stack, question, nested = [], None, 0
    for index, char in enumerate(masked):
        if char in "([{":
            stack.append(char)
        elif char in ")]}":
            if stack:
                stack.pop()
        elif not stack:
            if char == "?":
                if masked[index + 1:index + 2] in (".", "?"):
                    continue
                if question is None:
                    question = index
                else:
                    nested += 1
            elif char == ":" and question is not None:
                if nested:
                    nested -= 1
                else:
                    return (value[:question].strip(), value[question + 1:index].strip(),
                            value[index + 1:].strip())
    return None


def _header_filter_only_skips_content_type(sources, row):
    if not row["params"]:
        return False
    body = re.sub(r"\s+", "", row["body"])
    pattern = (
        r"^\{if\(!(?P<h>" + _IDENT + r")\|\|typeof(?P=h)!=='object'\)return(?P=h);"
        r"const(?P<n>" + _IDENT + r")(?::[^=;]+)?=\{\};"
        r"for\(const\[(?P<k>" + _IDENT + r"),(?P<v>" + _IDENT + r")\]ofObject\.entries\((?P=h)\)\)\{"
        r"if\((?P=k)\.toLowerCase\(\)===(?P<lit>'[^']*'|\"[^\"]*\")\)continue;"
        r"(?P=n)\[(?P=k)\]=(?P=v);\}"
        r"return(?P=n)(?:as[^;]*)?;\}$"
    )
    match = re.fullmatch(pattern, body)
    if match is None or match.group("h") != row["params"][0]:
        return False
    try:
        removed = _string(match.group("lit"))
    except CPAMPContractError:
        return False
    return removed.lower() != "content-type"


def _config_transform_preserves_headers(sources, row, seen=None):
    if row["body"] is None or not row["params"]:
        return False
    identity = (row["path"], row["name"])
    seen = set() if seen is None else set(seen)
    if identity in seen:
        return False
    seen.add(identity)
    code, body, param = _code(row["body"]), row["body"], row["params"][0]
    variable = literal = None
    for match in re.finditer(r"\b(?:const|let|var)\s+(" + _IDENT + r")\b[^=;]*=\s*\{", code):
        start = match.end() - 1
        candidate = body[start:_end(body, start, "{")]
        parts = _split(candidate[1:-1])
        spread = re.compile(r"^\.\.\.\s*(?:\(\s*" + re.escape(param)
                            + r"\s*\|\|\s*\{\s*\}\s*\)|" + re.escape(param) + r")$")
        if sum(1 for part in parts if spread.fullmatch(part)) == 1:
            variable, literal = match.group(1), parts
            break
    if variable is None:
        return False
    for part in literal:
        if part.startswith("..."):
            continue
        match = re.match(r"\s*(['\"]?)(" + _IDENT + r")\1\s*:", part)
        if match and match.group(2).lower() == "headers":
            return False
    if not re.search(r"\breturn\s+" + re.escape(variable) + r"\b", code):
        return False
    guard = re.compile(r"if\s*\(\s*!\s*" + re.escape(param)
                       + r"\s*\)\s*return\s+(?:undefined|null)\s*;?")
    remaining_code = guard.sub("", code)
    returns = re.findall(r"\breturn\s+([^;\n}]+)", remaining_code)
    if not returns or any(not re.match(r"\s*" + re.escape(variable) + r"\b", value)
                          for value in returns):
        return False
    compact = re.sub(r"\s+", "", remaining_code)
    header_pattern = re.compile(
        r"if\(" + re.escape(variable) + r"\.headers\)\{"
        + re.escape(variable) + r"\.headers=(" + _IDENT + r")\(\s*"
        + re.escape(variable) + r"\.headers\s*\);?\}"
    )
    for match in header_pattern.finditer(compact):
        helper = sources.resolve(row["path"], match.group(1))
        if (not helper or helper["body"] is None
                or not _header_filter_only_skips_content_type(sources, helper)):
            return False
        sources.used.add(helper["path"])
    remaining = header_pattern.sub("", compact)
    if "headers" in remaining:
        return False
    sources.used.add(row["path"])
    return True


def _expression_truthiness(sources, path, expression, outer, local, seen=None):
    expression = _resolve_alias(expression, outer, local)
    if expression.startswith(("{", "[")):
        return True
    try:
        return bool(_string(expression))
    except CPAMPContractError:
        pass
    if expression in ("true", "false"):
        return expression == "true"
    if expression in ("null", "undefined"):
        return False
    if re.fullmatch(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)", expression):
        return float(expression) != 0
    ternary = _ternary_parts(expression)
    if ternary:
        condition, yes, no = ternary
        truth = _expression_truthiness(sources, path, condition, outer, local, seen)
        if truth is True:
            return _expression_truthiness(sources, path, yes, outer, local, seen)
        if truth is False:
            return _expression_truthiness(sources, path, no, outer, local, seen)
        return None
    call = _simple_call(expression)
    if call and len(call[1]) == 1:
        row = sources.resolve(path, call[0])
        if row and row["body"] is not None:
            seen = set() if seen is None else set(seen)
            identity = (row["path"], row["name"])
            if identity in seen:
                return None
            next_seen = seen | {identity}
            if (_config_transform_preserves_headers(sources, row, seen)
                    and _expression_truthiness(sources, path, call[1][0], outer, local,
                                               next_seen) is True):
                return True
    return None


def _config_content_types(sources, path, expression, outer, local, seen=None):
    expression = _resolve_alias(expression, outer, local)
    if expression.startswith("{"):
        try:
            fields = _object(expression)
        except CPAMPContractError:
            return None
        headers = fields.get("headers")
        if headers is None:
            return set()
        if not headers.strip().startswith("{"):
            return None
        try:
            header_fields = _object(headers)
        except CPAMPContractError:
            return None
        values = set()
        for key, value in header_fields.items():
            if key.lower() != "content-type":
                continue
            try:
                values.add(sources.string(path, value, mark=False))
            except CPAMPContractError:
                return None
        return values
    ternary = _ternary_parts(expression)
    if ternary:
        condition, yes, no = ternary
        truth = _expression_truthiness(sources, path, condition, outer, local)
        branches = (yes,) if truth is True else (no,) if truth is False else (yes, no)
        result = set()
        for branch in branches:
            value = _config_content_types(sources, path, branch, outer, local, seen)
            if value is None:
                return None
            result.update(value)
        return result
    call = _simple_call(expression)
    if call and len(call[1]) == 1:
        row = sources.resolve(path, call[0])
        if (row and row["body"] is not None
                and _config_transform_preserves_headers(sources, row, seen)):
            return _config_content_types(sources, path, call[1][0], outer, local, seen)
    return None


def _expression_put_calls(expression):
    return [call for call in _calls_with_type_arguments(expression)
            if "." in call["name"] and call["name"].rsplit(".", 1)[1] == "put"]


def _branch_put_writes(sources, path, expression, outer, local):
    expression = expression.strip()
    ternary = _ternary_parts(expression)
    if ternary:
        condition, yes, no = ternary
        truth = _expression_truthiness(sources, path, condition, outer, local)
        branches = (yes,) if truth is True else (no,) if truth is False else (yes, no)
        result = []
        for branch in branches:
            result.extend(_branch_put_writes(sources, path, branch, outer, local))
        return result
    calls = _expression_put_calls(expression)
    if len(calls) != 1 or len(calls[0]["args"]) < 2:
        raise CPAMPContractError("CPAMP wrapped PUT call is missing or ambiguous")
    arguments = calls[0]["args"]
    endpoint = _resolve_alias(arguments[0], outer, local)
    try:
        endpoint = _string(endpoint)
    except CPAMPContractError:
        raise CPAMPContractError("CPAMP wrapped PUT endpoint is not a literal") from None
    data = re.sub(r"\s+", "", _resolve_alias(arguments[1], outer, local))
    content_types = set()
    if len(arguments) >= 3:
        content_types = _config_content_types(
            sources, path, arguments[2], outer, local)
        if content_types is None:
            raise CPAMPContractError("CPAMP wrapped PUT Content-Type is unverified")
    return [{"endpoint": endpoint, "data": data, "content_types": content_types}]


def _wrapper_put_writes(sources, path, row, arguments):
    outer = dict(zip(row["params"], arguments))
    local = _local_assignments(row["body"])
    fallback = []
    for call in _calls_with_type_arguments(row["body"]):
        for argument in call["args"]:
            if not argument.lstrip().startswith("{"):
                continue
            try:
                fields = _object(argument)
            except CPAMPContractError:
                continue
            if "v8" in fields and "v0" in fields:
                fallback.append((call, fields))
    if len(fallback) != 1:
        raise CPAMPContractError("CPAMP fallback wrapper definition is missing or ambiguous")
    call, fields = fallback[0]
    dispatch = sources.resolve(path, call["name"]) if "." not in call["name"] else None
    if (not dispatch or dispatch["body"] is None or not dispatch["params"]):
        raise CPAMPContractError("CPAMP fallback transport is not locally defined")
    option_name = dispatch["params"][0]
    dispatch_code = _code(dispatch["body"])
    if not (re.search(r"\b" + re.escape(option_name) + r"\s*\.\s*v8\s*\(", dispatch_code)
            and re.search(r"\b" + re.escape(option_name) + r"\s*\.\s*v0\s*\(", dispatch_code)):
        raise CPAMPContractError("CPAMP fallback transport does not dispatch both PUT branches")
    sources.used.add(dispatch["path"])
    branches = {}
    for key in ("v8", "v0"):
        arrow = _arrow(fields[key])
        if arrow is None or arrow[0]:
            raise CPAMPContractError("CPAMP fallback wrapper has an unsupported branch arrow")
        branches[key] = arrow[1]
    all_puts = [call for call in _calls_with_type_arguments(row["body"])
                if "." in call["name"] and call["name"].rsplit(".", 1)[1] == "put"]
    if len(all_puts) != sum(len(_expression_put_calls(value)) for value in branches.values()):
        raise CPAMPContractError("CPAMP fallback wrapper has an unproven PUT branch")
    writes = []
    for key in ("v8", "v0"):
        writes.extend(_branch_put_writes(sources, row["path"], branches[key], outer, local))
    if not writes:
        raise CPAMPContractError("CPAMP fallback wrapper has no PUT call")
    endpoint = writes[0]["endpoint"]
    data = writes[0]["data"]
    content_types = writes[0]["content_types"]
    if any(item["endpoint"] != endpoint or item["data"] != data
           or item["content_types"] != content_types for item in writes[1:]):
        raise CPAMPContractError("CPAMP fallback wrapper branches disagree")
    if len(content_types) != 1:
        raise CPAMPContractError("CPAMP fallback PUT Content-Type is missing or ambiguous")
    media = next(iter(content_types))
    if "yaml" not in media.lower():
        return []
    sources.used.add(row["path"])
    return [(endpoint, media, row["path"], [arguments[0]])]


def _yaml_transport(sources):
    reads, writes = [], []
    for path, text in sources.text.items():
        for call in _calls(text, accept_name=lambda name: "." in name):
            args = call["args"]
            if len(args) < 2:
                continue
            method = call["name"].rsplit(".", 1)[1]
            try:
                endpoint = sources.string(path, args[0], mark=False)
            except CPAMPContractError:
                continue
            if method.lower() not in ("post", "put", "patch", "delete"):
                options = _literal_object(args[1])
                try:
                    as_text = sources.string(path, options.get("responseType", ""), mark=False) == "text"
                except CPAMPContractError:
                    as_text = False
                read_headers = _literal_object(options.get("headers", ""))
                accepts_yaml = any("yaml" in sources.string(path, v, mark=False).lower() for k, v in read_headers.items() if k.lower() == "accept")
                if as_text and accepts_yaml:
                    reads.append((endpoint, path, [args[0], options["responseType"]] + [v for k, v in read_headers.items() if k.lower() == "accept"]))
            if method == "put" and len(args) >= 3 and re.fullmatch(_IDENT, args[1]):
                headers = _literal_object(_literal_object(args[2]).get("headers", ""))
                media = [v for k, v in headers.items() if k.lower() == "content-type"]
                if len(media) == 1:
                    content_type = sources.string(path, media[0], mark=False)
                    if "yaml" in content_type.lower():
                        writes.append((endpoint, content_type, path, [args[0], media[0]]))
        for call in _calls(text, accept_name=lambda name: "." not in name):
            joined = " ".join(call["args"])
            try:
                row = sources.callable(path, call["name"])
            except CPAMPContractError:
                if (re.search(r"content-type", joined, re.I)
                        and re.search(r"yaml", joined, re.I)):
                    raise
                continue
            if not row or not row["body"] or not call["args"]:
                continue
            if not re.search(r"\.\s*put\s*(?:<[^>]*>)?\s*\(", _code(row["body"])):
                continue
            try:
                sources.string(path, call["args"][0], mark=False)
            except CPAMPContractError:
                continue
            try:
                wrapped = _wrapper_put_writes(sources, path, row, call["args"])
            except CPAMPContractError:
                if (re.search(r"content-type", joined, re.I)
                        and re.search(r"yaml", joined, re.I)):
                    raise
                continue
            writes.extend(wrapped)
    pairs = {(ep, media, rp, wp) for ep, rp, _ in reads for other, media, wp, _ in writes if ep == other}
    if len(pairs) != 1:
        raise CPAMPContractError("CPAMP YAML text transport is missing or ambiguous")
    endpoint, media, read_path, write_path = pairs.pop()
    sources.used.update((read_path, write_path))
    for ep, path, expressions in reads:
        if ep == endpoint and path == read_path:
            for expr in expressions:
                sources.string(path, expr)
    for ep, content_type, path, expressions in writes:
        if ep == endpoint and content_type == media and path == write_path:
            for expr in expressions:
                sources.string(path, expr)
    return {"path": endpoint, "content_type": media, "read_as_text": True, "preserve_document": True}


def _prefix_proven(row):
    if len(row["params"]) < 2:
        return False
    path, prefix = map(re.escape, row["params"][:2])
    code = _code(row["body"])
    guard = (re.search(path + r"\.length\s*<\s*" + prefix + r"\.length\s*\)\s*return\s+false", code)
             or re.search(prefix + r"\.length\s*<=\s*" + path + r"\.length", code))
    every = re.search(prefix + r"\.every\s*\(\s*\(?\s*(" + _IDENT + r")\s*,\s*(" + _IDENT + r")\s*\)?\s*=>\s*" + path + r"\s*\[\s*\2\s*\]\s*===\s*\1", code)
    return bool(guard and every)


def _layout(sources):
    candidates = []
    for lookup in sources.functions():
        code = _code(lookup["body"])
        for loop in re.finditer(r"for\s*\(\s*(?:const|let|var)\s+(" + _IDENT + r")\s+of\s+(" + _IDENT + r")\s*\)", code):
            item, table_name = loop.groups()
            comparison = re.search(r"\b" + re.escape(item) + r"\.(" + _IDENT + r")\.length\s*>\s*(" + _IDENT + r")\.\1\.length", code)
            if not comparison:
                continue
            legacy, best = comparison.group(1), comparison.group(2)
            if not re.search(r"\b" + re.escape(best) + r"\s*=\s*" + re.escape(item) + r"\b", code) or not re.search(r"return\s+" + re.escape(best) + r"\s*[;}]", code):
                continue
            guard = re.search(r"if\s*\(\s*!\s*(" + _IDENT + r")\s*\(\s*(" + _IDENT + r")\s*,\s*" + re.escape(item) + r"\." + re.escape(legacy) + r"\s*\)\s*\)\s*continue", code)
            if not guard:
                continue
            prefix = sources.callable(lookup["path"], guard.group(1))
            if not prefix or not _prefix_proven(prefix):
                continue
            table = sources.resolve(lookup["path"], table_name)
            if not table or not table["expr"].strip().startswith("["):
                continue
            for mapper in sources.functions():
                mc = _code(mapper["body"])
                for binding in re.finditer(r"\b(?:const|let|var)\s+(" + _IDENT + r")\b[^=;]*=\s*(" + _IDENT + r")\s*\(\s*(" + _IDENT + r")\s*\)", mc):
                    chosen, finder, path = binding.groups()
                    if not sources.targets(mapper["path"], finder, lookup):
                        continue
                    output = re.search(r"return\s*\[\s*\.\.\." + re.escape(chosen) + r"\.(" + _IDENT + r")\s*,\s*\.\.\." + re.escape(path) + r"\.slice\(\s*" + re.escape(chosen) + r"\." + re.escape(legacy) + r"\.length\s*\)\s*\]", mc)
                    untouched = re.search(r"if\s*\(\s*!" + re.escape(chosen) + r"\s*\)\s*return\s+" + re.escape(path) + r"\b", mc)
                    if not output or not untouched:
                        continue
                    canonical = output.group(1)
                    value = table["expr"].strip()
                    end = _end(value, 0, "[")
                    if value[end:].strip() not in ("", "as const"):
                        raise CPAMPContractError("layout table has unsupported expressions")
                    mappings = []
                    for entry in _split(value[1:end - 1]):
                        props = _object(entry)
                        mapping = {}
                        for role, key in (("legacy", legacy), ("canonical", canonical)):
                            raw = props.get(key, "").strip()
                            if not raw.startswith("["):
                                raise CPAMPContractError("layout path is not a literal array")
                            stop = _end(raw, 0, "[")
                            parts = [_string(v) for v in _split(raw[1:stop - 1])]
                            if not parts or any(not p for p in parts):
                                raise CPAMPContractError("layout path is empty")
                            mapping[role] = parts
                        mappings.append(mapping)
                    candidates.append((lookup, mapper, prefix, table, mappings))
    if len(candidates) != 1:
        raise CPAMPContractError("CPAMP longest-prefix/suffix layout is missing or ambiguous")
    lookup, mapper, prefix, table, mappings = candidates[0]
    sources.used.update(row["path"] for row in (lookup, mapper, prefix, table))
    return mapper, mappings


def _yaml_editor(sources, mapper):
    found = []
    for row in sources.functions():
        if not row["params"]:
            continue
        original, code = row["params"][0], _code(row["body"])
        parsed = []
        for m in re.finditer(r"\b(?:const|let|var)\s+(" + _IDENT + r")\b[^=;]*=\s*(" + _IDENT + r")\s*\(\s*" + re.escape(original) + r"\b", code):
            variable, parser = m.groups()
            if sources.imports[row["path"]].get(parser) == ("yaml", "parseDocument"):
                parsed.append(variable)
        stringified = any(re.search(r"\b" + re.escape(v) + r"\.toString\s*\(", code) for v in parsed)
        error_guard = any(re.search(r"\b" + re.escape(v) + r"\.errors\.length", code) for v in parsed)
        # Newer editors always return a serialized variable assigned from
        # parsed.toString(...); older ones could return the original text when
        # no edits were needed. Accept either, but require the serialized
        # document to actually flow to a return, not merely be computed.
        serialized = set()
        for v in parsed:
            for m in re.finditer(
                    r"\b(?:const|let|var)\s+(" + _IDENT + r")\b[^=;]*=\s*"
                    + re.escape(v) + r"\.toString\s*\(", code):
                serialized.add(m.group(1))
        returned_serialized = bool(
            any(re.search(r"\breturn\s+" + re.escape(v) + r"\.toString\s*\(", code)
                for v in parsed)
            or any(re.search(r"\breturn\s+" + re.escape(v) + r"\b", code)
                   for v in serialized))
        returned_original = bool(
            re.search(r"\breturn\s+" + re.escape(original) + r"\b", code))
        if not stringified or not error_guard or not (returned_serialized or returned_original):
            continue
        used = any(sources.targets(row["path"], call["name"], mapper) for call in _calls(row["body"]) if "." not in call["name"])
        if used:
            found.append(row)
    if len(found) != 1:
        raise CPAMPContractError("CPAMP YAML document editor is missing or ambiguous")
    sources.used.add(found[0]["path"])


def _api_write_helpers(sources):
    """Find source functions that directly issue provider data PUT requests."""
    direct = {"apiClient.put": "v0", "apiClient.putV8": "v8", "apiClient.putRawV8": "v8"}
    result = {}
    for path, text in sources.text.items():
        if "apiClient.put" not in text:
            continue
        for rows in sources.declarations.get(path, {}).values():
            for row in rows:
                if row["body"] is None:
                    continue
                calls = (list(_calls(row["body"]))
                         + list(_calls_with_type_arguments(row["body"])))
                kinds = {direct[call["name"]] for call in calls if call["name"] in direct}
                if kinds:
                    result[(row["path"], row["name"])] = {"row": row, "kinds": kinds}
    return result


def _block_object_methods(sources, needles):
    """Yield block-bodied arrow properties (e.g. public provider API methods)."""
    pattern = (r"(?m)(?:^|[,{]\s*)(" + _IDENT + r")\s*:\s*(?:async\s*)?"
               r"\(([^()]*)\)\s*(?::[^{}=]+)?=>\s*\{")
    for path, text in sources.text.items():
        if not any(name in text for name in needles):
            continue
        code = _code(text)
        for match in re.finditer(pattern, code):
            start = match.end() - 1
            try:
                end = _end(text, start, "{")
            except CPAMPContractError:
                continue
            yield {"path": path, "name": match.group(1),
                   "params": _params(match.group(2)),
                   "body": text[start + 1:end]}


def _destructured_locals(body, parameter):
    code = _code(body)
    matches = list(re.finditer(
        r"\b(?:const|let|var)\s*\{([^}]*)\}\s*=\s*" + re.escape(parameter)
        + r"\s*;", code))
    if len(matches) != 1:
        return None
    local = {}
    try:
        parts = _split(matches[0].group(1))
    except CPAMPContractError:
        return None
    for part in parts:
        part = part.strip()
        if not part or part.startswith("..."):
            return None
        if ":" in part:
            key, value = (piece.strip() for piece in part.split(":", 1))
        else:
            key = value = part
        if not re.fullmatch(_IDENT, key) or not re.fullmatch(_IDENT, value):
            return None
        local[key] = value
    return local


def _argument_references(value, variable):
    return bool(re.search(r"(?<![\w$])" + re.escape(variable) + r"(?![\w$])", value))


def _field_writers(sources, shape):
    row, local = shape["row"], {}
    for m in re.finditer(r"\b(?:const|let|var)\s+(" + _IDENT + r")\b[^=;]*=\s*", _code(row["body"])):
        try:
            local[m.group(1)] = row["body"][m.end():_end(row["body"], m.end())].strip()
        except CPAMPContractError:
            continue
    result = {}
    for field, value in shape["expressions"].items():
        seen = set()
        while re.fullmatch(_IDENT, value) and value in local:
            if value in seen:
                raise CPAMPContractError("recursive serializer field reference")
            seen.add(value)
            value = local[value]
        refs = [ref for ref in sources.refs(row["path"], value) if ref is not row and sources.shape(ref)]
        if len(refs) > 1:
            raise CPAMPContractError("serializer field has ambiguous concrete writers")
        if refs:
            result[field] = refs[0]
    return result


def _whitelists(sources, path, text, whole_arguments=None):
    result = {}
    for call in _calls(text):
        if len(call["args"]) != 3 or not re.fullmatch(_IDENT, call["args"][-1]):
            continue
        if whole_arguments is not None and [v.strip() for v in call["args"][:2]] != list(whole_arguments):
            continue
        try:
            values = sources.array(path, call["args"][-1])
        except CPAMPContractError:
            continue
        result[call["args"][-1]] = values
    return result


def _metadata(sources, identities):
    result = set()
    for row in identities:
        body, code = row["body"], _code(row["body"])
        for m in re.finditer(r"\breturn\s+`[^`]*\\u0000\$\{(" + _IDENT + r")\}`", body):
            if not code[m.start():].startswith("return"):
                continue
            binding = re.search(r"\b(?:const|let|var)\s+" + re.escape(m.group(1)) + r"\b[^=;]*=\s*" + _IDENT + r"\s*\([^,;]+,\s*(" + _IDENT + r")\s*\)", code)
            if binding:
                result.update(sources.array(row["path"], binding.group(1)))
                sources.used.add(row["path"])
    return sorted(result)


def _section_hint(sources, mappings):
    """A section list is connected to a switch/raw fallback, not its name."""
    case_sets = []
    layout_roots = {m["legacy"][0] for m in mappings}
    for row in sources.functions():
        body, code = row["body"], _code(row["body"])
        for switch in re.finditer(r"\bswitch\s*\(\s*(" + _IDENT + r")\s*\)", code):
            selector = switch.group(1)
            fallback = re.search(r"\breturn\s+" + _IDENT + r"(?:\?\.|\.)" + _IDENT + r"\?\.\[\s*" + re.escape(selector) + r"\s*\]", code)
            if not fallback:
                continue
            cases = {_string(m.group(1)) for m in re.finditer(r"\bcase\s*('[^']+'|\"[^\"]+\")\s*:", body) if code[m.start():].startswith("case")}
            if cases & layout_roots:
                case_sets.append((row["path"], cases))
    candidates = {}
    for path, table in sources.declarations.items():
        for name in table:
            try:
                values = sources.array(path, name, mark=False)
            except CPAMPContractError:
                continue
            if any(cases <= set(values) for _, cases in case_sets):
                resolved = sources.resolve(path, name)
                candidates[(resolved["path"], resolved["name"])] = (resolved["path"], values)
    if len(candidates) > 1:
        raise CPAMPContractError("production section extractor has ambiguous arrays")
    if candidates:
        path, values = next(iter(candidates.values()))
        sources.used.add(path)
        sources.used.update(p for p, cases in case_sets if cases <= set(values))
    return next(iter(candidates.values())) if candidates else None


def _production_files(files):
    """Restrict a full CPAMP archive to the configured web source closure."""
    if not isinstance(files, dict) or not any(path.startswith("apps/web/") for path in files):
        return files
    broad = {}
    for path, text in files.items():
        if not isinstance(text, str) or not path.startswith("apps/web/"):
            continue
        name = path.rsplit("/", 1)[-1]
        if re.search(r"\.(?:test|spec)\.[cm]?[jt]sx?$", name) or name.endswith(".d.ts"):
            continue
        if path.startswith("apps/web/src/test/") or "/__tests__/" in path or "/__mocks__/" in path:
            continue
        if name in ("package.json", "tsconfig.json", "vite.config.ts", "vite.config.js",
                    "vite.config.mts", "vite.config.mjs"):
            broad[path] = text
        elif path.endswith(".json"):
            broad[path] = text
        elif re.search(r"\.(?:[cm]?[jt]sx?)$", name):
            broad[path] = text
    seeds = set()
    for path in broad:
        name = path.rsplit("/", 1)[-1]
        if (path.startswith("apps/web/src/services/api/")
                or path.startswith("apps/web/src/entities/config/")
                or path == "apps/web/src/hooks/useVisualConfig.ts"
                or path == "apps/web/src/utils/openAIKeyEntries.ts"
                or name in ("package.json", "tsconfig.json", "vite.config.ts", "vite.config.js",
                            "vite.config.mts", "vite.config.mjs")
                or name.startswith("tsconfig")):
            seeds.add(path)
    selected, pending = set(), list(seeds)
    extensions = ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".json",
                  "/index.ts", "/index.tsx")
    while pending:
        path = pending.pop()
        if path in selected or path not in broad:
            continue
        selected.add(path)
        if not re.search(r"\.(?:[cm]?[jt]sx?)$", path.rsplit("/", 1)[-1]):
            continue
        try:
            modules = _configuration_imports(broad[path])
        except CPAMPContractError:
            return broad
        for module in modules:
            if module.startswith("."):
                stem = posixpath.normpath(posixpath.join(posixpath.dirname(path), module))
            elif module.startswith("@/"):
                stem = "apps/web/src/" + module[2:]
            else:
                continue
            candidates = [candidate for suffix in extensions
                          if (candidate := stem + suffix) in broad]
            if not candidates:
                return broad
            pending.extend(candidate for candidate in candidates if candidate not in selected)
    return {path: broad[path] for path in broad if path in selected} or files


def derive(files):
    files = _production_files(files)
    sources = _Sources(files)
    transport = _yaml_transport(sources)
    mapper, mappings = _layout(sources)
    _yaml_editor(sources, mapper)
    section_hint = _section_hint(sources, mappings)
    writers, relations, identities = {}, {}, []
    for path, text in sources.text.items():
        if ".put" not in text:
            continue
        for call in _calls(text, accept_name=lambda name: name.endswith(".put")):
            if len(call["args"]) < 2:
                continue
            try:
                section = sources.string(path, call["args"][0], mark=False).lstrip("/")
            except CPAMPContractError:
                continue
            if "/" + section == transport["path"]:
                continue
            if section_hint and section not in section_hint[1]:
                continue
            # Only the data argument emits YAML fields. Request options and
            # scoped client/header builders are not provider serializers.
            expression = call["args"][1]
            refs = sources.refs(path, expression)
            shapes = [sources.shape(ref) for ref in refs]
            shapes = [shape for shape in shapes if shape and not shape["array"]]
            if not shapes:
                continue
            if len(shapes) != 1:
                raise CPAMPContractError("provider API has ambiguous concrete serializers")
            shape, links = shapes[0], _field_writers(sources, shapes[0])
            writer = shape["row"]["name"]
            lists = _whitelists(sources, path, expression)
            if not lists:
                for ref in refs:
                    if not sources.shape(ref) and len(ref["params"]) >= 2:
                        lists.update(_whitelists(sources, ref["path"], ref["body"], ref["params"][:2]))
            if len(lists) > 1:
                raise CPAMPContractError("provider merge whitelist is ambiguous")
            relation = {"writer": writer, "fields": shape["fields"]}
            if lists:
                name, allowed = next(iter(lists.items()))
                relation.update(fields=sorted(set(shape["fields"]) & set(allowed)), raw_field_aliases=allowed, merge_whitelist=name)
            relation["field_writers"] = {field: ref["name"] for field, ref in links.items() if field in relation["fields"]}
            for field, ref in links.items():
                linked = sources.shape(ref)
                if field not in relation["fields"]:
                    continue
                if linked["array"]:
                    relation.setdefault("model_writers", {})[field] = ref["name"]
                else:
                    if "nested_key_writer" in relation:
                        raise CPAMPContractError("provider has multiple nested object-list writers")
                    relation.update(nested_key_writer=ref["name"], nested_key_field=field)
                if ref["name"] in writers and writers[ref["name"]] != linked["fields"]:
                    raise CPAMPContractError("serializer name is ambiguous across modules")
                writers[ref["name"]] = linked["fields"]
                sources.used.add(ref["path"])
            if writer in writers and writers[writer] != shape["fields"]:
                raise CPAMPContractError("provider serializer name is ambiguous")
            writers[writer] = shape["fields"]
            sources.used.add(shape["row"]["path"])
            if section in relations and relations[section] != relation:
                raise CPAMPContractError("provider section has conflicting write paths")
            relations[section] = relation
            sources.string(path, call["args"][0])
            identities.extend(ref for ref in refs if not sources.shape(ref))
            sources.used.add(path)
        section_names = set(section_hint[1]) if section_hint else set()
        write_helpers = _api_write_helpers(sources)
        helper_names = {name for _path, name in write_helpers}
        candidate_paths = {
            path for path, text in sources.text.items()
            if "section" in text and "serialize" in text
            and any(name in text for name in helper_names)}

        def add_relation(section, serializer, allowed=None):
            shape = sources.shape(serializer)
            if not shape or shape["array"]:
                raise CPAMPContractError("provider serializer shape is not a concrete object")
            fields = list(shape["fields"])
            relation = {"writer": serializer["name"], "fields": fields}
            if allowed is not None:
                fields = sorted(set(fields) & set(allowed))
                relation.update(fields=fields, raw_field_aliases=sorted(allowed))
            if not fields:
                raise CPAMPContractError("provider serializer has no proven fields")
            links = _field_writers(sources, shape)
            relation["field_writers"] = {
                field: ref["name"] for field, ref in links.items() if field in fields}
            for field, ref in links.items():
                if field not in fields:
                    continue
                linked = sources.shape(ref)
                if not linked:
                    raise CPAMPContractError("provider field writer is unresolved")
                if linked["array"]:
                    relation.setdefault("model_writers", {})[field] = ref["name"]
                else:
                    if "nested_key_writer" in relation:
                        raise CPAMPContractError("provider has multiple nested object-list writers")
                    relation.update(nested_key_writer=ref["name"], nested_key_field=field)
                if ref["name"] in writers and writers[ref["name"]] != linked["fields"]:
                    raise CPAMPContractError("serializer name is ambiguous across modules")
                writers[ref["name"]] = linked["fields"]
                sources.used.add(ref["path"])
            if serializer["name"] in writers and writers[serializer["name"]] != shape["fields"]:
                raise CPAMPContractError("provider serializer name is ambiguous")
            writers[serializer["name"]] = shape["fields"]
            sources.used.add(serializer["path"])
            if section in relations and relations[section] != relation:
                raise CPAMPContractError("provider section has conflicting write paths")
            relations[section] = relation

        def safe_refs(path, body):
            names = set()
            for call in _calls(body):
                if "." not in call["name"]:
                    names.add(call["name"])
                names.update(arg for arg in call["args"] if re.fullmatch(_IDENT, arg))
            rows = {}
            for name in names:
                try:
                    row = sources.callable(path, name)
                except CPAMPContractError:
                    continue
                if row:
                    rows[(row["path"], row["name"])] = row
            return list(rows.values())

        def primitive_names(path, kinds):
            return {name for (row_path, name), info in write_helpers.items()
                    if row_path == path and info["kinds"] & kinds}

        # Latest provider writers bind {section, serialize, knownFields} in a
        # parameter object to a source-defined helper that validates and writes
        # through both v0 and v8 transports. Prove those bindings from the
        # call-site literals and the helper's own destructuring and calls.
        seen_calls = set()
        for path in candidate_paths:
            text = sources.text[path]
            calls = list(_calls(text)) + list(_calls_with_type_arguments(text))
            for call in calls:
                key = (path, call["start"], call["end"])
                if key in seen_calls:
                    continue
                seen_calls.add(key)
                if len(call["args"]) != 1:
                    continue
                raw = call["args"][0]
                if not raw.lstrip().startswith("{") or "section" not in raw or "serialize" not in raw:
                    continue
                try:
                    obj = _object(raw)
                except CPAMPContractError:
                    continue
                if "section" not in obj or "serialize" not in obj:
                    continue
                callee = sources.callable(path, call["name"])
                if not callee:
                    continue
                callee_calls = (list(_calls(callee["body"]))
                                + list(_calls_with_type_arguments(callee["body"])))
                kinds = set()
                for helper_call in callee_calls:
                    info = write_helpers.get((callee["path"], helper_call["name"]))
                    if info:
                        kinds.update(info["kinds"])
                if not kinds or len(callee["params"]) != 1:
                    continue
                locals_ = _destructured_locals(callee["body"], callee["params"][0])
                if not locals_ or "section" not in locals_ or "serialize" not in locals_:
                    continue
                try:
                    section = sources.string(path, obj["section"], mark=False).lstrip("/")
                except CPAMPContractError:
                    continue
                if section_names and section not in section_names:
                    continue
                serialize_expr = obj["serialize"].strip()
                if not re.fullmatch(_IDENT, serialize_expr):
                    continue
                serializer = sources.callable(path, serialize_expr)
                if not serializer:
                    raise CPAMPContractError("provider serializer binding is unavailable")
                if not any(cc["name"] == locals_["serialize"] for cc in callee_calls):
                    continue
                executed = _calls(callee["body"], executable=True)
                if "v0" in kinds:
                    v0 = primitive_names(callee["path"], {"v0"})
                    if not any(cc["name"] in v0
                               and any(_argument_references(arg, locals_["section"])
                                       for arg in cc["args"])
                               for cc in executed):
                        continue
                if "v8" in kinds:
                    v8 = primitive_names(callee["path"], {"v8"})
                    family = locals_.get("family")
                    if not family or not any(
                            cc["name"] in v8
                            and any(_argument_references(arg, family) for arg in cc["args"])
                            for cc in executed):
                        continue
                allowed = None
                if "knownFields" in obj and re.fullmatch(_IDENT, obj["knownFields"].strip()):
                    try:
                        allowed = sources.array(path, obj["knownFields"].strip(), mark=False)
                    except CPAMPContractError:
                        allowed = None
                add_relation(section, serializer, allowed)
                identities.extend(safe_refs(callee["path"], callee["body"]))
                sources.used.add(callee["path"])
                sources.used.add(path)

        # Some public provider APIs (currently the OpenAI-compatible writer)
        # are block-bodied arrow properties rather than declarations. They
        # directly call low-level write helpers with a literal section and pass
        # the serializer to a helper that also receives that same section.
        for method in _block_object_methods(sources, helper_names):
            path, body = method["path"], method["body"]
            calls = list(_calls(body)) + list(_calls_with_type_arguments(body))
            writes = []
            for cc in calls:
                info = write_helpers.get((path, cc["name"]))
                if not info:
                    continue
                if not cc["args"]:
                    continue
                try:
                    section = sources.string(path, cc["args"][0], mark=False).lstrip("/")
                except CPAMPContractError:
                    continue
                if section_names and section not in section_names:
                    continue
                writes.append(section)
            if not writes or len(set(writes)) != 1:
                continue
            section = writes[0]
            candidates = {}
            for cc in calls:
                if (path, cc["name"]) in write_helpers or not cc["args"]:
                    continue
                try:
                    first = sources.string(path, cc["args"][0], mark=False).lstrip("/")
                except CPAMPContractError:
                    continue
                if first != section:
                    continue
                for arg in cc["args"][1:]:
                    arg = arg.strip()
                    if not re.fullmatch(_IDENT, arg):
                        continue
                    try:
                        candidate = sources.callable(path, arg)
                    except CPAMPContractError:
                        continue
                    if not candidate:
                        continue
                    try:
                        candidate_shape = sources.shape(candidate)
                    except CPAMPContractError:
                        continue
                    if candidate_shape and not candidate_shape["array"]:
                        candidates[(candidate["path"], candidate["name"])] = candidate
            if len(candidates) != 1:
                continue
            serializer = next(iter(candidates.values()))
            add_relation(section, serializer)
            identities.extend(safe_refs(path, body))
            sources.used.add(path)
    if not relations or not any(r.get("nested_key_writer") for r in relations.values()):
        raise CPAMPContractError("CPAMP provider/nested-key relationships are unrecognized")
    if section_hint:
        section_path, sections = section_hint
        if not set(relations) <= set(sections):
            raise CPAMPContractError("provider write path is not a discovered configuration section")
    else:
        candidates = []
        for path, table in sources.declarations.items():
            for name in table:
                try:
                    values = sources.array(path, name, mark=False)
                except CPAMPContractError:
                    continue
                if set(relations) <= set(values):
                    candidates.append((path, values))
        if len(candidates) != 1:
            raise CPAMPContractError("CPAMP configuration section array is missing or ambiguous")
        section_path, sections = candidates[0]
    sources.used.add(section_path)
    metadata = _metadata(sources, identities)
    return {"format": "cpamp-production-source-contract/1", "source_files": sorted(sources.used),
            "yaml_transport": transport, "sections": sections, "layout_mappings": mappings,
            "layout_semantics": "longest_legacy_prefix_then_preserve_suffix", "writers": writers,
            "provider_sections": relations, "management_identity_aliases": metadata,
            "scope_limits": ["Source-linked serializers and layout expressions only; not execution of CPAMP.",
                             "Unknown retained raw values must pass the CPA document validator.",
                             "Management identity aliases follow source getter/return relationships."]}


def validate_against_cpa(cpamp_derived, cpa_derived):
    if not isinstance(cpamp_derived, dict) or not isinstance(cpa_derived, dict):
        return ["CPAMP/CPA source contracts must be objects"]
    paths = set(cpa_derived.get("config_field_paths", {})) | set(cpa_derived.get("canonical_field_paths", {}))
    aliases = cpa_derived.get("canonical_field_aliases", {})
    paths.update(aliases)
    paths.update(aliases.values())
    if not paths:
        return ["CPA contract has no proven field paths for CPAMP validation"]
    metadata = set(cpamp_derived.get("management_identity_aliases", []))
    writers, issues = cpamp_derived.get("writers", {}), []
    for mapping in cpamp_derived.get("layout_mappings", []):
        for kind in ("legacy", "canonical"):
            path = ".".join(mapping[kind])
            if path not in paths:
                issues.append("CPAMP layout path is absent from CPA: " + path)
    for section, relation in cpamp_derived.get("provider_sections", {}).items():
        if section not in paths:
            issues.append("CPAMP provider section is absent from CPA: " + section)
            continue
        links = dict(relation.get("field_writers", {}))
        if relation.get("nested_key_field") and relation.get("nested_key_writer"):
            links.setdefault(relation["nested_key_field"], relation["nested_key_writer"])
        for field in relation.get("fields", []):
            if field in metadata:
                continue
            base = section + "[]." + field
            if base not in paths:
                issues.append("CPAMP writer field is absent from CPA: " + base)
            linked = links.get(field)
            if not linked and any(p.startswith(base + "[].") for p in paths):
                issues.append("CPAMP array-item serializer is unverified: " + base)
            if linked:
                if linked not in writers:
                    issues.append("CPAMP linked serializer is unavailable: " + linked)
                else:
                    for nested in writers[linked]:
                        if nested not in metadata and base + "[]." + nested not in paths:
                            issues.append("CPAMP nested writer field is absent from CPA: " + base + "[]." + nested)
    return sorted(set(issues))


def _configuration_json(files, path):
    if path not in files:
        raise CPAMPMetadataError("configuration dependency metadata is unavailable", path)
    text = _clean(files[path])
    # JSONC is the documented TypeScript configuration format. Remove only
    # commas outside strings immediately preceding a closing bracket.
    code = _code(text)
    offsets = {m.start() for m in re.finditer(r",\s*(?=[}\]])", text)
               if code[m.start()] == ","}
    text = "".join(char for index, char in enumerate(text) if index not in offsets)
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        raise CPAMPMetadataError("configuration dependency metadata is invalid", path) from None
    if not isinstance(value, dict):
        raise CPAMPMetadataError("configuration dependency metadata is invalid", path)
    if posixpath.basename(path) == "package.json":
        for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies", "overrides", "resolutions", "scripts", "imports", "exports", "pnpm"):
            if key in value and not isinstance(value[key], dict):
                raise CPAMPMetadataError("configuration package dependency/operation metadata is invalid", path)
        if "packageManager" in value and not isinstance(value["packageManager"], str):
            raise CPAMPMetadataError("configuration package manager identity is invalid", path)
    return value


def _configuration_ancestor(files, path, name):
    directory = posixpath.dirname(path)
    while True:
        candidate = posixpath.join(directory, name)
        if candidate in files:
            return candidate
        if not directory:
            return None
        directory = posixpath.dirname(directory)


def _configuration_imports(text, *, reject_dynamic=True):
    text = _clean(text)
    code = _execution_code(text)
    if reject_dynamic and re.search(r"\b(?:require\s*\(|eval\s*\(|Function\s*\()", code):
        raise CPAMPContractError("configuration dependency contains dynamic loading")
    rows = []
    # Multiline named imports are common in the actual writer modules.
    pattern = r"\b(?:import\s+(?:(?:\{[^}]*\}|[^;\n]*?)\s+from\s*)?|export\s+(?:\*|\{[^}]*\})\s+from\s*)('[^']+'|\"[^\"]+\")"
    for match in re.finditer(pattern, text):
        if code[match.start():].startswith(("import", "export")):
            rows.append(_string(match.group(1)))
    for call in _calls(text, executable=True):
        if call["name"] != "import":
            continue
        if len(call["args"]) != 1:
            if reject_dynamic:
                raise CPAMPContractError("configuration import options/arguments are unverified")
            continue
        try:
            rows.append(_string(call["args"][0]))
        except CPAMPContractError:
            if reject_dynamic:
                raise CPAMPContractError("configuration import has an unbounded module specifier") from None
    return rows


def _configuration_local(files, stem):
    if stem.startswith("../") or stem.startswith("/") or ":" in stem:
        raise CPAMPContractError("configuration dependency escapes repository")
    suffixes = ("", ".ts", ".tsx", ".js", ".jsx", ".mts", ".mjs", ".json",
                "/index.ts", "/index.tsx", "/index.js", "/index.mjs")
    candidates = [stem + suffix for suffix in suffixes if stem + suffix in files]
    if len(candidates) != 1:
        raise CPAMPContractError("configuration dependency is unavailable or ambiguous")
    return candidates[0]


def _configuration_ts_options(files, path, used, seen=()):
    if path in seen:
        raise CPAMPContractError("recursive configuration resolver metadata")
    used.add(path)
    value = _configuration_json(files, path)
    result = {}
    if "extends" in value:
        extension = value["extends"]
        if not isinstance(extension, str) or not extension.startswith("."):
            raise CPAMPContractError("external configuration resolver is unverified")
        stem = posixpath.normpath(posixpath.join(posixpath.dirname(path), extension))
        parent = _configuration_local(files, stem)
        result.update(_configuration_ts_options(files, parent, used, seen + (path,)))
    options = value.get("compilerOptions", {})
    if not isinstance(options, dict):
        raise CPAMPContractError("configuration resolver options are invalid")
    base = options.get("baseUrl", ".")
    if not isinstance(base, str):
        raise CPAMPContractError("configuration resolver base is invalid")
    directory = posixpath.normpath(posixpath.join(posixpath.dirname(path), base))
    paths = options.get("paths", {})
    if not isinstance(paths, dict):
        raise CPAMPContractError("configuration resolver aliases are invalid")
    if result and "baseUrl" in options and "paths" not in options:
        raise CPAMPContractError("inherited configuration aliases with a replaced base are unverified")
    if "paths" in options:
        if result and "baseUrl" not in options:
            raise CPAMPContractError("configuration alias replacement with an inherited base is unverified")
        # TypeScript paths replace the inherited table; they do not merge it.
        result = {}
    for alias, destinations in paths.items():
        if (not isinstance(alias, str) or alias.count("*") > 1 or not isinstance(destinations, list)
                or len(destinations) != 1 or not isinstance(destinations[0], str)
                or destinations[0].count("*") != alias.count("*")):
            raise CPAMPContractError("configuration resolver alias is ambiguous")
        result[alias] = posixpath.normpath(posixpath.join(directory, destinations[0]))
    for reference in value.get("references", []):
        if not isinstance(reference, dict) or not isinstance(reference.get("path"), str):
            raise CPAMPContractError("configuration resolver reference is invalid")
        stem = posixpath.normpath(posixpath.join(posixpath.dirname(path), reference["path"]))
        parent = _configuration_local(files, stem)
        referenced = _configuration_ts_options(files, parent, used, seen + (path,))
        if referenced and referenced != result:
            raise CPAMPContractError("configuration project-reference alias consumer is unverified")
    return result


def _configuration_callback_names(prefix):
    prefix = prefix.strip().removesuffix("=>").strip()
    if prefix.startswith("(") and _end(prefix, 0, "(") == len(prefix):
        prefix = prefix[1:-1].strip()
    if prefix.startswith("{"):
        end = _end(prefix, 0, "{")
        if prefix[end:].strip() and not prefix[end:].lstrip().startswith(":"):
            raise CPAMPContractError("configuration condition callback binding is unverified")
        fields = _object(prefix[:end])
        names = list(fields.values())
    else:
        names = []
        for part in _split(prefix):
            match = re.fullmatch(r"(" + _IDENT + r")(?:\??\s*:\s*[\w.<>\[\]| ]+)?", part)
            if not match:
                raise CPAMPContractError("configuration condition parameter binding is unverified")
            names.append(match.group(1))
    if any(not re.fullmatch(_IDENT, name) for name in names) or len(set(names)) != len(names):
        raise CPAMPContractError("configuration condition callback aliases are unverified")
    return set(names)


def _configuration_boolean_expression(expression, sources, path, readonly, local, used, seen=()):
    """Prove a finite primitive expression without choosing its runtime value."""
    pattern = re.compile(r"\s*('(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|===|!==|==|!=|&&|\|\||[!().,]|" + _IDENT + r"|-?\d+(?:\.\d+)?)")
    tokens, offset = [], 0
    while offset < len(expression):
        match = pattern.match(expression, offset)
        if not match:
            if not expression[offset:].strip():
                break
            raise CPAMPContractError("configuration condition contains an unknown operation")
        tokens.append(match.group(1)); offset = match.end()
    position = 0
    def binding(name, call=False):
        row = local.get(name) if path in {item["path"] for item in local.values()} else None
        if row is None:
            row = sources.resolve(path, name)
        if row is None or row.get("declaration_kind") not in ("const", "function"):
            raise CPAMPContractError("configuration condition declaration is unavailable or mutable")
        identity = (row["path"], row["name"])
        if identity in seen or len(seen) >= 32:
            raise CPAMPContractError("configuration condition dependency is recursive")
        used.add(row["path"])
        code = _execution_code(sources.text[row["path"]])
        assignments = _mutation_sites(code, row["name"])
        if len(assignments) > (1 if row["declaration_kind"] == "const" else 0):
            raise CPAMPContractError("configuration condition declaration is reassigned")
        if call:
            if row.get("body") is None:
                raise CPAMPContractError("configuration condition callee is not a source function")
            parameters = _configuration_callback_names(row.get("params_source", ""))
            if parameters != set(row["params"]):
                raise CPAMPContractError("configuration condition function parameters are unverified")
            body = row["body"].strip()
            if body.startswith("{"):
                returned = re.fullmatch(r"\{\s*return\s+([\s\S]*?)\s*;?\s*\}", body)
                if not returned:
                    raise CPAMPContractError("configuration condition function has unknown effects")
                body = returned.group(1).rstrip(";").strip()
            nested = local if row.get("declaration_depth", 0) > 0 and row["path"] == path else {}
            _configuration_boolean_expression(body, sources, row["path"], parameters, nested, used, seen + (identity,))
        else:
            if row.get("body") is not None:
                raise CPAMPContractError("configuration condition function value escapes its call scope")
            nested = local if row.get("declaration_depth", 0) > 0 and row["path"] == path else {}
            names = readonly if nested else set()
            _configuration_boolean_expression(row["expr"], sources, row["path"], names, nested, used, seen + (identity,))
        return row
    def atom():
        nonlocal position
        if position >= len(tokens):
            raise CPAMPContractError("configuration condition operand is missing")
        token = tokens[position]; position += 1
        if token == "!":
            atom(); return
        if token == "(":
            expression_level(0)
            if position >= len(tokens) or tokens[position] != ")":
                raise CPAMPContractError("configuration condition parentheses are unverified")
            position += 1; return
        if token.startswith(("'", '"')):
            _string(token); return
        if token in ("true", "false", "null", "undefined") or re.fullmatch(r"-?\d+(?:\.\d+)?", token):
            return
        if not re.fullmatch(_IDENT, token):
            raise CPAMPContractError("configuration condition operand is unverified")
        chain = [token]
        while position < len(tokens) and tokens[position] == ".":
            position += 1
            if position >= len(tokens) or not re.fullmatch(_IDENT, tokens[position]):
                raise CPAMPContractError("configuration condition property is unverified")
            chain.append(tokens[position]); position += 1
        if position < len(tokens) and tokens[position] == "(":
            if len(chain) != 1 or token in readonly:
                raise CPAMPContractError("configuration condition callback operation is unverified")
            position += 1; count = 0
            if position < len(tokens) and tokens[position] != ")":
                while True:
                    expression_level(0); count += 1
                    if position < len(tokens) and tokens[position] == ",":
                        position += 1; continue
                    break
            if position >= len(tokens) or tokens[position] != ")":
                raise CPAMPContractError("configuration condition call arguments are unverified")
            position += 1
            row = binding(token, call=True)
            if count != len(row["params"]):
                raise CPAMPContractError("configuration condition default argument path is unverified")
        elif token in readonly:
            return
        elif chain[:2] == ["process", "env"] and len(chain) == 3:
            if token in local or sources.declarations.get(path, {}).get(token) or sources.imports.get(path, {}).get(token):
                raise CPAMPContractError("configuration condition environment receiver is shadowed")
        elif len(chain) == 1:
            binding(token)
        else:
            raise CPAMPContractError("configuration condition receiver is not source-bound")
    levels = ({"||"}, {"&&"}, {"===", "!==", "==", "!="})
    def expression_level(level):
        nonlocal position
        if level == len(levels):
            atom(); return
        expression_level(level + 1)
        while position < len(tokens) and tokens[position] in levels[level]:
            position += 1; expression_level(level + 1)
    expression_level(0)
    if position != len(tokens):
        raise CPAMPContractError("configuration condition has unknown trailing syntax")


def _configuration_literal_variants(expression, sources, path, readonly, local, used):
    expression = expression.strip()
    if expression.startswith("(") and _end(expression, 0, "(") == len(expression):
        return _configuration_literal_variants(expression[1:-1], sources, path, readonly, local, used)
    if expression.startswith(("'", '"')):
        return {_string(expression)}
    code, depth, questions, question = _code(expression), 0, 0, None
    for index, char in enumerate(code):
        if char in "([{": depth += 1
        elif char in ")]}": depth -= 1
        elif depth == 0 and char == "?":
            if question is None: question = index
            questions += 1
        elif depth == 0 and char == ":" and questions:
            questions -= 1
            if questions == 0:
                _configuration_boolean_expression(expression[:question], sources, path, readonly, local, used)
                return (_configuration_literal_variants(expression[question + 1:index], sources, path, readonly, local, used)
                        | _configuration_literal_variants(expression[index + 1:], sources, path, readonly, local, used))
    raise CPAMPContractError("configuration alias has an unbounded replacement expression")


def _configuration_vite_targets(files, path, module, used):
    candidates = [candidate for name in ("vite.config.ts", "vite.config.js", "vite.config.mts", "vite.config.mjs")
                  if (candidate := _configuration_ancestor(files, path, name))]
    if len(candidates) != 1:
        raise CPAMPContractError("configuration bundler resolver is unavailable or ambiguous")
    candidate = candidates[0]
    used.add(candidate)
    text = _clean(files[candidate])
    if not re.search(r"\bimport\s+path\s+from\s*['\"](?:node:)?path['\"]", text):
        raise CPAMPContractError("configuration bundler path helper is unverified")
    code = _code(text)
    if re.search(r"\b(?:const|let|var|function|class)\s+(?:path|__dirname)\b", code):
        raise CPAMPContractError("configuration bundler path helper is shadowed")
    if re.search(r"\b(?:const|let|var)\s*[{[][^=;]*\b(?:path|__dirname)\b[^=;]*=", code):
        raise CPAMPContractError("configuration bundler resolver environment is shadowed")
    path_import = re.search(r"\bimport\s+path\s+from\s*['\"](?:node:)?path['\"]", text)
    if not code[path_import.start():].startswith("import"):
        raise CPAMPContractError("configuration bundler path import is not executable source")
    for occurrence in re.finditer(r"\bpath\b", code):
        if path_import.start() <= occurrence.start() < path_import.end():
            continue
        if not re.match(r"path\s*\.\s*resolve\s*\(", code[occurrence.start():]):
            raise CPAMPContractError("configuration bundler namespace operation is not a verified readonly resolver")
    imported = re.search(r"\bimport\s*\{\s*defineConfig(?:\s+as\s+(" + _IDENT + r"))?\s*\}\s*from\s*['\"](?:vite|vitest/config)['\"]", text)
    if not imported or not code[imported.start():].startswith("import"):
        raise CPAMPContractError("configuration bundler export constructor is unverified")
    symbol = imported.group(1) or "defineConfig"
    if re.search(r"\b(?:const|let|var|function|class)\s+" + re.escape(symbol) + r"\b", code):
        raise CPAMPContractError("configuration bundler export constructor is shadowed")
    exports = list(re.finditer(r"\bexport\s+default\s+" + re.escape(symbol) + r"\s*\(", code))
    if len(exports) != 1:
        raise CPAMPContractError("configuration bundler exported resolver is unverified")
    start = exports[0].end() - 1
    arguments = _split(text[start + 1:_end(text, start, "(") - 1])
    if len(arguments) != 1:
        raise CPAMPContractError("configuration bundler export arguments are unverified")
    argument = arguments[0].strip()
    metadata, pending = {}, [candidate]
    while pending:
        dependency = pending.pop()
        if dependency in metadata:
            continue
        metadata[dependency] = files[dependency]
        used.add(dependency)
        for imported_module in _configuration_imports(files[dependency]):
            if imported_module.startswith("."):
                pending.append(_configuration_local(files, posixpath.normpath(posixpath.join(posixpath.dirname(dependency), imported_module))))
    sources, readonly, local = _Sources(metadata), set(), {}
    if argument.startswith("{"):
        configuration = _object(argument)
    else:
        parsed = _arrow(argument)
        if not parsed:
            raise CPAMPContractError("configuration bundler export callback is unverified")
        body_start = argument.rfind(parsed[1])
        if body_start < 0 or re.search(r"\b(?:path|__dirname)\b", _code(argument[:body_start])):
            raise CPAMPContractError("configuration bundler callback shadows its resolver environment")
        readonly = _configuration_callback_names(argument[:body_start])
        body_code = _code(parsed[1])
        for match in re.finditer(r"\bconst\s+(" + _IDENT + r")\b[^=;]*=", body_code):
            if body_code[:match.start()].count("{") - body_code[:match.start()].count("}") != 1:
                continue
            name = match.group(1)
            rows = sources.declarations[candidate].get(name, [])
            if len(rows) != 1 or name in readonly:
                raise CPAMPContractError("configuration condition local declaration is ambiguous")
            local[name] = rows[0]
        shape = sources.shape({"path": candidate, "name": symbol, "body": parsed[1], "params": parsed[0]})
        if not shape:
            raise CPAMPContractError("configuration bundler returned resolver is unverified")
        configuration = shape["expressions"]
    resolve = _object(configuration.get("resolve", ""))
    value = resolve.get("alias", "").strip()
    if not value.startswith(("{", "[")):
        raise CPAMPContractError("configuration bundler alias scope is unverified")
    rows = []
    def parse_alias_fields(fields):
        find = fields.get("find", "")
        if find.startswith(("'", '"')):
            selector = _string(find)
        elif find.startswith("/"):
            try:
                match = re.fullmatch(r"/(.+)/([a-z]*)", find, re.S)
                if not match:
                    raise CPAMPContractError("configuration bundler alias regex is malformed")
                body, flags = match.groups()
                if any(flag not in "ims" for flag in flags):
                    raise CPAMPContractError("configuration bundler alias regex flags are unverified")
                check = re.compile(body, sum(
                    ({"i": re.I, "m": re.M, "s": re.S}[flag] for flag in flags), 0))
                if not check.search(module):
                    return None
            except re.error:
                raise CPAMPContractError("configuration bundler alias regex is unverified") from None
            selector = module
        else:
            raise CPAMPContractError("configuration bundler alias predicate is unverified")
        return selector, fields.get("replacement", "")

    if value.startswith("{"):
        rows = [(_string(key) if key.startswith(("'", '"')) else key, expression)
                for key, expression in _object(value).items()]
    else:
        for item in _split(value[1:-1]):
            if item.strip().startswith("..."):
                spread = item.strip()[3:].strip()
                found = 0
                for brace in (match.start() for match in re.finditer(r"\{", spread)):
                    try:
                        end = _end(spread, brace, "{")
                        fields = _object(spread[brace:end])
                    except CPAMPContractError:
                        continue
                    if "find" not in fields or "replacement" not in fields:
                        continue
                    parsed = parse_alias_fields(fields)
                    if parsed:
                        rows.append(parsed)
                    found += 1
                if not found:
                    raise CPAMPContractError("configuration bundler alias spread is unverified")
                continue
            fields = _object(item)
            parsed = parse_alias_fields(fields)
            if parsed:
                rows.append(parsed)
    for selector, expression in rows:
        if module != selector and not module.startswith(selector + "/"):
            continue
        match = re.fullmatch(r"path\.resolve\s*\(\s*__dirname\s*,\s*([\s\S]+)\s*\)", expression)
        if not match:
            raise CPAMPContractError("configuration bundler alias replacement is unverified")
        # Imported resolver helpers and initializers are part of the metadata
        # closure even when their names are not configuration field names.
        choices = _configuration_literal_variants(match.group(1), sources, candidate, readonly, local, used)
        return sorted({posixpath.normpath(posixpath.join(posixpath.dirname(candidate), choice, module[len(selector):].lstrip("/")))
                       for choice in choices})
    raise CPAMPContractError("configuration bundler alias has no bound consumer")


def _configuration_vite_target(files, path, module, used, cache=None):
    configuration = next(
        (candidate for name in ("vite.config.ts", "vite.config.js", "vite.config.mts", "vite.config.mjs")
         if (candidate := _configuration_ancestor(files, path, name)) is not None),
        None)
    key = (configuration, module)
    if cache is not None and key in cache:
        targets = cache[key]
    else:
        targets = _configuration_vite_targets(files, path, module, used)
        if cache is not None:
            cache[key] = targets
    if len(targets) != 1:
        raise CPAMPContractError("production declaration requires a singular source-bound build variant")
    return targets[0]


def _configuration_scope(files):
    sources = _Sources(files)
    derived = derive(files)
    used, pending, external = set(), list(derived["source_files"]), {}
    package_roots = set()
    while pending:
        path = pending.pop()
        if path in used:
            continue
        used.add(path)
        package = _configuration_ancestor(files, path, "package.json")
        resolver = _configuration_ancestor(files, path, "tsconfig.json")
        if not package or not resolver:
            raise CPAMPContractError("configuration package/resolver metadata is unavailable")
        package_roots.add(package)
        aliases = _configuration_ts_options(files, resolver, used)
        for module in _configuration_imports(files[path]):
            if module.startswith("."):
                pending.append(_configuration_local(files, posixpath.normpath(posixpath.join(posixpath.dirname(path), module))))
                continue
            matching = []
            for alias, target in aliases.items():
                expression = "^" + re.escape(alias).replace(r"\*", "(.*)") + "$"
                match = re.fullmatch(expression, module)
                if match:
                    matching.append(target.replace("*", match.group(1)) if "*" in alias else target)
            if matching:
                if len(set(matching)) != 1:
                    raise CPAMPContractError("configuration resolver alias consumers disagree")
                bundler = {_configuration_local(files, value) for value in _configuration_vite_targets(files, path, module, used)}
                if _configuration_local(files, matching[0]) not in bundler:
                    raise CPAMPContractError("configuration compiler/bundler alias consumers disagree")
                pending.extend(sorted(bundler))
                continue
            if module.startswith(("@/", "/")):
                raise CPAMPContractError("configuration alias has no metadata binding")
            name = "/".join(module.split("/")[:2]) if module.startswith("@") else module.split("/")[0]
            if name.startswith("node:"):
                external[(package, name)] = "stdlib_runtime_unverified"
                continue
            info = _configuration_json(files, package)
            sections = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")
            if any(not isinstance(info.get(section, {}), dict) for section in sections):
                raise CPAMPContractError("configuration external package requirements are invalid")
            versions = [info.get(section, {}).get(name) for section in sections
                        if name in info.get(section, {})]
            if len(set(versions)) != 1 or not versions or not isinstance(versions[0], str):
                raise CPAMPContractError("configuration external package requirement is unverified")
            external[(package, name)] = versions[0]
    manifests = {}
    for package in package_roots:
        ancestor = package
        while ancestor:
            info = _configuration_json(files, ancestor)
            # Dependency override changes for an actual imported package affect
            # the producer binding. Unrelated transport/tooling stays unknown.
            names = {name for (owner, name) in external if owner == package}
            relevant = {}
            def selected(value, prefix=""):
                if not isinstance(value, dict):
                    return
                for key, item in value.items():
                    identity = prefix + "/" + key
                    if (not isinstance(key, str)
                            or any(character in key for character in "*?[]")
                            or any(key == name or key.startswith(name + "@") or key.endswith("/" + name) for name in names)):
                        relevant[identity] = item
                    selected(item, identity)
            selected(info.get("overrides", {}))
            selected(info.get("resolutions", {}))
            package_manager = info.get("pnpm", {})
            if not isinstance(package_manager, dict):
                raise CPAMPContractError("configuration package manager metadata is invalid")
            selected(package_manager.get("overrides", {}), "/pnpm")
            if "packageManager" in info:
                relevant["/packageManager"] = info["packageManager"]
            manifests[(package, ancestor)] = relevant
            directory = posixpath.dirname(ancestor)
            ancestor = (_configuration_ancestor(files, posixpath.join(posixpath.dirname(directory), "__parent__"), "package.json")
                        if directory else None)
    return {"derived": derived, "source_files": sorted(used), "external_requirements": external, "package_overrides": manifests}


def _configuration_navigation(before, after):
    def project(text):
        text = _clean(text)
        code = _execution_code(text)
        style_bindings = set()
        for item in re.finditer(r"\bimport\s+(" + _IDENT + r")\s+from\s*('[^']+\.module\.(?:css|scss|sass)'|\"[^\"]+\.module\.(?:css|scss|sass)\")", text):
            if not code[item.start():].startswith("import"):
                continue
            name = item.group(1)
            uses = [m for m in re.finditer(r"\b" + re.escape(name) + r"\b", code)
                    if not item.start() <= m.start() < item.end()]
            readonly = True
            for use in uses:
                member = re.match(re.escape(name) + r"\s*\.\s*(" + _IDENT + r")(?![\w$])(?=\s*[^.=(\[]|\s*$)", code[use.start():])
                if not member or _mutation_sites(code, name + "." + member.group(1)):
                    readonly = False; break
            if readonly:
                style_bindings.add(name)
        def anchor(match):
            tag = match.group()
            if not code[match.start():].startswith("<a"):
                return tag
            checked = tag
            for expression in re.finditer(r"\bclassName\s*=\s*\{\s*(" + _IDENT + r")\s*\.\s*(" + _IDENT + r")\s*\}", tag):
                if expression.group(1) in style_bindings:
                    checked = checked.replace(expression.group(), "className='<bound-style>'", 1)
            if re.search(r"\bon\w+\s*=|\bref\s*=|\.\.\.|\{", checked, re.I):
                raise CPAMPContractError("navigation anchor has executable attributes")
            attributes = re.findall(r"([^\s=<>]+)\s*=", checked[2:-1])
            if any(name.lower() not in ("href", "target", "rel", "classname", "class", "id", "title", "aria-label") for name in attributes):
                raise CPAMPContractError("navigation anchor has an unknown attribute binding")
            def href(item):
                value = _string(item.group(1))
                if not re.match(r"^(?:https?://|/(?!/)|\./|\.\./|#)", value, re.I):
                    raise CPAMPContractError("navigation URL has an unverified scheme")
                return "href='<navigation>'"
            return re.sub(r"\bhref\s*=\s*('[^']+'|\"[^\"]+\")", href, tag)
        return re.sub(r"<a\b[^>]*>", anchor, text)
    try:
        return before != after and project(before) == project(after)
    except CPAMPContractError:
        return False


def _configuration_literal_data(expression, constants):
    expression = expression.strip()
    if expression.endswith(" as const"):
        expression = expression[:-9].strip()
    if expression in constants:
        return constants[expression]
    if expression.startswith(("'", '"')):
        return _string(expression)
    if re.fullmatch(r"(?:true|false|null|-?\d+(?:\.\d+)?)", expression):
        return expression
    if expression.startswith("{") and _end(expression, 0, "{") == len(expression):
        return {key: _configuration_literal_data(value, constants) for key, value in _object(expression).items()}
    if expression.startswith("[") and _end(expression, 0, "[") == len(expression):
        return [_configuration_literal_data(value, constants) for value in _split(expression[1:-1])]
    raise CPAMPContractError("nonconsumer data expression is not finite literal data")


def _configuration_inert_role(text):
    """A framework import alone does not exempt arbitrary executable code."""
    text = _clean(text).strip()
    tests, documents, themes = set(), set(), set()
    while text.startswith("import"):
        match = re.match(r"import\s+(?:(\{[^}]*\}|" + _IDENT + r")\s+from\s*)?('[^']+'|\"[^\"]+\")\s*;", text)
        if not match:
            return False
        module, bindings = _string(match.group(2)), match.group(1)
        if module in ("node:test", "vitest", "vitepress") and bindings and bindings.startswith("{"):
            for item in _split(bindings[1:-1]):
                if item.startswith("type "):
                    if not re.fullmatch(r"type\s+" + _IDENT + r"(?:\s+as\s+" + _IDENT + r")?", item):
                        return False
                    continue
                imported = re.fullmatch(r"(" + _IDENT + r")(?:\s+as\s+(" + _IDENT + r"))?", item)
                if not imported:
                    return False
                name, local = imported.group(1), imported.group(2) or imported.group(1)
                if module in ("node:test", "vitest") and name in ("test", "describe", "it"):
                    tests.add(local)
                elif module == "vitepress" and name == "defineConfig":
                    documents.add(local)
                else:
                    return False
        elif module == "vitepress/theme" and bindings and re.fullmatch(_IDENT, bindings):
            themes.add(bindings)
        elif module.startswith(".") and module.endswith((".css", ".scss")) and bindings is None:
            pass
        else:
            return False
        text = text[match.end():].strip()
    constants = {}
    while text.startswith("const"):
        match = re.match(r"const\s+(" + _IDENT + r")(?:\s*:\s*[^=;]+)?\s*=\s*", text)
        if not match or match.group(1) in tests | documents | themes | set(constants):
            return False
        try:
            end = _end(text, match.end())
            constants[match.group(1)] = _configuration_literal_data(text[match.end():end], constants)
        except CPAMPContractError:
            return False
        text = text[end + 1:].strip()
    if text.startswith("export default"):
        expression = text[len("export default"):].strip().rstrip(";").strip()
        if expression in themes:
            return True
        calls = list(_calls(expression))
        if len(calls) != 1 or calls[0]["name"] not in documents or calls[0]["start"] != 0 or calls[0]["end"] != len(expression) or len(calls[0]["args"]) != 1:
            return False
        try:
            _configuration_literal_data(calls[0]["args"][0], constants)
            return True
        except CPAMPContractError:
            return False
    while text:
        calls = list(_calls(text))
        if not calls or calls[0]["start"] != 0:
            return False
        call = calls[0]
        if call["name"] not in tests or len(call["args"]) != 2:
            return False
        try:
            _string(call["args"][0])
        except CPAMPContractError:
            return False
        if not re.fullmatch(r"(?:\(\s*\)\s*=>|function\s*\(\s*\))\s*\{\s*\}", call["args"][1]):
            return False
        text = text[call["end"]:].strip().lstrip(";").strip()
    return bool(tests)


def document_schema_compatibility(before, after, *, parsed=None):
    """Prove the schema consumed from an already saved CPA document.

    The converter does not run CPAMP's UI, quota inspection or dependencies.
    Their runtime closure cannot grant or revoke unchanged serializer fields.
    Every producer used by the source parser must still match byte for byte.
    """
    old, new = parsed if parsed is not None else (derive(before), derive(after))
    producers = old["source_files"]
    compatible = bool(producers and old == new and all(
        before.get(path) == after.get(path) for path in producers))
    return {"configuration_document_compatible": compatible,
            "configuration_source_files": producers if compatible else [],
            "configuration_complete": False, "runtime_equivalent": False,
            "runtime_unverified": True, "write_authority": False,
            "scope": "existing saved CPA document fields only",
            "unknown_scopes": ["CPAMP UI execution, HTTP transport, dependency runtime and deployment"]}


def configuration_compatibility(before, after):
    """Prove unchanged local configuration producers, never CPAMP execution.

    Repository paths, branch names and commits do not grant exemptions. Every
    configuration import needs actual metadata; changed non-consumers need a
    separate finite role. Unknown executable additions continue to block.
    """
    result = {"configuration_compatible": False, "runtime_equivalent": False, "write_authority": False,
              "changed_nodes": sorted(path for path in set(before) | set(after) if before.get(path) != after.get(path)),
              "runtime_unverified": True, "unknown_scopes": ["external runtime, HTTP transport, build toolchain and deployment"]}
    try:
        old, new = _configuration_scope(before), _configuration_scope(after)
        if old["derived"] != new["derived"] or old["external_requirements"] != new["external_requirements"] or old["package_overrides"] != new["package_overrides"]:
            return result
        closure = set(old["source_files"]) | set(new["source_files"])
        if old["source_files"] != new["source_files"]:
            return result
        for path in result["changed_nodes"]:
            if path in closure:
                return result
        # Test and documentation roles come from actual framework imports;
        # their static local dependencies inherit that role only outside the
        # production closure. No filename or directory exemption is used.
        roles = set()
        for files in (before, after):
            roots, edges, unresolved = set(), {}, set()
            for path, text in files.items():
                if path in closure:
                    continue
                edges[path] = set()
                try:
                    imports = _configuration_imports(text, reject_dynamic=False)
                except CPAMPContractError:
                    unresolved.add(path); continue
                if any(module in ("node:test", "vitest", "vitepress", "vitepress/theme") for module in imports):
                    roots.add(path)
                for module in imports:
                    if module.startswith("."):
                        try:
                            edges[path].add(_configuration_local(files, posixpath.normpath(posixpath.join(posixpath.dirname(path), module))))
                        except CPAMPContractError:
                            if not module.endswith((".css", ".scss")):
                                unresolved.add(path)
            for root in roots:
                component, pending = set(), [root]
                while pending:
                    path = pending.pop()
                    if path in component or path in closure:
                        continue
                    component.add(path); pending.extend(edges.get(path, ()))
                # Unchanged disconnected test fixtures neither certify new
                # code nor block the independently closed producer graph.
                if component.intersection(result["changed_nodes"]) and not component.intersection(unresolved):
                    roles.update(component)
        result.update(configuration_producers_unchanged=True, configuration_source_files=sorted(closure),
                      unknown_nodes=[], classified_changes=[])
        def known_peripheral(path):
            texts = [files[path] for files in (before, after) if path in files]
            if _configuration_navigation(before.get(path, ""), after.get(path, "")):
                return "static_navigation"
            if posixpath.basename(path) == "package.json":
                for files in (before, after):
                    if path in files:
                        _configuration_json(files, path)
                old_info = _configuration_json(before, path) if path in before else {}
                new_info = _configuration_json(after, path) if path in after else {}
                if not old_info or not new_info:
                    info = old_info or new_info
                    if not any("vitepress" in info.get(key, {}) for key in ("dependencies", "devDependencies")):
                        return None
                if path in {owner for owner, name in old["external_requirements"]}:
                    if any(old_info.get(key) != new_info.get(key) for key in ("name", "type", "scripts", "imports", "exports", "main", "module")):
                        return None
                elif old_info.get("scripts") != new_info.get("scripts"):
                    scripts = set(old_info.get("scripts", {})) | set(new_info.get("scripts", {}))
                    for name in scripts:
                        values = [info.get("scripts", {}).get(name) for info in (old_info, new_info)]
                        if values[0] == values[1]:
                            continue
                        if any(info.get("scripts", {}).get(hook) is not None for info in (old_info, new_info)
                               for hook in ("pre" + name, "post" + name)):
                            return None
                        for files, command in zip((before, after), values):
                            if command is None:
                                continue
                            owner = old_info if files is before else new_info
                            if (any("vitepress" in owner.get(key, {}) for key in ("dependencies", "devDependencies"))
                                    and isinstance(command, str) and re.fullmatch(r"vitepress[ \t]+(?:dev|build|preview)", command)):
                                continue
                            match = re.fullmatch(r"npm[ \t]+--workspace(?:=|[ \t]+)([A-Za-z0-9_./@+-]+)[ \t]+run[ \t]+[A-Za-z0-9:_-]+", command)
                            if not match:
                                return None
                            workspace = match.group(1)
                            if (workspace.startswith(("/", "-")) or any(part in ("", ".", "..") for part in workspace.split("/"))):
                                return None
                            package = posixpath.normpath(posixpath.join(posixpath.dirname(path), workspace, "package.json"))
                            info = _configuration_json(files, package)
                            if not any("vitepress" in info.get(key, {}) for key in ("dependencies", "devDependencies")):
                                return None
                            target = command.rsplit(" ", 1)[-1]
                            operations = info.get("scripts", {})
                            if not isinstance(operations, dict):
                                return None
                            for operation in ("pre" + target, target, "post" + target):
                                script = operations.get(operation)
                                if script is None and operation != target:
                                    continue
                                if not isinstance(script, str) or not re.fullmatch(r"vitepress[ \t]+(?:dev|build|preview)", script):
                                    return None
                return "package_metadata_configuration_scope_only"
            if posixpath.basename(path) == "go.mod":
                old_lines = [line for line in before.get(path, "").splitlines() if not re.fullmatch(r"go \d+\.\d+(?:\.\d+)?", line.strip())]
                new_lines = [line for line in after.get(path, "").splitlines() if not re.fullmatch(r"go \d+\.\d+(?:\.\d+)?", line.strip())]
                if old_lines == new_lines:
                    return "go_toolchain_metadata_runtime_unverified"
            if path not in roles or any(not _configuration_inert_role(text) for text in texts):
                return None
            return "finite_framework_literal_data"
        for path in result["changed_nodes"]:
            try:
                classified = known_peripheral(path)
            except (CPAMPContractError, TypeError, ValueError, KeyError):
                classified = None
            if classified is None:
                result["unknown_nodes"].append({"file": path,
                    "reason": "dependency_lock_binding_scope_unverified" if posixpath.basename(path).endswith("lock.json")
                              else "peripheral_operation_or_import_scope_unverified",
                    "scope": "outside_closed_configuration_producers"})
            else:
                result["classified_changes"].append({"file": path, "scope": classified, "runtime_equivalent": False})
        if result["unknown_nodes"]:
            return result
        result.update(configuration_compatible=True, configuration_source_files=sorted(closure),
                      proof_scope="unchanged source-bound configuration producer/import/resolver and package requirement bindings")
        return result
    except (CPAMPContractError, TypeError, ValueError, KeyError):
        result["unknown_scopes"].append("configuration producer/import/resolver dependency could not be bound")
        return result
