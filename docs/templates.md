# Template preparation

`crowsl [--yes] template clean [--dry-run] [--remove-corporate-trust]` is a
narrow template-capture helper, not a general scrubber or exporter. It never
removes instances, Podman volumes, user configuration, caches, session history,
workspaces, machine-id, or system journal. There are no tracked temporary
artifacts that this command owns today, so it reports that fact and removes
nothing by default. It reports **NOT CREDENTIAL-FREE** if CroWSL instance
configuration or persistent CroWSL volumes are present; the absence of those
is not a guarantee that other credentials are absent.

The command checks `podman ps` first and refuses mutations while containers are
active. `--dry-run` is read-only. With `--remove-corporate-trust`, it displays
only regular, non-symlink, SHA-256-fingerprint-named `*.crt` files directly
inside `/usr/local/share/ca-certificates/crowsl/`, the directory CroWSL owns.
It will not remove any other trust file (including a generic `host-ca.crt`) or
follow a symlink. Review this list and confirm removal of those exact files to run
`update-ca-certificates` and refresh CroWSL's managed agent bundle. Global `--yes`
answers the confirmation for scripts. Otherwise interactive removal defaults to No;
noninteractive removal fails safely. A trust removal does not
remove any app or instance state and is not equivalent to securely erasing a
template. Capturing a credential-free image still requires a separate manual
review and cleanup plan for user/provider credentials and all persistent data.

## Image and state review

Removing imported Linux root certificates does not sanitize arbitrary image layers or application state.
Before sharing a template, review custom images and all instance volumes/authentication state explicitly.
The cleanup command preserves them and cannot certify a template as sanitized. CroWSL's current recipes use
build secrets and a read-only runtime CA directory rather than embedding corporate trust.
