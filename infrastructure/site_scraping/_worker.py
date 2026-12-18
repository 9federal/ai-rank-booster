"""Single-page worker. Every hop uses a fresh, directly connected TLS socket."""

import json
import socket
import ssl
import sys
import zlib
from contextlib import closing
from http.client import HTTPException, HTTPResponse, HTTPSConnection
from ipaddress import ip_address
from urllib.parse import urljoin, urlsplit

import certifi

from infrastructure.url_intake import normalize_url, public_ip

from . import PageError, page_error
from ._extract import extract

MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
_MIME = {"text/html", "application/xhtml+xml", "text/plain", "text/markdown"}
_HEADERS = {
    "User-Agent": "GeoLab/1.0",
    "Accept": "text/html, application/xhtml+xml, text/plain, text/markdown",
    "Accept-Encoding": "gzip, identity",
    "Connection": "close",
}


def _resolve(host: str):
    try:
        ip_address(host)
    except ValueError:
        # A trailing root label prevents local search domains from being added.
        infos = socket.getaddrinfo(host + ".", 443, type=socket.SOCK_STREAM)
        candidates = [info[4][0] for info in infos]
    else:
        candidates = [host]
    if not candidates:
        raise PageError("dns_error")
    try:
        # Reject the entire answer set if even one address is non-public.
        return min((public_ip(ip) for ip in candidates), key=lambda ip: ip.version)
    except ValueError:
        raise PageError("blocked_destination") from None


class _PinnedHTTPS(HTTPSConnection):
    def connect(self):
        destination = _resolve(self.host)
        family = socket.AF_INET if destination.version == 4 else socket.AF_INET6
        with socket.socket(family, socket.SOCK_STREAM) as raw:
            raw.settimeout(self.timeout)
            raw.connect((str(destination), 443))
            peer, port = raw.getpeername()[:2]
            if ip_address(peer) != destination or port != 443:
                raise PageError("blocked_destination")
            # Keep hostname verification, SNI and the original HTTP Host header.
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def _body(response: HTTPResponse, url: str) -> dict:
    headers = response.headers
    mime = headers.get_content_type()
    if "Content-Type" not in headers or mime not in _MIME:
        raise PageError("unsupported_content")
    encoding = headers.get("Content-Encoding", "identity").lower().strip()
    if encoding not in {"identity", "gzip"}:
        raise PageError("unsupported_encoding")
    if "Transfer-Encoding" in headers and not response.chunked:
        raise PageError("invalid_response")
    if "Content-Length" in headers:
        if (
            response.chunked
            or response.length is None
            or len(headers.get_all("Content-Length")) != 1
        ):
            raise PageError("invalid_response")
        if response.length > MAX_BYTES:
            raise PageError("body_too_large")
    # Keep one fixed buffer even for a response split into many tiny chunks.
    buffer = bytearray(MAX_BYTES + 1)
    size = response.readinto(buffer)
    if response.length:
        raise PageError("truncated_body")
    if size > MAX_BYTES:
        raise PageError("body_too_large")
    data = bytes(memoryview(buffer)[:size])
    if encoding == "gzip":
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        data = decoder.decompress(data, MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise PageError("body_too_large")
        if not decoder.eof or decoder.unused_data:
            raise PageError("invalid_response")
    return extract(data, mime, headers.get_content_charset(), url)


def _redirect(url: str, response: HTTPResponse) -> str:
    targets = response.headers.get_all("Location", [])
    if len(targets) != 1 or not targets[0] or not targets[0].isprintable():
        raise PageError("invalid_redirect")
    try:
        return normalize_url(urljoin(url, targets[0]))
    except ValueError:
        raise PageError("invalid_redirect") from None


def _download(url: str) -> dict:
    context = ssl.create_default_context(cafile=certifi.where())
    seen = set()
    for _ in range(MAX_REDIRECTS + 1):
        if url in seen:
            raise PageError("redirect_loop")
        seen.add(url)
        parts = urlsplit(url)
        path = parts.path + ("?" + parts.query if parts.query else "")
        with closing(
            _PinnedHTTPS(parts.hostname, 443, timeout=5, context=context)
        ) as conn:
            conn.request("GET", path, headers=_HEADERS)
            with conn.getresponse() as response:
                if response.status in {301, 302, 303, 307, 308}:
                    url = _redirect(url, response)
                    continue
                if response.status != 200:
                    raise PageError(f"http_{response.status}")
                result = _body(response, url)
                if len(seen) > 1:
                    result["final_url"] = url
                return result
    raise PageError("redirect_limit")


def retrieve(url: str) -> dict:
    try:
        result = _download(normalize_url(url))
    except PageError as exc:
        return page_error(url, str(exc))
    except TimeoutError:
        return page_error(url, "timeout")
    except socket.gaierror:
        return page_error(url, "dns_error")
    except ssl.SSLError:
        return page_error(url, "tls_error")
    except (HTTPException, ValueError, zlib.error, AssertionError):
        return page_error(url, "invalid_response")
    except OSError:
        return page_error(url, "network_error")
    return {"url": url, "status": "ok", **result}


if __name__ == "__main__":
    print(json.dumps(retrieve(sys.stdin.read())))
