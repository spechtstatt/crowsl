#!/usr/bin/env python3
"""Optional live GitHub test for the access broker, client, and worker.

Run from a Linux/WSL checkout after ``crowsl access setup`` has installed and
recorded the isolated worker image. The test uses only the authorized private
``spechtstatt/tests`` repository and a new temporary branch. It creates its
own private broker state and disposable local repositories; it does not change
an installed instance's access policy or credentials.

The token is read without echo and supplied to the broker's credential callback
and GitHub API requests. The worker receives it in a temporary private credential
file, never in subprocess arguments or an environment variable. The script does not
print token-bearing errors. If cleanup cannot be verified, it prints the
temporary branch and expected commit ID for manual review.
"""

from __future__ import annotations

import getpass
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import uuid


ROOT = Path(__file__).resolve().parents[2]
NETWORK = ROOT / "network"
CLIENT_PATH = ROOT / "images" / "pi" / "crowsl-access-client.py"
REMOTE = "https://github.com/spechtstatt/tests.git"
API_REPO = "spechtstatt/tests"
TARGET = "origin"
INSTANCE = "accesslab"
PROFILE = "restricted"
WORKER_IMAGE = "localhost/crowsl-access-worker:0.1.0"

sys.path.insert(0, str(NETWORK))
import access_broker  # noqa: E402
import access_handler  # noqa: E402
import access_state  # noqa: E402


def run_git(*args, cwd: Path) -> str:
    result = subprocess.run(["git", "-C", str(cwd), *args],
                            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                                 "HOME": str(Path.home()), "LANG": "C",
                                 "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                                 "GIT_TERMINAL_PROMPT": "0"},
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, timeout=30,
                            check=False)
    if result.returncode:
        raise RuntimeError(f"Local Git operation failed: {args[0]}")
    return result.stdout.strip()


def github_request(token: str, method: str, branch: str):
    # GitHub uses the singular ``ref`` collection for reads but the plural
    # ``refs`` collection for deleting a named ref.
    collection = "ref" if method == "GET" else "refs"
    url = f"https://api.github.com/repos/{API_REPO}/git/{collection}/heads/{branch}"
    request = urllib.request.Request(
        url,
        method=method,
        headers={"Accept": "application/vnd.github+json",
                 "Authorization": f"Bearer {token}",
                 "User-Agent": "crowsl-access-integrated-lab",
                 "X-GitHub-Api-Version": "2022-11-28"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            data = response.read(64 * 1024 + 1)
            if len(data) > 64 * 1024:
                raise RuntimeError("GitHub API response exceeded the size limit")
            return response.status, json.loads(data) if data else {}
    except urllib.error.HTTPError as exc:
        # Do not expose server bodies or request headers; they can contain details
        # that should stay out of terminal logs.
        return exc.code, None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError("GitHub API request failed") from exc


def ref_oid(token: str, branch: str) -> str | None:
    status, data = github_request(token, "GET", branch)
    if status == 404:
        return None
    if status != 200 or not isinstance(data, dict):
        raise RuntimeError("GitHub could not verify the temporary branch")
    value = data.get("object", {}).get("sha") if isinstance(data.get("object"), dict) else None
    if not isinstance(value, str) or len(value) not in (40, 64) or any(c not in "0123456789abcdef" for c in value):
        raise RuntimeError("GitHub returned an invalid temporary branch ID")
    return value


def remove_remote_branch(token: str, branch: str, expected_oid: str) -> bool:
    """Delete only after two API reads both match the test commit exactly."""
    try:
        current = ref_oid(token, branch)
        if current is None:
            return True
        if current != expected_oid:
            return False
        if ref_oid(token, branch) != expected_oid:
            return False
        status, _ = github_request(token, "DELETE", branch)
        return status in (204, 404) and ref_oid(token, branch) is None
    except Exception:
        return False


def check_worker_image() -> str:
    if os.name != "posix" or not hasattr(__import__("socket"), "AF_UNIX"):
        raise RuntimeError("Run this lab inside Linux or WSL")
    if shutil.which("git") is None or shutil.which("podman") is None:
        raise RuntimeError("Git and Podman must be installed")
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    record = config_home / "crowsl" / "access-worker-image-id"
    try:
        info = record.stat(follow_symlinks=False)
        raw = record.read_text(encoding="ascii").strip()
    except OSError as exc:
        raise RuntimeError("Run crowsl access setup before this lab") from exc
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError("Access worker image record is not private")
    if len(raw) != 64 or any(char not in "0123456789abcdef" for char in raw):
        raise RuntimeError("Access worker image record is malformed")
    result = subprocess.run(["podman", "image", "inspect", "--format", "{{.Id}}", WORKER_IMAGE],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, timeout=15,
                            check=False)
    actual = result.stdout.strip().removeprefix("sha256:")
    if result.returncode or actual != raw:
        raise RuntimeError("Worker image differs from the recorded crowsl access setup image")
    return "sha256:" + raw


def create_repo(repo: Path, branch: str, *, dirty: bool = False) -> str:
    repo.mkdir(mode=0o700)
    subprocess.run(["git", "init", "--quiet", "--initial-branch", branch, str(repo)],
                   env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                        "HOME": str(Path.home()), "LANG": "C",
                        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                        "GIT_TERMINAL_PROMPT": "0"},
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=15, check=True)
    run_git("config", "user.name", "CroWSL access lab", cwd=repo)
    run_git("config", "user.email", "crowsl-access-lab@example.invalid", cwd=repo)
    marker = repo / "lab-fixture.txt"
    marker.write_text("Temporary CroWSL access integration fixture.\n", encoding="utf-8")
    run_git("add", "lab-fixture.txt", cwd=repo)
    run_git("commit", "--quiet", "-m", "Temporary CroWSL access integration fixture", cwd=repo)
    oid = run_git("rev-parse", "HEAD", cwd=repo)
    if dirty:
        marker.write_text("Preserve this uncommitted lab change.\n", encoding="utf-8")
        (repo / "untracked-lab-fixture.txt").write_text("Preserve this untracked file.\n", encoding="utf-8")
    return oid


def main() -> int:
    try:
        image_id = check_worker_image()
    except Exception as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2

    token = getpass.getpass("GitHub token for authorized private spechtstatt/tests (contents write): ")
    if not token:
        print("No token supplied.", file=sys.stderr)
        return 2

    branch = "crowsl-access-lab-" + uuid.uuid4().hex[:16]
    ref = "refs/heads/" + branch
    try:
        if ref_oid(token, branch) is not None:
            raise RuntimeError("Generated test branch already exists; start the lab again")
    except Exception:
        print("Cannot verify the test branch is unused; stopping before any Git push.", file=sys.stderr)
        return 2

    os.environ["CROWSL_ACCESS_WORKER_IMAGE_ID"] = image_id
    expected_oid = None
    push_attempted = False
    successful = False
    credentials = None
    server = None
    server_thread = None
    try:
        with tempfile.TemporaryDirectory(prefix="crowsl-access-lab-", dir="/dev/shm") as temp:
            root = Path(temp)
            os.chmod(root, 0o700)
            state_root = root / "state"
            runtime = root / "runtime"
            runtime.mkdir(mode=0o700)
            credentials = {"username": "x-access-token", "token": token}

            def credential_provider(_credential_root, target: str, target_url: str):
                if target != TARGET or target_url != REMOTE:
                    raise RuntimeError("Unexpected credential request")
                return credentials["username"], credentials["token"]

            state = access_state.AccessState(state_root)
            policy = {"version": 1, "instance": INSTANCE, "enabled": True,
                      "targets": {TARGET: REMOTE},
                      "operations": {"git.fetch": {TARGET: [ref]},
                                     "git.push": {TARGET: [ref]}}}
            state.configure(INSTANCE, policy)
            state.apply_configured(INSTANCE, trusted_network_profile=PROFILE)
            handler = access_handler.GitOperationHandler(
                credential_provider, credential_root=root / "credentials",
                temporary_root=root, timeout=60)
            trusted_profile = {"value": PROFILE}
            server = access_broker.AccessBroker(
                runtime, INSTANCE, state,
                lambda _instance: trusted_profile["value"], handler,
                client_timeout=90)
            socket_path = server.start()
            server_thread = threading.Thread(target=server.serve_forever, daemon=True)
            server_thread.start()

            spec = importlib.util.spec_from_file_location("crowsl_access_client_lab", CLIENT_PATH)
            if spec is None or spec.loader is None:
                raise RuntimeError("The source access client is unavailable")
            client = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(client)

            source = root / "source"
            expected_oid = create_repo(source, branch)
            push_attempted = True
            pushed_result = client.push(TARGET, ref, repo=source, socket_path=str(socket_path), timeout=90)
            if pushed_result["oid"] != expected_oid:
                raise RuntimeError("Broker push result did not match the source commit")
            print(f"PASS: broker and isolated worker pushed {ref} at {expected_oid}", flush=True)

            dirty = root / "dirty-worktree"
            dirty_head = create_repo(dirty, "work-in-progress", dirty=True)
            tracked_before = (dirty / "lab-fixture.txt").read_bytes()
            untracked_before = (dirty / "untracked-lab-fixture.txt").read_bytes()
            fetched_result = client.fetch(TARGET, ref, repo=dirty, socket_path=str(socket_path), timeout=90)
            incoming_ref = f"refs/crowsl/incoming/{TARGET}/{branch}"
            if (fetched_result["oid"] != expected_oid or fetched_result["incoming_ref"] != incoming_ref
                    or run_git("rev-parse", incoming_ref, cwd=dirty) != expected_oid
                    or run_git("rev-parse", "HEAD", cwd=dirty) != dirty_head
                    or (dirty / "lab-fixture.txt").read_bytes() != tracked_before
                    or (dirty / "untracked-lab-fixture.txt").read_bytes() != untracked_before):
                raise RuntimeError("Fetch changed the dirty worktree or returned the wrong commit")
            print("PASS: broker fetch added only its incoming ref and preserved dirty worktree files", flush=True)

            try:
                client.fetch(TARGET, "refs/heads/crowsl-access-lab-denied",
                             repo=dirty, socket_path=str(socket_path), timeout=15)
            except client.AccessClientError as exc:
                if 'access_denied' not in str(exc):
                    raise
                print("PASS: an ungranted branch request was denied", flush=True)
            else:
                raise RuntimeError("Broker accepted an ungranted branch request")

            trusted_profile["value"] = "offline"
            try:
                client.fetch(TARGET, ref, repo=dirty, socket_path=str(socket_path), timeout=15)
            except client.AccessClientError as exc:
                if 'access_denied' not in str(exc):
                    raise
                print("PASS: the endpoint denied requests under the offline trusted profile", flush=True)
            else:
                raise RuntimeError("Broker accepted a request under the offline profile")
            successful = True
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        if push_attempted and expected_oid:
            print(f"Remote branch cleanup will be attempted for {branch} at {expected_oid}.", file=sys.stderr)
    finally:
        if server is not None:
            server.close()
        if server_thread is not None:
            server_thread.join(timeout=2)
        # Drop our in-memory reference before the cleanup network request.
        credentials = None
        cleanup_ok = True
        if push_attempted and expected_oid is not None:
            cleanup_ok = remove_remote_branch(token, branch, expected_oid)
        token = ""
        if cleanup_ok:
            if push_attempted:
                print("PASS: temporary branch was absent or GitHub API verified the exact commit before deletion",
                      flush=True)
            return 0 if successful else 1
        print(f"CLEANUP REQUIRED: inspect {API_REPO}:{ref}; expected commit {expected_oid or 'unknown'}",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
