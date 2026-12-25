# External Git access

CroWSL's per-instance access broker is **experimental**. Public GitHub fetch and authenticated
private GitHub fetch/push have been exercised from disposable CroWSL Pi instances using rebuilt
image clients. Gitea still needs end-to-end validation. Review the limits below before use.

The design is opt-in and separate from the instance's network profile. Access is disabled
until you explicitly save and apply grants. Ordinary starts and upgrades do not add grants.
Offline instances cannot use external access. Access must not be used to bypass an offline
network profile.

## Set up the worker image

Before enabling Git access, build the isolated worker image explicitly:

```bash
crowsl access setup
```

Setup uses rootless Podman to build the pinned worker image with the managed Linux CA bundle,
then records its local image ID privately under `$XDG_CONFIG_HOME/crowsl/` (or
`~/.config/crowsl/`). Applying grants checks that the fixed local tag matches the record;
the broker runs the recorded immutable ID. Run setup again after changing the worker source,
then restart an instance to use the rebuilt worker.

## Configure exact grants

Access grants require an online restricted network profile; `offline` and `unrestricted`
instances are not eligible. Configure a named HTTPS repository and exact branch:

```bash
crowsl access configure dev \
  --target origin \
  --url https://github.com/acme/widget.git \
  --branch main \
  --fetch
```

Add `--push` only when that target and branch should also be pushable. The branch is stored
as an exact `refs/heads/...` ref. Wildcards and tag refs are not supported. Each operation
is granted separately. The repository URL must be an HTTPS URL with a DNS hostname, the
default HTTPS port (443), and a repository path; credentials and URL query strings are not
accepted in the URL. The worker does not follow HTTP redirects, so use the canonical URL.
Gitea instances on other ports or requiring redirects are not supported by this implementation.

`configure` saves intent without changing active policy. If a configured policy already
exists, CroWSL asks before replacing all its saved grants. In scripts, pass `--yes` to
confirm replacement. To add a grant while preserving the other configured targets and
branches, use `grant`:

```bash
crowsl access grant dev \
  --target origin \
  --url https://github.com/acme/widget.git \
  --branch release \
  --fetch --push
```

At least one operation is required. The exact target URL must match any existing URL for
that target; use `configure` when intentionally replacing all saved grants. `grant` changes
configured intent only, so apply it separately. The read, merge, and write use the same
per-instance lock as other access state changes, preserving concurrent grants.

Inspect saved and active policy separately:

```bash
crowsl access show dev
crowsl access apply dev
```

`apply` compiles the saved policy using the instance's current trusted network profile.
Applying access to a running instance may ask whether to restart it to mount the endpoint.
Answering no leaves the applied policy saved and prints the restart command; it does not
restart the instance implicitly. A stopped instance is not started by applying grants.

To revoke grants:

```bash
crowsl access disable dev
```

This replaces configured grants with an empty disabled policy and applies it immediately.
New requests to an existing endpoint are denied against the new policy; an operation already
in progress may finish. If the instance is
running, restart it to remove the endpoint mount. Disable does not restart or start the
instance, and it keeps saved credentials.

## Credential files

Credentials are stored on the WSL side under
`$XDG_CONFIG_HOME/crowsl/access/credentials/` (or `~/.config/crowsl/access/credentials/`).
The files contain the username and token as private local JSON files, with user-only file
and directory permissions. They are not encrypted by CroWSL. Do not place tokens in a URL,
shell command history or shared workspace.

Each operation's isolated worker can read its temporary credential file. The relay restricts
the destination host, but cannot inspect encrypted repository paths. A compromised worker
could therefore use the credential for other repositories allowed by that credential on the
same host. Use a provider token scoped to only the repositories and permissions needed.

Credentials are shared by target name across instances. Deleting an instance removes its
access grants but keeps shared credentials; remove a credential explicitly when no longer needed.

Set a credential for the exact target URL used in the policy. The current broker requires a
credential record even for a public repository. CroWSL prompts for the token without echoing it:

```bash
crowsl access credential set origin \
  --url https://github.com/acme/widget.git \
  --username YOUR_USERNAME
crowsl access credential list
crowsl access credential remove origin
```

The list command prints target names only. Credentials are bound to the exact configured
URL. Authenticated private GitHub fetch/push was verified on 2026-12-25 in the disposable
`crowsl-git-poc-296fd415` distro at host source commit `4214af6`, using a uniquely tagged
derived Pi image and an exact temporary branch that was removed after verification. This does
not validate provider login or other repository hosts.

## Git client behavior and limits

Pi images provide an experimental `crowsl-access` client for these operations:

```bash
crowsl-access fetch origin refs/heads/main
crowsl-access push origin refs/heads/main --expected-old OBJECT_ID
```

Each request must match an explicitly granted operation, target and exact branch ref.
Fetch imports into `refs/crowsl/incoming/TARGET/BRANCH` so you can inspect
the fetched branch before merging it yourself. Push is limited to the exact granted branch.
The client sends a Git bundle through a dedicated per-instance Unix socket and limits a
bundle payload to **2 MiB**. Large bundle history can exceed that limit. The client does
not provide a general shell, arbitrary HTTP request, filesystem access or reusable network
tunnel.

For an existing remote branch, supply its expected current object ID with `--expected-old`;
without it, push requires that the branch does not yet exist. Push uses Git's normal
non-fast-forward protection; the expected-old preflight is not an atomic compare-and-swap.
The host worker uses a temporary private repository and has no per-request total disk quota.

See [network access](network.md) for network profiles and [architecture](architecture.md)
for CroWSL's isolation boundaries.
