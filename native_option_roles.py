"""Source-derived account modes and server configuration roles.

This is a bounded Go syntax/data-flow recognizer, not a list of upstream
functions, paths, credential keys or model versions. Unknown syntax produces
an unverified role instead of an assumed capability. The caller binds these
facts to its verified Git tree and immutable source snapshot.
"""
import hashlib
import json
import re
from collections import OrderedDict
from threading import RLock

from source_compatibility import SourceShapeError, compact, go_declarations, _end, _lines

from dynamic_source_contract import _ParserScratchCache
_INDEX_MEMO = _ParserScratchCache()
_INDEX_LOCK = RLock()
_CALLS_CACHE = OrderedDict()
_CALLS_CACHE_LOCK = RLock()
_CALLS_CACHE_LIMIT = 4096
_GO_TIME_NS={"Nanosecond":1,"Microsecond":1000,"Millisecond":1000000,
             "Second":1000000000,"Minute":60000000000,"Hour":3600000000000}


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _split(tokens, separator=","):
    result, start, i = [], 0, 0
    while i < len(tokens):
        if tokens[i] in ("(", "[", "{"):
            i = _end(tokens, i)
        elif tokens[i] == separator:
            result.append(compact(tokens[start:i])); start = i + 1
        i += 1
    result.append(compact(tokens[start:]))
    return result


def _literal(tokens, constants):
    tokens = compact(tokens)
    if not tokens:
        return None
    if len(tokens) == 1:
        token = tokens[0]
        if token in constants:
            return constants[token]
        if token in ("true", "false"):
            return token == "true"
        if token.startswith('"'):
            try:return json.loads(token)
            except ValueError:return None
        if token.startswith("`") and token.endswith("`"):
            return token[1:-1]
        try:return int(token, 0)
        except ValueError:
            try:return float(token)
            except ValueError:return None
    if len(tokens) == 2 and tokens[0] == "-":
        value = _literal(tokens[1:], constants)
        return -value if type(value) in (int, float) else None
    if tokens[0] == "(" and _end(tokens, 0) == len(tokens) - 1:
        return _literal(tokens[1:-1], constants)
    # These are Go scalar conversions, never arbitrary function execution.
    cast = re.fullmatch(r"(u?int)(8|16|32|64)?", tokens[0])
    if cast and len(tokens) >= 4 and tokens[1] == "(" and _end(tokens, 1) == len(tokens)-1:
        value = _literal(tokens[2:-1], constants)
        bits = int(cast[2] or 32)  # int's portable guaranteed range is 32 bits.
        minimum, maximum = (0, (1 << bits)-1) if cast[1] == "uint" else (-(1 << (bits-1)), (1 << (bits-1))-1)
        return value if type(value) is int and minimum <= value <= maximum else None
    # Split at the last lowest-precedence operation: Go operations associate
    # left, and integer division must not silently become a float.
    for operators in (("+", "-"), ("*", "/", "%", "<<", ">>")):
        positions, i = [], 0
        while i < len(tokens):
            if tokens[i] in ("(", "[", "{"):
                i = _end(tokens, i)
            elif i > 0 and tokens[i] in operators:
                positions.append(i)
            i += 1
        if positions:
            at = positions[-1]; operator = tokens[at]
            left, right = _literal(tokens[:at], constants), _literal(tokens[at+1:], constants)
            if type(left) not in (int, float) or type(right) not in (int, float):return None
            try:
                if operator == "+":return left+right
                if operator == "-":return left-right
                if operator == "*":return left*right
                if operator == "/":
                    if type(left) is int and type(right) is int:
                        quotient = abs(left)//abs(right)
                        return -quotient if (left < 0) != (right < 0) else quotient
                    return left/right
                if type(left) is not int or type(right) is not int:return None
                if operator == "%":
                    quotient = abs(left)//abs(right)
                    if (left < 0) != (right < 0):quotient = -quotient
                    return left-quotient*right
                if not 0 <= right <= 63:return None
                return left << right if operator == "<<" else left >> right
            except ZeroDivisionError:return None
    # time units are language/library semantics, not upstream option values.
    if len(tokens) == 3 and tokens[0] in constants.get("__time_aliases__", ()) and tokens[1] == "." and tokens[2] in ("Second", "Minute", "Hour"):
        return {"Second":1,"Minute":60,"Hour":3600}[tokens[2]]
    if len(tokens) >= 6 and tokens[0] in constants.get("__time_aliases__", ()) and tokens[1:4] == (".", "Duration", "("):
        end = _end(tokens, 3)
        if end == len(tokens)-1:return _literal(tokens[4:end], constants)
    return None


def _time_ns_tokens(tokens, aliases):
    result=[];index=0
    while index<len(tokens):
        if (index+2<len(tokens) and tokens[index] in aliases and tokens[index+1]=="."
                and tokens[index+2] in _GO_TIME_NS):
            result.append(str(_GO_TIME_NS[tokens[index+2]]));index+=3
        else:result.append(tokens[index]);index+=1
    return tuple(result)


def _duration_literal_seconds(tokens, constants, aliases):
    """Evaluate Go Duration constants in nanoseconds before conversion."""
    value=_literal(_time_ns_tokens(tokens,aliases),dict(constants.get("__duration_ns_constants__",{}),
                                                     __time_aliases__=aliases))
    if type(value) not in (int,float) or int(value)!=value:return None
    result=value/1000000000
    return int(result) if int(result)==result else result


def _index(texts):
    import dynamic_source_contract as dynamic
    go_texts={path:text for path,text in texts.items() if path.endswith(".go") and not path.endswith("_test.go")}
    stamp=(dynamic._request_go_declarations,tuple((path,_sha(text)) for path,text in sorted(go_texts.items())))
    with _INDEX_LOCK:
        found=_INDEX_MEMO.get(stamp)
        if found is not None:
            _INDEX_MEMO.move_to_end(stamp)
            return found
    inventory,errors=dynamic._request_source_inventory(go_texts)
    records, structs, constants, assignments = [], {}, {}, []
    for path, text in go_texts.items():
        declarations=inventory.get(path)
        if declarations is None:continue
        aliases=set();string_aliases=set();imports={}
        for declaration in declarations.values():
            if declaration["kind"]=="import":
                tokens=declaration["source_tokens"]
                for i,token in enumerate(tokens):
                    if token.startswith('"'):
                        try:import_path=json.loads(token)
                        except ValueError:continue
                        alias=tokens[i-1] if i and re.fullmatch(r"[A-Za-z_]\w*",tokens[i-1]) and tokens[i-1]!="import" else import_path.rsplit("/",1)[-1]
                        imports[alias]=import_path
                        if token=='"time"':aliases.add(alias)
                        elif token=='"strings"':string_aliases.add(alias)
        for declaration in declarations.values():
            item = dict(declaration, path=path, namespace=path.replace("\\", "/").rpartition("/")[0],
                        time_aliases=aliases, string_aliases=string_aliases, imports=imports)
            # Shared inventories compact function bodies for request analysis.
            # Reuse their tokenization while retaining Go statement newlines.
            if item["kind"] in ("func","type") and item.get("body"):
                raw=item["source_tokens"];header=compact(item["header"])
                # A declaration's body follows its already parsed header.
                # Matching each growing brace prefix repeatedly is quadratic
                # for large Go functions; advance through the header once.
                matched=0;brace=None
                for i,token in enumerate(raw):
                    if token=="\n":continue
                    if matched<len(header):
                        if token!=header[matched]:break
                        matched+=1
                    else:
                        if token=="{":brace=i
                        break
                if brace is not None:
                    item["body"]=raw[brace+1:_end(raw,brace)]
            if item["kind"] == "func":records.append(item)
            elif item["kind"] == "type" and item["body"]:
                structs.setdefault(item["name"], []).append(item)
            elif item["kind"] in ("const", "var"):
                raw = item["source_tokens"][1:]
                if compact(raw)[:1] == ("(",):
                    first = next(i for i, value in enumerate(raw) if value == "(")
                    raw = raw[first+1:_end(raw, first)]
                for line in _lines(raw):
                    if "=" not in line:continue
                    equal = line.index("=")
                    if equal and re.fullmatch(r"[A-Za-z_]\w*", line[0]):
                        assignments.append((line[0], line[equal+1:],aliases))
    for _ in range(8):
        progress = False
        for name, expression, aliases in assignments:
            value = _literal(expression, dict(constants,__time_aliases__=aliases))
            if value is not None and name not in constants:
                constants[name] = value; progress = True
        if not progress:break
    duration_constants={}
    for _ in range(8):
        progress=False
        for name,expression,aliases in assignments:
            value=_literal(_time_ns_tokens(expression,aliases),dict(duration_constants,__time_aliases__=aliases))
            if value is not None and name not in duration_constants:
                duration_constants[name]=value;progress=True
        if not progress:break
    constants["__duration_ns_constants__"]=duration_constants
    functions = {}
    for item in records:functions.setdefault(item["name"], []).append(item)
    constants["__source_errors__"]=errors
    result=(records,structs,constants,functions)
    with _INDEX_LOCK:
        _INDEX_MEMO[stamp]=result
        while len(_INDEX_MEMO)>2:_INDEX_MEMO.popitem(last=False)
    return result


def _struct_fields(item):
    result = []
    for line in _lines(item["body"]):
        if len(line)<2:continue
        tags = next((value[1:-1] for value in line if value.startswith("`")), "")
        match = re.search(r'\bmapstructure:"([^"]*)"', tags)
        if not match:continue
        tag = match.group(1).split(",")[0]
        if not tag or tag == "-":continue
        type_tokens = tuple(value for value in line[1:] if not value.startswith("`"))
        result.append((line[0], tag, "".join(type_tokens).lstrip("*")))
    return result


def _calls(tokens, names=None):
    # Most function bodies contain none of the requested callees.  A cheap
    # membership scan avoids bracket matching and per-token identifier checks
    # for those bodies; it is important for multi-megabyte upstream sources.
    if names is not None and not any(token in names for token in tokens):
        return []
    # Several analysis passes ask for different callees over the same large
    # function body.  Cache the complete call map once per token sequence and
    # filter it for subsequent requests.
    # A result parsed with a filter can only serve that same filter.
    cache_key = None
    if len(tokens) >= 32:
        tokens = tuple(tokens)
        cache_key = (tokens, None if names is None else frozenset(names))
        with _CALLS_CACHE_LOCK:
            cached = _CALLS_CACHE.get(cache_key)
            if cached is not None:
                _CALLS_CACHE.move_to_end(cache_key)
                return cached
            complete_key = (tokens, None)
            if names is not None:
                cached = _CALLS_CACHE.get(complete_key)
                if cached is not None:
                    _CALLS_CACHE.move_to_end(complete_key)
                    return [row for row in cached if row[1] in names]
    # Match each bracket once for this invocation. Completed inner spans stay
    # useful even when unrelated surrounding syntax is malformed; a relevant
    # unmatched span still goes through the original conservative parser.
    pairs = {"(": ")", "[": "]", "{": "}"}
    endings = None
    def match_brackets():
        result, stack = {}, []
        for position, token in enumerate(tokens):
            if token in pairs:
                stack.append((position, pairs[token]))
            elif token in (")", "]", "}"):
                if stack and stack[-1][1] == token:
                    opening, _ = stack.pop()
                    result[opening] = position
                else:
                    stack.clear()
        return result

    def arguments(start, end):
        result, begin, position = [], start, start
        while position < end:
            token = tokens[position]
            if token in pairs:
                closing = endings.get(position)
                if closing is None or closing >= end:
                    return _split(tokens[start:end])
                position = closing
            elif token == ",":
                result.append(compact(tokens[begin:position]))
                begin = position + 1
            position += 1
        result.append(compact(tokens[begin:end]))
        return result

    result, i = [], 0
    while i+1 < len(tokens):
        name = tokens[i]
        if tokens[i+1] == "(" and name.isidentifier() and (names is None or name in names):
            if endings is None:
                endings = match_brackets()
            end = endings.get(i+1)
            if end is None:
                end = _end(tokens, i+1)
                values = _split(tokens[i+2:end])
            else:
                values = arguments(i+2, end)
            result.append((i, name, values))
        i += 1
    if cache_key is not None:
        with _CALLS_CACHE_LOCK:
            _CALLS_CACHE[cache_key] = result
            _CALLS_CACHE.move_to_end(cache_key)
            while len(_CALLS_CACHE) > _CALLS_CACHE_LIMIT:
                _CALLS_CACHE.popitem(last=False)
    return result


def derive_config_options(texts):
    records, structs, constants, functions = _index(texts)
    namespace_defaults, namespace_sources = {}, {}
    for item in records:
        for _, name, args in _calls(item["body"], {"SetDefault"}):
            if len(args)!=2:continue
            key = _literal(args[0], constants)
            if not isinstance(key,str):continue
            value = _literal(args[1], dict(constants,__time_aliases__=item["time_aliases"]))
            if value is not None:
                namespace_defaults.setdefault(item["namespace"], {})[key] = value
                namespace_sources.setdefault(item["namespace"], {})[key] = item["path"]
    def flatten(name, namespace, go_path=(), key_path=(), seen=()):
        candidates = [item for item in structs.get(name, []) if item["namespace"] == namespace]
        if name in seen or len(seen)>20 or len(candidates)!=1:return {}
        item = candidates[0]; result = {}
        for field, tag, typ in _struct_fields(item):
            nested = flatten(typ,namespace,go_path+(field,),key_path+(tag,),seen+(name,))
            if nested:result.update(nested)
            else:result[".".join(key_path+(tag,))] = {"go_path":list(go_path+(field,)),
                "go_type":typ,"source_file":item["path"]}
        return result
    choices = []
    for name, items in structs.items():
        for namespace in {item["namespace"] for item in items}:
            paths = flatten(name,namespace)
            defaults = namespace_defaults.get(namespace,{})
            covered = set(paths)&set(defaults)
            if covered:choices.append((len(covered),name,namespace,paths))
    choices.sort(key=lambda value:value[0],reverse=True)
    if not choices or len(choices)>1 and choices[0][0]==choices[1][0]:
        return {"verified":False,"reason":"native_configuration_root_unverified","paths":{},"defaults":{}}
    _,root,namespace,paths = choices[0]
    defaults = namespace_defaults.get(namespace,{})
    default_sources = namespace_sources.get(namespace,{})
    used = {row["source_file"] for row in paths.values()} | set(default_sources.values())
    env = _environment_roles([item for item in records if item["namespace"] == namespace], constants)
    for key, value in paths.items():
        value["env_key"] = _environment_key(key, env)
    return {"verified":True,"root_struct":root,"paths":paths,"defaults":defaults,
        "environment":env,
        "default_source_files":default_sources,"source_files":sorted(used),
        "source_sha256":{path:_sha(texts[path]) for path in sorted(used)}}


def _environment_roles(records, constants):
    replacements, prefixes, automatic, bindings, used = [], [], False, {}, set()
    for item in records:
        for _, name, args in _calls(item["body"], {"AutomaticEnv","SetEnvPrefix","SetEnvKeyReplacer","BindEnv"}):
            used.add(item["path"])
            if name=="AutomaticEnv" and not any(args):automatic=True
            elif name=="SetEnvPrefix" and len(args)==1:
                value=_literal(args[0],constants)
                if isinstance(value,str):prefixes.append(value)
            elif name=="BindEnv" and len(args)>=2:
                values=[_literal(arg,constants) for arg in args]
                if all(isinstance(value,str) for value in values):bindings[values[0]]=values[1:]
            elif name=="SetEnvKeyReplacer" and len(args)==1:
                for _,callee,nested in _calls(args[0],{"NewReplacer"}):
                    values=[_literal(arg,constants) for arg in nested]
                    if len(values)%2==0 and all(isinstance(value,str) for value in values):
                        replacements.append(tuple(zip(values[::2],values[1::2])))
    strategies=set(replacements);prefixes=set(prefixes)
    return {"verified":automatic and len(strategies)<=1 and len(prefixes)<=1,
        "automatic":automatic,"replacements":[list(pair) for pair in next(iter(strategies),())],
        "prefix":next(iter(prefixes),""),"case":"upper","explicit_bindings":bindings,
        "source_files":sorted(used)}


def _environment_key(key, env):
    bound=env.get("explicit_bindings",{}).get(key)
    if isinstance(bound,list) and len(bound)==1:return bound[0]
    if not env.get("verified"):return None
    result=(env["prefix"]+"_" if env["prefix"] else "")+key
    for old,new in env["replacements"]:result=result.replace(old,new)
    return result.upper()


def _parameters(item):
    header=item["header"]
    for i,value in enumerate(header):
        if value==item["name"] and i+1<len(header) and header[i+1]=="(":
            result=[];pending=[]
            for part in _split(header[i+2:_end(header,i+1)]):
                if len(part)==1:pending.append(part[0]);continue
                if len(part)>=2:
                    typ="".join(part[1:])
                    result.extend((name,typ) for name in pending+[part[0]])
                    pending=[]
            return result
    return []


def _returns(item):
    tokens=item["body"];result=[]
    for i,token in enumerate(tokens):
        if token!="return":continue
        cursor=i+1;start=cursor
        while cursor<len(tokens) and tokens[cursor] not in ("\n",";","}"):
            if tokens[cursor] in ("(","["):cursor=_end(tokens,cursor)
            cursor+=1
        if cursor>start:result.append(compact(tokens[start:cursor]))
    return result


def _duration_facts(expression, item, config, constants, functions, depth=0):
    if depth>6:return {"config_paths":set(),"fixed_seconds":set(),"unknown":True}
    paths=set();fixed=set();unknown=False
    text="".join(compact(expression))
    refs=_config_ref(expression,config)
    time_aliases=item.get("time_aliases",set())
    if refs and any(re.search(re.escape(alias)+r"\.Duration\(.+\)\*"+re.escape(alias)+r"\.Second\b",text) for alias in time_aliases):paths.update(refs)
    elif refs:unknown=True
    if paths:return {"config_paths":paths,"fixed_seconds":fixed,"unknown":unknown}
    value=_literal(expression,dict(constants,__time_aliases__=time_aliases))
    if type(value) in (int,float):return {"config_paths":paths,"fixed_seconds":{value},"unknown":False}
    choices=[]
    if len(compact(expression))==1:
        variable=compact(expression)[0];tokens=item["body"]
        for i,token in enumerate(tokens):
            if token==variable and i+1<len(tokens) and tokens[i+1] in (":=","="):
                cursor=i+2;start=cursor
                while cursor<len(tokens) and tokens[cursor] not in ("\n",";","}"):
                    if tokens[cursor] in ("(","["):cursor=_end(tokens,cursor)
                    cursor+=1
                choices.append((tokens[start:cursor],item))
    for _,name,args in _calls(expression):
        if not any(args) and len(functions.get(name,[]))==1:
            function=functions[name][0]
            choices.extend((value,function) for value in _returns(function))
    if not choices:return {"config_paths":paths,"fixed_seconds":fixed,"unknown":True}
    for value,function in choices:
        facts=_duration_facts(value,function,config,constants,functions,depth+1)
        paths.update(facts["config_paths"]);fixed.update(facts["fixed_seconds"]);unknown|=facts["unknown"]
    return {"config_paths":paths,"fixed_seconds":fixed,"unknown":unknown}


def derive_session_ttl_role(texts, config):
    records, structs, constants, functions = _index(texts)
    setters={};used=set()
    for item in records:
        params=_parameters(item)
        durations=[(i,name) for i,(name,typ) in enumerate(params) if typ.endswith(".Duration")]
        if len(durations)!=1 or sum(typ in ("int","int64") for name,typ in params)<2 or not any(typ=="string" for name,typ in params):continue
        index,name=durations[0]
        if any(len(args)>=3 and args[-1]==(name,) for _,method,args in _calls(item["body"],{"Set","Expire"})):
            setters[item["name"]]=index;used.add(item["path"])
    # Forwarding wrappers preserve the same time.Duration argument. Their
    # source names are discovered through calls to the actual cache setters.
    for _ in range(8):
        changed=False
        for item in records:
            params=_parameters(item)
            durations=[(i,name) for i,(name,typ) in enumerate(params) if typ.endswith(".Duration")]
            if len(durations)!=1:continue
            index,name=durations[0]
            if any(len(args)>setters[method] and args[setters[method]]==(name,)
                   for _,method,args in _calls(item["body"],set(setters))):
                if item["name"] not in setters:setters[item["name"]]=index;changed=True;used.add(item["path"])
        if not changed:break
    witnesses=[];keys=set()
    for item in records:
        if item["name"] in setters:continue
        for offset,name,args in _calls(item["body"],set(setters)):
            if len(args)<=setters[name]:continue
            facts=_duration_facts(args[setters[name]],item,config,constants,functions)
            used.add(item["path"]);keys.update(facts["config_paths"])
            witnesses.append({"source_file":item["path"],"consumer_symbol":item["name"],
                "setter_symbol":name,"config_paths":sorted(facts["config_paths"]),
                "fixed_seconds":sorted(facts["fixed_seconds"]),"unknown":facts["unknown"]})
    valid=[key for key in keys if type(config.get("defaults",{}).get(key)) in (int,float)
           and config["defaults"][key]>0 and config.get("paths",{}).get(key,{}).get("env_key")]
    if len(valid)!=1:
        return {"verified":False,"reason":"native_session_cache_ttl_role_unverified","witnesses":witnesses}
    key=valid[0];controlled=[row for row in witnesses if key in row["config_paths"]]
    fixed=[row for row in witnesses if not row["config_paths"] and row["fixed_seconds"]]
    return {"verified":True,"native_path":key,"env_key":config["paths"][key]["env_key"],
        "default_seconds":config["defaults"][key],"unit":"seconds","scope":"configuration-controlled session-account cache setters",
        "configuration_consumers":controlled,"fixed_consumers":fixed,
        "all_paths_configurable":not fixed and not any(row["unknown"] for row in witnesses),
        "source_files":sorted(used|set(config.get("source_files",[]))),
        "source_sha256":{path:_sha(texts[path]) for path in sorted(used|set(config.get("source_files",[])))}}


def _closures(item):
    result, tokens, i = {}, item["body"], 0
    while i+3<len(tokens):
        if tokens[i+1:i+4] == (":=","func","("):
            end = _end(tokens,i+3); cursor=end+1
            if cursor<len(tokens) and tokens[cursor]=="(":cursor=_end(tokens,cursor)+1
            if cursor<len(tokens) and tokens[cursor]=="{":
                close=_end(tokens,cursor)
                result[tokens[i]]={"name":tokens[i],"body":tokens[cursor+1:close],
                    "header":tokens[i+2:cursor],"receiver_name":item["receiver_name"]}
                i=close
        i+=1
    return result


def _simple_bool(item, values, functions, constants, evaluator):
    if evaluator is None:return None
    try:return evaluator(item["body"],values,functions,constants,{})
    except (ValueError,KeyError,TypeError,IndexError,RecursionError):return None


def _condition_at(tokens, offset, receiver):
    conditions, i = [], 0
    while i<offset:
        if tokens[i]=="if":
            cursor=i+1
            while cursor<len(tokens) and tokens[cursor]!="{":
                if tokens[cursor] in ("(","["):cursor=_end(tokens,cursor)
                cursor+=1
            if cursor<len(tokens):
                end=_end(tokens,cursor)
                condition=compact(tokens[i+1:cursor])
                if cursor<offset<end and ";" not in condition and not any(token.startswith('"') for token in condition):
                    conditions.append(condition)
        i+=1
    return conditions


def _predicate(condition, receiver, platform, typ, functions, constants, evaluator):
    text=" ".join(condition)
    names=re.findall(re.escape(receiver)+r" \. (\w+) \( \)",text)
    values={receiver:"source-account",receiver+".Platform":platform,receiver+".Type":typ,
            receiver+".Extra":"source-extra"}
    if len(names)==1 and text==receiver+" . "+names[0]+" ( )" and len(functions.get(names[0],[]))==1:
        item=functions[names[0]][0]
        translated={key.replace(receiver,item["receiver_name"],1):value for key,value in values.items()}
        return _simple_bool(item,translated,functions,constants,evaluator)
    if evaluator is not None:
        try:return evaluator(("return",)+tuple(condition),values,functions,constants,{})
        except (ValueError,KeyError,TypeError,IndexError,RecursionError):return None
    return None


def _config_ref(tokens, config):
    text="".join(compact(tokens))
    matches=[]
    for key,value in config.get("paths",{}).items():
        suffix="."+".".join(value["go_path"])
        if suffix and suffix in text:matches.append(key)
    return matches


def _websocket_consumer(item, text):
    """Require a protocol/library witness in the actual resolver caller."""
    tokens=" ".join(compact(item["header"]+item["body"]))
    try:imports=[value for value in go_declarations(text).values() if value["kind"]=="import"]
    except SourceShapeError:return False
    for declaration in imports:
        raw=declaration["source_tokens"]
        for i,value in enumerate(raw):
            if value.startswith('"') and value.endswith('/websocket"'):
                alias=raw[i-1] if i and re.fullmatch(r"[A-Za-z_]\w*",raw[i-1]) and raw[i-1]!="import" else "websocket"
                if alias+" . " in tokens:return True
    return '"websocket"' in tokens and '"Upgrade"' in tokens


def _mode_normalization(closures, reader_types, functions, constants):
    mapping={};trim=lower=False;source_symbols=[];selectors_verified=True
    def selector_flags(tokens,parameter,aliases):
        tokens=compact(tokens)
        if tokens==(parameter,):return False,False
        if (len(tokens)>=6 and tokens[0] in aliases and tokens[1]=="." and tokens[3]=="("
                and _end(tokens,3)==len(tokens)-1 and tokens[2] in ("TrimSpace","ToLower")):
            nested=selector_flags(tokens[4:-1],parameter,aliases)
            if nested is not None:return nested[0] or tokens[2]=="TrimSpace",nested[1] or tokens[2]=="ToLower"
        return None
    for name,kind in reader_types.items():
        if kind!="mode":continue
        for _,callee,args in _calls(closures[name]["body"]):
            if len(functions.get(callee,[]))!=1:continue
            function=functions[callee][0]
            if function["receiver_name"] or compact(function["header"])[-1:]!=("string",):continue
            body=function["body"]
            if "switch" not in body:continue
            source_symbols.append(callee)
            header=compact(function["header"]);at=header.index(function["name"])+1
            params=_split(header[at+1:_end(header,at)])
            start=body.index("switch");brace=start+1
            while brace<len(body) and body[brace]!="{":
                if body[brace] in ("(","["):brace=_end(body,brace)
                brace+=1
            flags=selector_flags(body[start+1:brace],params[0][0],function["string_aliases"]) if (
                len(params)==1 and len(params[0])==2 and params[0][1]=="string") else None
            selectors_verified &= flags is not None
            if flags is not None:trim|=flags[0];lower|=flags[1]
            for i,token in enumerate(body):
                if token!="case":continue
                cursor=i+1
                while cursor<len(body) and body[cursor]!=":":cursor+=1
                cases=_split(body[i+1:cursor])
                ret=cursor+1
                while ret<len(body) and body[ret] not in ("return","case","default"):ret+=1
                if ret>=len(body) or body[ret]!="return":continue
                end=ret+1
                while end<len(body) and body[end] not in ("\n",";","}"):end+=1
                value=_literal(body[ret+1:end],constants)
                if not isinstance(value,str) or not value:continue
                for expression in cases:
                    key=_literal(expression,constants)
                    if isinstance(key,str):mapping[key]=value
    return {"mapping":mapping,"trim_space":trim,"lowercase":lower,"source_symbols":source_symbols,
            "verified":bool(mapping) and len(set(source_symbols))==1 and selectors_verified}


def _finite_string_body(tokens, values, functions, constants, evaluator, depth=0, mode_pair=False):
    """Interpret bounded default helpers with assignments and short if clauses.

    Expressions still use the caller's finite source interpreter. No Go code
    is executed, and loops, unknown calls, mutation and ambiguous syntax fail
    closed rather than supplying guessed fallback values.
    """
    if evaluator is None or depth>12:raise ValueError("unverified string default helper")
    def expression(tokens):
        return evaluator(("return",)+tuple(tokens),dict(values),functions,constants,{})
    def assign(tokens):
        tokens=compact(tokens)
        if len(tokens)<3 or tokens[1] not in (":=","=") or not re.fullmatch(r"[A-Za-z_]\w*",tokens[0]):
            raise ValueError("unverified string helper assignment")
        value=expression(tokens[2:])
        if not isinstance(value,str):raise ValueError("non-string default helper assignment")
        values[tokens[0]]=value
    index=0
    while index<len(tokens):
        if tokens[index] in ("\n",";"):index+=1;continue
        if tokens[index]=="if":
            brace=index+1
            while brace<len(tokens) and tokens[brace]!="{":
                if tokens[brace] in ("(","["):brace=_end(tokens,brace)
                brace+=1
            if brace==len(tokens):raise ValueError("unverified default helper condition")
            conditions=_split(tokens[index+1:brace],";")
            if len(conditions)==2:assign(conditions[0])
            elif len(conditions)!=1:raise ValueError("unverified default helper initializer")
            outcome=expression(conditions[-1])
            if type(outcome) is not bool:raise ValueError("non-boolean default helper condition")
            stop=_end(tokens,brace)
            if outcome:
                found,value=_finite_string_body(tokens[brace+1:stop],dict(values),functions,constants,evaluator,depth+1,mode_pair)
                if found:return found,value
            index=stop+1
            while index<len(tokens) and tokens[index] in ("\n",";"):index+=1
            if index<len(tokens) and tokens[index]=="else":
                if index+1>=len(tokens) or tokens[index+1]!="{":raise ValueError("unverified default helper else")
                end=_end(tokens,index+1)
                if not outcome:
                    found,value=_finite_string_body(tokens[index+2:end],dict(values),functions,constants,evaluator,depth+1,mode_pair)
                    if found:return found,value
                index=end+1
            continue
        end=next((i for i in range(index+1,len(tokens)) if tokens[i] in ("\n",";")),len(tokens))
        if tokens[index]=="return":
            parts=_split(tokens[index+1:end])
            if mode_pair:
                if len(parts)!=2 or expression(parts[1]) is not True:raise ValueError("boolean mode helper rejects typed value")
                value=expression(parts[0])
            else:value=expression(tokens[index+1:end])
            if not isinstance(value,str):raise ValueError("non-string default helper return")
            return True,value
        if tokens[index]=="switch":
            value=evaluator(tokens[index:],dict(values),functions,constants,{})
            if not isinstance(value,str):raise ValueError("non-string default helper switch")
            return True,value
        assign(tokens[index:end]);index=end+1
    return False,None


def _source_library_functions(functions):
    """Canonicalize only imported standard-library aliases for evaluation."""
    result={}
    for name,items in functions.items():
        result[name]=[]
        for item in items:
            body=tuple("strings" if token in item["string_aliases"] and i+1<len(item["body"])
                       and item["body"][i+1]=="." else token for i,token in enumerate(item["body"]))
            result[name].append(dict(item,body=body))
    return result


def _boolean_mode_values(closure, functions, constants, evaluator):
    body=closure["body"];assertions=[]
    for offset,token in enumerate(body):
        if token!=":=":continue
        end=next((i for i in range(offset+1,len(body)) if body[i] in ("\n",";")),len(body))
        expression=compact(body[offset+1:end])
        if (len(expression)==5 and expression[1:]==(".","(","bool",")")
                and offset>=3 and body[offset-2]==","):
            assertions.append((body[offset-3],body[offset-1],body[end+1:]))
    if len(assertions)!=1:return None,None
    variable,present,tail=assertions[0]
    try:
        values=[]
        for enabled in (True,False):
            found,value=_finite_string_body(tail,{variable:enabled,present:True},functions,constants,evaluator,mode_pair=True)
            if not found or not value:return None,None
            values.append(value)
        return tuple(values) if values[0]!=values[1] else (None,None)
    except (ValueError,KeyError,TypeError,IndexError,RecursionError):return None,None


def _default_mode_normalization(item, normalization, functions, constants, default_mode, evaluator):
    header=compact(item["header"])
    opening=header.index(item["name"])+1
    parameters=_split(header[opening+1:_end(header,opening)])
    inputs={parts[0] for parts in parameters if len(parts)==2 and parts[1]=="string"}
    candidates=[]
    for line in _lines(item["body"]):
        if len(line)<6 or line[1]!=":=":continue
        expression=compact(line[2:])
        if (len(expression)==4 and expression[1]=="(" and expression[-1]==")"
                and expression[2] in inputs and len(functions.get(expression[0],[]))==1):
            helper=functions[expression[0]][0]
            if not helper["receiver_name"] and compact(helper["header"])[-1:]==("string",):
                candidates.append(helper)
    if len(candidates)!=1 or not normalization["verified"]:
        return {"verified":False}
    helper=candidates[0];header=compact(helper["header"]);opening=header.index(helper["name"])+1
    parameters=_split(header[opening+1:_end(header,opening)])
    if len(parameters)!=1 or len(parameters[0])!=2 or parameters[0][1]!="string":return {"verified":False}
    parameter=parameters[0][0]
    def evaluate(value):
        found,result=_finite_string_body(helper["body"],{parameter:value},functions,constants,evaluator)
        if not found or not result:raise ValueError("default helper lacks a nonempty result")
        return result
    try:
        mapping={key:evaluate(key) for key in normalization["mapping"]}
        fallback=evaluate("")
        resolved=evaluate(default_mode)
    except (ValueError,KeyError,TypeError,IndexError,RecursionError):
        return {"verified":False}
    return {"verified":True,"mapping":mapping,"fallback":fallback,"resolved":resolved,
            "source_symbols":[helper["name"]],"source_files":[helper["path"]]}


def derive_websocket_roles(texts, derived, evaluator=None):
    records, structs, constants, functions = _index(texts)
    config=derive_config_options(texts)
    candidates=[]
    for item in records:
        if not item["receiver_name"] or compact(item["header"])[-1:]!=("string",):continue
        closures=_closures(item); reader_types={}
        for name,closure in closures.items():
            body=" ".join(compact(closure["body"]))
            if re.search(r"\. \( string \)",body):reader_types[name]="mode"
            elif re.search(r"\. \( bool \)",body):reader_types[name]="boolean"
        if set(reader_types.values())!={"mode","boolean"}:continue
        entries=[]
        for offset,name,args in _calls(item["body"],set(reader_types)):
            if len(args)!=1:continue
            field=_literal(args[0],constants)
            if isinstance(field,str):entries.append({"field":field,"kind":reader_types[name],
                "conditions":_condition_at(item["body"],offset,item["receiver_name"])})
        if entries:candidates.append((item,closures,reader_types,entries))
    if len(candidates)!=1:
        return {"verified":False,"reason":"native_account_mode_resolver_unverified","by_type":{},"platforms":[]}
    item,closures,reader_types,entries=candidates[0]
    normalization=_mode_normalization(closures,reader_types,functions,constants)
    evaluated_functions=_source_library_functions(functions)
    bool_closure=closures[next(name for name,kind in reader_types.items() if kind=="boolean")]
    true_mode,false_mode=_boolean_mode_values(bool_closure,evaluated_functions,constants,evaluator)
    if not isinstance(true_mode,str) or not isinstance(false_mode,str) or true_mode==false_mode:
        return {"verified":False,"reason":"native_account_boolean_mode_values_unverified","by_type":{},"platforms":[]}
    platforms=set()
    for binding in derived.get("group_write_schema",{}).get("custom_bindings",{}).values():
        platforms.update(value for value in binding.get("allowed_values",[]) if isinstance(value,str))
    types=set()
    for function in records:
        receiver=function["receiver_name"]
        if receiver:
            text=" ".join(compact(function["body"]))
            for name in re.findall(re.escape(receiver)+r" \. Type == (\w+)",text):
                if isinstance(constants.get(name),str):types.add(constants[name])
    by_type={};eligible=[];used={item["path"]};config_keys=[];protocol_consumers=[]
    used.update(functions[name][0]["path"] for name in normalization["source_symbols"])
    for caller in records:
        for _,name,args in _calls(caller["body"],{item["name"]}):
            if len(args)==1:
                refs=_config_ref(args[0],config)
                if refs:
                    config_keys.extend(refs);used.add(caller["path"])
                    if _websocket_consumer(caller,texts[caller["path"]]):protocol_consumers.append(caller["name"])
    mode_default_keys=list(dict.fromkeys(config_keys))
    raw_default=config.get("defaults",{}).get(mode_default_keys[0]) if len(mode_default_keys)==1 else None
    default_normalization=_default_mode_normalization(item,normalization,evaluated_functions,constants,raw_default,evaluator)
    used.update(default_normalization.get("source_files",[]))
    used.update(config["default_source_files"][key] for key in mode_default_keys if key in config.get("default_source_files",{}))
    for platform in sorted(platforms):
        for typ in sorted(types):
            selected=[]
            for entry in entries:
                conditions=entry["conditions"]
                outcomes=[_predicate(condition,item["receiver_name"],platform,typ,functions,constants,evaluator)
                          for condition in conditions]
                if any(value is None for value in outcomes):continue
                if all(outcomes):selected.append(entry)
            modes=[entry["field"] for entry in selected if entry["kind"]=="mode"]
            booleans=[entry["field"] for entry in selected if entry["kind"]=="boolean"]
            if len(modes)!=1 or not booleans:continue
            # The source platform gate is determined by each typed predicate.
            if not any(entry["conditions"] for entry in selected if entry["kind"]=="mode"):continue
            value={"field":modes[0],"mode_field":modes[0],"bool_field":booleans[0],
                "fallback_fields":booleans[1:],"boolean_fields":booleans,
                "true_mode":true_mode,"false_mode":false_mode,
                "mode_normalization":normalization["mapping"],
                "normalization_trim_space":normalization["trim_space"],
                "normalization_lowercase":normalization["lowercase"],
                "default_mode_normalization":default_normalization.get("mapping",{}),
                "default_mode_fallback":default_normalization.get("fallback"),
                "resolved_default_mode":default_normalization.get("resolved"),
                "default_mode":raw_default,
                "default_config_path":mode_default_keys[0] if len(mode_default_keys)==1 else None}
            by_type.setdefault(typ,{})[platform]=value;eligible.append(platform)
    if not by_type:
        return {"verified":False,"reason":"native_account_mode_type_conditions_unverified","by_type":{},"platforms":[]}
    # A discovered resolver must also have actual configuration-dependent
    # consumers, not merely exist as an unused account helper.
    verified=(len(mode_default_keys)==1 and isinstance(config.get("defaults",{}).get(mode_default_keys[0]),str)
              and bool(protocol_consumers) and normalization["verified"] and default_normalization["verified"])
    flattened={typ:next(iter(values.values())) for typ,values in by_type.items() if len(values)==1}
    return {"verified":verified,"reason":None if verified else "native_account_mode_default_consumer_unverified",
        "platforms":sorted(set(eligible)),"by_type":flattened,"by_platform_type":by_type,
        "source_files":sorted(used),"source_sha256":{path:_sha(texts[path]) for path in sorted(used)},
        "resolver_symbol":item["name"],"protocol_consumer_symbols":sorted(set(protocol_consumers)),
        "scope":"source-derived mode/boolean/type precedence and actual configuration-dependent WebSocket callers"}


def _semantic_words(value):
    value=re.sub(r"([a-z])([A-Z])",r"\1_\2",value)
    return set(re.findall(r"[a-z]+",value.lower()))


def _scalar_refs(tokens, config):
    """Match Go member tokens, never text inside a string or comment."""
    tokens=compact(tokens);terminals={};result={}
    for key,value in config.get("paths",{}).items():
        suffix=[]
        for field in value["go_path"]:suffix.extend((".",field))
        suffix=tuple(suffix)
        if suffix:terminals.setdefault(suffix[-1],[]).append((key,suffix))
    for end,token in enumerate(tokens):
        for key,suffix in terminals.get(token,()):
            start=end-len(suffix)+1
            if start>=0 and tokens[start:end+1]==suffix:result.setdefault(key,[]).append(start)
    return result


def _bound_function(item, at, name, records):
    candidates=records.get(name,[]) if isinstance(records,dict) else [row for row in records if row["name"]==name]
    namespace=item["namespace"]
    if at>=2 and item["body"][at-1]==".":
        imported=item["imports"].get(item["body"][at-2])
        if imported:
            pieces=imported.split("/");scores=[]
            for ns in {row["namespace"] for row in candidates}:
                own=ns.split("/");score=0
                for left,right in zip(reversed(pieces),reversed(own)):
                    if left!=right:break
                    score+=1
                if score>=2:scores.append((score,ns))
            scores.sort(reverse=True)
            if not scores or len(scores)>1 and scores[0][0]==scores[1][0]:return None
            namespace=scores[0][1]
    selected=[row for row in candidates if row["namespace"]==namespace]
    return selected[0] if len(selected)==1 else None


def _http_limit_call(item, at, name):
    return (name in ("MaxBytesReader","MaxBytesHandler") and at>=2
            and item["body"][at-1]=="." and item["imports"].get(item["body"][at-2])=="net/http")


def _body_limit_witnesses(records, config):
    functions={}
    for item in records:functions.setdefault(item["name"],[]).append(item)
    wrappers=set()
    for item in records:
        parameters={name for name,typ in _parameters(item) if typ in ("int","int64")}
        for at,name,args in _calls(item["body"]):
            if _http_limit_call(item,at,name) and args and len(args[-1])==1 and args[-1][0] in parameters:
                wrappers.add((item["namespace"],item["name"]))
    witnesses={}
    for item in records:
        relevant=False
        for at,name,_ in _calls(item["body"]):
            if _http_limit_call(item,at,name):relevant=True;break
            bound=_bound_function(item,at,name,functions)
            if bound and (bound["namespace"],bound["name"]) in wrappers:relevant=True;break
        if relevant:
            for key in _scalar_refs(item["body"],config):
                witnesses.setdefault(key,[]).append({"source_file":item["path"],"consumer_symbol":item["name"]})
    return witnesses,wrappers


def _comparison_bounds(records, config, key, constants):
    comparisons=[];width=2*len(config["paths"][key]["go_path"])
    for item in records:
        tokens=compact(item["body"])
        for at in _scalar_refs(tokens,config).get(key,[]):
            end=at+width
            if end+1>=len(tokens) or tokens[end] not in ("<",">","<=",">=","!=","=="):continue
            value=_literal(tokens[end+1:end+2],constants)
            if type(value) is int:comparisons.append((tokens[end],value))
    minimum=max((value for op,value in comparisons if op=="<" and value>0),default=None)
    maximum=min((value for op,value in comparisons if op==">" and value>0),default=None)
    return minimum,maximum,("!=",0) in comparisons


_SWITCH_LIMIT_WORDS={"max","account","switches"}
_ATTEMPT_CAP_WORDS={"max","retry","credentials"}


def derive_attempt_limit_native_role(texts, config):
    """Account-switch limits one client request may spend after upstream failures.

    A configuration field qualifies only when a function reads it behind a
    positive guard (``field > 0``): the configured value then replaces the
    built-in default, and a non-positive value keeps that default.
    """
    records,_,_,_=_index(texts);fields=[]
    for key,value in config.get("paths",{}).items():
        if value.get("go_type") not in ("int","int64") or not _SWITCH_LIMIT_WORDS<=_semantic_words(key):continue
        field_config={"paths":{key:value}};width=2*len(value["go_path"]);witnesses=[]
        for item in records:
            tokens=compact(item["body"])
            if any(tokens[at+width:at+width+2]==(">","0") for at in _scalar_refs(tokens,field_config).get(key,[])):
                witnesses.append({"source_file":item["path"],"consumer_symbol":item["name"]})
        if witnesses:
            fields.append(dict(value,path=key,verified=True,minimum=1,consumer_evidence=witnesses,
                scope="account switches one client request may make after an upstream failure"))
    sources={row["source_file"] for row in fields}|{w["source_file"] for row in fields for w in row["consumer_evidence"]}
    return {"verified":bool(fields) and config.get("verified") is True,"fields":sorted(fields,key=lambda row:row["path"]),
            "scope":"configured account-switch limits; same-account retries and retry rounds remain separate",
            "source_files":sorted(sources),"source_sha256":{path:_sha(texts[path]) for path in sorted(sources) if path in texts}}


def _attempt_cap_witnesses(records):
    """Functions that stop a round once ``len(tried) >= cap`` for a positive cap."""
    found=[]
    for item in records:
        tokens=compact(item["body"])
        for at in range(len(tokens)-9):
            name=tokens[at]
            if (tokens[at+1:at+6]==(">","0","&&","len","(") and tokens[at+7:at+9]==(")",">=") and tokens[at+9]==name
                    and _ATTEMPT_CAP_WORDS<=_semantic_words(name)):
                found.append({"source_file":item["path"],"consumer_symbol":item["name"]});break
    return found


def derive_scalar_native_roles(texts, config):
    records,_,constants,_=_index(texts)
    scalar_paths={key:value for key,value in config.get("paths",{}).items() if value["go_type"] in ("int","int64")
                  and _semantic_words(key) & {"body","keepalive"}}
    scalar_config={"paths":scalar_paths}
    body_witnesses,_=_body_limit_witnesses(records,scalar_config)
    body_fields=[];stream_fields=[];nonstream_fields=[]
    for key,value in scalar_paths.items():
        field_config={"paths":{key:value}}
        words=_semantic_words(key)
        if {"body"}<=words and words & {"max","limit","cap"} and words & {"size","bytes"} and not words & {"response","upstream","memory","log"}:
            witnesses=body_witnesses.get(key,[])
            if witnesses:
                body_fields.append(dict(value,path=key,verified=True,minimum=1,
                    consumer_evidence=witnesses,scope="configured raw/text request-body limit layers"))
        stream={"stream","keepalive","interval"}<=words and "nonstream" not in words
        image_nonstream={"image","nonstream","keepalive","interval"}<=words
        if stream or image_nonstream:
            witnesses=[]
            for item in records:
                if key not in _scalar_refs(item["body"],field_config):continue
                if any(name=="Duration" and at>=2 and item["body"][at-1]=="." and item["body"][at-2] in item["time_aliases"] for at,name,_ in _calls(item["body"])):
                    witnesses.append({"source_file":item["path"],"consumer_symbol":item["name"]})
            minimum,maximum,zero=_comparison_bounds(records,field_config,key,constants)
            if witnesses and minimum is not None and maximum is not None and zero:
                fields=nonstream_fields if image_nonstream else stream_fields
                fields.append(dict(value,path=key,verified=True,minimum=minimum,maximum=maximum,
                    zero_allowed=True,consumer_evidence=witnesses,scope="configured image JSON nonstream keepalive interval consumers"
                    if image_nonstream else "configured SSE keepalive interval consumers"))
    decoded_limits=[value for name,value in constants.items() if type(value) is int and value>0
                    and {"decompressed","body","size"}<=_semantic_words(name)]
    def role(fields,scope):
        sources={row["source_file"] for row in fields}|{w["source_file"] for row in fields for w in row["consumer_evidence"]}
        return {"verified":bool(fields) and config.get("verified") is True,"fields":sorted(fields,key=lambda row:row["path"]),
                "scope":scope,"source_files":sorted(sources),"source_sha256":{path:_sha(texts[path]) for path in sorted(sources)}}
    body=role(body_fields,"configured request-body limits; not complete decoding or wire equivalence")
    body["fixed_decoded_body_limits"]=sorted(set(decoded_limits))
    return {"credential_attempt_limit":derive_attempt_limit_native_role(texts,config),
            "request_body_limit":body,"stream_keepalive_interval":role(stream_fields,
            "configured SSE interval only; first-token timing, heartbeat bytes and WebSocket Ping consumers remain separate"),
            "nonstream_keepalive_interval":role(nonstream_fields,
            "configured image JSON interval only; other nonstream endpoints, start timing and heartbeat bytes remain separate")}


def derive_scalar_cpa_roles(texts, derived):
    records,_,constants,functions=_index(texts);paths=_cpa_schema_paths(derived)
    aliases=derived.get("canonical_field_aliases",{});found={}
    for key,value in paths.items():
        if value["go_type"] not in ("int","int64"):continue
        words=_semantic_words(key);kind=None;getters=[]
        if "body" in words and words & {"max","limit","cap"} and words & {"bytes","size"}:kind="request_body_limit"
        elif "keepalive" in words and words & {"stream","streaming"} and "seconds" in words and "nonstream" not in words:kind="stream_keepalive_interval"
        elif {"nonstream","keepalive","interval"}<=words:kind="nonstream_keepalive_interval"
        elif _ATTEMPT_CAP_WORDS<=words:kind="credential_attempt_limit"
        if kind is None:continue
        config={"paths":{key:value}}
        if kind=="credential_attempt_limit":
            # The field must be read somewhere, and the cap it names must be
            # enforced on the set of credentials a round has already tried.
            readers=[{"source_file":item["path"],"consumer_symbol":item["name"]} for item in records
                     if key in _scalar_refs(item["body"],config)]
            caps=_attempt_cap_witnesses(records)
            if readers and caps:
                sources={row["source_file"] for row in readers+caps}
                found.setdefault(kind,[]).append({"verified":True,"field_path":key,
                    "aliases":list(dict.fromkeys([key,aliases.get(key,key)])),"canonical_paths":[aliases.get(key,key)],
                    "default_value":0,"omitted_value_behavior":"use_default","nonpositive_value_behavior":"unlimited",
                    "scope":"distinct credentials one retry round may try","consumer_evidence":readers,"cap_evidence":caps,
                    "source_files":sorted(sources),"source_sha256":{path:_sha(texts[path]) for path in sorted(sources)}})
            continue
        for item in records:
            if key not in _scalar_refs(item["body"],config):continue
            returns=_returns(item);rows=_assignment_rows(item["body"]);zero=("0",) in returns
            if kind=="request_body_limit":
                direct=any(key in _scalar_refs(expression,config) for expression in returns)
                tokens=compact(item["body"]);width=2*len(value["go_path"])
                disabled=any(tokens[at+width:at+width+2]==("<=","0") for at in _scalar_refs(tokens,config).get(key,[]))
                if direct and zero and disabled:getters.append(item)
            else:
                for row in rows:
                    if len(row["lhs"])!=1 or key not in _scalar_refs(row["rhs"],config):continue
                    variable=row["lhs"][0]
                    initial=[candidate for candidate in rows if candidate["offset"]<row["offset"] and candidate["lhs"]==(variable,)]
                    default=_literal(initial[-1]["rhs"],constants) if initial else None
                    body=compact(item["body"])
                    disabled=any(body[i:i+3]==(variable,"<=","0") for i in range(len(body)-2))
                    duration=any(name=="Duration" and args==[(variable,)] and at>=2 and item["body"][at-2] in item["time_aliases"] for at,name,args in _calls(item["body"]))
                    if default==0 and type(default) is int and zero and disabled and duration:getters.append(item)
        consumers=[]
        for getter in getters:
            for caller in records:
                for at,name,_ in _calls(caller["body"],{getter["name"]}):
                    bound=_bound_function(caller,at,name,functions)
                    if bound is getter:consumers.append({"source_file":caller["path"],"consumer_symbol":caller["name"]})
        if getters and consumers:
            sources={row["path"] for row in getters}|{row["source_file"] for row in consumers}
            candidate={"verified":True,"field_path":key,"aliases":list(dict.fromkeys([key,aliases.get(key,key)])),
                "canonical_paths":[aliases.get(key,key)],"default_value":0,"omitted_value_behavior":"use_default",
                "nonpositive_value_behavior":"unlimited" if kind=="request_body_limit" else "disabled",
                "scope":"source numeric getter and observed callers","consumer_evidence":consumers,
                "source_files":sorted(sources),"source_sha256":{path:_sha(texts[path]) for path in sorted(sources)}}
            found.setdefault(kind,[]).append(candidate)
    return {kind:(values[0] if len(values)==1 else {"verified":False,"reason":"source_scalar_runtime_role_ambiguous"}) for kind,values in found.items()}


def derive_native_option_roles(texts, derived, evaluator=None):
    config=derive_config_options(texts)
    config["roles"]={"session_affinity_ttl":derive_session_ttl_role(texts,config)}
    config["roles"].update(derive_scalar_native_roles(texts,config))
    return {"account_boolean_features":{"websockets":derive_websocket_roles(texts,derived,evaluator)},
            "native_config_options":config,
            "native_account_option_gates":derive_account_option_gates(texts,derived,evaluator)}


def _cpa_schema_paths(derived):
    structs=derived.get("structs",{});known=derived.get("config_field_paths",{})
    def flatten(name, keys=(), fields=(), seen=()):
        if name in seen or name not in structs:return {}
        result={}
        for key,value in structs[name].items():
            field=value.get("source_field");typ=str(value.get("type","")).lstrip("*")
            if not field or typ.startswith(("[]","map[")):continue
            nested=flatten(typ,keys+(key,),fields+(field,),seen+(name,))
            if nested:result.update(nested)
            else:result[".".join(keys+(key,))]={"go_path":list(fields+(field,)),"go_type":typ,"parent_type":name}
        return result
    choices=[(len(set(paths)&set(known)),name,paths) for name in structs if (paths:=flatten(name))]
    choices.sort(key=lambda value:value[0],reverse=True)
    if not choices or choices[0][0]==0 or len(choices)>1 and choices[0][0]==choices[1][0]:return {}
    return {key:value for key,value in choices[0][2].items() if key in known}


def _assignment_rows(tokens):
    rows=[]
    for offset,token in enumerate(tokens):
        if token not in ("=",":="):continue
        start=offset-1
        while start>=0 and tokens[start] not in ("\n",";","{","}"):start-=1
        lhs=compact(tokens[start+1:offset])
        if lhs[:1]==("if",):lhs=lhs[1:]
        end=offset+1
        while end<len(tokens) and tokens[end] not in ("\n",";","}"):
            if tokens[end] in ("(","[","{"):end=_end(tokens,end)
            end+=1
        rows.append({"offset":offset,"lhs":lhs,"rhs":compact(tokens[offset+1:end])})
    return rows


def _expression_alias(expression, rows, before):
    expression=compact(expression)
    for _ in range(6):
        if len(expression)!=1:return expression
        matches=[row for row in rows if row["offset"]<before and row["lhs"]==expression]
        if not matches:return expression
        chosen=matches[-1];expression=chosen["rhs"];before=chosen["offset"]
    return ()


def _composite_fields(expression):
    tokens=compact(expression)
    if tokens[:1]==("&",):tokens=tokens[1:]
    if "{" not in tokens:return None,{}
    brace=tokens.index("{")
    if brace<1 or _end(tokens,brace)!=len(tokens)-1:return None,{}
    fields={}
    for part in _split(tokens[brace+1:-1]):
        if len(part)>=3 and part[1]==":":fields[part[0]]=part[2:]
    return tokens[brace-1],fields


def _if_conditions(tokens, offset):
    result=[]
    for start,token in enumerate(tokens):
        if token!="if":continue
        brace=start+1
        while brace<len(tokens) and tokens[brace]!="{":
            if tokens[brace] in ("(","["):brace=_end(tokens,brace)
            brace+=1
        if brace<len(tokens) and brace<offset<_end(tokens,brace):
            result.append(_split(tokens[start+1:brace],";")[-1])
    return result


def _duration_struct_fields(structs):
    result={}
    for name,items in structs.items():
        if len(items)!=1:continue
        item=items[0]
        result[name]={line[0] for line in _lines(item["body"]) if len(line)>=4 and
            line[1] in item["time_aliases"] and line[2:4]==(".","Duration")}
    return result


def _cpa_expiry_bindings(records, structs, functions):
    """Follow typed Duration arguments/fields into actual time.Time.Add calls."""
    fields=_duration_struct_fields(structs);bindings={};carriers={};used=set();gates={};binding_files={};carrier_files={}
    for item in records:
        params=_parameters(item);rows=_assignment_rows(item["body"])
        times={name for name,typ in params if any(typ==alias+".Time" for alias in item["time_aliases"])}
        times.update(row["lhs"][0] for row in rows if len(row["lhs"])==1 and any(
            row["rhs"]==(alias,".","Now","(",")") for alias in item["time_aliases"]))
        for offset,method,args in _calls(item["body"],{"Add"}):
            if len(args)!=1 or offset<2 or item["body"][offset-1]!=".":continue
            receiver=item["body"][offset-2]
            valid=receiver in times or any(compact(item["body"][max(0,offset-6):offset])==(
                alias,".","Now","(",")",".") for alias in item["time_aliases"])
            if not valid:continue
            expression=compact(args[0]);used.add(item["path"])
            if len(expression)==3 and expression[0]==item["receiver_name"] and expression[1]=="." and expression[2] in fields.get(item["receiver"],set()):
                carriers.setdefault(item["receiver"],set()).add(expression[2])
                carrier_files.setdefault((item["receiver"],expression[2]),set()).add(item["path"])
            for index,(name,typ) in enumerate(params):
                if expression==(name,) and any(typ==alias+".Duration" for alias in item["time_aliases"]):
                    if len(functions.get(item["name"],[]))==1:
                        bindings[item["name"]]=(index,None);binding_files[item["name"]]={item["path"]}
    for item in records:
        if len(functions.get(item["name"],[]))!=1:continue
        params=_parameters(item)
        for offset,token in enumerate(item["body"]):
            if token!="{" or offset<1 or item["body"][offset-1] not in carriers:continue
            carrier_type=item["body"][offset-1];stop=_end(item["body"],offset)
            _,values=_composite_fields((carrier_type,)+item["body"][offset:stop+1])
            for field in carriers[carrier_type]:
                for index,(name,param_type) in enumerate(params):
                    if values.get(field)==(name,) and any(param_type==alias+".Duration" for alias in item["time_aliases"]):
                        bindings[item["name"]]=(index,None);used.add(item["path"])
                        binding_files[item["name"]]={item["path"]}|carrier_files[(carrier_type,field)]
    def argument(args,binding):
        index,field=binding
        if index>=len(args):return ()
        expression=compact(args[index])
        if field is None:return expression
        _,values=_composite_fields(expression)
        return values.get(field,expression+(".",field))
    for _ in range(8):
        changed=False
        for item in records:
            if len(functions.get(item["name"],[]))!=1:continue
            params=_parameters(item)
            for call_offset,method,args in _calls(item["body"],set(bindings)):
                expression=argument(args,bindings[method])
                for index,(name,typ) in enumerate(params):
                    typ=typ.lstrip("*").rsplit(".",1)[-1]
                    binding=None
                    if expression==(name,) and any(_parameters(item)[index][1]==alias+".Duration" for alias in item["time_aliases"]):binding=(index,None)
                    elif len(expression)==3 and expression[:2]==(name,".") and expression[2] in fields.get(typ,set()):
                        binding=(index,expression[2])
                        for condition in _if_conditions(item["body"],call_offset):
                            if len(condition)==3 and condition[:2]==(name,"."):
                                gates.setdefault((typ,expression[2]),set()).add(condition[2])
                    if binding is not None and item["name"] not in bindings:
                        bindings[item["name"]]=binding;used.add(item["path"]);changed=True
                    if binding is not None:
                        before=binding_files.setdefault(item["name"],set())
                        size=len(before);before.update(binding_files[method]);before.add(item["path"])
                        changed|=len(before)!=size
        if not changed:break
    return bindings,argument,binding_files,gates


def derive_cpa_option_roles(texts, cpa_derived):
    """Compile only duration roles connected to real expiry consumers.

    Configuration paths, aliases, defaults and parser symbols are source data.
    Unsupported or conflicting parser/default shapes remain unverified.
    """
    import dynamic_source_contract as dynamic
    _,errors=dynamic._request_source_inventory(texts)
    records,structs,constants,functions=_index(texts)
    paths=_cpa_schema_paths(cpa_derived);config={"paths":paths}
    bindings,argument,expiry_files,expiry_gates=_cpa_expiry_bindings(records,structs,functions)
    consumers=[]
    for item in records:
        duration_calls=_calls(item["body"],{"ParseDuration"})
        if not duration_calls:continue
        rows=_assignment_rows(item["body"])
        for offset,name,args in duration_calls:
            if (len(args)!=1 or offset<2 or item["body"][offset-1]!="." or item["body"][offset-2] not in item["time_aliases"]):continue
            raw=_expression_alias(args[0],rows,offset);keys=[key for key in _config_ref(raw,config) if paths[key]["go_type"]=="string"]
            if len(keys)!=1:continue
            assignments=[row for row in rows if row["offset"]<offset and row["rhs"][:3]==(item["body"][offset-2],".","ParseDuration")]
            if not assignments:continue
            lhs=assignments[-1]["lhs"]
            if len(lhs)!=3 or lhs[1]!=",":continue
            value,error=lhs[0],lhs[2];key=keys[0];returns=_returns(item)
            output=[row for row in rows if row["offset"]>offset and row["rhs"]==(value,) and len(row["lhs"])==3 and row["lhs"][1]=="."]
            target=output[0]["lhs"] if len(output)==1 else None
            default_values=[];minimum=0;enabled=None;enabled_go=None;state_type=None;parser_ok=False
            expected_positive={"".join((error,"==","nil")),"".join((value,">","0"))}
            if target:
                initial=[row for row in rows if row["offset"]<offset and row["lhs"]==(target[0],)]
                if initial:
                    state_type,state_fields=_composite_fields(initial[-1]["rhs"])
                    default_values.append(_duration_literal_seconds(state_fields.get(target[2],()),constants,item["time_aliases"]))
                    conditions=_if_conditions(item["body"],output[0]["offset"])
                    parser_ok=any({"".join(part) for part in _split(condition,"&&")}==expected_positive for condition in conditions)
                    gate_fields=expiry_gates.get((state_type,target[2]),set())
                    for row in rows:
                        if row["lhs"]==(value,):
                            floor=_duration_literal_seconds(row["rhs"],constants,item["time_aliases"])
                            if type(floor) in (int,float) and floor>0 and any(condition==(value,"<")+row["rhs"] for condition in _if_conditions(item["body"],row["offset"])):minimum=floor
                        if len(row["lhs"])==3 and row["lhs"][0]==target[0] and row["lhs"][2] in gate_fields:
                            boolean=[candidate for candidate in _config_ref(row["rhs"],config) if paths[candidate]["go_type"]=="bool"]
                            if len(boolean)==1:
                                enabled=boolean[0];enabled_go=row["lhs"][2]
                                if enabled_go in state_fields and _literal(state_fields[enabled_go],constants) is not False:parser_ok=False
            elif (value,) in returns:
                default_values=[_duration_literal_seconds(expression,constants,item["time_aliases"]) for expression in returns if expression!=(value,)]
                rejected={"".join((error,"!=","nil")),"".join((value,"<=","0"))}
                for start,token in enumerate(item["body"]):
                    if token!="if":continue
                    brace=start+1
                    while brace<len(item["body"]) and item["body"][brace]!="{":brace+=1
                    if brace<len(item["body"]) and {"".join(part) for part in _split(item["body"][start+1:brace],"||")}==rejected:
                        body=item["body"][brace+1:_end(item["body"],brace)]
                        parser_ok=compact(body)[:1]==("return",) and _duration_literal_seconds(compact(body)[1:],constants,item["time_aliases"]) in default_values
            valid_defaults={number for number in default_values if type(number) in (int,float) and number>0}
            defaults_ok=len(valid_defaults)==1 and len(valid_defaults)==len(set(default_values))
            witnesses=[]
            for caller in records:
                sink_calls=_calls(caller["body"],set(bindings))
                if not sink_calls:continue
                caller_rows=_assignment_rows(caller["body"])
                for call_offset,sink,args_ in sink_calls:
                    expression=argument(args_,bindings[sink]);base=expression
                    if target and len(expression)==3 and expression[2]==target[2]:base=(expression[0],)
                    elif target:continue
                    resolved=_expression_alias(base,caller_rows,call_offset)
                    if any(callee==item["name"] for _,callee,_ in _calls(resolved)):
                        witnesses.append({"consumer_symbol":caller["name"],"source_file":caller["path"],"expiry_sink_symbol":sink,
                            "expiry_source_files":sorted(expiry_files[sink])})
            consumers.append({"field_path":key,"resolver_symbol":item["name"],"source_file":item["path"],
                "default_seconds":next(iter(valid_defaults),None),"minimum_seconds":minimum,"enabled_field_path":enabled,
                "enabled_go_field":enabled_go,"state_type":state_type,"parser_verified":parser_ok and defaults_ok,
                "expiry_consumers":witnesses,"verified":parser_ok and defaults_ok and bool(witnesses),
                "trim_space":any(alias in item["string_aliases"] and method=="TrimSpace" for call,method,_ in _calls(raw) for alias in raw[:1])})
    # The session role is the duration reaching an expiring selector/cache
    # behind a source configuration boolean. Other duration consumers (HTTP
    # pool timeouts, video caches, etc.) are never guessed to be this role.
    primary_keys={row["field_path"] for row in consumers if row["verified"] and row["enabled_field_path"]}
    selected=[row for row in consumers if row["field_path"] in primary_keys]
    role={"verified":False,"reason":"cpa_session_duration_role_unverified","consumer_evidence":selected,
          "other_duration_consumers":[row for row in consumers if row not in selected],"source_errors":errors}
    consumers=selected
    keys={row["field_path"] for row in consumers};defaults={row["default_seconds"] for row in consumers}
    if (not errors and len(keys)==1 and len(defaults)==1 and None not in defaults and consumers and all(row["verified"] for row in consumers)):
        key=next(iter(keys));enableds={row["enabled_field_path"] for row in consumers if row["enabled_field_path"]}
        enabled=next(iter(enableds)) if len(enableds)==1 else None
        aliases=cpa_derived.get("canonical_field_aliases",{})
        sources={row["source_file"] for row in consumers}|{w["source_file"] for row in consumers for w in row["expiry_consumers"]}
        sources.update(path for row in consumers for w in row["expiry_consumers"] for path in w["expiry_source_files"])
        for key_ in (key,enabled):
            if key_:
                sources.update(item["path"] for item in structs.get(paths[key_]["parent_type"],[]))
        role.update(verified=True,reason=None,field_path=key,canonical_paths=list(dict.fromkeys([aliases.get(key,key)])),
            aliases=list(dict.fromkeys([key,aliases.get(key,key)])),default_seconds=next(iter(defaults)),unit="seconds",
            invalid_value_behavior="use_default",nonpositive_value_behavior="use_default",empty_value_behavior="use_default",
            omitted_value_behavior="use_default",parser="go.time.ParseDuration",minimum_seconds=max(row["minimum_seconds"] for row in consumers),
            trim_space=all(row["trim_space"] for row in consumers),enabled_field_path=enabled,
            enabled_canonical_paths=[aliases.get(enabled,enabled)] if enabled else [],
            enabled_aliases=list(dict.fromkeys([enabled,aliases.get(enabled,enabled)])) if enabled else [],
            default_enabled=False if enabled else None,
            secondary_consumers_independent_of_enabled=any(not row["enabled_field_path"] for row in consumers),
            source_files=sorted(sources),source_sha256={path:_sha(texts[path]) for path in sorted(sources)})
    source_roles={"session_affinity_ttl":role}
    source_roles.update(derive_scalar_cpa_roles(texts,cpa_derived))
    return {"source_config_options":{"format":1,"verified":role["verified"],"roles":source_roles}}


def derive_account_option_gates(texts, derived, evaluator=None):
    """Finite platform/type admission for source-discovered Extra bool keys.

    This proves only type admission, not body-transform or TLS behavior. A
    caller may use a false admission as an intrinsic type boundary, but must
    bind the getter to the corresponding actual feature consumer separately.
    """
    records, structs, constants, functions=_index(texts)
    platforms=set();types=set()
    for binding in derived.get("group_write_schema",{}).get("custom_bindings",{}).values():
        platforms.update(value for value in binding.get("allowed_values",[]) if isinstance(value,str))
    for item in records:
        receiver=item["receiver_name"]
        if receiver:
            for name in re.findall(re.escape(receiver)+r" \. Type [!=]= (\w+)"," ".join(compact(item["body"]))):
                if isinstance(constants.get(name),str):types.add(constants[name])
    result={}
    for item in records:
        if not item["receiver_name"] or compact(item["header"])[-1:]!=("bool",):continue
        receiver=item["receiver_name"];body=" ".join(compact(item["body"]))
        fields=re.findall(re.escape(receiver)+r' \. Extra \[ (\w+|"[^"]+") \]',body)
        keys={_literal((field,),constants) for field in fields}
        keys={key for key in keys if isinstance(key,str)}
        if not keys or ". ( bool )" not in body:continue
        guards=[];tokens=item["body"];i=0
        while i<len(tokens):
            if tokens[i]=="if":
                cursor=i+1
                while cursor<len(tokens) and tokens[cursor]!="{":
                    if tokens[cursor] in ("(","["):cursor=_end(tokens,cursor)
                    cursor+=1
                if cursor<len(tokens):
                    end=_end(tokens,cursor)
                    if compact(tokens[cursor+1:end]) in (("return","false"),("return","false",";")):
                        condition=compact(tokens[i+1:cursor])
                        if ";" not in condition:guards.append(condition)
                    i=end
            i+=1
        outcomes={};complete=bool(guards)
        for platform in platforms:
            for typ in types:
                values=[_predicate(guard,receiver,platform,typ,functions,constants,evaluator) for guard in guards]
                if any(value is None for value in values):complete=False;value=None
                else:value=not any(values)
                outcomes.setdefault(platform,{})[typ]=value
        descriptor={"verified":complete,"getter_symbol":item["name"],"admission":outcomes,
            "source_files":[item["path"]],"source_sha256":{item["path"]:_sha(texts[item["path"]])},
            "scope":"finite account platform/type early-false gates; does not prove feature behavior"}
        for key in keys:
            if key in result:result[key]={"verified":False,"reason":"ambiguous_account_option_getters"}
            else:result[key]=descriptor
    return result
