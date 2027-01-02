"""Parse public upstream contracts at immutable revisions before account writes.

Only source data is read. Upstream code, build hooks and credential commands are
never executed. A changed critical source is a review candidate, not permission
to silently change the converter. The reviewed seed is data in this package;
Desktop checkouts and a running provider are not dependencies.
"""
from __future__ import annotations

import copy
import dis
import datetime as dt
import hashlib
import http.client
from html.parser import HTMLParser
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import types
import importlib
from functools import wraps
import functools
import enum
from concurrent.futures import ThreadPoolExecutor
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from threading import RLock, get_ident

from upstream_contract import ContractError

FORMAT = 1
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_GIT_REF_BYTES = 16 * 1024 * 1024
MAX_SOURCE_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_SOURCE_ARCHIVE_EXPANDED_BYTES = 192 * 1024 * 1024
DEFAULT_PLAN_MAX_AGE = 1800
_BUNDLE = Path(__file__).with_name("reviewed_dynamic_contracts.json")
_PARSED_SNAPSHOT_CACHE = OrderedDict()

# CLIProxyAPI exported these helpers in newer releases. Keep the unexported
# spelling for older pinned sources; the parser must not fail merely because
# the upstream package made the same function public.
CPA_GROUP_EXPANSION_RE = re.compile(
    r"func (?:expandV8Groups|ExpandV8Groups)\([^\n]*\)\s*\([^\n]*\)\s*\{"
)


def _source_text(texts, preferred, markers=(), basename=None):
    """Resolve a source role by content, not only by its historic path.

    Upstream files occasionally move between packages while retaining the
    same small, semantic function. The exact preferred path is still tried
    first; a unique basename + marker match is accepted as a compatibility
    fallback. Ambiguous matches fail closed instead of guessing.
    """
    if preferred in texts:
        return texts[preferred]
    name = basename or str(preferred).rsplit("/", 1)[-1]
    candidates = [path for path, text in texts.items()
                  if path.rsplit("/", 1)[-1] == name
                  and all(marker in text for marker in markers)]
    if len(candidates) == 1:
        return texts[candidates[0]]
    if not candidates:
        raise ContractError("CPA source role is unavailable after a path move: " + preferred)
    raise ContractError("CPA source role is ambiguous after a path move: " + preferred)
_PARSED_SNAPSHOT_CACHE_LOCK = RLock()
_PARSED_SNAPSHOT_CACHE_LIMIT = 24
_REQUEST_BEHAVIOR_CACHE = OrderedDict()
_REQUEST_BEHAVIOR_CACHE_LOCK = RLock()
_REQUEST_INVENTORY_CACHE = OrderedDict()
_REQUEST_INVENTORY_CACHE_LOCK = RLock()
_SOURCE_VALIDATION_SCOPE = ContextVar("cpa2sub2api_source_validation_scope",default=None)
_SOURCE_DATA_COLLECTOR = ContextVar("cpa2sub2api_source_data_collector",default=None)
_SOURCE_MEMO_BYPASS = ContextVar("cpa2sub2api_source_memo_bypass",default=False)
_ACTIVE_SOURCE_RECEIPTS={}
_SOURCE_RECEIPT_LOCK=RLock()
_PURE_PARSER_CONTEXT=ContextVar("cpa2sub2api_pure_parser_context",default=None)
_ALLOWED_HOSTS = frozenset({"api.github.com", "raw.githubusercontent.com", "github.com", "codeload.github.com", "code.claude.com"})


class _ParserScratchCache(OrderedDict):
    """Preserve outside cache behavior; pure parsing uses only a local map."""
    def _local(self):
        state=_PURE_PARSER_CONTEXT.get()
        if state is not None and state[:2]==(get_ident(),_source_task_identity()):
            return state[2].setdefault(id(self),OrderedDict())
        return None
    def __getitem__(self,key):
        local=self._local();return OrderedDict.__getitem__(self,key) if local is None else local[key]
    def __setitem__(self,key,value):
        local=self._local()
        if local is None:OrderedDict.__setitem__(self,key,value)
        else:local[key]=value
    def __delitem__(self,key):
        local=self._local()
        if local is None:OrderedDict.__delitem__(self,key)
        else:del local[key]
    def __iter__(self):
        local=self._local();return OrderedDict.__iter__(self) if local is None else iter(local)
    def __reversed__(self):
        local=self._local();return OrderedDict.__reversed__(self) if local is None else reversed(local)
    def __len__(self):
        local=self._local();return OrderedDict.__len__(self) if local is None else len(local)
    def __contains__(self,key):
        local=self._local();return OrderedDict.__contains__(self,key) if local is None else key in local
    def get(self,key,default=None):
        local=self._local();return OrderedDict.get(self,key,default) if local is None else local.get(key,default)
    def keys(self):
        local=self._local();return OrderedDict.keys(self) if local is None else local.keys()
    def items(self):
        local=self._local();return OrderedDict.items(self) if local is None else local.items()
    def values(self):
        local=self._local();return OrderedDict.values(self) if local is None else local.values()
    def copy(self):
        local=self._local();return OrderedDict.copy(self) if local is None else local.copy()
    def __copy__(self):
        local=self._local()
        if local is not None:return local.copy()
        result=self.copy();result.__dict__.update(self.__dict__);return result
    def __deepcopy__(self,memo):
        local=self._local()
        if local is not None:return copy.deepcopy(local,memo)
        result=type(self)();memo[id(self)]=result
        for key,value in OrderedDict.items(self):result[copy.deepcopy(key,memo)]=copy.deepcopy(value,memo)
        result.__dict__.update(copy.deepcopy(self.__dict__,memo));return result
    def __eq__(self,other):
        local=self._local()
        if isinstance(other,_ParserScratchCache):
            other_local=other._local()
            if other_local is not None:other=other_local
        return OrderedDict.__eq__(self,other) if local is None else local==other
    def __ne__(self,other):
        result=self.__eq__(other);return NotImplemented if result is NotImplemented else not result
    def __repr__(self):
        local=self._local();return OrderedDict.__repr__(self) if local is None else repr(local)
    def pop(self,*args):
        local=self._local();return OrderedDict.pop(self,*args) if local is None else local.pop(*args)
    def setdefault(self,key,default=None):
        local=self._local();return OrderedDict.setdefault(self,key,default) if local is None else local.setdefault(key,default)
    def update(self,*args,**kwargs):
        local=self._local()
        if local is None:OrderedDict.update(self,*args,**kwargs)
        else:local.update(*args,**kwargs)
    def __ior__(self,other):
        self.update(other);return self
    def __or__(self,other):
        local=self._local()
        if local is not None and isinstance(other,_ParserScratchCache):
            other=other._local()
        return OrderedDict.__or__(self,other) if local is None else local|other
    def __ror__(self,other):
        local=self._local()
        if local is not None and isinstance(other,_ParserScratchCache):
            other=other._local()
        return OrderedDict.__ror__(self,other) if local is None else other|local
    def move_to_end(self,key,last=True):
        local=self._local()
        if local is None:OrderedDict.move_to_end(self,key,last)
        else:local.move_to_end(key,last)
    def popitem(self,last=True):
        local=self._local();return OrderedDict.popitem(self,last) if local is None else local.popitem(last)
    def clear(self):
        local=self._local()
        if local is None:OrderedDict.clear(self)
        else:local.clear()


@contextmanager
def _pure_parser_transaction():
    token=_PURE_PARSER_CONTEXT.set((get_ident(),_source_task_identity(),{}))
    try:yield
    finally:_PURE_PARSER_CONTEXT.reset(token)


def _run_pure_parser(parser,kind,texts):
    with _pure_parser_transaction():return parser(kind,texts)


def _pure_parser_cache_call(cached,*args,**kwargs):
    state=_PURE_PARSER_CONTEXT.get()
    if state is not None and state[:2]==(get_ident(),_source_task_identity()):
        return cached.__wrapped__(*args,**kwargs)
    return cached(*args,**kwargs)


_REQUEST_INVENTORY_CACHE=_ParserScratchCache()

# Historical schema selectors are hints for the bounded parser. Complete
# inventories discover capability consumers independently; a byte-identical
# moved schema is rebound to its actual Git path, while unknown shapes stop.
DEFAULT_SOURCES = {
    "cpa": {"repo": "router-for-me/CLIProxyAPI", "ref": "HEAD", "files": [
        "internal/config/config.go", "internal/config/config_types.go",
        "internal/config/sdk_config.go", "internal/config/vertex_compat.go",
        "internal/config/config_v8.go", "internal/registry/model_registry.go",
        "internal/registry/model_definitions.go", "internal/registry/model_updater.go",
        "internal/registry/models/models.json",
        "sdk/cliproxy/modelcatalog/codex.go",
        "internal/runtime/executor/claude_executor.go",
        "internal/runtime/executor/helps/claude_upstream.go",
        "internal/runtime/executor/codex_executor_request.go",
        "internal/runtime/executor/openai_compat_executor.go",
        "sdk/cliproxy/service_models.go",
        "sdk/cliproxy/modelcatalog/publication/routes.go",
        "sdk/cliproxy/auth/conductor_models.go",
        "sdk/cliproxy/auth/conductor_stream.go",
        "sdk/cliproxy/auth/response_model_rewriter.go"], "metadata_files": []},
    "sub2api": {"repo": "Wei-Shaw/sub2api", "ref": "HEAD", "files": [
        "backend/internal/handler/admin/account_handler.go",
        "backend/internal/handler/admin/group_handler.go",
        "backend/internal/handler/admin/platform_validation.go",
        "backend/internal/service/admin_group.go",
        "backend/internal/service/channel.go",
        "backend/internal/service/channel_service.go",
        "backend/internal/server/router.go", "backend/internal/server/routes/admin.go",
        "backend/internal/service/account.go",
        "backend/internal/service/account_header_override.go",
        "backend/internal/service/anthropic_apikey_auth.go",
        "backend/internal/domain/constants.go",
        "backend/internal/service/gateway_anthropic_passthrough.go",
        "backend/internal/service/gateway_forward.go",
        "backend/internal/service/gateway_count_tokens.go",
        "backend/internal/service/gateway_scheduling.go",
        "backend/internal/service/openai_gateway_passthrough.go",
        "backend/internal/service/upstream_models.go",
        "backend/internal/service/openai_codex_model_metadata.go",
        "backend/internal/domain/platforms.go", "backend/internal/service/composite_platform.go",
        "backend/internal/service/openai_codex_models_service.go",
        "backend/internal/service/openai_gateway_forward.go",
        "backend/internal/service/openai_gateway_response_handling.go",
        "backend/internal/service/openai_gateway_request_body.go",
        "backend/internal/service/openai_agent_identity.go"], "metadata_files": []},
    "codex": {"repo": "openai/codex", "ref": "HEAD", "files": [
        "codex-rs/core/config.schema.json", "codex-rs/model-provider-info/src/lib.rs",
        "codex-cli/package.json"], "metadata_files": ["codex-cli/package.json"]},
    "vscode": {"repo": "microsoft/vscode", "ref": "HEAD", "files": ["package.json"],
        "metadata_files": ["package.json"]},
    "claude_code": {"repo": "anthropics/claude-code", "ref": "HEAD", "files": [
        "README.md", "CHANGELOG.md"], "metadata_files": ["CHANGELOG.md"], "documents": {
        "docs/settings.md": "https://code.claude.com/docs/en/settings.md",
        "docs/model-config.md": "https://code.claude.com/docs/en/model-config.md",
        "docs/llm-gateway.md": "https://code.claude.com/docs/en/llm-gateway.md"}},
    "cpamp": {"repo": "cpamp-hq/cpamp", "ref": "latest", "files": [
        "apps/web/src/services/api/configFile.ts", "apps/web/src/services/api/providers.ts",
        "apps/web/src/services/api/v8Fallback.ts",
        "apps/web/src/utils/openAIKeyEntries.ts",
        "apps/web/src/entities/config/sections.ts", "apps/web/src/hooks/useVisualConfig.ts"], "metadata_files": []},
}

OPTIONAL_SOURCE_FILES = {
    ("cpa", "sdk/cliproxy/modelcatalog/codex.go"),
    ("cpa", "sdk/cliproxy/modelcatalog/publication/routes.go"),
    ("cpamp", "apps/web/src/services/api/v8Fallback.ts"),
    ("cpamp", "apps/web/src/utils/openAIKeyEntries.ts"),
}


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _source_mutation_forbidden(*args,**kwargs):
    raise TypeError("validated source evidence is immutable during configuration generation")


class _FrozenSourceDict(dict):
    __init__=__setitem__=__delitem__=clear=pop=popitem=setdefault=update=__ior__=_source_mutation_forbidden
    def __deepcopy__(self,memo):return self


class _FrozenSourceList(list):
    __init__=__setitem__=__delitem__=append=clear=extend=insert=pop=remove=reverse=sort=__iadd__=__imul__=_source_mutation_forbidden
    def __deepcopy__(self,memo):return self


def _freeze_source(value):
    if isinstance(value,dict):
        sealed=dict.__new__(_FrozenSourceDict)
        dict.__init__(sealed,((k,_freeze_source(v)) for k,v in value.items()))
        return sealed
    if isinstance(value,list):
        sealed=list.__new__(_FrozenSourceList)
        list.__init__(sealed,(_freeze_source(v) for v in value))
        return sealed
    return value


def _source_task_identity():
    import asyncio
    try:
        task=asyncio.current_task()
        return id(task) if task is not None else None
    except RuntimeError:return None


class _SourceValidationReceipt:
    # The token carries no mutable authority fields. Its exact report, owner
    # and digest live in a registered immutable tuple created only below.
    __slots__=()


def _active_source_data(report=None):
    receipt=_SOURCE_VALIDATION_SCOPE.get()
    if not isinstance(receipt,_SourceValidationReceipt):return None
    with _SOURCE_RECEIPT_LOCK:registered=_ACTIVE_SOURCE_RECEIPTS.get(receipt)
    if (registered is None or len(registered)!=5 or registered[1]!=get_ident()
            or registered[2]!=_source_task_identity()
            or (report is not None and registered[0] is not report)):
        return None
    return registered


def _source_data_store():
    if not _SOURCE_MEMO_BYPASS.get():
        active=_active_source_data()
        if active is not None:return active[4],True
    collector=_SOURCE_DATA_COLLECTOR.get()
    if collector is not None and collector[:2]==(get_ident(),_source_task_identity()):
        return collector[2],False
    return None,False


def _force_source_byte_checks(function):
    @wraps(function)
    def checked(*args,**kwargs):
        token=_SOURCE_MEMO_BYPASS.set(True)
        try:return function(*args,**kwargs)
        finally:_SOURCE_MEMO_BYPASS.reset(token)
    return checked


def _source_snapshot_key(cache_root,kind,commit,root,pointer_raw,manifest_raw):
    return (os.path.normcase(os.path.abspath(os.fspath(cache_root))),kind,commit,
        os.path.normcase(os.path.abspath(os.fspath(root))),_digest(pointer_raw),_digest(manifest_raw),
        derive,_snapshot_parser_environment(kind))


def _verify_source_scope_data(data,exit_data):
    # Pointer/manifest bytes belong to each concrete root, not merely a shared
    # contract ID. Extra semantic roots read during generation are also checked.
    for key,(snapshot,texts) in data["snapshots"].items():
        cache_root,kind,commit,root,pointer_digest,manifest_digest,parser,environment=key
        path=Path(root)
        if (_digest((path.parent/"CURRENT.json").read_bytes())!=pointer_digest
                or _digest((path/"manifest.json").read_bytes())!=manifest_digest
                or derive is not parser or _snapshot_parser_environment(kind)!=environment):
            raise ContractError("validated source snapshot metadata or parser changed during configuration generation")
        if key not in exit_data["snapshots"]:
            _read_bound_source_files(path,snapshot["files"],snapshot["git_blobs"])
    for key, (files, blobs, _) in data.get("source_texts", {}).items():
        root, pointer_digest, manifest_digest = key
        path = Path(root)
        if (_digest((path.parent / "CURRENT.json").read_bytes()) != pointer_digest
                or _digest((path / "manifest.json").read_bytes()) != manifest_digest):
            raise ContractError("validated source snapshot metadata changed during configuration generation")
        if key not in exit_data.get("source_texts", {}):
            _read_bound_source_files(path, files, blobs)
    for identity,(digest,bundle) in data["seeds"].items():
        if _digest(Path(identity).read_bytes())!=digest:
            raise ContractError("reviewed source seed bytes changed during configuration generation")


@contextmanager
def source_validation_scope(report):
    """Validate one immutable source transaction, not every account in it.

    Only the sealed report yielded here can reuse the entry verification.
    Other reports retain full checks. No timer or user-provided flag grants
    authority; changes to cache bytes/pointers are rechecked on normal exit.
    Callers keep ordinary settings/reports for subsequent target operations.
    """
    active=_active_source_data(report)
    if active is not None:
        try:yield report
        finally:
            if _digest(_canonical(report))!=active[3]:
                raise ContractError("validated source evidence changed during nested configuration generation")
        return
    sealed=_freeze_source(report)
    # Validate the actual frozen bytes/metadata which the producer will read,
    # not a mutable precursor which can change while it is being frozen.
    data={"snapshots":{},"seeds":{}}
    collection=_SOURCE_DATA_COLLECTOR.set((get_ident(),_source_task_identity(),data))
    try:_assert_reviewed_full(sealed)
    finally:_SOURCE_DATA_COLLECTOR.reset(collection)
    receipt=_SourceValidationReceipt()
    registered=(sealed,get_ident(),_source_task_identity(),_digest(_canonical(sealed)),data)
    with _SOURCE_RECEIPT_LOCK:_ACTIVE_SOURCE_RECEIPTS[receipt]=registered
    token=_SOURCE_VALIDATION_SCOPE.set(receipt)
    original_error=None
    try:
        yield sealed
    except BaseException as error:
        original_error=error
        raise
    finally:
        # Copied contexts/tasks hold this same receipt, so closing it also
        # revokes their copies. A scope never grants another thread/task a
        # verifier shortcut.
        with _SOURCE_RECEIPT_LOCK:_ACTIVE_SOURCE_RECEIPTS.pop(receipt,None)
        _SOURCE_VALIDATION_SCOPE.reset(token)
        try:
            # Explicit base-class mutators cannot be disabled by a dict/list
            # subclass. Detect those changes before leaving this pure memory
            # transaction; no artifact or target write occurs inside it.
            if (_digest(_canonical(sealed))!=registered[3]
                    or _digest(_canonical(report))!=registered[3]):
                raise ContractError("validated source evidence changed during configuration generation")
            exit_data={"snapshots":{},"seeds":{}}
            collection=_SOURCE_DATA_COLLECTOR.set((get_ident(),_source_task_identity(),exit_data))
            try:_assert_reviewed_full(sealed)
            finally:_SOURCE_DATA_COLLECTOR.reset(collection)
            _verify_source_scope_data(data,exit_data)
        except BaseException as error:
            if original_error is not None:raise error from original_error
            raise


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _url(url):
    try:
        item = urllib.parse.urlsplit(url)
        port = item.port
    except (TypeError, ValueError):
        raise ContractError("invalid public source URL") from None
    if (item.scheme != "https" or item.hostname not in _ALLOWED_HOSTS or port not in (None, 443)
            or item.username is not None or item.password is not None or item.fragment):
        raise ContractError("source URL must use an approved HTTPS authority without credentials")
    discovery = (item.hostname == "github.com" and item.path.endswith(".git/info/refs")
                 and item.query == "service=git-upload-pack")
    if item.query and not ((item.hostname == "api.github.com" and item.query == "recursive=1") or discovery):
        raise ContractError("unexpected public source URL query")
    if item.hostname == "codeload.github.com" and not re.fullmatch(
            r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/tar\.gz/[0-9a-f]{40}", item.path):
        raise ContractError("source archive must identify an immutable public Git commit")
    return url


def _source_read_limit(url):
    item = urllib.parse.urlsplit(url)
    if item.hostname == "codeload.github.com":
        return MAX_SOURCE_ARCHIVE_BYTES
    if item.hostname == "api.github.com" and "/git/trees/" in item.path:
        return MAX_GIT_REF_BYTES
    return (MAX_GIT_REF_BYTES if item.hostname == "github.com" and item.path.endswith(".git/info/refs")
            and item.query == "service=git-upload-pack" else MAX_SOURCE_BYTES)


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _url(newurl)
        # Documentation must not redirect to a different authority. GitHub API
        # repository renames may redirect within the GitHub public authorities.
        if urllib.parse.urlsplit(req.full_url).hostname == "code.claude.com" and urllib.parse.urlsplit(newurl).hostname != "code.claude.com":
            raise ContractError("official documentation changed its authority")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def public_source_bytes(method, url, **kwargs):
    """Credential-free bounded public reads, including immutable source archives."""
    if method != "GET":
        raise ContractError("public source transport permits GET only")
    _url(url)
    # Do not forward arbitrary caller headers, admin tokens, cookies, or proxy
    # credentials. Python's verified HTTPS handler supplies certificate checks.
    headers = {"User-Agent": "cpa2sub2api-source-contract", "Accept": "application/vnd.github+json"}
    request = urllib.request.Request(url, headers=headers, method="GET")
    from http_context import VerifiedHTTPSHandler
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), VerifiedHTTPSHandler(), _SafeRedirect())
    timeout = kwargs.get("timeout", 30)
    started = time.monotonic()
    for attempt in (1, 2):
        try:
            with opener.open(request, timeout=timeout) as response:
                _url(response.geturl())
                limit = _source_read_limit(url)
                raw = response.read(limit + 1)
                if len(raw) > limit:
                    raise ContractError("public source exceeds the read limit")
                declared = getattr(response, "headers", {}).get("Content-Length")
                if isinstance(declared, str) and declared.isascii() and declared.isdecimal():
                    expected = int(declared)
                    if expected > limit:
                        raise ContractError("public source exceeds the read limit")
                    if len(raw) < expected:
                        raise http.client.IncompleteRead(raw, expected - len(raw))
                return response.status, raw
        except urllib.error.HTTPError as error:
            error.close()
            if attempt == 2 or error.code not in (502, 503, 504):
                return error.code, b""
            status = error.code
        except (OSError, http.client.IncompleteRead) as error:
            reason = getattr(error, "reason", error)
            if attempt == 2 or not isinstance(reason, (TimeoutError, ConnectionError, http.client.IncompleteRead)):
                raise ContractError("public source request failed") from None
            status = None
        if timeout is not None:
            timeout -= time.monotonic() - started
            if timeout <= 0:
                if status is not None:
                    return status, b""
                raise ContractError("public source request failed") from None


def public_source_http(method, url, **kwargs):
    """Text-only facade used by source/schema clients; never execute source."""
    status, raw = public_source_bytes(method, url, **kwargs)
    try:
        return status, raw.decode("utf-8")
    except UnicodeError:
        raise ContractError("public source is not valid UTF-8 text") from None


def _get(fetch, url, accept="application/vnd.github+json"):
    _url(url)
    try:
        status, text = fetch("GET", url, timeout=30,
                             headers={"User-Agent": "cpa2sub2api-source-contract", "Accept": accept})
    except ContractError:
        raise
    except Exception:
        raise ContractError("public source request failed") from None
    if status != 200 or not isinstance(text, str) or not text.strip():
        raise ContractError("public source unavailable (HTTP %s)" % status)
    try:
        raw = text.encode("utf-8")
    except UnicodeError:
        raise ContractError("public source is not valid UTF-8 text") from None
    if len(raw) > _source_read_limit(url):
        raise ContractError("public source exceeds the read limit")
    return text


class _ReleasePageMetadata(HTMLParser):
    """Read the canonical release URL from GitHub's public release page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "meta":
            return
        values = {str(key).lower(): value for key, value in attrs}
        if str(values.get("property") or "").lower() == "og:url":
            value = values.get("content")
            if isinstance(value, str):
                self.urls.append(value.strip())


def _release_page_tag(source, fetch):
    """Resolve a release tag from GitHub's web page after API throttling."""
    html = _get(fetch, "https://github.com/" + source["repo"] + "/releases/latest", "text/html")
    page = _ReleasePageMetadata()
    try:
        page.feed(html)
        page.close()
    except Exception:
        raise ContractError("official latest release page is invalid") from None
    if len(page.urls) != 1:
        raise ContractError("official latest release page has ambiguous metadata")
    page_url = page.urls[0]
    if page_url.startswith("/") and not page_url.startswith("//"):
        page_url = "https://github.com" + page_url
    try:
        parsed = urllib.parse.urlsplit(page_url)
        parts = [urllib.parse.unquote(part, errors="strict") for part in parsed.path.split("/")]
    except (UnicodeError, ValueError):
        raise ContractError("official latest release page URL is invalid") from None
    if (parsed.scheme != "https" or parsed.netloc.lower() != "github.com"
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or len(parts) != 6 or parts[0] != ""
            or parts[1].casefold() != source["repo"].split("/", 1)[0].casefold()
            or parts[2].casefold() != source["repo"].split("/", 1)[1].casefold()
            or parts[3:5] != ["releases", "tag"]):
        raise ContractError("official latest release page points outside the requested repository")
    tag = parts[5]
    if not re.fullmatch(r"[A-Za-z0-9_.+-]{1,160}", tag):
        raise ContractError("latest release tag is invalid")
    return tag


def _json(text):
    try:
        def reject_constant(value):
            raise ValueError("non-finite JSON number")
        def unique_object(pairs):
            item = {}
            for key, value in pairs:
                if key in item:
                    raise ValueError("duplicate JSON object key")
                item[key] = value
            return item
        value = json.loads(text, parse_constant=reject_constant, object_pairs_hook=unique_object)
    except (ValueError, TypeError):
        raise ContractError("invalid authoritative JSON source") from None
    if not isinstance(value, dict):
        raise ContractError("authoritative JSON source must be an object")
    return value


def _spec(kind, source):
    if kind not in DEFAULT_SOURCES or not isinstance(source, dict):
        raise ContractError("unsupported source adapter")
    repo = source.get("repo")
    if isinstance(repo, str) and repo.startswith("https://github.com/"):
        repo = repo.removeprefix("https://github.com/").removesuffix(".git").rstrip("/")
    if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ContractError("repository must identify a public GitHub owner/project")
    ref = source.get("ref", "HEAD")
    if not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9_./+-]{1,160}", ref) or ".." in ref:
        raise ContractError("invalid upstream revision selector")
    files = source.get("files")
    documents = source.get("documents", {})
    if (not isinstance(files, list) or not files or not all(isinstance(p, str) for p in files)
            or len(set(files)) != len(files) or not isinstance(documents, dict)):
        raise ContractError("source file selectors are missing or duplicated")
    for path in files + list(documents):
        if (not isinstance(path, str) or not path or "\\" in path or ":" in path or path.startswith("/")
                or not re.fullmatch(r"[A-Za-z0-9_./+@-]{1,512}", path)
                or any(part in ("", ".", "..") for part in path.split("/"))):
            raise ContractError("unsafe source file selector")
    for url in documents.values():
        _url(url)
        if urllib.parse.urlsplit(url).hostname != "code.claude.com":
            raise ContractError("unsupported documentation authority")
    metadata = source.get("metadata_files", [])
    if (not isinstance(metadata, list) or not all(isinstance(p, str) for p in metadata)
            or len(set(metadata)) != len(metadata) or not set(metadata).issubset(files)):
        raise ContractError("invalid metadata-only source selectors")
    return dict(source, repo=repo, ref=ref, files=list(files), documents=dict(documents), metadata_files=list(metadata))


def _smart_git_revision(source, fetch):
    """Resolve fresh refs by official bounded HTTPS Git discovery, without git."""
    raw = _get(fetch, "https://github.com/" + source["repo"] + ".git/info/refs?service=git-upload-pack").encode("utf-8")
    packets, offset = [], 0
    while offset < len(raw):
        prefix = raw[offset:offset + 4]
        if len(prefix) != 4 or not re.fullmatch(b"[0-9a-fA-F]{4}", prefix):
            raise ContractError("invalid official Git ref packet length")
        size = int(prefix, 16)
        offset += 4
        if size == 0:
            packets.append(None)
            continue
        if size < 4 or offset + size - 4 > len(raw):
            raise ContractError("truncated official Git ref packet")
        packets.append(raw[offset:offset + size - 4])
        offset += size - 4
    if (len(packets) < 4 or packets[0] != b"# service=git-upload-pack\n"
            or packets[1] is not None or packets[-1] is not None):
        raise ContractError("unsupported official Git ref advertisement")
    refs, head_symref = {}, None
    for index, packet in enumerate(packets[2:-1]):
        if packet is None or not packet.endswith(b"\n"):
            raise ContractError("invalid official Git ref record")
        record = packet[:-1].decode("utf-8")
        if "\0" in record:
            if index != 0 or record.count("\0") != 1:
                raise ContractError("invalid official Git ref capabilities")
            record, capabilities = record.split("\0", 1)
            symrefs = [item[len("symref=HEAD:"):] for item in capabilities.split() if item.startswith("symref=HEAD:")]
            if len(symrefs) != 1:
                raise ContractError("official Git HEAD symbolic ref is unavailable")
            head_symref = symrefs[0]
        parts = record.split(" ", 1)
        if (len(parts) != 2 or not re.fullmatch(r"[0-9a-f]{40}", parts[0])
                or not re.fullmatch(r"[^\x00-\x20\x7f]+", parts[1]) or parts[1] in refs):
            raise ContractError("invalid or duplicate official Git ref")
        refs[parts[1]] = parts[0]
    requested = source["ref"]
    if requested == "HEAD":
        sha = refs.get("HEAD")
        if not head_symref or not sha or refs.get(head_symref) != sha:
            raise ContractError("official Git HEAD and symbolic ref disagree")
    else:
        if re.fullmatch(r"[0-9a-f]{40}", requested):
            possible = {requested} if requested in refs.values() else set()
        else:
            names = [requested] if requested.startswith("refs/") else ["refs/heads/" + requested, "refs/tags/" + requested]
            possible = {refs.get(name + "^{}", refs[name]) for name in names if name in refs}
        if len(possible) != 1:
            raise ContractError("official Git requested ref is missing or ambiguous")
        sha = possible.pop()
    if sha == "0" * 40:
        raise ContractError("official Git ref did not resolve to a commit")
    return {"repo": source["repo"], "ref": requested, "commit": sha,
            "commit_date_utc": None, "revision_transport": "official_smart_git_get"}


def resolve_revision(source, fetch=public_source_http):
    """Resolve the requested branch/tag to one commit before reading any file."""
    published_release = source.get("ref") == "latest"
    if published_release:
        # "latest" means the current published release when one exists.  Keep
        # HEAD as the fallback for repositories that do not publish releases.
        try:
            release = _json(_get(
                fetch, "https://api.github.com/repos/" + source["repo"] + "/releases/latest"))
            tag = str(release.get("tag_name") or "").strip()
            if not tag or not re.fullmatch(r"[A-Za-z0-9_.+-]{1,160}", tag):
                raise ContractError("latest release tag is invalid")
            source = dict(source, ref=tag)
        except ContractError as error:
            message = str(error)
            if message == "public source unavailable (HTTP 404)":
                source = dict(source, ref="HEAD")
                published_release = False
            elif message in ("public source unavailable (HTTP 403)",
                             "public source unavailable (HTTP 429)",
                             "public source request failed"):
                source = dict(source, ref=_release_page_tag(source, fetch))
            else:
                raise
    requested = source["ref"]
    # Resolve published releases in the tag namespace even if a namesake branch exists.
    lookup_ref = "refs/tags/" + requested if published_release else requested
    pinned = re.fullmatch(r"[0-9a-fA-F]{40}", lookup_ref)
    if pinned and lookup_ref == "0" * 40:
        raise ContractError("official revision cannot be the null object")
    try:
        text = _get(fetch, "https://api.github.com/repos/" + source["repo"] + "/commits/" + urllib.parse.quote(lookup_ref, safe=""))
    except ContractError as error:
        head_rejected = source["ref"] == "HEAD" and str(error) == "public source unavailable (HTTP 422)"
        if not head_rejected and str(error) not in ("public source unavailable (HTTP 403)", "public source unavailable (HTTP 429)", "public source request failed"):
            raise
        if pinned:
            # A pinned release can disappear from advertised refs as a branch
            # advances. Verify its exact public object and tree, never a new HEAD.
            if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", source["repo"]) or ".." in source["repo"]:
                raise ContractError("invalid official repository for pinned revision")
            revision = {"repo": source["repo"], "ref": requested, "commit": lookup_ref.lower(),
                        "commit_date_utc": None, "revision_transport": "official_git_tree"}
            _public_git_tree(source, revision)
            return revision
        revision = _smart_git_revision(dict(source, ref=lookup_ref), fetch)
        return dict(revision, ref=requested)
    value = _json(text)
    sha = value.get("sha")
    if (not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha)
            or sha == "0" * 40 or (pinned and sha != lookup_ref.lower())):
        raise ContractError("official revision did not resolve to a commit SHA")
    commit = value.get("commit")
    if not isinstance(commit, dict) or not isinstance(commit.get("committer"), dict):
        raise ContractError("official commit metadata is invalid")
    stamp = commit["committer"].get("date")
    try:
        if not isinstance(stamp, str) or not stamp.endswith("Z"):
            raise ValueError
        dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        raise ContractError("official commit date is invalid") from None
    return {"repo": source["repo"], "ref": source["ref"], "commit": sha, "commit_date_utc": stamp}


def git_blob_digest(raw):
    """Git blob identity covers the exact UTF-8 bytes, including line endings."""
    return hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()


def _public_git_tree(source, revision):
    """Read public Git objects when anonymous API metadata is rate-limited.

    No checkout, hook, submodule, credential helper or upstream build is run.
    A bare temporary object store is only a transport for hash-verified trees.
    """
    binary = shutil.which("git")
    commit = revision.get("commit")
    if not binary or not re.fullmatch(r"[0-9a-f]{40}", str(commit)):
        raise ContractError("complete public source needs Git when API metadata is rate-limited")
    env = {k:v for k,v in os.environ.items() if not k.startswith("GIT_CONFIG_")
           and k.upper() not in ("HTTP_PROXY","HTTPS_PROXY","ALL_PROXY","GIT_ASKPASS","SSH_ASKPASS")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    with tempfile.TemporaryDirectory(prefix="cpa2sub2api-public-tree-") as temporary:
        root = Path(temporary).resolve()
        def git(*args):
            command=[binary,"-c","credential.helper=","-c","core.hooksPath="+str(root/"no-hooks"),
                     "-c","gc.auto=0","-c","maintenance.auto=false",
                     "-c","fetch.fsckObjects=true","-c","transfer.fsckObjects=true",*args]
            try:
                process=subprocess.run(command,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                    timeout=120,shell=False,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            except (OSError,subprocess.TimeoutExpired):
                raise ContractError("bounded public Git tree transport failed") from None
            if process.returncode:
                raise ContractError("public Git tree transport failed (exit %s)"%process.returncode)
            return process.stdout
        git("init","--bare",str(root))
        git("-C",str(root),"fetch","--no-tags","--depth=1","--filter=blob:none",
            "https://github.com/"+source["repo"]+".git",commit)
        raw=git("-C",str(root),"cat-file","commit",commit)
        if hashlib.sha1(b"commit "+str(len(raw)).encode("ascii")+b"\0"+raw).hexdigest()!=commit:
            raise ContractError("public Git commit object identity mismatch")
        tree_line=raw.split(b"\n",1)[0]
        if not re.fullmatch(b"tree [0-9a-f]{40}",tree_line):
            raise ContractError("public Git commit lacks its root tree")
        tree_sha=tree_line[5:].decode("ascii")
        entries={}
        for record in git("-C",str(root),"ls-tree","-r","-z","--full-tree",commit).split(b"\0"):
            if not record:continue
            descriptor,separator,path=record.partition(b"\t")
            parts=descriptor.split()
            if not separator or len(parts)!=3:
                raise ContractError("public Git tree entry is malformed")
            path=path.decode("utf-8")
            if not _safe_repository_path(path) or path in entries:
                raise ContractError("public Git tree path is unsafe or duplicated")
            mode,typ,sha=(p.decode("ascii") for p in parts)
            if not re.fullmatch(r"[0-9a-f]{40}",sha):raise ContractError("public Git tree blob identity invalid")
            entries[path]={"path":path,"mode":mode,"type":typ,"sha":sha}
        return entries,tree_sha


def fetch_git_blobs(source, revision, fetch):
    """Read public Git object metadata, never a checkout or downloaded program.

    Large or truncated recursive trees fall back to bounded directory reads.
    Symlinks/submodules cannot masquerade as selected source files.
    """
    prefix = "https://api.github.com/repos/" + source["repo"] + "/git/trees/"
    def tree(sha, recursive=False):
        value = _json(_get(fetch, prefix + sha + ("?recursive=1" if recursive else "")))
        if (not re.fullmatch(r"[0-9a-f]{40}", str(value.get("sha", "")))
                or not isinstance(value.get("tree"), list) or type(value.get("truncated")) is not bool):
            raise ContractError("invalid public Git tree metadata")
        entries = {}
        for entry in value["tree"]:
            if (not isinstance(entry, dict) or not isinstance(entry.get("path"), str)
                    or entry["path"] in entries or not re.fullmatch(r"[0-9a-f]{40}", str(entry.get("sha", "")))):
                raise ContractError("invalid or duplicate public Git tree entry")
            entries[entry["path"]] = entry
        return entries, value["truncated"]
    try:
        entries, truncated = tree(revision["commit"], recursive=True)
    except ContractError as error:
        if fetch is public_source_http and str(error) in ("public source unavailable (HTTP 403)","public source unavailable (HTTP 429)"):
            entries,_=_public_git_tree(source,revision)
            truncated=False
        elif str(error) != "public source exceeds the read limit":
            raise
        else:
            entries, truncated = {}, True
    if truncated:
        root, cut = tree(revision["commit"])
        if cut:
            raise ContractError("public Git directory metadata is truncated")
        directories = {"": root}
        selected = {}
        for path in source["files"]:
            directory = ""
            parts = path.split("/")
            for part in parts[:-1]:
                current = directories[directory].get(part, {})
                if current.get("type") != "tree" or current.get("mode") != "040000":
                    raise ContractError("selected Git source directory is missing: " + path)
                directory = directory + ("/" if directory else "") + part
                if directory not in directories:
                    listing, cut = tree(current["sha"])
                    if cut:
                        raise ContractError("public Git directory metadata is truncated")
                    directories[directory] = listing
            selected[path] = directories[directory].get(parts[-1], {})
    else:
        selected = {path: entries.get(path, {}) for path in source["files"]}
    blobs = {}
    for path, entry in selected.items():
        if entry.get("type") != "blob" or entry.get("mode") != "100644":
            raise ContractError("selected Git source is missing or is not a regular file: " + path)
        blobs[path] = entry["sha"]
    return blobs


def _mask_comments(text):
    # Preserve literals and newlines. An unsupported construct is not executed.
    pattern = r'"(?:\\.|[^"\\])*"|`[^`]*`|\'(?:\\.|[^\'\\])*\'|//[^\n]*|/\*.*?\*/'
    return re.sub(pattern, lambda m: re.sub(r"[^\n]", " ", m.group()) if m.group().startswith(("//", "/*")) else m.group(), text, flags=re.S)


def _brace_body(text, start):
    """Brace scanner which respects Go strings, raw strings and comments."""
    cleaned = _mask_comments(text)
    token = re.compile(r'"(?:\\.|[^"\\])*"|`[^`]*`|\'(?:\\.|[^\'\\])*\'|[{}]', re.S)
    depth = 0
    for match in token.finditer(cleaned, start):
        if match.group() == "{":
            depth += 1
        elif match.group() == "}":
            depth -= 1
            if depth == 0:
                return cleaned[start + 1:match.start()]
    raise ContractError("unbalanced authoritative source structure")


def go_structs(texts, preferred_tag="yaml"):
    """Extract tagged named structs/aliases; unknown tagged declarations fail."""
    result, aliases = {}, {}
    for text in texts.values():
        if not isinstance(text, str):
            raise ContractError("source text is missing")
        clean = _mask_comments(text)
        package = re.search(r"^package\s+(\w+)", clean, re.M)
        prefix = "" if not package or package.group(1) in ("config", "admin", "service") else package.group(1) + "."
        for match in re.finditer(r"\btype\s+(\w+)\s*=\s*([\w.]+)", clean):
            aliases[prefix + match.group(1)] = prefix + match.group(2) if "." not in match.group(2) else match.group(2)
        for match in re.finditer(r"\btype\s+(\w+)\s+struct\s*\{", clean):
            body = _brace_body(clean, match.end() - 1)
            fields = {}
            for line in body.splitlines():
                if "`" not in line:
                    continue
                item = re.fullmatch(r"\s*(\w+)(?:\s+([^`]+?))?\s*`([^`]+)`\s*", line)
                if item is None:
                    raise ContractError("unsupported tagged Go declaration in " + match.group(1))
                tags = dict(re.findall(r'(\w+):"([^"\n]*)"', item.group(3)))
                raw_tag = tags.get(preferred_tag, tags.get("json", ""))
                name = raw_tag.split(",", 1)[0]
                if name == "-" or not raw_tag:
                    continue
                typ = re.sub(r"\s+", " ", (item.group(2) or item.group(1)).strip())
                if prefix and "." not in typ and re.fullmatch(r"(?:\*|\[\])*[A-Z]\w*", typ):
                    typ = re.sub(r"([A-Z]\w*)$", lambda m: prefix + m.group(), typ)
                if not name and "inline" not in raw_tag.split(","):
                    raise ContractError("unsupported unnamed tagged Go field")
                key = name or "@inline:" + typ
                if key in fields:
                    raise ContractError("duplicate authoritative struct field")
                fields[key] = {"type": typ, "binding": tags.get("binding", ""), "source_field": item.group(1)}
            full_name = prefix + match.group(1)
            if full_name in result and result[full_name] != fields:
                raise ContractError("ambiguous authoritative struct name")
            result[full_name] = fields
    for alias in aliases:
        target, seen = aliases[alias], {alias}
        while target in aliases and target not in seen:
            seen.add(target)
            target = aliases[target]
        if target in result:
            result[alias] = copy.deepcopy(result[target])
    for fields in result.values():
        for name in list(fields):
            if name.startswith("@inline:"):
                typ = fields.pop(name)["type"]
                if typ not in result:
                    raise ContractError("unresolved embedded authoritative struct " + typ)
                overlap = set(fields).intersection(result[typ])
                if overlap:
                    raise ContractError("ambiguous embedded authoritative struct fields")
                fields.update(copy.deepcopy(result[typ]))
    return result


def _struct_field_paths(structs, name, prefix="", seen=()):
    if name not in structs:
        raise ContractError("required authoritative struct is missing: " + name)
    result = {}
    for key, definition in structs[name].items():
        path = prefix + key
        result[path] = definition["type"]
        child = re.sub(r"^(?:\[\]|\*)+", "", definition["type"])
        if child in structs and child not in seen:
            result.update(_struct_field_paths(structs, child, path + ("[]." if definition["type"].startswith("[]") else "."), seen + (name,)))
    return result


def _pairs(text, marker):
    match = re.search(r"\b" + re.escape(marker) + r"\s*(?::=|=)\s*\[\]configPath\s*\{", _mask_comments(text))
    if not match:
        raise ContractError("required canonical layout selector is missing: " + marker)
    body = _brace_body(text, match.end() - 1)
    pairs = re.findall(r'\{\s*"([^"\n]+)"\s*,\s*"([^"\n]+)"\s*\}', body)
    if not pairs:
        raise ContractError("canonical layout selector could not be parsed: " + marker)
    return dict(pairs)


def _map_keys(text, marker):
    match = re.search(r"\b" + re.escape(marker) + r"\s*=\s*map\[string\](?:bool|struct\{\})\s*\{", _mask_comments(text))
    if not match:
        raise ContractError("required authoritative map is missing: " + marker)
    keys = re.findall(r'"([^"\n]+)"\s*:', _brace_body(text, match.end() - 1))
    if not keys:
        raise ContractError("authoritative map could not be parsed: " + marker)
    return sorted(set(keys))


def _literals(text):
    values = {}
    for key, raw in re.findall(r'^\s*(\w+)\s*(?:[\w.]+\s*)?=\s*("(?:\\.|[^"\\])*"|\d+)\s*$', _mask_comments(text), re.M):
        values[key] = json.loads(raw)
    return values


def _codex_plan_embedding(definitions):
    clean = _mask_comments(definitions)
    matches = list(re.finditer(r"\btype\s+staticModelsJSON\s+struct\s*\{", clean))
    if not matches:
        return None
    if len(matches) != 1:
        raise ContractError("CPA model catalogue schema is ambiguous")
    body = _brace_body(clean, matches[0].end() - 1)
    embedded = []
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped or "`" in line:
            continue
        embedded.append(stripped)
    if not embedded:
        return None
    if len(embedded) != 1:
        raise ContractError("CPA model catalogue embedding is ambiguous")
    match = re.fullmatch(r"(?:[A-Za-z_]\w*\.)?CodexPlans\s*\[(.+)\]\s*", embedded[0])
    if match is None:
        raise ContractError("CPA model catalogue embedding is unrecognized")
    arguments, depth, start = [], 0, 0
    for index, char in enumerate(match.group(1)):
        if char in "[(":
            depth += 1
        elif char in "])":
            depth -= 1
            if depth < 0:
                raise ContractError("CPA model catalogue embedding is malformed")
        elif char == "," and depth == 0:
            arguments.append(match.group(1)[start:index].strip())
            start = index + 1
    arguments.append(match.group(1)[start:].strip())
    if len(arguments) != 2 or any(not argument for argument in arguments):
        raise ContractError("CPA model catalogue embedding is malformed")
    return True


def _codex_plan_fields(texts):
    candidates = []
    for path, text in texts.items():
        clean = _mask_comments(text)
        for match in re.finditer(r"\btype\s+CodexPlans\b[^{}]*?struct\s*\{", clean):
            body = _brace_body(clean, match.end() - 1)
            fields = {}
            for line in body.splitlines():
                if not line.strip():
                    continue
                if "`" not in line:
                    raise ContractError("CPA CodexPlans field without a JSON tag")
                item = re.fullmatch(r"\s*(\w+)(?:\s+([^`]+?))?\s*`([^`]+)`\s*", line)
                if item is None:
                    raise ContractError("unsupported CPA CodexPlans field declaration")
                tags = dict(re.findall(r'(\w+):"([^"\n]*)"', item.group(3)))
                raw_tag = tags.get("json", "")
                name = raw_tag.split(",", 1)[0]
                if not raw_tag or not name or name == "-":
                    raise ContractError("CPA CodexPlans field lacks a JSON name")
                if item.group(1) in fields or name in fields.values():
                    raise ContractError("ambiguous CPA CodexPlans field")
                fields[item.group(1)] = name
            candidates.append((path, fields))
    if len(candidates) != 1 or not candidates[0][1]:
        raise ContractError("CPA CodexPlans schema is missing or ambiguous")
    return candidates[0]


def derive_model_catalog(texts, families):
    definitions_path = "internal/registry/model_definitions.go"
    data_path = "internal/registry/models/models.json"
    updater_path = "internal/registry/model_updater.go"
    definitions = texts[definitions_path]
    if not re.search(r"^//go:embed\s+models/models\.json\s*$", texts[updater_path], re.M):
        raise ContractError("CPA embedded model catalogue binding changed")
    schema = go_structs({definitions_path: definitions}, preferred_tag="json").get("registry.staticModelsJSON")
    if schema is None:
        raise ContractError("CPA model catalogue schema is unavailable")
    embedded = _codex_plan_embedding(definitions)
    if not schema and not embedded:
        raise ContractError("CPA model catalogue schema is unavailable")
    groups = _json(texts[data_path])
    for group, entries in groups.items():
        if not isinstance(entries, list):
            raise ContractError("CPA model catalogue group must be an array")
        seen = set()
        for entry in entries:
            if (not isinstance(entry, dict) or not isinstance(entry.get("id"), str)
                    or not entry["id"].strip() or entry["id"] != entry["id"].strip()):
                raise ContractError("CPA model catalogue identity is invalid")
            if entry["id"] in seen:
                raise ContractError("duplicate CPA model catalogue identity: " + group)
            seen.add(entry["id"])
    fields = {}
    source_files = [definitions_path, data_path, updater_path]
    def add_fields(values, source_path=None):
        for source_field, json_name in values.items():
            if source_field in fields or json_name in fields.values():
                raise ContractError("ambiguous CPA model catalogue field")
            fields[source_field] = json_name
        if source_path is not None:
            source_files.append(source_path)
    add_fields({value["source_field"]: key for key, value in schema.items()})
    if embedded:
        codex_path, plan_fields = _codex_plan_fields(texts)
        add_fields(plan_fields, codex_path)
    getters = {}
    clean = _mask_comments(definitions)
    for match in re.finditer(r"func\s+(Get\w+Models)\([^)]*\)\s*\[\]\*ModelInfo\s*\{", clean):
        body = _brace_body(clean, match.end() - 1)
        referenced = re.findall(r"getModels\(\)\.(\w+)", body)
        if len(referenced) == 1 and referenced[0] in fields:
            getters[match.group(1)] = fields[referenced[0]]
    match = re.search(r"func\s+GetStaticModelDefinitionsByChannel\([^)]*\)\s*\[\]\*ModelInfo\s*\{", clean)
    if not match:
        raise ContractError("CPA model catalogue channel selector is unavailable")
    channels = {}
    selector = _brace_body(clean, match.end() - 1)
    if re.sub(r"\s+", "", selector) == "returncloneModelInfos(staticModelDefinitionsByChannel(strings.ToLower(strings.TrimSpace(channel))))":
        implementation = _go_function_body(clean, "staticModelDefinitionsByChannel")
        switch = re.fullmatch(r"\s*data\s*:=\s*getModels\(\)\s*;?\s*"
            r"if\s+data\s*==\s*nil\s*\{\s*data\s*=\s*&staticModelsJSON\{\}\s*\}\s*;?\s*"
            r"switch\s+channel\s*\{(.*)\}\s*", implementation, re.S)
        if not switch:
            raise ContractError("CPA model catalogue data selector is unavailable")
        branches = re.split(r'\bcase\s+((?:"[^"\\]+"\s*,\s*)*"[^"\\]+")\s*:', switch.group(1))
        if branches[0].strip() or len(branches) == 1:
            raise ContractError("CPA model catalogue channel labels are unavailable")
        for labels, branch in zip(branches[1::2], branches[2::2]):
            expression = re.sub(r"\bdefault\s*:\s*return\s+nil\s*;?\s*$", "", branch).strip().rstrip(";")
            if re.fullmatch(r"return\s+devinModelDefinitions\(\)", expression):
                continue
            direct = re.fullmatch(r"return\s+data\.(\w+)", expression)
            builtins = re.fullmatch(r"return\s+With(?:Codex|XAI)Builtins\(data\.(\w+)\)", expression)
            field = direct or builtins
            getter = re.fullmatch(r"return\s+(Get\w+Models)\(\)", expression)
            getter_field = getters.get(getter.group(1)) if getter else None
            if field and field.group(1) in fields:
                source_field = fields[field.group(1)]
            elif getter_field:
                source_field = getter_field
            else:
                raise ContractError("CPA model catalogue channel binding is unavailable")
            for label in re.findall(r'"([^"\\]+)"', labels):
                channels[label] = source_field
    else:
        for labels, getter in re.findall(r"\bcase\s+([^:]+):\s*return\s+(Get\w+Models)\(\)", selector):
            if getter in getters:
                for label in re.findall(r'"([^"\\]+)"', labels):
                    channels[label] = getters[getter]
    if not channels:
        raise ContractError("CPA model catalogue channel bindings are unavailable")
    catalogue = {}
    for section, channel in families.items():
        group = channels.get(channel)
        if group is not None:
            if group not in groups:
                raise ContractError("CPA selected model catalogue group is missing: " + group)
            catalogue[section] = [{"name": item["id"]} for item in groups[group]]
    return catalogue, {"source_files": source_files, "channels": channels,
        "scope": "reviewed embedded catalogue at the selected CPA source revision; runtime remote catalogue and account access are independent",
        "provider_access_verified": False, "remote_runtime_catalog_verified": False, "includes_runtime_added_builtins": False}


def _go_function_body(text, name):
    clean = _mask_comments(text)
    match = re.search(r"\bfunc(?:\s+\([^)]*\))?\s+" + re.escape(name) + r"\s*\(", clean)
    if not match:
        raise ContractError("source function is unavailable: " + name)
    start = clean.find("{", match.end())
    if start < 0:
        raise ContractError("source function body is unavailable: " + name)
    return _brace_body(clean, start)


def derive_model_prefix(texts, structs, field_aliases, aliases):
    """Parse the source prefix algorithm for account conversion callers."""
    definitions = []
    for candidate in ("sdk/cliproxy/modelcatalog/publication/routes.go",
                      "sdk/cliproxy/service_models.go"):
        source = texts.get(candidate)
        if not isinstance(source, str):
            continue
        clean = _mask_comments(source)
        for function in ("ApplyModelPrefixes", "applyModelPrefixes"):
            if re.search(r"\bfunc(?:\s+\([^)]*\))?\s+" + function + r"\s*\(",
                         clean):
                definitions.append((candidate, function))
    if len(definitions) != 1:
        raise ContractError("CPA model prefix function is missing or ambiguous")
    prefix_file, function = definitions[0]
    body = _go_function_body(texts[prefix_file], function)
    compact = re.sub(r"\s+", "", body)
    separator = re.search(r'clone\.ID\s*=\s*trimmedPrefix\s*\+\s*("(?:[^"\\]|\\.)*")\s*\+\s*baseID', body)
    idempotent_prefix = (
        'prefixWithSlash:=trimmedPrefix+"/"' in compact
        and "alreadyPrefixed:=strings.HasPrefix(baseID,prefixWithSlash)" in compact
        and "if!forceModelPrefix||trimmedPrefix==baseID||alreadyPrefixed{addModel(model)}" in compact
        and "ifalreadyPrefixed{continue}" in compact
        and "clone.ID=prefixWithSlash+baseID" in compact)
    required_prefix = ("trimmedPrefix:=strings.TrimSpace(prefix)",
                       'iftrimmedPrefix==""||len(models)==0{returnmodels}',
                       "if_,exists:=seen[id];exists{return}", "seen[id]=struct{}{}",
                       "out=append(out,model)")
    legacy_prefix = separator and "if!forceModelPrefix||trimmedPrefix==baseID{addModel(model)}" in compact
    # OAuth namespace IDs can reserve routes. Plain aliases in configured API-key
    # models do not set SourceModelID and keep the original first-winner order.
    reserved_separator = re.search(
        r'prefixedID\s*:=\s*trimmedPrefix\s*\+\s*("(?:[^"\\]|\\.)*")\s*\+\s*baseID\s*;?\s*'
        r'if\s+_,\s*exists\s*:=\s*explicitNames\[prefixedID\];\s*exists\s*\{\s*continue\s*\}\s*;?\s*'
        r'clone\s*:=\s*(?:cloneModelInfoForCatalogRoute|registry\.CloneModelInfo)\(model\)'
        r'\s*;?\s*clone\.ID\s*=\s*prefixedID\b', body)
    reserves_source_ids = bool(reserved_separator and
        ('explicitNames:=make(map[string]struct{})if!forceModelPrefix{for_,model:=rangemodels{'
         'ifmodel!=nil&&model.SourceModelID!=""{explicitNames[strings.TrimSpace(model.ID)]=struct{}{}}}}') in compact
        and "if!forceModelPrefix||trimmedPrefix==baseID{addModel(model)}" in compact)
    adds_clone = "addModel(&clone)" in compact or "addModel(clone)" in compact
    if (not (legacy_prefix or idempotent_prefix or reserves_source_ids)
            or not adds_clone
            or any(item not in compact for item in required_prefix)):
        raise ContractError("CPA model prefix algorithm is not recognized")
    separator = "/" if idempotent_prefix else json.loads((reserved_separator if reserves_source_ids else separator).group(1))
    force_fields = [field for field, value in structs.get("Config", {}).items()
                    if value.get("source_field") == "ForceModelPrefix" and value.get("type") == "bool"]
    if len(force_fields) != 1 or not separator:
        raise ContractError("CPA force model prefix source field is unavailable")
    force_field = force_fields[0]
    prefix = {"separator": separator, "retain_unprefixed_if_prefix_equals_model": True,
              "deduplicate": "first", "trim_prefix": True, "legacy_force_field": force_field,
              "canonical_force_path": aliases.get(force_field, field_aliases.get(force_field)),
              "verified": True, "source_file": prefix_file}
    if idempotent_prefix:
        prefix["preserve_already_prefixed"] = True
    if reserves_source_ids:
        prefix["reserve_names_with_source_model_id"] = True
    return prefix


def derive_model_routing(texts, structs, field_aliases, aliases):
    """Parse the reviewed prefix and response-alias algorithms, not model values."""
    prefix = derive_model_prefix(texts, structs, field_aliases, aliases)
    response_files = ["sdk/cliproxy/auth/conductor_models.go", "sdk/cliproxy/auth/conductor_stream.go",
                      "sdk/cliproxy/auth/response_model_rewriter.go"]
    normal = re.sub(r"\s+", "", _go_function_body(texts[response_files[0]], "rewriteForceMappedResponse"))
    stream = re.sub(r"\s+", "", _go_function_body(texts[response_files[1]], "wrapStreamResult"))
    if stream == ("returnm.wrapStreamResultWithCancel(ctx,auth,provider,resultModel,routeModel,headers,"
                  "buffered,remaining,aliasResult,ephemeralResult,opts,executionSeq,nil)"):
        inner_stream = _go_function_body(texts[response_files[1]], "wrapStreamResultWithCancel")
        stream = re.sub(r"\s+", "", inner_stream)
        if stream == ("returnm.wrapStreamResultWithCancelAndAuthResolver(ctx,auth,nil,provider,resultModel,"
                      "routeModel,headers,buffered,remaining,aliasResult,ephemeralResult,opts,executionSeq,"
                      "cancelAttempt)"):
            inner_stream = _go_function_body(texts[response_files[1]], "wrapStreamResultWithCancelAndAuthResolver")
            stream = re.sub(r"\s+", "", inner_stream)
        elif stream == ("returnm.wrapStreamResultWithCancelAndAuthResolver(ctx,auth,nil,provider,resultModel,"
                        "routeModel,headers,buffered,remaining,aliasResult,ephemeralResult,opts,executionSeq,"
                        "time.Time{},cancelAttempt)"):
            inner_stream = _go_function_body(texts[response_files[1]], "wrapStreamResultWithCancelAndAuthResolver")
            stream = re.sub(r"\s+", "", inner_stream)
    rewrite_source = texts[response_files[2]]
    rewrite = re.sub(r"\s+", "", _go_function_body(rewrite_source, "rewriteModelInResponse"))
    rewrite_stream = re.sub(r"\s+", "", _go_function_body(rewrite_source, "rewriteModel"))
    chunks = re.sub(r"\s+", "", _go_function_body(rewrite_source, "RewriteChunk"))
    paths_match = re.search(r"var\s+modelFieldPaths\s*=\s*\[(\.\.\.)?\]string\s*\{", _mask_comments(rewrite_source))
    paths = re.findall(r'"([^"\\]*)"', _brace_body(_mask_comments(rewrite_source), paths_match.end() - 1)) if paths_match else []
    list_access = "modelFieldPaths[:]" if paths_match and paths_match.group(1) else "modelFieldPaths"
    json_markers = ("data," + list_access + "...)", "range modelFieldPaths".replace(" ", ""),
                    "results[i].Exists()", "doc.Set(path,targetModel)")
    if (not paths or len(set(paths)) != len(paths)
            or any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*(?:\.[A-Za-z][A-Za-z0-9]*)*", path) for path in paths)
            or 'ifresp==nil||!aliasResult.ForceMapping||strings.TrimSpace(aliasResult.OriginalAlias)==""{return}' not in normal
            or "resp.Payload=rewriteModelInResponse(resp.Payload,aliasResult.OriginalAlias)" not in normal
            or 'ifaliasResult.ForceMapping&&strings.TrimSpace(aliasResult.OriginalAlias)!=""{rewriter=NewStreamRewriter(StreamRewriteOptions{RewriteModel:aliasResult.OriginalAlias})}' not in stream
            or "rewriteForceMappedStreamChunk(rewriter,chunk.Payload)" not in stream
            or "finishForceMappedStreamChunks(rewriter)" not in stream
            or any(marker not in rewrite or marker not in rewrite_stream for marker in json_markers)
            or "r.rewriteModel(jsonData)" not in chunks):
        raise ContractError("CPA force mapping response algorithm is not recognized")
    flags = {name: field for name, fields in structs.items() for field, info in fields.items()
             if info.get("source_field") == "ForceMapping" and info.get("type") == "bool"}
    if not flags:
        raise ContractError("CPA force mapping source fields are unavailable")
    response = {"response_paths": paths, "flag_fields": flags, "json": True, "sse": True,
                "rewrite_only_when_enabled": True, "target": "client_requested_alias",
                "verified": True, "source_files": response_files}
    return prefix, response


def derive_cpa_credential_roles(texts, structs, sections):
    """Prove credential presence from tagged configuration through Auth to HTTP.

    This is a bounded storage-role proof, not request equivalence. Source
    member, attribute, struct, function and file names are discovered. Missing
    or ambiguous producer/consumer shapes cannot authorize empty-source deletes.
    """
    from source_compatibility import _end
    result = {"verified": False, "by_struct": {}, "source_files": [], "reasons": []}
    inventory, _ = _request_source_inventory(texts)
    modules = {str(Path(path).parent).replace("\\", "/").removeprefix("."): match.group(1)
        for path, text in texts.items() if path.rsplit("/", 1)[-1] == "go.mod"
        and (match := re.search(r"^module\s+(\S+)\s*$", text, re.M))}
    def owner(path):
        directory = str(Path(path).parent).replace("\\", "/")
        candidates = [(root, module) for root, module in modules.items()
                      if not root or directory == root or directory.startswith(root + "/")]
        if not candidates:
            return directory
        root, module = max(candidates, key=lambda pair: len(pair[0]))
        return module + ("/" + directory[len(root):].lstrip("/") if directory != root else "")
    def qualified(path, typ):
        typ = re.sub(r"^(?:\[\]|\*)+", "", typ)
        if "." not in typ:
            return owner(path) + "." + typ
        prefix, name = typ.rsplit(".", 1)
        packages = set()
        for declaration in inventory.get(path, {}).values():
            if declaration["kind"] != "import":
                continue
            tokens = declaration["tokens"]
            for index, token in enumerate(tokens):
                package = _request_literal(token)
                if package is None:
                    continue
                alias = tokens[index - 1] if index and re.fullmatch(r"\w+", tokens[index - 1]) and tokens[index - 1] != "import" else package.rsplit("/", 1)[-1]
                if alias == prefix:
                    packages.add(package)
        return next(iter(packages)) + "." + name if len(packages) == 1 else None
    # Untagged runtime/context members are resolved by actual declared types.
    members, member_paths, aliases, alias_paths, functions = {}, {}, {}, {}, []
    for path, declarations in inventory.items():
        for declaration in declarations.values():
            if declaration["kind"] == "type":
                tokens = declaration["tokens"]
                if len(tokens) > 3 and tokens[2] == "=":
                    aliases[qualified(path, tokens[1])] = qualified(path, "".join(tokens[3:]))
                    alias_paths[qualified(path, tokens[1])] = path
                if tokens[2:4] != ("struct", "{"):
                    continue
                clean = _mask_comments(texts[path])
                match = re.search(r"\btype\s+" + re.escape(declaration["name"]) + r"\s+struct\s*\{", clean)
                body = _brace_body(clean, match.end() - 1)
                fields = {}
                for line in body.splitlines():
                    item = re.match(r"\s*(\w+)\s+([^`]+?)(?:\s*`[^`]*`)?\s*$", line)
                    if item:
                        typ = re.sub(r"\s+", "", item.group(2))
                        fields[item.group(1)] = (typ, qualified(path, typ))
                members[qualified(path, declaration["name"])] = fields
                member_paths[qualified(path, declaration["name"])] = path
            elif declaration["kind"] == "func":
                functions.append(dict(declaration, path=path, directory=owner(path)))
    def resolved(typ):
        seen = set()
        while typ in aliases and typ not in seen:
            seen.add(typ)
            typ = aliases[typ]
        return typ
    def parameters(row):
        header = row["header"]
        cursor = _end(header, 1) + 1 if header[1:2] == ("(",) else 1
        at = cursor + 1
        if header[at:at + 1] != ("(",):
            return {}, len(header)
        stop = _end(header, at)
        text = "".join(header[at + 1:stop])
        # Grouped primitive parameters do not affect object types.
        return {name: resolved(qualified(row["path"], typ)) for name, typ in
                re.findall(r"(?:^|,)(\w+)(\*?[\w.]+|\[\][\w.]+)(?=,|$)", text)}, stop
    def expression_type(expression, env):
        expression = re.sub(r"\s+", "", expression).lstrip("&*")
        expression = re.sub(r"\[[^\]]*\]", "", expression)
        parts = expression.split(".")
        typ = env.get(parts[0])
        for member in parts[1:]:
            definition = members.get(resolved(typ), {}).get(member)
            if definition is None:
                return None
            typ = definition[1]
        return resolved(typ)
    def environment(row):
        env, _ = parameters(row)
        if row.get("receiver_name"):
            env[row["receiver_name"]] = resolved(qualified(row["path"], row["receiver"]))
        body = " ".join(row["body"])
        for _ in range(4):
            for name, expr in re.findall(r"\b(\w+)\s*(?::=|=)\s*(&?\s*\w+(?:\s*\.\s*\w+)*(?:\s*\[[^\]]+\])?)\s*(?=;|\{|\})", body):
                typ = expression_type(expr, env)
                if typ:
                    env[name] = typ
        return env
    # Getter output slots bind attribute reads to their actual typed Auth map.
    getters, used = {}, set()
    for row in functions:
        env = environment(row)
        body = " ".join(row["body"])
        _, stop = parameters(row)
        output = row["header"][stop + 1:]
        names = [token for token in output if re.fullmatch(r"\w+", token) and token != "string"] if output[-2:] == ("string", ")") else []
        for variable, account, member, literal in re.findall(
                r'\b(\w+)\s*(?::=|=)\s*(?:\w+\s*\.\s*\w+\s*\(\s*)?(\w+)\s*\.\s*(\w+)\s*\[\s*("(?:\\.|[^"\\])*")\s*\]', body):
            typ = env.get(account)
            if members.get(typ, {}).get(member, (None,))[0] != "map[string]string":
                continue
            slot = names.index(variable) if variable in names else None
            if slot is None and re.search(r"\breturn\s+" + re.escape(variable) + r"\s*(?:;|\}|$)", body) and output == ("string",):
                slot = 0
            if slot is not None:
                key = (row["directory"], row.get("receiver"), row["name"], slot)
                getters.setdefault(key, set()).add((typ, member, _request_literal(literal), row["path"]))
    sinks = set()
    for row in functions:
        body = " ".join(row["body"])
        for left, receiver, name in re.findall(r"\b((?:\w+\s*,\s*)*\w+)\s*:=\s*(?:(\w+)\s*\.\s*)?(\w+)\s*\(", body):
            variables = re.findall(r"\w+", left)
            for slot, variable in enumerate(variables):
                if variable == "_" or not re.search(r"\.\s*Header\s*\.\s*Set\s*\(\s*\"[^\"]+\"\s*,\s*(?:\"[^\"]*\"\s*\+\s*)?" + re.escape(variable) + r"\s*\)", body):
                    continue
                receiver_type = row.get("receiver") if receiver == row.get("receiver_name") else ""
                matches = getters.get((row["directory"], receiver_type, name, slot), set())
                # Multiple matching declarations cannot self-authorize a slot.
                if len(matches) == 1:
                    typ, member, attribute, path = next(iter(matches))
                    sinks.add((typ, member, attribute))
                    used.update((path, row["path"]))
                    if typ in member_paths:
                        used.add(member_paths[typ])
    candidates = {}
    for row in functions:
        body = " ".join(row["body"])
        env = environment(row)
        for value, account, source_member in re.findall(r"\b(\w+)\s*:=\s*\w+\s*\.\s*\w+\s*\(\s*(\w+)\s*\.\s*(\w+)\s*\)", body):
            typ = env.get(account)
            for bag, literal in re.findall(r'\b(\w+)\s*\[\s*("(?:\\.|[^"\\])*")\s*\]\s*=\s*' + re.escape(value) + r"\b", body):
                for match in re.finditer(r"&?\s*((?:\w+\s*\.\s*)?\w+)\s*\{", body):
                    runtime_type = qualified(row["path"], re.sub(r"\s+", "", match.group(1)))
                    literal_body = _brace_body(body, match.end() - 1)
                    for runtime_member in re.findall(r"\b(\w+)\s*:\s*" + re.escape(bag) + r"\s*(?:,|$)", literal_body):
                        if (runtime_type, runtime_member, _request_literal(literal)) in sinks and typ:
                            candidates.setdefault(typ, set()).add(source_member)
                            used.add(row["path"])
                            used.update(member_paths[value] for value in env.values() if value in member_paths)
    for name, fields in structs.items():
        matches = set()
        for typ, secrets in candidates.items():
            if (resolved(typ).rsplit(".", 1)[-1] == name or any(
                    alias.rsplit(".", 1)[-1] == name and resolved(alias) == resolved(typ) for alias in aliases)):
                matches.update(secrets)
                used.update(path for alias, path in alias_paths.items() if alias.rsplit(".", 1)[-1] == name and resolved(alias) == resolved(typ))
        selected = [field for field, info in fields.items() if info.get("source_field") in matches and info.get("type") == "string"]
        if len(selected) == 1:
            result["by_struct"][name] = selected
    def covered(name, seen=()):
        if name in seen or not isinstance(structs.get(name), dict):
            return False
        if name in result["by_struct"]:
            return True
        children = [info["type"][2:] for info in structs[name].values() if info.get("type", "").startswith("[]") and info["type"][2:] in structs]
        # Containers may also carry model/metadata arrays. Only the traced
        # credential descendants define their credential-record shape.
        return any(covered(child, seen + (name,)) for child in children)
    result["verified"] = bool(sections) and all(covered(item["struct"]) for item in sections.values())
    used.update(path for path in texts if path.rsplit("/", 1)[-1] == "go.mod")
    result["source_files"] = sorted(used)
    result["source_sha256"] = {path: _digest(texts[path].encode("utf8")) for path in sorted(used)}
    if not result["verified"]:
        result["reasons"] = ["cpa_config_auth_http_credential_roles_ambiguous_or_missing"]
    return result


def reviewed_cpa_credential_roles(report):
    """Read a role proof from the exact source snapshot; no fetch or write.

    Callers still establish generation/write authority separately. A role
    proof is a typed document boundary and grants no deletion permission.
    """
    try:
        assert_reviewed(report)
        contract = report["contracts"]["cpa"]
        if contract.get("source_objects_verified") is not True:
            raise ContractError("CPA credential source objects are unverified")
        from native_runtime import _filesystem_path
        cache_root = str(_filesystem_path(report.get("cache_root") or Path(__file__).parent / ".upstream_cache"))
        bound = load_snapshot(cache_root, "cpa", contract["commit"], include_texts=True,
                              reviewed_root=contract.get("root"))
        if not isinstance(bound, tuple) or len(bound) != 2:
            raise ContractError("CPA credential source bytes are unavailable")
        snapshot, texts = bound
        if any(snapshot.get(key) != contract.get(key) for key in ("repo", "commit", "contract_id", "derived")):
            raise ContractError("CPA credential snapshot identity changed")
        result = derive_cpa_credential_roles(texts, snapshot["derived"]["structs"], snapshot["derived"]["managed_sections"])
        result["source_contract_id"] = contract["contract_id"]
        result["proof_sha256"] = _digest(_canonical(result))
        return result
    except (KeyError, TypeError, AttributeError):
        raise ContractError("CPA credential source role is unavailable") from None


def _go_string_equality_literals(tokens, variable):
    tokens = _go_strip_outer_parentheses(tokens)
    if not tokens:
        return None
    values = []
    for part in _go_split_tokens(tokens, "||"):
        part = _go_strip_outer_parentheses(part)
        if len(part) != 3 or part[0] != variable or part[1] != "==":
            return None
        value = _request_literal(part[2])
        if not isinstance(value, str) or not value:
            return None
        values.append(value)
    return values


def _go_provider_field_rule(tokens, provider_variable, field_variable):
    parts = _go_split_tokens(_go_strip_outer_parentheses(tokens), "&&")
    if len(parts) != 2:
        return None
    providers = _go_string_equality_literals(parts[0], provider_variable)
    fields = _go_string_equality_literals(parts[1], field_variable)
    if providers is not None and fields is not None:
        return providers, fields
    fields = _go_string_equality_literals(parts[0], field_variable)
    providers = _go_string_equality_literals(parts[1], provider_variable)
    if providers is not None and fields is not None:
        return providers, fields
    return None


def _derive_provider_group_fields(layout, families, sections):
    from native_option_roles import _parameters
    from source_compatibility import _end
    if not re.search(r"\bfunc\s+IsAllowedV8GroupField\s*\(", _mask_comments(layout)):
        return {}
    try:
        rows = _request_go_declarations(layout)
    except Exception as error:
        raise ContractError("CPA V8 group field function is not parsable") from error
    functions = [row for row in rows.values()
                 if row["kind"] == "func" and not row["receiver"]
                 and row["name"] == "IsAllowedV8GroupField"]
    if len(functions) != 1:
        raise ContractError("CPA V8 group field function is missing or ambiguous")
    parameters = _parameters(functions[0])
    if len(parameters) != 2 or any(typ != "string" for _name, typ in parameters):
        raise ContractError("CPA V8 group field function signature changed")
    provider_variable, field_variable = parameters[0][0], parameters[1][0]
    statements = [part for part in _go_split_tokens(functions[0]["body"], ";") if part]
    if not statements:
        raise ContractError("CPA V8 group field function is empty")
    mapping, saw_return = {}, False
    def add_rule(rule):
        providers, fields = rule
        for provider in providers:
            mapping.setdefault(provider, set()).update(fields)
    for index, statement in enumerate(statements):
        if statement[0] == "if":
            cursor = 1
            while cursor < len(statement) and statement[cursor] != "{":
                if statement[cursor] in ("(", "["):
                    cursor = _end(statement, cursor)
                cursor += 1
            if cursor >= len(statement):
                raise ContractError("CPA V8 group field condition is malformed")
            end = _end(statement, cursor)
            if end != len(statement) - 1:
                raise ContractError("CPA V8 group field branch has unsupported syntax")
            block = statement[cursor + 1:end]
            if block[-1:] == (";",):
                block = block[:-1]
            if block != ("return", "true"):
                raise ContractError("CPA V8 group field branch has unsupported result")
            condition = _go_strip_outer_parentheses(statement[1:cursor])
            if condition == ("sharedKeyFields", "[", field_variable, "]"):
                continue
            rule = _go_provider_field_rule(
                statement[1:cursor], provider_variable, field_variable)
            if rule is None:
                raise ContractError("CPA V8 group field condition is unrecognized")
            add_rule(rule)
        elif statement[0] == "return":
            if index != len(statements) - 1:
                raise ContractError("CPA V8 group field function has unreachable branches")
            saw_return = True
            condition = statement[1:]
            if condition == ("false",):
                continue
            rule = _go_provider_field_rule(condition, provider_variable, field_variable)
            if rule is None:
                raise ContractError("CPA V8 group field fallback condition is unrecognized")
            add_rule(rule)
        else:
            raise ContractError("CPA V8 group field function has unsupported statement")
    if not saw_return:
        raise ContractError("CPA V8 group field function has no final return")
    result = {provider: sorted(fields) for provider, fields in mapping.items()}
    family_sections = {}
    for section, family in families.items():
        family_sections.setdefault(family, []).append(section)
    for provider, fields in result.items():
        if provider not in family_sections:
            raise ContractError("CPA V8 group field provider is not a key family: " + provider)
        for field in fields:
            for section in family_sections[provider]:
                if field not in sections[section]["fields"]:
                    raise ContractError(
                        "CPA V8 group field is absent from its legacy key struct: "
                        + provider + "." + field)
    return result


def derive_cpa_layout(texts):
    structs = go_structs({p: t for p, t in texts.items() if p.endswith(".go") and ("/config/" in p or "/registry/" in p)})
    config = structs.get("Config")
    if not config:
        raise ContractError("CPA Config schema is unavailable")
    layout = _source_text(texts, "internal/config/config_v8.go", ("v8KeyFamilies",))
    families = _pairs(layout, "v8KeyFamilies")
    sections = {}
    for section in families:
        item = config.get(section)
        if not item or not item["type"].startswith("[]"):
            raise ContractError("CPA account section is unresolved: " + section)
        name = item["type"][2:]
        _struct_field_paths(structs, name)
        sections[section] = {"struct": name, "fields": copy.deepcopy(structs[name]), "canonical_path": "api-keys." + families[section]}
    paths = _struct_field_paths(structs, "Config")
    canonical = _pairs(layout, "prefixes")
    aliases = dict(_pairs(layout, "v8ClientPaths"), **_pairs(layout, "v8SharedPaths"))
    expanded = {}
    field_aliases = {}
    for path, typ in paths.items():
        target = path
        for old, new in canonical.items():
            if path == old or path.startswith(old + "."):
                target = new + path[len(old):]
                break
        expanded[target] = typ
        field_aliases[path] = target
    shared = _map_keys(layout, "sharedKeyFields")
    group_match = CPA_GROUP_EXPANSION_RE.search(_mask_comments(layout))
    if not group_match:
        raise ContractError("CPA canonical key-group expansion source is unavailable")
    group_body = _brace_body(layout, group_match.end() - 1)
    metadata_fields = sorted(set(re.findall(r'deleteYAMLPath\((?:item|k),\s*"([^"]+)"\)', group_body)))
    if 'field == "connection-pool"' not in group_body or 'key.Content[i+1].Tag == "!!null"' not in group_body:
        raise ContractError("CPA canonical group inheritance source changed")
    provider_group_fields = _derive_provider_group_fields(layout, families, sections)
    return {"managed_sections": sections, "structs": structs, "config_field_paths": paths,
            "canonical_field_paths": expanded, "canonical_paths": canonical, "canonical_aliases": aliases,
            "canonical_field_aliases": field_aliases, "group_metadata_fields": metadata_fields,
            "key_families": families, "shared_group_fields": shared,
            "provider_group_fields": provider_group_fields}


def derive_cpa(texts):
    layout_contract = derive_cpa_layout(texts)
    structs, sections = layout_contract["structs"], layout_contract["managed_sections"]
    config, families = structs["Config"], layout_contract["key_families"]
    canonical, aliases = layout_contract["canonical_paths"], layout_contract["canonical_aliases"]
    field_aliases = layout_contract["canonical_field_aliases"]
    codex_request_path = next((p for p in texts if p.endswith("/codex_executor_request.go")
                               or p == "internal/runtime/executor/codex_executor_request.go"), None)
    claude_helper_path = next((p for p in texts if p.endswith("/helps/claude_upstream.go")
                               or p == "internal/runtime/executor/helps/claude_upstream.go"), None)
    if not codex_request_path or not claude_helper_path:
        raise ContractError("CPA Codex/Claude executor source role is unavailable")
    constants = _literals(texts[codex_request_path])
    helper = texts[claude_helper_path]
    authority_schemes = re.findall(r'strings.EqualFold\(u.Scheme,\s*"([^"]+)"\)', _mask_comments(helper))
    authority_hosts = re.findall(r'strings.EqualFold\(u.Hostname\(\),\s*"([^"]+)"\)', _mask_comments(helper))
    authority_ports = re.findall(r'port\s*==\s*"([^"]*)"', _mask_comments(helper))
    claude_executor_path = next((p for p in texts if p.endswith("/claude_executor.go")
                                 or p == "internal/runtime/executor/claude_executor.go"), None)
    if not claude_executor_path:
        raise ContractError("CPA Claude executor source role is unavailable")
    executor = _mask_comments(texts[claude_executor_path])
    if (len(authority_schemes) != 1 or len(authority_hosts) != 1 or len(authority_ports) != 2
            or "u.User != nil" not in helper or "isAnthropicBase && useAPIKey" not in executor):
        raise ContractError("CPA first-party authentication authority could not be parsed")
    match = re.search(r'if isAnthropicBase && useAPIKey\s*\{\s*req.Header.Del\("([^"]+)"\)\s*req.Header.Set\("([^"]+)", apiKey\)\s*\} else \{\s*req.Header.Del\("([^"]+)"\)\s*req.Header.Set\("([^"]+)",\s*"([^"]+)"\+apiKey\)', executor)
    if not match or match.group(1) != match.group(4) or match.group(2) != match.group(3):
        raise ContractError("CPA credential injection branches are not recognized")
    first = match.group(2).lower().replace("-", "_")
    third = match.group(4).lower() + "_" + match.group(5).strip().lower()
    authentication = {"first_party": first, "third_party": third, "first_party_host": authority_hosts[0],
        "cpa_auth": {"verified": True, "first_party": {"schemes": authority_schemes,
        "hostnames": authority_hosts, "ports": authority_ports, "reject_userinfo": True},
        "first_party_scheme": first, "third_party_scheme": third},
        "source_files": [claude_executor_path, claude_helper_path]}
    claude_sections = [section for section, item in sections.items() if item["struct"] == "ClaudeKey"]
    if len(claude_sections) != 1:
        raise ContractError("CPA Claude account source section is ambiguous")
    authentication["source_section"] = claude_sections[0]
    catalogue, catalogue_evidence = derive_model_catalog(texts, families)
    model_prefix, model_response_mapping = derive_model_routing(texts, structs, field_aliases, aliases)
    native_auth = {}
    for label, struct_name, source_file in (
        ("codex", "CodexKey", codex_request_path),
        ("openai", "OpenAICompatibility", next((p for p in texts if p.endswith("/openai_compat_executor.go")
                                                  or p == "internal/runtime/executor/openai_compat_executor.go"), "")),
    ):
        if not source_file or source_file not in texts:
            raise ContractError("CPA native OpenAI executor source role is unavailable: " + label)
        body = _go_function_body(texts[source_file], "PrepareRequest")
        match = re.search(r'req.Header.Set\("([^"]+)",\s*"([^"]+)"\+apiKey\)', body)
        source_sections = [section for section, item in sections.items() if item["struct"] == struct_name]
        if label == "openai":
            source_sections = [field for field, value in config.items()
                               if value.get("source_field") == "OpenAICompatibility"
                               or value.get("type") == "[]" + struct_name]
        if not match or len(source_sections) != 1 or match.group(1).casefold() != "authorization" or match.group(2) != "Bearer ":
            raise ContractError("CPA native OpenAI authentication source is unavailable: " + label)
        native_auth[label] = {"source_sections": source_sections,
                              "cpa_auth": {"verified": True, "scheme": match.group(1).lower() + "_" + match.group(2).strip().lower()},
                              "source_files": [source_file]}
    return {**layout_contract,
            "client_auth": {"legacy_path": "api-keys", "canonical_path": canonical.get("api-keys"), "go_type": config.get("api-keys", {}).get("type")},
            "client_profiles": {"codex": {k: v for k, v in constants.items() if "UserAgent" in k or "Originator" in k},
                "claude_header_fields": copy.deepcopy(structs.get("ClaudeHeaderDefaults", {})),
                "codex_header_fields": copy.deepcopy(structs.get("CodexHeaderDefaults", {}))},
            "authentication": dict({"claude": authentication}, **native_auth), "model_catalog": catalogue,
            "model_prefix": model_prefix, "model_response_mapping": model_response_mapping,
            "model_catalog_evidence": catalogue_evidence,
            "group_semantics": "source-reviewed expandV8Groups; group base-url, per-key precedence, null skipping and connection-pool merge"}


def derive_management_routes(texts):
    import admin_route_contract
    # Historical selected-file seeds lack the response writer. Their immutable
    # documented GET may locate that missing body; complete snapshots discover
    # the writer and every route/group symbol without source function tables.
    try:
        hint = json.loads(_BUNDLE.read_text(encoding="utf8"))["contracts"]["sub2api"]["derived"]["management_routes"]["version"]
        return {"version": admin_route_contract.derive_version(texts, hint=hint)}
    except (KeyError, OSError, ValueError, TypeError) as error:
        raise ContractError("Sub2API administrative version role is unavailable") from error


def derive_model_metadata(texts):
    """Find native wire-model context metadata and prove its descriptor consumer."""
    source_files = ["backend/internal/service/upstream_models.go",
                    "backend/internal/service/openai_codex_model_metadata.go"]
    source, consumer = (texts[path] for path in source_files)
    structs = go_structs({source_files[0]: source}, preferred_tag="json")
    snapshot = structs.get("UpstreamModelMetadataSnapshot", {})
    metadata = structs.get("UpstreamModelMetadata", {})
    def field(fields, source_field, typ):
        found = [name for name, value in fields.items()
                 if value.get("source_field") == source_field and value.get("type") == typ]
        if len(found) != 1:
            raise ContractError("Sub2API model metadata field is unavailable: " + source_field)
        return found[0]
    extra = _literals(source).get("UpstreamModelMetadataExtraKey")
    result = {"extra_field": extra, "source_field": field(snapshot, "Source", "string"),
              "synced_at_field": field(snapshot, "SyncedAt", "string"),
              "models_field": field(snapshot, "Models", "map[string]UpstreamModelMetadata"),
              "id_field": field(metadata, "ID", "string"),
              "context_window_field": field(metadata, "ContextWindow", "int64"),
              "max_context_window_field": field(metadata, "MaxContextWindow", "int64")}
    getter = re.sub(r"\s+", "", _go_function_body(source, "GetUpstreamModelMetadataSnapshot"))
    lookup = re.sub(r"\s+", "", _go_function_body(source, "GetUpstreamModelMetadata"))
    mapping = re.sub(r"\s+", "", _go_function_body(consumer, "groupCodexModelMetadata"))
    apply = re.sub(r"\s+", "", _go_function_body(consumer, "applyUpstreamModelMetadataToCodexDescriptor"))
    if (not isinstance(extra, str) or not extra
            or "a.Extra[UpstreamModelMetadataExtraKey]" not in getter
            or "json.Unmarshal(body,&snapshot)" not in getter
            or "snapshot.Models[strings.TrimSpace(modelID)]" not in lookup
            or "lookupModel=account.GetMappedModel(modelID)" not in mapping
            or "account.GetUpstreamModelMetadata(lookupModel)" not in mapping
            or "ifmetadata.ContextWindow>0{descriptor.ContextWindow=metadata.ContextWindow;".replace(";", "") not in apply.replace(";", "")
            or "descriptor.MaxContextWindow=metadata.MaxContextWindow" not in apply
            or "descriptor.ContextWindow=min(descriptor.ContextWindow,metadata.MaxContextWindow)" not in apply):
        raise ContractError("Sub2API wire-model metadata consumer changed or is unavailable")
    registry_file = "backend/internal/domain/platforms.go"
    registry = _mask_comments(texts[registry_file])
    match = re.search(r"var\s+platformList\s*=\s*\[\]PlatformSpec\s*\{", registry)
    constants = _literals(texts["backend/internal/domain/constants.go"])
    identifiers = re.findall(r"\bID:\s*(\w+)", _brace_body(registry, match.end() - 1)) if match else []
    platforms = [constants.get(identifier) for identifier in identifiers]
    catalog_loader = _go_function_body(texts["backend/internal/service/openai_codex_models_service.go"], "loadCodexGroupCatalogAccounts")
    catalog_match = re.search(r"\[\]string\s*\{", catalog_loader)
    catalog_ids = re.findall(r"\bPlatform\w+\b", _brace_body(catalog_loader, catalog_match.end() - 1)) if catalog_match else []
    catalog_platforms = [constants.get(identifier) for identifier in catalog_ids]
    predicate = re.sub(r"\s+", "", _go_function_body(texts["backend/internal/service/composite_platform.go"], "isConcreteRequestPlatform"))
    caller = re.sub(r"\s+", "", _go_function_body(texts["backend/internal/service/openai_codex_models_service.go"], "BuildCodexModelsManifestForGroup"))
    manifest = re.sub(r"\s+", "", _go_function_body(texts["backend/internal/service/openai_codex_models_service.go"], "buildCodexModelsManifestForAccounts"))
    if (not platforms or not catalog_platforms or "ListModelAvailabilityCandidates(" not in catalog_loader
            or any(not isinstance(item, str) or not item for item in platforms + catalog_platforms)
            or len(set(platforms)) != len(platforms) or "returndomain.IsConcretePlatform(platform)" not in predicate
            or "!isConcreteRequestPlatform(effectivePlatform)" not in caller
            or "buildCodexModelsManifestForAccounts(effectivePlatform," not in caller
            or "groupCodexModelMetadata(effectivePlatform," not in manifest):
        raise ContractError("Sub2API model metadata platform/manifest consumer is unavailable")
    platforms = [platform for platform in platforms if platform in catalog_platforms]
    source_files += [registry_file, "backend/internal/domain/constants.go", "backend/internal/service/composite_platform.go",
                     "backend/internal/service/openai_codex_models_service.go"]
    result.update(wire_keyed=True, verified=True, source_files=source_files, supported_platforms=platforms,
                  scope="Codex-compatible model manifest advertisement; does not change provider request limits")
    return result


def _go_split_tokens(tokens, separator=","):
    from source_compatibility import _end
    parts, start, index = [], 0, 0
    while index < len(tokens):
        if tokens[index] in ("(", "[", "{"):
            index = _end(tokens, index)
        elif tokens[index] == separator:
            parts.append(tuple(tokens[start:index]))
            start = index + 1
        index += 1
    parts.append(tuple(tokens[start:]))
    return parts


def _go_strip_outer_parentheses(tokens):
    from source_compatibility import _end
    tokens = tuple(tokens)
    while len(tokens) >= 2 and tokens[0] == "(" and _end(tokens, 0) == len(tokens) - 1:
        tokens = tokens[1:-1]
    return tokens


def _go_top_level_if_blocks(tokens):
    from source_compatibility import _end
    result, depth, index = [], 0, 0
    while index < len(tokens):
        token = tokens[index]
        if token == "if" and depth == 0:
            cursor = index + 1
            condition_start = cursor
            while cursor < len(tokens) and tokens[cursor] != "{":
                if tokens[cursor] in ("(", "["):
                    cursor = _end(tokens, cursor)
                cursor += 1
            if cursor < len(tokens):
                end = _end(tokens, cursor)
                result.append({
                    "start": index, "condition": tuple(tokens[condition_start:cursor]),
                    "block_start": cursor, "end": end, "block": tuple(tokens[cursor + 1:end]),
                    "else": end + 1 < len(tokens) and tokens[end + 1] == "else",
                })
        if token == "{":
            depth += 1
        elif token == "}":
            depth -= 1
        index += 1
    return result


def _go_nonstream_replacement_proof(body, original_name, mapped_name):
    calls = [call for call in _request_calls(body, positioned=True)
             if call["callee"].rsplit(".", 1)[-1] == "replaceModelInResponseBody"]
    if len(calls) != 1:
        return False
    call = calls[0]
    arguments = call["arguments"]
    if (len(arguments) != 3 or arguments[0] != ("body",)
            or arguments[1] != (mapped_name,) or arguments[2] != (original_name,)):
        return False
    containing = [block for block in _go_top_level_if_blocks(body)
                  if block["start"] < call["start"] < block["end"]]
    if len(containing) != 1:
        return False
    block = containing[0]
    if (block["else"]
            or _go_strip_outer_parentheses(block["condition"])
            != (original_name, "!=", mapped_name)):
        return False
    expected = ("body", "=") + tuple(body[call["start"]:call["end"] + 1])
    actual = block["block"]
    if actual[-1:] == (";",):
        actual = actual[:-1]
    return actual == expected


def _go_struct_field_names(row):
    names = set()
    for part in _go_split_tokens(row["body"], ";"):
        if not part:
            continue
        index, declared = 0, []
        while index < len(part):
            if not re.fullmatch(r"[A-Za-z_]\w*", part[index]):
                return None
            declared.append(part[index])
            index += 1
            if index < len(part) and part[index] == ",":
                index += 1
                continue
            break
        if index >= len(part):
            return None
        names.update(declared)
    return names


def _go_options_literal_fields(tokens, option_type, declared_fields):
    from source_compatibility import _end
    if len(tokens) < 2 or tokens[0] != option_type or tokens[1] != "{" or tokens[-1] != "}":
        return None
    fields = set()
    for part in _go_split_tokens(tokens[2:-1], ","):
        if not part:
            continue
        colon, index = None, 0
        while index < len(part):
            if part[index] in ("(", "[", "{"):
                index = _end(part, index) + 1
                continue
            if part[index] == ":":
                colon = index
                break
            index += 1
        if colon is None or len(part[:colon]) != 1 or colon + 1 >= len(part):
            return None
        key = part[0]
        if not re.fullmatch(r"[A-Za-z_]\w*", key) or key not in declared_fields:
            return None
        fields.add(key)
    return fields


def _go_option_bypasses_replacement(body, option_variable, option_fields, replacement_start):
    def mentions_option(tokens):
        for index in range(len(tokens) - 2):
            if (tokens[index] == option_variable and tokens[index + 1] == "."
                    and tokens[index + 2] in option_fields):
                return True
        return False
    def direct_return(tokens):
        depth = 0
        for token in tokens:
            if token == "{":
                depth += 1
            elif token == "}":
                depth -= 1
            elif token == "return" and depth == 0:
                return True
        return False
    for block in _go_top_level_if_blocks(body):
        if block["end"] >= replacement_start:
            continue
        if ((mentions_option(block["condition"]) or mentions_option(block["block"]))
                and direct_return(block["block"])):
            return True
    return False


def _go_nonstream_wrapper_proof(wrapper, declarations, original_name, mapped_name):
    from native_option_roles import _parameters
    body = wrapper["body"]
    if not body or body[0] != "return":
        return False
    calls = _request_calls(body, positioned=True)
    complete = [call for call in calls
                if call["start"] == 1 and call["end"] == len(body) - 1]
    if len(complete) != 1:
        return False
    call = complete[0]
    callee = call["callee"].split(".")
    if (len(callee) != 2 or callee[0] != wrapper["receiver_name"]
            or not re.fullmatch(r"[A-Za-z_]\w*", callee[1])):
        return False
    helpers = [row for row in declarations.values()
               if row["kind"] == "func" and row["receiver"] == wrapper["receiver"]
               and row["name"] == callee[1]]
    if len(helpers) != 1:
        return False
    helper = helpers[0]
    wrapper_parameters = _parameters(wrapper)
    helper_parameters = _parameters(helper)
    if (len(helper_parameters) != len(wrapper_parameters) + 1
            or len(call["arguments"]) != len(helper_parameters)):
        return False
    for index, (name, _typ) in enumerate(wrapper_parameters):
        if call["arguments"][index] != (name,):
            return False
    option_type = helper_parameters[-1][1]
    if not re.fullmatch(r"[A-Za-z_]\w*", option_type):
        return False
    option_rows = [row for row in declarations.values()
                   if row["kind"] == "type" and row["name"] == option_type]
    if len(option_rows) != 1 or "struct" not in option_rows[0]["header"]:
        return False
    declared_fields = _go_struct_field_names(option_rows[0])
    option_fields = (None if declared_fields is None
                     else _go_options_literal_fields(
                         call["arguments"][-1], option_type, declared_fields))
    if option_fields is None:
        return False
    original_positions = [index for index, (name, _typ) in enumerate(wrapper_parameters)
                          if name == original_name]
    mapped_positions = [index for index, (name, _typ) in enumerate(wrapper_parameters)
                        if name == mapped_name]
    if len(original_positions) != 1 or len(mapped_positions) != 1:
        return False
    helper_original = helper_parameters[original_positions[0]][0]
    helper_mapped = helper_parameters[mapped_positions[0]][0]
    if not _go_nonstream_replacement_proof(helper["body"], helper_original, helper_mapped):
        return False
    replacement_calls = [item for item in _request_calls(helper["body"], positioned=True)
                         if item["callee"].rsplit(".", 1)[-1] == "replaceModelInResponseBody"]
    if len(replacement_calls) != 1:
        return False
    return not _go_option_bypasses_replacement(
        helper["body"], helper_parameters[-1][0], option_fields,
        replacement_calls[0]["start"])


def derive_native_openai_response_mapping(texts):
    source_files = ["backend/internal/service/openai_gateway_forward.go",
                    "backend/internal/service/openai_gateway_response_handling.go",
                    "backend/internal/service/openai_gateway_request_body.go"]
    forward, responses, request = (texts[path] for path in source_files)
    body = _go_function_body(forward, "Forward")
    compact = re.sub(r"\s+", "", body)
    json_body = _go_function_body(request, "replaceModelInResponseBody")
    sse_body = _go_function_body(responses, "replaceModelInSSELine")
    json_paths = re.findall(r'sjson.SetBytes\(body,\s*"([^"]+)",\s*toModel\)', json_body)
    sse_match = re.search(r"range\s*\[\]string\s*\{", sse_body)
    sse_paths = re.findall(r'"([^"\\]*)"', _brace_body(sse_body, sse_match.end() - 1)) if sse_match else []
    stream = re.sub(r"\s+", "", _go_function_body(responses, "handleStreamingResponseWithReasoning"))
    response_declarations = _request_go_declarations(responses)
    normal_rows = [row for row in response_declarations.values()
                   if row["kind"] == "func" and row["receiver"] == "OpenAIGatewayService"
                   and row["name"] == "handleNonStreamingResponse"]
    request_declarations = _request_go_declarations(request)
    replace_rows = [row for row in request_declarations.values()
                    if row["kind"] == "func" and row["name"] == "replaceModelInResponseBody"]
    from native_option_roles import _parameters
    replace_parameters = ([name for name, _typ in _parameters(replace_rows[0])]
                          if len(replace_rows) == 1 else [])
    mapping_proven = (
        len(normal_rows) == 1
        and replace_parameters == ["body", "fromModel", "toModel"]
        and (_go_nonstream_replacement_proof(normal_rows[0]["body"], "originalModel", "mappedModel")
             or _go_nonstream_wrapper_proof(normal_rows[0], response_declarations,
                                            "originalModel", "mappedModel")))
    passthrough = re.search(r"if\s+passthroughEnabled\s*\{", body)
    if (not json_paths or not sse_paths or not passthrough
            or "return s.forwardOpenAIPassthrough(" not in _brace_body(body, passthrough.end() - 1)
            or "originalModel:=reqModel" not in compact
            or "s.handleStreamingResponseWithReasoning(ctx,resp,c,account,startTime,originalModel,upstreamModel," not in compact
            or "s.handleNonStreamingResponse(ctx,resp,c,account,originalModel,upstreamModel)" not in compact
            or "s.replaceModelInSSELine(line,mappedModel,originalModel)" not in stream
            or not mapping_proven):
        raise ContractError("Sub2API ordinary OpenAI response model mapping is unavailable")
    return {"verified": True, "requires_passthrough": False, "rewrites_all_mapped_models": True,
            "json_paths": list(dict.fromkeys(json_paths)), "sse_paths": list(dict.fromkeys(sse_paths)),
            "source_files": source_files,
            "scope": "ordinary OpenAI Forward response fields; per-model force=false is not represented"}


def _derive_openai_passthrough_literal_model_filter(texts,account_file,branch,receiver):
    """Prove source-key membership for keys outside the native wildcard branch."""
    from native_option_roles import _parameters
    declarations=_request_go_declarations(texts[account_file])
    def function(symbol):
        found=[row for row in declarations.values() if row["kind"]=="func" and not row["receiver"] and row["name"]==symbol]
        if len(found)!=1:raise ContractError("native model filter helper binding is ambiguous")
        return found[0]
    def body_for(symbol):
        return re.sub(r'[\s;]+',''," ".join(function(symbol)["body"]))
    def parameters(symbol):
        try:return _parameters(function(symbol))
        except ContractError:return []
    selection=re.fullmatch(r'(\w+):='+re.escape(receiver)+r'\.(\w+)\(\)returnlen\(\1\)==0\|\|(\w+)\(\1,strings.TrimSpace\((\w+)\)\)',branch)
    if selection is None:return None
    try:body=body_for(selection[3])
    except ContractError:return None
    matcher=re.fullmatch(r'if(\w+)==""\{returnfalse\}if_,(\w+):=(\w+)\[\1\]\2\{returntrue\}for(\w+):=range\3\{if(\w+)\(\4,\1\)\{returntrue\}\}returnfalse',body)
    if matcher is None:return None
    if parameters(selection[3])!=[(matcher[3],"map[string]string"),(matcher[1],"string")]:return None
    symbol=matcher[5];seen=set()
    while symbol not in seen:
        seen.add(symbol)
        try:body=body_for(symbol)
        except ContractError:return None
        wrapper=re.fullmatch(r'return(\w+)\((\w+),(\w+)\)',body)
        if wrapper is not None:
            if parameters(symbol)!=[(wrapper[2],"string"),(wrapper[3],"string")]:return None
            symbol=wrapper[1];continue
        literal=re.fullmatch(r'ifstrings.HasSuffix\((\w+),("[^"\\]+")\)\{(\w+):=\1\[:len\(\1\)-(\d+)\]returnstrings.HasPrefix\((\w+),\3\)\}return\1==\5',body)
        if literal is None:return None
        if parameters(symbol)!=[(literal[1],"string"),(literal[5],"string")]:return None
        suffix=_request_literal(literal[2])
        if not isinstance(suffix,str) or not suffix or int(literal[4])!=len(suffix):return None
        return {"verified":True,"model_mapping_getter":selection[2],"membership_predicate":selection[3],
            "wildcard_predicates":sorted(seen),"nonliteral_key_suffix":suffix,
            "empty_mapping_allows_all":True,"source_keys_only":True,"mapping_targets_ignored":True,
            "source_files":[account_file],"scope":"nonempty literal source keys, with native request-name trimming; wildcard keys require separate equivalence proof"}
    return None


def _oauth_guard_excludes_api_keys(texts, account_file):
    """Verify the OAuth-only restriction cannot reject an exported API-key account."""
    aliases = _mask_comments(texts.get("backend/internal/service/domain_constants.go", ""))
    domain = _literals(texts["backend/internal/domain/constants.go"])
    roles = ("AccountTypeOAuth", "AccountTypeSetupToken", "AccountTypeAPIKey")
    if any(not isinstance(domain.get(role), str) or not domain[role] or
           not re.search(r"^\s*" + role + r"\s*=\s*domain\." + role + r"\s*$", aliases, re.M)
           for role in roles):
        return False
    if len({domain[role] for role in roles}) != len(roles):
        return False
    if not re.search(r'^\s*(?:import\s+)?"github\.com/Wei-Shaw/sub2api/internal/domain"\s*$', aliases, re.M):
        return False
    declarations = _request_go_declarations(texts[account_file])
    methods = [row for row in declarations.values() if row["kind"] == "func" and
               row["receiver"] == "Account" and row["name"] == "IsOpenAIOAuthLike"]
    if len(methods) != 1 or not methods[0]["receiver_name"]:
        return False
    receiver = methods[0]["receiver_name"]
    expected = (f"return{receiver}!=nil&&{receiver}.IsOpenAI()&&"
                f"({receiver}.Type==AccountTypeOAuth||{receiver}.Type==AccountTypeSetupToken)")
    return "".join(token for token in methods[0]["body"] if token not in ("\n", ";")) == expected


def _derive_openai_passthrough_default_model_gate(texts,account_file,gate,gate_source):
    """Prove the absent-option default, without enabling a newly added option."""
    outer=list(re.finditer(r'\bif\s+(\w+)\.'+re.escape(gate_source)+r'\(\)\s*\{',gate))
    if len(outer)!=1:return None
    receiver=outer[0][1]
    branch=re.sub(r'[\s;]+','',_brace_body(gate,outer[0].end()-1))
    oauth_guard = re.match(r'if' + re.escape(receiver) +
        r'\.IsOpenAIOAuthLike\(\)&&!isOpenAIOAuthServableModel\(\w+\)\{returnfalse\}', branch)
    if oauth_guard:
        if not _oauth_guard_excludes_api_keys(texts, account_file):
            return None
        branch = branch[oauth_guard.end():]
    if branch=="returntrue":return {"verified":True,"optional_model_filter":None}
    guard=re.match(r'if!'+re.escape(receiver)+r'\.(\w+)\(\)\{returntrue\}',branch)
    if guard is None:return None
    declarations=_request_go_declarations(texts[account_file])
    normalize=lambda text:re.sub(r'[\s;]+','',text)
    owners=[row for row in declarations.values() if row["kind"]=="func" and row["receiver"]
        and normalize(" ".join(row["body"]))==normalize(gate)]
    if len(owners)!=1:return None
    predicates=[row for row in declarations.values() if row["kind"]=="func" and row["receiver"]==owners[0]["receiver"] and row["name"]==guard[1]]
    if len(predicates)!=1:return None
    predicate=normalize(" ".join(predicates[0]["body"]))
    # A nil/missing/invalid Extra value compares unequal to true, so this
    # source-derived option is false by default. Other expressions are unknown.
    source=re.fullmatch(r'return(\w+)\.'+re.escape(gate_source)+r'\(\)&&\1\.Extra\[("[^"\\]+")\]==true',predicate)
    if source is None:return None
    membership=_derive_openai_passthrough_literal_model_filter(texts,account_file,branch[guard.end():],receiver)
    return {"verified":True,"optional_model_filter":{"extra_key":_request_literal(source[2]),
        "default":False,"enable_predicate":guard[1],"source_files":[account_file],
        "configured_selection_semantics_verified":membership is not None,"literal_model_key_membership":membership,
        "scope":"absent-option model bypass; source-key filtering is certified only for the proved literal-key domain"}}


def derive_openai_passthrough(texts, passthrough):
    """Prove native auth and explicitly capture automatic model bypass behavior."""
    auth_file = "backend/internal/service/openai_agent_identity.go"
    builder_file = "backend/internal/service/openai_gateway_passthrough.go"
    account_file = "backend/internal/service/account.go"
    auth_body = _go_function_body(texts[auth_file], "buildOpenAIAuthenticationHeaders")
    auth = re.search(r'headers.Set\("([^"]+)",\s*"([^"]+)"\+token\)', auth_body)
    domain = _literals(texts["backend/internal/domain/constants.go"])
    scheme = auth.group(1).lower() + "_" + auth.group(2).strip().lower() if auth else None
    if (not auth or auth.group(1).casefold() != "authorization" or auth.group(2) != "Bearer "
            or not domain.get("PlatformOpenAI") or not domain.get("AccountTypeAPIKey")):
        raise ContractError("Sub2API native OpenAI API-key authentication builder changed")
    body = _go_function_body(texts[builder_file], "buildUpstreamRequestOpenAIPassthrough")
    forwarding = _go_function_body(texts[builder_file], "forwardOpenAIPassthrough")
    gate = _go_function_body(texts[account_file], "isModelMappingSupported")
    compact_body = re.sub(r"\s+", "", body)
    compact_forward = re.sub(r"\s+", "", forwarding)
    model_gate=_derive_openai_passthrough_default_model_gate(texts,account_file,gate,passthrough["openai"]["gate_source"])
    if ("caseAccountTypeAPIKey:" not in compact_body or "account.GetOpenAIBaseURL()" not in body
            or "s.buildOpenAIAuthenticationHeaders(ctx,account,token)" not in compact_body
            or "!isOpenAIPassthroughAllowedRequestHeader(" not in compact_body
            or not re.search(r"\baccount\.ApplyHeaderOverrides\((?:req\.Context\(\),)?req\.Header\)", compact_body)
            or not all('req.Header.Del("' + header + '")' in body for header in ("authorization", "x-api-key", "x-goog-api-key"))
            or model_gate is None
            or "requestedModel:=reqModel" not in compact_forward
            or "account.GetMappedModel(" in forwarding):
        raise ContractError("Sub2API automatic OpenAI passthrough model/auth/header semantics changed")
    ordered_keys = passthrough["openai"]["extra_keys"]
    if not ordered_keys:
        raise ContractError("Sub2API native OpenAI passthrough primary field is unavailable")
    functions = sorted(set(re.findall(r"\b((?:normalize|sanitize|adapt|apply)[A-Z]\w*)\(", forwarding)))
    profile = {"platform": domain["PlatformOpenAI"], "account_type": domain["AccountTypeAPIKey"],
               "allowed_values": [scheme], "native": True, "verified": True,
               "source_files": [auth_file, "backend/internal/domain/constants.go"]}
    passthrough["openai"].update(primary_extra_key=ordered_keys[0], preserves_model_mapping=False,
        forwarding={"verified": True, "native_auth_scheme": scheme, "account_type": domain["AccountTypeAPIKey"],
            "preserves_model_mapping": False, "model_whitelist_verified": False,
             "optional_model_filter":model_gate["optional_model_filter"],
            "model_mapping_behavior": "ordinary Responses model stays inbound; compact/OAuth-specific normalization is separate",
            "model_whitelist_behavior": "automatic passthrough bypasses account model_mapping eligibility",
            "request_body_exact": False, "request_headers_exact": False,
            "body_transformers": functions,
            "removed_request_headers": ["authorization", "x-api-key", "x-goog-api-key"],
            "account_header_overrides_applied": True,
            "source_files": [builder_file, auth_file, account_file],
            "request_builder_sha256": _digest(body.encode()), "forwarding_sha256": _digest(forwarding.encode()),
            "scope": "native API-key Responses automatic passthrough; incompatible alias-to-wire bindings must not be silently enabled"})
    return profile


def _derive_group_pricing_codec(texts):
    """Derive the named codec and business owners used by existing price emissions."""
    channel_path = "backend/internal/service/channel.go"
    pricing_path = "backend/internal/service/channel_service.go"
    group_path = "backend/internal/service/admin_group.go"
    if any(not isinstance(texts.get(path), str) for path in (channel_path, pricing_path, group_path)):
        raise ContractError("Sub2API group pricing source is unavailable")
    channel = _mask_comments(texts[channel_path])
    matches = list(re.finditer(r"\btype\s+ChannelModelPricing\s+struct\s*\{", channel))
    if len(matches) != 1 or not re.search(r"\btype\s+BillingMode\s+string\b", channel):
        raise ContractError("Sub2API named pricing DTO or billing alias changed")
    declaration = "package service\ntype ChannelModelPricing struct {" + _brace_body(channel, matches[0].end() - 1) + "}\n"
    fields = go_structs({"pricing": declaration}, preferred_tag="json")["ChannelModelPricing"]
    roles = ("Platform", "Models", "BillingMode", "InputPrice", "OutputPrice", "CacheReadPrice", "CacheWritePrice", "PerRequestPrice")
    names = {}
    for role in roles:
        selected = [name for name, field in fields.items() if field["source_field"] == role]
        if len(selected) != 1:
            raise ContractError("Sub2API supported pricing source role is missing or ambiguous: " + role)
        names[role] = selected[0]
    expected = {"Platform": "string", "Models": "[]string", "BillingMode": "BillingMode"}
    expected.update({role: "*float64" for role in roles if role.endswith("Price")})
    if any(fields[names[role]]["type"] != typ for role, typ in expected.items()):
        raise ContractError("Sub2API existing pricing emission types changed")
    mode_body = re.sub(r"\s+", "", _go_function_body(channel, "IsValid"))
    mode_gate = re.fullmatch(r"switch(\w+)\{case([^:]+):returntrue\};?returnfalse", mode_body)
    mode_signature = re.search(r"\bfunc\s*\(\s*(\w+)\s+BillingMode\s*\)\s*IsValid\s*\(", channel)
    if not mode_gate or not mode_signature or mode_gate.group(1) != mode_signature.group(1):
        raise ContractError("Sub2API billing mode membership owner changed")
    literals = _literals(channel)
    modes, allowed_modes = {}, []
    for token in mode_gate.group(2).split(","):
        value = json.loads(token) if token.startswith('"') else literals.get(token)
        if not isinstance(value, str):
            raise ContractError("Sub2API billing mode constants are unavailable")
        allowed_modes.append(value)
        if not token.startswith('"'):
            modes[token] = value
    owner_functions = ("validatePricingEntries", "validatePricingBillingMode", "checkBillingModeRequirements",
                       "checkPricesNotNegative", "validateNoConflictingModels", "toPricingModelEntry",
                       "normalizeChannelPricingModelName", "detectConflicts", "conflictsBetween")
    owners = {name: _go_function_body(texts[pricing_path], name) for name in owner_functions}
    group_owner = _go_function_body(texts[group_path], "normalizeGroupModelPricing")
    compact_group = re.sub(r"\s+", "", group_owner)
    if (not re.search(r"if\w+\[\w+\]\.TimePricing!=nil&&len\(\w+\[\w+\]\.TimePricing\.Periods\)>0\{returnnil,", compact_group)
            or not re.search(r"iflen\(\w+\[\w+\]\.Models\)==0\{returnnil,", compact_group)
            or "validatePricingEntries(" not in group_owner
            or not all(name + "(" in owners["validatePricingEntries"] for name in ("validateNoConflictingModels", "validatePricingBillingMode"))
            or not all(name + "(" in owners["validatePricingBillingMode"] for name in ("checkBillingModeRequirements", "checkPricesNotNegative"))):
        raise ContractError("Sub2API group pricing validation delegation changed")
    negative = re.sub(r"\s+", "", owners["checkPricesNotNegative"])
    if not re.search(r"if(\w+)\.(\w+)!=nil&&\*\1\.\2<0\{return\w+\.BadRequest\(", negative):
        raise ContractError("Sub2API nonnegative price rejection owner changed")
    nonnegative_roles = sorted(set(re.findall(r'\{\s*"[^"\n]+"\s*,\s*\w+\.(\w+)\s*\}', owners["checkPricesNotNegative"])))
    if not all(role in nonnegative_roles for role in roles if role.endswith("Price")):
        raise ContractError("Sub2API existing price fields lack verified nonnegative checks")
    requirements = owners["checkBillingModeRequirements"]
    outer = re.search(r"if\s+([^\n{]+)\{", requirements)
    required_modes = []
    if outer:
        for condition in outer.group(1).split("||"):
            match = re.fullmatch(r"\s*(\w+)\.BillingMode\s*==\s*(\w+)\s*", condition)
            if not match or match.group(2) not in modes:
                raise ContractError("Sub2API per-request mode predicate changed")
            required_modes.append(modes[match.group(2)])
    if not required_modes or not re.search(r"if\s+(\w+)\.PerRequestPrice\s*==\s*nil\s*&&\s*len\(\1\.Intervals\)\s*==\s*0\s*\{\s*return\s+\w+\.BadRequest\(", requirements):
        raise ContractError("Sub2API per-request price requirement changed")
    normalizer = re.sub(r"\s+", "", owners["normalizeChannelPricingModelName"])
    string_literal = r'"(?:\\.|[^"\\])*"'
    normalization = re.fullmatch(r"(?P<v>\w+)=strings.ToLower\(strings.TrimSpace\((?P=v)\)\)ifstrings.HasPrefix\((?P=v),(" + string_literal + r")\)\{(?P=v)=strings.ReplaceAll\((?P=v),(" + string_literal + r"),(" + string_literal + r")\)\}return(?P=v)", normalizer)
    split_body = re.sub(r"\s+", "", _go_function_body(channel, "splitWildcardSuffix"))
    split = re.fullmatch(r"ifstrings.HasSuffix\((\w+),(\w+)\)\{returnstrings.TrimSuffix\(\1,\2\),true\}return\1,false", split_body)
    suffix = re.search(r"\bconst\s+" + re.escape(split.group(2)) + r"\s*=\s*(" + string_literal + ")", channel) if split else None
    conflicts = re.sub(r"\s+", "", owners["conflictsBetween"])
    expected_conflicts = ("switch{case!a.wildcard&&!b.wildcard:returna.prefix==b.prefix"
        "casea.wildcard&&!b.wildcard:returnstrings.HasPrefix(b.prefix,a.prefix)"
        "case!a.wildcard&&b.wildcard:returnstrings.HasPrefix(a.prefix,b.prefix)"
        "default:returnstrings.HasPrefix(a.prefix,b.prefix)||strings.HasPrefix(b.prefix,a.prefix)}")
    if (not normalization or not suffix or conflicts != expected_conflicts
            or "normalizeChannelPricingModelName(" not in owners["toPricingModelEntry"]
            or "splitWildcardSuffix(" not in owners["toPricingModelEntry"]
            or not re.search(r"\[\w+\.Platform\]\s*=\s*append\(", owners["validateNoConflictingModels"])
            or "toPricingModelEntry(" not in owners["validateNoConflictingModels"]
            or "detectConflicts(" not in owners["validateNoConflictingModels"]
            or not re.search(r"if\s+conflictsBetween\([^\n{]+\)\s*\{\s*return\s+\w+\.BadRequest\(", owners["detectConflicts"])):
        raise ContractError("Sub2API pricing model conflict semantics changed")
    return {"verified": True, "type": "service.ChannelModelPricing", "fields": fields,
            "supported_source_roles": list(roles), "field_names": names, "billing_modes": modes,
            "allowed_billing_modes": allowed_modes, "per_request_required_modes": required_modes,
            "nonnegative_source_roles": nonnegative_roles,
            "model_normalization": {"lowercase": True, "trimspace": True,
                "replace_prefix": json.loads(normalization.group(2)), "replace_from": json.loads(normalization.group(3)),
                "replace_to": json.loads(normalization.group(4)), "wildcard_suffix": json.loads(suffix.group(1))},
            "source_files": [channel_path, pricing_path, group_path],
            "owner_sha256": {name: _digest(body.encode()) for name, body in dict(owners, normalizeGroupModelPricing=group_owner, IsValid=mode_body, splitWildcardSuffix=split_body).items()},
            "scope": "Current token/per-request group pricing emissions; intervals, time pricing and other complex fields are not supported"}


def derive_group_write_schema(texts):
    """Read named group DTOs plus the registered platform and positive-rate owners."""
    handler_path = "backend/internal/handler/admin/group_handler.go"
    validation_path = "backend/internal/handler/admin/platform_validation.go"
    service_path = "backend/internal/service/admin_group.go"
    platforms_path = "backend/internal/domain/platforms.go"
    constants_path = "backend/internal/domain/constants.go"
    paths = [handler_path, validation_path, service_path, platforms_path, constants_path]
    if any(not isinstance(texts.get(path), str) for path in paths):
        raise ContractError("Sub2API group write source is unavailable")
    handler = _mask_comments(texts[handler_path])
    declarations = []
    for name in ("CreateGroupRequest", "UpdateGroupRequest"):
        matches = list(re.finditer(r"\btype\s+" + name + r"\s+struct\s*\{", handler))
        if len(matches) != 1:
            raise ContractError("Sub2API named group DTO is missing or ambiguous: " + name)
        declarations.append("type " + name + " struct {" + _brace_body(handler, matches[0].end() - 1) + "}\n")
    structs = go_structs({"group": "package admin\n" + "".join(declarations)}, preferred_tag="json")
    create, update = structs["CreateGroupRequest"], structs["UpdateGroupRequest"]
    roles = ("Name", "Description", "Platform", "RateMultiplier", "LongContextPricingEnabled", "ModelPricing")
    for fields in (create, update):
        for role in roles:
            if sum(field["source_field"] == role for field in fields.values()) != 1:
                raise ContractError("Sub2API group DTO source role is missing or ambiguous: " + role)
    registration = _go_function_body(texts[validation_path], "init")
    bindings = []
    for match in re.finditer(r'RegisterValidation\("([^"\n]+)"\s*,\s*func\s*\((\w+)\s+validator\.FieldLevel\)\s*bool\s*\{', registration):
        body = re.sub(r"\s+", "", _brace_body(registration, match.end() - 1))
        if body == "returndomain.IsGroupPlatform(" + match.group(2) + ".Field().String())":
            bindings.append(match.group(1))
    if len(bindings) != 1:
        raise ContractError("Sub2API group platform validation registration changed")
    platforms = _mask_comments(texts[platforms_path])
    arguments = {}
    for function in ("IsGroupPlatform", "IsConcretePlatform"):
        signature = re.search(r"\bfunc\s+" + function + r"\s*\(\s*(\w+)\s+string\s*\)\s*bool", platforms)
        if not signature:
            raise ContractError("Sub2API platform predicate signature changed")
        arguments[function] = signature.group(1)
    group_body = re.sub(r"\s+", "", _go_function_body(platforms, "IsGroupPlatform"))
    group_predicate = re.fullmatch(r"return(\w+)==(\w+)\|\|IsConcretePlatform\(\1\)", group_body)
    concrete_body = re.sub(r"\s+", "", _go_function_body(platforms, "IsConcretePlatform"))
    concrete_predicate = re.fullmatch(r"_,(\w+):=(\w+)\[(\w+)\];?return\1", concrete_body)
    if (not group_predicate or not concrete_predicate
            or group_predicate.group(1) != arguments["IsGroupPlatform"]
            or concrete_predicate.group(3) != arguments["IsConcretePlatform"]):
        raise ContractError("Sub2API group platform membership semantics changed")
    index_match = re.search(r"\bvar\s+" + concrete_predicate.group(2) + r"\s*=\s*func\s*\(\)\s*map\[string\]int\s*\{", platforms)
    if not index_match:
        raise ContractError("Sub2API platform membership index source is unavailable")
    index_body = re.sub(r"\s+", "", _brace_body(platforms, index_match.end() - 1))
    index_owner = re.fullmatch(r"(?P<m>\w+):=make\(map\[string\]int,len\((?P<l>\w+)\)\)for(?P<i>\w+),(?P<s>\w+):=range(?P=l)\{(?P=m)\[(?P=s)\.ID\]=(?P=i)\}return(?P=m)", index_body)
    if not index_owner:
        raise ContractError("Sub2API platform membership index construction changed")
    list_match = re.search(r"\bvar\s+" + index_owner.group("l") + r"\s*=\s*\[\]PlatformSpec\s*\{", platforms)
    if not list_match:
        raise ContractError("Sub2API registered platform list is unavailable")
    entries = _brace_body(platforms, list_match.end() - 1)
    ids, position = [], 0
    while position < len(entries):
        if entries[position] in " \t\r\n,":
            position += 1
            continue
        if entries[position] != "{":
            raise ContractError("Sub2API registered platform declaration changed")
        entry = _brace_body(entries, position)
        identifiers = re.findall(r"\bID\s*:\s*(\w+)\s*(?:,|$)", entry)
        if len(identifiers) != 1:
            raise ContractError("Sub2API registered platform identity is ambiguous")
        ids.append(identifiers[0])
        position += len(entry) + 2
    literals = _literals(texts[constants_path])
    ids.append(group_predicate.group(2))
    if not ids or any(not isinstance(literals.get(name), str) or not literals[name] for name in ids):
        raise ContractError("Sub2API group platform constants are unavailable")
    allowed = sorted(set(literals[name] for name in ids))
    rate_hashes = {}
    for function, pointer in (("CreateGroup", ""), ("UpdateGroup", "*")):
        signature = re.search(r"\bfunc(?:\s+\([^)]*\))?\s+" + function + r"\s*\(([^)]*)\)", _mask_comments(texts[service_path]))
        parameter = re.search(r"\b(\w+)\s+\*\s*" + function + r"Input\b", signature.group(1)) if signature else None
        if not parameter:
            raise ContractError("Sub2API group rate input signature changed")
        source_rate = re.escape(parameter.group(1)) + r"\.RateMultiplier"
        body = _go_function_body(texts[service_path], function)
        if pointer:
            outer = re.search(r"if\s+" + source_rate + r"\s*!=\s*nil\s*\{", body)
            if not outer:
                raise ContractError("Sub2API optional group rate guard changed")
            check_body = _brace_body(body, outer.end() - 1)
        else:
            check_body = body
        match = re.search(r"if\s+" + re.escape(pointer) + source_rate + r"\s*<=\s*0\s*\{", check_body)
        if not match or not re.fullmatch(r'return\s+nil\s*,\s*errors\.New\("(?:\\.|[^"\\])*"\)', _brace_body(check_body, match.end() - 1).strip()):
            raise ContractError("Sub2API positive group rate rejection semantics changed")
        rate_hashes[function] = _digest(body.encode())
    pricing_codec = _derive_group_pricing_codec(texts)
    paths.extend(path for path in pricing_codec["source_files"] if path not in paths)
    return {"create": create, "update": update, "verified": True, "pricing_codec": pricing_codec,
            "supported_source_roles": list(roles),
            "custom_bindings": {bindings[0]: {"allowed_values": allowed, "verified": True,
                "source_files": [validation_path, platforms_path, constants_path],
                "registration_sha256": _digest(registration.encode()),
                "membership_sha256": _digest(group_body.encode()), "index_sha256": _digest(index_body.encode())}},
            "business_constraints": {"RateMultiplier": {"exclusive_minimum": 0, "verified": True,
                "create_missing_value": 0, "source_files": [service_path], "owner_sha256": rate_hashes}},
            "source_files": paths, "source_sha256": {path: _digest(texts[path].encode()) for path in paths},
            "scope": "Named group DTO fields, registered group platforms and positive base-rate writes; other business rules and complex codecs are not fully validated"}


def derive_sub2api(texts):
    handler = texts["backend/internal/handler/admin/account_handler.go"]
    structs = go_structs({"handler": handler}, preferred_tag="json")
    required = ("CreateAccountRequest", "UpdateAccountRequest", "BulkUpdateAccountsRequest")
    if any(not structs.get(name) for name in required):
        raise ContractError("Sub2API account DTO schema is unavailable")
    account = texts["backend/internal/service/account.go"]
    extra = {}
    for key, typ in re.findall(r'\.Extra\["([^"]+)"\]\.\(([^)]+)\)', _mask_comments(account)):
        if key in extra and extra[key] != typ:
            raise ContractError("ambiguous Sub2API extra field type")
        extra[key] = typ
    passthrough = {}
    for name, label in (("IsOpenAIPassthroughEnabled", "openai"), ("IsAnthropicAPIKeyPassthroughEnabled", "anthropic")):
        match = re.search(r"func\s+\([^)]*\)\s+" + name + r"\([^)]*\)\s+bool\s*\{", _mask_comments(account))
        if not match:
            raise ContractError("Sub2API passthrough eligibility gate is missing: " + label)
        body = _brace_body(account, match.end() - 1)
        keys = re.findall(r'\.Extra\["([^"]+)"\]\.\(bool\)', body)
        if not keys or "return false" not in body:
            raise ContractError("unrecognized Sub2API passthrough eligibility gate: " + label)
        passthrough[label] = {"extra_keys": keys, "default": False, "gate_source": name,
                              "gate_sha256": _digest(body.encode()), "eligibility_source": body.strip()}
    header = texts["backend/internal/service/account_header_override.go"]
    literals = _literals(header)
    names = ("credKeyHeaderOverrideEnabled", "credKeyHeaderOverrides", "maxHeaderOverrideEntries", "maxHeaderOverrideNameLength", "maxHeaderOverrideValueLength")
    auth_source = texts["backend/internal/service/anthropic_apikey_auth.go"]
    auth = _literals(auth_source)
    domain = _literals(texts["backend/internal/domain/constants.go"])
    auth_names = ("anthropicAPIKeyAuthSchemeExtraKey", "AnthropicAPIKeyAuthSchemeXAPIKey", "AnthropicAPIKeyAuthSchemeAuthorizationBearer")
    if any(name not in auth for name in auth_names) or not domain.get("PlatformAnthropic") or not domain.get("AccountTypeAPIKey"):
        raise ContractError("Sub2API Anthropic account authentication schema is unavailable")
    auth_profile = {"field": auth[auth_names[0]], "allowed_values": [auth[auth_names[1]], auth[auth_names[2]]],
        "default": auth[auth_names[1]], "platform": domain["PlatformAnthropic"], "account_type": domain["AccountTypeAPIKey"],
        "source_file": "backend/internal/service/anthropic_apikey_auth.go"}
    mapping_files = ["backend/internal/service/gateway_forward.go", "backend/internal/service/gateway_count_tokens.go"]
    for path in mapping_files:
        text = _mask_comments(texts[path])
        match = re.search(r"if\s+(?:account\s*!=\s*nil\s*&&\s*)?account.IsAnthropicAPIKeyPassthroughEnabled\(\)\s*\{", text)
        if not match:
            raise ContractError("Anthropic passthrough model mapping gate is unavailable: " + path)
        body = _brace_body(text, match.end() - 1)
        if "account.GetMappedModel(" not in body or "s.replaceModelInBody(" not in body:
            raise ContractError("Anthropic passthrough model mapping behavior changed: " + path)
    scheduling = _mask_comments(texts["backend/internal/service/gateway_scheduling.go"])
    if "account.IsModelSupported(requestedModel)" not in scheduling:
        raise ContractError("Sub2API account model whitelist gate is unavailable")
    passthrough["anthropic"].update(preserves_model_mapping=True, model_mapping_source_files=mapping_files,
                                    model_whitelist_source_file="backend/internal/service/gateway_scheduling.go")
    forwarding_path = "backend/internal/service/gateway_anthropic_passthrough.go"
    forwarding_source = _mask_comments(texts[forwarding_path])
    match = re.search(r"func\s+\([^)]*\)\s+buildUpstreamRequestAnthropicAPIKeyPassthrough\([\s\S]*?\)\s*\([^)]*\)\s*\{", forwarding_source)
    if not match:
        raise ContractError("Anthropic passthrough request builder is unavailable")
    body = _brace_body(forwarding_source, match.end() - 1)
    override_signatures = ("account.ApplyHeaderOverrides(req.Header)",
                           "account.ApplyHeaderOverrides(req.Context(),req.Header)")
    if ("!allowedHeaders[lowerKey]" not in body or "setAnthropicAPIKeyAuthHeader(" not in body
            or not any(signature in re.sub(r"\s+", "", body) for signature in override_signatures)):
        raise ContractError("Anthropic passthrough header forwarding controls changed")
    transformers = re.findall(r"\bbody\s*=\s*(\w+)\(", body)
    transformers += re.findall(r"\bsanitized,\s*changed\s*:=\s*(\w+)\(", body)
    passthrough["anthropic"]["forwarding"] = {
        "source_file": forwarding_path, "request_builder_sha256": _digest(body.encode()),
        "request_body_exact": False, "request_headers_exact": False,
        "body_transformers": sorted(set(transformers)), "allowed_header_filter": "allowedHeaders",
        "removed_request_headers": sorted(set(re.findall(r'req\.Header\.Del\("([^"]+)"\)', body))),
        "documented_header_defaults": dict(re.findall(r'setHeaderRaw\(req\.Header,\s*"([^"]+)",\s*"([^"]+)"\)', body)),
        "account_header_overrides_applied": True,
        "scope": "native request builder performs source-derived sanitization and header policy; passthrough is not byte-for-byte forwarding"}
    auth_profile["preserves_model_mapping"] = True
    openai_auth = derive_openai_passthrough(texts, passthrough)
    capacity = re.sub(r"\s+", "", _go_function_body(account, "EffectiveLoadFactor"))
    if ("ifa.LoadFactor!=nil&&*a.LoadFactor>0{return*a.LoadFactor}" not in capacity
            or "ifa.Concurrency>0{returna.Concurrency}" not in capacity):
        raise ContractError("Sub2API native load factor fallback semantics are unavailable")
    extra[auth_profile["field"]] = "string"
    return {"create_account_fields": structs["CreateAccountRequest"], "update_account_fields": structs["UpdateAccountRequest"],
            "bulk_update_account_fields": structs["BulkUpdateAccountsRequest"],
            "extra_fields": dict(sorted(extra.items())), "passthrough": passthrough,
            "anthropic_auth": auth_profile,
            "openai_auth": openai_auth,
            "capacity": {"load_factor_fallback": "concurrency", "minimum": 1,
                         "verified": True, "source_file": "backend/internal/service/account.go"},
            "header_override": {"constants": {name: literals[name] for name in names if name in literals},
                                "blocked_names": _discover_header_blocked_names(header)},
            "management_routes": derive_management_routes(texts),
            "model_metadata": derive_model_metadata(texts),
            "native_openai_response_mapping": derive_native_openai_response_mapping(texts),
            "credential_fields_observed": sorted(set(re.findall(r'\.Credentials\["([^"]+)"\]', _mask_comments(account)))),
             "credential_schema_scope": "observed source keys; free maps are not a complete DTO schema",
             "group_write_schema": derive_group_write_schema(texts)}


def _discover_header_blocked_names(text):
    """Follow a membership predicate to its string-key deny map, not its name."""
    candidates = []
    for match in re.finditer(r"\bfunc\s+\w+\s*\(\s*(\w+)\s+string\s*\)\s*bool\s*\{", _mask_comments(text)):
        body = re.sub(r"\s+", "", _brace_body(text, match.end() - 1))
        lookup = re.fullmatch(r"_,(\w+):=(\w+)\[" + re.escape(match.group(1)) + r"\];?return\1", body)
        if lookup:
            try:
                candidates.append(_map_keys(text, lookup.group(2)))
            except ContractError:
                pass
    if len(candidates) == 1:
        return candidates[0]
    # Minimal legacy fixtures contain the declarative deny map only. They do
    # not receive a consumer/eligibility positive proof below.
    maps = re.findall(r"\b(\w+)\s*=\s*map\[string\](?:bool|struct\{\})\s*\{", _mask_comments(text))
    if len(maps) == 1:
        return _map_keys(text, maps[0])
    raise ContractError("header override deny-map consumer is unverified")


class _PredicateConstants(dict):
    """Keep qualified constant identity and the actually consumed sources."""
    _qualified_binding=True

    def __init__(self,bindings,sources):
        super().__init__(bindings)
        self._sources=sources
        self.used_source_files=set()

    def __getitem__(self,key):
        value=super().__getitem__(key)
        self.used_source_files.update(self._sources[key])
        return value


class _PredicateFunctions(dict):
    _qualified_binding=True

    def __init__(self,bindings,intrinsics=None):
        super().__init__(bindings)
        self.account_class=None
        self.intrinsics=intrinsics or {}
        self.used_source_files=set()

    def get(self,key,default=None):
        result=super().get(key,default)
        if isinstance(result,list):
            self.used_source_files.update(row["source_path"] for row in result)
        return result


def _source_predicate_environment(texts,inventory,directory):
    """Resolve constants only through their Go package and declared imports."""
    import ast
    from source_compatibility import _end,_lines
    definitions={};functions={}
    modules={str(Path(path).parent).replace("\\","/"):match.group(1)
        for path,text in texts.items() if path.rsplit("/",1)[-1]=="go.mod"
        and (match:=re.search(r"^module\s+(\S+)\s*$",text,re.M))}
    for path,declarations in inventory.items():
        owner=str(Path(path).parent).replace("\\","/")
        for declaration in declarations.values():
            if declaration["kind"]=="func" and owner==directory:
                functions.setdefault(declaration["name"],[]).append(dict(declaration,source_path=path))
            if declaration["kind"]!="const":continue
            raw=list(declaration["source_tokens"])
            body=raw[2:_end(raw,1)] if raw[1:2]==["("] else raw[1:]
            for line in _lines(body):
                if "=" not in line:continue
                at=line.index("=")
                if at in (1,2):definitions.setdefault((owner,line[0]),[]).append((path,line[at+1:]))
    packages={}
    def imported_package(path,prefix):
        key=(path,prefix)
        if key in packages:return packages[key]
        candidates=[]
        for declaration in inventory[path].values():
            if declaration["kind"]!="import":continue
            tokens=declaration["tokens"]
            for index,token in enumerate(tokens):
                package=_request_literal(token)
                if package is None:continue
                alias=tokens[index-1] if index and re.fullmatch(r"\w+",tokens[index-1]) and tokens[index-1]!="import" else package.rsplit("/",1)[-1]
                if alias!=prefix:continue
                candidates.append(package)
        result=next(iter(set(candidates))) if len(set(candidates))==1 else None
        packages[key]=result
        return result
    def imported(path,prefix):
        package=imported_package(path,prefix)
        if package is None:return None
        roots=[(root,module) for root,module in modules.items() if package.startswith(module+"/")]
        if not roots:return None
        width=max(len(module) for _,module in roots)
        candidates={(root+"/"+package[len(module)+1:]).lstrip("./") for root,module in roots if len(module)==width}
        return next(iter(candidates)) if len(candidates)==1 else None
    memo={}
    def resolve(owner,name,trail=()):
        key=(owner,name)
        if key in memo:return memo[key]
        rows=definitions.get(key,[])
        if key in trail or len(trail)>20 or len(rows)!=1:return None
        path,expression=rows[0];result=None
        if len(expression)==1:
            try:value=ast.literal_eval(expression[0])
            except (ValueError,SyntaxError):
                nested=resolve(owner,expression[0],trail+(key,))
                if nested is not None:result=(nested[0],nested[1]|{path})
            else:
                if type(value) in (str,int,float,bool):result=(value,{path})
        elif len(expression)==3 and expression[1]==".":
            target=imported(path,expression[0])
            nested=resolve(target,expression[2],trail+(key,)) if target is not None else None
            if nested is not None:result=(nested[0],nested[1]|{path})
        memo[key]=result
        return result
    bindings={};sources={};ambiguous=set()
    def put(name,value,origins):
        if name in ambiguous:return
        if name in bindings and bindings[name]!=value:
            bindings.pop(name);sources.pop(name);ambiguous.add(name);return
        bindings[name]=value;sources.setdefault(name,set()).update(origins)
    for owner,name in definitions:
        if owner!=directory:continue
        resolved=resolve(owner,name)
        if resolved is not None:put(name,*resolved)
    qualified_packages={}
    for path,declarations in inventory.items():
        if str(Path(path).parent).replace("\\","/")!=directory:continue
        prefixes={}
        for declaration in declarations.values():
            if declaration["kind"]!="func":continue
            tokens=declaration["body"]
            for index in range(len(tokens)-2):
                if tokens[index+1]=="." and re.fullmatch(r"\w+",tokens[index]):
                    package=imported_package(path,tokens[index])
                    if package is not None:qualified_packages.setdefault(tokens[index]+"."+tokens[index+2],set()).add(package)
                    target=imported(path,tokens[index])
                    if target is not None:prefixes[(tokens[index],tokens[index+2])]=target
        for (prefix,name),target in prefixes.items():
            resolved=resolve(target,name)
            if resolved is not None:put(prefix+"."+name,resolved[0],resolved[1]|{path})
    intrinsics={name:"strings."+name.rsplit(".",1)[-1] for name,owners in qualified_packages.items()
        if owners=={"strings"} and name.rsplit(".",1)[-1] in ("TrimSpace","ToLower")}
    return _PredicateFunctions(functions,intrinsics),_PredicateConstants(bindings,sources)


def _pure_go_expression(tokens, values, functions, constants, maps, depth=0):
    """Interpret only finite predicates over source constants; never Go code."""
    from source_compatibility import compact, _end
    tokens = compact(tokens)
    if depth > 16 or not tokens:
        raise ContractError("native eligibility expression is outside verified grammar")
    if tokens[0] == "(" and _end(tokens, 0) == len(tokens) - 1:
        return _pure_go_expression(tokens[1:-1], values, functions, constants, maps, depth + 1)
    for operators in (("||",), ("&&",), ("==", "!=")):
        index, nesting = 0, 0
        while index < len(tokens):
            token = tokens[index]
            if token in ("(", "[", "{"):
                index = _end(tokens, index) + 1
                continue
            if token in operators:
                left = _pure_go_expression(tokens[:index], values, functions, constants, maps, depth + 1)
                right = _pure_go_expression(tokens[index+1:], values, functions, constants, maps, depth + 1)
                return {"||": lambda: bool(left) or bool(right), "&&": lambda: bool(left) and bool(right),
                        "==": lambda: left == right, "!=": lambda: left != right}[token]()
            index += 1
    if tokens[0] == "!":
        return not _pure_go_expression(tokens[1:], values, functions, constants, maps, depth + 1)
    if len(tokens) == 1:
        name = tokens[0]
        if name in ("true", "false", "nil"):
            return {"true": True, "false": False, "nil": None}[name]
        if name in values:
            return values[name]
        if name in constants:
            return constants[name]
        literal = _request_literal(name)
        if literal is not None:
            return literal
    if len(tokens) == 3 and tokens[1] == ".":
        key = "".join(tokens)
        if key in values:
            return values[key]
        if key in constants:
            return constants[key]
        if not getattr(constants,"_qualified_binding",False) and tokens[2] in constants:
            return constants[tokens[2]]
    if len(tokens) > 3 and tokens[1] == "[" and _end(tokens, 1) == len(tokens)-1:
        table = maps.get(tokens[0])
        if table is not None:
            key = _pure_go_expression(tokens[2:-1], values, functions, constants, maps, depth + 1)
            return "source-map-value" if key in table else None
    opening = next((i for i, token in enumerate(tokens) if token == "("), None)
    if opening is not None and _end(tokens, opening) == len(tokens)-1:
        name = "".join(tokens[:opening])
        inner = tokens[opening+1:-1]
        scoped=getattr(functions,"_qualified_binding",False)
        intrinsic=functions.intrinsics.get(name) if scoped else name
        caller=name.rsplit(".",1)[0] if "." in name else None
        if intrinsic in ("strings.TrimSpace", "strings.ToLower") and not (scoped and values.get(caller)=="source-account"):
            value = _pure_go_expression(inner, values, functions, constants, maps, depth + 1)
            return str(value).strip() if intrinsic.endswith("TrimSpace") else str(value).lower()
        callee = name.rsplit(".", 1)[-1]
        if scoped and caller is not None and values.get(caller)!="source-account":
            raise ContractError("native eligibility qualified function import is unverified")
        options = functions.get(callee, [])
        if scoped:
            options=[row for row in options if row.get("receiver")==functions.account_class] if caller is not None else [
                row for row in options if not row.get("receiver")]
        if len(options) == 1:
            declaration = options[0]
            header = declaration["header"]
            at = next(i for i, value in enumerate(header) if value == declaration["name"])+1
            stop = _end(header, at)
            parameter_tokens = header[at+1:stop]
            params = [p[0] for p in _request_calls(("call", "(")+tuple(parameter_tokens)+(")",))[0]["arguments"]] if parameter_tokens else []
            arguments = _request_calls(("call", "(")+tuple(inner)+(")",))[0]["arguments"] if inner else []
            if len(params) != len(arguments):
                raise ContractError("native eligibility call arity is unverified")
            nested = dict(values)
            for parameter, argument in zip(params, arguments):
                nested[parameter] = _pure_go_expression(argument, values, functions, constants, maps, depth+1)
            receiver = declaration.get("receiver_name")
            if receiver:
                caller = name.split(".")[0]
                for field,value in values.items():
                    if field.startswith(caller+"."):
                        nested[receiver+field[len(caller):]]=value
                nested[receiver] = "source-account"
            return _pure_go_body(declaration["body"], nested, functions, constants, maps, depth+1)
    raise ContractError("native eligibility expression is outside verified grammar")


def _pure_go_body(tokens, values, functions, constants, maps, depth=0):
    from source_compatibility import _end, compact
    tokens = list(tokens); index = 0
    while index < len(tokens):
        if tokens[index] in ("\n", ";"):
            index += 1; continue
        if tokens[index] == "if":
            brace = next(i for i in range(index+1,len(tokens)) if tokens[i] == "{")
            stop = _end(tokens,brace)
            if _pure_go_expression(tokens[index+1:brace],values,functions,constants,maps,depth+1):
                return _pure_go_body(tokens[brace+1:stop],values,functions,constants,maps,depth+1)
            index=stop+1;continue
        if tokens[index] == "switch":
            brace = next(i for i in range(index+1,len(tokens)) if tokens[i] == "{");stop=_end(tokens,brace)
            selector=compact(tokens[index+1:brace]);body=tokens[brace+1:stop]
            labels=[i for i,t in enumerate(body) if t in ("case","default")]
            for n,start in enumerate(labels):
                end=labels[n+1] if n+1<len(labels) else len(body);colon=next(i for i in range(start+1,end) if body[i]==":")
                match=body[start]=="default"
                if not match:
                    arguments=_request_calls(("case", "(")+tuple(body[start+1:colon])+(")",))[0]["arguments"]
                    if selector:
                        selected=_pure_go_expression(selector,values,functions,constants,maps,depth+1)
                        match=any(selected==_pure_go_expression(a,values,functions,constants,maps,depth+1) for a in arguments)
                    else:
                        match=any(bool(_pure_go_expression(a,values,functions,constants,maps,depth+1)) for a in arguments)
                if match:return _pure_go_body(body[colon+1:end],values,functions,constants,maps,depth+1)
            raise ContractError("native eligibility switch lacks a result")
        if tokens[index] == "return":
            end=next((i for i in range(index+1,len(tokens)) if tokens[i] in ("\n",";")),len(tokens))
            return _pure_go_expression(tokens[index+1:end],values,functions,constants,maps,depth+1)
        raise ContractError("native eligibility statement is outside verified grammar")
    raise ContractError("native eligibility function lacks a result")


def derive_header_override_roles(texts, derived, *, include_evaluated=False):
    """Discover live credential keys, byte limits and finite platform/type gates."""
    from source_compatibility import go_declarations, compact, SourceShapeError
    records, constants, maps = [], {}, {}
    import ast
    from source_compatibility import _lines, _end
    declarations_by_path={}
    modules={str(Path(p).parent).replace("\\","/"):m.group(1) for p,t in texts.items()
             if p.rsplit("/",1)[-1]=="go.mod" and (m:=re.search(r"^module\s+(\S+)\s*$",t,re.M))}
    constant_definitions={}
    inventory,inventory_errors=_request_source_inventory(texts)
    for path,declarations in inventory.items():
        text=texts[path]
        declarations_by_path[path]=declarations
        directory=str(Path(path).parent).replace("\\","/")
        for declaration in declarations.values():
            if declaration["kind"]=="func":records.append((path,text,dict(declaration,source_file=path,source_directory=directory)))
            if declaration["kind"]=="const":
                raw=list(declaration["source_tokens"])
                body=raw[2:_end(raw,1)] if raw[1:2]==["("] else raw[1:]
                for line in _lines(body):
                    if "=" in line:
                        at=line.index("=")
                        if at in (1,2):constant_definitions[(directory,line[0])]=(path,line[at+1:])
    def constant(directory,name,depth=0):
        if depth>20:return None
        row=constant_definitions.get((directory,name))
        if row is None:return None
        path,expression=row
        if len(expression)==1:
            try:return ast.literal_eval(expression[0])
            except (ValueError,SyntaxError):return constant(directory,expression[0],depth+1)
        if len(expression)==3 and expression[1]==".":
            prefix=expression[0];imports=[]
            for declaration in declarations_by_path[path].values():
                if declaration["kind"]!="import":continue
                tokens=declaration["tokens"]
                for index,token in enumerate(tokens):
                    package=_request_literal(token)
                    if package is not None:
                        alias=tokens[index-1] if index and re.fullmatch(r"\w+",tokens[index-1]) and tokens[index-1]!="import" else package.rsplit("/",1)[-1]
                        if alias==prefix:imports.append(package)
            for package in imports:
                for root,module in modules.items():
                    if package.startswith(module+"/"):
                        target=(root+"/"+package[len(module)+1:]).lstrip("./")
                        value=constant(target,expression[2],depth+1)
                        if value is not None:return value
        return None
    # Values stay package-qualified. A new Config/Platform constant in an
    # unrelated package cannot overwrite the receiver's eligibility values.
    for owner,name in constant_definitions:
        value=constant(owner,name)
        if value is not None:constants[(owner,name)]=value
    # Header map literals are processed after their package constants resolve.
    for path,text in texts.items():
        if not path.endswith(".go") or path.endswith("_test.go"):continue
        directory=str(Path(path).parent).replace("\\","/")
        for match in re.finditer(r"\b(\w+)\s*=\s*map\[string\][^\n{]+\{", _mask_comments(text)):
            body=_brace_body(text,match.end()-1)
            keys=[]
            for token in re.findall(r"(?:^|\n)\s*(\w+|\"[^\"]+\")\s*:",body):
                value=_request_literal(token)
                if value is None:value=constants.get((directory,token))
                if isinstance(value,str):keys.append(value)
            if keys:maps[(directory,match.group(1))]=set(keys)
    applicants=[]
    for path,text,declaration in records:
        body=" ".join(compact(declaration["body"]));receiver=declaration.get("receiver_name")
        if not receiver or "http . Header" not in " ".join(declaration["header"]):continue
        calls=re.findall(re.escape(receiver)+r" \. (\w+) \( \)",body)
        functions={}
        for p,t,d in records:
            if d["source_directory"]==declaration["source_directory"]:functions.setdefault(d["name"],[]).append(d)
        for getter in calls:
            choices=functions.get(getter,[])
            if len(choices)!=1 or "map [ string ] string" not in " ".join(choices[0]["header"]):continue
            if re.search(r"\w+ \[ [^]]+ \] = \[ \] string \{ \w+ \}",body):applicants.append((path,text,declaration,choices[0]))
    if len(applicants)!=1:
        return {"consumer_scope":{"verified":False,"reason":"native_header_consumer_unverified","platforms":[]},
                "eligible_account_types":{}}
    path,text,consumer,getter=applicants[0]
    directory=consumer["source_directory"]
    constants={name:value for (owner,name),value in constants.items() if owner==directory}
    maps={name:value for (owner,name),value in maps.items() if owner==directory}
    functions={}
    for p,t,d in records:
        if d["source_directory"]==directory:functions.setdefault(d["name"],[]).append(d)
    getbody=" ".join(compact(getter["body"]));receiver=getter["receiver_name"]
    map_keys=re.findall(re.escape(receiver)+r" \. (\w+) \[ (\w+|\"[^\"]+\") \]",getbody)
    map_members={member for member,key in map_keys}
    map_fields={_request_literal(key) or constants.get(key) for member,key in map_keys}
    mapping=next(iter(map_fields)) if len(map_fields)==1 else None
    bool_names=re.findall(r"if ! "+re.escape(receiver)+r" \. (\w+) \( \)",getbody)
    if len(bool_names)!=1 or len(functions.get(bool_names[0],[]))!=1:raise ContractError("native header enable gate is unverified")
    enable=functions[bool_names[0]][0];enablebody=" ".join(compact(enable["body"]));er=enable["receiver_name"]
    enabled_keys=re.findall(re.escape(er)+r" \. (\w+) \[ (\w+|\"[^\"]+\") \] \. \( bool \)",enablebody)
    enabled_fields={_request_literal(key) or constants.get(key) for member,key in enabled_keys if member in map_members}
    enabled=next(iter(enabled_fields)) if len(enabled_fields)==1 else None
    gates=re.findall(r"if ! "+re.escape(er)+r" \. (\w+) \( \)",enablebody)
    if not mapping or not enabled or len(gates)!=1 or len(functions.get(gates[0],[]))!=1:
        raise ContractError("native header credential/eligibility role is unverified")
    eligibility=functions[gates[0]][0]
    limits={}
    for n,value in constants.items():
        if type(value) is not int or value<=0:continue
        for variable in re.findall(r"len\(\s*(\w+)\s*\)\s*>\s*"+re.escape(n)+r"\b",_mask_comments(text)):
            if re.search(r"for\s+\w+\s*,\s*\w+\s*:=\s*range\s+"+re.escape(variable)+r"\b",text):limits["entries"]=value
            elif re.search(re.escape(variable)+r"\s*:=\s*strings\.ToLower\(",text):limits["name_bytes"]=value
            elif re.search(re.escape(variable)+r"\s*=\s*strings\.TrimSpace\(",text):limits["value_bytes"]=value
    if set(limits)!={"entries","name_bytes","value_bytes"}:raise ContractError("native header byte limit roles are unverified")
    platforms=set()
    for binding in derived.get("group_write_schema",{}).get("custom_bindings",{}).values():platforms.update(binding.get("allowed_values",[]))
    eligibility_text=" ".join(compact(eligibility["body"]));ar=eligibility["receiver_name"]
    comparisons=re.findall(re.escape(ar)+r" \. (\w+) == (\w+)",eligibility_text)
    platform_members={member for member,name in comparisons if constants.get(name) in platforms}
    type_members={member for member,name in comparisons if isinstance(constants.get(name),str) and constants[name] not in platforms}
    if len(platform_members)!=1 or len(type_members)!=1:raise ContractError("native account platform/type roles are unverified")
    platform_member=next(iter(platform_members));type_member=next(iter(type_members));type_values=set()
    for p,t,d in records:
        b=" ".join(compact(d["body"]));r=d.get("receiver_name")
        if r:
            for name in re.findall(re.escape(r)+r" \. "+re.escape(type_member)+r" == (\w+)",b):
                if isinstance(constants.get(name),str):type_values.add(constants[name])
    if include_evaluated:
        binding=derived.get("create_account_fields",{}).get("type",{}).get("binding","")
        declared=re.search(r"(?:^|,)oneof=([^,]+)",binding)
        if declared is None:raise ContractError("native header declared account types are unverified")
        type_values=set(declared.group(1).split())
    eligible={};evaluated={};used_files={path}
    for platform in sorted(platforms):
        types=[]
        for typ in sorted(type_values):
            values={ar:"source-account",ar+"."+platform_member:platform,ar+"."+type_member:typ}
            decision=_pure_go_body(eligibility["body"],values,functions,constants,maps)
            if include_evaluated and type(decision) is not bool:
                raise ContractError("native header account eligibility did not return bool")
            if decision is True:types.append(typ)
        evaluated[platform]=sorted(type_values)
        if types:eligible[platform]=types
    if not eligible:raise ContractError("native header eligibility produced no supported account types")
    scope={"verified":True,"platforms":sorted(eligible),"source_files":sorted(used_files),
           "source_sha256":{p:_digest(texts[p].encode("utf-8")) for p in sorted(used_files)},
           "consumer_symbol":consumer["name"],"eligibility_symbol":eligibility["name"],
           "scope":"source-derived account eligibility and real outgoing header-map consumer"}
    result={"credential_fields":{"enabled":enabled,"mapping":mapping},"limits":limits,
            "eligible_account_types":eligible,"consumer_scope":scope}
    if include_evaluated:result["evaluated_account_types"]=evaluated
    return result


def derive(kind, texts):
    # Complete Go inventories contain similarly named types in unrelated
    # packages. Existing schema adapters operate only on their explicitly
    # required anchors; capability readers receive the complete corpus.
    complete_texts = texts
    source_bindings={}
    if kind in ("cpa", "sub2api"):
        seed=load_reviewed_bundle().get("contracts",{}).get(kind,{})
        source_hashes={path:_digest(text.encode("utf8")) for path,text in texts.items()}
        selected={}
        for hint in DEFAULT_SOURCES[kind]["files"]:
            path=hint if hint in texts else None
            if path is None:
                digest=seed.get("files",{}).get(hint)
                matches=[p for p,value in source_hashes.items() if digest and value==digest]
                if len(matches)==1:path=matches[0]
            if path is None:
                if (kind,hint) in OPTIONAL_SOURCE_FILES:continue
                raise ContractError("schema role missing or ambiguous after source move: "+hint)
            selected[hint]=texts[path];source_bindings[hint]=path
        texts=selected
    def bind_paths(value):
        if isinstance(value,str):return source_bindings.get(value,value)
        if isinstance(value,list):return [bind_paths(v) for v in value]
        if isinstance(value,dict):return {source_bindings.get(k,k):bind_paths(v) for k,v in value.items()}
        return value
    if kind == "cpamp":
        import cpamp_contract
        try:
            return cpamp_contract.derive(texts)
        except cpamp_contract.CPAMPContractError as error:
            failure = ContractError(str(error))
            if hasattr(error, "source_path"):
                failure.source_path = error.source_path
            raise failure from None
    if kind == "cpa":
        result=bind_paths(derive_cpa(texts))
        from native_option_roles import derive_cpa_option_roles
        result.update(derive_cpa_option_roles(complete_texts,result))
        return bind_paths(result)
    if kind == "sub2api":
        # The account type aliases are needed only by versions with the OAuth-only model restriction.
        account_aliases = "backend/internal/service/domain_constants.go"
        if account_aliases in complete_texts:
            texts[account_aliases] = complete_texts[account_aliases]
        result = bind_paths(derive_sub2api(texts))
        result["header_override"].update(derive_header_override_roles(complete_texts, result))
        from native_option_roles import derive_native_option_roles
        result.update(derive_native_option_roles(complete_texts,result,_pure_go_body))
        result["account_credential_roles"]=derive_account_credential_roles(complete_texts,result)
        return bind_paths(result)
    if kind == "codex":
        schema = _json(texts["codex-rs/core/config.schema.json"])
        definitions = schema.get("definitions", {})
        provider = definitions.get("ModelProviderInfo")
        if not isinstance(provider, dict) or not isinstance(provider.get("properties"), dict) or not provider["properties"].get("wire_api"):
            raise ContractError("Codex provider schema is unavailable")
        source = texts["codex-rs/model-provider-info/src/lib.rs"]
        match = re.search(r"pub enum WireApi\s*\{", source)
        if not match:
            raise ContractError("Codex WireApi source is unavailable")
        wire = _brace_body(source, match.end() - 1)
        package = _json(texts["codex-cli/package.json"])
        return {"provider_schema": provider, "schema_definitions": definitions,
                "config_properties": schema.get("properties", {}), "wire_api_source": wire.strip(),
                "client_version": package.get("version"), "scope": "official Codex provider configuration and wire enum; no server model probing"}
    if kind == "vscode":
        package = _json(texts["package.json"])
        if any(not isinstance(package.get(key), str) for key in ("version", "name", "main")):
            raise ContractError("VS Code host package profile is unavailable")
        return {"client_version": package["version"], "package_name": package["name"], "main": package["main"], "engines": package.get("engines"),
                "scope": "VS Code host metadata only; protocol belongs to each configured extension", "protocol_verified": False}
    if kind == "claude_code":
        version = re.search(r"^##\s+(\d+\.\d+\.\d+)\s*$", texts["CHANGELOG.md"], re.M)
        docs = {path: text for path, text in texts.items() if path.startswith("docs/")}
        if not version or len(docs) != 3:
            raise ContractError("Claude Code documented profile is unavailable")
        envs = sorted(set(re.findall(r"\b(?:ANTHROPIC|CLAUDE_CODE)_[A-Z0-9_]+\b", "\n".join(docs.values()))))
        if not {"ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL"}.issubset(envs):
            raise ContractError("Claude Code gateway/model documentation selectors changed")
        return {"client_version": version.group(1), "documented_environment_fields": envs,
                "scope": "public repository revision and official documentation; closed runtime source is not available",
                "protocol_verified": False, "documents_commit_bound": False}
    raise ContractError("unsupported source adapter")


def _contract_id(snapshot):
    keys = ["format", "kind", "repo", "ref", "commit", "commit_date_utc", "files", "document_urls", "metadata_files", "derived"]
    keys.extend(k for k in ("git_blobs", "source_objects_verified", "go_inventory") if k in snapshot)
    return _digest(_canonical({k: snapshot[k] for k in keys}))


def _publish_json(path, value):
    from native_runtime import _filesystem_path
    path = _filesystem_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(_canonical(value))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _safe_repository_path(path):
    return (isinstance(path, str) and bool(path) and "\\" not in path and ":" not in path
            and not path.startswith("/") and all(part not in ("", ".", "..") for part in path.split("/")))


def fetch_go_inventory(source, revision, fetch):
    """Discover the complete production Go corpus from the immutable Git tree.

    File and package names are data from Git, not an adapter filename table.
    The selected schema anchors remain required, but they no longer delimit
    the request consumers available to capability extraction.
    """
    base = "https://api.github.com/repos/" + source["repo"] + "/git/trees/"
    def listing(sha, recursive):
        value = _json(_get(fetch, base + sha + ("?recursive=1" if recursive else "")))
        if (not re.fullmatch(r"[0-9a-f]{40}", str(value.get("sha", "")))
                or type(value.get("truncated")) is not bool or not isinstance(value.get("tree"), list)):
            raise ContractError("invalid complete source Git inventory")
        result = {}
        for item in value["tree"]:
            if (not isinstance(item, dict) or not _safe_repository_path(item.get("path"))
                    or item["path"] in result or not re.fullmatch(r"[0-9a-f]{40}", str(item.get("sha", "")))):
                raise ContractError("invalid complete source Git inventory entry")
            result[item["path"]] = item
        return result, value["truncated"], value["sha"]
    try:
        entries,truncated,tree_sha=listing(revision["commit"],True)
    except ContractError as error:
        if fetch is public_source_http and str(error) in ("public source unavailable (HTTP 403)","public source unavailable (HTTP 429)"):
            entries,tree_sha=_public_git_tree(source,revision);truncated=False
        else:raise
    if truncated:
        root, cut, tree_sha = listing(revision["commit"], False)
        if cut:
            raise ContractError("complete source root Git directory is truncated")
        entries, pending, visited = {}, [("", root)], set()
        while pending:
            directory, current = pending.pop()
            if directory in visited or len(visited) >= 4096:
                raise ContractError("complete source Git inventory exceeds traversal bound")
            visited.add(directory)
            for name, item in current.items():
                path = directory + ("/" if directory else "") + name
                if item.get("type") == "tree":
                    if item.get("mode") != "040000":
                        raise ContractError("invalid complete source Git directory mode")
                    child, cut, _ = listing(item["sha"], False)
                    if cut:
                        raise ContractError("complete source Git directory is truncated")
                    pending.append((path, child))
                else:
                    entries[path] = dict(item, path=path)
    selected = {}
    scripts = source.get("production_scripts") is True
    required = set(source["files"])
    for path, item in entries.items():
        json_file=source.get("production_json") is True and path.endswith(".json")
        if json_file and path not in required and type(item.get("size")) is int and item["size"]>MAX_SOURCE_BYTES:json_file=False
        source_file = (path.endswith(".go") or path.rsplit("/", 1)[-1] in ("go.mod", "go.sum") or json_file
                       or scripts and (path.endswith((".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".html", ".htm"))
                                       or path.rsplit("/",1)[-1] == "package.json"))
        if path not in required and not source_file:
            continue
        if item.get("type") != "blob" or item.get("mode") not in ("100644", "100755"):
            raise ContractError("Go/schema source is not a regular Git file: " + path)
        size = item.get("size")
        if size is not None and (type(size) is not int or not 0 <= size <= MAX_SOURCE_BYTES):
            raise ContractError("Go/schema source exceeds per-file bound: " + path)
        selected[path] = {"sha": item["sha"], "size": size}
    if not source.get("schema_hints_only") and not required.issubset(selected):
        raise ContractError("required schema source is missing from complete Git inventory")
    modules = sorted(path for path in selected if path.rsplit("/", 1)[-1] == "go.mod")
    packages=sorted(path for path in selected if path.rsplit("/",1)[-1]=="package.json")
    return {"format": 1, "complete": bool(modules or scripts and packages), "tree_sha": tree_sha,
            "files": selected, "module_files": modules,
            "package_files":packages,
            "html_files":sorted(path for path in selected if path.endswith((".html", ".htm"))),
            "production_script_files":sorted(path for path in selected if path.endswith((".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue"))
                and not any(x in path for x in (".test.",".spec.","/__tests__/"))),
            "production_files": sorted(path for path in selected if path.endswith(".go") and not path.endswith("_test.go"))}


def _read_go_archive(source, revision, inventory, fetch):
    """Read verified regular members only; never extract or execute an archive."""
    url = "https://codeload.github.com/" + source["repo"] + "/tar.gz/" + revision["commit"]
    transport = public_source_bytes if fetch is public_source_http else fetch
    try:
        status, raw = transport("GET", _url(url), timeout=60)
    except ContractError:
        raise
    except Exception:
        raise ContractError("complete source archive request failed") from None
    if status != 200 or not isinstance(raw, bytes) or not raw or len(raw) > MAX_SOURCE_ARCHIVE_BYTES:
        raise ContractError("complete source archive unavailable or exceeds compressed bound")
    selected, texts, archive_root, expanded = inventory["files"], {}, None, 0
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
            for member in archive:
                name = member.name.rstrip("/")
                if not _safe_repository_path(name):
                    raise ContractError("unsafe complete source archive path")
                parts = name.split("/", 1)
                if archive_root is None:
                    archive_root = parts[0]
                if parts[0] != archive_root or not archive_root.endswith("-" + revision["commit"]):
                    raise ContractError("complete source archive root does not match commit")
                if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                    raise ContractError("complete source archive contains a non-regular link/device")
                expanded += member.size
                if expanded > MAX_SOURCE_ARCHIVE_EXPANDED_BYTES or member.size < 0:
                    raise ContractError("complete source archive exceeds expanded bound")
                if len(parts) == 1 or parts[1] not in selected:
                    continue
                path = parts[1]
                if not member.isfile() or path in texts or member.size > MAX_SOURCE_BYTES:
                    raise ContractError("duplicate or non-regular complete source archive member")
                stream = archive.extractfile(member)
                if stream is None:
                    raise ContractError("complete source archive member cannot be read")
                data = stream.read(MAX_SOURCE_BYTES + 1)
                expected = selected[path]
                if (len(data) != member.size or len(data) > MAX_SOURCE_BYTES
                        or expected["size"] is not None and len(data) != expected["size"]
                        or git_blob_digest(data) != expected["sha"]):
                    raise ContractError("complete source archive bytes differ from Git blob: " + path)
                texts[path] = data.decode("utf-8")
    except (tarfile.TarError, OSError, UnicodeError):
        raise ContractError("complete source archive is invalid") from None
    if set(texts) != set(selected):
        raise ContractError("complete source archive omits inventoried Go/schema members")
    return texts


def _go_module_evidence(inventory, texts):
    modules = {}
    for path in inventory["module_files"]:
        declaration = re.search(r"^module\s+([^\s]+)\s*$", texts[path], re.M)
        if declaration is None:
            raise ContractError("complete source Go module identity is unavailable")
        modules[path] = {"module": declaration.group(1), "sha256": _digest(texts[path].encode("utf-8"))}
    packages={}
    for path in inventory.get("package_files",[]):
        data=_json(texts[path]);packages[path]={"name":data.get("name"),"version":data.get("version"),
            "sha256":_digest(texts[path].encode("utf-8"))}
    return {"format": 1, "complete": bool(modules), "tree_sha": inventory["tree_sha"],
            "module_version_identity_verified": True, "modules": modules,
            "production_files": inventory["production_files"],
            "production_script_files":inventory.get("production_script_files",[]),
            "production_html_files": [path for path in inventory.get("html_files", []) if re.search(
                r"<script\b|\bon\w+\s*=|javascript\s*:|\b(?:src|href)\s*=\s*['\"][^'\"]+\.(?:m?js|ts)(?:[?'\"])",
                texts[path], re.I)],
            "packages":packages,
            "inventory_sha256": _digest(_canonical(inventory["files"])),
            "scope": "complete immutable repository Go/module inventory; external imports are not executed"}


def fetch_snapshot(cache_root, kind, source, fetch=public_source_http, now=None):
    source = _spec(kind, source)
    now = time.time() if now is None else now
    if type(now) not in (int, float) or not math.isfinite(now) or now < 0:
        raise ContractError("invalid contract extraction time")
    revision = resolve_revision(source, fetch)
    cached = load_snapshot(cache_root, kind, revision["commit"], now)
    complete_go = kind in ("cpa", "sub2api", "cpamp")
    if kind in ("sub2api", "cpamp"):
        source.update(production_scripts=True)
    if kind in ("cpa","sub2api","cpamp"):
        source.update(schema_hints_only=True)
    if kind in ("cpa","cpamp"):source.update(production_json=True)
    inventory = None
    if complete_go:
        try:
            inventory = fetch_go_inventory(source, revision, fetch)
        except ContractError:
            seed = load_reviewed_bundle().get("contracts", {}).get(kind, {})
            if (seed.get("repo") != source["repo"] or seed.get("commit") != revision["commit"]
                    or seed.get("source_objects_verified") is not True):
                raise
            # A same-commit reviewed schema can still be read after fresh ref
            # discovery. It is explicitly not a complete request inventory,
            # so no complete consumer proof can be issued from this fallback.
            inventory = {"complete": False}
        # Non-module synthetic source fixtures deliberately remain selected
        # source proofs. They cannot issue a complete request closure.
        complete_go = inventory["complete"]
        if complete_go:
            source["files"] = sorted(inventory["files"])
            if (cached and cached.get("repo")==source["repo"] and cached.get("ref")==source["ref"]
                    and cached.get("go_inventory",{}).get("complete") is True
                    and cached.get("go_inventory",{}).get("tree_sha")==inventory["tree_sha"]
                    and cached.get("git_blobs")=={path:info["sha"] for path,info in inventory["files"].items()}
                    and not source["documents"]):
                # Fresh ref + fresh immutable tree + rehashed cached bytes and
                # current parser output are sufficient. Re-downloading the
                # same archive would add latency without new evidence.
                return cached
    if complete_go:
        blobs = {path: info["sha"] for path, info in inventory["files"].items()}
    elif (cached and cached.get("repo") == source["repo"] and cached.get("source_objects_verified") is True
            and set(cached.get("git_blobs", {})) == set(source["files"])):
        blobs = cached["git_blobs"]
    else:
        # A packaged reviewed Git object identity remains valid at its exact
        # immutable commit. Every selected source byte is downloaded again and
        # checked against that object; a fresh ref never promotes stale bytes.
        seed = load_reviewed_bundle().get("contracts", {}).get(kind, {})
        known = seed.get("git_blobs", {})
        if (seed.get("repo") == source["repo"] and seed.get("commit") == revision["commit"]
                and seed.get("source_objects_verified") is True and set(known) == set(source["files"])
                and all(re.fullmatch(r"[0-9a-f]{40}", str(value)) for value in known.values())):
            blobs = copy.deepcopy(known)
            if revision.get("commit_date_utc") is None:
                revision["commit_date_utc"] = seed.get("commit_date_utc")
        else:
            blobs = fetch_git_blobs(source, revision, fetch)
    from native_runtime import _filesystem_path
    base = _filesystem_path(cache_root) / "dynamic-contracts" / kind / revision["commit"]
    base.mkdir(parents=True, exist_ok=True)
    # A generation is invisible to readers until CURRENT.json is committed.
    # Stage directly in its unique final directory: Windows can deny a rename
    # of a freshly populated directory while scanners still hold a child open.
    generation = uuid.uuid4().hex
    stage = base / generation
    stage.mkdir()
    phase = "source_fetch"
    hashes = {}
    try:
        if complete_go:
            texts = _read_go_archive(source, revision, inventory, fetch)
            blobs = {path: info["sha"] for path, info in inventory["files"].items()}
            requests = []
        else:
            texts = {}
            requests = [(path, "https://raw.githubusercontent.com/" + source["repo"] + "/" + revision["commit"] + "/" + path) for path in source["files"]]
        requests.extend(source["documents"].items())
        def read(item):
            path, url = item
            try:
                return path, _get(fetch, url)
            except ContractError as error:
                raise ContractError(kind + ": " + path + ": " + str(error)) from None
        with ThreadPoolExecutor(max_workers=4) as pool:
            texts.update(dict(pool.map(read, requests)))
        phase = "source_derive"
        derived = _run_pure_parser(derive,kind,texts)
        phase = "source_write"
        hashes = {}
        for path, text in texts.items():
            raw = text.encode("utf-8")
            if path in blobs and git_blob_digest(raw) != blobs[path]:
                raise ContractError(kind + ": " + path + ": source bytes differ from the official Git blob")
            target = stage.joinpath(*path.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            hashes[path] = _digest(raw)
        manifest = dict(revision, format=FORMAT, kind=kind, extracted_at=now, files=hashes,
                        document_urls=source["documents"], metadata_files=source["metadata_files"], derived=derived,
                        git_blobs=blobs, source_objects_verified=True)
        if complete_go:
            manifest["go_inventory"] = _go_module_evidence(inventory, texts)
        manifest["contract_id"] = _contract_id(manifest)
        phase = "manifest"
        _publish_json(stage / "manifest.json", manifest)
        phase = "source_verify"
        _read_bound_source_files(stage, hashes, blobs)
        phase = "current_pointer"
        _publish_json(base / "CURRENT.json", generation)
        return dict(manifest, root=str(stage))
    except Exception as error:
        # Prior generations and CURRENT stay intact. Keep failed public source
        # bytes as diagnostic evidence; they cannot become authority by name.
        try:
            evidence = {}
            if phase == "source_derive":
                evidence = {"kind": kind, "repo": source["repo"], "observed_commit": revision["commit"],
                            "phase": phase, "write_authority": False}
                if complete_go:
                    evidence["tree_sha"] = inventory.get("tree_sha")
                metadata_path = getattr(error, "source_path", None)
                if _safe_repository_path(metadata_path):
                    evidence["metadata_file"] = metadata_path
                    if metadata_path in texts:
                        raw = texts[metadata_path].encode("utf8")
                        evidence.update(source_sha256=_digest(raw), git_blob=blobs.get(metadata_path),
                                        git_blob_verified=git_blob_digest(raw) == blobs.get(metadata_path))
                if isinstance(error, ContractError):
                    error.source_failure = evidence
            _publish_json(base / ("FAILED-" + generation + ".json"), {
                "format": FORMAT, "kind": kind, "repo": source["repo"], "commit": revision["commit"],
                "generation": generation, "state": "unpublished_failed_generation", "phase": phase,
                "error_type": type(error).__name__, "error": str(error)[:1000], "expected_file_hashes": hashes,
                "source_failure": evidence})
        except (OSError, ContractError):
            pass
        raise


def _read_bound_source_files(root,hashes,blobs,*,workers=12):
    """Read every bound byte concurrently; timestamps grant no authority."""
    root=Path(root).resolve(strict=True)
    if not isinstance(hashes,dict) or not isinstance(blobs,dict) or not set(blobs).issubset(hashes):
        raise ContractError("source file identities are incomplete")
    def read(item):
        relative,digest=item
        if not _safe_repository_path(relative) or not re.fullmatch(r"[0-9a-f]{64}",str(digest)):
            raise ContractError("source path/hash is invalid")
        path=root.joinpath(*relative.split("/")).resolve(strict=True)
        if not path.is_relative_to(root) or path.stat().st_size>MAX_SOURCE_BYTES:
            raise ContractError("source path escaped its root or exceeded its size bound")
        with path.open("rb") as stream:raw=stream.read(MAX_SOURCE_BYTES+1)
        if len(raw)>MAX_SOURCE_BYTES or _digest(raw)!=digest:raise ContractError("source bytes changed")
        if relative in blobs and (not re.fullmatch(r"[0-9a-f]{40}",str(blobs[relative])) or git_blob_digest(raw)!=blobs[relative]):
            raise ContractError("source Git blob bytes changed")
        return relative,raw.decode("utf8")
    with ThreadPoolExecutor(max_workers=max(1,min(workers,len(hashes) or 1))) as pool:
        return dict(pool.map(read,hashes.items()))


def _parser_dependency_bindings(parser, namespaces):
    """Follow parser/helper references; unrelated IO verifiers are not inputs.

    Python helpers include referenced globals/imports in nested code as well.
    Opaque state disables memoization regardless of module origin. Downloaded
    source is data and is never executed by this dependency inspection.
    """
    root=Path(__file__).resolve().parent
    seen=set();bindings=[];opaque=False;unsafe=False
    class Uncacheable:
        __hash__=None
    def data(value,trail=()):
        nonlocal unsafe
        if unsafe:return Uncacheable()
        if isinstance(value,_ParserScratchCache):
            if type(value) is not _ParserScratchCache or vars(value):
                unsafe=True;return Uncacheable()
            # Its exact private accessor always routes this pure transaction
            # to a new ContextVar map; shared cache contents are never inputs.
            for member in vars(_ParserScratchCache).values():
                if callable(member):visit(member)
            return ("scratch-cache",id(value),_ParserScratchCache)
        if value is _PURE_PARSER_CONTEXT:return ("parser-context",id(value),_pure_parser_transaction.__code__)
        if value is None or type(value) in (bool,int,str,bytes):return (type(value),value)
        if type(value) is object:return (object,id(value))
        if type(value) is float and math.isfinite(value):return (float,value)
        if id(value) in trail:unsafe=True;return Uncacheable()
        if type(value) in (dict,list,tuple,set,frozenset):
            trail=trail+(id(value),)
            if isinstance(value,dict):
                try:items=tuple(value.items())
                except RuntimeError:unsafe=True;return Uncacheable()
                return (type(value),tuple(sorted(((data(k,trail),data(v,trail)) for k,v in items),key=repr)))
            values=tuple(data(v,trail) for v in value)
            return (type(value),tuple(sorted(values,key=repr)) if isinstance(value,(set,frozenset)) else values)
        if callable(value):visit(value);return ("callable-data",value,getattr(value,"__code__",None))
        if isinstance(value,re.Pattern):return ("regex",value.pattern,value.flags)
        unsafe=True;return Uncacheable()
    def own(filename):
        try:return Path(filename).resolve().is_relative_to(root)
        except (OSError,ValueError,TypeError):return False
    def visit(value):
        nonlocal opaque,unsafe
        if unsafe:return
        if id(value) in seen:return
        seen.add(id(value))
        if isinstance(value,getattr(functools,"_lru_cache_wrapper",())):
            bindings.append((value,None))
            visit(value.__wrapped__)
            return
        function=value.__func__ if isinstance(value,types.MethodType) else value
        if isinstance(function,types.FunctionType):
            code=function.__code__;bindings.append((value,code))
            bindings.append(("defaults",data(function.__defaults__),data(function.__kwdefaults__)))
            if isinstance(value,types.MethodType):bindings.append(("bound-owner",data(value.__self__)))
            for cell in function.__closure__ or ():
                try:bindings.append(("closure",data(cell.cell_contents)))
                except ValueError:unsafe=True;bindings.append(Uncacheable())
            # This function is an explicit parsed-input boundary: its entire
            # returned seed is separately hashed in the environment key.
            if function is load_reviewed_bundle:return
            codes=[]
            def nested(current):
                codes.append(current)
                for constant in current.co_consts:
                    if isinstance(constant,types.CodeType):nested(constant)
            nested(code)
            instructions=[instruction for current in codes for instruction in dis.get_instructions(current)]
            names={name for current in codes for name in current.co_names}
            global_names={instruction.argval for instruction in instructions if instruction.opname in ("LOAD_GLOBAL","LOAD_NAME")}
            for name in global_names:
                referred=function.__globals__.get(name)
                if callable(referred):visit(referred)
                elif isinstance(referred,types.ModuleType):module(referred,names)
                elif name in function.__globals__:bindings.append(("global",name,data(referred)))
            for instruction in instructions:
                if instruction.opname=="IMPORT_NAME":
                    name=instruction.argval
                    # Imports are static references in our own parser code.
                    # Missing/opaque imports cannot justify a narrower key.
                    try:module(importlib.import_module(name),names)
                    except (ImportError,ValueError,TypeError):opaque=True
            return
        if isinstance(value,type):
            bindings.append((value,None))
            owner=importlib.import_module(value.__module__)
            if own(getattr(owner,"__file__",None)):
                for name,member in vars(value).items():
                    member=member.__func__ if isinstance(member,(staticmethod,classmethod)) else member
                    if callable(member):visit(member)
                    elif name not in ("__module__","__doc__","__dict__","__weakref__"):
                        bindings.append(("class-data",value,name,data(member)))
            return
        if callable(value):
            bindings.append((value,getattr(value,"__code__",None)))
            if not isinstance(value,(types.BuiltinFunctionType,types.BuiltinMethodType,
                    types.MethodDescriptorType,types.WrapperDescriptorType)):
                opaque=True;unsafe=True
    def module(value,names):
        for name in names:
            referred=vars(value).get(name)
            if callable(referred):visit(referred)
            elif name in vars(value) and not isinstance(referred,types.ModuleType):bindings.append(("module-data",value.__name__,name,data(referred)))
    visit(parser)
    if opaque:
        bindings.append(tuple(tuple((name,value,getattr(value,"__code__",None))
            for name,value in sorted(namespace.items()) if callable(value)) for namespace in namespaces))
    if unsafe:bindings.append(Uncacheable())
    return tuple(bindings)


def _snapshot_parser_environment(kind):
    """Bind pure parsing to its current seed, selectors and helper functions."""
    import upstream_contract
    import source_compatibility
    import native_option_roles
    import cpamp_contract
    namespaces = (globals(), vars(upstream_contract), vars(source_compatibility),
                  vars(native_option_roles), vars(cpamp_contract))
    bindings = _parser_dependency_bindings(derive,namespaces)
    return (_digest(_canonical(load_reviewed_bundle())),
            _digest(_canonical(DEFAULT_SOURCES[kind])), bindings)


def _parse_verified_snapshot(snapshot, texts):
    """Memoize only pure parsing after the caller has freshly verified bytes.

    Both callers retain their source-byte and metadata checks. This helper
    grants no current-source, target-write or time authority.
    """
    kind = snapshot["kind"]
    identity = _contract_id(snapshot)
    if identity != snapshot.get("contract_id") or set(texts) != set(snapshot["files"]):
        raise ContractError("verified parser input identity is incomplete")
    import native_option_roles as _native_option_roles
    import source_compatibility as _source_compatibility
    parser = derive
    environment = _snapshot_parser_environment(kind)
    # A process-local key keeps callable/code-object identity exact.  The
    # on-disk key uses source/parser bytes only, so a completed parse can be
    # reused by the next invocation without trusting a mutable in-memory
    # function address.
    # Treat that disk entry as a candidate until this process has validated
    # the current parser environment, including mutable helper dependencies.
    code_digest = hashlib.sha256(
        (Path(__file__).read_bytes() + Path(_source_compatibility.__file__).read_bytes()
         + Path(_native_option_roles.__file__).read_bytes())
    ).hexdigest()
    cache_path = None
    cached_file = None
    root = snapshot.get("root")
    if isinstance(root, str) and root:
        cache_path = Path(root) / ("parsed-" + kind + "-" + code_digest[:32] + ".json")
        try:
            cached_file = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            pass
    # The pure parser receives kind/texts, so verified copies at different
    # roots have identical inputs. Every caller still validates its own root.
    key = (kind, identity, parser, environment)
    try:
        hash(key)
    except TypeError:
        # An opaque mutable callable cannot be a verified memoization key.
        return copy.deepcopy(_run_pure_parser(parser,kind,texts))
    with _PARSED_SNAPSHOT_CACHE_LOCK:
        parsed = _PARSED_SNAPSHOT_CACHE.get(key)
        if parsed is None:
            parsed = _run_pure_parser(parser,kind,texts)
            if _snapshot_parser_environment(kind) != environment or derive is not parser:
                raise ContractError("snapshot parser environment changed during parsing")
            _PARSED_SNAPSHOT_CACHE[key] = copy.deepcopy(parsed)
            if cache_path is not None and not (
                    isinstance(cached_file, dict) and cached_file.get("contract_id") == identity
                    and cached_file.get("derived") == parsed):
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=cache_path.parent,
                            prefix=cache_path.name + ".", suffix=".tmp", delete=False) as handle:
                        temporary = Path(handle.name)
                        json.dump({"format": 1, "contract_id": identity, "derived": parsed},
                                  handle, ensure_ascii=False, sort_keys=True)
                        handle.write("\n")
                    temporary.replace(cache_path)
                except (OSError, ValueError, TypeError):
                    pass
                finally:
                    if temporary is not None:
                        try:
                            temporary.unlink(missing_ok=True)
                        except OSError:
                            pass
        _PARSED_SNAPSHOT_CACHE.move_to_end(key)
        while len(_PARSED_SNAPSHOT_CACHE) > _PARSED_SNAPSHOT_CACHE_LIMIT:
            _PARSED_SNAPSHOT_CACHE.popitem(last=False)
        return copy.deepcopy(parsed)


def load_snapshot(cache_root, kind, commit, now=None, *, include_texts=False, reviewed_root=None):
    now = time.time() if now is None else now
    if kind not in DEFAULT_SOURCES or not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        return None
    from native_runtime import _filesystem_path
    base = _filesystem_path(cache_root) / "dynamic-contracts" / kind / commit
    try:
        pointer_raw=(base/"CURRENT.json").read_bytes()
        generation = json.loads(pointer_raw.decode("utf-8"))
        if not isinstance(generation, str) or not re.fullmatch(r"[0-9a-f]{32}", generation):
            return None
        root = base / generation
        if reviewed_root is not None:
            # A report can still name the preceding immutable generation after
            # a refresh. Keep the CURRENT pointer in the transaction checks.
            pinned = _filesystem_path(reviewed_root)
            if pinned.parent != base or not re.fullmatch(r"[0-9a-f]{32}", pinned.name):
                return None
            root = base / pinned.name
            if root.resolve(strict=True) != base.resolve(strict=True) / pinned.name:
                return None
        manifest_raw=(root/"manifest.json").read_bytes()
        manifest = _json(manifest_raw.decode("utf-8"))
        if manifest.get("format") != FORMAT or manifest.get("kind") != kind or manifest.get("commit") != commit:
            return None
        if not isinstance(manifest.get("files"), dict) or not isinstance(manifest.get("document_urls"), dict) or not isinstance(manifest.get("derived"), dict):
            return None
        source = _spec(kind, {"repo": manifest.get("repo"), "ref": manifest.get("ref"),
                "files": [p for p in manifest.get("files", {}) if p not in manifest.get("document_urls", {})],
                "documents": manifest.get("document_urls", {}), "metadata_files": manifest.get("metadata_files", [])})
        stamp = manifest.get("extracted_at")
        if type(stamp) not in (int, float) or not math.isfinite(stamp) or not 0 <= stamp <= now + 300:
            return None
        blobs = manifest.get("git_blobs")
        if (manifest.get("source_objects_verified") is not True or not isinstance(blobs, dict)
                or set(blobs) != set(source["files"])):
            return None
        identity = _contract_id(manifest)
        if identity != manifest.get("contract_id"):
            return None
        store,reuse=_source_data_store()
        byte_store = store
        byte_key = (str(root), _digest(pointer_raw), _digest(manifest_raw))
        cached_texts = (byte_store.get("source_texts", {}).get(byte_key)
                       if byte_store is not None and reuse else None)
        key=_source_snapshot_key(base.parents[2],kind,commit,root,pointer_raw,manifest_raw) if store is not None else None
        if key is not None:
            try:hash(key)
            except TypeError:store=None;reuse=False;key=None
        if reuse and key in store["snapshots"]:
            snapshot,texts=store["snapshots"][key]
            snapshot=copy.deepcopy(snapshot)
            return (snapshot,dict(texts)) if include_texts else snapshot
        texts = (dict(cached_texts[2]) if cached_texts is not None
                 else _read_bound_source_files(root,manifest["files"],blobs))
        if byte_store is not None:
            byte_store.setdefault("source_texts", {})[byte_key] = (
                copy.deepcopy(manifest["files"]), copy.deepcopy(blobs), dict(texts))
        # Only parsing is memoized. Pointer/manifest validation and every source
        # byte's SHA256 and Git blob identity are checked before reaching here.
        # Including the parser object invalidates memoization in tests or when
        # the active parser is replaced; callers never receive cached objects.
        parsed = _parse_verified_snapshot(dict(manifest, root=str(root)), texts)
        if parsed != manifest.get("derived"):
            return None
        snapshot=dict(manifest, root=str(root))
        if store is not None:store["snapshots"][key]=(copy.deepcopy(snapshot),dict(texts))
        return (snapshot,texts) if include_texts else snapshot
    except (ContractError,OSError, ValueError, TypeError, KeyError, UnicodeError):
        return None


def load_reviewed_bundle(path=None):
    try:
        from native_runtime import _filesystem_path
        source=_filesystem_path(path or _BUNDLE)
        store,reuse=_source_data_store()
        identity=os.path.normcase(str(source.resolve()))
        if reuse and identity in store["seeds"]:
            return copy.deepcopy(store["seeds"][identity][1])
        raw=source.read_bytes()
        bundle = _json(raw.decode("utf-8"))
        if bundle.get("format") != FORMAT or not isinstance(bundle.get("contracts"), dict):
            raise ContractError("reviewed source contract seed is invalid")
        # 种子文件里各来源的 root 存的是相对种子文件所在目录的路径，加载时在这里还原成绝对路径。
        # 文件要进版本库，不能把生成它的那台机器的绝对路径（含用户名）带出去；root 不参与
        # contract_id，所以这不影响下面的身份校验。旧文件里的绝对路径照原样使用。
        for contract in bundle["contracts"].values():
            located = contract.get("root") if isinstance(contract, dict) else None
            if isinstance(located, str) and located and not os.path.isabs(located) and not located.startswith("\\\\"):
                contract["root"] = str(_filesystem_path(source.parent / located))
        for kind, contract in bundle["contracts"].items():
            if kind not in DEFAULT_SOURCES or not isinstance(contract, dict) or contract.get("kind") != kind or _contract_id(contract) != contract.get("contract_id"):
                raise ContractError("reviewed source contract seed identity is invalid")
        if store is not None:store["seeds"][identity]=(_digest(raw),copy.deepcopy(bundle))
        return bundle
    except (OSError, UnicodeError, KeyError, TypeError):
        raise ContractError("reviewed source contract seed is unavailable") from None


def _compatible_schema(reviewed, candidate):
    """Allow optional properties while preserving existing schema constraints."""
    if reviewed == candidate:
        return True
    if not isinstance(reviewed, dict) or not isinstance(candidate, dict):
        return False
    annotations = {"description", "title", "$comment", "examples"}
    before = {key: value for key, value in reviewed.items() if key not in annotations | {"properties"}}
    after = {key: value for key, value in candidate.items() if key not in annotations | {"properties"}}
    if before != after:
        return False
    old_properties, new_properties = reviewed.get("properties", {}), candidate.get("properties", {})
    if not isinstance(old_properties, dict) or not isinstance(new_properties, dict):
        return False
    if not all(key in new_properties and _compatible_schema(value, new_properties[key])
               for key, value in old_properties.items()):
        return False
    required = candidate.get("required", [])
    return (isinstance(required, list) and all(isinstance(key, str) for key in required)
            and not (set(new_properties) - set(old_properties)) & set(required))


def _provider_schema_closure(derived):
    """Include every referenced provider definition; unrelated settings stay data."""
    if not isinstance(derived, dict) or not isinstance(derived.get("provider_schema"), dict):
        return None
    definitions = derived.get("schema_definitions")
    if not isinstance(definitions, dict):
        return None
    closure = {"ModelProviderInfo": derived["provider_schema"]}
    pending = [derived["provider_schema"]]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(node)
        elif isinstance(node, dict):
            reference = node.get("$ref")
            if reference is not None:
                if not isinstance(reference, str) or not reference.startswith("#/definitions/"):
                    return None
                name = reference[len("#/definitions/"):]
                if name not in definitions or not isinstance(definitions[name], dict):
                    return None
                if name not in closure:
                    closure[name] = definitions[name]
                    pending.append(definitions[name])
            pending.extend(value for key, value in node.items() if key != "$ref")
    return closure


def _compatible_codex_schema(reviewed, candidate):
    before, after = reviewed.get("derived", {}), candidate.get("derived", {})
    if before.get("wire_api_source") != after.get("wire_api_source"):
        return False
    old_closure, new_closure = _provider_schema_closure(before), _provider_schema_closure(after)
    return (old_closure is not None and new_closure is not None
            and all(key in new_closure and _compatible_schema(value, new_closure[key])
                    for key, value in old_closure.items()))


def _compatible_cpa_catalog(reviewed, candidate):
    before, after = reviewed.get("derived", {}), candidate.get("derived", {})
    return (isinstance(before, dict) and isinstance(after, dict)
            and isinstance(after.get("model_catalog"), dict)
            and {key: value for key, value in before.items() if key != "model_catalog"}
            == {key: value for key, value in after.items() if key != "model_catalog"})


def _verified_source_texts(snapshot):
    """Read only SHA/Git-blob bound immutable downloads, never a checkout."""
    try:
        root = Path(snapshot["root"]).resolve(strict=True)
        files, blobs = snapshot["files"], snapshot["git_blobs"]
        if snapshot.get("source_objects_verified") is not True or set(files) != set(blobs):
            return None
        store,reuse=_source_data_store()
        if reuse:
            from native_runtime import _filesystem_path
            identity=os.path.normcase(str(_filesystem_path(root).resolve()))
            for key,(cached,texts) in store["snapshots"].items():
                if (key[3]==identity and cached.get("kind")==snapshot.get("kind")
                        and cached.get("commit")==snapshot.get("commit")
                        and cached.get("contract_id")==snapshot.get("contract_id")
                        and cached["files"]==files and cached["git_blobs"]==blobs
                        and _digest((root.parent/"CURRENT.json").read_bytes())==key[4]
                        and _digest((root/"manifest.json").read_bytes())==key[5]
                        and derive is key[6] and _snapshot_parser_environment(cached["kind"])==key[7]):
                    return dict(texts)
        return _read_bound_source_files(root,files,blobs)
    except (ContractError,OSError, ValueError, TypeError, KeyError, UnicodeError):
        return None


def model_boolean_candidates(derived):
    """Find model booleans from the current schema, excluding proven alias flags."""
    try:
        structs, sections = derived["structs"], derived["managed_sections"]
        response = derived["model_response_mapping"]
        model_structs = response["flag_fields"]
        if not isinstance(model_structs, dict) or not model_structs:
            raise ContractError("source model struct roles are unavailable")
        covered = model_structs if response.get("verified") is True else {}
        result = {}
        for section, account in sections.items():
            arrays = [(field, info) for field, info in account["fields"].items()
                      if info["type"].startswith("[]") and info["type"][2:] in model_structs]
            if not arrays:
                result[section] = {}
                continue
            if len(arrays) != 1:
                raise ContractError("source model array role is ambiguous")
            model_field, models = arrays[0]
            name = models["type"][2:]
            result[section] = {field: dict(info, model_struct=name, model_field=model_field)
                for field, info in structs[name].items()
                if info["type"] in ("bool", "*bool") and covered.get(name) != field}
        return result
    except (KeyError, TypeError, AttributeError):
        raise ContractError("source model boolean schema is unavailable") from None


def derive_model_boolean_roles(texts, derived):
    """Identify boolean model getters by receiver/returned field, never a name list.

    A getter establishes source behavior that cannot be implemented by keeping
    the declaration in an audit snapshot. No native consumer is inferred from
    a similarly named target field or from user-supplied capability settings.
    """
    candidates = model_boolean_candidates(derived)
    roles = {section: {field: {"source_field": info["source_field"],
                              "model_struct": info["model_struct"], "model_field": info["model_field"], "getter": None,
                              "source_file": None, "direct_field_getter": False,
                              "native_consumer_verified": False}
                       for field, info in fields.items()}
             for section, fields in candidates.items()}
    for path, text in texts.items():
        if not path.endswith(".go"):
            continue
        clean = _mask_comments(text)
        for match in re.finditer(
                r"\bfunc\s*\(\s*(\w+)\s+\*?(\w+)\s*\)\s*(\w+)\s*\(\s*\)\s*bool\s*\{", clean):
            receiver, model_struct, getter = match.group(1, 2, 3)
            body = _brace_body(clean, match.end() - 1)
            members = set(re.findall(r"\b" + re.escape(receiver) + r"\.(\w+)\b", body))
            for section, fields in candidates.items():
                for field, info in fields.items():
                    if info["model_struct"] != model_struct or info["source_field"] not in members:
                        continue
                    role = {"source_field": info["source_field"], "model_struct": model_struct,
                            "model_field": info["model_field"],
                            "getter": getter, "source_file": path,
                            "direct_field_getter": re.fullmatch(r"\s*return\s+" + re.escape(receiver)
                                + r"\." + re.escape(info["source_field"]) + r"\s*", body) is not None,
                            "native_consumer_verified": False}
                    if roles[section][field]["getter"] is not None and roles[section][field] != role:
                        raise ContractError("source model boolean getter is ambiguous")
                    roles[section][field] = role
    return roles


def reviewed_model_boolean_roles(report=None):
    """Read only the identity-bound immutable CPA cache; do not fetch any source."""
    report = report if report is not None else load_reviewed_bundle()
    try:
        contract = report["contracts"]["cpa"]
        if contract.get("source_objects_verified") is not True:
            raise ContractError("source model boolean authority is unverified")
        from native_runtime import _filesystem_path
        cache_root = str(_filesystem_path(report.get("cache_root") or Path(__file__).parent / ".upstream_cache"))
        snapshot = load_snapshot(cache_root, "cpa", contract["commit"], reviewed_root=contract.get("root"))
        if not isinstance(snapshot, dict) or any(snapshot.get(key) != contract.get(key)
                for key in ("repo", "commit", "contract_id")):
            raise ContractError("source model boolean snapshot identity changed")
        texts = _verified_source_texts(snapshot)
        if texts is None or snapshot["derived"] != contract["derived"]:
            raise ContractError("source model boolean bytes or schema are unverified")
        return derive_model_boolean_roles(texts, snapshot["derived"])
    except (KeyError, TypeError, AttributeError):
        raise ContractError("source model boolean authority is unavailable") from None


def _request_literal(token):
    """Read Go strings as data; identifiers never become adapter selectors."""
    if not isinstance(token, str) or len(token) < 2:
        return None
    if token.startswith("`") and token.endswith("`"):
        return token[1:-1]
    if token.startswith('"') and token.endswith('"'):
        try:
            return json.loads(token)
        except ValueError:
            return None
    return None


def _request_calls(tokens,*,positioned=False):
    """Extract calls/arguments without executing or guessing callee semantics."""
    pairs = {"(": ")", "[": "]", "{": "}"}
    def end(start):
        stack = []
        for index in range(start, len(tokens)):
            token = tokens[index]
            if token in pairs:
                stack.append(pairs[token])
            elif token in pairs.values():
                if not stack or stack.pop() != token:
                    return None
                if not stack:
                    return index
        return None
    result = []
    for index, token in enumerate(tokens):
        if token != "(" or index == 0 or not re.fullmatch(r"[^\W\d]\w*", tokens[index - 1]):
            continue
        last = end(index)
        if last is None:
            raise ContractError("request call shape is incomplete")
        start = index - 1
        while start >= 2 and tokens[start - 1] == "." and re.fullmatch(r"[^\W\d]\w*", tokens[start - 2]):
            start -= 2
        arguments, current, cursor = [], [], index + 1
        while cursor < last:
            if tokens[cursor] in pairs:
                nested = end(cursor)
                if nested is None or nested > last:
                    raise ContractError("request argument shape is incomplete")
                current.extend(tokens[cursor:nested + 1])
                cursor = nested + 1
            elif tokens[cursor] == ",":
                arguments.append(tuple(current))
                current = []
                cursor += 1
            else:
                current.append(tokens[cursor])
                cursor += 1
        if current:
            arguments.append(tuple(current))
        result.append({"callee": "".join(tokens[start:index]), "arguments": arguments,
                       **({"start":start,"end":last} if positioned else {})})
    return result


def _request_go_declarations(text):
    """Read full Go declarations, including unnamed receivers/result structs."""
    from source_compatibility import go_tokens,_end,SourceShapeError,_semantic_tokens
    # Semantic tokens have already resolved newline insertion. Slices of
    # this immutable tuple can be shared directly by declaration fields.
    tokens=_semantic_tokens(go_tokens(text));result={};index=0
    while index<len(tokens):
        if tokens[index] in ("\n",";"):index+=1;continue
        start=index;kind=tokens[index]
        if kind not in ("package","import","const","var","type","func"):
            raise SourceShapeError("unrecognized top-level source declaration")
        if kind=="func":
            cursor=index+1;receiver=receiver_name=""
            if tokens[cursor]=="(":
                last=_end(tokens,cursor);parts=tokens[cursor+1:last]
                if len(parts)==1:receiver=parts[0]
                elif len(parts)==2 and parts[0]=="*":receiver=parts[1]
                elif len(parts)>=2:receiver_name=parts[0];receiver="".join(parts[1:]).lstrip("*")
                else:raise SourceShapeError("unrecognized receiver")
                cursor=last+1
            name=tokens[cursor];cursor+=1
            while cursor<len(tokens):
                if tokens[cursor] in ("struct","interface") and cursor+1<len(tokens) and tokens[cursor+1]=="{":
                    cursor=_end(tokens,cursor+1)+1;continue
                if tokens[cursor]=="{":break
                if tokens[cursor] in ("(","["):cursor=_end(tokens,cursor)
                cursor+=1
            if cursor>=len(tokens):raise SourceShapeError("source function has no body")
            end=_end(tokens,cursor);key="func:"+receiver+":"+name
            if name=="init" and not receiver and key in result:key+="#"+str(index)
            value=dict(kind=kind,name=name,receiver=receiver,receiver_name=receiver_name,
                       header=tokens[start:cursor],body=tokens[cursor+1:end],tokens=tokens[start:end+1])
        else:
            cursor=index+1
            while cursor<len(tokens) and tokens[cursor] not in ("\n",";"):
                if tokens[cursor] in ("(","[","{"):cursor=_end(tokens,cursor)
                cursor+=1
            end=cursor-1;raw=tokens[start:end+1];name=raw[1] if len(raw)>1 else ""
            key=kind+":"+(name if kind=="type" else str(sum(v["kind"]==kind for v in result.values())))
            if kind=="type" and name=="(":key+="#"+str(index)
            value=dict(kind=kind,name=name,receiver="",receiver_name="",header=raw,body=(),tokens=raw)
            if kind=="type" and len(raw)>3 and raw[2:4]==("struct","{"):
                brace=tokens.index("{",start,end+1);value["header"]=tokens[start:brace];value["body"]=tokens[brace+1:_end(tokens,brace)]
        if key in result:raise SourceShapeError("duplicate source declaration")
        value["source_tokens"]=value["tokens"];result[key]=value;index=end+1
    return result


def _request_source_inventory(texts):
    from source_compatibility import compact, SourceShapeError
    key=(_request_go_declarations,tuple(sorted((path,_digest(text.encode("utf8"))) for path,text in texts.items()
        if path.endswith(".go") and not path.endswith("_test.go"))))
    with _REQUEST_INVENTORY_CACHE_LOCK:
        cached=_REQUEST_INVENTORY_CACHE.get(key)
        if cached is not None:
            _REQUEST_INVENTORY_CACHE.move_to_end(key)
            return ({path:{name:dict(value) for name,value in declarations.items()} for path,declarations in cached[0].items()},
                    [dict(error) for error in cached[1]])
    inventory, errors = {}, []
    for path, text in texts.items():
        if not path.endswith(".go") or path.endswith("_test.go"):
            continue
        try:
            declarations = _request_go_declarations(text)
            inventory[path] = {key: dict(value, body=compact(value.get("body", ())))
                               for key, value in declarations.items()}
        except SourceShapeError as error:
            # Unknown source never disappears from the proof. Preserve this
            # failure and the immutable file identity while other files can
            # still supply useful negative section evidence.
            errors.append({"file": path, "reason": "request_source_declaration_unrecognized", "detail": str(error)})
    with _REQUEST_INVENTORY_CACHE_LOCK:
        _REQUEST_INVENTORY_CACHE[key]=(inventory,errors)
        _REQUEST_INVENTORY_CACHE.move_to_end(key)
        while len(_REQUEST_INVENTORY_CACHE)>4:_REQUEST_INVENTORY_CACHE.popitem(last=False)
    return ({path:{name:dict(value) for name,value in declarations.items()} for path,declarations in inventory.items()},
            [dict(error) for error in errors])


def derive_account_credential_roles(texts,native):
    """Trace account maps to the proved auth, URL and ordinary model consumers.

    Functions, account getters and credential keys are read from source. Role
    names below are our adapter interface; they are not native field names.
    Ambiguity leaves a role unavailable rather than guessing a spelling.
    """
    inventory,errors=_request_source_inventory(texts)
    credential_member=native.get("create_account_fields",{}).get("credentials",{}).get("source_field")
    type_member=native.get("create_account_fields",{}).get("type",{}).get("source_field")
    result={"verified":False,"fields":{},"by_platform":{},"source_files":[],"reasons":[]}
    if not credential_member or not type_member:return dict(result,reasons=["native_credential_DTO_roles_unverified"])
    functions=[];methods={};accessors=set();used=set()
    for path,declarations in inventory.items():
        for declaration in declarations.values():
            if declaration["kind"]!="func":continue
            row=dict(declaration,path=path,directory=str(Path(path).parent).replace("\\","/"))
            functions.append(row)
            if row.get("receiver"):methods.setdefault((row["directory"],row["receiver"],row["name"]),[]).append(row)
            body=" ".join(row["body"]);receiver=row.get("receiver_name")
            if receiver and re.search(re.escape(receiver)+r" \. "+re.escape(credential_member)+r" \[ \w+ \]",body):
                accessors.add((row["directory"],row["receiver"],row["name"]))
    def value_fields(row,body=None,seen=()):
        key=(row["directory"],row.get("receiver"),row["name"])
        if key in seen or len(seen)>16:return set()
        body=" ".join(row["body"]) if body is None else body
        fields=set();receiver=row.get("receiver_name")
        # The token producer receives a typed account parameter instead of
        # using its service receiver. Its map/getter fields are resolved to
        # that Account receiver in the same package below.
        accounts={receiver} if receiver else set()
        for name in re.findall(r"\b(\w+) \* (\w+)\b"," ".join(row["header"])):
            if any(owner==row["directory"] and typ==name[1] for owner,typ,_ in accessors):accounts.add(name[0])
        for account in accounts-{None,""}:
            for token in re.findall(re.escape(account)+r" \. "+re.escape(credential_member)+r" \[ (\"[^\"]+\") \]",body):
                fields.add(_request_literal(token));used.add(row["path"])
            for name,args in re.findall(re.escape(account)+r" \. (\w+) \(\s*([^()]*)\s*\)",body):
                account_types={typ for owner,typ,_ in accessors if owner==row["directory"]}
                for typ in account_types:
                    mkey=(row["directory"],typ,name)
                    if mkey in accessors:
                        literal=_request_literal(args.strip())
                        if literal is not None:fields.add(literal);used.add(row["path"])
                    for method in methods.get(mkey,[]):
                        header=" ".join(method["header"])
                        # Boolean eligibility checks do not contribute data to
                        # the secret/URL/model returned by a getter.
                        if header.endswith("string") or "map [ string ] string" in header or re.search(r"\) \( (?:\w+ )?string(?: ,| \))",header):
                            fields.update(value_fields(method,seen=seen+(key,)))
        return fields-{None}
    def source_function(paths,digest):
        rows=[]
        for row in functions:
            if row["path"] not in paths:continue
            try:body=_go_function_body(texts[row["path"]],row["name"])
            except ContractError:continue
            if _digest(body.encode("utf8"))==digest:rows.append(row)
        return rows[0] if len(rows)==1 else None
    forwarding=native.get("passthrough",{}).get("openai",{}).get("forwarding",{})
    forward=source_function(forwarding.get("source_files",[]),forwarding.get("forwarding_sha256"))
    builder=source_function(forwarding.get("source_files",[]),forwarding.get("request_builder_sha256"))
    if forward and builder:
        body=" ".join(forward["body"])
        token_calls=re.findall(r"\b(\w+) , [^=;]+ := "+re.escape(forward["receiver_name"])+r" \. (\w+) \( ([^()]*) \)",body)
        secret=set()
        for token,name,args in token_calls:
            if not re.search(re.escape(forward["receiver_name"])+r" \. "+re.escape(builder["name"])
                    +r" \( [^()]*\b"+re.escape(token)+r"\b[^()]* \)",body):continue
            choices=methods.get((forward["directory"],forward["receiver"],name),[])
            for row in choices:
                literals={}
                for path,text in texts.items():
                    if path.endswith(".go") and not path.endswith("_test.go"):
                        for const_name,raw in re.findall(r'^\s*(\w+)\s*(?:[\w.]+\s*)?=\s*("(?:\\.|[^"\\])*"|\d+)\s*$',_mask_comments(text),re.M):
                            value=_request_literal(raw)
                            if isinstance(value,str):literals[const_name]=value
                type_names=[n for n,v in literals.items() if v==native.get("openai_auth",{}).get("account_type")]
                tokens=row["body"]
                for index,t in enumerate(tokens[:-2]):
                    if t!="case" or tokens[index+1] not in type_names or tokens[index+2]!=":":continue
                    end=index+3;depth=0
                    while end<len(tokens):
                        if depth==0 and tokens[end] in ("case","default"):break
                        depth+=1 if tokens[end]=="{" else -1 if tokens[end]=="}" else 0
                        end+=1
                    secret.update(value_fields(row," ".join(tokens[index+3:end])))
        if len(secret)==1:result["fields"]["api_key"]=next(iter(secret))
        base=set()
        for account,name in re.findall(r"\b(\w+) \. (\w+) \(\s*\)"," ".join(builder["body"])):
            for owner,typ,_ in accessors:
                if owner!=builder["directory"]:continue
                for getter in methods.get((owner,typ,name),[]):
                    body=" ".join(getter["body"])
                    for accessor_owner,accessor_type,accessor_name in accessors:
                        if accessor_owner!=owner or accessor_type!=typ:continue
                        for variable,field in re.findall(r'\b(\w+) := [^;{}]*'+re.escape(getter["receiver_name"])+r' \. '+re.escape(accessor_name)
                                +r' \(\s*("[^\"]+")\s*\)\s*[^;{}]*;\s*\1 != "" \{ return \1\b',body):
                            base.add(_request_literal(field));used.add(getter["path"])
        result["candidate_fields"]={"base_url":sorted(base)}
        if len(base)==1:result["fields"]["base_url"]=next(iter(base))
        used.update((forward["path"],builder["path"]))
    model_fields=set()
    mapped_files=set(native.get("passthrough",{}).get("anthropic",{}).get("model_mapping_source_files",[]))
    map_fields=set()
    for row in functions:
        if "map [ string ] string" in " ".join(row["header"]):
            fields=value_fields(row)
            if len(fields)==1:map_fields.update(fields)
    for row in functions:
        if row["path"] in mapped_files:model_fields.update(value_fields(row)&map_fields)
    result.setdefault("candidate_fields",{})["model_mapping"]=sorted(model_fields)
    if len(model_fields)==1:result["fields"]["model_mapping"]=next(iter(model_fields))
    result["source_files"]=sorted(used)
    result["source_sha256"]={path:_digest(texts[path].encode("utf8")) for path in sorted(used)}
    result["verified"]=set(result["fields"])=={"api_key","base_url","model_mapping"}
    if result["verified"]:
        platforms=set(native.get("header_override",{}).get("eligible_account_types",{}))
        for binding in native.get("group_write_schema",{}).get("custom_bindings",{}).values():platforms.update(binding.get("allowed_values",[]))
        for platform in sorted(platforms):
            result["by_platform"][platform]={native["openai_auth"]["account_type"]:dict(result["fields"])}
    else:result["reasons"]=["native_credential_value_consumer_ambiguous_or_missing"]
    return result


def credential_field_roles(report,platform,account_type):
    """Return only source-proved native storage names for this account type."""
    try:
        roles=report["contracts"]["sub2api"]["derived"]["account_credential_roles"]
        fields=roles["by_platform"][platform][account_type]
        if (roles.get("verified") is not True or set(fields)!={"api_key","base_url","model_mapping"}
                or any(not isinstance(value,str) or not value for value in fields.values())):
            raise ContractError("native credential field roles are unverified")
        return dict(fields)
    except (KeyError,TypeError,AttributeError):
        raise ContractError("native credential field roles are unavailable for this account type") from None


def _configuration_scope_evidence(cpa, target):
    """Bind native configuration coverage separately from gateway equivalence.

    Full gateway call semantics are not promoted by complete source inventory.
    The application's per-record producer/reconstruction guard remains the
    authority for whether every expressible configured field was emitted.
    """
    scope={"format":1,"verified":False,"source_contract_ids":{"cpa":cpa["contract_id"],"sub2api":target["contract_id"]},
           "unknown_source_fields":[],"scope":"identity-bound native account configuration, not arbitrary gateway request equivalence"}
    if not all(s.get("go_inventory",{}).get("complete") is True and s.get("source_objects_verified") is True for s in (cpa,target)):
        scope["reason"]="complete_source_configuration_inventory_missing"
        return scope
    source=cpa.get("derived",{});native=target.get("derived",{})
    if (not isinstance(source.get("managed_sections"),dict) or not source["managed_sections"]
            or not native.get("create_account_fields") or not native.get("update_account_fields")
            or native.get("account_credential_roles",{}).get("verified") is not True):
        scope["reason"]="native_configuration_schema_unverified"
        return scope
    baseline=load_reviewed_bundle().get("contracts",{}).get("cpa",{}).get("derived",{})
    def shape(descriptor,structs,seen=()):
        typ=descriptor.get("type") if isinstance(descriptor,dict) else None
        base=re.sub(r"^(?:\[\]|\*)+","",str(typ))
        if base in structs and base not in seen:
            return {"container":"array" if str(typ).startswith("[]") else "value",
                    "fields":{k:shape(v,structs,seen+(base,)) for k,v in structs[base].items()}}
        return {"type":typ,"binding":descriptor.get("binding","") if isinstance(descriptor,dict) else ""}
    old=baseline.get("managed_sections",{});old_structs=baseline.get("structs",{});new_structs=source.get("structs",{})
    for section,descriptor in source["managed_sections"].items():
        for field,info in descriptor.get("fields",{}).items():
            prior=old.get(section,{}).get("fields",{}).get(field)
            if prior is None or shape(prior,old_structs)!=shape(info,new_structs):
                scope["unknown_source_fields"].append({"section":section,"field":field,
                    "reason":"source_configuration_field_producer_unverified"})
    scope.update(verified=True,source_inventory_sha256=cpa["go_inventory"]["inventory_sha256"],
        target_inventory_sha256=target["go_inventory"]["inventory_sha256"],
        native_capability_sha256=_digest(_canonical({k:native.get(k) for k in
            ("create_account_fields","update_account_fields","header_override","openai_auth","anthropic_auth","account_boolean_features","account_credential_roles")})),
        source_schema_sha256=_digest(_canonical(source["managed_sections"])))
    return scope


def _native_account_configuration_boundaries(target,texts):
    """Bind the configuration API's interfaces, not gateway success anecdotes.

    Account request defaults are different from clients supplying request
    fields. This evidence records the complete option/read and JSON-write
    inventory so callers can keep those scopes distinct.
    """
    if target.get("go_inventory",{}).get("complete") is not True:
        return {"verified":False,"reason":"native_account_interface_inventory_incomplete"}
    inventory,errors=_request_source_inventory(texts)
    options,body_fields,sources=set(),set(),set()
    for path,declarations in inventory.items():
        for declaration in declarations.values():
            if declaration["kind"]!="func":continue
            tokens=declaration["body"];body=" ".join(tokens)
            reads=re.findall(r'\b\w+ \. (?:Credentials|Extra) \[ ("(?:\\.|[^"\\])*"|\w+) \]',body)
            literals=_literals(texts[path]) if path.endswith("/account.go") else {}
            for token in reads:
                field=_request_literal(token) or literals.get(token)
                if isinstance(field,str):options.add(field);sources.add(path)
            for call in _request_calls(tokens):
                arguments=call["arguments"]
                if len(arguments)>=3 and len(arguments[1])==1:
                    field=_request_literal(arguments[1][0])
                    value=" ".join(arguments[2])
                    if field and re.search(r"\b\w+ \. (?:Credentials|Extra|Get\w+)\b",value):body_fields.add(field)
    native=target.get("derived",{})
    header=copy.deepcopy(native.get("header_override",{}))
    header.update(derive_header_override_roles(texts,native,include_evaluated=True))
    scope={"verified":not errors,"source_contract_id":target["contract_id"],
            "inventory_sha256":target["go_inventory"]["inventory_sha256"],
            "option_fields_observed":sorted(options),"direct_account_request_parameter_fields":sorted(body_fields),
            "source_files":sorted(sources),"errors":errors,
            "header_override":copy.deepcopy(header),
            "scope":"complete account option reads and direct option-to-request setters; client/protocol bridges are not account configuration"}
    scope["fingerprint_type_gate"]=_native_fingerprint_type_gate(texts,native)
    scope["cloaking_type_gate"]=_native_cloaking_type_gate(texts,native)
    scope["prompt_cache_default_scope"]=_native_prompt_cache_default_scope(texts,native)
    # A key-name search is candidate evidence, never a proof that an arbitrary
    # request transform cannot be configured. Unknown interfaces remain
    # blocking if a source record actually requires them.
    scope["configuration_interfaces"]={
        "request_cloaking":True if any("cloak" in value.lower() for value in options) else None,
        "prompt_cache_defaults":True if "prompt_cache_key" in body_fields else None,
        "response_alias_policy":False if native.get("native_openai_response_mapping",{}).get("verified") is True
            and not any("response" in value.lower() and "model" in value.lower() and "mapping" in value.lower() for value in options) else None}
    scope["response_alias_consumer"]=copy.deepcopy(native.get("native_openai_response_mapping",{}))
    alias_platform=native.get("openai_auth",{}).get("platform")
    alias_type=native.get("openai_auth",{}).get("account_type")
    scope["response_alias_consumer"]["eligible_account_types"]={alias_platform:[alias_type]} if (
        isinstance(alias_platform,str) and alias_platform and isinstance(alias_type,str) and alias_type) else {}
    import response_policy
    scope["response_model_policy"] = response_policy.derive_native_contract(texts, native, target["contract_id"])
    for platform, profile in scope["response_model_policy"].get("by_platform", {}).items():
        if profile.get("verified") is True:
            scope["response_alias_consumer"]["eligible_account_types"][platform] = profile.get("account_types", [])
    return scope


def _native_cloaking_type_gate(texts,native):
    """Prove eligibility of the existing native system/identity mimic family.

    This does not certify absence of every arbitrary JSON configuration API.
    It binds the actual account predicate guarding native request identity
    injection; another newly configured source interface remains unverified.
    """
    from source_compatibility import _end,compact
    inventory,errors=_request_source_inventory(texts)
    candidates=[]
    for path,declarations in inventory.items():
        for row in declarations.values():
            if row["kind"]!="func":continue
            body=compact(row["body"]); joined=" ".join(body)
            for match in re.finditer(r"\b(\w+) := (\w+) \. (\w+) \( \) && ! (\w+)",joined):
                variable,account,getter,client_flag=match.groups()
                start=next((i for i in range(len(body)-2) if body[i:i+3]==("if",variable,"{")),None)
                if start is None:continue
                block=body[start+3:_end(body,start+2)]
                block_text=" ".join(block)
                # Request headers plus account identity are actual inputs to
                # native metadata rewriting inside this condition. They are
                # not a feature-name or header-eligibility guess.
                if (". Request . Header" not in block_text or account+" . ID" not in block_text
                        or not re.search(r"\w+ \. \w+ = true",block_text)):continue
                header=" ".join(row["header"])
                typed=re.search(r"\b"+re.escape(account)+r" \* (\w+)\b",header)
                if typed is None:continue
                candidates.append((path,row,getter,typed.group(1),match.group(0)))
    if len(candidates)!=1:return {"verified":False,"reason":"native_cloaking_request_type_gate_ambiguous"}
    path,row,getter,account_class,condition=candidates[0]
    directory=str(Path(path).parent).replace("\\","/")
    functions,constants=_source_predicate_environment(texts,inventory,directory)
    functions=_PredicateFunctions({name:[declaration for declaration in choices if declaration.get("receiver")==account_class]
        for name,choices in functions.items()},functions.intrinsics)
    functions.account_class=account_class
    choices=functions.get(getter,[])
    binding=native.get("create_account_fields",{}).get("type",{})
    match=re.search(r"(?:^|,)oneof=([^,]+)",binding.get("binding",""))
    if len(choices)!=1 or match is None:return {"verified":False,"reason":"native_cloaking_account_predicate_unverified"}
    predicate=choices[0];receiver=predicate["receiver_name"]
    allowed=[]
    for typ in match.group(1).split():
        env={receiver:"source-account",receiver+"."+binding["source_field"]:typ}
        try:value=_pure_go_body(predicate["body"],env,functions,constants,{})
        except ContractError:return {"verified":False,"reason":"native_cloaking_type_predicate_shape_unverified"}
        if type(value) is not bool:return {"verified":False,"reason":"native_cloaking_type_predicate_value_unverified"}
        if value:allowed.append(typ)
    platform=native.get("anthropic_auth",{}).get("platform")
    if not platform:return {"verified":False,"reason":"native_cloaking_platform_role_unverified"}
    used={path,predicate["source_path"]}|constants.used_source_files|functions.used_source_files
    return {"verified":True,"eligible_account_types":{platform:allowed},
        "evaluated_account_types":{platform:match.group(1).split()},"source_files":sorted(used),
        "source_sha256":{source:_digest(texts[source].encode("utf8")) for source in sorted(used)},"condition":condition,
        "predicate_symbol":getter,"scope":"existing native system/identity mimic account-type gate; not absence of every JSON interface"}


def _native_prompt_cache_payload_projection(texts,inventory,path,row,found):
    """Bind a shape exclusion to the typed bridge/native body and cache flow.

    This is a deliberately small compiler. An unrecognized source projection
    is unknown; a nearby literal, unrelated shape, or other body cannot prove
    that native Responses exclude this default.
    """
    from source_compatibility import compact,_end
    from native_enum_roles import _namespace,_imports
    from native_export import _go_schema,NativeExportError
    body=compact(row["body"]);joined=" ".join(body)
    key,source=found["key_variable"],found["body_variable"]
    before=" ".join(body[:found["default_start"]])
    origin=re.search(r'\b'+re.escape(key)+r' := gjson \. GetBytes \( '+re.escape(source)+r' , ("[^\"]+") \) \. String \( \)',before)
    # The protocol key must be the actual read feeding this default, rather
    # than a literal elsewhere in the function. Reject intervening reassignment.
    if (origin is None or _request_literal(origin[1])!="prompt_cache_key"
            or len(re.findall(r'\b'+re.escape(key)+r' (?:=|:=)',before))!=1):return None
    cache_literal=origin[1];namespace=_namespace(texts,path)
    imports=_imports(inventory[path]);locals={}
    for match in re.finditer(r'\bvar (\w+) \*? ?((?:\w+ \. )?\w+)\b',joined):
        reference=match[2].replace(" ","");parts=reference.split(".")
        owner=imports.get(parts[0]) if len(parts)==2 else namespace
        choices=[(p,d) for p,declarations in inventory.items() for d in declarations.values()
            if d["kind"]=="type" and d["name"]==parts[-1] and _namespace(texts,p)==owner and d.get("body")]
        if len(choices)!=1:continue
        try:schema=_go_schema(choices[0][1])
        except NativeExportError:continue
        locals[match[1]]=(schema,choices[0][0])
    bridges=[];responses=[]
    for variable,(schema,schema_path) in locals.items():
        if (found["absent_field"] in schema and found["present_field"] not in schema
                and re.search(r'\bjson \. Unmarshal \( '+re.escape(source)+r' , & '+re.escape(variable)+r' \)',joined)):
            bridges.append((variable,schema_path))
        if found["present_field"] in schema and found["absent_field"] not in schema and _request_literal(cache_literal) in schema:
            marshal=re.search(r'\b(\w+) (?:, \w+ )?(?:=|:=) json \. Marshal \( '+re.escape(variable)+r' \)',joined)
            if marshal:responses.append((variable,marshal[1],schema_path))
    if len(bridges)!=1 or len(responses)!=1:return None
    bridge,bridge_path=bridges[0];response,output,response_path=responses[0]
    if not re.search(re.escape(key)+r' = '+re.escape(found["generator"])+r' \( & '+re.escape(bridge)+r'(?: ,| \))',found["default_body"]):return None
    direct=[]
    for start in range(len(body)-2):
        if body[start:start+3]!=("if",found["shape_variable"],"{"):continue
        last=_end(body,start+2)
        if body[start+3:last]==(output,"=",source):direct.append(start)
    write=re.escape(output)+r' (?:, \w+ )?(?:=|:=) sjson \. SetBytes \( '+re.escape(output)+r' , '+re.escape(cache_literal)+r' , '+re.escape(key)+r' \)'
    if len(direct)!=1 or not re.search(write,joined):return None
    # Another default/read/write consumer invalidates a claim about exclusion
    # of the native default as a whole, even if this one bridge still excludes it.
    for other_path,declarations in inventory.items():
        for other in declarations.values():
            if other["kind"]!="func" or (other_path==path and other["name"]==row["name"]):continue
            text=" ".join(compact(other["body"]))
            if (cache_literal in text and re.search(r'\bgjson \. GetBytes \(',text)
                    and re.search(r'\bsjson \. SetBytes \(',text)):
                return None
    return {"source_files":{bridge_path,response_path},"cache_field":_request_literal(cache_literal),
        "key_variable":key,"input_body_variable":source,"bridge_request_variable":bridge,
        "native_request_variable":response,"output_body_variable":output,
        "scope":"typed bridge parse, native serialization, direct body forwarding, same cache-key read/default/write"}


def _native_prompt_cache_default_scope(texts,native):
    """Bind the implemented missing-key default's explicit payload exclusion.

    A bridge's default is not an account JSON policy for ordinary Responses.
    The result describes this proved branch, not absence of every imaginable
    JSON setter/interface or equivalence of all endpoints.
    """
    from source_compatibility import compact,_end
    inventory,errors=_request_source_inventory(texts);candidates=[]
    if errors:return {"verified":False,"reason":"native_prompt_cache_default_source_incomplete"}
    for path,declarations in inventory.items():
        for row in declarations.values():
            if row["kind"]!="func":continue
            body=compact(row["body"]);joined=" ".join(body)
            if '"prompt_cache_key"' not in joined:continue
            shape=re.search(r'\b(\w+) := ! gjson \. GetBytes \( (\w+) , ("[^\"]+") \) \. Exists \( \) && gjson \. GetBytes \( \2 , ("[^\"]+") \) \. Exists \( \)',joined)
            if shape is None:continue
            shape_var,body_var,absent,present=shape.groups()
            for start,token in enumerate(body):
                if token!="if":continue
                brace=next((i for i in range(start+1,len(body)) if body[i]=="{"),None)
                if brace is None:continue
                condition=" ".join(body[start+1:brace])
                match=re.match(r'(\w+) == "" && ! '+re.escape(shape_var)+r' && ',condition)
                if match is None:continue
                key_var=match.group(1);block=" ".join(body[brace+1:_end(body,brace)])
                generator=re.search(re.escape(key_var)+r' = (\w+) \(',block)
                if generator is None:continue
                account_calls=re.findall(r'\b(\w+) \. (\w+) \( \)',condition)
                if not account_calls:continue
                candidates.append({"path":path,"row":row,"condition":condition,"shape_condition":shape.group(0),
                    "absent_field":_request_literal(absent),"present_field":_request_literal(present),
                    "generator":generator.group(1),"consumer_symbol":row["name"],
                    "key_variable":key_var,"body_variable":body_var,"shape_variable":shape_var,
                    "default_start":start,"default_body":block})
    if len(candidates)!=1:return {"verified":False,"reason":"native_prompt_cache_default_payload_scope_unverified"}
    found=candidates[0];files={found["path"]}
    projection=_native_prompt_cache_payload_projection(texts,inventory,found["path"],found["row"],found)
    if projection is None:return {"verified":False,"reason":"native_prompt_cache_default_protocol_dataflow_unverified"}
    files.update(projection["source_files"])
    # Include the actual default producer definition rather than trusting a
    # helper name or the fact a literal field occurs in another protocol.
    from native_enum_roles import _namespace
    namespace=_namespace(texts,found["path"])
    producers=[(path,row) for path,decls in inventory.items() for row in decls.values()
               if row["kind"]=="func" and row["name"]==found["generator"] and _namespace(texts,path)==namespace]
    if len(producers)!=1:return {"verified":False,"reason":"native_prompt_cache_default_producer_ambiguous"}
    files.add(producers[0][0])
    return {"verified":True,"platform":native.get("openai_auth",{}).get("platform"),
        "account_type":native.get("openai_auth",{}).get("account_type"),
        "direct_responses_excluded":True,"excluded_payload_shape":{"absent_field":found["absent_field"],"present_field":found["present_field"]},
        "condition":found["condition"],"shape_condition":found["shape_condition"],
        "consumer_symbol":found["consumer_symbol"],"producer_symbol":found["generator"],
        "payload_projection":{key:value for key,value in projection.items() if key!="source_files"},
        "source_files":sorted(files),"source_sha256":{path:_digest(texts[path].encode("utf8")) for path in sorted(files)},
        "scope":"existing native compat missing-key default excludes direct Responses shape; bridge defaults are not account request-default policies"}


def _native_fingerprint_type_gate(texts,derived):
    """Compile the early TLS-feature account gate without invoking the feature."""
    inventory,errors=_request_source_inventory(texts);candidates=[]
    for path,declarations in inventory.items():
        for declaration in declarations.values():
            if declaration["kind"]!="func":continue
            body=" ".join(declaration["body"])
            keys=re.findall(r'\. Extra \[ "([^"]+)" \]',body)
            if declaration.get("receiver") and "bool"==declaration["header"][-1] and any("tls" in k.lower() and "fingerprint" in k.lower() for k in keys):
                candidates.append((path,declaration))
    if len(candidates)!=1:return {"verified":False,"reason":"native_fingerprint_type_gate_unverified"}
    path,declaration=candidates[0];body=declaration["body"]
    directory=str(Path(path).parent).replace("\\","/")
    functions,constants=_source_predicate_environment(texts,inventory,directory)
    functions.account_class=declaration["receiver"]
    start=next((i for i,t in enumerate(body) if t=="if"),None)
    if start is None:return {"verified":False,"reason":"native_fingerprint_early_gate_missing"}
    brace=next((i for i in range(start+1,len(body)) if body[i]=="{"),None)
    from source_compatibility import _end,compact
    if brace is None or compact(body[brace+1:_end(body,brace)])!=("return","false"):
        return {"verified":False,"reason":"native_fingerprint_early_rejection_unverified"}
    allowed={};evaluated={}
    types=derived.get("create_account_fields",{}).get("type",{}).get("binding","")
    match=re.search(r"(?:^|,)oneof=([^,]+)",types)
    if match is None:return {"verified":False,"reason":"native_account_types_unverified"}
    type_member=derived.get("create_account_fields",{}).get("type",{}).get("source_field")
    platform_member=derived.get("create_account_fields",{}).get("platform",{}).get("source_field")
    if not type_member or not platform_member:return {"verified":False,"reason":"native_fingerprint_account_field_roles_unverified"}
    platforms=set()
    for binding in derived.get("group_write_schema",{}).get("custom_bindings",{}).values():platforms.update(binding.get("allowed_values",[]))
    receiver=declaration["receiver_name"]
    for platform in sorted(platforms):
        values=[]
        for typ in match.group(1).split():
            env={receiver:"source-account",receiver+"."+type_member:typ,receiver+"."+platform_member:platform}
            try:rejected=_pure_go_expression(body[start+1:brace],env,functions,constants,{})
            except ContractError:return {"verified":False,"reason":"native_fingerprint_gate_shape_unverified"}
            if type(rejected) is not bool:return {"verified":False,"reason":"native_fingerprint_gate_value_unverified"}
            if rejected is False:values.append(typ)
        evaluated[platform]=match.group(1).split()
        if values:allowed[platform]=values
    used={path}|constants.used_source_files|functions.used_source_files
    return {"verified":True,"eligible_account_types":allowed,"evaluated_account_types":evaluated,"source_files":sorted(used),
            "source_sha256":{source:_digest(texts[source].encode("utf8")) for source in sorted(used)},
            "scope":"early account-type rejection only; accepted accounts still need feature configuration"}


def _request_candidate_evidence(inventory, paths):
    """Candidates are negative audit evidence, not verified JSON operations.

    A literal argument, a helper name, or a matching target literal does not
    prove a mutation. Missing callers/imports/type gates remain unverified.
    """
    fields, callees, receivers, condition_ids, imports = set(), set(), set(), set(), set()
    for path in paths:
        for declaration in inventory.get(path, {}).values():
            if declaration["kind"] == "import":
                imports.update(value for token in declaration.get("tokens", ())
                               if (value := _request_literal(token)) is not None)
            if declaration["kind"] != "func":
                continue
            if declaration.get("receiver"):
                receivers.add(declaration["receiver"])
            body = declaration["body"]
            for call in _request_calls(body):
                callees.add(call["callee"])
                arguments = call["arguments"]
                for index, argument in enumerate(arguments):
                    if len(argument) != 1:
                        continue
                    field = _request_literal(argument[0])
                    if (field is not None and re.fullmatch(r"[^\W\d]\w*(?:[.-][^\W\d]\w*)*", field)
                            and len(arguments) > 1):
                        # No function/field whitelist: a second argument could
                        # still be a header or unrelated object. Never greenlight it.
                        fields.add(field)
            for index in range(len(body) - 2):
                field = _request_literal(body[index + 1])
                if body[index] == "[" and body[index + 2] == "]" and field is not None:
                    fields.add(field)
            for index, token in enumerate(body):
                if token != "if":
                    continue
                stop = next((cursor for cursor in range(index + 1, len(body)) if body[cursor] == "{"), None)
                if stop is not None:
                    condition_ids.add(_digest(_canonical(body[index + 1:stop])))
    return {"literal_field_candidates": sorted(fields), "callee_candidates": sorted(callees),
            "receiver_candidates": sorted(receivers), "condition_sha256": sorted(condition_ids),
            "imports": sorted(imports), "semantics_verified": False}


def _request_literal_header_effects(texts,inventory,paths=None):
    """Compile finite HTTP header operations, not whole request equivalence."""
    import native_option_roles as syntax
    from native_enum_roles import _namespace
    from source_compatibility import _end,compact
    functions=[];imports={}
    module_files = {name: text for name, text in texts.items() if name.rsplit("/", 1)[-1] == "go.mod"}
    for path,declarations in inventory.items():
        aliases={}
        namespace = _namespace(module_files, path)
        for row in declarations.values():
            if row["kind"]=="import":
                tokens=row["tokens"]
                for i,token in enumerate(tokens):
                    value=_request_literal(token)
                    if value is None:continue
                    previous=tokens[i-1] if i else ""
                    alias=previous if re.fullmatch(r"\w+",previous) and previous!="import" else value.rsplit("/",1)[-1]
                    aliases.setdefault(alias,set()).add(value)
            elif row["kind"]=="func":
                functions.append(dict(row,path=path,namespace=namespace))
        imports[path]={alias:next(iter(values)) for alias,values in aliases.items() if len(values)==1}
    def parameters(row):return syntax._parameters(row)
    def http_objects(row):
        aliases={alias for alias,value in imports[row["path"]].items() if value=="net/http"}
        params=dict(parameters(row));requests={name for name,typ in params.items() if typ in {"*"+alias+".Request" for alias in aliases}}
        clients={name for name,typ in params.items() if typ in {"*"+alias+".Client" for alias in aliases}}
        joined=" ".join(row["body"])
        for alias in aliases:
            requests.update(re.findall(r'\b(\w+) , \w+ := '+re.escape(alias)+r' \. NewRequest(?:WithContext)? \(',joined))
        return requests,clients
    def type_identity(row,variable):
        typ=row["receiver"] if variable==row.get("receiver_name") else dict(parameters(row)).get(variable,"")
        typ=typ.lstrip("*")
        if "." in typ:
            alias,name=typ.rsplit(".",1);owner=imports[row["path"]].get(alias)
            return (owner,name) if owner else None
        return (row["namespace"],typ) if typ else None
    def caller_matches(caller,call,callee):
        name=call["callee"]
        root_name=name.split(".")[0]
        if (root_name in dict(parameters(caller)) and not callee["receiver"] or
                re.search(r'\b'+re.escape(root_name)+r' (?::=|=)|\bvar '+re.escape(root_name)+r'\b'," ".join(caller["body"]))):return False
        if not callee["receiver"]:
            return (name==callee["name"] and caller["namespace"]==callee["namespace"] or
                name.endswith("."+callee["name"]) and name.count(".")==1 and
                imports[caller["path"]].get(name.split(".")[0])==callee["namespace"])
        return (name.count(".")==1 and name.rsplit(".",1)[1]==callee["name"] and
                type_identity(caller,name.split(".")[0])==(callee["namespace"],callee["receiver"]))
    def literal(tokens):
        if len(tokens)==1:
            if tokens[0] in ("true","false"):return True,tokens[0]=="true"
            value=_request_literal(tokens[0])
            if value is not None:return True,value
        return False,None
    call_index={};object_types={}
    for caller in functions:
        calls=_request_calls(caller["body"],positioned=True);object_types[id(caller)]=http_objects(caller)
        for call in calls:call_index.setdefault(call["callee"].rsplit(".",1)[-1],[]).append((caller,call,calls))
    effects=[]
    for row in functions:
        if paths is not None and row["path"] not in paths:continue
        body=compact(row["body"]);params=parameters(row);requests,_=http_objects(row)
        row_calls=_request_calls(body)
        local_closure=(all(re.fullmatch(r'\w+\.Header\.(?:Set|Del)',call["callee"]) for call in row_calls)
            and not any(token in body for token in ("=",":=","+=","-=","++","--","defer","go","goto")))
        for call in row_calls:
            args=call["arguments"];arity=2 if call["callee"].endswith(".Set") else 1
            if (call["callee"].split(".")[0] not in requests or len(args)!=arity
                    or any(not literal(arg)[0] or not isinstance(literal(arg)[1],str) for arg in args)):
                local_closure=False
        for at in range(len(body)-6):
            if body[at+1:at+4]!=(".","Header",".") or body[at+4] not in ("Set","Del") or body[at+5]!="(":continue
            stop=_end(body,at+5);calls=_request_calls(body[at:stop+1])
            if not calls:continue
            args=calls[0]["arguments"];operation=body[at+4]
            key_known,key=literal(args[0]) if args else (False,None)
            valid_key=isinstance(key,str) and re.fullmatch(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+",key) is not None
            value_known,value=(literal(args[1]) if len(args)==2 else (False,None)) if operation=="Set" else (len(args)==1,None)
            typed=body[at] in requests and not re.search(r'\b'+re.escape(body[at])+r' (?:=|:=)'," ".join(body[:at]))
            guards=[];guard_verified=True
            if "return" in body[:at]:
                guard_verified=False;guards.append({"unresolved_prior_early_exit":True})
            for index,token in enumerate(body[:at]):
                if token not in ("if","for","switch","select"):continue
                brace=next((i for i in range(index+1,len(body)) if body[i]=="{"),None)
                if brace is None:guard_verified=False;continue
                last=_end(body,brace);branch=None
                if brace<at<last:branch=True
                elif body[last+1:last+3]==("else","{") and last+2<at<_end(body,last+2):branch=False
                if branch is None:continue
                condition=body[index+1:brace];negated=condition[:1]==("!",)
                name=condition[1] if negated and len(condition)==2 else condition[0] if len(condition)==1 else None
                slots=[i for i,(parameter,typ) in enumerate(params) if parameter==name and typ=="bool"]
                if token=="if" and len(slots)==1:guards.append({"parameter_slot":slots[0],"value":branch!=negated})
                else:guard_verified=False;guards.append({"unresolved_condition":list(condition),"branch":branch})
            request_slots=[i for i,(name,_typ) in enumerate(params) if name==body[at] and name in requests]
            callers=[]
            if len(request_slots)==1:
                slot=request_slots[0]
                for caller,call,caller_calls in call_index.get(row["name"],[]):
                    request_names,clients=object_types[id(caller)]
                    if not caller_matches(caller,call,row) or len(call["arguments"])!=len(params):continue
                    argument=call["arguments"][slot]
                    if len(argument)!=1 or argument[0] not in request_names:continue
                    outbound=any(sink["callee"]==client+".Do" and sink["arguments"]==[(argument[0],)] and call["end"]<sink["start"]
                                 for client in clients for sink in caller_calls)
                    known_calls={call["callee"]}|{client+".Do" for client in clients}
                    values={};complete=(outbound and local_closure and len(caller_calls)==2 and all(c["callee"] in known_calls for c in caller_calls)
                        and not any(t in caller["body"] for t in ("if","for","switch","select","return","defer","go","goto","=",":=","+=","-=","++","--"))
                        and not re.search(r'\b'+re.escape(argument[0])+r' (?:=|:=)'," ".join(caller["body"])))
                    for i,arg in enumerate(call["arguments"]):
                        if i==slot:continue
                        known,constant=literal(arg)
                        if known:values[str(i)]=constant
                        else:complete=False
                    active=guard_verified and all(values.get(str(guard["parameter_slot"]))==guard["value"] for guard in guards if "parameter_slot" in guard)
                    callers.append({"path":caller["path"],"namespace":caller["namespace"],"receiver":caller["receiver"],
                        "symbol":caller["name"],"declaration_sha256":_digest(_canonical(caller["tokens"])),
                        "literal_arguments":values,"outbound_http_do_verified":outbound,"verified":complete and active})
            effects.append({"path":row["path"],"namespace":row["namespace"],"receiver":row["receiver"],"symbol":row["name"],
                "declaration_sha256":_digest(_canonical(row["tokens"])),"source_sha256":_digest(texts[row["path"]].encode("utf8")),
                "field":key.lower() if valid_key else key,"operation":operation,"value":value,
                "primitive_verified":typed and key_known and valid_key and value_known,
                "local_effect_closure_verified":local_closure,
                "guards_verified":guard_verified,"guards":guards,"callers":callers,
                "reason":None if typed and key_known and value_known else "header_object_import_or_literal_value_unverified"})
    return effects


def _compare_request_literal_header_effects(source,target):
    """Equality only at the represented local typed outbound caller domain."""
    def domain(effect):
        callers=effect["callers"]
        if not callers or any(caller.get("verified") is not True for caller in callers):return None
        return sorted({_digest(_canonical(caller["literal_arguments"])) for caller in callers})
    rows=[]
    for effect in source:
        candidates=[other for other in target if effect.get("field") and other.get("field")==effect["field"]]
        complete=effect["primitive_verified"] and effect["guards_verified"] and domain(effect) is not None
        matches=[other for other in candidates if complete and other["primitive_verified"] and other["guards_verified"]
                 and other["guards"]==effect["guards"] and domain(other)==domain(effect)]
        status="unresolved";native=None
        if len(matches)==1:
            native=matches[0]
            status="equivalent" if (effect["operation"],effect["value"])==(native["operation"],native["value"]) else "proved_native_difference"
        rows.append({"status":status,"primitive_verified":effect["primitive_verified"],"source":effect,"target":native,
            "scope":"finite_header_effect_at_typed_outbound_caller_boundary",
            "reason":None if status=="equivalent" else "native_header_literal_effect_differs" if status=="proved_native_difference"
                     else "header_effect_protocol_account_caller_guard_or_value_unresolved"})
    return rows


def _request_conditional_response_effects(cpa,target,cpa_texts,target_texts):
    """A proved local ordinary-mode difference is not an intrinsic exclusion."""
    import response_policy
    try:
        source=response_policy.derive_source_force_contract(cpa_texts,cpa["derived"],cpa["contract_id"])
        native=response_policy.derive_native_contract(target_texts,target["derived"],target["contract_id"])
    except ContractError as error:
        return [{"status":"unresolved","effect_kind":"conditional_response_model_restore",
            "reason":"response_source_or_native_declaration_unverified","detail":str(error),
            "source_contract_ids":{"cpa":cpa["contract_id"],"sub2api":target["contract_id"]},
            "certifies_complete_request_equivalence":False,"applies_to_passthrough":False}]
    rows=[]
    if (source.get("verified") is not True or native.get("verified") is not True
            or source.get("source_contract_id")!=cpa["contract_id"]
            or native.get("source_contract_id")!=target["contract_id"]):return rows
    for model,proof in source.get("models",{}).items():
        if proof.get("verified") is not True or proof.get("false_effect")!="no_forced_response_model_rewrite":continue
        files={proof["getter_source_file"]}|{row["source_file"] for row in proof["json_guards"]+proof["stream_constructor_guards"]}
        if not files or not files.issubset(cpa_texts):continue
        for platform,profile in native.get("by_platform",{}).items():
            ordinary=profile.get("ordinary",{})
            if (profile.get("verified") is not True or ordinary.get("verified") is not True
                    or ordinary.get("rewrites_mapped_response_values") is not True
                    or not ordinary.get("json_paths") or not ordinary.get("sse_paths")
                    or not profile.get("account_types")):continue
            rows.append({"status":"proved_native_difference","effect_kind":"conditional_response_model_restore",
                "model_struct":model,"target_platform":platform,"target_account_types":profile["account_types"],
                "condition":{"source_effective_force_flag":False,"native_mode":"ordinary",
                    "original_model_differs_wire_model":True,"response_model_equals_wire_model":True,
                    "managed_group_is_non_composite":True,"context_model_keys_absent":True,
                    "wire_model_does_not_intersect_response_byte_substitutions":True},
                "source_effect":proof["false_effect"],"native_effect":"restore_original_model_in_declared_response_fields",
                "native_json_paths":ordinary["json_paths"],"native_sse_paths":ordinary["sse_paths"],
                "source_contract_ids":{"cpa":cpa["contract_id"],"sub2api":target["contract_id"]},
                "source_sha256":{path:_digest(cpa_texts[path].encode("utf8")) for path in sorted(files)},
                "target_sha256":native["source_sha256"],"source_proof_sha256":source["proof_sha256"],
                "certifies_complete_request_equivalence":False,"applies_to_passthrough":False,
                "scope":"conditional ordinary response value effect; emitted mode/group/value obligations must be selected after producers"})
    return rows


def _derive_request_behavior_contract(cpa, target, cpa_texts, target_texts):
    """Compile finite effects and retain every unresolved request-path boundary."""
    result = {"format": 1, "required": True, "verified": False, "sections": {}, "errors": [],
              "source_contract_ids": {"cpa": cpa["contract_id"], "sub2api": target["contract_id"]},
              "target_protocol_proofs": {}, "source_checkouts_used": False}
    result["configuration_scope"]=_configuration_scope_evidence(cpa,target)
    result["native_account_configuration"]=_native_account_configuration_boundaries(target,target_texts)
    source_inventory, source_errors = _request_source_inventory(cpa_texts)
    target_inventory, target_errors = _request_source_inventory(target_texts)
    result["errors"].extend(dict(error, source_kind="cpa") for error in source_errors)
    result["errors"].extend(dict(error, source_kind="sub2api") for error in target_errors)
    source_effects=_request_literal_header_effects(cpa_texts,source_inventory)
    native_effects=_request_literal_header_effects(target_texts,target_inventory)
    effect_comparisons=_compare_request_literal_header_effects(source_effects,native_effects)
    result["effect_catalog"]={"format":1,"complete":False,"local_header_effects":effect_comparisons,
        "conditional_response_model_effects":_request_conditional_response_effects(cpa,target,cpa_texts,target_texts),
        "scope":"finite typed local effects; request protocol/account roots, translators and other effects remain obligations"}
    sections = cpa["derived"].get("managed_sections", {})
    authentication = cpa["derived"].get("authentication", {})
    if not isinstance(sections, dict) or not sections or not isinstance(authentication, dict):
        result["errors"].append({"reason": "request_managed_section_roles_unverified"})
        return result
    target_evidence = _request_candidate_evidence(target_inventory, sorted(target_inventory))
    # Protocol/type proofs are kept separate. A compatible bridge or a source
    # string in another endpoint cannot certify the ordinary requested path.
    result["target_protocol_proofs"] = {
        "ordinary_request": {"verification_status":"outside_finite_header_and_conditional_response_slice",
                             "status":"unresolved","requirements":["typed_incoming_protocol_and_account_to_upstream_path"],
                             "evidence": target_evidence},
        "protocol_bridges": {"status":"outside_finite_effect_slice","does_not_certify_ordinary_request": True}}
    for section in sorted(sections):
        paths = set()
        for proof in authentication.values():
            if not isinstance(proof, dict):
                continue
            selected = proof.get("source_sections", [])
            if proof.get("source_section"):
                selected = list(selected) + [proof["source_section"]]
            if section in selected:
                paths.update(proof.get("source_files", []))
        # Do not guess the role from a type/name substring when no auth anchor
        # identifies the source family. The section still requires a proof.
        known_paths = sorted(paths & set(source_inventory))
        evidence = _request_candidate_evidence(source_inventory, known_paths)
        directories = sorted({str(Path(path).parent).replace("\\", "/") for path in known_paths})
        missing = [{"kind": "request_call_effect_closure", "directory": directory,
                    "reason": "declaration_inventory_does_not_establish_reachable_effect_or_wire_flow"} for directory in directories]
        if not known_paths:
            missing.append({"kind": "source_family_request_anchor", "reason": "source_request_anchor_unverified"})
        module = "github.com/" + cpa["repo"]
        internal_imports = [path for path in evidence["imports"] if path == module or path.startswith(module + "/")]
        if internal_imports:
            missing.append({"kind": "immutable_go_module_and_import_closure", "imports": internal_imports,
                            "reason": "module_revision_and_helpers_not_compiled"})
        missing.append({"kind":"request_protocol_account_and_call_path",
            "reason":"finite_local_primitives_do_not_establish_complete_incoming_to_upstream_flow"})
        complete=not missing and not source_errors and not target_errors
        row = {"id": "request-path-" + _digest(_canonical({"section": section, "paths": known_paths}))[:20],
               "required": True, "verified": complete, "equivalent": complete and result["target_protocol_proofs"]["ordinary_request"].get("verified") is True,
               "status":"unresolved" if not complete else "equivalent","effect_kind":"request_path_closure",
               "reason": "request_runtime_closure_unverified",
               "condition": {"incoming_protocol": "unverified", "target_account_types": "unverified",
                             "scope": "implicit_per_request_defaults"},
               "source_evidence": {"contract_id": cpa["contract_id"],
                                   "files": {path: cpa["files"][path] for path in known_paths},
                                   "candidates": evidence},
               "target_evidence": {"contract_id": target["contract_id"],
                                   "files": dict(target["files"]), "ordinary_request_verified": False},
               "closure": {"complete": complete, "requirements": missing,
                           "discovery_strategy": "immutable_git_tree_go_module_package_and_call_graph",
                           "module_version_identity_verified": False}}
        if result["configuration_scope"].get("verified") is True:
            row["analysis_scope"]="gateway_runtime_equivalence"
            row["configuration_scope_verified"]=True
            row["closure"]["module_version_identity_verified"]=True
            row["closure"]["source_package_inventory_complete"]=True
        result["sections"][section] = [row]
        for comparison in effect_comparisons:
            effect=comparison["source"]
            if effect["path"] not in known_paths:continue
            identifier=_digest(_canonical({"section":section,"source":effect,"target":comparison["target"]}))
            # A local primitive can be proved while its applicability to this
            # source account/protocol remains unknown. That gap stays blocking.
            path_complete=row["closure"]["complete"] is True
            result["sections"][section].append({"id":"request-effect-"+identifier[:20],"required":True,
                "effect_kind":"http_header","status":comparison["status"] if path_complete else "unresolved",
                "primitive_comparison_status":comparison["status"],"field":effect["field"],
                "primitive_verified":effect["primitive_verified"],
                "verified":path_complete and comparison["status"]!="unresolved",
                "equivalent":path_complete and comparison["status"]=="equivalent",
                "reason":comparison["reason"] or "header_effect_request_path_applicability_unverified",
                "condition":{"scope":comparison["scope"],"request_path_applicability_verified":path_complete},
                "source_evidence":effect,"target_evidence":comparison["target"],
                "closure":{"complete":path_complete,"requirements":copy.deepcopy(missing)}})
    result["verified"]=bool(result["sections"]) and not result["errors"] and all(
        behavior.get("verified") is True and behavior.get("equivalent") is True
        for rows in result["sections"].values() for behavior in rows if behavior.get("required",True))
    result["effect_catalog"]["complete"]=bool(result["sections"]) and all(
        behavior.get("closure",{}).get("complete") is True
        for rows in result["sections"].values() for behavior in rows)
    return result


def _request_behavior_parser_environment():
    import upstream_contract
    import source_compatibility
    import native_option_roles
    import response_policy
    namespaces=(globals(),vars(upstream_contract),vars(source_compatibility),vars(native_option_roles),vars(response_policy))
    return (_digest(_canonical(load_reviewed_bundle())),_parser_dependency_bindings(_derive_request_behavior_contract,namespaces))


def reviewed_request_behavior_contract(report=None):
    """Revalidate immutable public source bytes and return strict negative proof.

    This is computed outside immutable ``derived`` manifests, so introducing a
    stricter request behavior gate never rewrites or promotes a reviewed seed.
    No provider, checkout, network fetch, or upstream function execution occurs.
    """
    report = report if report is not None else load_reviewed_bundle()
    failure = {"format": 1, "required": True, "verified": False, "sections": {},
               "errors": [], "source_checkouts_used": False}
    snapshots, texts = {}, {}
    try:
        from native_runtime import _filesystem_path
        cache_root = str(_filesystem_path(report.get("cache_root") or Path(__file__).parent / ".upstream_cache"))
        for kind in ("cpa", "sub2api"):
            contract = report["contracts"][kind]
            if contract.get("source_objects_verified") is not True:
                raise ContractError("request source object authority is unverified")
            bound = load_snapshot(cache_root, kind, contract["commit"], include_texts=True)
            snapshot, source_texts = bound if isinstance(bound, tuple) and len(bound) == 2 else (None, None)
            if (not isinstance(snapshot, dict) or snapshot.get("contract_id") != _contract_id(snapshot)
                    or any(snapshot.get(key) != contract.get(key) for key in ("repo", "commit", "contract_id", "derived"))):
                raise ContractError("request source snapshot identity or schema changed")
            if not isinstance(source_texts, dict):
                raise ContractError("request source bytes or Git blobs are unverified")
            snapshots[kind], texts[kind] = snapshot, source_texts
        # Cache only parsing after all byte/object/schema checks above. The
        # parser identity invalidates cached results under tests/replacement.
        compiler=_derive_request_behavior_contract;environment=_request_behavior_parser_environment()
        key = (snapshots["cpa"]["contract_id"], snapshots["sub2api"]["contract_id"],compiler,environment)
        try:hash(key);cacheable=True
        except TypeError:cacheable=False
        with _REQUEST_BEHAVIOR_CACHE_LOCK:
            parsed = _REQUEST_BEHAVIOR_CACHE.get(key) if cacheable else None
            if parsed is not None:
                _REQUEST_BEHAVIOR_CACHE.move_to_end(key)
        if parsed is None:
            with _pure_parser_transaction():
                parsed = compiler(snapshots["cpa"], snapshots["sub2api"], texts["cpa"], texts["sub2api"])
            if cacheable:
                if compiler is not _derive_request_behavior_contract or environment!=_request_behavior_parser_environment():
                    raise ContractError("request behavior parser environment changed during compilation")
                with _REQUEST_BEHAVIOR_CACHE_LOCK:
                    _REQUEST_BEHAVIOR_CACHE[key] = copy.deepcopy(parsed)
                    while len(_REQUEST_BEHAVIOR_CACHE) > _PARSED_SNAPSHOT_CACHE_LIMIT:
                        _REQUEST_BEHAVIOR_CACHE.popitem(last=False)
        return copy.deepcopy(parsed)
    except (ContractError, KeyError, TypeError, AttributeError, ValueError) as error:
        failure["errors"].append({"reason": "request_behavior_source_unverified", "detail": str(error)})
        return failure


def _compatible_cpa_structure(reviewed, candidate, changes):
    before, after = reviewed.get("derived"), candidate.get("derived")
    if not isinstance(before, dict) or not isinstance(after, dict) or set(before) != set(after):
        return None
    expandable = {"structs", "managed_sections", "canonical_field_paths", "config_field_paths", "canonical_field_aliases"}
    def retained(old, new):
        if isinstance(old, dict):
            return isinstance(new, dict) and all(key in new and retained(value, new[key]) for key, value in old.items())
        return type(old) is type(new) and old == new
    if any(not retained(value, after[key]) if key in expandable else
           not isinstance(after[key], dict) if key == "model_catalog" else value != after[key]
           for key, value in before.items()):
        return None
    if (set(reviewed.get("files", {})) != set(candidate.get("files", {}))
            or any(change.get("kind") != "critical_source_changed" for change in changes)):
        return None
    old_texts, new_texts = _verified_source_texts(reviewed), _verified_source_texts(candidate)
    if old_texts is None or new_texts is None:
        return None
    catalog_sources = set((before.get("model_catalog_evidence") or {}).get("source_files", []))
    changed_go = []
    for change in changes:
        path = change["file"]
        if path.endswith(".go"):
            changed_go.append(path)
        elif path not in catalog_sources or not path.endswith(".json"):
            return None
    from source_compatibility import compatible_go_changes
    return compatible_go_changes(old_texts, new_texts, changed_go)


def _compatible_claude_documentation(reviewed, candidate):
    """Refresh informational docs without promoting closed runtime authority."""
    documents = reviewed.get("document_urls")
    if (not isinstance(documents, dict) or not documents
            or documents != candidate.get("document_urls")
            or set(reviewed.get("metadata_files", [])) != set(candidate.get("metadata_files", []))
            or set(reviewed.get("files", {})) != set(candidate.get("files", {}))
            or not set(documents).issubset(reviewed.get("files", {}))):
        return False
    before, after = reviewed.get("derived"), candidate.get("derived")
    if not isinstance(before, dict) or not isinstance(after, dict):
        return False
    for profile in (before, after):
        if (profile.get("protocol_verified") is not False
                or profile.get("documents_commit_bound") is not False
                or not isinstance(profile.get("client_version"), str) or not profile["client_version"]):
            return False
        fields = profile.get("documented_environment_fields")
        if (not isinstance(fields, list) or not fields
                or any(not isinstance(field, str) or not field for field in fields)
                or len(fields) != len(set(fields))):
            return False
    informational = {"client_version", "documented_environment_fields"}
    return (set(before["documented_environment_fields"]).issubset(after["documented_environment_fields"])
            and {key: value for key, value in before.items() if key not in informational}
            == {key: value for key, value in after.items() if key not in informational})


def _compatible_complete_configuration(reviewed,candidate):
    """Admit mechanically proved configuration updates, never gateway parity.

    A complete Git inventory necessarily contains many files absent from an
    older selected-file seed. That inventory extension is not a breaking
    account schema. Current source parsers must prove their consumers and
    retain the known configured shapes; unknown configured additions remain
    subject to the independent runtime producer/reconstruction guard.
    """
    kind=candidate.get("kind")
    if kind not in ("cpa","sub2api") or kind!=reviewed.get("kind"):
        return None
    if (candidate.get("source_objects_verified") is not True
            or candidate.get("go_inventory",{}).get("complete") is not True
            or not re.fullmatch(r"[0-9a-f]{40}",str(candidate.get("go_inventory",{}).get("tree_sha")))
            or _contract_id(candidate)!=candidate.get("contract_id")):
        return None
    texts=_verified_source_texts(candidate)
    if texts is None:return None
    # Reuse only the actual parser result for these freshly verified bytes;
    # manifest annotations never certify support or grant write authority.
    try:
        if _parse_verified_snapshot(candidate,texts)!=candidate.get("derived"):return None
    except (ContractError,ValueError,KeyError,TypeError):return None
    before,after=reviewed.get("derived",{}),candidate["derived"]
    def retained_fields(old,new,old_structs=None,new_structs=None,seen=()):
        if not isinstance(old,dict) or not isinstance(new,dict):return False
        for field,descriptor in old.items():
            current=new.get(field)
            if not isinstance(descriptor,dict) or not isinstance(current,dict):return False
            if descriptor.get("type")!=current.get("type") or descriptor.get("binding","")!=current.get("binding",""):return False
            typ=re.sub(r"^(?:\[\]|\*)+","",str(descriptor.get("type")))
            if old_structs and typ in old_structs and typ not in seen:
                if not new_structs or typ not in new_structs or not retained_fields(old_structs[typ],new_structs[typ],old_structs,new_structs,seen+(typ,)):return False
        # A new native requirement needs a producer before admission. Optional
        # fields may be discovered without asserting they were configured.
        if kind=="sub2api" and any("required" in str(info.get("binding","")).split(",")
                for name,info in new.items() if name not in old):return False
        return True
    if kind=="cpa":
        old_sections,new_sections=before.get("managed_sections"),after.get("managed_sections")
        if not isinstance(old_sections,dict) or not isinstance(new_sections,dict):return None
        for section,descriptor in old_sections.items():
            current=new_sections.get(section,{})
            if not retained_fields(descriptor.get("fields"),current.get("fields"),before.get("structs"),after.get("structs")):return None
        if (after.get("model_prefix",{}).get("verified") is not True
                or after.get("model_response_mapping",{}).get("verified") is not True
                or not after.get("authentication")
                or any(auth.get("cpa_auth",{}).get("verified") is not True for auth in after["authentication"].values())):return None
    else:
        for name in ("create_account_fields","update_account_fields","bulk_update_account_fields"):
            if not retained_fields(before.get(name),after.get(name)):return None
        if (after.get("openai_auth",{}).get("verified") is not True
                or after.get("header_override",{}).get("consumer_scope",{}).get("verified") is not True
                or after.get("capacity",{}).get("verified") is not True
                or after.get("native_openai_response_mapping",{}).get("verified") is not True
                or after.get("account_credential_roles",{}).get("verified") is not True):return None
    return {"proof_scope":"complete immutable source; current configuration schema/consumer parsers and retained known field shapes",
            "configuration_complete":True,"runtime_equivalent":False,
            "runtime_unverified":True,"unknown_configured_fields_require_producer_proof":True}


def _cpamp_comparison_extension(reviewed, candidate):
    """A complete immutable capture may add evidence to the packaged scope."""
    reviewed_inventory = reviewed.get("go_inventory", {})
    captured_inventory = candidate.get("go_inventory", {})
    tree = reviewed_inventory.get("tree_sha")
    legacy_capture = (captured_inventory.get("tree_sha") == reviewed.get("commit")
                      and reviewed.get("files") == candidate.get("files")
                      and reviewed.get("git_blobs") == candidate.get("git_blobs")
                      and {k: v for k, v in reviewed_inventory.items() if k not in ("tree_sha", "inventory_sha256")}
                      == {k: v for k, v in captured_inventory.items() if k not in ("tree_sha", "inventory_sha256")})
    return (reviewed.get("kind") == candidate.get("kind") == "cpamp"
            and reviewed.get("commit") == candidate.get("commit")
            and reviewed.get("repo") == candidate.get("repo")
            and candidate.get("source_objects_verified") is True
            and candidate.get("go_inventory", {}).get("complete") is True
            and (not tree or tree == captured_inventory.get("tree_sha") or legacy_capture)
            and _contract_id(candidate) == candidate.get("contract_id")
            and isinstance(reviewed.get("files"), dict) and bool(reviewed["files"])
            and all(candidate.get("files", {}).get(path) == digest
                    and candidate.get("git_blobs", {}).get(path) == reviewed.get("git_blobs", {}).get(path)
                    for path, digest in reviewed["files"].items())
            and reviewed.get("derived") == candidate.get("derived"))


def _compatible_cpamp_configuration(reviewed, candidate):
    if reviewed.get("kind") != "cpamp" or candidate.get("kind") != "cpamp":
        return None
    if (candidate.get("source_objects_verified") is not True
            or candidate.get("go_inventory", {}).get("complete") is not True
            or _contract_id(candidate) != candidate.get("contract_id")):
        return None
    before, after = _verified_source_texts(reviewed), _verified_source_texts(candidate)
    if before is None or after is None:
        return None
    import cpamp_contract
    try:
        old = _parse_verified_snapshot(reviewed, before)
        new = _parse_verified_snapshot(candidate, after)
        if old != reviewed.get("derived") or new != candidate.get("derived"):
            return None
        document_proof = cpamp_contract.document_schema_compatibility(before, after, parsed=(old, new))
        if document_proof.get("configuration_document_compatible") is True:
            return dict(document_proof, unknown_configured_fields_require_producer_proof=True)
        proof = cpamp_contract.configuration_compatibility(before, after)
        if (proof.get("configuration_compatible") is not True
                and proof.get("configuration_producers_unchanged") is not True):
            proof = cpamp_contract.document_schema_compatibility(before, after)
            if proof.get("configuration_document_compatible") is not True:
                return None
    except cpamp_contract.CPAMPContractError:
        return None
    return dict(proof, configuration_complete=proof.get("configuration_compatible") is True,
                unknown_configured_fields_require_producer_proof=True)


def compare_reviewed(reviewed, candidate):
    """Accept source-derived compatible schemas, retaining breaking-change gates."""
    if not isinstance(reviewed, dict) or reviewed.get("repo") != candidate.get("repo"):
        return {"status": "review_required", "changes": [{"kind": "unreviewed_repository"}]}
    metadata = set(reviewed.get("metadata_files", []))
    changes = []
    for path in sorted(set(reviewed.get("files", {})) | set(candidate.get("files", {}))):
        if path not in metadata and reviewed.get("files", {}).get(path) != candidate.get("files", {}).get(path):
            changes.append({"kind": "critical_source_changed", "file": path,
                            "before": reviewed.get("files", {}).get(path), "after": candidate.get("files", {}).get(path)})
    if reviewed.get("document_urls", {}) != candidate.get("document_urls", {}):
        changes.append({"kind": "documentation_authority_changed"})
    if set(reviewed.get("metadata_files", [])) != set(candidate.get("metadata_files", [])):
        changes.append({"kind": "review_scope_changed"})
    compatible = (reviewed.get("kind") == candidate.get("kind") == "codex" and changes
                  and all(change.get("kind") == "critical_source_changed"
                          and change.get("file") == "codex-rs/core/config.schema.json" for change in changes)
                  and _compatible_codex_schema(reviewed, candidate))
    evidence = "source_derived_provider_schema" if compatible else None
    catalogue = (reviewed.get("kind") == candidate.get("kind") == "cpa" and changes
                 and all(change.get("kind") == "critical_source_changed"
                         and change.get("file") == "internal/registry/models/models.json" for change in changes)
                 and _compatible_cpa_catalog(reviewed, candidate))
    if catalogue:
        compatible, evidence = True, "source_derived_model_catalog"
    structure = None
    if reviewed.get("kind") == candidate.get("kind") == "cpa" and changes and not compatible:
        structure = _compatible_cpa_structure(reviewed, candidate, changes)
        if structure is not None:
            compatible, evidence = True, "source_structured_cpa_compatibility"
    documentation = (reviewed.get("kind") == candidate.get("kind") == "claude_code" and changes
                     and all(change.get("kind") == "critical_source_changed"
                             and change.get("file") in reviewed.get("document_urls", {}) for change in changes)
                     and _compatible_claude_documentation(reviewed, candidate))
    if documentation:
        compatible, evidence = True, "documentation_only_closed_runtime_unverified"
    configuration=None
    peripheral_diagnostics=None
    if not compatible and changes:
        configuration=_compatible_complete_configuration(reviewed,candidate)
        if configuration is None:
            configuration=_compatible_cpamp_configuration(reviewed,candidate)
        if (configuration is not None and configuration.get("configuration_complete") is False
                and configuration.get("configuration_document_compatible") is not True):
            peripheral_diagnostics, configuration = configuration, None
            known = {row["file"] for row in peripheral_diagnostics.get("classified_changes", [])}
            changes = [dict(change, kind="compatible_configuration_peripheral_change" if change.get("file") in known
                            else "unverified_peripheral_source_changed") for change in changes]
        if configuration is not None:
            compatible = True
            evidence = ("source_derived_configuration_document_compatibility"
                        if configuration.get("configuration_document_compatible") is True
                        else "source_derived_configuration_compatibility")
    if compatible:
        changes = [dict(change, kind="compatible_source_changed") for change in changes]
    result = {"status": "review_required" if changes and not compatible else "verified_reviewed", "changes": changes,
            "reviewed_commit": reviewed.get("commit"), "observed_commit": candidate.get("commit"),
            "automatic_runtime_upgrade": False}
    if compatible:
        result["compatibility_evidence"] = evidence
    if structure is not None:
        result.update(structure)
    if configuration is not None:
        result.update(configuration)
    if peripheral_diagnostics is not None:
        result.update(peripheral_diagnostics)
    return result


def _last_reviewed(cache_root, kind, seed, now, *, offline=False):
    pointer = Path(cache_root) / "dynamic-contracts" / kind / "REVIEWED.json"
    try:
        commit = json.loads(pointer.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        commit = None
    baseline = load_snapshot(cache_root, kind, seed.get("commit"), now)
    if kind == "cpamp" and baseline and baseline.get("contract_id") != seed.get("contract_id") and not _cpamp_comparison_extension(seed, baseline):
        baseline = None
    comparison_seed = baseline or seed
    try:
        cached = baseline
        if commit != seed.get("commit"):
            cached = load_snapshot(cache_root, kind, commit, now) if commit else None
        if (kind == "cpamp" and cached and cached.get("commit") == seed.get("commit")
                and cached.get("contract_id") != seed.get("contract_id")
                and not _cpamp_comparison_extension(seed, cached)):
            cached = None
        if cached and compare_reviewed(comparison_seed, cached)["status"] == "verified_reviewed":
            return cached
    except (OSError, ValueError, TypeError):
        pass
    if baseline and compare_reviewed(seed, baseline)["status"] == "verified_reviewed":
        return baseline
    selected = copy.deepcopy(seed)
    if offline:
        if pointer.exists() or (pointer.parent / seed["commit"] / "CURRENT.json").exists():
            raise ContractError("reviewed generation source cache is invalid: " + kind)
        # A shipped seed can describe its build-time root, not a snapshot on this machine.
        selected.pop("root", None)
    return selected


def refresh_contracts(cache_root, fetch=None, *, sources=None, offline=False, now=None, reviewed_bundle=None, max_age=DEFAULT_PLAN_MAX_AGE):
    """Refresh every execution; retain reviewed contracts on error or source drift.

    offline is an explicit caller choice for generation/inspection only. Its
    report always blocks destructive sync because current authority is unknown.
    The optional reviewed_bundle is a trusted, operator-reviewed data manifest,
    never something constructed automatically from an unreviewed download.
    """
    now = time.time() if now is None else now
    if type(now) not in (int, float) or not math.isfinite(now) or now < 0:
        raise ContractError("invalid contract check time")
    if type(max_age) not in (int, float) or not math.isfinite(max_age) or max_age <= 0:
        raise ContractError("dynamic contract plan maximum age must be positive")
    fetch = fetch or public_source_http
    bundle = copy.deepcopy(reviewed_bundle) if reviewed_bundle is not None else load_reviewed_bundle()
    configured = copy.deepcopy(DEFAULT_SOURCES)
    if sources is not None and not isinstance(sources, dict):
        raise ContractError("configured source adapters must be an object")
    for kind, overrides in (sources or {}).items():
        if kind not in configured or not isinstance(overrides, dict):
            raise ContractError("unsupported configured source adapter")
        configured[kind].update(overrides)
    contracts, candidates, comparisons, warnings, provenance = {}, {}, {}, [], {}
    for kind, source in configured.items():
        source = _spec(kind, source)
        seed = bundle.get("contracts", {}).get(kind)
        if not isinstance(seed, dict):
            warnings.append(kind + ": no reviewed contract; schema is not accepted")
            comparisons[kind] = {"status": "review_required", "changes": [{"kind": "reviewed_contract_missing"}]}
            continue
        contracts[kind] = _last_reviewed(cache_root, kind, seed, now, offline=offline)
        if offline:
            comparisons[kind] = {"status": "offline_reviewed", "changes": []}
            provenance[kind] = {"status": "offline_not_current", "commit": contracts[kind].get("commit"), "ref": source["ref"]}
            continue
        try:
            candidate = fetch_snapshot(cache_root, kind, source, fetch, now)
            candidates[kind] = candidate
            if (kind == "cpamp" and candidate.get("go_inventory", {}).get("complete") is True
                    and candidate.get("files") != contracts[kind].get("files")):
                # Older captures omitted compiler JSON metadata. Re-acquire
                # the accepted immutable revision to extend evidence; never
                # supply candidate/default resolver values as the baseline.
                import cpamp_contract
                original = contracts[kind]
                original_texts = _verified_source_texts(original)
                try:
                    if original_texts is None:
                        raise cpamp_contract.CPAMPContractError("configuration baseline corpus is unavailable")
                    cpamp_contract._configuration_scope(original_texts)
                except cpamp_contract.CPAMPContractError:
                    baseline = fetch_snapshot(cache_root, kind, dict(source, ref=original["commit"]), fetch, now)
                    if not _cpamp_comparison_extension(original, baseline):
                        raise ContractError("CPAMP immutable comparison corpus extension changed existing evidence")
                    contracts[kind] = baseline
            if (kind == "cpa" and "root" not in contracts[kind]
                    and candidate.get("go_inventory",{}).get("complete") is not True
                    and candidate.get("files") != contracts[kind].get("files")):
                # A clean installation downloads the reviewed comparison
                # revision automatically; local Desktop checkouts are optional.
                baseline_source = dict(source, ref=contracts[kind]["commit"])
                baseline = fetch_snapshot(cache_root, kind, baseline_source, fetch, now)
                # The historical reviewed ref label differs from the immutable
                # retrieval ref. Rebind only that label after the complete
                # bytes/derived/Git-object identity matches the reviewed seed.
                bound = dict(baseline, ref=contracts[kind]["ref"], comparison_requested_ref=baseline["ref"])
                bound["contract_id"] = _contract_id(bound)
                if bound["contract_id"] != contracts[kind]["contract_id"]:
                    raise ContractError("reviewed CPA comparison revision changed")
                manifest = {key: value for key, value in bound.items() if key != "root"}
                _publish_json(Path(bound["root"]) / "manifest.json", manifest)
                contracts[kind] = bound
            # Preserve every already accepted constraint, including optional
            # provider fields adopted since the packaged reviewed baseline.
            comparison = compare_reviewed(contracts[kind], candidate)
            comparisons[kind] = comparison
            provenance[kind] = {k: candidate[k] for k in ("repo", "ref", "commit", "commit_date_utc", "extracted_at", "contract_id")}
            provenance[kind]["status"] = comparison["status"]
            if comparison["status"] == "verified_reviewed":
                contracts[kind] = candidate
                _publish_json(Path(cache_root) / "dynamic-contracts" / kind / "REVIEWED.json", candidate["commit"])
            else:
                warnings.append(kind + ": critical source drift; reviewed contract retained and writes blocked")
        except (ContractError, OSError) as error:
            failure = getattr(error, "source_failure", None)
            parsing = isinstance(failure, dict) and failure.get("phase") == "source_derive"
            comparisons[kind] = {"status": "source_derivation_failed" if parsing else "source_unavailable", "changes": []}
            provenance[kind] = {"status": "derivation_failed_not_current" if parsing else "unavailable_not_current", "repo": source["repo"], "ref": source["ref"]}
            if parsing:
                comparisons[kind]["source_failure"] = copy.deepcopy(failure)
                provenance[kind]["observed_commit"] = failure.get("observed_commit")
            warnings.append(kind + ": " + str(error) + "; reviewed contract retained and writes blocked")
    if "cpamp" in contracts and "cpa" in contracts:
        import cpamp_contract
        issues = cpamp_contract.validate_against_cpa(contracts["cpamp"]["derived"], contracts["cpa"]["derived"])
        if issues:
            comparisons["cpamp"]["possible_writer_issues"] = issues
            comparisons["cpamp"]["writer_compatibility"] = "partial_requires_document_validation"
            warnings.append("cpamp: optional writer capabilities differ from CPA; active document fields require validation: " + "; ".join(issues))
    verified = all(comparisons.get(k, {}).get("status") == "verified_reviewed" for k in configured)
    report = {"format": FORMAT, "checked_at": now, "plan_max_age_seconds": max_age, "offline": bool(offline), "contracts": contracts,
              "candidates": candidates, "comparisons": comparisons, "warnings": warnings, "provenance": provenance,
              "block_import": not verified, "required_sources_verified": verified,
              "usable": all(k in contracts for k in configured), "automatic_runtime_upgrade": False,
              "status": "verified" if verified else "offline_reviewed" if offline else "blocked",
              "evidence_mode": "reviewed_offline_generation" if offline else "current_authority" if verified else "unverified_current_authority",
              "cache_root": str(Path(cache_root).resolve()), "target_runtime_verified": False,
              "scope_limits": ["VS Code host metadata does not establish an extension protocol", "Claude Code closed runtime is not source-audited; official documentation has SHA256 evidence without a Git commit"]}
    report["contract_id"] = _report_id(report)
    if not offline:
        _publish_json(Path(cache_root) / "dynamic-contracts" / "last-report.json", report)
    return report


def refresh(settings, cache_root=None, fetch=None, *, offline=None):
    """Tool integration entry point; no management or model endpoint is contacted."""
    root = cache_root
    if not root:
        # Persisted relative cache paths travel with the installed package.
        # Explicit caller paths retain their existing CWD-based semantics.
        configured_root = settings.get("dynamic_contract_cache_dir") or ".upstream_cache"
        root = str(Path(__file__).resolve().parent / configured_root)
    offline = bool(settings.get("_dynamic_contract_offline", False)) if offline is None else bool(offline)
    sources = settings.get("dynamic_contract_sources", {})
    if not isinstance(sources, dict):
        raise ContractError("configured source adapters must be an object")
    for kind in DEFAULT_SOURCES:
        key = kind + "_source_ref"
        if settings.get(key):
            sources = copy.deepcopy(sources)
            sources.setdefault(kind, {})["ref"] = settings[key]
        if settings.get(kind + "_source_repo"):
            sources = copy.deepcopy(sources)
            sources.setdefault(kind, {})["repo"] = settings[kind + "_source_repo"]
    return refresh_contracts(root, fetch, sources=sources, offline=offline,
                             max_age=settings.get("dynamic_contract_plan_max_age_seconds", DEFAULT_PLAN_MAX_AGE))


def cached_report(settings, cache_root=None):
    """Explicit local inspection/generation profile; no network and no writes."""
    return refresh(settings, cache_root=cache_root, offline=True)


# Optional native export evidence is a separate generation. It never changes
# DEFAULT_SOURCES, the reviewed core manifest, or an existing contract ID.
NATIVE_WEB_IMPORT_FILES = (
    "backend/internal/handler/admin/account_data.go",
    "backend/internal/server/routes/admin.go",
    "frontend/src/components/admin/account/ImportDataModal.vue",
    "frontend/src/api/admin/accounts.ts",
    "backend/internal/service/account.go",
    "backend/internal/service/admin_account.go",
    "backend/internal/service/admin_service.go",
    "backend/internal/repository/account_repo.go",
    "backend/internal/handler/admin/account_handler.go",
    "backend/internal/service/gateway_scheduling.go",
    "backend/internal/handler/admin/grok_import_probe.go",
)


def _native_unavailable(reason):
    return {"format": "native-web-import-contract/1", "supported": False, "reasons": [reason]}


def _native_identity(core, hashes, blobs):
    return {"repo": core["repo"], "commit": core["commit"], "source_objects_verified": True,
            "files": dict(hashes), "git_blobs": dict(blobs),
            "core_target_identity": {"kind": "sub2api", "repo": core["repo"],
                                     "commit": core["commit"], "contract_id": core["contract_id"]},
            "core_configuration":{key:copy.deepcopy(core.get("derived",{}).get(key)) for key in
                ("create_account_fields","update_account_fields","group_write_schema","account_credential_roles")}}


def _native_derive(texts, identity):
    import native_export
    result = native_export.derive_native_contract(texts, identity)
    if (not isinstance(result, dict) or result.get("format") != "native-web-import-contract/1"
            or type(result.get("supported")) is not bool):
        raise ContractError("native source parser returned an invalid proof")
    if result["supported"] and result.get("source_binding") != identity:
        raise ContractError("native source parser lost its source identity")
    return result


def _native_result(derived):
    # Time and cache locations are deliberately excluded from portable proof.
    result = copy.deepcopy(derived)
    result["native_contract_sha256"] = _digest(_canonical(derived))
    return result


def _native_core_overlap(core, hashes, blobs):
    core_files, core_blobs = core.get("files"), core.get("git_blobs")
    if not isinstance(core_files, dict) or not isinstance(core_blobs, dict):
        raise ContractError("native core source identity is incomplete")
    # Every native file is anchored to the accepted complete core inventory.
    # A sidecar manifest cannot authorise its own changed hashes, including
    # files used only by the browser's data-import button.
    if not set(hashes).issubset(core_files):
        raise ContractError("native source is absent from accepted core inventory")
    for path in hashes:
        if hashes.get(path) != core_files[path] or blobs.get(path) != core_blobs.get(path):
            raise ContractError("native source differs from accepted core source")


def _native_require_supported(core, derived):
    # This is a proof check, not a commit/digest allowlist. The producer and
    # consumer parser must understand the exact schema, values and expiration
    # protection at the accepted immutable core identity on every rebuild.
    if not isinstance(derived,dict) or derived.get("supported") is not True:
        raise ContractError("native_source_schema_unsupported")
    identity=derived.get("source_binding") or {}
    if identity.get("core_target_identity")!={"kind":"sub2api","repo":core["repo"],
            "commit":core["commit"],"contract_id":core["contract_id"]}:
        raise ContractError("native source core binding differs")
    if identity.get("core_configuration")!=_native_identity(core,{},{}).get("core_configuration"):
        raise ContractError("native source configuration roles differ")
    _native_core_overlap(core,identity.get("files") or {},identity.get("git_blobs") or {})


def _native_base(cache_root, core):
    # Keep source paths short enough for standard Windows filesystem APIs.
    return Path(cache_root) / "native-web-import-contracts" / "sub2api" / core["commit"]


def _native_pointer(base, core):
    return base / ("CURRENT-" + core["contract_id"] + ".json")


def _load_native_snapshot(cache_root, core):
    base = _native_base(cache_root, core)
    try:
        generation = json.loads(_native_pointer(base, core).read_text(encoding="utf-8"))
        if not isinstance(generation, str) or not re.fullmatch(r"[0-9a-f]{32}", generation):
            return None
        root = base / generation
        manifest = _json((root / "manifest.json").read_text(encoding="utf-8"))
        hashes, blobs = manifest.get("files"), manifest.get("git_blobs")
        if (manifest.get("format") != 1 or manifest.get("kind") != "sub2api_native_web_import"
                or manifest.get("repo") != core["repo"] or manifest.get("commit") != core["commit"]
                or manifest.get("core_contract_id") != core["contract_id"]
                or manifest.get("source_objects_verified") is not True
                or not isinstance(hashes, dict) or not hashes
                or not isinstance(blobs, dict) or set(blobs) != set(hashes)):
            return None
        claimed = manifest.get("manifest_sha256")
        content = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
        if _digest(_canonical(content)) != claimed:
            return None
        _native_core_overlap(core, hashes, blobs)
        if manifest.get("uses_core_inventory") is True:
            if hashes!=core.get("files") or blobs!=core.get("git_blobs"):return None
            texts=_verified_source_texts(core)
            if texts is None:return None
        else:
            texts = {}
            for path, digest in hashes.items():
                target = root.joinpath(*path.split("/"))
                if (not target.resolve().is_relative_to(root.resolve()) or not target.is_file()
                        or target.stat().st_size > MAX_SOURCE_BYTES
                        or not re.fullmatch(r"[0-9a-f]{64}", str(digest))
                        or not re.fullmatch(r"[0-9a-f]{40}", str(blobs[path]))):
                    return None
                raw = target.read_bytes()
                if _digest(raw) != digest or git_blob_digest(raw) != blobs[path]:
                    return None
                texts[path] = raw.decode("utf-8")
        derived = _native_derive(texts, _native_identity(core, hashes, blobs))
        if derived != manifest.get("derived"):
            return None
        _native_require_supported(core, derived)
        return derived
    except ContractError:
        return None
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, ImportError):
        return None


def _fetch_native_snapshot(cache_root, core):
    texts=_verified_source_texts(core)
    uses_core=texts is not None and core.get("go_inventory",{}).get("complete") is True
    if uses_core:
        blobs=dict(core["git_blobs"])
    else:
        # Legacy selected-file fixtures can be verified at the same accepted
        # identity, but production automatic discovery uses the complete core.
        paths=list(core.get("files",{}))
        if not paths:raise ContractError("native core source inventory is unavailable")
        source = _spec("sub2api", {"repo": core["repo"], "ref": core["commit"],"files":paths})
        blobs = fetch_git_blobs(source, {"commit": core["commit"]}, public_source_http)
        def read(path):
            url = "https://raw.githubusercontent.com/" + core["repo"] + "/" + core["commit"] + "/" + path
            text = _get(public_source_http, url)
            raw = text.encode("utf-8")
            if git_blob_digest(raw) != blobs[path]:
                raise ContractError("native source bytes differ from the official Git blob")
            return path, text
        with ThreadPoolExecutor(max_workers=4) as pool:
            texts = dict(pool.map(read, paths))
    hashes = {path: _digest(text.encode("utf-8")) for path, text in texts.items()}
    _native_core_overlap(core, hashes, blobs)
    derived = _native_derive(texts, _native_identity(core, hashes, blobs))
    _native_require_supported(core, derived)
    manifest = {"format": 1, "kind": "sub2api_native_web_import", "repo": core["repo"],
                "commit": core["commit"], "core_contract_id": core["contract_id"],
                "extracted_at": time.time(), "source_objects_verified": True,
                "files": hashes, "git_blobs": blobs, "derived": derived,"uses_core_inventory":uses_core}
    manifest["manifest_sha256"] = _digest(_canonical(manifest))
    base = _native_base(cache_root, core)
    base.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".pending-", dir=base))
    try:
        if not uses_core:
            for path, text in texts.items():
                target = stage.joinpath(*path.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(text.encode("utf-8"))
        _publish_json(stage / "manifest.json", manifest)
        generation = uuid.uuid4().hex
        os.replace(stage, base / generation)
        stage = None
        _publish_json(_native_pointer(base, core), generation)
    finally:
        if stage is not None:
            if not stage.resolve().is_relative_to(base.resolve()):
                raise ContractError("native source staging escaped its cache directory")
            shutil.rmtree(stage)
    return derived


def refresh_native_contract(settings, dynamic_report=None, offline=False):
    """Optional native proof; only immutable public Git source may be contacted.

    Explicit online native generation may fill its separate portable cache.
    Offline use rechecks source bytes, Git blobs, parser output and core binding.
    Missing or unrecognized native evidence never changes the existing core gate.
    """
    if not isinstance(settings, dict) or type(offline) is not bool:
        return _native_unavailable("native_options_invalid")
    try:
        report = cached_report(settings) if dynamic_report is None else dynamic_report
        assert_reviewed(report)
        core = report["contracts"]["sub2api"]
        if (core.get("repo") != "Wei-Shaw/sub2api" or core.get("kind") != "sub2api"
                or not re.fullmatch(r"[0-9a-f]{40}", str(core.get("commit")))
                or not re.fullmatch(r"[0-9a-f]{64}", str(core.get("contract_id")))
                or core.get("source_objects_verified") is not True
                or _contract_id(core) != core["contract_id"]):
            return _native_unavailable("native_core_target_invalid")
    except Exception:
        return _native_unavailable("native_core_target_unavailable")
    cache_root = settings.get("dynamic_contract_cache_dir") or str(Path(__file__).parent / ".upstream_cache")
    try:
        derived = _load_native_snapshot(cache_root, core)
        if derived is not None:
            return _native_result(derived)
        if offline:
            return _native_unavailable("native_source_cache_missing_or_invalid")
        return _native_result(_fetch_native_snapshot(cache_root, core))
    except ContractError as error:
        if str(error)=="native_source_schema_unsupported":
            return _native_unavailable("native_source_schema_unsupported")
        return _native_unavailable("native_source_or_schema_unavailable")
    except Exception:
        return _native_unavailable("native_source_or_schema_unavailable")


def _report_id(report):
    return _digest(_canonical({"contracts": {k: report["contracts"][k].get("contract_id") for k in sorted(report["contracts"])},
        "checked_at": report.get("checked_at"), "plan_max_age_seconds": report.get("plan_max_age_seconds"),
        "provenance": report.get("provenance"), "evidence_mode": report.get("evidence_mode")}))


def assert_reviewed(report):
    receipt=_SOURCE_VALIDATION_SCOPE.get()
    if isinstance(report,_FrozenSourceDict) and isinstance(receipt,_SourceValidationReceipt):
        with _SOURCE_RECEIPT_LOCK:
            registered=_ACTIVE_SOURCE_RECEIPTS.get(receipt)
            if (registered is not None and registered[0] is report
                    and registered[1]==get_ident() and registered[2]==_source_task_identity()):return True
    return _assert_reviewed_full(report)


@_force_source_byte_checks
def _assert_reviewed_full(report):
    """Validate accepted source data for local policy compilation only.

    Explicit offline generation keeps block_import=True. A blocked online
    candidate never becomes usable simply by retaining reviewed source fields.
    Destructive operations still require assert_current and target binding.
    """
    if not isinstance(report, dict) or not report.get("usable"):
        raise ContractError("reviewed generation source contract is unavailable")
    offline = (report.get("offline") is True and report.get("status") == "offline_reviewed"
               and report.get("evidence_mode") == "reviewed_offline_generation" and report.get("block_import") is True)
    online = (report.get("offline") is False and report.get("status") == "verified"
              and report.get("evidence_mode") == "current_authority" and report.get("block_import") is False)
    if not (offline or online) or not isinstance(report.get("contracts"), dict) or set(report["contracts"]) != set(DEFAULT_SOURCES):
        raise ContractError("reviewed generation source evidence mode is invalid")
    bundle = load_reviewed_bundle()
    for kind, contract in report["contracts"].items():
        seed = bundle["contracts"].get(kind)
        if (not isinstance(contract, dict) or not seed or _contract_id(contract) != contract.get("contract_id")
                or report.get("comparisons", {}).get(kind, {}).get("status") != ("offline_reviewed" if offline else "verified_reviewed")):
            raise ContractError("reviewed generation source identity is invalid: " + kind)
        comparison_contract = contract
        actual = None
        if contract.get("root"):
            actual = load_snapshot(report.get("cache_root"), kind, contract.get("commit"))
            if not actual or actual.get("contract_id") != contract.get("contract_id"):
                raise ContractError("reviewed generation source cache is invalid: " + kind)
            # Comparison reads the verified cache identity, not a root supplied
            # by a report or bundle. No source fetch occurs in this reader.
            comparison_contract = actual
        elif contract.get("contract_id") != seed.get("contract_id"):
            raise ContractError("reviewed generation source seed identity is invalid: " + kind)
        # Both selects use the same CURRENT pointer when the reviewed and
        # observed commits coincide. Compare the snapshot verified above.
        if actual is not None and contract.get("commit") == seed.get("commit"):
            baseline = actual
        else:
            baseline = load_snapshot(report.get("cache_root"), kind, seed.get("commit")) if report.get("cache_root") else None
        comparison_seed = baseline if baseline and (baseline.get("contract_id") == seed.get("contract_id")
                         or _cpamp_comparison_extension(seed, baseline)) else seed
        if compare_reviewed(comparison_seed, comparison_contract)["status"] != "verified_reviewed":
            raise ContractError("reviewed generation source identity is invalid: " + kind)
    if _report_id(report) != report.get("contract_id"):
        raise ContractError("reviewed generation report identity is invalid")
    return True


@_force_source_byte_checks
def assert_current(report, cache_root=None, *, now=None, max_age=None):
    """Check plan evidence again immediately before destructive management I/O."""
    if not isinstance(report, dict) or report.get("block_import") or not report.get("required_sources_verified"):
        raise ContractError("current dynamic source contracts are required before account writes")
    now = time.time() if now is None else now
    stamp = report.get("checked_at")
    age = report.get("plan_max_age_seconds", DEFAULT_PLAN_MAX_AGE) if max_age is None else max_age
    if (type(now) not in (int, float) or not math.isfinite(now)
            or type(stamp) not in (int, float) or not math.isfinite(stamp)
            or type(age) not in (int, float) or not math.isfinite(age) or age <= 0
            or now < stamp - 300 or now - stamp > age):
        raise ContractError("dynamic source contract plan is expired or its clock evidence is invalid")
    if (not isinstance(report.get("contracts"), dict) or set(report["contracts"]) != set(DEFAULT_SOURCES)
            or not isinstance(report.get("provenance"), dict) or not isinstance(report.get("comparisons"), dict)):
        raise ContractError("dynamic source contract plan identity is invalid")
    cache_root = cache_root or report.get("cache_root")
    if not cache_root:
        raise ContractError("dynamic source contract cache identity is unavailable")
    for kind, contract in report.get("contracts", {}).items():
        if (report["comparisons"].get(kind, {}).get("status") != "verified_reviewed"
                or report["provenance"].get(kind, {}).get("status") != "verified_reviewed"
                or report["provenance"].get(kind, {}).get("contract_id") != contract.get("contract_id")
                or report["provenance"].get(kind, {}).get("commit") != contract.get("commit")):
            raise ContractError("dynamic source contract current-authority evidence is invalid: " + kind)
        actual = load_snapshot(cache_root, kind, contract.get("commit"), now=now)
        if actual is None or actual.get("contract_id") != contract.get("contract_id"):
            raise ContractError("dynamic source contract changed since plan creation: " + kind)
    expected = _report_id(report)
    if expected != report.get("contract_id") or set(report["contracts"]) != set(DEFAULT_SOURCES):
        raise ContractError("dynamic source contract plan identity is invalid")


def bind_target_revision(identity, report, *, fetch=None, cache_root=None, now=None):
    """Bind a public version label to official tag source before a reset.

    A release tag proves the selected source contract for that label, never the
    exact binary provenance of a deployment which did not publish its commit.
    All selected critical target files must match the current accepted contract.
    """
    assert_current(report, cache_root, now=now)
    if not isinstance(identity, dict):
        raise ContractError("target runtime revision is unverified")
    if isinstance(identity.get("commit"), str) and re.fullmatch(r"[0-9a-f]{40}", identity["commit"]):
        return verify_target_revision(identity, report)
    version = identity.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"v?\d+\.\d+\.\d+(?:[-+][A-Za-z0-9_.-]+)?", version):
        raise ContractError("target public version cannot be resolved to an official release tag")
    tag = "v" + version.removeprefix("v")
    source = report["contracts"]["sub2api"]
    spec = _spec("sub2api", {"repo": source["repo"], "ref": tag,
        "files": [p for p in source["files"] if p not in source.get("document_urls", {})],
        "metadata_files": source.get("metadata_files", []), "documents": source.get("document_urls", {})})
    target_cache = Path(cache_root or report["cache_root"]) / "target-runtime-contracts"
    try:
        candidate = fetch_snapshot(target_cache, "sub2api", spec, fetch or public_source_http, now=now)
    except ContractError as error:
        raise ContractError("target version " + tag + " could not be bound to official source: " + str(error)) from None
    comparison = compare_reviewed(source, candidate)
    if comparison["status"] != "verified_reviewed":
        changed = [item.get("file") for item in comparison["changes"] if item.get("file")]
        raise ContractError("target version " + tag + " (" + candidate["commit"] + ") source differs from the selected current contract (" + source["commit"] + "): " +
                            ", ".join(changed[:5]) + "; select the deployed source ref and revalidate before account deletion")
    binding = {"format": FORMAT, "verified": True, "binding_mode": "official_tag_source_equivalence",
        "observed_identity": copy.deepcopy(identity), "tag": tag, "target_commit": candidate["commit"],
        "source_commit": source["commit"], "source_contract_id": source["contract_id"],
        "target_contract": candidate, "cache_root": str(target_cache.resolve()),
        "checked_at": report["checked_at"], "plan_max_age_seconds": report["plan_max_age_seconds"],
        "target_binary_commit_verified": False}
    binding["binding_id"] = _digest(_canonical(binding))
    return binding


def verify_target_revision(identity, report, *, binding=None, now=None):
    """Compare an independently observed deployment revision; never probe it.

    Source HEAD/release discovery alone cannot prove a deployed server revision.
    A target version is sufficient only when that exact tag was the configured
    source ref. Otherwise the caller needs the deployment's full commit SHA.
    """
    if not isinstance(identity, dict) or not isinstance(report, dict) or report.get("block_import"):
        raise ContractError("target runtime identity or current source evidence is unavailable")
    source = report.get("contracts", {}).get("sub2api", {})
    commit, version = identity.get("commit"), identity.get("version")
    if binding is not None:
        if (not isinstance(binding, dict) or binding.get("binding_mode") != "official_tag_source_equivalence"
                or binding.get("source_contract_id") != source.get("contract_id")
                or not isinstance(binding.get("cache_root"), str) or not binding["cache_root"]
                or not isinstance(binding.get("target_contract"), dict)
                or _digest(_canonical({k: v for k, v in binding.items() if k != "binding_id"})) != binding.get("binding_id")):
            raise ContractError("target release source binding identity is invalid")
        current = time.time() if now is None else now
        stamp, age = binding.get("checked_at"), binding.get("plan_max_age_seconds")
        if (type(current) not in (int, float) or not math.isfinite(current)
                or type(stamp) not in (int, float) or not math.isfinite(stamp)
                or type(age) not in (int, float) or not math.isfinite(age) or age <= 0
                or current < stamp - 300 or current - stamp > age):
            raise ContractError("target release source binding is expired")
        actual = load_snapshot(binding.get("cache_root"), "sub2api", binding.get("target_commit"), now=current)
        if (not actual or actual.get("contract_id") != binding.get("target_contract", {}).get("contract_id")
                or compare_reviewed(source, actual)["status"] != "verified_reviewed"):
            raise ContractError("target release source binding changed since plan creation")
        if isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit):
            matches = commit == binding["target_commit"]
        else:
            matches = isinstance(version, str) and version.removeprefix("v") == binding["tag"].removeprefix("v")
        if not matches:
            raise ContractError("target runtime identity differs from the verified official release binding")
        return {"verified": True, "commit": binding["target_commit"], "observed_identity": copy.deepcopy(identity),
                "binding_mode": binding["binding_mode"],
                "target_binary_commit_verified": bool(isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit))}
    if isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit):
        if commit != source.get("commit"):
            raise ContractError("target runtime commit differs from the selected source contract")
    elif isinstance(version, str) and re.fullmatch(r"v?\d+\.\d+\.\d+(?:[-+][A-Za-z0-9_.-]+)?", version):
        if source.get("ref", "").removeprefix("v") != version.removeprefix("v"):
            raise ContractError("target runtime version is not bound to the selected source ref")
    else:
        raise ContractError("target runtime revision is unverified")
    return {"verified": True, "commit": source["commit"], "observed_identity": copy.deepcopy(identity)}


def _go_value(value, typ, path):
    """Check the primitive/collection DTO values shared by account and group gates."""
    if typ.startswith("*"):
        return None if value is None else _go_value(value, typ[1:], path)
    if typ.startswith("[]"):
        if not isinstance(value, list):
            return path + ": expected array"
        for index, item in enumerate(value):
            error = _go_value(item, typ[2:], path + "[" + str(index) + "]")
            if error:
                return error
        return None
    if typ.startswith("map[string]"):
        if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
            return path + ": expected object with string keys"
        for key, item in value.items():
            error = _go_value(item, typ[len("map[string]"):], path + "." + key)
            if error:
                return error
        return None
    if typ in ("any", "interface{}"):
        if value is None or type(value) in (str, bool, int):
            return None
        if type(value) is float and math.isfinite(value):
            return None
        if isinstance(value, list):
            return _go_value(value, "[]any", path)
        if isinstance(value, dict):
            return _go_value(value, "map[string]any", path)
        return path + ": expected finite JSON value"
    if typ == "string":
        return None if isinstance(value, str) else path + ": expected string"
    if typ == "bool":
        return None if type(value) is bool else path + ": expected boolean"
    if re.fullmatch(r"u?int(?:8|16|32|64)?", typ):
        if type(value) is not int:
            return path + ": expected integer"
        bits = int(re.search(r"\d+", typ).group()) if re.search(r"\d+", typ) else 64
        lower, upper = (0, 2 ** bits - 1) if typ.startswith("u") else (-(2 ** (bits - 1)), 2 ** (bits - 1) - 1)
        return None if lower <= value <= upper else path + ": integer exceeds DTO range"
    if typ in ("float32", "float64"):
        return None if type(value) in (int, float) and math.isfinite(value) else path + ": expected finite number"
    return path + ": unsupported authoritative DTO type " + typ


def group_field_name(role, report, operation="create"):
    """Resolve a converter's Go source-field role to the selected JSON tag."""
    try:
        schema = report["contracts"]["sub2api"]["derived"]["group_write_schema"]
        if schema.get("verified") is not True or operation not in ("create", "update"):
            raise KeyError
        names = [name for name, field in schema[operation].items() if field.get("source_field") == role]
        if len(names) != 1 or role not in schema["supported_source_roles"]:
            raise KeyError
        return names[0]
    except (KeyError, TypeError, AttributeError):
        raise ContractError("verified group DTO source role is unavailable or ambiguous: " + str(role)) from None


def _group_pricing_profile(report):
    try:
        schema = report["contracts"]["sub2api"]["derived"]["group_write_schema"]
        codec = schema["pricing_codec"]
        if schema.get("verified") is not True or codec.get("verified") is not True:
            raise KeyError
        return codec
    except (KeyError, TypeError, AttributeError):
        raise ContractError("verified group pricing codec is unavailable") from None


def group_pricing_field_name(role, report):
    """Resolve a supported pricing source-field role to its selected JSON tag."""
    codec = _group_pricing_profile(report)
    names = [name for name, field in codec["fields"].items() if field.get("source_field") == role]
    if len(names) != 1 or role not in codec["supported_source_roles"]:
        raise ContractError("supported pricing DTO source role is unavailable or ambiguous: " + str(role))
    return names[0]


def group_pricing_mode(role, report):
    """Return a billing constant value from the selected Go enum owner."""
    value = _group_pricing_profile(report).get("billing_modes", {}).get(role)
    if not isinstance(value, str):
        raise ContractError("verified pricing billing mode source role is unavailable: " + str(role))
    return value


def _group_pricing_pattern(model, codec):
    """Normalize one pricing pattern with the selected source-owned rules."""
    if not isinstance(model, str):
        raise ContractError("group pricing model must be a string")
    normalization = codec["model_normalization"]
    suffix = normalization["wildcard_suffix"]
    pattern = model.strip()
    wildcard = bool(suffix) and pattern.endswith(suffix)
    prefix = pattern[:-len(suffix)] if wildcard else pattern
    prefix = prefix.strip().lower()
    if prefix.startswith(normalization["replace_prefix"]):
        prefix = prefix.replace(normalization["replace_from"], normalization["replace_to"])
    return prefix, wildcard


def group_pricing_model_key(model, platform, report):
    """Return (platform, normalized pattern), preserving the terminal wildcard."""
    if not isinstance(platform, str) or not platform.strip():
        raise ContractError("group pricing adapter requires an explicit platform without parent group context")
    codec = _group_pricing_profile(report)
    prefix, wildcard = _group_pricing_pattern(model, codec)
    return platform, prefix + (codec["model_normalization"]["wildcard_suffix"] if wildcard else "")


def _validate_group_pricing(values, codec, path):
    """Validate explicit-platform adapter inputs, not native parent inheritance."""
    if codec.get("verified") is not True:
        return [path + ": verified group pricing codec is unavailable"]
    if values is None:
        return []
    if not isinstance(values, list):
        return [path + ": expected pricing array"]
    fields, names = codec["fields"], codec["field_names"]
    supported = set(names.values())
    errors, seen = [], {}
    for index, entry in enumerate(values):
        location = path + "[" + str(index) + "]"
        if not isinstance(entry, dict):
            errors.append(location + ": expected pricing object")
            continue
        for key, value in entry.items():
            if key not in supported:
                errors.append(location + "." + str(key) + ": unsupported current group pricing field")
                continue
            field = fields[key]
            typ = "string" if field["source_field"] == "BillingMode" else field["type"]
            error = _go_value(value, typ, location + "." + key)
            if error:
                errors.append(error)
            if field.get("binding"):
                errors.append(location + "." + key + ": unsupported pricing DTO binding")
        mode = entry.get(names["BillingMode"], "")
        if mode not in codec["allowed_billing_modes"]:
            errors.append(location + ": unsupported authoritative billing mode")
        if mode in codec["per_request_required_modes"] and entry.get(names["PerRequestPrice"]) is None:
            errors.append(location + ": this billing mode requires a per-request price")
        for role in codec["nonnegative_source_roles"]:
            key = names.get(role)
            value = entry.get(key) if key else None
            if type(value) in (int, float) and value < 0:
                errors.append(location + "." + key + ": price must be nonnegative")
        models = entry.get(names["Models"])
        if not isinstance(models, list) or not models:
            errors.append(location + ": group pricing requires at least one model")
            continue
        platform = entry.get(names["Platform"], "")
        if not isinstance(platform, str):
            continue
        if not platform.strip():
            errors.append(location + ": pricing adapter requires an explicit platform; native inheritance needs parent group context")
            continue
        for model in models:
            if not isinstance(model, str):
                continue
            prefix, wildcard = _group_pricing_pattern(model, codec)
            for previous, previous_wildcard in seen.setdefault(platform, []):
                conflict = (prefix == previous if not wildcard and not previous_wildcard else
                            prefix.startswith(previous) if previous_wildcard and not wildcard else
                            previous.startswith(prefix) if wildcard and not previous_wildcard else
                            prefix.startswith(previous) or previous.startswith(prefix))
                if conflict:
                    errors.append(location + ": model pricing patterns conflict in the same platform")
                    break
            seen[platform].append((prefix, wildcard))
    return errors


def validate_group_payload(payload, report, operation="create"):
    """Validate represented group fields without claiming all server business rules."""
    return _validate_group_fields(payload, report, operation)


def validate_observed_group_identity(group, report):
    """Validate the name and platform fields covered by a response signature."""
    names = [group_field_name(role, report) for role in ("Name", "Platform")]
    if not isinstance(group, dict) or any(name not in group for name in names):
        return ["observed group identity is incomplete"]
    return _validate_group_fields({name: group[name] for name in names}, report, "create", identity_only=True)


def _validate_group_fields(payload, report, operation, *, identity_only=False):
    try:
        schema = report["contracts"]["sub2api"]["derived"]["group_write_schema"]
        if schema.get("verified") is not True or operation not in ("create", "update"):
            raise KeyError
        fields = schema[operation]
        if not isinstance(fields, dict) or not fields or not isinstance(payload, dict):
            raise KeyError
    except (KeyError, TypeError, AttributeError):
        return ["target group DTO schema, operation or payload is unavailable"]
    errors = []
    for key, value in payload.items():
        if key not in fields:
            errors.append(str(key) + ": unsupported target group DTO field")
            continue
        field = fields[key]
        if field.get("source_field") == "ModelPricing":
            codec = schema.get("pricing_codec")
            if not isinstance(codec, dict) or field.get("type", "").lstrip("*") != "[]" + codec.get("type", ""):
                errors.append(key + ": verified named pricing DTO codec is unavailable")
            else:
                errors.extend(_validate_group_pricing(value, codec, key))
            continue
        error = _go_value(value, field.get("type", ""), key)
        if error:
            errors.append(error)
    for key, field in fields.items():
        if identity_only and key not in payload:
            continue
        present, value = key in payload, payload.get(key)
        typ = field.get("type", "")
        empty = (not present or value is None or (not typ.startswith("*") and value in ("", False, 0, [], {})))
        binding = [part for part in field.get("binding", "").split(",") if part]
        if "required" in binding and empty:
            errors.append(key + ": required group DTO field is missing or empty")
        if not present or ("omitempty" in binding and empty):
            continue
        for rule in binding:
            if rule in ("required", "omitempty"):
                continue
            if rule.startswith("oneof="):
                if value is not None and str(value) not in rule[6:].split():
                    errors.append(key + ": value is outside authoritative group DTO oneof")
                continue
            custom = schema.get("custom_bindings", {}).get(rule)
            if not isinstance(custom, dict) or custom.get("verified") is not True:
                errors.append(key + ": unsupported authoritative group binding " + rule)
            elif value not in custom.get("allowed_values", []):
                errors.append(key + ": value is outside registered group platforms")
    for role, constraint in schema.get("business_constraints", {}).items():
        if identity_only and role not in ("Name", "Platform"):
            continue
        try:
            key = group_field_name(role, report, operation)
        except ContractError as error:
            errors.append(str(error))
            continue
        if constraint.get("verified") is not True:
            errors.append(key + ": group business constraint is unverified")
            continue
        value = payload.get(key, constraint.get("create_missing_value") if operation == "create" else None)
        if value is not None and (type(value) not in (int, float) or not math.isfinite(value)
                                  or value <= constraint["exclusive_minimum"]):
            errors.append(key + ": group business constraint requires a finite value above its exclusive minimum")
    return errors


def validate_account_payload(payload, report, operation="create"):
    """Validate target DTO shape before writes; do not infer business behavior.

    Response timestamps are intentionally not coerced here. A restore owner
    must explicitly convert an ISO response value to the request DTO's Unix
    integer, retain credentials and resolve group identities before this gate.
    """
    operation_fields = {"create": "create_account_fields", "update": "update_account_fields", "bulk_update": "bulk_update_account_fields"}
    if operation not in operation_fields or not isinstance(report, dict):
        return ["target account operation or contract is unavailable"]
    fields = report.get("contracts", {}).get("sub2api", {}).get("derived", {}).get(operation_fields[operation])
    if not isinstance(fields, dict) or not fields or not isinstance(payload, dict):
        return ["target account DTO schema or payload is unavailable"]
    errors = []
    def check(value, typ, path):
        return _go_value(value, typ, path)
    for key, value in payload.items():
        if key not in fields:
            errors.append(str(key) + ": unsupported target DTO field")
            continue
        field = fields[key]
        error = check(value, field.get("type", ""), key)
        if error:
            errors.append(error)
        binding = field.get("binding", "")
        oneof = re.search(r"(?:^|,)oneof=([^,]+)", binding)
        if oneof and value is not None and value != "" and value not in oneof.group(1).split():
            errors.append(key + ": value is outside authoritative DTO oneof")
    for key, field in fields.items():
        if "required" in field.get("binding", "").split(",") and (key not in payload or payload[key] in (None, "", [], {})):
            errors.append(key + ": required target DTO field is missing or empty")
    return errors


def validate_document(document, report):
    """Validate represented account fields; unavailable schemas are errors."""
    if not isinstance(document, dict):
        return ["CPA configuration must be a mapping"]
    try:
        derived = report["contracts"]["cpa"]["derived"]
        sections, structs = derived["managed_sections"], derived["structs"]
        if not sections or not structs:
            raise KeyError
    except (KeyError, TypeError):
        return ["CPA authoritative schema is unavailable; account fields are unverified"]
    errors = []
    provider_group_fields = derived.get("provider_group_fields", {})
    if provider_group_fields is None:
        provider_group_fields = {}
    if (not isinstance(provider_group_fields, dict)
            or any(not isinstance(provider, str) or not isinstance(fields, list)
                   or any(not isinstance(field, str) or not field for field in fields)
                   for provider, fields in provider_group_fields.items())):
        return ["CPA provider group field mapping is unavailable"]
    provider_named_types = set()
    for provider, field_names in provider_group_fields.items():
        for section_name, family in derived["key_families"].items():
            if family != provider:
                continue
            descriptor = sections.get(section_name)
            if not isinstance(descriptor, dict):
                continue
            for field_name in field_names:
                typ = descriptor["fields"].get(field_name, {}).get("type", "")
                name = re.sub(r"^(?:\[\]|\*)+", "", typ)
                if name not in structs and re.search(r"(?:^|\.)[A-Z]", name):
                    provider_named_types.add(name)
    root_fields = set(structs.get("Config", {}))
    for path in list(derived.get("canonical_field_paths", {})) + list(derived.get("canonical_aliases", {})) + list(derived.get("canonical_aliases", {}).values()):
        root_fields.add(path.split(".", 1)[0])
    for key in document:
        if key not in root_fields:
            errors.append(str(key) + ": root field is absent from the authoritative contract")
    def primitive(value, typ, path):
        if typ.startswith("*"):
            if value is None:
                return
            typ = typ[1:]
        if typ.startswith("[]"):
            if not isinstance(value, list):
                errors.append(path + ": expected list")
            else:
                for i, entry in enumerate(value):
                    primitive(entry, typ[2:], path + "[%d]" % i)
        elif typ.startswith("map["):
            if not isinstance(value, dict):
                errors.append(path + ": expected mapping")
            elif typ == "map[string]string":
                for key, entry in value.items():
                    if not isinstance(key, str) or not isinstance(entry, str):
                        errors.append(path + ": expected string keys and values")
        elif typ == "string" and not isinstance(value, str):
            errors.append(path + ": expected string")
        elif typ == "bool" and type(value) is not bool:
            errors.append(path + ": expected boolean")
        elif re.fullmatch(r"u?int(?:8|16|32|64)?", typ) and type(value) is not int:
            errors.append(path + ": expected integer")
        elif typ in ("float32", "float64") and (type(value) not in (int, float) or not math.isfinite(value)):
            errors.append(path + ": expected finite number")
    def visit(value, fields, path):
        if not isinstance(value, dict):
            errors.append(path + ": expected mapping")
            return
        for key, child in value.items():
            definition = fields.get(key)
            if definition is None:
                errors.append(path + "." + str(key) + ": field is absent from the authoritative contract")
                continue
            typ = definition["type"]
            name = re.sub(r"^(?:\[\]|\*)+", "", typ)
            if name in structs:
                if typ.startswith("[]"):
                    if not isinstance(child, list):
                        errors.append(path + "." + key + ": expected list")
                    else:
                        for i, entry in enumerate(child):
                            visit(entry, structs[name], path + "." + key + "[%d]" % i)
                elif child is not None:
                    visit(child, structs[name], path + "." + key)
            elif not typ.startswith("map[") and re.search(r"(?:^|\.)[A-Z]", name):
                if name in provider_named_types:
                    if child is not None and not isinstance(child, (bool, int, float, str)):
                        errors.append(path + "." + key + ": expected scalar for named source type")
                else:
                    errors.append(path + "." + key + ": named source type is unresolved")
            else:
                primitive(child, typ, path + "." + key)
    for section, descriptor in sections.items():
        entries = document.get(section)
        if entries is not None:
            if not isinstance(entries, list):
                errors.append(section + ": expected account list")
            else:
                for index, entry in enumerate(entries):
                    visit(entry, descriptor["fields"], section + "[%d]" % index)
    canonical = document.get("api-keys")
    if isinstance(canonical, dict):
        for family, groups in canonical.items():
            section = next((key for key, val in derived["key_families"].items() if val == family), None)
            if section is None:
                errors.append("api-keys." + str(family) + ": unknown provider family")
                continue
            if not isinstance(groups, list):
                errors.append("api-keys." + family + ": expected group list")
                continue
            descriptor = sections[section]
            for i, group in enumerate(groups):
                path = "api-keys." + family + "[%d]" % i
                if not isinstance(group, dict) or not isinstance(group.get("keys"), list):
                    errors.append(path + ": group keys must be a list")
                    continue
                provider_fields = provider_group_fields.get(family, [])
                fields = dict(descriptor["fields"]) if family == "openai-compatibility" else {
                    key: descriptor["fields"].get(key, {"type": "string"})
                    for key in derived["shared_group_fields"] + ["name", "base-url"]
                }
                if family != "openai-compatibility":
                    for field in provider_fields:
                        if field not in descriptor["fields"]:
                            errors.append(path + ": provider group field schema is unresolved")
                        else:
                            fields[field] = descriptor["fields"][field]
                fields.update({key: {"type": "any"} for key in derived.get("group_metadata_fields", [])})
                visit({k: v for k, v in group.items() if k != "keys"}, fields, path)
                key_fields = {key: val for key, val in descriptor["fields"].items() if key != "base-url"}
                key_fields.update({key: {"type": "any"} for key in derived.get("group_metadata_fields", [])})
                if family == "openai-compatibility":
                    entry_type = descriptor["fields"].get("api-key-entries", {}).get("type", "")[2:]
                    key_fields = structs.get(entry_type, {})
                    if not key_fields:
                        errors.append(path + ": compatibility key schema is unresolved")
                    key_fields = dict(key_fields, **{key: {"type": "any"} for key in derived.get("group_metadata_fields", [])})
                for j, key in enumerate(group["keys"]):
                    visit({k: v for k, v in key.items() if v is not None} if isinstance(key, dict) else key, key_fields, path + ".keys[%d]" % j)
    return sorted(set(errors))


def normalize_document(document, report):
    """Convert reviewed CPA YAML boundary layouts to the legacy adapter shape.

    This mirrors the reviewed source's group inheritance rules. It preserves
    each credential entry separately and copies values without endpoint/model
    inference. Source drift is handled by the caller's current-contract gate;
    offline generation can explicitly use the reviewed cached interpretation.
    """
    errors = validate_document(document, report)
    if errors:
        raise ContractError("CPA source document is not represented by the reviewed contract: " + "; ".join(errors[:12]))
    derived = report["contracts"]["cpa"]["derived"]
    working, out = copy.deepcopy(document), copy.deepcopy(document)
    absent = object()
    def lookup(root, path):
        value = root
        for part in path.split("."):
            if not isinstance(value, dict) or part not in value:
                return absent
            value = value[part]
        return value
    def put(root, path, value):
        parts = path.split(".")
        target = root
        for part in parts[:-1]:
            if not isinstance(target.get(part), dict):
                target[part] = {}
            target = target[part]
        target[parts[-1]] = copy.deepcopy(value)
    # Canonical presence wins even for false/null, as the upstream YAML
    # boundary specifies. Historical alias order remains source-derived.
    for old, current in derived.get("canonical_aliases", {}).items():
        value = lookup(working, old)
        if lookup(working, current) is absent and value is not absent:
            put(working, current, value)
    for legacy, current in derived.get("canonical_field_aliases", {}).items():
        if "[]" in legacy or legacy == current:
            continue
        value = lookup(working, current)
        if value is not absent:
            put(out, legacy, value)
    families = document.get("api-keys")
    if isinstance(families, dict):
        metadata = set(derived.get("group_metadata_fields", []))
        for section, family in derived["key_families"].items():
            if family not in families:
                continue
            entries = []
            for group in families[family]:
                if family == "openai-compatibility":
                    item = {key: copy.deepcopy(value) for key, value in group.items() if key != "keys" and key not in metadata}
                    item["api-key-entries"] = [{key: copy.deepcopy(value) for key, value in entry.items() if key not in metadata} for entry in group["keys"]]
                    entries.append(item)
                    continue
                for key in group["keys"]:
                    inherited_fields = set(derived["shared_group_fields"])
                    inherited_fields.update(derived.get("provider_group_fields", {}).get(family, []))
                    item = {field: copy.deepcopy(value) for field, value in group.items()
                            if field == "base-url" or field in inherited_fields}
                    for field, value in key.items():
                        if field in metadata or value is None:
                            continue
                        if field == "connection-pool" and isinstance(item.get(field), dict) and isinstance(value, dict):
                            item[field].update({name: copy.deepcopy(setting) for name, setting in value.items() if setting is not None})
                        else:
                            item[field] = copy.deepcopy(value)
                    entries.append(item)
            out[section] = entries
        if isinstance(out.get("api-keys"), dict):
            out.pop("api-keys")
    return out
