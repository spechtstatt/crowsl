# CroWSL development environment

This is a restricted, non-root Debian development container, not the Ubuntu WSL host.
Before installing project tools, read `/usr/local/share/crowsl/development.md`.
For a browser preview, run your development server bound to `127.0.0.1:4173` inside
the container. CroWSL prints the matching Windows-host URL at setup and start; open
that URL on the Windows host. It is local to that host and is not remotely exposed.
Install SDKs under the preconfigured `/opt/crowsl-dev` prefix, which is persistent per instance.
Do not use sudo, modify system packages, disable certificate validation, or bypass the proxy.
Use existing native build tools; install language SDKs and project packages as the current user.
After installing a JDK, run `crowsl-java-trust`; rerun it if the managed CA bundle changes.
Report unsupported system dependencies rather than trying to grant yourself host access.

CroWSL tool access is disabled unless the WSL user explicitly configures and applies grants for
this instance. Git access is granted per target and operation; provider token permissions decide
which repositories and branches succeed. Use `crowsl-access fetch TARGET refs/heads/BRANCH` to
fetch into `refs/crowsl/incoming/TARGET/BRANCH`, then review and merge it yourself. A push to an
existing branch requires `--expected-old OBJECT_ID`. Git objects stay in the shared workspace;
the client sends no bundle or credential. For a configured REST target, use
`crowsl-access rest TARGET METHOD RELATIVE_PATH` with an optional bounded JSON body file. REST
requests are limited to that target's API base and the token's provider permissions.
A missing socket means access is not available for this instance.
