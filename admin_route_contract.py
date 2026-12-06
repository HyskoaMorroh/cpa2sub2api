"""Discover administrative operation routes from source DTOs and Gin consumers.

Names below identify the converter's operation roles. Server paths, controller
names, parameter names and wrapper fields come from verified Git source bytes.
"""
from __future__ import annotations

import copy
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
from functools import lru_cache
from pathlib import Path, PurePosixPath
import re
from urllib.parse import urlencode, urlsplit, parse_qsl

import dynamic_source_contract as dynamic
import native_option_roles as syntax
from proxy_contract import _schema
from source_compatibility import compact, _end, _lines


class AdminRouteError(ValueError):
    pass


_CONTRACTS = {}
_RESOLVED = ContextVar("cpa2sub2api_resolved_admin_route", default=None)


def _dir(row):
    return str(PurePosixPath(row["path"]).parent)


# One entry per distinct source file of the verified snapshot. A fixed small
# bound evicts continuously on a repository with more Go files than the bound
# and re-tokenizes every file on each route-binding pass.
@lru_cache(maxsize=None)
def _cached_imports(text):
    result = {}
    for row in dynamic._request_go_declarations(text).values():
        if row["kind"] != "import":
            continue
        for i, token in enumerate(row["source_tokens"]):
            if token.startswith('"'):
                value = json.loads(token)
                previous = row["source_tokens"][i - 1] if i else ""
                alias = previous if re.fullmatch(r"[A-Za-z_]\w*", previous) and previous != "import" else value.rsplit("/", 1)[-1]
                result[alias] = value
    return result


def _imports(text):
    return dynamic._pure_parser_cache_call(_cached_imports,text)


_imports.cache_clear=_cached_imports.cache_clear
_imports.cache_info=_cached_imports.cache_info
_imports.__wrapped__=_cached_imports.__wrapped__


def _inventory(texts, known):
    required = [set(fields) for fields in known if fields]
    selected = {}
    for path, text in texts.items():
        if not path.endswith(".go") or path.endswith("_test.go"):
            continue
        tags = set(re.findall(r'\bjson:"([^",]+)', text))
        if (re.search(r"\.(?:Group|GET|POST|PUT|PATCH|DELETE|Query|Param)\s*\(", text)
                or any(keys.issubset(tags) for keys in required)):
            selected[path] = text
    first, _ = dynamic._request_source_inventory(selected)
    receivers = {row["receiver"] for declarations in first.values() for row in declarations.values()
                 if row["kind"] == "func" and "ShouldBindJSON" in row["body"]}
    for path, text in texts.items():
        if path.endswith(".go") and not path.endswith("_test.go") and any(re.search(r"\b" + re.escape(name) + r"\b", text) for name in receivers):
            selected[path] = text
    parsed, _ = dynamic._request_source_inventory(selected)
    functions, structures = [], {}
    for path, declarations in parsed.items():
        for value in declarations.values():
            row = dict(value, path=path)
            if row["kind"] == "func":
                functions.append(row)
            elif row["kind"] == "type" and row["body"]:
                structures[(_dir(row), row["name"])] = row
    modules = {}
    for path, text in texts.items():
        if path.endswith("go.mod"):
            match = re.search(r"(?m)^module\s+(\S+)", text)
            if match:
                modules[match[1]] = str(PurePosixPath(path).parent)
    return selected, functions, structures, modules


def _type_key(path, name, texts, modules):
    name = name.lstrip("*")
    directory = str(PurePosixPath(path).parent)
    if "." not in name:
        return directory, name
    alias, symbol = name.split(".", 1)
    module = _imports(texts[path]).get(alias)
    options = [(base, root) for base, root in modules.items() if module == base or module and module.startswith(base + "/")]
    if len(options) != 1:
        return None
    base, root = options[0]
    return str(PurePosixPath(root) / module[len(base):].lstrip("/")), symbol


def _contexts(row, texts):
    imports = _imports(texts[row["path"]])
    aliases = {alias for alias, module in imports.items() if module == "github.com/gin-gonic/gin"}
    return {name for name, typ in syntax._parameters(row) if typ.lstrip("*") in {alias + ".Context" for alias in aliases}}


def _decoded(row, structures, texts, modules):
    contexts = _contexts(row, texts)
    tokens = row["body"]
    bindings = [args[0][1] for offset, name, args in syntax._calls(tokens, {"ShouldBindJSON"})
                if offset >= 2 and tokens[offset - 2] in contexts and len(args) == 1
                and len(args[0]) == 2 and args[0][0] == "&"]
    if len(set(bindings)) != 1:
        return None
    variable = bindings[0]
    declarations = [i for i in range(len(tokens) - 3) if tokens[i:i + 2] == ("var", variable)]
    if len(declarations) != 1:
        return None
    i = declarations[0] + 2
    if tokens[i:i + 2] == ("struct", "{"):
        return variable, _schema({"body": tokens[i + 2:_end(tokens, i + 1)]})
    name = tokens[i]
    if i + 2 < len(tokens) and tokens[i + 1] == ".":
        name += "." + tokens[i + 2]
    structure = structures.get(_type_key(row["path"], name, texts, modules))
    return (variable, _schema(structure)) if structure is not None else None


def _matches(schema, fields):
    return (bool(fields) and set(schema) == set(fields) and all(
        schema[name].get("type") == info.get("type")
        and schema[name].get("binding", "") == info.get("binding", "")
        and (not info.get("source_field") or schema[name].get("source_field") == info["source_field"])
        for name, info in fields.items()))


def _route_table(functions, texts):
    callers, groups, memo, prefixes, origins = {}, {}, {}, {}, {}
    for row in functions:
        groups[(row["path"], row["name"])] = syntax._assignment_rows(row["body"])
        for offset, name, args in syntax._calls(row["body"]):
            callers.setdefault(name, []).append((row, offset, args))
    def resolve(row, variable, seen=()):
        key = row["path"], row["name"], variable
        if key in seen or len(seen) > 16:
            return set()
        if key in memo:
            return memo[key]
        result = set()
        matches = [item for item in groups[(row["path"], row["name"])] if item["lhs"] == (variable,)
                   and len(item["rhs"]) >= 6 and item["rhs"][1:4] == (".", "Group", "(")]
        if len(matches) == 1:
            rhs = matches[0]["rhs"]
            values = syntax._split(rhs[4:-1])
            segment = syntax._literal(values[0], {}) if values else None
            if isinstance(segment, str):
                parents = resolve(row, rhs[0], seen + (key,))
                result = {base.rstrip("/") + "/" + segment.lstrip("/") for base in parents}
                parent_key = row["path"], row["name"], rhs[0]
                prefixes[key] = prefixes.get(parent_key) or (segment if parents == {""} else None)
                origins[key] = origins.get(parent_key, set()) | {row["path"]}
        else:
            imports = _imports(texts[row["path"]])
            for index, (name, typ) in enumerate(syntax._parameters(row)):
                if name != variable:
                    continue
                if typ.lstrip("*") in {alias + ".Engine" for alias, uri in imports.items() if uri == "github.com/gin-gonic/gin"}:
                    result.add("")
                else:
                    for caller, _, args in callers.get(row["name"], []):
                        if len(args) > index and len(args[index]) == 1:
                            caller_paths = resolve(caller, args[index][0], seen + (key,))
                            if not caller_paths:
                                continue
                            result.update(caller_paths)
                            caller_key = caller["path"], caller["name"], args[index][0]
                            previous = prefixes.get(key)
                            incoming = prefixes.get(caller_key)
                            if previous is not None and incoming is not None and previous != incoming:
                                return set()
                            prefixes[key] = incoming
                            origins[key] = origins.get(key, set()) | origins.get(caller_key, set())
        memo[key] = result
        return result
    routes = []
    for row in functions:
        for offset, method, args in syntax._calls(row["body"], {"GET", "POST", "PUT", "PATCH", "DELETE"}):
            if offset < 2 or row["body"][offset - 1] != "." or len(args) < 2:
                continue
            leaf = syntax._literal(args[0], {})
            handler = compact(args[-1])
            if not isinstance(leaf, str) or len(handler) < 3 or handler[-2] != ".":
                continue
            bases = resolve(row, row["body"][offset - 2])
            if len(bases) == 1:
                path = (next(iter(bases)).rstrip("/") + "/" + leaf.lstrip("/")).rstrip("/") or "/"
                routes.append({"method": method, "path": path, "handler_symbol": handler[-1],
                               "handler_member": handler[-3], "source_file": row["path"],
                               "api_prefix": prefixes.get((row["path"], row["name"], row["body"][offset - 2])),
                               "route_source_files": sorted(origins.get((row["path"], row["name"], row["body"][offset - 2]), set()) | {row["path"]})})
    return routes


def _one(values, reason):
    unique = {json.dumps(value, sort_keys=True, default=str): value for value in values}
    if len(unique) != 1:
        raise AdminRouteError(reason)
    return next(iter(unique.values()))


def _bound_routes(handler, routes, structures, texts, modules):
    members = set()
    for structure in structures.values():
        for line in _lines(structure["body"]):
            if len(line) < 2 or not re.fullmatch(r"[A-Za-z_]\w*", line[0]):
                continue
            typ = "".join(token for token in line[1:] if not token.startswith("`"))
            if _type_key(structure["path"], typ, texts, modules) == (_dir(handler), handler["receiver"]):
                members.add(line[0])
    return [dict(route, handler_path=handler["path"]) for route in routes
            if route["handler_symbol"] == handler["name"] and route["handler_member"] in members]


def _parameters(row):
    return set(re.findall(r'\.Param\(\s*"([^"]+)"\s*\)', "".join(compact(row["body"]))))


def _id_consumer(row, parameter, texts):
    """Require the routed ID to reach receiver-owned calls without alteration."""
    tokens = row["body"]
    contexts = _contexts(row, texts)
    parsed = []
    for assignment in syntax._assignment_rows(tokens):
        calls = syntax._calls(assignment["rhs"], {"ParseInt"})
        if len(calls) != 1 or len(assignment["lhs"]) != 3 or assignment["lhs"][1] != ",":
            continue
        _, _, args = calls[0]
        if len(args) != 3 or syntax._literal(args[1], {}) != 10 or syntax._literal(args[2], {}) != 64:
            continue
        for context in contexts:
            if args[0] == (context, ".", "Param", "(", json.dumps(parameter), ")"):
                parsed.append((assignment["lhs"][0], assignment["offset"]))
    if len(parsed) != 1:
        raise AdminRouteError("administrative ID decoder is unverified")
    variable, offset = parsed[0]
    assignments = syntax._assignment_rows(tokens)
    if any(item["offset"] > offset and variable in item["lhs"] for item in assignments):
        raise AdminRouteError("administrative ID is changed after decoding")
    if any(tokens[i] == variable and tokens[i + 1] in {"++", "--", "+=", "-=", "*=", "/=", "%=", "<<=", ">>=", "&=", "|=", "^="}
           for i in range(len(tokens) - 1)):
        raise AdminRouteError("administrative ID is mutated")
    def exact(expression, seen=()):
        if expression == (variable,):
            return True
        if len(expression) != 1 or expression[0] in seen:
            return False
        rows = [item for item in assignments if item["lhs"] == expression]
        return len(rows) == 1 and exact(rows[0]["rhs"], seen + expression)
    consumers = []
    for at, name, args in syntax._calls(tokens):
        if at < 4 or tokens[at - 4:at - 3] != (row.get("receiver_name"),) or tokens[at - 3] != "." or tokens[at - 1] != ".":
            continue
        relevant = [argument for argument in args if variable in argument or exact(argument)]
        if relevant:
            if any(not exact(argument) for argument in relevant):
                raise AdminRouteError("administrative ID consumer changes the selector")
            consumers.append(name)
    if not consumers:
        raise AdminRouteError("administrative ID has no unchanged service consumer")
    return {"parameter": parameter, "source_variable": variable, "consumers": sorted(set(consumers))}


def safe_path(path):
    parsed = urlsplit(path)
    if (not isinstance(path, str) or not path.startswith("/") or path.startswith("//")
            or parsed.scheme or parsed.netloc or parsed.query or parsed.fragment
            or any(part in (".", "..") for part in path.split("/"))
            or not re.fullmatch(r"/[A-Za-z0-9_/:*.-]*", path)):
        raise AdminRouteError("administrative source path is invalid")
    return path


class _ReachabilityGraph:
    """Call resolution owned by one immutable source derivation."""

    def __init__(self, functions, texts, modules):
        self.texts = texts
        self.modules = modules
        self.index = {}
        self.adjacency = {}
        for row in functions:
            self.index.setdefault((_dir(row), row["name"], row["receiver"]), []).append(row)

    def children(self, row):
        # Retain row identity, including a caller-supplied root outside functions.
        key = id(row)
        cached = self.adjacency.get(key)
        if cached is not None and cached[0] is row:
            return cached[1]
        result = []
        imports = _imports(self.texts[row["path"]])
        for offset, name, _ in syntax._calls(row["body"]):
            directory = _dir(row)
            receiver = ""
            if offset >= 2 and row["body"][offset - 1] == ".":
                owner = row["body"][offset - 2]
                if owner == row.get("receiver_name"):
                    receiver = row["receiver"]
                elif owner in imports:
                    target = _type_key(row["path"], owner + ".placeholder", self.texts, self.modules)
                    if target is None:
                        continue
                    directory = target[0]
                else:
                    continue
            matches = self.index.get((directory, name, receiver), ())
            if len(matches) == 1:
                result.append(matches[0])
        children = tuple(result)
        self.adjacency[key] = (row, children)
        return children


def _reachable(row, functions, texts, modules, seen=(), *, _graph=None):
    key = row["path"], row["receiver"], row["name"]
    if key in seen or len(seen) > 8:
        return []
    graph = _graph if _graph is not None else _ReachabilityGraph(functions, texts, modules)
    result = {}
    best_depth = {}

    def visit(current, ancestors):
        current_key = current["path"], current["receiver"], current["name"]
        depth = len(ancestors)
        if current_key in ancestors or depth > 8:
            return
        if depth >= best_depth.get(current_key, 9):
            return
        best_depth[current_key] = depth
        result[current_key] = current
        # DFS order stays unchanged; a shallower revisit may expose new nodes.
        for child in graph.children(current):
            visit(child, ancestors + (current_key,))

    visit(row, seen)
    return list(result.values())


def _query_names(row, texts):
    contexts = _contexts(row, texts)
    return [(offset, syntax._literal(args[0], {})) for offset, name, args in syntax._calls(row["body"], {"Query"})
            if offset >= 2 and row["body"][offset - 2] in contexts and len(args) == 1
            and isinstance(syntax._literal(args[0], {}), str)]


def _pagination(row, functions, texts, modules, *, _graph=None):
    for parser in _reachable(row, functions, texts, modules, _graph=_graph):
        header = compact(parser["header"])
        at = header.index(parser["name"]) + 1
        tail = header[_end(header, at) + 1:]
        match = re.fullmatch(r"\((\w+),(\w+)int\)", "".join(tail))
        if not match:
            continue
        returned = match.groups()
        tokens = parser["body"]
        mapped = {name: [] for name in returned}
        for i, token in enumerate(tokens):
            if token != "if":
                continue
            cursor = i + 1
            while cursor < len(tokens) and tokens[cursor] != "{":
                if tokens[cursor] in ("(", "["):
                    cursor = _end(tokens, cursor)
                cursor += 1
            if cursor >= len(tokens):
                continue
            block_end = _end(tokens, cursor)
            writes = {item["lhs"][0] for item in syntax._assignment_rows(tokens[cursor + 1:block_end])
                      if len(item["lhs"]) == 1 and item["lhs"][0] in returned}
            queries = [name for offset, name in _query_names(parser, texts) if i < offset < cursor]
            if len(writes) == len(queries) == 1:
                mapped[next(iter(writes))].extend(queries)
        if all(mapped.values()):
            return {"page": mapped[returned[0]][0], "size": mapped[returned[1]][0],
                    "page_aliases": list(dict.fromkeys(mapped[returned[0]])),
                    "size_aliases": list(dict.fromkeys(mapped[returned[1]])), "source_file": parser["path"]}
    return None


def _batch_schema(row, structures, texts, modules, create):
    decoded = _decoded(row, structures, texts, modules)
    if decoded is None:
        return None
    paths = []
    def visit(schema, path=(), seen=()):
        for name, field in schema.items():
            typ = field["type"]
            key = _type_key(row["path"], typ.removeprefix("[]"), texts, modules)
            structure = structures.get(key)
            if structure is None or key in seen:
                continue
            nested = _schema(structure)
            if typ.startswith("[]") and _matches(nested, create):
                if any("required" in value.get("binding", "").split(",") for key, value in schema.items() if key != name):
                    raise AdminRouteError("administrative batch wrapper has an unproduced requirement")
                paths.append(path + (name,))
            elif not typ.startswith("[]"):
                visit(nested, path + (name,), seen + (key,))
    visit(decoded[1])
    return list(paths[0]) if len(paths) == 1 else None


def _export_payload(row, structures, texts, modules, account, proxy_required):
    required = {name for name, value in account.items() if "required" in value.get("binding", "").split(",")}
    for structure in structures.values():
        schema = _schema(structure)
        account_arrays, proxy_arrays = [], []
        for name, info in schema.items():
            if not info["type"].startswith("[]"):
                continue
            item = structures.get(_type_key(structure["path"], info["type"][2:], texts, modules))
            fields = _schema(item) if item else {}
            if required and required.issubset(fields):
                account_arrays.append(name)
            if proxy_required and proxy_required.issubset(fields):
                proxy_arrays.append(name)
        code = "".join(compact(row["body"]))
        if len(account_arrays) == len(proxy_arrays) == 1 and structure["name"] + "{" in code:
            return {"accounts": account_arrays[0], "proxies": proxy_arrays[0], "source_file": structure["path"]}
    return None


def _array_output(row, structures, texts, modules, required):
    def fields_for(structure, seen=()):
        key = _dir(structure), structure["name"]
        if key in seen:
            return {}
        result = _schema(structure)
        for line in _lines(structure["body"]):
            if not line or any(token.startswith("`") for token in line):
                continue
            name = "".join(line)
            embedded = structures.get(_type_key(structure["path"], name, texts, modules))
            if embedded is not None:
                result.update(fields_for(embedded, seen + (key,)))
        return result
    for _, name, args in syntax._calls(row["body"], {"make"}):
        if name != "make" or not args or args[0][:2] != ("[", "]"):
            continue
        typ = "".join(args[0][2:]).lstrip("*")
        structure = structures.get(_type_key(row["path"], typ, texts, modules))
        if structure is not None and required.issubset(fields_for(structure)):
            return True
    return False


def _version_candidates(functions, routes, structures, selected, modules):
    candidates = []
    for row in functions:
        body = "".join(compact(row["body"]))
        if re.search(r'\.H\{"version":\w+\.\w+,?\}', body):
            candidates.extend(route for route in _bound_routes(row, routes, structures, selected, modules)
                              if route["method"] == "GET" and not _parameters(row))
    return candidates


def derive_version(texts, hint=None):
    """Version metadata bootstrap; a packaged document hint is read-only.

    The complete-source route discovery follows the version response writer.
    Selected-file historical seeds can lack its body, so their exact immutable
    version path may still identify the routed GET without a function table.
    """
    selected, functions, structures, modules = _inventory(texts, ())
    routes = _route_table(functions, selected)
    candidates = _version_candidates(functions, routes, structures, selected, modules)
    if candidates:
        route = _one(candidates, "administrative version response is ambiguous")
    elif isinstance(hint, dict):
        options = [value for value in routes if value["method"] == "GET" and value["path"] == hint.get("full_path")]
        route = _one(options, "historical version route document is unavailable")
        if any(row["name"] == route["handler_symbol"] for row in functions):
            raise AdminRouteError("administrative version writer changed")
    else:
        raise AdminRouteError("administrative version writer is unavailable")
    prefix = route.get("api_prefix")
    if not prefix or not route["path"].startswith(prefix + "/"):
        raise AdminRouteError("administrative API prefix is unverified")
    return {"method": "GET", "path": route["path"][len(prefix):], "api_prefix": safe_path(prefix),
            "full_path": safe_path(route["path"]), "source_files": route["route_source_files"]}


def _export_query(row, functions, texts, modules, *, _graph=None):
    result = {}
    codecs = {}
    for helper in _reachable(row, functions, texts, modules, _graph=_graph):
        names = [name for _, name in _query_names(helper, texts)]
        if len(set(names)) != 1:
            continue
        header = "".join(compact(helper["header"]))
        body = "".join(compact(helper["body"]))
        if re.search(r"\)\(\[\]int64,error\)$", header) and ".ParseInt(" in body and ".Split(" in body:
            result["ids"] = names[0]
        elif re.search(r"\)\(bool,error\)$", header):
            if ".ParseBool(" in body:
                result["include_proxies"] = names[0]
                codecs["include_proxies"] = {"true": [str(True).lower()], "false": [str(False).lower()]}
            else:
                values = {}
                for match in re.finditer(r'case((?:"(?:\\.|[^"\\])*",?)+):return(true|false),nil', body):
                    values.setdefault(match[2], []).extend(json.loads(value) for value in re.findall(r'"(?:\\.|[^"\\])*"', match[1]))
                if set(values) == {"true", "false"}:
                    result["include_proxies"] = names[0]
                    codecs["include_proxies"] = values
    if set(result) != {"ids", "include_proxies"}:
        raise AdminRouteError("administrative credential export query roles are unverified")
    return result, codecs


def derive_contract(texts, core):
    native = core.get("derived", core)
    account_create = native.get("create_account_fields", {})
    group = native.get("group_write_schema", {})
    group_create, group_update = group.get("create", {}), group.get("update", {})
    update, bulk = native.get("update_account_fields", {}), native.get("bulk_update_account_fields", {})
    selected, functions, structures, modules = _inventory(texts, (account_create, update, bulk, group_create, group_update))
    reachability = _ReachabilityGraph(functions, selected, modules)
    routes = _route_table(functions, selected)
    result = {"verified": False, "operations": {}, "source_files": []}
    used = set()
    decoded = [(row, _decoded(row, structures, selected, modules)) for row in functions]
    proxy_schemas = []
    for structure in structures.values():
        schema = _schema(structure)
        protocols = [info for info in schema.values() if info.get("type") == "string"
                     and "oneof=" in info.get("binding", "") and "http" in info.get("binding", "").split("oneof=", 1)[1].split()]
        numeric_required = [info for info in schema.values() if info.get("type") in ("int", "int64")
                            and "required" in info.get("binding", "").split(",")]
        if (len(protocols) == len(numeric_required) == 1
                and any(request is not None and request[1] == schema for _, request in decoded)):
            proxy_schemas.append(schema)
    proxy_create = _one(proxy_schemas, "administrative proxy request schema is ambiguous")
    for resource, create_schema, update_schema in (("accounts", account_create, update), ("groups", group_create, group_update), ("proxies", proxy_create, None)):
        creators = [row for row, request in decoded if request and _matches(request[1], create_schema)]
        anchors = [(row, route) for row in creators for route in _bound_routes(row, routes, structures, selected, modules)
                   if route["method"] == "POST" and not _parameters(row)]
        creator, create = _one(anchors, "administrative " + resource + " create route is ambiguous")
        operations = {"create": create}
        family = [row for row in functions if row["receiver"] == creator["receiver"] and _dir(row) == _dir(creator)]
        family_routes = [(row, route) for row in family for route in _bound_routes(row, routes, structures, selected, modules)]
        for action, verb in (("get", "GET"), ("delete", "DELETE")):
            operations[action] = _one([route for row, route in family_routes if route["method"] == verb
                and re.fullmatch(re.escape(create["path"]) + r"/:([A-Za-z_]\w*)", route["path"])
                and _parameters(row) == {route["path"].rsplit(":", 1)[1]}], "administrative " + resource + " " + action + " route is ambiguous")
            handler = _one([row for row, route in family_routes if route["path"] == operations[action]["path"]
                            and route["method"] == operations[action]["method"]], "administrative ID handler is ambiguous")
            operations[action]["id_consumer"] = _id_consumer(handler, operations[action]["path"].rsplit(":", 1)[1], selected)
        updaters = [row for row, request in decoded if request and (update_schema is None or _matches(request[1], update_schema))
                    and row["receiver"] == creator["receiver"] and _dir(row) == _dir(creator)]
        operations["update"] = _one([route for row in updaters for route in _bound_routes(row, routes, structures, selected, modules)
            if route["method"] in {"PUT", "PATCH", "POST"} and _parameters(row)
            and re.fullmatch(re.escape(create["path"]) + r"/:([A-Za-z_]\w*)", route["path"])], "administrative " + resource + " update route is ambiguous")
        update_handler = _one([row for row in updaters for route in _bound_routes(row, routes, structures, selected, modules)
                               if route["path"] == operations["update"]["path"] and route["method"] == operations["update"]["method"]],
                              "administrative update ID handler is ambiguous")
        operations["update"]["id_consumer"] = _id_consumer(
            update_handler, operations["update"]["path"].rsplit(":", 1)[1], selected)
        resource_required = {name for name, info in create_schema.items() if "required" in info.get("binding", "").split(",")}
        paginated = [(route, _pagination(row, functions, selected, modules, _graph=reachability)) for row, route in family_routes
                     if route["method"] == "GET" and not _parameters(row)
                     and _array_output(row, structures, selected, modules, resource_required)]
        collections = [(route, paging) for route, paging in paginated if paging]
        if resource == "accounts":
            route, paging = _one(collections, "administrative accounts pagination route is ambiguous")
            operations["list"] = dict(route, query={"page": paging["page"], "size": paging["size"]})
            used.add(paging["source_file"])
            batches = [(route, _batch_schema(row, structures, selected, modules, create_schema)) for row, route in family_routes
                       if route["method"] in {"POST", "PUT", "PATCH"} and not _parameters(row)]
            route, wrapper = _one([(route, wrapper) for route, wrapper in batches if wrapper], "administrative account batch wrapper is ambiguous")
            operations["batch_create"] = dict(route, body_path=wrapper)
            bulk_handlers = [row for row, request in decoded if request and _matches(request[1], bulk)]
            route, handler = _one([(route, row) for row in bulk_handlers for route in _bound_routes(row, routes, structures, selected, modules)
                                  if route["method"] in {"POST", "PUT", "PATCH"}], "administrative account bulk update is ambiguous")
            code = "".join(compact(handler["body"]))
            field = re.findall(r"len\(\w+\.(\w+)\)==0&&\w+\.\w+==nil", code)
            keys = [name for name, info in bulk.items() if info.get("source_field") in field and info.get("type") == "[]int64"]
            operations["bulk_update"] = dict(route, ids_field=_one(keys, "administrative account bulk ID field is ambiguous"))
            proxy_fields = {name for name, info in proxy_create.items() if "required" in info.get("binding", "").split(",")}
            exports = [(route, row, _export_payload(row, structures, selected, modules, create_schema, proxy_fields))
                       for row, route in family_routes if route["method"] == "GET" and not _parameters(row)]
            route, handler, payload = _one([item for item in exports if item[2]], "administrative account export payload is ambiguous")
            query, codecs = _export_query(handler, functions, selected, modules, _graph=reachability)
            operations["export"] = dict(route, query=query, query_values=codecs, payload=payload)
            used.add(payload["source_file"])
        else:
            candidates = []
            for row, route in family_routes:
                if route["method"] != "GET" or _parameters(row) or _pagination(row, functions, selected, modules, _graph=reachability):
                    continue
                if any(other["path"] == route["path"] and other["method"] == "POST" for _, other in family_routes):
                    # A paired snapshot import/export endpoint is not the
                    # read-only entity collection needed by synchronization.
                    continue
                required = {name for name, info in create_schema.items() if "required" in info.get("binding", "").split(",")}
                if _array_output(row, structures, selected, modules, required):
                    candidates.append(route)
            operations["list_all"] = _one(candidates, "administrative groups full list is ambiguous")
        for action, operation in operations.items():
            safe_path(operation["path"])
            used.update((operation["source_file"], operation["handler_path"]))
            used.update(operation.get("route_source_files", []))
            result["operations"][resource + "." + action] = operation
    version = _version_candidates(functions, routes, structures, selected, modules)
    if version:
        result["operations"]["version"] = _one(version, "administrative version response role is ambiguous")
        used.update((result["operations"]["version"]["source_file"], result["operations"]["version"]["handler_path"]))
    result.update(verified=True, source_files=sorted(used), source_contract_id=core.get("contract_id"),
                  source_sha256={path: hashlib.sha256(texts[path].encode("utf8")).hexdigest() for path in sorted(used)})
    result["proof_sha256"] = hashlib.sha256(json.dumps(result, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
    return result


def _selected_source(settings):
    report = settings.get("dynamic_contract")
    root = settings.get("dynamic_contract_cache_dir") or str(Path(__file__).parent / ".upstream_cache")
    # A packaged DTO document remains a valid I/O-shape input, not generation
    # authority. Source route selection may use the fully verified cache while
    # all payload/current/plan guards keep the caller's original context.
    if report is None or report == dynamic.load_reviewed_bundle():
        report = json.loads((Path(root) / "dynamic-contracts" / "last-report.json").read_text(encoding="utf8"))
    dynamic.assert_reviewed(report)
    binding = settings.get("_replacement_target_binding")
    if binding is not None:
        dynamic.verify_target_revision(binding.get("observed_identity"), report, binding=binding)
        return binding["target_contract"], binding["cache_root"], report
    return report["contracts"]["sub2api"], report.get("cache_root") or root, report


def for_settings(settings, role=None):
    core, root, report = _selected_source(settings)
    key = (core["contract_id"], "version" if role == "version" else "crud")
    if key not in _CONTRACTS:
        loaded = dynamic.load_snapshot(root, "sub2api", core["commit"], include_texts=True)
        snapshot, texts = loaded if isinstance(loaded, tuple) else (None, None)
        if not snapshot or any(snapshot.get(name) != core.get(name) for name in ("repo", "commit", "contract_id", "derived")):
            raise AdminRouteError("administrative route source identity changed")
        if role == "version":
            route = derive_version(texts)
            _CONTRACTS[key] = {"verified": True, "operations": {"version": {"method": route["method"], "path": route["full_path"]}}}
        else:
            _CONTRACTS[key] = derive_contract(texts, core)
    return copy.deepcopy(_CONTRACTS[key])


def operation(settings, role, *, ident=None, query=None):
    contract = for_settings(settings, role)
    item = contract["operations"].get(role)
    if item is None:
        raise AdminRouteError("administrative source operation is unavailable: " + role)
    path = item["path"]
    parameters = re.findall(r":([A-Za-z_]\w*)", path)
    if parameters:
        if len(parameters) != 1 or type(ident) is not int or ident <= 0:
            raise AdminRouteError("exact positive administrative ID is required")
        path = path.replace(":" + parameters[0], str(ident))
    elif ident is not None:
        raise AdminRouteError("administrative route has no ID parameter")
    if query:
        fields = item.get("query", {})
        if any(name not in fields for name in query):
            raise AdminRouteError("administrative query role is unverified")
        encoded = []
        for name, value in query.items():
            codec = item.get("query_values", {}).get(name)
            if codec:
                boolean = str(value).lower()
                if boolean not in codec or not codec[boolean]:
                    raise AdminRouteError("administrative boolean query value is unverified")
                value = boolean if boolean in codec[boolean] else codec[boolean][0]
            encoded.append((fields[name], value))
        path += "?" + urlencode(encoded)
    return item["method"], path, item


@contextmanager
def resolved_call(api, method, path):
    token = _RESOLVED.set((id(api), method, path))
    try:
        yield
    finally:
        _RESOLVED.reset(token)


def is_resolved(api, method, path):
    return _RESOLVED.get() == (id(api), method, path)


def wrap_batch(item, accounts):
    value = list(accounts)
    for field in reversed(item.get("body_path", [])):
        value = {field: value}
    if not isinstance(value, dict):
        raise AdminRouteError("administrative batch serialization is unavailable")
    return value


def compatibility_call(api, settings, method, path, body=None):
    """Translate retained internal SDK selectors; never emit their path text.

    Old guarded helpers pass an internal administration selector to _call.
    The actual HTTP route and query names are resolved from the same source
    contract as the new explicit operation methods.
    """
    if is_resolved(api, method, path):
        return method, path, body
    parsed = urlsplit(path)
    match = re.fullmatch(r"/.*/admin/(accounts|groups|proxies)(?:/([^/]+))?", parsed.path)
    role, ident, query = None, None, None
    if match:
        resource, leaf = match.groups()
        if leaf is None:
            role = "create" if method == "POST" else "list" if resource == "accounts" else None
        elif leaf.isdigit():
            ident = int(leaf)
            role = {"GET": "get", "PUT": "update", "DELETE": "delete"}.get(method)
        else:
            role = {"all": "list_all", "batch": "batch_create", "bulk-update": "bulk_update", "data": "export"}.get(leaf)
        if role:
            role = resource + "." + role
            logical = {"page_size": "size", "page": "page", "ids": "ids", "include_proxies": "include_proxies"}
            query = {logical[name]: value for name, value in parse_qsl(parsed.query, keep_blank_values=True)} if parsed.query else None
    elif method == "GET" and re.fullmatch(r"/.*/admin/system/version", parsed.path):
        role = "version"
    if role is None:
        return method, path, body
    actual_method, actual_path, spec = operation(settings, role, ident=ident, query=query)
    if role == "accounts.batch_create":
        if not isinstance(body, dict) or set(body) != {"accounts"}:
            raise AdminRouteError("legacy batch wrapper is not a complete internal DTO")
        body = wrap_batch(spec, body["accounts"])
    elif role == "accounts.bulk_update" and spec.get("ids_field") != "account_ids":
        if not isinstance(body, dict) or "account_ids" not in body or spec["ids_field"] in body:
            raise AdminRouteError("legacy bulk selector is missing or conflicting")
        body = dict(body)
        body[spec["ids_field"]] = body.pop("account_ids")
    return actual_method, actual_path, body
