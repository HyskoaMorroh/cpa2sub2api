"""Run a complete, unmodified CPA source behind source-bound Sub2API accounts."""
from __future__ import annotations

import argparse
import asyncio
import base64
import copy
import hashlib
import hmac
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import zlib
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import ProxyHandler, build_opener

from relay.config import _atomic_write, _private_dir, _state_lock

try:
    import image_normalize
except ImportError:  # optional in minimal test environments
    image_normalize = None


FORMAT = "cpa2sub2api-official-runtime"
CUTOVER_LOCK_PROTOCOL = 2
SCOPE_HEADER = "x-cpa-request-scope"
PIN_HEADER = "x-cpa2sub2api-pin"
PIN_REGISTRY = "/__cpa2sub2api/registry"
SCOPE_TEMPLATE = "{{user_id}}/{{api_key_id}}/{{request_id}}"
ROOT = Path(__file__).resolve().parent
HOP_HEADERS = frozenset({"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
                         "te", "trailer", "transfer-encoding", "upgrade"})

# Retain the legacy three capture groups for external callers only. A match cannot authorize replay.
_IMAGE_LIMIT_RE = re.compile(
    r"(?:image|per[- ]image|each image)[^.!?\n]{0,100}"
    r"(?:larger than|exceeds|maximum(?:\s+size)?(?:\s+of)?|limit(?:ed)?(?:\s+(?:to|is))?|max(?:imum)?|must be (?:under|below|smaller than))"
    r"[^0-9]{0,40}(\d+)\s*bytes?"
    r"|(?:larger than|exceeds|maximum(?:\s+size)?(?:\s+of)?|limit(?:ed)?(?:\s+(?:to|is))?|max(?:imum)?|must be (?:under|below|smaller than))"
    r"[^.!?\n]{0,60}(?:image|per[- ]image|each image)[^0-9.!?\n]{0,40}(\d+)\s*bytes?"
    r"|(?:larger than|exceeds|maximum(?:\s+size)?(?:\s+of)?|limit(?:ed)?(?:\s+(?:to|is))?|max(?:imum)?|must be (?:under|below|smaller than))"
    r"[^0-9.!?\n]{0,100}(\d+)\s*bytes?[^.!?\n]{0,40}(?:per[- ]image|per image|image)", re.I)

_IMAGE_LIMIT_NUMBER = r"(?<![\d,.])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![\d,.])"
_IMAGE_LIMIT_UNIT = r"(?:bytes?|[KMGT]i?B)"
_IMAGE_LIMIT_CUE = (
    r"(?:maximum(?:\s+(?:allowed\s+)?(?:size|limit))?(?:\s+of)?|"
    r"max(?:imum)?(?:\s+(?:size|limit))?(?:\s+of)?|"
    r"limit(?:ed)?(?:\s+(?:to|is|of))?|"
    r"larger\s+than|greater\s+than|is\s+(?:limited\s+to|larger\s+than|greater\s+than)|"
    r"exceeds?|cannot\s+exceed|must\s+not\s+exceed|"
    r"must\s+be\s+(?:under|below|(?:smaller|less)\s+than|at\s+most|no\s+more\s+than))"
)
_IMAGE_LIMIT_SCOPE = r"(?:per[\s_/-]*image|each[\s_-]+image|images?)(?:[\s_-]+(?:file|payload|data|upload))?(?:[\s_-]+size)?"
_IMAGE_LIMIT_VALUE = rf"(?P<number>{_IMAGE_LIMIT_NUMBER})\s*(?P<unit>{_IMAGE_LIMIT_UNIT}|字节)(?![a-zA-Z])"
# Bind the cap directly to its subject. Do not bridge fields or read a later
# actual byte count from a dimension, total payload or other unrelated error.
_IMAGE_LIMIT_LINK = r"(?:\s+(?:is|of|to|the|allowed|max(?:imum)?|permitted|size|limit|for|file)){0,5}\s*[:=]?\s*"
_IMAGE_LIMIT_PATTERNS = tuple(re.compile(pattern, re.I) for pattern in (
    rf"\b{_IMAGE_LIMIT_SCOPE}\b(?:\s+is)?\s+{_IMAGE_LIMIT_CUE}\b{_IMAGE_LIMIT_LINK}{_IMAGE_LIMIT_VALUE}",
    rf"\b{_IMAGE_LIMIT_CUE}\b{_IMAGE_LIMIT_LINK}{_IMAGE_LIMIT_SCOPE}\b{_IMAGE_LIMIT_LINK}{_IMAGE_LIMIT_VALUE}",
    rf"\b{_IMAGE_LIMIT_CUE}\b{_IMAGE_LIMIT_LINK}{_IMAGE_LIMIT_VALUE}\s+(?:for\s+)?(?:per[\s_/-]*image|each[\s_-]+image)\b",
    rf"\b{_IMAGE_LIMIT_SCOPE}\b\s+must\s+be\s*(?:<=|≤|<)\s*{_IMAGE_LIMIT_VALUE}",
    rf"(?:每张|单张|每个|单个)?(?:图片|图像)(?:文件)?(?:大小|尺寸大小)?(?:最大(?:允许)?(?:限制|大小)?|上限|不能超过|不得超过|不超过|不能大于|不得大于|超过|大于|限制为|必须小于)(?:为|是|不超过)?[：:\s]*{_IMAGE_LIMIT_VALUE}",
))
_IMAGE_LIMIT_FACTORS = {
    "字节": 1, "byte": 1, "bytes": 1, "b": 1,
    "kb": 1000, "kib": 1024,
    "mb": 1000**2, "mib": 1024**2,
    "gb": 1000**3, "gib": 1024**3,
    "tb": 1000**4, "tib": 1024**4,
}


def _auth_unavailable(error):
    if isinstance(error, dict):
        if 'auth_unavailable' in (error.get('code'), error.get('type')):
            return True
        error = error.get('message')
    return isinstance(error, str) and bool(re.search(r'\bauth_unavailable\b|\bno auth available\b', error, re.I))


_COMPETING_REJECTION = re.compile(
    r'too[ _-]many[ _-]requests|content[ _-](?:filter|policy|moderation)|safety[ _-](?:policy|filter|violation)|'
    r'(?:auth[ _-])?token[ _-](?:expired|invalid|revoked)|(?:expired|invalid|revoked)[ _-](?:access[ _-])?token|'
    r'unsupported[ _-](?:images?(?![ _-]size(?![a-z_]))|media[ _-]type)|(?:unsupported|invalid)[ _-](?:(?:mime|file)[ _-](?:type|format)|base64|image[ _-]data)|images?[ _-](?:(?:parse|decod(?:e|ing))[ _-](?:error|failed)|cannot[ _-]be[ _-]decoded)|corrupt(?:ed)?[ _-]image(?![a-z])|images?[ _-](?:(?:is|are)[ _-])?(?:corrupt(?:ed)?|damaged|malformed)(?![a-z])|(?:图片|图像)(?:文件)?(?:已|已经)?(?:损坏|破损|无效)|token[ _-]limit[ _-]exceeded|images?[ _-]too[ _-]small|(?:图片|图像)(?:尺寸|大小)?过小|invalid[ _-]image[ _-]format|image[ _-]moderation|'
    r'images?[ _-](?:not[ _-]supported|unsupported)|does[ _-]not[ _-]support[ _-]images?|'
    r'不支持(?:上传)?(?:图片|图像)|内容(?:安全|审核|违规)|访问令牌(?:过期|失效)|请求过于频繁|'
    r'auth_unavailable|no auth available|invalid[ _-]api[ _-]key|authentication|unauthorized|forbidden|'
    r'permission[ _-]denied|quota|billing|insufficient[ _-]balance|rate[ _-]limit|usage[ _-]limit|'
    r'(?:session[ _-]turn|context[ _-]length|input[ _-]item)[ _-]limit|context_length_exceeded|'
    r'model_cooldown|max_output_tokens|source_model_unavailable|额度不足|配额|鉴权失败|次数(?:已)?超限|'
    r'model[ _-]not[ _-]found|\bmodel\s+[^\n]{1,128}\s+does not exist\b|unsupported_input_modality|'
    r'(?:仅支持|只收|只支持)(?:纯)?文本|only (?:accepts?|supports?) (?:plain )?text|text[- ]only (?:model|input|endpoint)|'
    r'upstream_stream_duration_exceeded|upstream response exceeded the maximum stream duration|'
    r'upstream (?:http/2|http2) stream failed|upstream_(?:idle_timeout|aborted)|stream disconnected', re.I)
_IMAGE_AMBIGUOUS = re.compile(
    r'payment[ _-]+required|payment[ _-]+failed|insufficient[ _-]+funds|(?:需要|要求|请先)(?:付款|付费|支付|充值)|(?:余额|费用)不足|'
    r'(?:全部|所有|多个|多张|本批|本次)(?:的)?(?:附件|文件|图片|图像|上传内容)|(?:加起来|相加|合起来|累加|汇总|合算|总和|总量)|'
    r'(?:现已|已经|已|现|本次)(?:放开|解除|不再执行|停用|撤销)(?:限制)?|仅(?:为|供)(?:举例|示意|演示)|(?:例子|举例|示例|范例|示意值)|'
    r'(?:\b(?:per|for|each|every|within|over)[\s_-]+|/\s*)(?:(?:the|this|that|all|a|an|both|each|entire|whole|single|api|file|last|next|rolling)[\s_-]+){0,4}(?:[0-9][0-9,.]{0,16}[\s_-]*(?:api[\s_-]+)?|(?:two|three|four|five|six|seven|eight|nine|ten)[\s_-]+)?'
    r'(?:users?|organi[sz]ations?|orgs?|projects?|keys?|tenants?|workspaces?|teams?|devices?|ips?|groups?|messages?|requests?|batches|batch|accounts?|sessions?|conversations?|clients?|calls?|uploads?|payloads?|seconds?|minutes?|hours?|days?|weeks?|months?|years?|ms|s|secs?|mins?|hrs?|h)(?![a-z])|(?:\b(?:per|for|each|every|within|over)[\s_-]+|/\s*)(?:(?:the|this|that|a|an|each|entire|whole|single|api|file|last|next|rolling)[\s_-]+){0,4}(?:[0-9][0-9,.]{0,16}|two|three|four|five|six|seven|eight|nine|ten|multiple|several|all|both)[\s_-]*(?:images|files|pictures|attachments)(?![a-z])|'
    r'\b(?:ignored|exempt(?:ed|ion)?|informational(?:[ _-]only)?|non[ _-]?binding|(?:enforcement|(?:this[ _-]+)?limit)[ _-]+(?:is[ _-]+)?off)\b|'
    r'(?:/\s*|每(?:隔)?\s*)(?![1一]\s*张)[0-9一二三四五六七八九十百千万两,.]{1,16}\s*(?:毫秒|秒|分(?:钟)?|小时|天|日|周|月|年|张|个请求|条消息|次|个用户)|'
    r'(?:没有|无|不设|不受)(?:单张)?(?:图片|图像)?(?:文件)?(?:大小|容量|字节数)?(?:上限|限制)|不设限|豁免|仅作说明|仅供告知|(?:限制|上限)(?:已被|被|已)?忽略|'
    r'(?:\b(?:per|for|each|every)[\s_-]+|/\s*)(?:(?:the|all|each|entire|whole|single|api|file)[\s_-]+){0,3}'
    r'(?:users?|organi[sz]ations?|orgs?|projects?|keys?|tenants?|workspaces?|teams?|devices?|ips?|groups?|'
    r'messages?|requests?|batches|batch|accounts?|sessions?|conversations?|clients?|calls?|uploads?|seconds?|minutes?|hours?|days?|weeks?|months?|years?)(?![a-z])|'
    r'\b(?:old|previous(?:ly)?|former(?:ly)?|revoked|abolished|obsolete|expired|historical|deprecated|suggest(?:ed|ion)?|across|including\s+(?:all|both|the\s+entire)|per\s+(?:[0-9,]+\s+)?tokens?)\b|\b(?:inactive|example|illustrative|together|(?:all|both)\s+(?:the\s+)?(?:images|files|attachments|pictures))\b|(?:/\s*|\bper\s+)(?:ms|s|secs?|mins?|hrs?|min|h)(?![a-z])|(?:/\s*|每)(?:毫秒|秒|分钟?|小时|天|日|周|月)|(?:已)?过期|没有(?:大小|容量)?上限|[示范]例|举例|废弃|已废|旧版|原先|从前|未生效|无上限|仅供参考|按量计费|合并计算|总共|所有图像|全部图像|\b(?:soft[ _-]+(?:limit|cap)|(?:can|may)\s+be\s+exceeded|(?:permitted|allowed)\s+to\s+exceed|lifted|waived|across\s+(?:the\s+|a\s+)?(?:batch|request|message|images|files|all))\b|不生效|不限(?:制|大小)|整批|软限制|允许超出|'
    r'已(?:被)?(?:移除|去除|撤销|废止|失效|取消|关闭|放宽|废除)|不再(?:生效|限制|适用)|历史值|'
    r'每(?:个|位|一)?(?:用户|组织|项目|账号|账户|密钥|团队|租户|工作区|客户端|设备|请求)|'
    r'\b(?:no|without|not|unlimited|unrestricted|unenforced|ineffective|combined|aggregate|total|overall|'
    r'resolution|pixels?|dimensions?|megapixels?|request\s+(?:body|size|payload)|per\s+(?:api\s+)?request|'
    r'across\s+all|all\s+(?:images|attachments)|recommend(?:ed|ation)?|suggest(?:ed|ion)?|optional|'
    r'(?:is|are|but|still)\s+(?:allowed|supported|accepted|permitted)|format\s+only|advisory|disabled|waived|withdrawn|removed|deactivated|'
    r'(?:per|for|each|every)\s+(?:(?:the|all|each|entire|whole|single|api)\s+){0,3}'
    r'(?:messages?|requests?|batches|batch|accounts?|seconds?|minutes?|hours?|days?|sessions?|conversations?|calls?|uploads?))\b|'
    r'(?:总大小|总计|所有图片|全部图片|所有图像|全部图像|合计|合并计算|累计|总共|每次请求|不限制|没有限制|无限制|不限(?:制|大小|字节)?|未(?:强制|执行|生效)|'
    r'不是单张|并非单张|并非限制|不设上限|仅供参考|建议|推荐|分辨率|像素|取消|停用|已解除|未启用|(?:支持|允许)(?:上传)?(?:单张)?(?:图片|图像)(?:大小)?(?:超过|大于)|(?:可以|仍可|允许)上传|'
    r'每(?:条消息|条信息|批|账户|用户|次调用|个会话|秒|分钟|小时|天|日|周|月))', re.I)


def _ambiguous_image_scope(text):
    return _IMAGE_AMBIGUOUS.search(re.sub(r'\b(?:must\s+not\s+exceed|no\s+more\s+than)\b', '', text, flags=re.I))


def _replay_json(raw):
    """Parse only for retry decisions. A duplicate can hide earlier output or a binding."""
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError('ambiguous JSON members')
        return result

    def reject_constant(_):
        raise ValueError('invalid JSON constant')

    return json.loads(raw, object_pairs_hook=unique, parse_constant=reject_constant)


def _provider_rejection(item):
    # Only fields carried by ordinary upstream error envelopes are evidence
    # here. Sub2API Ops fields (is_business_limited, upstream_error_code, ...)
    # are not part of this runtime's CLIProxyAPI-facing response contract.
    for key in ('code', 'type', 'status', 'http_status', 'status_code', 'reason'):
        code = item.get(key)
        if not isinstance(code, (int, str)):
            continue
        code = str(code).lower().strip()
        if (code in ('401', '402', '403', '429')
                or re.fullmatch(r'payment[ _-](?:required|failed)|insufficient[ _-]funds|subscription_error|permission_error', code)
                or _COMPETING_REJECTION.search(code)):
            return True
    return False


def _replay_conflict(value, *, image=False):
    """Check the entire error envelope before extracting just one message."""
    if not isinstance(value, dict):
        return True
    # Follow diagnostic containers only. Do not inspect prompts, history or echoed requests.
    pending = [value]
    diagnostics = set()
    for index, item in enumerate(pending):
        if index >= 64:
            return True
        if isinstance(item, list):
            if len(item) > 64:
                return True
            pending.extend(item)
            continue
        if isinstance(item, str):
            if _COMPETING_REJECTION.search(item) or (image and _ambiguous_image_scope(item)):
                return True
            if image:
                diagnostics.add(item)
            continue
        if not isinstance(item, dict):
            continue
        pending.extend(item[key] for key in ('response', 'error', 'errors', 'cause', 'detail', 'details', 'inner_error', 'incomplete_details')
                       if isinstance(item.get(key), (list, dict, str)))
        if _provider_rejection(item):
            return True
        if any(str(item.get(key)) in ('401', '402', '403', '429') for key in ('status', 'status_code', 'http_status', 'code')):
            return True
        event_type = item.get('type')
        if (isinstance(event_type, str) and event_type.startswith('response.')
                and event_type not in _SSE_LIFECYCLE_EVENTS and event_type != 'response.failed'):
            return True
        usage = item.get('usage')
        text_config = item.get('text')
        format_only = (isinstance(text_config, dict) and not text_config.keys() - {'format', 'verbosity'}
                       and isinstance(text_config.get('format'), dict)
                       and text_config['format'].get('type') in ('text', 'json_schema', 'json_object')
                       and text_config.get('verbosity') in (None, 'low', 'medium', 'high'))
        if ((text_config and not format_only) or any(item.get(key) for key in (
                'output', 'output_text', 'choices', 'delta', 'tool_calls', 'item', 'refusal', 'content', 'part', 'result', 'tool_call', 'function_call'))
                or item.get('status') in ('completed', 'incomplete', 'cancelled', 'canceled', 'done', 401, 402, 403, 429)
                or item.get('type') in ('response.completed', 'response.incomplete', 'response.done',
                                        'response.cancelled', 'response.canceled')
                or (isinstance(usage, dict) and any(usage.get(key) not in (None, 0, '0')
                                                    for key in ('output_tokens', 'completion_tokens')))):
            return True
        for field in ('code', 'type', 'message', 'detail', 'reason', 'error'):
            text = item.get(field)
            if isinstance(text, str) and (_COMPETING_REJECTION.search(text) or (image and _ambiguous_image_scope(text))):
                return True
            if image and isinstance(text, str):
                diagnostics.add(text)
    # Secondary diagnostics can veto a retry, never authorize one on their own.
    figures = set()
    for text in diagnostics:
        if re.search(r'[\ud800-\udfff]', text):
            return True
        figures.update(_image_size_evidence(text)[1])
        if len(figures) > 1:
            return True
    return False


def _error_message_text(value, *, strict=False, image=True):
    """Only error envelopes can trigger a retry of an HTTP 200 response."""
    if _replay_conflict(value, image=image):
        return ''
    nested = value.get('response')
    if isinstance(nested, dict) and (nested.get('error') or value.get('type') in ('response.failed', 'error')):
        value = nested
    error = value.get('error')
    if error is None and (not strict or value.get('type') in ('error', 'response.failed') or value.get('status') == 'failed'):
        error = value
    if isinstance(error, str):
        return error
    if isinstance(error, dict):
        for key in ('message', 'detail', 'error'):
            if isinstance(error.get(key), str):
                return error[key]
    return ''


def _scaled_image_bytes(number, unit):
    # Decimal's default precision may round a tiny fractional byte to equality.
    from decimal import localcontext
    with localcontext() as ctx:
        ctx.prec = len(number.as_tuple().digits) + 16
        return number * _IMAGE_LIMIT_FACTORS[unit]


def _image_limit_from_error(body: bytes, *, for_retry=False) -> int | None:
    """Read only an explicitly rejected per-image byte cap, never an observed size."""
    if not isinstance(body, bytes) or len(body) > _ERROR_PREFIX_BYTES:
        return None
    try:
        text = body.decode('utf-8-sig').strip()
    except UnicodeDecodeError:
        return None
    if text.startswith('<'):
        return None
    if text.startswith(('{', '[')):
        try:
            text = _error_message_text(_replay_json(text))
        except (ValueError, RecursionError):
            return None
    if _auth_unavailable(text):
        return None
    # A qualification in a following sentence still applies to this rejection.
    if not text or _COMPETING_REJECTION.search(text) or _ambiguous_image_scope(text):
        return None
    text, figures = _image_size_evidence(text)
    return _confirmed_image_limit(text, figures, for_retry=for_retry)


def _image_size_evidence(text):
    # Distinguish a reported file size from a separately identified actual cap.
    explicit = re.fullmatch(
        rf"(?:此|该)?(?:图片|图像)(?:大小)?(?:超过|大于|为)\s*{_IMAGE_LIMIT_NUMBER}\s*(?:{_IMAGE_LIMIT_UNIT}|字节)"
        rf"\s*[,，。]\s*(?:实际|单张)(?:限制|上限)(?:为|是)\s*(?P<cap>{_IMAGE_LIMIT_VALUE})[。.]?", text, re.I)
    if not explicit:
        explicit = re.fullmatch(
            rf"(?:the )?image(?: (?:file|size))? (?:is (?:larger|greater) than|exceeds|is)\s*{_IMAGE_LIMIT_NUMBER}\s*{_IMAGE_LIMIT_UNIT}"
            rf"\s*[,;.]\s*(?:the )?actual (?:per[- ]image )?(?:limit|maximum)(?: is|:)\s*(?P<cap>{_IMAGE_LIMIT_VALUE})[.]?", text, re.I)
    if explicit:
        text = '单张图片限制为 ' + explicit.group('cap')
    # Extra sizes must be explicitly identified as observations. Refuse to
    # guess which number is the actual threshold in an ambiguous rejection.
    stripped = re.sub(
        rf"(?:\b(?:received|got|actual (?:file )?size(?: is)?)|当前图片(?:大小)?为|实际大小(?:为|是)?)\s*[:：]?\s*{_IMAGE_LIMIT_VALUE}",
        '', text, flags=re.I)
    figures = {_scaled_image_bytes(Decimal(match['number'].replace(',', '')), match['unit'].lower())
               for match in re.finditer(_IMAGE_LIMIT_VALUE, stripped, re.I)}
    return text, figures


def _confirmed_image_limit(text, figures, *, for_retry=False):
    if len(figures) != 1:
        return None
    limits = set()
    for sentence in re.split(r"(?<!\d)\.|\.(?!\d)|[!?;\n。；]", text):
        for pattern in _IMAGE_LIMIT_PATTERNS:
            for match in pattern.finditer(sentence):
                try:
                    group = match.groupdict()
                    number = Decimal(group['number'].replace(',', ''))
                    unit = group['unit'].lower()
                    size = _scaled_image_bytes(number, unit)
                    limit = int(size)
                    # Keep the advertised size for observation. The retry image
                    # must also fit strict inequalities at an exact byte boundary.
                    if for_retry and size == limit and re.search(
                            r"\bmust\s+be\s*(?:under\b|below\b|(?:less|smaller)\s+than\b|<(?![=]))|必须小于",
                            match.group(0), re.I):
                        limit -= 1
                except (InvalidOperation, KeyError, ValueError, OverflowError):
                    continue
                if 0 < limit <= 2**63 - 1:
                    limits.add(limit)
    return next(iter(limits)) if len(limits) == 1 else None


_ERROR_PREFIX_BYTES = 64 * 1024
_SSE_LIFECYCLE_EVENTS = frozenset({"response.created", "response.in_progress", "response.queued"})
_SSE_PREFIX_LIMIT = 64 * 1024
_SSE_PEEK_TIMEOUT = 0.5


def _sse_event_parts(event_bytes: bytes) -> tuple[str, bytes, str]:
    text = event_bytes.decode("utf-8", "replace")
    event_name = ""
    data_lines = []
    for line in text.splitlines():
        if line.startswith("event:"):
            event_name = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:"):].lstrip())
    return event_name, "\n".join(data_lines).encode("utf-8"), text

async def _peek_sse_image_limit(upstream):
    """Buffer a bounded pre-content SSE prefix to detect an explicit image cap."""
    prefix, reason = await _peek_image_error(upstream)
    return _image_limit_from_error(reason, for_retry=True), prefix




def _diagnostic_bytes(raw, encoding, *, partial=False):
    """Inspect a bounded copy. The original wire bytes always stay available."""
    if len(raw) > _ERROR_PREFIX_BYTES:
        return b''
    encoding = (encoding or 'identity').strip().lower()
    if encoding == 'identity':
        return raw
    if encoding not in ('gzip', 'deflate'):
        return b''
    try:
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS if encoding == 'gzip' else zlib.MAX_WBITS)
        body = decoder.decompress(raw, _ERROR_PREFIX_BYTES + 1)
        if len(body) <= _ERROR_PREFIX_BYTES and not decoder.unused_data and (partial or decoder.eof):
            return body
    except zlib.error:
        pass
    return b''


def _image_error_frame(data):
    """Return None for a partial/preamble-only stream and b'' for committed content."""
    # SSE event boundary is a blank line (CRLF or LF).
    frames = re.finditer(rb'\r?\n\r?\n', data)
    heartbeat = ('ping', 'keepalive', 'heartbeat')
    handled = 0
    for index in frames:
        end = index.start()
        frame = data[handled:end]
        handled = index.end()
        rows = frame.splitlines()
        data_bytes = (line[5:].lstrip() for line in rows if line.startswith(b'data:'))
        payload = b'\n'.join(data_bytes)
        if not payload and all(not line or line.startswith(b':') for line in rows):
            continue
        if any(line and not line.startswith((b':', b'data:', b'event:', b'id:', b'retry:')) for line in rows):
            return b''
        names = {line[6:].strip().decode('ascii', 'replace') for line in rows if line.startswith(b'event:')}
        try:
            event = {} if not payload and len(names) == 1 and next(iter(names)) in heartbeat else _replay_json(payload)
        except (ValueError, RecursionError):
            return b''
        if not isinstance(event, dict):
            return b''
        value_type = event.get('type')
        kind = value_type if 'type' in event else next(iter(names), '')
        if not isinstance(kind, str) or any(name != kind for name in names):
            return b''
        if kind in heartbeat:
            if event.keys() - {'type'}:
                return b''
            continue
        if kind in _SSE_LIFECYCLE_EVENTS:
            if _replay_conflict(event, image=True) or event.get('error') or event.get('content'):
                return b''
            state = event.get('response')
            if state is not None and (not isinstance(state, dict) or state.get('error') or state.get('content')):
                return b''
            continue
        is_error = kind in ('error', 'response.failed') or (not kind and event.get('error'))
        if is_error:
            # Reject ambiguous trailing output even when the status is HTTP 4xx.
            for tail in re.split(rb'\r?\n\r?\n', data[handled:]):
                if tail.strip() not in (b'', b'data: [DONE]') and any(
                        line and not line.startswith(b':') for line in tail.splitlines()):
                    return b''
            event.setdefault('type', kind)
            return _error_message_text(event, strict=True).encode()
        # First real output/status event; stop peeking and stream on.
        return b''
    return None


def _http_error_diagnostic(raw, headers):
    """Keep JSON envelopes intact for effort checks. Never scan raw SSE as prose."""
    data = _diagnostic_bytes(raw, headers.get('Content-Encoding'))
    kind = headers.get('Content-Type', '').partition(';')[0].strip().lower()
    body = data.removeprefix(b'\xef\xbb\xbf')
    # A streaming request can receive a standalone JSON rejection with the
    # stream media type. Require one complete error envelope before replay.
    if kind == 'text/event-stream' and body.lstrip().startswith(b'{'):
        try:
            envelope = _replay_json(body)
        except (ValueError, RecursionError):
            return b''
        return body if isinstance(envelope, dict) and isinstance(envelope.get('error'), dict) else b''
    if kind == 'text/event-stream' or re.search(rb'(?m)^\s*(?:event|data|id|retry):', body):
        return _image_error_frame(body) or b''
    if kind == 'application/json' or kind.endswith('+json'):
        if not body.lstrip().startswith(b'{'):
            return b''
    return data


async def _peek_image_error(response):
    """Do not consume a whole stream or stall an already arriving heartbeat."""
    import aiohttp
    kind = response.headers.get('Content-Type', '').split(';')[0].lower().strip()
    encoding = response.headers.get('Content-Encoding', '')
    http_error = getattr(response, 'status', 200) >= 400
    stream = not http_error and kind == 'text/event-stream'
    if not http_error and not stream and kind != 'application/json' and not kind.endswith('+json'):
        return b'', b''
    if not stream and (getattr(response, 'content_length', None) or 0) > _ERROR_PREFIX_BYTES:
        return b'', b''
    prefix = bytearray()
    prefix_limit = min(_ERROR_PREFIX_BYTES, _SSE_PREFIX_LIMIT) if stream else _ERROR_PREFIX_BYTES
    # Bound the entire peek, including the first byte. A partial diagnostic
    # is never a reason to replay. The caller forwards the exact wire prefix.
    deadline = time.monotonic() + (_SSE_PEEK_TIMEOUT if stream else 0.15)
    while len(prefix) < prefix_limit:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            chunk = await asyncio.wait_for(response.content.read(prefix_limit - len(prefix)), remaining)
        except asyncio.TimeoutError:
            break
        except (aiohttp.ClientError, OSError):
            if not prefix:
                raise
            return bytes(prefix), b''
        prefix.extend(chunk)
        if http_error:
            if not chunk or response.content.at_eof():
                buffered = bytes(prefix)
                return buffered, _http_error_diagnostic(buffered, response.headers)
            continue
        if stream and (not encoding or encoding.lower() == 'identity'):
            data = bytes(prefix)
        else:
            data = _diagnostic_bytes(bytes(prefix), encoding, partial=stream)
        if stream:
            message = _image_error_frame(data.removeprefix(b'\xef\xbb\xbf'))
            if message == b'':
                return bytes(prefix), b''
            # A later chunk can contain output. Require EOF within the existing
            # peek budget and a complete compressed stream before any replay.
            if not chunk or response.content.at_eof():
                complete = _diagnostic_bytes(bytes(prefix), encoding)
                return bytes(prefix), (_image_error_frame(complete.removeprefix(b'\xef\xbb\xbf')) or b'')
        elif not chunk or response.content.at_eof():
            try:
                return bytes(prefix), _error_message_text(_replay_json(data), strict=True).encode()
            except (ValueError, RecursionError):
                break
        if not chunk or response.content.at_eof():
            break
    return bytes(prefix), b''


def _image_retry_body(body, limit=None, *, reason=None):
    # Keep both callers: an integer cap returns (body, count), a diagnostic returns bytes or None.
    legacy_limit = type(limit) is int
    unchanged = (None, 0) if legacy_limit else None
    if reason is not None:
        if limit is not None or not isinstance(reason, (str, bytes, bytearray)):
            return unchanged
        limit = reason
    if isinstance(limit, (str, bytes, bytearray)):
        limit = _image_limit_from_error(limit.encode('utf-8') if isinstance(limit, str) else bytes(limit), for_retry=True)
    if type(limit) is not int or limit <= 0 or image_normalize is None:
        return unchanged
    try:
        value = _replay_json(body)
        if (not isinstance(value, dict) or value.get('previous_response_id') or value.get('conversation')
                or value.get('store') is True or value.get('background') is True):
            return unchanged
        # Work only on this decoded copy. Do not resubmit a partially converted batch.
        value, changed = image_normalize.normalize(value, limit, require_all=True)
        if changed:
            retry_body = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            print(f"[runtime] upstream image limit {limit} bytes; downscaled {changed} inline image(s); retry body prepared",
                  file=sys.stderr)
            return (retry_body, changed) if legacy_limit else retry_body
    except (ValueError, TypeError, UnicodeError, OSError, RecursionError):
        pass
    return unchanged


def _persistent_effort_fallback_body(body: bytes, error_body: bytes | None = None) -> bytes | None:
    """Translate Codex GPT-6.3 Persistent mode for an upstream that rejects it.

    Codex sends reasoning.effort="disabled" (and may include
    reasoning.experimental.persistent) for its UI Persistent mode.  Some
    OpenAI-compatible upstreams accept it; others return HTTP 400 such as
    ``level "disabled" not supported, valid levels: low, medium, high, xhigh, max``.
    Only after that exact rejection, retry *this request* with effort max and
    without experimental.persistent.  Compatible upstreams still receive the
    original body untouched.  Returns the replacement JSON bytes, or None when
    the body/error is not a GPT-6.3 Persistent fallback case.
    """
    if error_body is not None:
        try:
            payload = _replay_json(error_body)
        except (ValueError, RecursionError):
            return None
        error = payload.get("error") if isinstance(payload, dict) else None
        if not isinstance(error, dict):
            return None
        # Never replay a response with output, tools or a competing authentication failure.
        if not _error_message_text(payload, strict=True, image=False):
            return None
        message = str(error.get("message") or "").strip().lower()
        param = str(error.get("param") or "").strip().lower()
        level_message = re.search(r'\blevel\s+["\']disabled["\']\s+not supported\b', message)
        if param:
            if param != "reasoning.effort" or "disabled" not in message or "not supported" not in message:
                return None
        elif not level_message:
            return None
    try:
        value = _replay_json(body)
    except (ValueError, RecursionError):
        return None
    if (not isinstance(value, dict) or value.get('previous_response_id') or value.get('conversation')
            or value.get('store') is True or value.get('background') is True):
        return None
    model = str(value.get("model") or "").strip().lower()
    if not re.match(r"^gpt[-.]6[.]3(?:[-.]|$)", model):
        return None
    reasoning = value.get("reasoning")
    if not isinstance(reasoning, dict) or str(reasoning.get("effort") or "").strip().lower() != "disabled":
        return None
    reasoning["effort"] = "max"
    experimental = reasoning.get("experimental")
    if isinstance(experimental, dict):
        experimental.pop("persistent", None)
        if not experimental:
            reasoning.pop("experimental", None)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

AUTH_HEADERS = frozenset({"authorization", "x-api-key", "x-goog-api-key"})


def _bundle_cpa_ref(bundle):
    """Read only the configured repository's unambiguous, immutable source identity."""
    import build_sub2api_release as release

    refs = bundle.get("cpa_sources")
    if not isinstance(refs, dict):
        return None
    matches = [value for key, value in refs.items()
               if isinstance(key, str) and key.casefold() == release.CPA_REPO.casefold()]
    if len(matches) != 1 or not isinstance(matches[0], str):
        return None
    ref = matches[0]
    return ref if re.fullmatch(r"[0-9a-f]{40}|v[0-9]+[.][0-9]+[.][0-9]+", ref) else None


class OfficialRuntimeError(RuntimeError):
    pass


class RoutePinError(OfficialRuntimeError):
    pass


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def _header_snapshot(headers):
    names = {}
    for name, value in headers.items():
        key = name.lower()
        if (not re.fullmatch(r"[!#$%&'*+.^_\x60|~0-9a-z-]+", key) or key in names
                or not isinstance(value, str) or any(mark in value for mark in ("\x00", "\r", "\n"))):
            raise RoutePinError("source_route_headers_invalid")
        names[key] = value
    snapshot = b"".join(key.encode() + b"\0" + names[key].encode() + b"\0" for key in sorted(names))
    return {"headers_sha256": hashlib.sha256(snapshot).hexdigest(), "header_names": sorted(names)}


def _pin_header(key, bundle, route_id, auth_id, credential_sha, headers_sha, method, request_uri):
    def encoded(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=")

    payload = encoded(canonical({
        "v": 1, "generation": bundle["sha256"], "source_sha256": bundle["source_sha256"],
        "route_id": route_id, "auth_id": auth_id, "credential_sha256": credential_sha,
        "headers_sha256": headers_sha, "ts": int(time.time()), "nonce": os.urandom(16).hex(),
        "method": method, "request_uri": request_uri,
    }))
    signature = hmac.digest(key, b"cpa2sub2api-pin-v1." + payload, "sha256")
    return (payload + b"." + encoded(signature)).decode("ascii")


def _pin_routes(bundle, registry):
    import build_sub2api_release as release

    if (not isinstance(registry, dict) or registry.get("generation") != bundle["sha256"]
            or registry.get("source_sha256") != bundle["source_sha256"]
            or not isinstance(registry.get("entries"), list)):
        raise RoutePinError("source_route_registry_generation_mismatch")
    by_identity = {}
    for entry in registry["entries"]:
        if not isinstance(entry, dict) or not all(isinstance(entry.get(field), str) and entry[field] for field in (
                "section", "base_url", "credential_sha256", "headers_sha256", "auth_id")):
            raise RoutePinError("source_route_registry_invalid")
        if any(not re.fullmatch(r"[0-9a-f]{64}", entry[field]) for field in ("credential_sha256", "headers_sha256")):
            raise RoutePinError("source_route_registry_invalid")
        identity = release._identity(entry["section"], entry["base_url"], entry["credential_sha256"])
        by_identity.setdefault((tuple(identity), entry["headers_sha256"]), []).append(entry["auth_id"])
    routes = {}
    for route_id, route in bundle["routes"].items():
        if route["disabled"]:
            continue
        pin = route.get("pin")
        matches = by_identity.get((tuple(route["identity"]), pin["headers_sha256"]), ()) if pin else ()
        if len(matches) != 1:
            raise RoutePinError("source_route_binding_missing_or_ambiguous")
        routes[route_id] = matches[0]
    return routes


def client_keys(document):
    access = document.get("access")
    keys = access.get("api-keys") if isinstance(access, dict) and "api-keys" in access else document.get("api-keys")
    if not isinstance(keys, list) or any(not isinstance(key, str) or not key.strip() for key in keys):
        return []
    return list(keys)


def available(document):
    return os.environ.get("CPA2SUB2API_OFFICIAL_RUNTIME", "auto").lower() != "native"


def _signing_key(document):
    keys = client_keys(document)
    if keys:
        return keys[0].encode("utf-8")
    private = []
    pending = [document]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            for key, value in node.items():
                if key in {"api-key", "secret-key"} and isinstance(value, str) and value:
                    private.append(value)
                elif isinstance(value, (dict, list)):
                    pending.append(value)
        elif isinstance(node, list):
            pending.extend(node)
    return canonical(private or [document])


def settings(document):
    server = document.get("server") if isinstance(document.get("server"), dict) else {}
    port = server.get("port", document.get("port", 8317))
    if type(port) is not int or not 1 <= port <= 65535:
        raise OfficialRuntimeError("official_cpa_server_port_invalid")
    return {
        "base_url": os.environ.get("CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL", "http://official-cpa-runtime:8381"),
        "cpa_base_url": os.environ.get("CPA2SUB2API_OFFICIAL_CPA_BASE_URL", "http://127.0.0.1:%d" % port),
    }


def state_directory():
    return Path(os.environ.get("CPA2SUB2API_OFFICIAL_RUNTIME_STATE", str(ROOT / "state" / "official-cpa-runtime")))


def _origin(value):
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment or parsed.path.rstrip("/")):
        raise OfficialRuntimeError("official_runtime_origin_invalid")
    return value.rstrip("/")


def require_ready(bundle):
    origin = os.environ.get("CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN") or bundle["binding"]["base_url"]
    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open(_origin(origin) + "/health", timeout=35) as response:
            if response.status != 200:
                raise OfficialRuntimeError("official_cpa_runtime_health_unavailable")
            health = json.loads(response.read(65536))
    except HTTPError as exc:
        exc.close()
        raise OfficialRuntimeError("官方 CPA runtime 健康检查返回 HTTP %d，已停止同步。" % exc.code) from None
    except (OSError, ValueError, OfficialRuntimeError):
        raise OfficialRuntimeError("官方 CPA runtime 健康检查无法读取，已停止同步。") from None
    has_routes = bool(bundle.get("routes"))
    if (not isinstance(health, dict) or health.get("status") != "ready"
            or health.get("source_sha256") != bundle["source_sha256"]
            or (has_routes and (health.get("generation") != bundle.get("sha256")
                                or (health.get("consumer") or {}).get("pin_protocol") != 1))):
        raise OfficialRuntimeError("官方 CPA runtime 尚未 ready 或源配置不匹配，已停止同步。")


def build_plan(document, entries, seconds, contract, report, concurrency, keep_plain, empty, binding=None, *, source_yaml=None):
    scope_template = contract.get("request_scope_template")
    if not scope_template:
        if contract.get("current_heads"):
            raise OfficialRuntimeError("official_runtime_target_request_scope_unverified")
        scope_template = SCOPE_TEMPLATE
    import build_sub2api_release as release
    from model_fidelity import target_alias_rows

    binding = copy.deepcopy(binding or settings(document))
    if set(binding) != {"base_url", "cpa_base_url"}:
        raise OfficialRuntimeError("official_runtime_binding_invalid")
    binding = {key: _origin(value) for key, value in binding.items()}
    if source_yaml is None:
        import yaml
        source_yaml = yaml.safe_dump(document, sort_keys=False, allow_unicode=True)
    if (not isinstance(source_yaml, str)
            or release._read_direct_cpa_document("<private-source>", source_text=source_yaml) != document):
        raise OfficialRuntimeError("official_runtime_source_changed_during_generation")
    signer = _signing_key(document)
    source_sha = digest(document)
    projected = []
    for entry in entries:
        item = copy.deepcopy(entry)
        # Keep Codex identity headers for Cloudflare-protected upstreams.
        item["headers"] = {
            name: value for name, value in (item.get("headers") or {}).items()
            if str(name).strip().lower() in {"user-agent", "originator", "version", "accept"}
        }
        item["rules"] = []
        item["proxy_configured"] = False
        item.pop("v8_fields", None)
        item.pop("model_metadata_source", None)
        # Apply Sub2API's public-name policy to actual CPA registrations.
        # A projection-only bare name has no corresponding CPA route.
        declared = {id(model) for model in item["models"]}
        item["models"] = [{key: value for key, value in model.items() if key in {"name", "alias"}}
                          for model in target_alias_rows(item["models"], item["excluded"], keep_plain)
                          if id(model) in declared]
        projected.append(item)
    plan = release._plan_entries(projected, seconds, contract, report, concurrency, keep_plain, empty)
    routes = {}
    for item in plan:
        identity = list(item["identity"])
        route_id = digest(identity)[:40]
        token = hmac.new(signer, canonical([FORMAT, identity]), hashlib.sha256).hexdigest()
        account = item["account"]
        mapping = account["credentials"]["model_mapping"]
        original = copy.deepcopy(account["extra"]["cpa2sub2api_source"])
        sources = [entry for entry in entries if release._identity(entry["section"], entry["base_url"],
                   hashlib.sha256(entry["api_key"].encode()).hexdigest()) == item["identity"]]
        source_entries = [{key: copy.deepcopy(value) for key, value in entry.items()
                           if key not in {"api_key", "headers", "v8_fields"}} for entry in sources]
        routes[route_id] = {"identity": identity, "token": token, "models": list(mapping), "model_mapping": mapping.copy(),
                            "disabled": account["extra"]["cpa2sub2api_desired_status"] == "inactive"}
        route_cooldown_rules = []
        if not routes[route_id]["disabled"]:
            snapshots = [_header_snapshot(entry["headers"]) for entry in sources]
            if not snapshots or any(snapshot != snapshots[0] for snapshot in snapshots):
                raise RoutePinError("source_route_headers_ambiguous")
            routes[route_id]["pin"] = snapshots[0]
            # Preserve only the source config's model-not-found behavior.
            # Transport and compatibility errors are exported for diagnosis,
            # but must not silently change Sub2API account selection.
            route_cooldown_rules = [
                rule for rule in account["credentials"].get("temp_unschedulable_rules", ())
                if rule["error_code"] == 404 and rule["scope"] == "model"
            ]
        route_headers = dict(account["credentials"].get("header_overrides") or {})
        route_headers[SCOPE_HEADER] = scope_template
        account["credentials"].update({"base_url": binding["base_url"] + "/r/" + route_id,
                                       "api_key": token,
                                       "header_override_enabled": True,
                                       "header_overrides": route_headers,
                                       "temp_unschedulable_enabled": bool(route_cooldown_rules),
                                       "temp_unschedulable_rules": route_cooldown_rules,
                                       "custom_error_codes_enabled": False, "custom_error_codes": []})
        account["extra"]["cpa2sub2api_official_runtime"] = {
            "format": 1, "source_sha256": source_sha, "route_id": route_id,
            "source": original, "source_entries": source_entries,
        }
        if account["platform"] == contract.get("platforms", {}).get("PlatformOpenAI"):
            account["extra"].update(openai_passthrough=True, openai_passthrough_model_filter=True)
        if account["platform"] == contract.get("platforms", {}).get("PlatformAnthropic"):
            account["extra"]["anthropic_passthrough"] = True
    bundle = {"format": FORMAT, "version": 1, "source_document": copy.deepcopy(document),
              "source_sha256": source_sha, "binding": binding, "routes": routes,
              "source_yaml": source_yaml,
              "cpa_sources": copy.deepcopy(contract.get("refs", {})),
              "control_token": hmac.new(signer, canonical([FORMAT, source_sha, "full-cpa"]), hashlib.sha256).hexdigest()}
    if contract.get("current_heads") and contract.get("header_variable_open"):
        bundle["scope_variable_open"] = contract["header_variable_open"]
    bundle["sha256"] = digest(bundle)
    report.pop("unrepresented_model_flags", None)
    report.pop("response_alias_mappings_unverified", None)
    # The native projection was discarded. These counts do not describe the final plan.
    for key in ("unsupported_platform_headers", "filtered_header_entries", "replaced_case_variant_headers",
                "headers_beyond_entry_limit", "dropped_variable_headers"):
        report.pop(key, None)
    report["official_cpa_runtime"] = {"source_sha256": source_sha, "accounts": len(plan),
                                       "source_fields": sum(1 for _ in field_paths(document)),
                                       "full_cpa_path": binding["base_url"] + "/cpa"}
    return plan, bundle


def field_paths(value, prefix=""):
    if isinstance(value, dict):
        for key, child in value.items():
            yield from field_paths(child, prefix + ("." if prefix else "") + str(key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from field_paths(child, prefix + "[%d]" % index)
    else:
        yield prefix


def validate_bundle(bundle):
    required = {"format", "version", "source_document", "source_yaml", "source_sha256", "binding", "routes", "cpa_sources", "control_token", "sha256"}
    if (not isinstance(bundle, dict) or set(bundle) - {"scope_variable_open"} != required or bundle["format"] != FORMAT
            or type(bundle["version"]) is not int or bundle["version"] != 1
            or ("scope_variable_open" in bundle and
                (not isinstance(bundle["scope_variable_open"], str) or not bundle["scope_variable_open"]))
            or not isinstance(bundle["source_document"], dict) or not isinstance(bundle["routes"], dict)
            or digest(bundle["source_document"]) != bundle["source_sha256"]
            or digest({key: value for key, value in bundle.items() if key != "sha256"}) != bundle["sha256"]):
        raise OfficialRuntimeError("official_runtime_bundle_binding_invalid")
    import build_sub2api_release as release
    if (not isinstance(bundle["source_yaml"], str)
            or release._read_direct_cpa_document("<private-source>", source_text=bundle["source_yaml"]) != bundle["source_document"]):
        raise OfficialRuntimeError("official_runtime_source_yaml_invalid")
    signer = _signing_key(bundle["source_document"])
    if set(bundle["binding"]) != {"base_url", "cpa_base_url"}:
        raise OfficialRuntimeError("official_runtime_bundle_credentials_invalid")
    control = hmac.new(signer, canonical([FORMAT, bundle["source_sha256"], "full-cpa"]), hashlib.sha256).hexdigest()
    if not isinstance(bundle["control_token"], str) or not hmac.compare_digest(control, bundle["control_token"]):
        raise OfficialRuntimeError("official_runtime_control_token_invalid")
    for value in bundle["binding"].values():
        _origin(value)
    for route_id, route in bundle["routes"].items():
        if (not isinstance(route, dict) or set(route) - {"model_mapping", "pin"} != {"identity", "token", "models", "disabled"}
                or not isinstance(route["identity"], list) or len(route["identity"]) != 3
                or route_id != digest(route["identity"])[:40] or type(route["disabled"]) is not bool
                or not isinstance(route["models"], list) or any(not isinstance(model, str) for model in route["models"])):
            raise OfficialRuntimeError("official_runtime_route_invalid")
        if "model_mapping" in route and (not isinstance(route["model_mapping"], dict)
                or set(route["model_mapping"]) != set(route["models"])
                or any(not isinstance(target, str) or not target for target in route["model_mapping"].values())):
            raise OfficialRuntimeError("official_runtime_route_invalid")
        if "pin" in route:
            pin = route["pin"]
            if (not isinstance(pin, dict) or set(pin) != {"headers_sha256", "header_names"}
                    or not isinstance(pin["headers_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", pin["headers_sha256"])
                    or not isinstance(pin["header_names"], list)
                    or any(not isinstance(name, str) or name != name.lower() for name in pin["header_names"])):
                raise RoutePinError("source_route_binding_invalid")
        expected = hmac.new(signer, canonical([FORMAT, route["identity"]]), hashlib.sha256).hexdigest()
        if not isinstance(route["token"], str) or not hmac.compare_digest(expected, route["token"]):
            raise OfficialRuntimeError("official_runtime_route_token_invalid")
    return bundle


def export_bundle(bundle, state_dir=None):
    validate_bundle(bundle)
    root = Path(state_dir or state_directory())
    generation = root / "generations" / bundle["sha256"]
    source_path = generation / "source.yaml"
    source_bytes = bundle["source_yaml"].encode("utf-8")
    with _state_lock(root):
        try:
            current = load_bundle(root, staged=True)
            if current == bundle and source_path.read_bytes() == source_bytes:
                return {"state_dir": str(root), "source_sha256": bundle["source_sha256"], "generation": bundle["sha256"]}
        except (OfficialRuntimeError, OSError, ValueError):
            pass
        _private_dir(generation)
        _atomic_write(source_path, source_bytes)
        _atomic_write(generation / "bundle.json", canonical(bundle))
        if source_path.read_bytes() != source_bytes:
            raise OfficialRuntimeError("official_runtime_source_write_changed_data")
        _atomic_write(root / "STAGED", (bundle["sha256"] + "\n").encode("ascii"))
        if not (root / "CURRENT").exists():
            _atomic_write(root / "source.yaml", source_bytes)
            _atomic_write(root / "CURRENT", (bundle["sha256"] + "\n").encode("ascii"))
    return {"state_dir": str(root), "source_sha256": bundle["source_sha256"], "generation": bundle["sha256"]}


def load_bundle(state_dir, *, staged=False):
    root = Path(state_dir)
    generation = (root / ("STAGED" if staged else "CURRENT")).read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{64}", generation):
        raise OfficialRuntimeError("official_runtime_generation_invalid")
    bundle = validate_bundle(json.loads((root / "generations" / generation / "bundle.json").read_text(encoding="utf-8")))
    if generation != bundle["sha256"]:
        raise OfficialRuntimeError("official_runtime_generation_binding_invalid")
    return bundle


def activate_bundle(bundle, state_dir=None):
    validate_bundle(bundle)
    root = Path(state_dir or state_directory())
    with _state_lock(root):
        if load_bundle(root, staged=True) != bundle:
            raise OfficialRuntimeError("official_runtime_staged_generation_changed")
        source_path = root / "generations" / bundle["sha256"] / "source.yaml"
        source_bytes = source_path.read_bytes()
        if source_bytes != bundle["source_yaml"].encode("utf-8"):
            raise OfficialRuntimeError("official_runtime_staged_source_changed")
        _atomic_write(root / "source.yaml", source_bytes)
        _atomic_write(root / "CURRENT", (bundle["sha256"] + "\n").encode("ascii"))
    return {"generation": bundle["sha256"], "source_sha256": bundle["source_sha256"]}


def _token(headers):
    authorization = headers.get("Authorization", "")
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return headers.get("x-api-key") or headers.get("x-goog-api-key") or ""


_ROUTE_EVIDENCE_HEADERS = frozenset({
    "x-cpa-route-id", "x-cpa-account-id", "x-cpa-account-fingerprint", "x-sub2api-account-id",
    "x-account-id", "x-upstream-account", "x-cpa-route-fingerprint",
})


def _headers(headers, *, request=False, preserve_auth=False, preserve_scope=False):
    blocked = set(HOP_HEADERS)
    blocked.add(PIN_HEADER)
    blocked.add('x-cpa-image-retried')  # Owned by this runtime, never copied from either peer.
    blocked.update(part.strip().lower() for part in headers.get("Connection", "").split(",") if part.strip())
    if request:
        blocked.update(_ROUTE_EVIDENCE_HEADERS)
        if not preserve_auth:
            blocked.update(AUTH_HEADERS)
        blocked.update({"host", "content-length"})
        if not preserve_scope:
            blocked.add(SCOPE_HEADER)
    return [(key, value) for key, value in headers.items() if key.lower() not in blocked]


def _append_route_id(headers, route_id):
    """Attach the opaque route identity to every route-scoped response.

    Successful streams already use this identity.  Error responses must carry
    it as well because the local Codex filter learns limit evidence from the
    response that actually failed.  The value is a route digest, never a source
    account name, credential, or token.
    """
    filtered = [(key, value) for key, value in headers if str(key).lower() not in _ROUTE_EVIDENCE_HEADERS]
    if not isinstance(route_id, str) or not re.fullmatch(r"[0-9a-f]{40}", route_id):
        return filtered
    # The authenticated /r/<id>/ path is authoritative. Do not let an
    # upstream response spoof or stale this correlation value.
    filtered.append(("x-cpa-route-id", route_id))
    return filtered


class _FallbackCompletion:
    """Observe only a retried Responses result. Uncertain evidence disables learning, never delivery."""

    def __init__(self, headers):
        kind = headers.get('Content-Type', headers.get('content-type', '')).partition(';')[0].strip().lower()
        encoding = headers.get('Content-Encoding', headers.get('content-encoding', '')).strip().lower()
        self.stream = kind == 'text/event-stream'
        self.valid = (self.stream or kind == 'application/json' or kind.endswith('+json')) and encoding in ('', 'identity')
        self.completed = False
        self.pending = bytearray()

    def _inspect(self, payload, event=''):
        try:
            value = _replay_json(payload)
        except (ValueError, RecursionError):
            self.valid = False
            return
        if not isinstance(value, dict) or self.completed:
            self.valid = False
            return
        response = value.get('response', {})
        if not isinstance(response, dict) or any(obj.get('error') is not None or obj.get('incomplete_details') is not None
                                                 for obj in (value, response)):
            self.valid = False
            return
        declared = value.get('type', '')
        if not isinstance(declared, str) or (event and declared and event != declared):
            self.valid = False
            return
        kind = declared or event
        statuses = [obj['status'] for obj in (value, response) if 'status' in obj]
        if kind in ('response.failed', 'error', 'response.incomplete', 'response.canceled', 'response.cancelled') or any(
                status not in ('queued', 'in_progress', 'completed') for status in statuses):
            self.valid = False
        elif kind in ('response.completed', 'response.done') or (not self.stream and kind in ('', 'response')):
            self.completed = all(status == 'completed' for status in statuses) and bool(statuses or kind == 'response.completed')
            self.valid = self.completed
        elif not self.stream or not (kind.startswith('response.') or kind == 'ping'):
            self.valid = False

    def _frame(self, data):
        lines = data.splitlines()
        if all(not line or line.startswith(b':') for line in lines):
            return
        payload = b'\n'.join(line[5:].lstrip() for line in lines if line.startswith(b'data:'))
        names = [line[6:].strip().decode('ascii', 'replace') for line in lines if line.startswith(b'event:')]
        if len(names) > 1 or (payload == b'[DONE]' and (not self.completed or names)):
            self.valid = False
        elif payload != b'[DONE]':
            self._inspect(payload, names[0] if names else '')

    def feed(self, chunk):
        # Bound the incomplete frame, not total streamed bytes. Never buffer the
        # whole result or delay the next client write to make a cache decision.
        if not self.valid:
            return
        for offset in range(0, len(chunk), _ERROR_PREFIX_BYTES):
            start = max(0, len(self.pending) - 3)
            self.pending.extend(chunk[offset:offset + _ERROR_PREFIX_BYTES])
            if self.stream:
                consumed = 0
                for match in _FRAME_END.finditer(self.pending, start):
                    if match.start() - consumed > _ERROR_PREFIX_BYTES:
                        self.valid = False
                        break
                    self._frame(bytes(self.pending[consumed:match.start()]))
                    consumed = match.end()
                    if not self.valid:
                        break
                del self.pending[:consumed]
            if len(self.pending) > _ERROR_PREFIX_BYTES or not self.valid:
                self.valid = False
                self.pending.clear()
                break

    def finish(self):
        if not self.valid:
            return False
        if self.stream:
            if self.pending.strip():
                self._frame(bytes(self.pending))
        else:
            self._inspect(bytes(self.pending))
        return self.valid and self.completed


_FRAME_END = re.compile(rb'\r?\n\r?\n|\r\r')


async def _stream_response(request, upstream, *, route_id=None, prefix=b'', image_retried=False, on_success=None):
    import aiohttp
    from aiohttp import web

    if route_id is None:
        raw_path = getattr(getattr(request, "rel_url", None), "raw_path", "")
        match = re.fullmatch(r"/r/([0-9a-f]{40})/.*", str(raw_path))
        route_id = match[1] if match else None
    response_headers = _headers(upstream.headers)
    # The route id is already present in the authenticated /r/<id>/ URL.
    # Returning the same opaque digest lets the local context guard associate
    # limit evidence with one stable upstream route without exposing an API key,
    # credential token, or source account name.
    response_headers = _append_route_id(response_headers, route_id)
    if image_retried:
        response_headers.append(('x-cpa-image-retried', '1'))
    response = web.StreamResponse(status=upstream.status, headers=response_headers)
    await response.prepare(request)
    proof = _FallbackCompletion(upstream.headers) if on_success and upstream.status == 200 else None
    try:
        if prefix:
            await response.write(prefix)
            if proof:
                proof.feed(prefix)
        async for chunk in upstream.content.iter_any():
            await response.write(chunk)
            if proof:
                proof.feed(chunk)
        await response.write_eof()
    except (asyncio.TimeoutError, aiohttp.ClientError, OSError) as exc:
        # Headers may already be committed. End the incomplete stream without
        # trying to send a second HTTP status; callers can detect the missing
        # protocol completion event and apply their own bounded retry policy.
        response.force_close()
        # `force_close()` only disables keep-alive. It does not close an
        # already-prepared response transport, so the aiohttp server may still
        # append a normal EOF when this handler returns. Close that transport
        # explicitly to make the downstream observe the incomplete stream.
        downstream_transport = getattr(request, 'transport', None)
        if downstream_transport is not None:
            downstream_transport.close()
        print(f"[runtime] upstream response interrupted error={type(exc).__name__}; closing incomplete response",
              file=sys.stderr)
        return response
    if proof and proof.finish():
        on_success()
    return response


def _bounded_timeout_seconds(name, default):
    try:
        value = float(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(value) or value <= 0:
        return float(default)
    return min(value, 3600.0)


def _upstream_client_timeout():
    import aiohttp

    connect = _bounded_timeout_seconds("CPA2SUB2API_UPSTREAM_CONNECT_TIMEOUT", 30.0)
    read = _bounded_timeout_seconds("CPA2SUB2API_UPSTREAM_READ_TIMEOUT", 300.0)
    # Keep total unset so a healthy long generation can finish. Connection and
    # per-read idle limits still release a lease when an upstream stalls.
    return aiohttp.ClientTimeout(total=None, connect=connect, sock_connect=connect, sock_read=read)


def _path(path):
    decoded = unquote(path)
    if (any(part in {".", ".."} for part in decoded.split("/")) or "\\" in decoded
            or not (any(decoded == root or decoded.startswith(root + "/") for root in
                        ("/v1/models", "/v1/responses", "/v1/messages", "/v1/chat/completions", "/v1beta/models"))
                    or decoded.endswith("/models"))):
        raise OfficialRuntimeError("official_runtime_path_invalid")
    return path


def _registered_model(route, model):
    if not isinstance(model, str) or model.startswith(("__cpa", "cpa-disabled-placeholder")):
        raise ValueError("source_model_unavailable")
    mapping = route.get("model_mapping", {})
    if model in route["models"]:
        if mapping.get(model, model) != model and model in mapping.values():
            raise ValueError("source_model_ambiguous")
        return model
    # Some Sub2API protocols apply the target before forwarding. CPA itself
    # accepts the registered public name and handles the final upstream call.
    matches = [public for public, wire in mapping.items() if wire == model]
    if len(matches) == 1:
        return matches[0]
    raise ValueError("source_model_ambiguous" if matches else "source_model_unavailable")


class OfficialRuntime:
    def __init__(self, state_dir, source_config=None, consumer_binary=None, consumer_workdir=None):
        self.state_dir = Path(state_dir)
        self.source_config = Path(source_config) if source_config else None
        self.client = None
        self.errors = {}
        self.pending = {}
        self.pending_refs = {}
        self.pending_guard = asyncio.Lock()
        self.consumer_binary = Path(consumer_binary).resolve() if consumer_binary else None
        self.consumer_workdir = Path(consumer_workdir).resolve() if consumer_workdir else None
        self.consumer = None
        self.consumer_proof = None
        self.binary_commit = None
        self.binary_version = None
        self.expected_commit = None
        self.consumer_generation = None
        self.consumer_pin = None
        self.consumer_routes = {}
        self.consumer_home = None
        self.consumer_run = None
        self.last_consumer_error = None
        self.last_rebuild_error = None
        self._watch_task = None
        self.activate_lock = asyncio.Lock()
        try:
            drain_warning_after = float(os.environ.get("CPA2SUB2API_CONSUMER_DRAIN_TIMEOUT", "15"))
            self.consumer_drain_timeout = (drain_warning_after if math.isfinite(drain_warning_after)
                                           and drain_warning_after >= 0 else 15.0)
        except (TypeError, ValueError):
            self.consumer_drain_timeout = 15.0
        self.active = 0
        # Include admitted waiters in updater health, never in the consumer drain loop.
        self.waiting_requests = 0
        cutover_dir = os.environ.get("CPA2SUB2API_CUTOVER_STATE_DIR")
        self.cutover_path = Path(cutover_dir) / "release-admission.lock" if cutover_dir else None
        self.drain_path = Path(cutover_dir) / "release-drain.lock" if cutover_dir else None
        # Per bundle route/model accounts that rejected Codex Persistent as "disabled".
        # The next request for that exact route degrades before sending; a new bundle hash resets it.
        self._persistent_downgrades = set()

    async def _acquire_scope(self, scope_key):
        """Serialize the same request scope without retaining idle lock entries."""
        if scope_key is None:
            return None
        async with self.pending_guard:
            lock = self.pending.get(scope_key)
            if lock is None:
                lock = asyncio.Lock()
                self.pending[scope_key] = lock
                self.pending_refs[scope_key] = 0
            self.pending_refs[scope_key] += 1
        try:
            await lock.acquire()
        except BaseException:
            await self._release_scope_ref(scope_key, lock, acquired=False)
            raise
        return lock

    async def _release_scope_ref(self, scope_key, lock, *, acquired):
        if acquired:
            lock.release()
        async with self.pending_guard:
            if self.pending.get(scope_key) is not lock:
                return
            remaining = self.pending_refs.get(scope_key, 1) - 1
            if remaining <= 0:
                self.pending.pop(scope_key, None)
                self.pending_refs.pop(scope_key, None)
            else:
                self.pending_refs[scope_key] = remaining

    async def _release_scope(self, scope_key, lock):
        if scope_key is not None and lock is not None:
            await self._release_scope_ref(scope_key, lock, acquired=True)

    def _source_document(self, bundle):
        import build_sub2api_release as release

        source_path = self.source_config or self.state_dir / "generations" / bundle["sha256"] / "source.yaml"
        try:
            return release._read_direct_cpa_document(str(source_path))
        except release.LocalFileError:
            raise OfficialRuntimeError("official_cpa_source_invalid") from None

    def _source_matches(self, bundle):
        if digest(self._source_document(bundle)) != bundle["source_sha256"]:
            return False
        for key, setting in (("base_url", "CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL"),
                             ("cpa_base_url", "CPA2SUB2API_OFFICIAL_CPA_BASE_URL")):
            configured = os.environ.get(setting, "").strip()
            actual = bundle.get("binding", {}).get(key)
            if configured and (not actual or _origin(configured) != _origin(actual)):
                return False
        return True

    def _verify_staged_consumer(self, staged, *, commit=None):
        """Keep CURRENT intact if STAGED belongs to another image or source."""
        if self.consumer_binary is None:
            return
        expected = _bundle_cpa_ref(staged)
        if expected is None:
            raise OfficialRuntimeError("official_cpa_source_identity_unverified")
        if commit is not None:
            # A direct rebuild requests a precise pin. Even the same version tag
            # is insufficient evidence if another writer replaced STAGED.
            if expected != commit:
                raise OfficialRuntimeError("official_cpa_binary_commit_mismatch")
            return
        # Startup or the last consumer probe already identified this immutable
        # binary. Never launch a blocking subprocess in the request path.
        if expected.startswith("v"):
            if not self.binary_version or self.binary_version.lstrip("v") != expected.lstrip("v"):
                raise OfficialRuntimeError("official_cpa_binary_version_mismatch")
        elif (not re.fullmatch(r"[0-9a-f]{7,40}", self.binary_commit or "")
              or not expected.startswith(self.binary_commit)):
            raise OfficialRuntimeError("official_cpa_binary_commit_mismatch")

    def bound_bundle(self):
        bundle = load_bundle(self.state_dir)
        if self._source_matches(bundle):
            return bundle
        # A release only exports STAGED until something activates it.  Adopt the
        # staged batch when it matches the mounted source, so generating a batch
        # cannot leave /health stuck on the previous generation.
        try:
            staged = load_bundle(self.state_dir, staged=True)
        except (OfficialRuntimeError, OSError, ValueError):
            staged = None
        if staged is not None and self._source_matches(staged):
            self._verify_staged_consumer(staged)
            activate_bundle(staged, self.state_dir)
            return load_bundle(self.state_dir)
        raise OfficialRuntimeError("official_cpa_source_binding_mismatch")

    def rebuild_from_source(self):
        """Regenerate and activate the batch from --source-config in this image."""
        if not self.source_config:
            raise OfficialRuntimeError("official_cpa_source_unavailable")
        script = ROOT / "build_sub2api_release.py"
        output = self.state_dir / "generated-release.json"
        _private_dir(self.state_dir)
        env = dict(os.environ)
        env["CPA2SUB2API_OFFICIAL_RUNTIME_STATE"] = str(self.state_dir)
        env["CPA2SUB2API_OFFICIAL_RUNTIME"] = "official"
        missing = [name for name in ("SUB2API_REPO", "CPA_REPO", "CPAMP_REPO") if not env.get(name)]
        if missing:
            raise OfficialRuntimeError("official_cpa_rebuild_env_missing: " + ",".join(missing))
        commit = None
        if self.consumer_binary is not None:
            # A direct/emergency rebuild must never resolve newer upstream HEAD
            # than the immutable binary inside this image. Config-sync already
            # pins to this same commit; keeping the fallback aligned prevents a
            # config-only rebuild from stranding the runtime on a commit that
            # the installed image cannot satisfy.
            version = self._probe_consumer_binary()
            commit = version[2] if version is not None else ""
            if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
                raise OfficialRuntimeError("official_cpa_binary_commit_unverified")
            env["CPA_SOURCE_REF"] = commit
            env["CPA2SUB2API_ALLOW_SOURCE_PIN"] = "1"
        try:
            binding = load_bundle(self.state_dir)["binding"]
        except (OfficialRuntimeError, OSError, ValueError):
            binding = {}
        if env.get("CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL", "").strip():
            env["CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL"] = _origin(env["CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL"].strip())
        elif binding.get("base_url"):
            env["CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL"] = binding["base_url"]
        else:
            env.pop("CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL", None)
        if env.get("CPA2SUB2API_OFFICIAL_CPA_BASE_URL", "").strip():
            env["CPA2SUB2API_OFFICIAL_CPA_BASE_URL"] = _origin(env["CPA2SUB2API_OFFICIAL_CPA_BASE_URL"].strip())
        elif binding.get("cpa_base_url"):
            env["CPA2SUB2API_OFFICIAL_CPA_BASE_URL"] = binding["cpa_base_url"]
        else:
            env.pop("CPA2SUB2API_OFFICIAL_CPA_BASE_URL", None)
        result = subprocess.run(
            [sys.executable, str(script), "--direct", "--config", str(self.source_config),
             "--output", str(output)],
            cwd=str(ROOT), capture_output=True, text=True, timeout=900, env=env,
        )
        if result.returncode:
            detail = (result.stderr or result.stdout or "").strip().splitlines()
            raise OfficialRuntimeError(
                "official_cpa_source_rebuild_failed: "
                + (detail[-1][:300] if detail else "exit %d" % result.returncode))
        staged = load_bundle(self.state_dir, staged=True)
        if not self._source_matches(staged):
            raise OfficialRuntimeError("official_cpa_source_binding_mismatch")
        self._verify_staged_consumer(staged, commit=commit)
        activate_bundle(staged, self.state_dir)
        return load_bundle(self.state_dir)

    def _source_stamp(self):
        if not self.source_config:
            return None
        stat = self.source_config.stat()
        return stat.st_mtime_ns, stat.st_size

    @staticmethod
    def _source_watch_enabled():
        """Whether this process should rebuild the batch when config.yaml changes.

        The config-sync sidecar is the sole writer/activator when it is present;
        leaving this watcher enabled makes both containers build and activate
        different generations from the same shared state directory. Keep the
        default enabled for standalone runtime deployments.
        """
        return os.environ.get(
            "CPA2SUB2API_OFFICIAL_RUNTIME_SOURCE_WATCH", "1"
        ).strip().lower() not in {"0", "false", "no", "off"}

    async def _watch_source(self, last):
        last_attempt = 0.0
        while True:
            await asyncio.sleep(2)
            try:
                stamp = self._source_stamp()
            except OSError:
                continue
            changed = stamp != last
            retry = bool(self.last_rebuild_error) and time.monotonic() - last_attempt >= 60
            if not (changed or retry):
                continue
            try:
                if changed:
                    await asyncio.sleep(1)
                # The worker owns its lease until the write has actually ended,
                # even when its awaiting coroutine is cancelled during shutdown.
                await asyncio.to_thread(self._rebuild_with_admission)
                last = stamp
                self.last_rebuild_error = None
            except BlockingIOError:
                continue
            except Exception as exc:  # keep the previous batch, retry in 60s
                last = stamp
                last_attempt = time.monotonic()
                self.last_rebuild_error = str(exc)

    def _take_cutover_lease(self):
        if self.cutover_path is None:
            return None
        import fcntl

        drain = None
        lease = None
        # The updater takes exclusive release-drain.lock before waiting for all
        # in-flight shared leases to finish. Missing/unreadable intent files do
        # not take the service down; the updater verifies protocol 2 identities
        # before announcing drain, so a mismatched deployment fails closed.
        if self.drain_path is not None:
            try:
                drain = os.open(self.drain_path, os.O_RDONLY | os.O_NOFOLLOW)
            except OSError:
                drain = None
            if drain is not None:
                try:
                    fcntl.flock(drain, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    os.close(drain)
                    raise
                except OSError:
                    pass
        try:
            # Keep the drain probe until admission is held. Releasing it first
            # lets the updater announce drain between these two lock attempts.
            lease = os.open(self.cutover_path, os.O_RDONLY | os.O_NOFOLLOW)
            fcntl.flock(lease, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return lease
        except BaseException:
            if lease is not None:
                os.close(lease)
            raise
        finally:
            if drain is not None:
                os.close(drain)

    def _rebuild_with_admission(self):
        lease = self._take_cutover_lease()
        try:
            return self.rebuild_from_source()
        finally:
            if lease is not None:
                os.close(lease)

    async def start(self, _app):
        import aiohttp

        self.client = aiohttp.ClientSession(trust_env=False, auto_decompress=False,
            cookie_jar=aiohttp.DummyCookieJar(), timeout=_upstream_client_timeout(),
            skip_auto_headers={"User-Agent", "Content-Type"})
        if self.source_config:
            watch_enabled = self._source_watch_enabled()
            if watch_enabled:
                start_lease = None
                try:
                    start_lease = self._take_cutover_lease()
                    if self.consumer_binary is not None:
                        await asyncio.to_thread(self._probe_consumer_binary)
                    self.bound_bundle()
                except BlockingIOError:
                    self.last_rebuild_error = "official_cpa_runtime_update_in_progress"
                except (OfficialRuntimeError, OSError, ValueError):
                    try:
                        await asyncio.to_thread(self._rebuild_with_admission)
                        self.last_rebuild_error = None
                    except Exception as exc:
                        self.last_rebuild_error = str(exc)
                finally:
                    if start_lease is not None:
                        os.close(start_lease)
            elif self.consumer_binary is not None:
                # config-sync is the sole generation writer in this mode.  Use a
                # read-only binary probe so its /health 503 still advertises the
                # immutable commit that the release contract must pin.
                try:
                    await asyncio.to_thread(self._probe_consumer_binary)
                except Exception as exc:
                    self.last_consumer_error = type(exc).__name__
            if watch_enabled:
                self._watch_task = asyncio.create_task(self._watch_source(self._source_stamp()))

    async def close(self, _app):
        if self._watch_task is not None:
            self._watch_task.cancel()
            try:
                await self._watch_task
            except asyncio.CancelledError:
                pass
            self._watch_task = None
        if self.client is not None:
            await self.client.close()
        await self._stop_consumer()

    async def _stop_consumer(self):
        if self.consumer is not None:
            if self.consumer.returncode is None:
                self.consumer.terminate()
                try:
                    await asyncio.wait_for(self.consumer.wait(), timeout=10)
                except asyncio.TimeoutError:
                    self.consumer.kill()
                    await self.consumer.wait()
            self.consumer = None
        self.consumer_generation = None
        self.consumer_pin = None
        self.consumer_routes.clear()
        self.consumer_proof = None
        if self.consumer_run is not None:
            self.consumer_run.unlink(missing_ok=True)
            self.consumer_run = None

    def _probe_consumer_binary(self):
        """Read the immutable consumer version/commit without starting it."""
        if self.consumer_binary is None:
            return None
        response = subprocess.run([str(self.consumer_binary), "-h"],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10)
        output = response.stdout.decode("utf-8", errors="replace")
        version = re.search(r"CLIProxyAPI Version:\s*([^,\s]+).*?Commit:\s*([^,\s]+)", output)
        if version is None:
            raise OfficialRuntimeError("official_cpa_binary_version_unverified")
        self.binary_version = version[1]
        self.binary_commit = version[2]
        return version

    async def _wait_for_active_requests(self):
        warning_deadline = time.monotonic() + self.consumer_drain_timeout
        warned = False
        while self.active:
            if not warned and time.monotonic() >= warning_deadline:
                print("[runtime] active request drain exceeded warning threshold; "
                      "keeping the current consumer until all streams finish", file=sys.stderr)
                warned = True
            await asyncio.sleep(0.05)

    async def _ensure_consumer(self, bundle):
        if self.consumer_binary is None:
            if any(not route["disabled"] for route in bundle["routes"].values()):
                raise RoutePinError("source_route_adapter_unavailable")
            return
        async with self.activate_lock:
            if (self.consumer_generation == bundle["sha256"] and self.consumer is not None
                    and self.consumer.returncode is None):
                return
            # Check the immutable binary before waiting for active streams.
            # A commit mismatch is a configuration/pinning decision, not a
            # reason to wait forever for clients; config-sync must be able to
            # see it and pin the contract while old streams are still alive.
            version = await asyncio.to_thread(self._probe_consumer_binary)
            expected = _bundle_cpa_ref(bundle)
            self.expected_commit = expected
            if expected is None:
                raise OfficialRuntimeError("official_cpa_source_identity_unverified")
            if re.fullmatch(r"[0-9a-f]{40}", expected) and (not re.fullmatch(r"[0-9a-f]{7,40}", version[2]) or not expected.startswith(version[2])):
                raise OfficialRuntimeError("official_cpa_binary_commit_mismatch")
            if re.fullmatch(r"v\d+\.\d+\.\d+", expected) and version[1].lstrip("v") != expected.lstrip("v"):
                raise OfficialRuntimeError("official_cpa_binary_version_mismatch")
            await self._wait_for_active_requests()
            # Disconnects may cancel queued requests and active generation, but
            # a shared consumer switch must finish under this same lock. Track
            # and join the critical section even if its initiating client left.
            activation = asyncio.create_task(self._activate_drained_consumer(bundle, version))
            try:
                await asyncio.shield(activation)
            except asyncio.CancelledError:
                await asyncio.gather(activation, return_exceptions=True)
                raise

    async def _activate_drained_consumer(self, bundle, version):
        await self._stop_consumer()
        generation = self.state_dir / "generations" / bundle["sha256"]
        workdir = self.consumer_workdir or self.consumer_binary.parent
        descriptor, config_name = tempfile.mkstemp(prefix=".cpa2sub2api-" + bundle["sha256"][:16] + "-", suffix=".yaml", dir=workdir)
        os.close(descriptor)
        self.consumer_run = Path(config_name)
        import yaml
        source_path = self.consumer_run
        # The source config often points auth-dir at /root/.cli-proxy-api,
        # which the image's app user cannot read.  The execution copy uses
        # a private writable auth directory; the source document and bundle
        # binding remain authoritative for all other fields.
        execution_document = copy.deepcopy(bundle["source_document"])
        # Always point the execution copy at a writable auth directory.
        # The source config is commonly /root/.cli-proxy-api, which uid 1000
        # cannot read; an absent auth-dir also defaults to an inaccessible path.
        execution_auth = self.state_dir / "consumer-auth"
        _private_dir(execution_auth)
        origin = urlsplit(bundle["binding"]["cpa_base_url"])
        if origin.hostname not in {"127.0.0.1", "::1"} or origin.scheme != "http" or origin.port is None:
            raise RoutePinError("source_route_adapter_must_use_loopback")
        server = oauth = execution_document
        if execution_document.get("config-version") == 8 or isinstance(execution_document.get("api-keys"), dict):
            server, oauth = (execution_document.setdefault(section, {}) for section in ("server", "oauth"))
            if not isinstance(server, dict) or not isinstance(oauth, dict):
                raise OfficialRuntimeError("official_cpa_execution_layout_invalid")
        oauth["auth-dir"] = str(execution_auth)
        server.update(host=origin.hostname, port=origin.port)
        if isinstance(server.get("tls"), dict):
            server["tls"]["enable"] = False
        proxy_url = os.environ.get("CPA2SUB2API_OFFICIAL_PROXY_URL", "").strip()
        if proxy_url:
            requests_config = execution_document.get("requests")
            if not isinstance(requests_config, dict):
                requests_config = {}
                execution_document["requests"] = requests_config
            requests_config["proxy-url"] = proxy_url
        source_bytes = yaml.safe_dump(execution_document, sort_keys=False, allow_unicode=True).encode("utf-8")
        _atomic_write(source_path, source_bytes)
        if yaml.safe_load(source_path.read_bytes()) != execution_document:
            raise OfficialRuntimeError("official_cpa_execution_copy_mismatch")
        self.consumer_home = self.state_dir / "consumer-home"
        _private_dir(self.consumer_home)
        env = dict(os.environ)
        pin_key = os.urandom(32)
        env.update(CPA2SUB2API_PINNING_KEY=pin_key.hex(), CPA2SUB2API_PINNING_GENERATION=bundle["sha256"],
                   CPA2SUB2API_PINNING_SOURCE_SHA256=bundle["source_sha256"])
        env["HOME"] = str(self.consumer_home)
        if os.name == "nt":
            env["USERPROFILE"] = str(self.consumer_home)
        self.consumer = await asyncio.create_subprocess_exec(str(self.consumer_binary), "-config", str(source_path),
            cwd=str(workdir), env=env,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        required = {model for route in bundle["routes"].values() if not route["disabled"] for model in route["models"]}
        deadline = time.monotonic() + 30
        keys = client_keys(bundle["source_document"])
        auth = {"Authorization": "Bearer " + keys[0]} if keys else {}
        # The session disables transparent decompression for proxy fidelity;
        # ask this internal registry probe for an uncompressed body so
        # listing.json() can decode it.
        auth["Accept-Encoding"] = "identity"
        while time.monotonic() < deadline and self.consumer.returncode is None:
            try:
                import aiohttp
                async with self.client.get(bundle["binding"]["cpa_base_url"] + "/v1/models",
                    headers=auth,
                    allow_redirects=False, timeout=aiohttp.ClientTimeout(total=3)) as listing:
                    value = await listing.json()
                    names = {model.get("id") for model in value.get("data", []) if isinstance(model, dict)}
                    if listing.status != 200 or not required <= names:
                        await asyncio.sleep(0.1)
                        continue
                pin = _pin_header(pin_key, bundle, "registry", "", "", "", "GET", PIN_REGISTRY)
                async with self.client.get(bundle["binding"]["cpa_base_url"] + PIN_REGISTRY,
                                           headers={PIN_HEADER: pin, "Accept-Encoding": "identity"},
                                           allow_redirects=False, timeout=aiohttp.ClientTimeout(total=3)) as response:
                    if response.status != 200:
                        raise RoutePinError("source_route_registry_unavailable")
                    selected = _pin_routes(bundle, await response.json())
                self.consumer_generation = bundle["sha256"]
                self.consumer_pin, self.consumer_routes = pin_key, selected
                self.consumer_proof = {"version": version[1], "commit": version[2], "pin_protocol": 1,
                                       "bound_routes": len(selected),
                                       "binary_sha256": hashlib.sha256(self.consumer_binary.read_bytes()).hexdigest(),
                                       "source_sha256": bundle["source_sha256"], "execution_copy_sha256": hashlib.sha256(source_bytes).hexdigest()}
                return
            except Exception as exc:
                self.last_consumer_error = str(exc) if isinstance(exc, RoutePinError) else type(exc).__name__
            await asyncio.sleep(0.1)
        await self._stop_consumer()
        detail = (": " + self.last_consumer_error) if self.last_consumer_error else ""
        raise OfficialRuntimeError("official_cpa_model_registry_not_ready" + detail)

    def _stale_bundle(self, error):
        """Keep the last activated generation serving through a transient rebuild failure."""
        if os.environ.get("CPA2SUB2API_RUNTIME_ALLOW_STALE", "1").strip().lower() in {"0", "false", "no"}:
            raise error
        try:
            bundle = load_bundle(self.state_dir)
        except (OfficialRuntimeError, OSError, ValueError):
            raise error
        return bundle

    async def current_health(self, _request):
        """Inspect CURRENT without adopting STAGED, rebuilding or starting a consumer."""
        from aiohttp import web

        try:
            bundle = load_bundle(self.state_dir)
            proof = self.consumer_proof
            generation = bundle["sha256"]
            commit = _bundle_cpa_ref(bundle)
            active = {rid for rid, route in bundle["routes"].items() if not route["disabled"]}
            if (self.activate_lock.locked() or not self._source_matches(bundle) or not active
                    or self.consumer_binary is None or self.consumer is None or self.consumer.returncode is not None
                    or self.consumer_generation != generation or not self.consumer_pin or set(self.consumer_routes) != active
                    or not isinstance(proof, dict) or proof.get("source_sha256") != bundle["source_sha256"]
                    or proof.get("bound_routes") != len(active) or proof.get("pin_protocol") != 1
                    or not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}", commit)
                    or self.binary_commit != commit or self.expected_commit != commit or proof.get("commit") != commit
                    or (self.state_dir / "CURRENT").read_text(encoding="ascii").strip() != generation):
                raise OfficialRuntimeError("official_runtime_not_current")
        except (OfficialRuntimeError, OSError, ValueError, TypeError, KeyError, AttributeError):
            return web.json_response({"status": "unavailable"}, status=503)
        return web.json_response({"status": "ready", "official_cpa": True, "external_consumer": False,
                                  "generation": generation, "source_sha256": bundle["source_sha256"],
                                  "expected_commit": self.expected_commit, "binary_commit": self.binary_commit,
                                  "consumer": {field: proof[field] for field in
                                               ("commit", "source_sha256", "pin_protocol", "bound_routes")}})

    async def health(self, _request):
        from aiohttp import web

        try:
            lease = self._take_cutover_lease()
        except OSError:
            # The updater needs an idle readback while holding the exclusive
            # lease. Do not adopt STAGED or start a consumer on that path.
            return web.json_response({"status": "starting", "official_cpa": True,
                                      "active_requests": self.active + self.waiting_requests,
                                      "waiting_requests": self.waiting_requests,
                                      "binary_commit": self.binary_commit,
                                      "expected_commit": self.expected_commit}, status=503)
        try:
            return await self._health_with_admission(_request)
        finally:
            if lease is not None:
                os.close(lease)

    async def _health_with_admission(self, _request):
        from aiohttp import web

        try:
            bundle = self.bound_bundle()
            consumer_alive = self.consumer is not None and self.consumer.returncode is None
            if consumer_alive and self.active and self.consumer_generation != bundle["sha256"]:
                return web.json_response({"status": "draining", "active_requests": self.active + self.waiting_requests,
                                          "generation": self.consumer_generation,
                                          "pending_generation": bundle["sha256"], "official_cpa": True,
                                          "binary_commit": self.binary_commit,
                                          "expected_commit": self.expected_commit,
                                          "consumer": self.consumer_proof,
                                          "external_consumer": self.consumer_binary is None,
                                          "drain_warning_after_seconds": self.consumer_drain_timeout})
            # A config change or binary upgrade can leave a request waiting
            # inside _ensure_consumer (draining old streams, probing the new
            # binary, or starting the new consumer).  Do not make the pin probe
            # wait behind that work: config-sync needs the immutable binary
            # commit *before* it can build the matching generation.  Returning
            # the pin immediately breaks the health-timeout deadlock while the
            # normal ready response remains authoritative once activation ends.
            activation_pending = (self.consumer is None or self.consumer.returncode is not None
                                  or self.consumer_generation != bundle["sha256"])
            if activation_pending and self.activate_lock.locked() and (self.binary_commit or self.consumer_proof):
                return web.json_response({"status": "starting", "official_cpa": True,
                                          "generation": self.consumer_generation,
                                          "pending_generation": bundle["sha256"],
                                          "source_sha256": bundle["source_sha256"],
                                          "binary_commit": self.binary_commit,
                                          "expected_commit": self.expected_commit,
                                          "consumer": self.consumer_proof,
                                          "active_requests": self.active + self.waiting_requests,
                                          "waiting_requests": self.waiting_requests,
                                          "external_consumer": self.consumer_binary is None,
                                          "drain_warning_after_seconds": self.consumer_drain_timeout},
                                         status=503)
            await self._ensure_consumer(bundle)
        except (OfficialRuntimeError, OSError, ValueError) as exc:
            try:
                bundle = self._stale_bundle(exc)
                await self._ensure_consumer(bundle)
            except (OfficialRuntimeError, OSError, ValueError):
                return web.json_response({"status": "unavailable",
                                          "official_cpa": True,
                                          "active_requests": self.active + self.waiting_requests,
                                          "error": str(exc) or type(exc).__name__,
                                          "rebuild_error": self.last_rebuild_error,
                                          "binary_commit": self.binary_commit,
                                          "expected_commit": self.expected_commit}, status=503)
            return web.json_response({"status": "degraded",
                                      "stale": True,
                                      "active_requests": self.active + self.waiting_requests,
                                      "binary_commit": self.binary_commit,
                                      "expected_commit": self.expected_commit,
                                      "error": str(exc) or type(exc).__name__,
                                      "rebuild_error": self.last_rebuild_error,
                                      "source_sha256": bundle["source_sha256"],
                                      "generation": bundle["sha256"],
                                      "official_cpa": True,
                                      "consumer": self.consumer_proof,
                                      "external_consumer": self.consumer_binary is None}, status=200)
        return web.json_response({"status": "ready", "source_sha256": bundle["source_sha256"],
                                  "generation": bundle["sha256"], "official_cpa": True,
                                  "binary_commit": self.binary_commit, "expected_commit": self.expected_commit,
                                  "consumer": self.consumer_proof, "external_consumer": self.consumer_binary is None,
                                  "active_requests": self.active + self.waiting_requests,
                                  "drain_warning_after_seconds": self.consumer_drain_timeout})

    async def forward(self, request):
        import aiohttp
        from aiohttp import WSServerHandshakeError, web
        from yarl import URL

        leased = False
        cutover_lease = None
        try:
            cutover_busy = False
            try:
                cutover_lease = self._take_cutover_lease()
            except BlockingIOError:
                cutover_busy = True
            try:
                bundle = load_bundle(self.state_dir) if cutover_busy else self.bound_bundle()
            except (OfficialRuntimeError, OSError, ValueError) as exc:
                bundle = self._stale_bundle(exc)
            raw = request.rel_url.raw_path
            token = _token(request.headers)
            full = raw.startswith("/cpa/")
            route = None
            route_id = None
            if full:
                path = raw[4:]
                if not any(hmac.compare_digest(token, key) for key in client_keys(bundle["source_document"]) + [bundle["control_token"]]):
                    return web.json_response({"error": "authentication_required"}, status=401)
            else:
                match = re.fullmatch(r"/r/([0-9a-f]{40})(/.*)", raw)
                if not match:
                    raise OfficialRuntimeError("official_runtime_route_invalid")
                route_id = match[1]
                route = bundle["routes"].get(route_id)
                path = match[2]
                if route is None or not hmac.compare_digest(token, route["token"]):
                    try:
                        staged = load_bundle(self.state_dir, staged=True)["routes"].get(match[1])
                        if staged is not None and hmac.compare_digest(token, staged["token"]):
                            return web.json_response({"error": "source_generation_pending_activation"}, status=503)
                    except (OfficialRuntimeError, OSError, ValueError):
                        pass
                    return web.json_response({"error": "authentication_required"}, status=401)
                if route["disabled"]:
                    return web.json_response({"error": "source_account_inactive"}, status=403)
                if not route.get("pin"):
                    return web.json_response({"error": "source_route_binding_missing"}, status=403)
            if cutover_busy:
                return web.json_response({"error": "official_cpa_runtime_update_in_progress"}, status=503,
                                         headers={"Retry-After": "2"})
            self.waiting_requests += 1
            try:
                await self._ensure_consumer(bundle)
            except RoutePinError:
                if route is not None:
                    return web.json_response({"error": "source_route_binding_invalid"}, status=403)
                raise
            finally:
                self.waiting_requests -= 1
            self.active += 1
            leased = True
            if route is not None and (self.consumer_generation != bundle["sha256"] or not self.consumer_pin
                                      or route_id not in self.consumer_routes):
                return web.json_response({"error": "source_route_binding_missing"}, status=403)
            path = _path(path)
            # Every authenticated model-list endpoint returns the same
            # synthetic catalog. This is deliberately suffix-based, not a
            # hard-coded /v1/models + /v1beta/models pair: Sub2API has already
            # moved Gemini to /v1beta/models and may add another versioned
            # list path later. A future model-list path must not fall through
            # to the consumer as if it were a generation request.
            if request.method == "GET" and path.endswith("/models") and route is not None:
                return web.json_response({"object": "list", "data": [
                    {"id": model, "object": "model", "owned_by": "cpa"} for model in route["models"]]})
            body = await request.read()
            websocket = request.headers.get("Upgrade", "").lower() == "websocket"
            if route is not None and not websocket:
                if path.startswith("/v1beta/models/"):
                    resource, separator, operation = path[len("/v1beta/models/"):].rpartition(":")
                    model = unquote(resource if separator else operation)
                else:
                    try:
                        value = json.loads(body) if body else {}
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        return web.json_response({"error": {
                            "type": "invalid_request_error",
                            "code": "invalid_json",
                            "message": "Request body must be valid JSON.",
                        }}, status=400)
                    model = value.get("model") if isinstance(value, dict) else None
                try:
                    registered = _registered_model(route, model)
                except ValueError as error:
                    return web.json_response({"error": str(error)}, status=400)
                if registered != model:
                    if path.startswith("/v1beta/models/"):
                        path = "/v1beta/models/" + quote(registered, safe="") + (separator + operation if separator else "")
                    else:
                        value["model"] = registered
                        body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                # If this same pinned route+model previously rejected Codex's
                # Persistent wire value, only that route's request is degraded
                # proactively. Other routes keep effort=disabled and can use
                # Persistent natively.
                if (bundle["sha256"], route_id, registered) in self._persistent_downgrades:
                    fallback_body = _persistent_effort_fallback_body(body)
                    if fallback_body is not None:
                        body = fallback_body
            query = "&".join(part for part in request.rel_url.raw_query_string.split("&")
                             if unquote(part.split("=", 1)[0]).lower() not in {"key", "api_key", "api-key"})
            target = URL(bundle["binding"]["cpa_base_url"] + path + ("?" + query if query else ""), encoded=True)
            keys = client_keys(bundle["source_document"])
            original_auth = full and token in keys
            headers = _headers(request.headers, request=True, preserve_auth=original_auth, preserve_scope=full)

            def attempt_headers():
                result = list(headers)
                if route is not None:
                    snapshot = route["pin"]
                    result = [(name, value) for name, value in result if name.lower() not in snapshot["header_names"]]
                    result.append((PIN_HEADER, _pin_header(
                        self.consumer_pin, bundle, route_id, self.consumer_routes[route_id],
                        route["identity"][2], snapshot["headers_sha256"], request.method, target.raw_path_qs)))
                elif keys and not original_auth:
                    result.append(("Authorization", "Bearer " + keys[0]))
                return result

            if websocket:
                try:
                    return await self._websocket(request, target, attempt_headers(), route)
                except WSServerHandshakeError as exc:
                    if route is not None and exc.status in {401, 403}:
                        return web.Response(status=exc.status)
                    raise
            scope = request.headers.get(SCOPE_HEADER, "") if route is not None else ""
            scope_key = ((bundle["sha256"], route_id, scope)
                         if scope and bundle.get("scope_variable_open", "{{") not in scope else None)
            # Serialize concurrent calls sharing one request scope, but do not
            # retain completed transient errors. Sub2API may retry the same
            # request ID against this account after a 429/5xx; a completed-error
            # cache would replay the first failure instead of allowing a retry.
            scope_lock = await self._acquire_scope(scope_key)
            try:
                # The same authenticated route is retained. Every attempt obtains
                # a fresh, single-use signature. Neither recovery can run twice.
                image_retried = effort_retried = False
                while True:
                    # A waiting or preprocessing client may already be gone. Avoid
                    # a new dispatch even on servers without handler cancellation.
                    transport = getattr(request, 'transport', True)
                    if transport is None or (transport is not True and transport.is_closing()):
                        raise asyncio.CancelledError
                    async with self.client.request(request.method, target, data=body, headers=attempt_headers(),
                                                   allow_redirects=False) as response:
                        status = response.status
                        response_headers = _append_route_id(_headers(response.headers), route_id)
                        # An earlier hop's marker may *prevent* a replay but cannot
                        # authorize one, identify a route, or mark a response complete.
                        image_retried = image_retried or response.headers.get('x-cpa-image-retried') == '1'
                        replay_vetoed = str(response.headers.get('x-should-retry', '')).strip().lower() == 'false'
                        can_check_images = (not replay_vetoed and not image_retried and image_normalize is not None and body
                                            and not path.rstrip('/').endswith('/compact')
                                            and (b'image/' in body or b'image\\/' in body or b'input_image' in body))
                        prefix = reason = b''
                        if status >= 400:
                            inspect_error = ((status in (400, 413, 422) and can_check_images) or
                                             (status == 400 and route is not None and body and not effort_retried
                                              and not replay_vetoed and not image_retried))
                            if callable(getattr(getattr(response, 'content', None), 'at_eof', None)):
                                if inspect_error:
                                    try:
                                        prefix, reason = await _peek_image_error(response)
                                    except (asyncio.TimeoutError, aiohttp.ClientError, OSError):
                                        # The status and retry headers are authoritative even if reading failed.
                                        return await _stream_response(request, response, route_id=route_id,
                                                                      image_retried=image_retried)
                                if not reason:
                                    return await _stream_response(request, response, route_id=route_id,
                                                                  prefix=prefix, image_retried=image_retried)
                                response_body = prefix
                            else:
                                response_body = await response.read()
                                if inspect_error:
                                    reason = _http_error_diagnostic(response_body, response.headers)
                            # Compatibility for mixed upstreams: try the original
                            # Persistent request first. Only if the selected route
                            # rejects effort "disabled" do we retry this one
                            # request with effort max; compatible routes are never
                            # rewritten and keep native Persistent.
                            if status == 400 and route is not None and body and not effort_retried and not replay_vetoed and not image_retried:
                                persistent_body = _persistent_effort_fallback_body(body, reason)
                                if persistent_body is not None:
                                    print(f"[runtime] persistent_effort_unsupported model={registered}; retrying once",
                                          file=sys.stderr)
                                    body = persistent_body
                                    effort_retried = True
                                    continue
                        elif status == 200 and can_check_images:
                            content_type = str(response.headers.get("Content-Type") or "").lower()
                            if "text/event-stream" in content_type:
                                limit, prefix = await _peek_sse_image_limit(response)
                                if limit:
                                    reason = ("单张图片限制为 %d bytes" % limit).encode("utf-8")
                            else:
                                prefix, reason = await _peek_image_error(response)
                        if reason and can_check_images:
                            retry_body = await asyncio.to_thread(_image_retry_body, body, reason)
                            if retry_body is not None:
                                image_retried = True
                                body = retry_body
                                continue
                        if status >= 400:
                            # A client-side 400/413 (for example an oversized image)
                            # belongs to this attempt only.  Never cache it for the
                            # session scope, or a later valid request would inherit
                            # the previous failure for an hour.
                            if image_retried:
                                response_headers.append(('x-cpa-image-retried', '1'))
                            return web.Response(status=status, headers=response_headers, body=response_body)
                        retried = image_retried or effort_retried
                        if prefix or retried:
                            remember = None
                            if effort_retried and not reason and path.rstrip('/').endswith('/responses'):
                                key = (bundle["sha256"], route_id, registered)
                                def remember():
                                    self._persistent_downgrades.add(key)
                            return await _stream_response(request, response, route_id=route_id, prefix=prefix,
                                                          image_retried=image_retried, on_success=remember)
                        return await _stream_response(request, response)
            except (asyncio.TimeoutError, aiohttp.ClientError, OSError) as exc:
                # A failed upstream socket is transient. Local source and binding
                # errors still use the existing non-retryable configuration label.
                code = 'upstream_idle_timeout' if isinstance(exc, asyncio.TimeoutError) else 'upstream_aborted'
                if image_retried:
                    # The original image already failed. Replaying it at the next hop
                    # would start a second conversion cycle after uncertain delivery.
                    retry_headers = _append_route_id([], route_id)
                    retry_headers.extend([('x-cpa-image-retried', '1'), ('x-should-retry', 'false')])
                    retry_body_response = {'error': {'code': code, 'message': 'Upstream connection interrupted.'}}
                    return web.json_response(retry_body_response, status=503, headers=retry_headers)
                return web.json_response({'error': {'code': code, 'message': 'Upstream connection interrupted.'}},
                                         status=503, headers=_append_route_id([], route_id))
            finally:
                await self._release_scope(scope_key, scope_lock)
        except (OfficialRuntimeError, KeyError, OSError, TypeError, ValueError):
            return web.json_response({"error": "official_cpa_runtime_source_or_request_invalid"}, status=503)
        finally:
            if leased:
                self.active -= 1
            if cutover_lease is not None:
                os.close(cutover_lease)

    async def _websocket(self, request, target, headers, route):
        import aiohttp
        from aiohttp import web

        blocked = {"sec-websocket-key", "sec-websocket-version", "sec-websocket-extensions", "sec-websocket-protocol"}
        headers = [(key, value) for key, value in headers if key.lower() not in blocked]
        protocols = tuple(value.strip() for value in request.headers.get("Sec-WebSocket-Protocol", "").split(",") if value.strip())
        async with self.client.ws_connect(target, headers=headers, protocols=protocols, autoping=False, max_msg_size=0) as upstream:
            downstream = web.WebSocketResponse(protocols=(upstream.protocol,) if upstream.protocol else (), autoping=False, max_msg_size=0)
            await downstream.prepare(request)

            async def pump(source, destination):
                async for message in source:
                    if message.type == aiohttp.WSMsgType.TEXT:
                        if source is downstream and route is not None:
                            try:
                                value = json.loads(message.data)
                            except ValueError:
                                value = None
                            if isinstance(value, dict) and "model" in value:
                                try:
                                    registered = _registered_model(route, value["model"])
                                except ValueError as error:
                                    reason = str(error).encode("ascii")
                                    await destination.close(code=1008, message=reason)
                                    await source.close(code=1008, message=reason)
                                    break
                                if registered != value["model"]:
                                    value["model"] = registered
                                    await destination.send_str(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
                                    continue
                        await destination.send_str(message.data)
                    elif message.type == aiohttp.WSMsgType.BINARY:
                        await destination.send_bytes(message.data)
                    elif message.type == aiohttp.WSMsgType.PING:
                        await destination.ping(message.data)
                    elif message.type == aiohttp.WSMsgType.PONG:
                        await destination.pong(message.data)
                    elif message.type == aiohttp.WSMsgType.ERROR:
                        break
                await destination.close(code=source.close_code or 1000)

            tasks = [asyncio.create_task(pump(downstream, upstream)), asyncio.create_task(pump(upstream, downstream))]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            return downstream


def create_app(runtime):
    from aiohttp import web

    app = web.Application(client_max_size=0)
    app.on_startup.append(runtime.start)
    app.on_cleanup.append(runtime.close)
    app.router.add_get("/health", runtime.health)
    app.router.add_get("/health/current", runtime.current_health)
    app.router.add_route("*", "/{path:.*}", runtime.forward)
    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description="使用官方 CPA 完整源配置执行请求，按来源绑定 Sub2API 账号。")
    parser.add_argument("--state-dir", default=str(state_directory()))
    parser.add_argument("--source-config", default="", help="复用既有官方 CPA 时填写其实际挂载的配置；默认使用私有 source.yaml。")
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8381)
    parser.add_argument("--consumer-binary", default=os.environ.get("CPA2SUB2API_OFFICIAL_CPA_BINARY", ""),
                        help="官方 CPA 二进制路径；填写后由本项目启动并排空更新完整源执行副本。")
    parser.add_argument("--consumer-workdir", default="", help="官方 CPA 的工作目录，保留源配置相对资源路径。")
    parser.add_argument("--activate-staged", action="store_true", help="目标同步完成后激活已暂存的完整源批次。")
    options = parser.parse_args(argv)
    if not options.source_config:
        mounted_source = Path("/app/config.yaml")
        if mounted_source.is_file():
            options.source_config = str(mounted_source)
    if options.activate_staged:
        result = activate_bundle(load_bundle(options.state_dir, staged=True), options.state_dir)
        print(json.dumps(result))
        return 0
    from aiohttp import web

    runtime = OfficialRuntime(options.state_dir, options.source_config or None,
                              options.consumer_binary or None, options.consumer_workdir or None)
    web.run_app(create_app(runtime), host=options.listen, port=options.port, access_log=None, print=None,
                handler_cancellation=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
