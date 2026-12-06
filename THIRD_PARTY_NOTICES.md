# Third-party software notices

CroWSL is licensed under [Apache-2.0](LICENSE). The following independent projects are
used to build the bundled agent images and remain under their own licenses. The CroWSL
source and delivery ZIP contain image recipes and a lockfile; these recipes download
the applications and their dependencies when an image is built.

| Component | Use | Upstream license |
| --- | --- | --- |
| [Pi](https://github.com/earendil-works/pi/tree/v1.5.2) | Pi Terminal and Paperclip; Pi WebUI uses its own bundled Pi | [MIT](https://github.com/earendil-works/pi/blob/v1.5.2/LICENSE), Copyright (c) 2025 Mario Zechner |
| [Pi Web](https://github.com/agegr/pi-web/tree/v0.21.0) | Browser application | [MIT](https://github.com/agegr/pi-web/blob/v0.21.0/LICENSE), Copyright (c) 2026 agegr |
| [Paperclip](https://github.com/paperclipai/paperclip/tree/v2026.1106.0) | Experimental browser application | [MIT](https://github.com/paperclipai/paperclip/blob/v2026.1106.0/LICENSE), Copyright (c) 2025 Paperclip AI |
| [uv](https://github.com/astral-sh/uv/tree/0.13.9) | Python development tooling | [Apache-2.0 or MIT](https://github.com/astral-sh/uv/blob/0.13.9/README.md#license) |
| [Node.js container image](https://github.com/nodejs/docker-node) and Debian packages | Base image and system tools | Multiple licenses; consult the image and installed packages |

The [image guide](docs/images.md) describes the pinned inputs and their versions. The
[Pi Web lockfile](images/pi-web/package-lock.json) records its npm dependency versions and
declared licenses; it includes platform-dependent packages that may not be installed in a
particular image. Other npm, Python, Debian and prebuilt Paperclip dependencies have their own
licenses and notices. This table is an overview, not a complete inventory or a substitute for
the license texts and notices accompanying those dependencies.

Before distributing a built image or image cache, review the actual artifacts and their complete
dependency notices, source-availability and other license obligations for each architecture.
In particular, the Pi Web lockfile includes LGPL-3.0-or-later, MPL-2.0 and CC-BY-4.0 declarations.
Confirm what is present in the built image and preserve or supply all applicable notices and
corresponding source or other required materials. This review has not yet been completed for
the built images or the Paperclip prebuilt dependency tree.
