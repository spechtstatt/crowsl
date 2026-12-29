# External tool access

CroWSL's WSL-side access service is **experimental**. Git and bounded REST requests run in one
shared service against a named target saved for the selected instance. No token crosses the
instance socket. Live GitHub and Gitea provider behavior still needs end-to-end validation.

The design is opt-in and separate from the instance's network profile. Access is disabled
until you explicitly save and apply grants. Ordinary starts and upgrades do not add grants.
Offline instances cannot use external access. Access must not be used to bypass an offline
network profile.

## Configure access

No worker image build is required. Applying a grant enables the per-instance endpoint when the
instance next starts. The user service runs as the WSL user and uses a clean temporary Git
metadata directory for remote operations. The temporary directory shares the selected checkout's
object store; fetched Git packs and an incoming ref are promoted into that checkout. Repository
hooks and repository Git configuration are not used by the credentialed remote operation.

## Configure Git access

Access grants require an online restricted network profile; `offline` and `unrestricted`
instances are not eligible. Configure a named HTTPS repository and choose which Git operations
the service may perform against it:

```bash
crowsl access configure dev \
  --tool git \
  --target origin \
  --url https://github.com/acme/widget.git \
  --fetch
```

Add `--push` only when the target should also be pushable. CroWSL does not grant individual
branches or repositories within the configured URL; the provider token's permissions decide
which refs and repository actions succeed. The service accepts exact `refs/heads/...` refs per
request and rejects tags. The repository URL must be an HTTPS URL with a DNS hostname, the
default HTTPS port (443), and a repository path; credentials and URL query strings are not
accepted in the URL. The worker does not follow HTTP redirects, so use the canonical URL.
Gitea instances on other ports or requiring redirects are not supported by this implementation.

`configure` saves intent without changing active policy. If a configured policy already
exists, CroWSL asks before replacing all its saved grants. In scripts, pass `--yes` to
confirm replacement. To add a grant while preserving the other configured targets and
operations, use `grant`:

```bash
crowsl access grant dev --tool git \
  --target origin \
  --url https://github.com/acme/widget.git \
  --fetch --push
```

At least one Git operation is required. The exact target URL must match any existing URL for
that target; use `configure` when intentionally replacing all saved grants. `grant` changes
configured intent only, so apply it separately. The read, merge, and write use the same
per-instance lock as other access state changes, preserving concurrent grants.

## Configure REST access

Use the REST tool for an HTTPS API base URL. CroWSL adds the saved token as a Bearer
authorization value and accepts only `GET`, `POST`, `PUT`, `PATCH` and `DELETE`. The caller
chooses a relative path under the configured base and may send a request body up to 64 KiB;
responses are capped at 256 KiB. CroWSL does not accept caller-supplied headers, follow
redirects, or allow the request to select another host. Provider response content is untrusted.

```bash
crowsl access grant dev --tool rest \
  --target github-api \
  --url https://api.github.com
crowsl access credential set github-api \
  --url https://api.github.com \
  --username YOUR_USERNAME
crowsl access apply dev
crowsl-access rest github-api GET repos/acme/widget
```

REST access lets the instance invoke any endpoint that the configured token permits. CroWSL
does not add repository or branch rules on top of provider permissions. This first REST client
uses Bearer authentication; providers that require a different token scheme need an explicit
follow-up. GitHub and Gitea endpoint schemas and authentication behavior are not assumed to be
identical, and live provider checks remain separate from mock transport tests.

Previously saved branch-scoped policies are not widened automatically. Reconfigure and apply
them explicitly to adopt target-level tool permissions; credentials remain stored.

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

The WSL-side service reads the token from the private credential store only after policy
authorization. Git uses a temporary helper for the configured HTTPS host and repository path;
REST requests receive a Bearer authorization header inside the WSL-side service. The service
runs as the WSL user, so the WSL user's account is the trust
boundary; use a dedicated WSL distribution and a provider token scoped to the needed repository
and permissions.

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
URL. Earlier experimental Podman-worker evidence does not validate this shared workspace
service. It still needs an end-to-end GitHub/Gitea fetch and push test in a disposable WSL
distribution.

## Git client behavior and limits

Pi images provide an experimental `crowsl-access` client for these operations:

```bash
crowsl-access fetch origin refs/heads/main
crowsl-access push origin refs/heads/main --expected-old OBJECT_ID
```

Each request must match an explicitly granted operation and target. The request names one exact
branch ref; CroWSL does not maintain a separate branch access list. REST requests are limited
to the configured API base and bounded request/response sizes described above.
Fetch imports into `refs/crowsl/incoming/TARGET/BRANCH` so you can inspect
the fetched branch before merging it yourself. Push uses the target token's provider permissions.
The client sends metadata only through a dedicated per-instance Unix socket. The service reads
and updates the saved workspace directly, so large repository history does not have a socket
bundle-size ceiling. REST paths are relative to the configured API base. The client does not
provide a general shell, arbitrary URL selection, filesystem path selection or reusable network
tunnel.

After updating CroWSL, rebuild the Pi image so its bundled access client uses protocol version 3;
existing images do not contain the REST client.

For an existing remote branch, supply its expected current object ID with `--expected-old`;
without it, push requires that the branch does not yet exist. Git's force-with-lease option
checks the expected remote value as part of the push. Git object parsing and network work run
as the WSL user, with time limits but no per-request total disk quota.

See [network access](network.md) for network profiles and [architecture](architecture.md)
for CroWSL's isolation boundaries.
