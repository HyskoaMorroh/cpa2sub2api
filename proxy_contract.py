"""Source-bound explicit proxy preparation and guarded target creation.

No provider calls are made. Proxy endpoints, DTO fields, validation values and
creator behavior are extracted from the verified native Git source. Shared or
foreign proxy records are never modified or deleted.
"""
from __future__ import annotations

import copy
from collections import OrderedDict
import hashlib
import json
import re
import string
from pathlib import Path
from urllib.parse import unquote, urlsplit

import dynamic_source_contract as dynamic
import native_export
import native_option_roles as syntax
from source_compatibility import compact, _end, _lines


class ProxyContractError(ValueError):
    pass


_TRANSPORT_ROLES=("protocol","host","port","username","password")
_CREATE_ROLES=("name",)+_TRANSPORT_ROLES
_DEFAULT_PORTS={"http":80,"https":443,"socks5":1080,"socks5h":1080}
_PROXY_CONTRACT_CACHE=OrderedDict()


def _digest(value):
    return native_export.canonical_json_sha256(value)


def _schema(item):
    result={}
    for line in _lines(item["body"]):
        tags=next((token for token in line if token.startswith("`")),None)
        if not tags or len(line)<3:continue
        match=re.search(r'\bjson:"([^"]+)"',tags)
        if not match or match[1].split(",")[0]=="-":continue
        key=match[1].split(",")[0]
        binding=re.search(r'\bbinding:"([^"]*)"',tags)
        result[key]={"source_field":line[0],"type":"".join(line[1:line.index(tags)]),
                     "binding":binding[1] if binding else "",
                     "omitempty":"omitempty" in match[1].split(",")}
    return result


def _literal(tokens, constants):
    return syntax._literal(tokens,constants)


def _body(item):
    return "".join(compact(item["body"]))


def _route_table(records, api_prefix, handler_members=None):
    """Resolve Gin group arguments/callers rather than a path/function table."""
    by_name={};calls_by_name={};rows_by_function={};resolved={}
    for item in records:
        by_name.setdefault(item["name"],[]).append(item)
        for offset,name,args in syntax._calls(item["body"]):calls_by_name.setdefault(name,[]).append((item,offset,args))
    def resolve(item,variable,depth=0,seen=()):
        marker=(item["path"],item["name"],variable)
        if depth>10 or marker in seen:return set()
        if marker in resolved:return resolved[marker]
        function=(item["path"],item["name"])
        if function not in rows_by_function:rows_by_function[function]=syntax._assignment_rows(item["body"])
        rows=rows_by_function[function]
        groups=[row for row in rows if row["lhs"]==(variable,) and len(row["rhs"])>=6
                and row["rhs"][1:4]==(".","Group","(")]
        if len(groups)==1:
            tokens=groups[0]["rhs"];path=_literal(syntax._split(tokens[4:-1])[0],{})
            if not isinstance(path,str):return set()
            parent=resolve(item,tokens[0],depth+1,seen+(marker,))
            # A verified native API prefix is a source adapter boundary.
            if not parent and path==api_prefix:result={path}
            else:result={base.rstrip("/")+"/"+path.lstrip("/") for base in parent}
            resolved[marker]=result;return result
        params=syntax._parameters(item)
        for index,(name,typ) in enumerate(params):
            if name!=variable:continue
            if typ.lstrip("*").endswith(".Engine"):return {""}
            result=set()
            for caller,_,args in calls_by_name.get(item["name"],[]):
                if len(args)>index and len(args[index])==1:
                    result.update(resolve(caller,args[index][0],depth+1,seen+(marker,)))
            resolved[marker]=result;return result
        return set()
    result=[]
    for item in records:
        for offset,method,args in syntax._calls(item["body"],{"GET","POST","PUT"}):
            if offset<2 or item["body"][offset-1]!="." or len(args)<2:continue
            path=_literal(args[0],{})
            if not isinstance(path,str):continue
            handler=compact(args[-1])
            if len(handler)<3 or handler[-2]!=".":continue
            if handler_members is not None and handler[-3] not in handler_members:continue
            bases=resolve(item,item["body"][offset-2])
            if len(bases)!=1:continue
            full=next(iter(bases)).rstrip("/")+"/"+path.lstrip("/")
            result.append({"method":method,"path":full.rstrip("/"),"handler_symbol":handler[-1],
                           "handler_member":handler[-3],"source_file":item["path"]})
    return result


def _constructor_mapping(item, schema):
    rows=syntax._assignment_rows(item["body"])
    declarations=re.findall(r'\bvar\s+(\w+)\s+'+re.escape(item["request_type"])+r'\b'," ".join(item["body"]))
    if len(declarations)!=1:return []
    variable=declarations[0];mapped=[]
    for offset,name,args in syntax._calls(item["body"]):
        for expression in args:
            typ,fields=syntax._composite_fields(expression)
            if not typ:continue
            values={};trims={}
            for role in _CREATE_ROLES:
                expected=(variable,".",schema[role]["source_field"])
                hits=[]
                for field,raw in fields.items():
                    if raw==expected:hits.append((field,False))
                    elif (len(raw)>=6 and raw[0] in item["string_aliases"] and raw[1:4]==(".","TrimSpace","(")
                          and compact(raw[4:-1])==expected):hits.append((field,True))
                if len(hits)!=1:break
                values[role]=hits[0][0];trims[role]=hits[0][1]
            else:mapped.append({"creator_symbol":name,"input_type":typ,"input_fields":values,"trim_fields":trims})
    return mapped


def _raw_reader(function, records, structs, password_field):
    """Require a routed reader's mapper to serialize the unmodified password."""
    by_name={}
    for item in records:by_name.setdefault(item["name"],[]).append(item)
    visited=set();witnesses=[]
    def fields_for(name,directory,seen=()):
        if (directory,name) in seen:return {}
        options=[item for item in structs.get(name,[]) if str(Path(item["path"]).parent)==directory]
        if len(options)!=1:return {}
        item=options[0];result={}
        for line in _lines(item["body"]):
            if len(line)==1:
                result.update(fields_for(line[0],directory,seen+((directory,name),)))
        result.update(_schema(item));return result
    def visit(item,depth=0):
        marker=(item["path"],item["name"])
        if depth>6 or marker in visited:return
        visited.add(marker)
        header=compact(item["header"]);at=header.index(item["name"])+1
        result_type=header[_end(header,at)+1:]
        if result_type[:1]==("*",) and len(result_type)==2:
            schema=fields_for(result_type[1],str(Path(item["path"]).parent))
            field=(schema.get("password") or {}).get("source_field")
            if field and re.search(re.escape(field)+r":\w+\."+re.escape(password_field)+r"(?:,|})",_body(item)):
                witnesses.append(item["path"])
        for _,name,_ in syntax._calls(item["body"]):
            if len(by_name.get(name,[]))==1:visit(by_name[name][0],depth+1)
    visit(function)
    return sorted(set(witnesses))


def _raw_reference_input(handler, structs, rows, supplied, schema, texts):
    """Follow the decoded request into the exact unmodified proxy item."""
    tokens=handler["body"];item=supplied["rhs"][0]
    origins=[row for row in rows if row["lhs"]==(item,) and row["offset"]<supplied["offset"]]
    if len(origins)!=1:return None
    origin=origins[0];selector=origin["rhs"]
    adjacent=tuple(token for token in tokens[origin["offset"]+1:supplied["offset"]-1] if token not in ("\n",";"))
    if (len(selector)<6 or selector[-3]!="[" or selector[-1]!="]"
            or adjacent!=selector):return None
    path=selector[:-3]
    if len(path)%2!=1 or any(path[i]!="." for i in range(1,len(path),2)):return None
    request=path[0]
    declarations=re.findall(r'\bvar\s+'+re.escape(request)+r'\s+(\w+)\b'," ".join(tokens))
    aliases=set()
    for declaration in syntax.go_declarations(texts[handler["path"]]).values():
        if declaration["kind"]!="import":continue
        imports=declaration["source_tokens"]
        for i,token in enumerate(imports):
            if token=='"github.com/gin-gonic/gin"':
                aliases.add(imports[i-1] if i and re.fullmatch(r"[A-Za-z_]\w*",imports[i-1]) and imports[i-1]!="import" else "gin")
    contexts={name for name,typ in syntax._parameters(handler) if typ.lstrip("*") in {alias+".Context" for alias in aliases}}
    decoded=[offset for offset,name,args in syntax._calls(tokens,{"ShouldBindJSON"})
             if args==[("&",request)] and offset<origin["offset"] and offset>=2
             and tokens[offset-1]=="." and tokens[offset-2] in contexts]
    if len(declarations)!=1 or len(decoded)!=1:return None
    if any(row["lhs"][:1]==(request,) and decoded[0]<row["offset"]<origin["offset"] for row in rows):return None
    source_files={handler["path"]}
    def structure(name):
        local=[]
        for i in range(len(tokens)-4):
            if tokens[i:i+4]==("type",name,"struct","{"):
                local.append(dict(path=handler["path"],body=tokens[i+4:_end(tokens,i+3)]))
        candidates=local or [value for value in structs.get(name,[]) if
            str(Path(value["path"]).parent)==str(Path(handler["path"]).parent)]
        if len(candidates)!=1:return None
        source_files.add(candidates[0]["path"])
        return _schema(candidates[0])
    current=declarations[0]
    for field in path[2::2]:
        fields=structure(current)
        if fields is None:return None
        options=[(json_field,value) for json_field,value in fields.items() if value["source_field"]==field]
        if len(options)!=1:return None
        json_field,value=options[0];current=value["type"].lstrip("*")
    if json_field!="proxies" or not current.startswith("[]"):return None
    item_fields=structure(current[2:].lstrip("*"))
    if (item_fields is None or any(item_fields.get(role,{}).get("source_field")!=schema[role]["source_field"]
                                  for role in _TRANSPORT_ROLES+("proxy_key",))):return None
    return sorted(source_files)


def _raw_reference_guard(handler, functions, texts, schema, creator_symbol, structs=None):
    """Prove that a supplied nonempty reference cannot hit the DB key index."""
    unavailable={"verified":False,"reason":"native_proxy_raw_reference_unverified"}
    tokens=handler["body"];code=compact(tokens)
    calls=syntax._calls(tokens)
    # A direct, sole creator call has no native reuse/status mutation branch.
    if (len(calls)==1 and calls[0][1]==creator_symbol
            and not set(code)&{"[","if","switch","for","go","defer","=",":="}):
        return {"verified":True,"mode":"direct_create","source_files":[handler["path"]]}
    key_field=schema.get("proxy_key",{}).get("source_field")
    if not key_field:return unavailable
    rows=syntax._assignment_rows(tokens)
    supplied=[row for row in rows if len(row["lhs"])==1 and len(row["rhs"])==3
              and row["rhs"][1:]==(".",key_field)]
    if len(supplied)!=1:return unavailable
    supplied=supplied[0];key=supplied["lhs"][0];item=supplied["rhs"][0]
    if structs is None:_,structs,_,_=syntax._index(texts)
    input_files=_raw_reference_input(handler,structs,rows,supplied,schema,texts)
    if input_files is None:return unavailable
    subscripts=[i for i in range(supplied["offset"]+1,len(tokens)-3)
                if tokens[i:i+3]==("[",key,"]") and i and re.fullmatch(r"[A-Za-z_]\w*",tokens[i-1])]
    if not subscripts:return unavailable
    lookup=subscripts[0];index_name=tokens[lookup-1]
    between=[row for row in rows if supplied["offset"]<row["offset"]<lookup and row["lhs"]==(key,)]
    if len(between)!=1 or (key,"==",'""') not in syntax._if_conditions(tokens,between[0]["offset"]):return unavailable
    if any(tokens[i:i+2]==("&",key) for i in range(lookup)):return unavailable
    fallback=between[0];producer_calls=syntax._calls(fallback["rhs"])
    if len(producer_calls)!=1:return unavailable
    _,producer_name,arguments=producer_calls[0]
    if fallback["rhs"][:2]!=(producer_name,"(") or fallback["rhs"][-1:]!=(")",):return unavailable
    if arguments!=[(item,".",schema[role]["source_field"]) for role in _TRANSPORT_ROLES]:return unavailable
    prior=[row for row in rows if row["offset"]<supplied["offset"] and row["lhs"]==(key,)]
    if len(prior)!=1:return unavailable
    prior_calls=syntax._calls(prior[0]["rhs"])
    if (len(prior_calls)!=1 or prior_calls[0][1]!=producer_name
            or prior[0]["rhs"][:2]!=(producer_name,"(") or _end(prior[0]["rhs"],1)!=len(prior[0]["rhs"])-1):return unavailable
    map_initial=[row for row in rows if row["offset"]<lookup and row["lhs"]==(index_name,)]
    if len(map_initial)!=1 or map_initial[0]["rhs"][:2]!=("make","("):return unavailable
    if "make" in {name for name,_ in syntax._parameters(handler)} or any(row["lhs"]==("make",) for row in rows):return unavailable
    map_writes=[row for row in rows if row["offset"]<lookup and row["lhs"][:2]==(index_name,"[")]
    if not map_writes or any(row["lhs"]!=(index_name,"[",key,"]") for row in map_writes):return unavailable
    producers=[value for value in functions.get(producer_name,[]) if
               str(Path(value["path"]).parent)==str(Path(handler["path"]).parent)]
    if len(producers)!=1:return unavailable
    producer=producers[0];body=compact(producer["body"])
    if len(body)<8 or body[:1]!=("return",) or body[2:5]!=(".","Sprintf","(") or _end(body,4)!=len(body)-1:return unavailable
    aliases=set()
    for declaration in syntax.go_declarations(texts[producer["path"]]).values():
        if declaration["kind"]!="import":continue
        imports=declaration["source_tokens"]
        for i,token in enumerate(imports):
            if token=='"fmt"':
                aliases.add(imports[i-1] if i and re.fullmatch(r"[A-Za-z_]\w*",imports[i-1]) and imports[i-1]!="import" else "fmt")
    if body[1] not in aliases or body[1] in {name for name,_ in syntax._parameters(producer)}:return unavailable
    formatting=syntax._split(body[5:-1])
    if len(formatting)!=len(_TRANSPORT_ROLES)+1 or len(formatting[0])!=1:return unavailable
    try:template=json.loads(formatting[0][0])
    except (TypeError,ValueError):return unavailable
    if not isinstance(template,str) or len(re.findall(r"%[sd]",template))!=len(_TRANSPORT_ROLES):return unavailable
    pieces=re.split(r"%[sd]",template)
    if any("%" in piece for piece in pieces) or not any(pieces):return unavailable
    return {"verified":True,"mode":"nonempty_reference_outside_DB_codec","DB_key_format":template,
            "required_literals":[piece for piece in pieces if piece],
            "source_files":sorted(set(input_files)|{handler["path"],producer["path"]}),"producer_symbol":producer_name}


def derive_proxy_contract(texts, core, native_contract):
    """Pure bounded extraction; positive flags alone never authorize writes."""
    unavailable={"format":1,"verified":False,"reason":"native_proxy_roles_unverified"}
    try:
        if not native_contract.get("supported") or not set(_CREATE_ROLES)<=set(native_contract["proxy_fields"]):return unavailable
        records,structs,constants,functions=syntax._index(texts)
        errors=constants.get("__source_errors__",[])
        if errors:return dict(unavailable,source_errors=errors)
        candidates=[]
        for name,items in structs.items():
            for structure in items:
                schema=_schema(structure)
                if not set(_CREATE_ROLES)<=set(schema) or not all("required" in schema[k]["binding"].split(",") for k in ("name","protocol","host","port")):continue
                if any("required" in field["binding"].split(",") for key,field in schema.items() if key not in _CREATE_ROLES):continue
                for item in records:
                    if item["path"]!=structure["path"] or not re.search(r'\bvar\s+\w+\s+'+re.escape(name)+r'\b'," ".join(item["body"])):continue
                    if not syntax._calls(item["body"],{"ShouldBindJSON"}):continue
                    mapped=_constructor_mapping(dict(item,request_type=name),schema)
                    if len(mapped)==1:candidates.append((item,structure,schema,mapped[0]))
        if len(candidates)!=1:return dict(unavailable,reason="native_proxy_create_DTO_ambiguous")
        handler,structure,schema,mapping=candidates[0]
        creator=[item for item in functions.get(mapping["creator_symbol"],[]) if any(
            typ.lstrip("*").rsplit(".",1)[-1]==mapping["input_type"] for _,typ in syntax._parameters(item))]
        if len(creator)!=1:return dict(unavailable,reason="native_proxy_creator_unverified")
        creator=creator[0]
        source_proxy_schema=native_contract["serialization_fields"]["proxy"]
        status_field=source_proxy_schema["status"]["source_field"]
        constructors=[];fallbacks=[]
        fallback_field=source_proxy_schema["fallback_mode"]["source_field"]
        creator_rows=syntax._assignment_rows(creator["body"])
        for offset,token in enumerate(creator["body"]):
            if token!="{" or offset<1:continue
            stop=_end(creator["body"],offset)
            _,fields=syntax._composite_fields((creator["body"][offset-1],)+creator["body"][offset:stop+1])
            if status_field in fields:
                status=_literal(fields[status_field],constants)
                if isinstance(status,str):constructors.append(status)
                fallback=fields.get(fallback_field,())
                direct=_literal(fallback,constants)
                if isinstance(direct,str):fallbacks.append(direct)
                elif len(fallback)==1:
                    for row in creator_rows:
                        if row["lhs"]==fallback and (fallback[0],"==",'""') in syntax._if_conditions(creator["body"],row["offset"]):
                            default=_literal(row["rhs"],constants)
                            if isinstance(default,str):fallbacks.append(default)
        if len(set(constructors))!=1 or len(set(fallbacks))!=1:return dict(unavailable,reason="native_proxy_created_defaults_unverified")
        active=constructors[0]
        protocol=re.search(r'(?:^|,)oneof=([^,]+)',schema["protocol"]["binding"])
        lower=re.search(r'(?:^|,)(?:min|gte)=(\d+)',schema["port"]["binding"])
        upper=re.search(r'(?:^|,)(?:max|lte)=(\d+)',schema["port"]["binding"])
        if not protocol or not lower or not upper:return dict(unavailable,reason="native_proxy_validation_unverified")
        version=core["derived"]["management_routes"]["version"]
        members=set()
        for structures in structs.values():
            for item in structures:
                for line in _lines(item["body"]):
                    values=compact(line)
                    if len(values)>=2 and values[-1]==handler["receiver"]:members.add(values[0])
        routes=_route_table(records,version["api_prefix"],members or None)
        create=[r for r in routes if r["method"]=="POST" and r["handler_symbol"]==handler["name"]]
        if len(create)!=1:return dict(unavailable,reason="native_proxy_create_route_unverified")
        base=create[0]["path"];member=create[0]["handler_member"]
        same=[r for r in routes if r["handler_member"]==member]
        collection=[r for r in same if r["method"]=="GET" and r["path"]==base]
        single=[r for r in same if r["method"]=="GET" and re.fullmatch(re.escape(base)+r"/:[A-Za-z_]\w*",r["path"])]
        imports=[]
        for route in same:
            if route["method"]!="POST" or route["path"]==base:continue
            for item in functions.get(route["handler_symbol"],[]):
                if item["receiver"]!=handler["receiver"]:continue
                for _,method,args in syntax._calls(item["body"],{mapping["creator_symbol"]}):
                    for expression in args:
                        typ,fields=syntax._composite_fields(expression)
                        if typ!=mapping["input_type"]:continue
                        raw=set()
                        for role in _TRANSPORT_ROLES:
                            value=fields.get(mapping["input_fields"][role],())
                            if len(value)==3 and value[1]=="." and value[2]==source_proxy_schema[role]["source_field"]:raw.add(role)
                        if set(_TRANSPORT_ROLES)<=raw:imports.append(route)
        imports=list({(r["method"],r["path"]):r for r in imports}.values())
        if len(collection)!=1 or len(single)!=1 or len(imports)!=1:return dict(unavailable,reason="native_proxy_read_or_raw_import_route_unverified")
        reader_files=set()
        for route in (collection[0],single[0]):
            readers=[item for item in functions.get(route["handler_symbol"],[]) if item["receiver"]==handler["receiver"]]
            if len(readers)!=1:return dict(unavailable,reason="native_proxy_reader_ambiguous")
            raw=_raw_reader(readers[0],records,structs,source_proxy_schema["password"]["source_field"])
            if not raw:return dict(unavailable,reason="native_proxy_password_reader_unverified")
            reader_files.update(raw);reader_files.add(readers[0]["path"])
        used={handler["path"],structure["path"],creator["path"]}
        used.update(reader_files)
        used.update(r["source_file"] for r in (create[0],collection[0],single[0],imports[0]))
        used.update(item["path"] for item in functions.get(imports[0]["handler_symbol"],[]) if item["receiver"]==handler["receiver"])
        raw_handlers=[item for item in functions.get(imports[0]["handler_symbol"],[]) if item["receiver"]==handler["receiver"]]
        raw_reference=(_raw_reference_guard(raw_handlers[0],functions,texts,source_proxy_schema,mapping["creator_symbol"],structs)
                       if len(raw_handlers)==1 else {"verified":False,"reason":"native_proxy_raw_reference_unverified"})
        used.update(raw_reference.get("source_files",[]))
        result={"format":1,"verified":True,"create_fields":schema,"trim_fields":mapping["trim_fields"],
            "protocols":protocol[1].split(),"port_min":int(lower[1]),"port_max":int(upper[1]),
            "active_status":active,"fallback_none":fallbacks[0],"routes":{"create":create[0],"list":collection[0],"get":single[0],"raw_import":imports[0]},
            "native_data_type":native_contract["data_type"],"native_data_version":native_contract["data_version"],
            "source_files":sorted(used),"source_sha256":{p:hashlib.sha256(texts[p].encode()).hexdigest() for p in sorted(used)},
            "source_binding":{"repo":core["repo"],"commit":core["commit"],"contract_id":core["contract_id"],
                              "files":copy.deepcopy(core.get("files",{})),"git_blobs":copy.deepcopy(core.get("git_blobs",{}))},
            "creator_role":{"symbol":creator["name"],"path":creator["path"],"input_fields":mapping["input_fields"]},
            "raw_reference_guard":raw_reference,
            "creation_may_probe_latency":any(token=="go" for token in creator["body"])}
        result["proof_sha256"]=_digest(result)
        return result
    except (KeyError,TypeError,ValueError,IndexError):return unavailable


def load_proxy_contract(config, native_contract):
    report=config.get("dynamic_contract")
    dynamic.assert_reviewed(report)
    core=report["contracts"]["sub2api"]
    native_export._require_contract(native_contract)
    identity=native_contract["source_binding"]["core_target_identity"]
    if any(identity.get(key)!=core.get(key) for key in ("repo","commit","contract_id")):
        raise ProxyContractError("native_proxy_schema_source_binding_mismatch")
    loaded=dynamic.load_snapshot(report.get("cache_root"),"sub2api",core["commit"],include_texts=True)
    snapshot,texts=loaded if isinstance(loaded,tuple) else (None,None)
    if (not snapshot or snapshot.get("contract_id")!=core.get("contract_id") or snapshot.get("go_inventory",{}).get("complete") is not True):
        raise ProxyContractError("native_proxy_current_source_unavailable")
    key=_digest({"core":core["contract_id"],"native":native_export.native_contract_sha256(native_contract),
                 "files":snapshot["files"],"git_blobs":snapshot.get("git_blobs")})
    if key in _PROXY_CONTRACT_CACHE:
        _PROXY_CONTRACT_CACHE.move_to_end(key)
        return copy.deepcopy(_PROXY_CONTRACT_CACHE[key])
    contract=derive_proxy_contract(texts,snapshot,native_contract)
    if not contract.get("verified"):raise ProxyContractError(contract.get("reason","native_proxy_roles_unverified"))
    _PROXY_CONTRACT_CACHE[key]=copy.deepcopy(contract)
    while len(_PROXY_CONTRACT_CACHE)>2:_PROXY_CONTRACT_CACHE.popitem(last=False)
    return contract


def _require(contract):
    if not isinstance(contract,dict) or contract.get("verified") is not True or contract.get("proof_sha256")!=_digest({k:v for k,v in contract.items() if k!="proof_sha256"}):
        raise ProxyContractError("native_proxy_contract_invalid")


def _userinfo(value):
    if value is None:return ""
    if re.search(r'%(?![0-9A-Fa-f]{2})',value):raise ProxyContractError("source_proxy_userinfo_escape_invalid")
    try:return unquote(value,encoding="utf-8",errors="strict")
    except UnicodeError:raise ProxyContractError("source_proxy_userinfo_not_UTF8") from None


def _identity(value):
    return tuple(value.get(key,"") if value.get(key) is not None else "" for key in _TRANSPORT_ROLES)


def logical_key(value):
    """An internal, unambiguous reference; never the upstream import codec."""
    return "cpa2sub2api-proxy-"+_digest(_identity(value))


def same_transport(left, right):
    return _identity(left)==_identity(right)


def calibration_bindings(bundle, prepared, identifiers):
    """Bind local references to exact, already prepared positive target IDs."""
    _require(prepared["contract"])
    desired=prepared["desired"]
    if (not isinstance(identifiers,dict) or set(identifiers)!=set(desired)
            or any(type(value) is not int or value<=0 for value in identifiers.values())
            or prepared["create"] or identifiers!=prepared["reuse"]):
        raise ProxyContractError("native_proxy_prepared_identity_changed")
    definitions={row["proxy_key"]:row for row in bundle["local_payload"]["proxies"]}
    records={row["name"]:row for row in bundle["plan"]["accounts_raw"]}
    result={}
    for item in bundle["calibration_accounts"]:
        url=records[item["name"]].get("proxy_url")
        reference=item["release_dto"].get("proxy_key")
        if not url or str(url).strip().lower() in ("direct","none"):
            if reference is not None:raise ProxyContractError("native_proxy_unowned_reference")
            continue
        if (url not in desired or reference not in definitions
                or not same_transport(definitions[reference],desired[url])):
            raise ProxyContractError("native_proxy_source_reference_changed")
        identifier=identifiers[url]
        if reference in result and result[reference]!=identifier:
            raise ProxyContractError("native_proxy_reference_ambiguous")
        result[reference]=identifier
    if set(result)!=set(definitions):raise ProxyContractError("native_proxy_unused_definition")
    return result


def source_proxies(plan, contract):
    _require(contract);result={}
    for record in plan.get("accounts_raw",[]):
        url=record.get("proxy_url")
        if not url or str(url).lower() in ("direct","none"):continue
        try:parsed=urlsplit(url);port=parsed.port
        except ValueError:raise ProxyContractError("source_proxy_URI_invalid") from None
        if parsed.scheme not in contract["protocols"] or not parsed.hostname:raise ProxyContractError("source_proxy_protocol_or_host_unsupported")
        if port is None:port=_DEFAULT_PORTS.get(parsed.scheme)
        if type(port) is not int or not contract["port_min"]<=port<=contract["port_max"]:raise ProxyContractError("source_proxy_port_unsupported")
        supplied=(plan.get("proxies") or {}).get(url) or {}
        result[url]={"name":supplied.get("name") or "CPA-"+hashlib.sha256(url.encode()).hexdigest()[:16],
            "protocol":parsed.scheme,"host":parsed.hostname,"port":port,
            "username":_userinfo(parsed.username),"password":_userinfo(parsed.password)}
    return result


def _eligible(row, contract):
    return (row.get("status")==contract["active_status"] and row.get("expires_at") in (None,0,"")
            and row.get("fallback_mode",contract["fallback_none"])==contract["fallback_none"]
            and row.get("backup_proxy_id") in (None,0))


def _eligible_index(rows, contract):
    result={}
    for row in rows:
        if _eligible(row,contract):result.setdefault(_identity(row),[]).append(row)
    return result


def _validate_snapshot(rows):
    if not isinstance(rows,list):raise ProxyContractError("native_proxy_snapshot_invalid")
    seen=set()
    for value in rows:
        if (not isinstance(value,dict) or type(value.get("id")) is not int or value["id"]<=0
                or value["id"] in seen or type(value.get("port")) is not int
                or not all(isinstance(value.get(key),str) for key in ("protocol","host"))
                or not all(value.get(key) is None or isinstance(value.get(key),str) for key in ("username","password"))):
            raise ProxyContractError("native_proxy_snapshot_identity_invalid")
        seen.add(value["id"])


def prepare(plan, existing_snapshot, contract):
    _require(contract)
    _validate_snapshot(existing_snapshot)
    desired=source_proxies(plan,contract);by_identity=_eligible_index(existing_snapshot,contract)
    reuse,create={},{}
    for url,wanted in desired.items():
        matched=by_identity.get(_identity(wanted),[])
        if matched:reuse[url]=min(matched,key=lambda row:row["id"])["id"]
        else:create[url]=wanted
    return {"contract":copy.deepcopy(contract),"desired":desired,"reuse":reuse,"create":create,
            "existing_ids":sorted(row["id"] for row in existing_snapshot),"snapshot_sha256":_digest(existing_snapshot)}


def read_snapshot(api, contract):
    _require(contract);route=contract["routes"]["list"];rows=[];seen=set();page=1
    import tool
    while page<=10000:
        data=tool._unwrap_one(api._call(route["method"],route["path"]+"?page="+str(page)+"&page_size=200"))
        items=data.get("items") if isinstance(data,dict) else None;total=data.get("total") if isinstance(data,dict) else None
        if not isinstance(items,list) or type(total) is not int or total<0:raise ProxyContractError("native_proxy_complete_list_unavailable")
        for row in items:
            if not isinstance(row,dict) or type(row.get("id")) is not int or row["id"]<=0 or row["id"] in seen:raise ProxyContractError("native_proxy_list_identity_invalid")
            seen.add(row["id"]);rows.append(row)
        if len(rows)==total:
            _validate_snapshot(rows)
            return rows
        if not items or len(rows)>total:raise ProxyContractError("native_proxy_list_incomplete")
        page+=1
    raise ProxyContractError("native_proxy_list_unbounded")


def ensure(api, prepared, authority_guard, progress=None):
    """Reuse/create only; required guard runs again at every HTTP mutation."""
    import tool
    if not callable(authority_guard):raise ProxyContractError("native_proxy_authority_guard_required")
    contract=prepared["contract"];_require(contract);result=dict(prepared["reuse"])
    authority_guard()
    current=read_snapshot(api,contract)
    index=_eligible_index(current,contract)
    for url,wanted in prepared["desired"].items():
        matched=index.get(_identity(wanted),[])
        if matched:result[url]=min(matched,key=lambda row:row["id"])["id"];continue
        if url not in prepared["create"]:raise ProxyContractError("native_proxy_reused_identity_changed")
        needs_raw=any(contract["trim_fields"].get(key) and wanted.get(key,"")!=wanted.get(key,"").strip() for key in ("username","password"))
        route=contract["routes"]["raw_import" if needs_raw else "create"]
        if needs_raw:
            proof=contract.get("raw_reference_guard") or {}
            if (proof.get("verified") is not True or proof.get("mode") not in
                    ("direct_create","nonempty_reference_outside_DB_codec")):
                raise ProxyContractError("native_proxy_raw_reference_unverified")
            reference="cpa2sub2api-"+_digest(wanted)
            if proof["mode"]=="nonempty_reference_outside_DB_codec":
                literals=proof.get("required_literals",[])
                if not literals or any(not isinstance(piece,str) or not piece for piece in literals):
                    raise ProxyContractError("native_proxy_raw_reference_unverified")
                # Omit one source-required character from the reference's
                # alphabet, so even a changed delimiter cannot alias a DB key.
                forbidden=literals[0][0]
                alphabet="".join(char for char in string.ascii_letters+string.digits if char!=forbidden)
                number=int(_digest(wanted),16);encoded=[]
                while number:
                    number,digit=divmod(number,len(alphabet));encoded.append(alphabet[digit])
                reference="".join(reversed(encoded)) or alphabet[0]
                if not any(piece not in reference for piece in literals):
                    raise ProxyContractError("native_proxy_raw_reference_unverified")
            proxy=dict(wanted,proxy_key=reference,status=contract["active_status"])
            body={"data":{"type":contract["native_data_type"],"version":contract["native_data_version"],"proxies":[proxy],"accounts":[]}}
        else:body={contract["create_fields"][key].get("json_field",key):value for key,value in wanted.items()}
        if progress is not None:progress({"phase":"proxy_create_pending","source_url":url,
            "before_ids":sorted(row["id"] for row in current),"contract_sha256":contract["proof_sha256"]})
        def guard():
            authority_guard()
            if any(_identity(row)==_identity(wanted) and _eligible(row,contract) for row in read_snapshot(api,contract)):
                raise ProxyContractError("native_proxy_appeared_before_write_reprepare")
        with tool._guarded_admin_write(guard):api._call(route["method"],route["path"],body)
        authority_guard()
        after=read_snapshot(api,contract)
        created=[row for row in after if row["id"] not in prepared["existing_ids"] and _identity(row)==_identity(wanted) and _eligible(row,contract)]
        if not created:raise ProxyContractError("native_proxy_create_readback_mismatch")
        result[url]=min(created,key=lambda row:row["id"])["id"]
        if progress is not None:progress({"phase":"proxy_created","source_url":url,"id":result[url],
            "before_ids":sorted(row["id"] for row in current),"shared_proxies_preserved":True})
        current=after
        index=_eligible_index(current,contract)
    return result
