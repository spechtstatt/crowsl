# CroWSL documentation

Start with the [quickstart](../README.md#quickstart). CroWSL is alpha software;
read [current readiness](status.md) before relying on an installation or integration.

## Setup and everyday use

- [Windows provisioning](provisioning.md) — dedicated WSL setup and certificate repair.
- [Agent lifecycle](lifecycle.md) — setup, authentication, start/stop/shell and WSL shutdown.
- [Network access](network.md) — provider presets, custom domains and explicit policy application.
- [External Git access](access.md) — experimental per-instance grants, credential storage and current limitations.
- [Diagnostics](diagnostics.md) — health checks, request logs and bounded security observations.
- [Images and browser access](images.md) — builds, forwarding, image status and pruning.
- [Development inside an instance](../images/development/README.md) — persistent SDKs and restricted tooling.

## Operations and boundaries

- [Architecture and security](architecture.md) — responsibilities, storage and isolation limits.
- [Upgrades](upgrades.md) — preservation contract, file updates and conflict recovery.
- [Template preparation](templates.md) — scoped trust cleanup, not credential sanitization.

## Contributing

Contributor and maintainer guides live in the source repository, not delivery packages.
Start with [Contributing to CroWSL](https://github.com/spechtstatt/crowsl/blob/main/CONTRIBUTING.md)
for tests, packaging, implementation conventions, target validation and publication checks.
Repository-assistant instructions are separate from instructions shipped inside agent images.
