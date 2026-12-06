# Publication and release checklist

This checklist does not authorize publication. Public source availability is not a support or security guarantee.
See [current readiness](../status.md) and [security boundaries](../architecture.md).

## Before making the repository public

- [x] The project owner selected **Apache License 2.0**. The canonical text is in `LICENSE`, linked from the
  README and included in generated delivery packages.
- [ ] Confirm rights to publish the source and review third-party licensing/attribution requirements separately;
  the project license does not replace licenses for applications and dependencies used in agent images.
  Review [third-party notices](../../THIRD_PARTY_NOTICES.md) and complete the artifact-specific
  dependency, notice and source-availability review before distributing built images or image caches.
- [ ] Confirm publication rights and provenance for the banner, concept image and other artwork.
- [ ] Decide whether to publish a security contact and reporting process. Add a `SECURITY.md` only with an
  owner-approved contact and response expectations; do not invent a private contact address or promise a
  response time. Until then, do not imply that a coordinated disclosure channel exists.
- [ ] Review the full Git history as well as the complete tracked tree and staged diff for private paths, credentials, certificates/private
  keys, personal information, and accidentally committed runtime data. Avoid pasting suspected secret contents
  into issue reports; identify affected file paths and use a private channel if needed.
- [ ] Check documentation, examples, and image recipes for outdated claims and third-party attribution. Confirm
  that pinned third-party downloads and their terms are understood before advertising a finished product.
- [ ] Keep packaging output out of source control. `.gitignore` excludes `/dist/`; packaging generates
  `dist/crowsl-VERSION/`, `dist/crowsl-VERSION.zip`, and a `.sha256` checksum alongside the archive.
  The ZIP contains the package files directly at its root, without a versioned wrapper folder.
  The default build also generates the directly installable `crowsl-VERSION-test` folder, ZIP,
  and checksum. Use `python3 scripts/package.py --standard-only` to build just the standard
  edition. The test edition adds the allowlisted test tools and fixtures
  to the same distribution, with a separate `TEST-SHA256SUMS` for those extra files.
  After a successful build, the output directory keeps the version just built and the four highest
  other versions of intact packages. Both editions, their ZIPs, and their checksums count together.
  Modified or unverifiable artifacts are kept and reported during rotation.

## Build and validate a release candidate

1. Follow [CONTRIBUTING.md](../../CONTRIBUTING.md) to test and package the exact candidate commit.
2. Execute and record applicable target checks: Windows provisioning/certificates, WSL restart,
   rootless Podman/Quadlets, actual builds and provider workflows, Windows browser forwarding and
   external exposure, data persistence and supported-release upgrades. Use the
   [WSL acceptance runner](validation/wsl-acceptance.md) and the
   [browser acceptance procedure](validation/browser-images.md).
3. Review `docs/status.md` against the evidence. Keep unexecuted checks explicit. Pi WebUI's
   offline WSL results do not validate its online workflow. Paperclip remains experimental
   without relevant end-to-end results. Do not promote profiles to checked based on mocks or
   curl alone; use `config/network/validation.json` for actual provider evidence.
4. Review the generated directories, archives and checksums. The standard distribution includes
   public user documentation and required image instructions. Check the test edition additions
   against `tests/package-manifest.txt`. Keep local configs, credentials, test reports, VM exports
   and caches out of the release artifacts. Check documentation links and third-party attribution.
5. Obtain the owner's release decision. Preserve an immutable tag and archive/checksum for every
   published version. The first published release establishes the compatibility baseline; unpublished
   candidates carry no backward-compatibility guarantee. Never overwrite published
   artifacts or move their tags. Follow the [upgrade policy](../upgrades.md).

## GitHub setup

- Use issues for actionable defects and pull requests for focused changes. Never request credentials,
  private certificates, tokens or sensitive workspace data in public reports.
- Enable secret scanning/push protection and private vulnerability reporting where available; document
  the reporting channel actually configured. Do not invent a contact or response-time commitment.
- Add CI for `bash tests/run.sh` and `python3 scripts/package.py`. Keep real Windows/WSL/Podman
  mutation tests opt-in and separate from untrusted pull requests.
- Use read-only default CI permissions, pin third-party actions and do not expose release secrets to forks.
- Publish generated archives/checksums as release assets, not tracked source. Label alpha releases
  appropriately and link their precise validation status.
