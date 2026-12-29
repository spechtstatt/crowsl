"""Bounded credentialed REST transport for the shared access service."""

from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request

import access_protocol

_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
_TIMEOUT_SECONDS = 30


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class RestOperationHandler:
    """Execute a caller-bounded request under a fixed target and token."""

    def __init__(self, credential_provider):
        self.credential_provider = credential_provider
        self.opener = urllib.request.build_opener(_NoRedirect())

    @staticmethod
    def _url(base_url: str, relative_path: str) -> str:
        if (not isinstance(relative_path, str) or not relative_path or
                relative_path.startswith(("/", "\\")) or "\\" in relative_path or
                "%" in relative_path or "#" in relative_path or
                any(ord(char) < 0x20 or ord(char) == 0x7f for char in relative_path)):
            raise ValueError("unsafe REST path")
        parsed_relative = urllib.parse.urlsplit(relative_path)
        if parsed_relative.scheme or parsed_relative.netloc or not parsed_relative.path:
            raise ValueError("REST path must be relative to the configured API base")
        if any(segment in (".", "..") for segment in parsed_relative.path.split("/")):
            raise ValueError("REST path escapes the configured API base")
        base = urllib.parse.urlsplit(base_url)
        if base.scheme != "https" or not base.hostname:
            raise ValueError("invalid configured REST base URL")
        prefix = base.path.rstrip("/")
        candidate = urllib.parse.urljoin(base_url.rstrip("/") + "/", relative_path)
        result = urllib.parse.urlsplit(candidate)
        if (result.scheme != base.scheme or result.hostname != base.hostname or
                result.port != base.port or (prefix and
                not (result.path == prefix or result.path.startswith(prefix + "/")))):
            raise ValueError("REST path leaves the configured API base")
        return candidate

    def __call__(self, request: dict, base_url: str, body_stream) -> tuple[dict, bytes]:
        if request.get("operation") != "rest.request":
            raise ValueError("unsupported REST operation")
        method = request.get("method")
        if method not in _METHODS:
            raise ValueError("unsupported REST method")
        size = request.get("payload_bytes")
        if type(size) is not int or not 0 <= size <= access_protocol.MAX_REQUEST_BODY_BYTES:
            raise ValueError("REST request body exceeds the limit")
        body = body_stream.read(size + 1)
        if len(body) != size:
            raise ValueError("REST request body is truncated or oversized")
        url = self._url(base_url, request.get("path"))
        username, token = self.credential_provider(request["target"], base_url)
        if not username or not token or any(char in token for char in "\r\n"):
            raise ValueError("REST credential is unavailable")
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json",
                   "User-Agent": "CroWSL-access/0.5", "Connection": "close"}
        if body:
            headers["Content-Type"] = "application/json"
        outgoing = urllib.request.Request(url, data=body or None, headers=headers,
                                          method=method)
        try:
            response = self.opener.open(outgoing, timeout=_TIMEOUT_SECONDS)
        except urllib.error.HTTPError as error:
            # HTTP errors are provider responses, including redirects (which are
            # deliberately not followed). Return only bounded status and body.
            response = error
        with response:
            response_body = response.read(access_protocol.MAX_RESPONSE_BODY_BYTES + 1)
            if len(response_body) > access_protocol.MAX_RESPONSE_BODY_BYTES:
                raise ValueError("REST response exceeds the output limit")
            content_type = "".join(char for char in
                                    response.headers.get("Content-Type", "")[:256]
                                    if 0x20 <= ord(char) < 0x7f)
            return {"status": int(response.status), "content_type": content_type}, response_body

