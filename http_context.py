"""Reuse the process trust store without sharing request/handler state."""
import ssl
import threading
import urllib.request

_CONTEXT = None
_LOCK = threading.Lock()


def verified_https_context():
    global _CONTEXT
    with _LOCK:
        if _CONTEXT is None:
            _CONTEXT = ssl.create_default_context()
        if _CONTEXT.verify_mode != ssl.CERT_REQUIRED or not _CONTEXT.check_hostname:
            raise RuntimeError("shared HTTPS context lost certificate verification")
        return _CONTEXT


class VerifiedHTTPSHandler(urllib.request.HTTPSHandler):
    """Load the trust store only when an HTTPS request is actually opened."""
    def __init__(self):
        # This empty verifying context is never used to open a connection;
        # it also fails closed if the normal HTTPS dispatch is bypassed.
        super().__init__(context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))

    def https_open(self, request):
        self._context = verified_https_context()
        return super().https_open(request)
