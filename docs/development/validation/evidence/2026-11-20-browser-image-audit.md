# Browser-image source and metadata audit — 2026-11-20

> Historical evidence, not current operating instructions. This records the audit described
> in the former browser-image validation document; it was not rerun during documentation cleanup.
> CroWSL checkout commit was not recorded by that audit, so this is not release acceptance evidence.
> Use the [current acceptance procedure](../browser-images.md) for new validation.

## Audit scope (2026-11-20)

This is a source/metadata audit of the **pinned** versions, not a successful image build or
application run. No Podman, systemd, Windows/WSL, provider login or paid API request was run.
Downloaded upstream source was inspected outside the repository; it is not installed application code.

### Inputs and build chain

- The Docker Registry manifest digest for Node `24.11.1-trixie-slim` matches the Pi recipe.
  Its manifest index includes Linux amd64 and arm64.
- The Pi `1.5.2` npm metadata requires Node >=22.19.0 and depends on Pi AI `1.5.2`;
  the selected Node version meets that declared requirement. This is not RPC compatibility evidence.
- Pi-Web `v1.21.2`'s Linux archive hashes match its GitHub release asset metadata for both
  amd64 and arm64. Its [CLI](https://github.com/Epsilondelta-ai/pi-web/blob/v1.21.2/cmd/pi-web/cli.go)
  accepts the configured host/port. Its backend invokes `pi --mode rpc`; its
  [OAuth helper](https://github.com/Epsilondelta-ai/pi-web/blob/v1.21.2/internal/piweb/backend/auth/oauth.go)
  searches the global npm installation path used by our Pi base. The helper also supports manual
  code/redirect-URL input. Provider-specific login and streaming still require testing.
- Live GHCR metadata for Paperclip `2026.1106.0` resolves to multi-architecture index
  `sha256:d6584f05cf57a4b26c117eb083725f18c1fe69ddafa7d16c9f8cce83f6fa17da`, now pinned in the recipe.
  It includes Linux amd64 (`sha256:12ae7579165cbf11d8db71ef69cf01ff48660383e78541b6b2eba38939fa30c9`)
  and arm64 (`sha256:56c46187cdba76818a14ffce3de8524b0a71a14f7fcceaeaacae93d0c7784847`) manifests.
  The amd64 configuration labels and build environment identify release `2026.1106.0`, commit
  `d69631b01b9c658f80bf8bed389863dce82643e1`. Its history identifies Debian trixie and Node `24.22.2`.
  The [pinned upstream Dockerfile](https://github.com/paperclipai/paperclip/blob/v2026.1106.0/Dockerfile)
  and registry history agree on `/app` and `/opt/paperclip-runner` artifact placement.
  This verifies registry metadata, not image signatures, downloaded filesystem contents or execution.
- The recipe now imports the complete `/app` tree and `/opt/paperclip-runner` from that prebuilt
  image instead of compiling Paperclip locally. Retaining database dependencies, UI output, vendored
  Runner, provider pack and transport archives is intentional; do not copy only `index.mjs`.
  The upstream global agent CLIs and startup script are not copied into the Pi-based final image.
- Remote sandbox/controller compositions remain outside this integration's tested scope, even though
  the upstream provider pack is now present. No container-control sockets or generic tunnels are added.
- Pi npm transitives and OS repositories still prevent a fully reproducible overall image build.
  Build-time readability/syntax checks do not prove application/native-code execution.

### Paperclip adapter readiness

The final runtime now extends the Pi base, adding Paperclip to the bundled Pi CLI and sandbox
tooling. A separate stage supplies prebuilt Paperclip artifacts only. Other agent CLIs are not bundled.
These are the pinned local adapters' default commands, not a claim that every Paperclip execution
mode uses the same path:

| Local adapter | Default executable | Installed explicitly by our recipe? |
| --- | --- | --- |
| Pi | `pi` | Yes, inherited from the Pi base (default `1.5.2`); execution unverified |
| Claude | `claude` | No |
| Codex | `codex` | No |
| Gemini | `gemini` | No |
| OpenCode | `opencode` | No |
| Kimi | `kimi` | No |
| Grok | `grok` | No |
| Cursor | `agent` | No |
| Process | Configured command, e.g. `node` or `bash` | Node/Bash available; execution unverified |

Source: [pinned adapter implementations](https://github.com/paperclipai/paperclip/tree/v2026.1106.0/packages/adapters)
and [Process adapter](https://github.com/paperclipai/paperclip/blob/v2026.1106.0/server/src/adapters/process/execute.ts).
An adapter appearing in the UI is not proof that its command, authentication or provider connection works.

In particular, [Paperclip's Pi adapter](https://github.com/paperclipai/paperclip/blob/v2026.1106.0/packages/adapters/pi-local/src/index.ts)
names Pi `0.74.0` in its sandbox install command, while our shared Pi base defaults to `1.5.2`.
Do not assume those combinations are interchangeable. Upstream adapter paths can attempt runtime
installation; do not rely on that as CroWSL setup. Global npm locations are not writable by the runtime
user, and restricted networking does not implicitly allow package registries. Pi is installed at
image-build time by the shared base; its auth/settings/sessions live in `/paperclip/.pi` under the
existing persistent Paperclip volume. Additional local agents need explicit build-time installation
and their own execution/proxy/auth tests.
No extra destinations or privileges were enabled by this audit.

### Host-safe regression coverage

- Lock-directory/open/acquisition failures abort image operations before Podman is invoked.
- A failed image build cannot report ready even when the Bash helper is used in a conditional;
  a failed Pi base build aborts either browser variant before its build starts.
- Pi-Web and Paperclip build their base first using the same UID/GID and CA-secret inputs;
  tests verify Paperclip inherits Pi without duplicating runtime user/proxy/trust setup, pins the
  prebuilt release digest, imports both artifact trees, and contains no source-build commands.
- Both browser variants generate isolated offline/restricted Quadlets with the correct persistent
  volume, fixed application port, independently selected host port and supervised command.
- Offline entrypoint application exit status, invalid UI ports and TERM delivery to the application
  and its descendants are exercised without creating host `/run` resources.
- Existing UI tests exercise fixed Unix-socket HTTP/WebSocket byte transport using fixtures.
