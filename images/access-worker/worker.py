"""Fixed Git worker: argv request is accepted only from the trusted broker pipe."""
import json
import os
import re
import socket
import socketserver
import subprocess
import sys
import threading
from urllib.parse import urlsplit

RELAY = "/run/crowsl/relay.sock"
STAGING_REF = re.compile(r"refs/crowsl/remote-staging/[a-f0-9]{32}\Z")
OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


def valid_ref(value):
    if not isinstance(value, str):
        return False
    if STAGING_REF.fullmatch(value):
        return True
    if not value.startswith("refs/heads/"):
        return False
    try:
        checked = subprocess.run(["git", "check-ref-format", value],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return checked.returncode == 0


def valid_request(args, target):
    if not isinstance(args, list) or not args or not all(isinstance(x, str) for x in args):
        return False
    command = args[0]
    if command == "rev-parse":
        return args == ["rev-parse", "--is-bare-repository"]
    if command == "for-each-ref":
        return len(args) == 3 and args[1] == "--format=%(refname) %(objectname)" and valid_ref(args[2])
    if command == "fetch":
        if not (len(args) == 6 and args[1:4] == ["--no-tags", "--no-recurse-submodules", "--no-write-fetch-head"]
                and args[4] == target and args[5].count(":") == 1):
            return False
        source, destination = args[5].split(":", 1)
        return valid_ref(source) and valid_ref(destination)
    if command == "cat-file":
        return len(args) == 3 and args[1] == "-e" and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\^\{commit\}", args[2]) is not None
    if command == "merge-base":
        return len(args) == 4 and args[1] == "--is-ancestor" and OID.fullmatch(args[2]) and OID.fullmatch(args[3])
    if command == "update-ref":
        return ((len(args) == 4 and valid_ref(args[1]) and OID.fullmatch(args[2]) and OID.fullmatch(args[3]))
                or (len(args) == 3 and args[1] == "-d" and STAGING_REF.fullmatch(args[2])))
    if command == "ls-remote":
        return len(args) == 4 and args[1] == "--heads" and args[2] == target and valid_ref(args[3])
    if command == "push":
        if not (len(args) == 5 and args[1:3] == ["--no-verify", "--porcelain"] and args[3] == target
                and args[4].count(":") == 1):
            return False
        source, destination = args[4].split(":", 1)
        return valid_ref(source) and source == destination
    return False

class Proxy(socketserver.BaseRequestHandler):
    def handle(self):
        data = bytearray()
        while b"\r\n\r\n" not in data and len(data) < 4096:
            part = self.request.recv(1)
            if not part:
                return
            data.extend(part)
        line = bytes(data).split(b"\r\n", 1)[0].decode("ascii", "strict").split()
        if len(line) != 3 or line[0] != "CONNECT" or not line[1].endswith(":443"):
            return
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            upstream.connect(RELAY)
            upstream.sendall((line[1] + "\n").encode("ascii"))
            if upstream.recv(16) != b"OK\n":
                return
            self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            peers = [self.request, upstream]
            while peers:
                ready, _, _ = __import__("select").select(peers, [], [], 30)
                if not ready:
                    return
                for src in ready:
                    chunk = src.recv(65536)
                    if not chunk:
                        peers.remove(src)
                        continue
                    (upstream if src is self.request else self.request).sendall(chunk)
        finally:
            upstream.close()


def main():
    request = json.load(sys.stdin)
    args = request.get("args") if isinstance(request, dict) else None
    if not isinstance(args, list) or not args or not all(isinstance(x, str) for x in args):
        return 2
    try:
        with open("/credential/credentials.json", encoding="utf-8") as stream:
            credentials = json.load(stream)
    except Exception:
        return 2
    target = "https://" + credentials.get("host", "") + "/" + credentials.get("path", "")
    command = args[0]
    if not valid_request(args, target):
        return 2
    url = next((x for x in args if x.startswith("https://")), None)
    proxy = None
    thread = None
    env = {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "LANG": "C", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
           "SSL_CERT_FILE": "/run/crowsl/ca.crt", "GIT_SSL_CAINFO": "/run/crowsl/ca.crt"}
    if url:
        if not os.path.exists(RELAY):
            return 2
        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Proxy)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        env["GIT_PROXY"] = f"http://127.0.0.1:{server.server_address[1]}"
        proxy = server
    command = ["git", "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=",
               "-c", "credential.helper=/credential/helper", "-c", "credential.useHttpPath=true",
               "-c", "http.followRedirects=false", "-c", "http.sslVerify=true",
               "-c", "http.extraHeader=", "-c", "protocol.allow=never",
               "-c", "protocol.https.allow=always"]
    if url:
        command += ["-c", f"http.proxy={env['GIT_PROXY']}"]
    command += ["--git-dir=/broker-repo", *args]
    try:
        result = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=120, check=False)
        if len(result.stdout) > 16384:
            return 3
        sys.stdout.buffer.write(result.stdout)
        return result.returncode
    finally:
        if proxy:
            proxy.shutdown()
            proxy.server_close()

if __name__ == "__main__":
    raise SystemExit(main())
