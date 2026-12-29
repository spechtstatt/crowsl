"""Bounded JSON framing for CroWSL tool requests.

Git requests carry metadata only. Git objects move between the configured
workspace and the remote inside the WSL-side service; no bundle crosses this
socket. This module performs framing only and does not authorize or execute.
"""

import json
import re

PROTOCOL_VERSION = 3
MAX_HEADER_BYTES = 16 * 1024
MAX_REQUEST_BODY_BYTES = 64 * 1024
MAX_RESPONSE_BODY_BYTES = 256 * 1024
MAX_PAYLOAD_BYTES = MAX_RESPONSE_BODY_BYTES
MAX_RESPONSE_BYTES = MAX_RESPONSE_BODY_BYTES
MAX_MESSAGE_BYTES = MAX_HEADER_BYTES  # Backward-compatible name for header bound.
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z", re.ASCII)
_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}\Z", re.ASCII)
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z", re.ASCII)
_REF_FORBIDDEN = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]", re.ASCII)
_MISSING = object()


class ProtocolError(ValueError):
    """The request or response does not conform to protocol version 3."""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ProtocolError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ProtocolError("non-standard JSON number")


def _valid_ref(value):
    if (not isinstance(value, str) or not value.isascii() or
            not value.startswith("refs/heads/") or len(value.encode("ascii")) > 1024):
        return False
    if _REF_FORBIDDEN.search(value) or value.endswith(("/", ".")):
        return False
    if ".." in value or "@{" in value or "//" in value:
        return False
    components = value.split("/")
    if any(not part or part.startswith(".") or part.endswith(".lock") for part in components):
        return False
    return True


def parse_request_line(raw):
    """Parse one bounded request header line into a validated dict.

    The line must end in LF (CRLF is accepted); embedded line breaks and
    trailing bytes are rejected. Raises :class:`ProtocolError` on failure.
    """
    if not isinstance(raw, bytes):
        raise ProtocolError("request must be bytes")
    if len(raw) > MAX_HEADER_BYTES:
        raise ProtocolError("request header exceeds maximum size")
    if not raw.endswith(b"\n"):
        raise ProtocolError("request line is not terminated")
    payload = raw[:-1]
    if payload.endswith(b"\r"):
        payload = payload[:-1]
    if b"\n" in payload or b"\r" in payload:
        raise ProtocolError("request contains multiple lines")
    try:
        value = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_object,
                           parse_constant=_reject_constant)
    except ProtocolError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ProtocolError("request is not valid JSON") from exc
    if not isinstance(value, dict):
        raise ProtocolError("request must be a JSON object")
    operation = value.get("operation")
    required = {"version", "id", "operation", "target", "payload_bytes"}
    if operation in ("git.fetch", "git.push"):
        required |= {"ref"}
    if operation == "rest.request":
        required |= {"method", "path"}
    allowed = required | ({"oid"} if operation == "git.push" else set())
    if operation == "git.push" and "expected_old_oid" in value:
        allowed.add("expected_old_oid")
    if set(value) != allowed:
        raise ProtocolError("request has missing or unknown keys")
    if type(value["version"]) is not int or value["version"] != PROTOCOL_VERSION:
        raise ProtocolError("unsupported protocol version")
    if not isinstance(value["id"], str) or not _REQUEST_ID.fullmatch(value["id"]):
        raise ProtocolError("invalid request id")
    if operation not in ("git.fetch", "git.push", "rest.request"):
        raise ProtocolError("unsupported operation")
    size = value["payload_bytes"]
    limit = MAX_REQUEST_BODY_BYTES if operation == "rest.request" else 0
    if type(size) is not int or not 0 <= size <= limit:
        raise ProtocolError("invalid payload size")
    if not isinstance(value["target"], str) or not _IDENTIFIER.fullmatch(value["target"]):
        raise ProtocolError("invalid target name")
    if operation.startswith("git.") and not _valid_ref(value["ref"]):
        raise ProtocolError("invalid Git ref")
    if operation == "rest.request":
        if (not isinstance(value["method"], str) or
                value["method"] not in ("GET", "POST", "PUT", "PATCH", "DELETE")):
            raise ProtocolError("unsupported REST method")
        try:
            path_size = len(value["path"].encode("utf-8")) if isinstance(value["path"], str) else 0
        except UnicodeEncodeError as exc:
            raise ProtocolError("invalid REST path") from exc
        if (not isinstance(value["path"], str) or not value["path"] or
                path_size > 4096 or
                any(ord(char) < 0x20 or ord(char) == 0x7f for char in value["path"])):
            raise ProtocolError("invalid REST path")
    if operation == "git.push" and (not isinstance(value["oid"], str) or
                                     not _OID.fullmatch(value["oid"])):
        raise ProtocolError("invalid Git object id")
    if operation == "git.push" and "expected_old_oid" in value:
        old_oid = value["expected_old_oid"]
        if (not isinstance(old_oid, str) or not _OID.fullmatch(old_oid) or
                len(old_oid) != len(value["oid"])):
            raise ProtocolError("invalid expected old Git object id")
    if operation != "rest.request" and size != 0:
        raise ProtocolError("Git requests do not carry a payload")
    return value


def _read_exactly(stream, size, sink):
    remaining = size
    while remaining:
        chunk = stream.read(min(65536, remaining))
        if not chunk:
            raise ProtocolError("truncated frame payload")
        if not isinstance(chunk, bytes):
            raise ProtocolError("frame stream must be binary")
        if len(chunk) > remaining:
            raise ProtocolError("stream returned more bytes than requested")
        offset = 0
        while offset < len(chunk):
            written = sink.write(chunk[offset:])
            if written is None or not isinstance(written, int) or written <= 0:
                raise ProtocolError("payload sink did not accept bytes")
            offset += written
        remaining -= len(chunk)


def read_request_frame(stream, sink):
    """Read and validate one request frame, streaming body bytes into ``sink``.

    ``stream`` and ``sink`` must be binary file-like objects. This function
    never accepts a path and does not close either object. On a truncated body,
    the caller must discard the partial sink contents. Bytes after this exact
    frame are left unread as the start of the next frame.
    """
    header = bytearray()
    while len(header) < MAX_HEADER_BYTES:
        chunk = stream.read(1)
        if not chunk:
            raise ProtocolError("truncated frame header")
        if not isinstance(chunk, bytes):
            raise ProtocolError("frame stream must be binary")
        header.extend(chunk)
        if chunk == b"\n":
            break
    else:
        raise ProtocolError("request header exceeds maximum size")
    request = parse_request_line(bytes(header))
    _read_exactly(stream, request["payload_bytes"], sink)
    return request


def build_response(request_id, *, result=_MISSING, error=_MISSING, payload=b""):
    """Build one response frame with a bounded optional opaque byte payload."""
    if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
        raise ProtocolError("invalid request id")
    if (result is _MISSING) == (error is _MISSING):
        raise ProtocolError("provide exactly one of result or error")
    if not isinstance(payload, bytes) or len(payload) > MAX_RESPONSE_BODY_BYTES:
        raise ProtocolError("invalid response payload")
    if error is not _MISSING:
        if payload:
            raise ProtocolError("error response cannot contain a payload")
        if (not isinstance(error, dict) or set(error) != {"code", "message"} or
                not isinstance(error["code"], str) or not _IDENTIFIER.fullmatch(error["code"]) or
                not isinstance(error["message"], str) or not error["message"] or
                len(error["message"].encode("utf-8")) > 1024 or
                any(ord(char) < 0x20 or ord(char) == 0x7f for char in error["message"])):
            raise ProtocolError("invalid error object")
    response = {"version": PROTOCOL_VERSION, "id": request_id, "ok": True,
                "payload_bytes": len(payload), "result": result} if error is _MISSING else {
                    "version": PROTOCOL_VERSION, "id": request_id, "ok": False,
                    "payload_bytes": 0, "error": error}
    try:
        encoded = (json.dumps(response, ensure_ascii=False, separators=(",", ":"),
                              allow_nan=False) + "\n").encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError) as exc:
        raise ProtocolError("response is not JSON serializable") from exc
    if len(encoded) > MAX_HEADER_BYTES:
        raise ProtocolError("response header exceeds maximum size")
    return encoded + payload
