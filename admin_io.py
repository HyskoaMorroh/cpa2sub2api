"""Bounded, subprocess-isolated transport for Sub management calibration only."""
from contextvars import ContextVar
import json
import math
import os
from pathlib import Path
import subprocess
import stat
import sys
import tempfile
import time
from urllib.parse import unquote, urlsplit

RESPONSE_LIMIT = 8 * 1024 * 1024
REQUEST_DEADLINE = ContextVar("admin_request_deadline", default=None)


def private_directory(path):
    """Restrict credentials before creating any file; fail closed on ACL errors."""
    path = os.path.abspath(path)
    os.makedirs(path, mode=0o700, exist_ok=True)
    info = os.lstat(path)
    if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & 0x400):
        raise ValueError("private storage must be an ordinary directory")
    if os.name != "nt":
        if info.st_uid != os.getuid():
            raise ValueError("private storage belongs to another user")
        os.chmod(path, 0o700)
        if stat.S_IMODE(os.stat(path).st_mode) != 0o700:
            raise ValueError("private storage permissions could not be restricted")
        return path
    # A protected DACL replaces all inherited or explicit broad grants. Python's
    # chmod only changes Windows' read-only flag and cannot protect credentials.
    import ctypes
    from ctypes import wintypes
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    token, descriptor, sid_text = wintypes.HANDLE(), ctypes.c_void_p(), ctypes.c_void_p()
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    advapi.GetSecurityDescriptorDacl.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.BOOL)]
    advapi.SetNamedSecurityInfoW.argtypes = [wintypes.LPWSTR, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    try:
        if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 8, ctypes.byref(token)):
            raise ctypes.WinError(ctypes.get_last_error())
        length = wintypes.DWORD()
        advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(length))
        buffer = ctypes.create_string_buffer(length.value)
        if not advapi.GetTokenInformation(token, 1, buffer, length, ctypes.byref(length)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
        if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(sid_text)):
            raise ctypes.WinError(ctypes.get_last_error())
        identity = ctypes.wstring_at(sid_text)
        sddl = "D:P(A;OICI;FA;;;%s)(A;OICI;FA;;;SY)" % identity
        if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(descriptor), None):
            raise ctypes.WinError(ctypes.get_last_error())
        present, defaulted, dacl = wintypes.BOOL(), wintypes.BOOL(), ctypes.c_void_p()
        if not advapi.GetSecurityDescriptorDacl(descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)) or not present:
            raise ValueError("private storage DACL could not be constructed")
        code = advapi.SetNamedSecurityInfoW(path, 1, 0x80000004, None, None, dacl, None)
        if code:
            raise ctypes.WinError(code)
    finally:
        if token:
            kernel.CloseHandle(token)
        if descriptor:
            kernel.LocalFree(descriptor)
        if sid_text:
            kernel.LocalFree(sid_text)
    return path


def _retry_windows_file_lock(operation):
    """Retry only transient sharing/lock failures, for less than two seconds."""
    delays = (0.025, 0.05, 0.1, 0.2, 0.4, 0.5, 0.5)
    for attempt in range(len(delays) + 1):
        try:
            return operation()
        except OSError as error:
            code = getattr(error, "winerror", None)
            if code == 5:
                code = getattr(error, "sharing_winerror", None)
            if (os.name != "nt" or code not in (32, 33, 5)
                    or attempt == len(delays)):
                raise
            time.sleep(delays[attempt])


def _verified_windows_sharing_code(kernel, pending, target, directory):
    """Probe DELETE access without deleting, only for our ordinary private files."""
    import ctypes
    from ctypes import wintypes
    try:
        expected = os.path.normcase(os.path.abspath(directory))
        for path in (pending, target):
            if os.path.normcase(os.path.dirname(os.path.abspath(path))) != expected:
                return None
            info = os.lstat(path)
            if (not stat.S_ISREG(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & (0x400 | 0x1)
                    or not info.st_mode & stat.S_IWRITE):
                return None
    except OSError:
        return None
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    # DELETE access, full sharing, OPEN_EXISTING and ordinary attributes.
    # Neither delete disposition nor FILE_FLAG_DELETE_ON_CLOSE is requested.
    # The destination is an ordinary writable file in our own private
    # directory, so a denied replace is a transient holder (scanner, indexer,
    # a predecessor still pending deletion), whether or not it is still there
    # when probed. Report it as retryable; the caller's bounded schedule
    # raises the original error if the denial persists.
    handle = kernel.CreateFileW(str(target), 0x10000, 0x7, None, 3, 0x80, None)
    if handle in (None, 0, ctypes.c_void_p(-1).value):
        code = ctypes.get_last_error()
        return code if code in (32, 33) else 5
    try:
        return 5
    finally:
        if not kernel.CloseHandle(handle):
            raise ctypes.WinError(ctypes.get_last_error())


def durable_json(path, value):
    """Flush a private atomic file and verify its complete decoded readback."""
    payload = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    directory = private_directory(os.path.dirname(os.path.abspath(path)))
    fd, pending = tempfile.mkstemp(prefix=".pending-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf8", newline="\n") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.MoveFileExW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
            def move():
                if not kernel.MoveFileExW(pending, str(path), 0x9):
                    code = ctypes.get_last_error()
                    error = ctypes.WinError(code)
                    if code == 5:
                        sharing = _verified_windows_sharing_code(kernel, pending, path, directory)
                        if sharing is not None:
                            error.sharing_winerror = sharing
                    raise error
            _retry_windows_file_lock(move)
        else:
            os.replace(pending, path)
            directory_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        def readback():
            with open(path, encoding="utf8") as stream:
                if json.load(stream) != value:
                    raise ValueError("private durable write readback failed")
        _retry_windows_file_lock(readback)
    finally:
        if os.path.exists(pending):
            _retry_windows_file_lock(lambda: os.unlink(pending))


class Failure(Exception):
    def __init__(self, kind, status=0, retry_after=None):
        super().__init__(kind)
        self.kind = kind
        self.status = status
        self.retry_after = retry_after


def _valid_target(url, origin):
    try:
        target, base = urlsplit(url), urlsplit(origin)
        prefix = base.path.rstrip("/") + "/api/v1/admin/"
        path = unquote(target.path)
        return (target.scheme in ("http", "https") and target.scheme == base.scheme
                and target.hostname == base.hostname and target.port == base.port
                and not target.username and not target.password and not target.fragment
                and path.startswith(prefix) and "%" not in path
                and all(part not in (".", "..") for part in path.split("/")))
    except (TypeError, ValueError):
        return False


class Calibration:
    def __init__(self, origin="", request_seconds=30, phase_seconds=600, total_seconds=900):
        self.origin = origin
        value = float(request_seconds)
        self.request_seconds = min(30.0, max(.05, value)) if math.isfinite(value) else 30.0
        self.phase_seconds = max(.05, float(phase_seconds))
        self.deadline = time.monotonic() + max(.05, float(total_seconds))
        self.phase_deadline = self.deadline
        self.label, self.index, self.total, self.aid = "", 0, 0, None
        self.consecutive_failures = 0
        self.stopped = False
        self.stop_status = 0
        self.stop_reason = ""
        self.stop_phase = ""
        self.unverified = {}

    def phase(self, label, total=0):
        self.label, self.index, self.total, self.aid = label, 0, total, None
        self.phase_deadline = min(self.deadline, time.monotonic() + self.phase_seconds)

    def item(self, index, total, aid=None):
        self.index, self.total, self.aid = index, total, aid
        self.progress("开始核查")

    def progress(self, message):
        identity = " 账号id=%s" % self.aid if self.aid is not None else ""
        print("    %s [%d/%d]%s：%s" % (
            self.label, self.index, self.total, identity, message), flush=True)

    def stop(self, reason, status=0):
        if not self.stopped:
            self.stopped, self.stop_reason, self.stop_status = True, reason, status
            self.stop_phase = self.label

    def check(self):
        if not self.stopped and time.monotonic() >= self.phase_deadline:
            self.stop("管理校准预算耗尽，剩余操作未执行")
        if self.stopped:
            raise Failure("calibration_stopped", self.stop_status)

    def request_deadline(self):
        self.check()
        deadline = min(self.phase_deadline, self.deadline,
                       time.monotonic() + self.request_seconds)
        enclosing = REQUEST_DEADLINE.get()
        if enclosing is not None:
            deadline = min(deadline, enclosing)
        if deadline <= time.monotonic():
            raise Failure("deadline")
        return deadline

    def record_success(self):
        self.consecutive_failures = 0

    def record_error(self, error):
        token = (id(self), self.label, self.index)
        if getattr(error, "_admin_failure_recorded", None) == token:
            return
        error._admin_failure_recorded = token
        status = getattr(error, "status", None)
        kind = getattr(error, "admin_kind", None)
        if status in (401, 403):
            self.stop("管理接口 HTTP %s，停止剩余校准" % status, status)
        elif kind in ("boundary", "redirect", "calibration_stopped"):
            self.stop("管理请求边界拒绝，剩余校准未执行", status or 0)
        elif status == 429:
            # A server cooldown is not a failed connection. Its owning request
            # pauses within the unchanged phase/job budget or stops explicitly.
            return
        elif status == 0 or status in (500, 502, 503, 504) or isinstance(error, OSError):
            self.consecutive_failures += 1
            if self.consecutive_failures >= 3:
                self.stop("连续三次管理网络失败，停止剩余校准", status or 0)
        else:
            self.consecutive_failures = 0

    def add_unverified(self, count):
        self.unverified[self.label] = self.unverified.get(self.label, 0) + count


def request(method, url, headers, body, timeout, deadline, origin, progress=None):
    """One send, killed and joined on deadline or caller cancellation."""
    if not _valid_target(url, origin):
        raise Failure("boundary")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise Failure("deadline")
    payload = json.dumps({"method": method, "url": url, "origin": origin,
        "headers": headers, "body": body, "timeout": min(float(timeout), remaining)},
        ensure_ascii=False).encode("utf-8")
    options = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        child = subprocess.Popen([sys.executable, "-X", "utf8", "-I", "-S", str(Path(__file__).resolve()), "--worker"], **options)
    except OSError:
        raise Failure("worker") from None
    first = True
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Failure("deadline")
            try:
                raw, _ = child.communicate(payload if first else None, timeout=min(5.0, remaining))
                break
            except subprocess.TimeoutExpired:
                first = False
                if time.monotonic() >= deadline:
                    raise Failure("deadline")
                if progress:
                    progress("管理网络仍在等待响应")
        if child.returncode != 0:
            raise Failure("worker")
        try:
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError()
            kind = result.get("kind")
            status = result.get("status")
            if kind:
                raise Failure(kind, status if type(status) is int else 0, result.get("retry_after"))
            if type(status) is not int or not isinstance(result.get("text"), str):
                raise ValueError()
            return status, result["text"]
        except (ValueError, TypeError):
            raise Failure("worker") from None
    except BaseException:
        if child.poll() is None:
            child.kill()
        child.communicate()
        raise


def _worker():
    import urllib.error
    import urllib.request
    try:
        data = json.load(sys.stdin)
        if not _valid_target(data["url"], data["origin"]):
            raise Failure("boundary")
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                raise Failure("redirect", code)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        body = data.get("body")
        encoded = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = dict(data["headers"])
        if encoded is not None:
            headers.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(data["url"], data=encoded, headers=headers, method=data["method"])
        try:
            response = opener.open(req, timeout=data["timeout"])
        except urllib.error.HTTPError as error:
            with error:
                raise Failure("http", error.code, error.headers.get("Retry-After"))
        with response:
            try:
                declared = int(response.headers.get("Content-Length", "0"))
            except ValueError:
                declared = 0
            if declared > RESPONSE_LIMIT:
                raise Failure("response_too_large")
            raw = response.read(RESPONSE_LIMIT + 1)
            if len(raw) > RESPONSE_LIMIT:
                raise Failure("response_too_large")
            result = {"status": response.status, "text": raw.decode("utf-8", "replace")}
    except Failure as error:
        result = {"kind": error.kind, "status": error.status, "retry_after": error.retry_after}
    except Exception:
        result = {"kind": "network", "status": 0}
    sys.stdout.write(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        _worker()
