# CroWSL development environment

This is a restricted, non-root Debian development container, not the Ubuntu WSL host.
Before installing project tools, read `/usr/local/share/crowsl/development.md`.
Install SDKs under the preconfigured `/opt/crowsl-dev` prefix, which is persistent per instance.
Do not use sudo, modify system packages, disable certificate validation, or bypass the proxy.
Use existing native build tools; install language SDKs and project packages as the current user.
After installing a JDK, run `crowsl-java-trust`; rerun it if the managed CA bundle changes.
Report unsupported system dependencies rather than trying to grant yourself host access.
