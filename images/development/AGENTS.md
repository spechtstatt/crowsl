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
