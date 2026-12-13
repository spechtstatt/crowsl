# Publication and release checklist

This checklist does not authorize publication. Public source availability is not a support or security guarantee.
See [current readiness](../status.md) and [security boundaries](../architecture.md).

## Versioning policy

CroWSL uses Semantic Versioning. While versions start with `0`, patch releases contain
backward-compatible fixes and small improvements; minor releases may add compatible features
or introduce breaking changes. Before publishing, call out any breaking changes prominently
in the release notes, including their impact and required user actions. This policy applies
going forward and does not assert that earlier releases followed it.

From `1.0.0` onward, patch releases contain backward-compatible fixes, minor releases add
backward-compatible functionality, and major releases signal incompatible changes. Removing
or incompatibly changing a supported CLI command, configuration format, or documented behavior
is breaking when users must act or can no longer rely on that behavior. A migration does not
automatically make a change compatible. A version bump never authorizes destructive changes or
silently expands network policy.

Persisted-state migration steps are grouped by the release that introduced them and run in
order when needed. The installed version alone does not establish that a migration completed;
see the [upgrade policy](../upgrades.md) for state preservation and reconciliation.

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

## Manual GitHub release workflow

The **Release** workflow reads `VERSION` from the exact `main` commit selected when the run starts.
There is no version input and no automatic increment or source commit. Merge a version bump through
an ordinary PR first. Only `spechtstatt` may start or rerun a release; runs on other refs are skipped.

1. Open **Actions → Release → Run workflow**, selecting `main`.
2. The workflow rejects an existing `vVERSION` tag or release, runs `bash tests/run.sh`, and builds
   the standard ZIP and checksum. The local test edition is not included in release assets. Inspect
   test logs (including skips), the commit SHA in the run summary and the `release-candidate`
   artifact. Passing host-safe CI is not target acceptance.
3. The publish job waits for the protected **release** environment. As `spechtstatt`, choose
   **Review deployments → Approve and deploy** only after reviewing the candidate and target evidence.
4. After approval, it checks availability again, verifies the downloaded checksums and creates a new
   tag at the tested commit, then uploads assets to a draft before publishing a **normal GitHub release labeled alpha**. The GitHub prerelease flag stays off,
   and publication marks it as latest so `/releases/latest` selects it. The alpha label still describes
   product maturity; publication does not establish target validation.
   Moving `main` during the approval wait does not change the selected commit or candidate assets.

Repository configuration (not encoded by workflow YAML): the `release` environment must require
`spechtstatt` as its sole reviewer, allow self-review for this solo-maintainer workflow, disallow
administrator bypass and permit only the `main` branch (not tags). The publish job uses the ephemeral
`GITHUB_TOKEN` with `contents: write`; no personal access token or repository secret is required.
The `protect-release-tags` ruleset blocks updates and deletions of `v*` tags without bypasses;
creation remains available to the owner and the approved publishing job. Keep write access limited to the owner: an environment gate protects jobs that reference it, not every
possible API client or workflow. Reassess release authorization before granting collaborators write access.

Release runs share a concurrency group, including the approval wait. GitHub may replace a pending run
with a newer one; it does not cancel an in-progress publish. No existing tag, release or asset is overwritten.
If publication fails after tag creation, the tag (and possibly a draft release) remains intentionally;
a normal rerun refuses that version. Inspect the failed run and recover manually rather than deleting or
retargeting published references. Candidate artifacts expire after seven days; reject an expired pending
run and start a fresh run if it has not created a tag. Do not approve stale candidates blindly.

Release notes currently identify the commit, assets and validation limits. A maintained changelog is a
separate development change; this workflow does not invent changelog entries or use AI during publication.
