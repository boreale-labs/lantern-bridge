<!--
SPDX-FileCopyrightText: 2026 JigSawFr
SPDX-License-Identifier: MIT
-->

# Releasing the bridge

A release is made of the Python package (sdist and wheel), its SBOM, and the
container image for `linux/amd64` and `linux/arm64`. Every file is built from
the tag, attested, listed in `SHA256SUMS` and attached to the GitHub release,
which is published only then: the repository's releases are immutable, so a
published one takes no new file and its tag no longer moves.

## How a release happens

1. `release-please.yml` keeps a `chore(main): release X.Y.Z` pull request up to
   date from the Conventional Commits (`CHANGELOG.md`, `src/lantern_bridge/_version.py`).
   A pull request's title becomes that commit: `pr-title.yml` checks it. Run by
   hand on another branch, or with *dry-run*, the workflow only says what it
   would do.
2. While it is open, a short summary for the people who run the bridge is
   written in `.github/release-notes/X.Y.Z.md` (its title gives the version)
   and merged before it: a `### ` heading, a sentence, and a few bullets on
   what they notice. `release.yml` puts it above the lists on the release page.
   Without the file, the page has the lists alone.
3. **Merging it is the decision to release** and belongs to the maintainer.
   It creates the `vX.Y.Z` tag and the GitHub release, as a draft.
4. `release-please.yml` starts `release.yml` from the tag:
   - `python`: `tools/release_build.sh` builds the sdist, the wheel and the
     CycloneDX SBOM of the locked environment, with the tools pinned by hash in
     `tools/release-requirements.txt`;
   - `image`: `publish-image.yml` (below) publishes
     `ghcr.io/boreale-labs/lantern-bridge:X.Y.Z`, then moves the names that
     follow it;
   - `attest`: SLSA build provenance of every file (Sigstore, through GitHub's
     attestations), the SBOM linked to the package, `SHA256SUMS`, the files
     attached to the draft, and the release published;
   - `pypi`: trusted publishing (no token), only when the repository variable
     `PUBLISH_TO_PYPI` is `true`.

If a run fails, the release stays a draft, which only maintainers see: use
*Re-run failed jobs*, or run `release.yml` by hand (*Use workflow from* the
tag, *publish* ticked for PyPI). Do not publish the draft by hand: it would be
locked without its files.

`release-check.yml` (part of `ci.yml`) builds the Python files twice, in two
folders, and fails if a byte differs; the SBOM is validated against the
CycloneDX schema; the amd64 image is built twice, with the commit's date as
`SOURCE_DATE_EPOCH`, and fails if its digest differs. A release cannot
surprise the CI.

The first release is `0.1.0` (`initial-version`). On release-please's pull
request, `release-check.yml` also requires every submodule (`sdk/` and
`library/boreale-site`) to be on a `vX.Y.Z` tag of its repository
(`.github/scripts/check_pins.sh`): `main` may follow a commit, a release may
not. The pull request stays red until then.

`release-gate.yml` posts the status `release-ready` on every pull request:
green on an ordinary one, pending on release-please's until the maintainer
adds the `release-ready` label, then the result of the same check.

## The container images

| Name | What it is | When it moves |
|---|---|---|
| `dev` | the last commit of `main` whose checks are green | at each merge that changes the image; it can break |
| `sha-<commit>` | that commit | never; deleted after 30 days, but the last ten |
| `X.Y.Z` | a release | never |
| `X.Y`, `X` (from 1.0) | the newest release of that line | at each release |
| `stable`, `latest` | the newest release | at each release; never a dev image, and absent before the first release |

`publish-image.yml` makes them all, called by `ci.yml` (`dev`) and by
`release.yml`: it builds each platform on a runner of its own architecture
without a cache, runs it, and scans both with Trivy (from its image, pinned by
digest, in a job with no token): a fixed high or critical vulnerability, or a
secret, stops there. Those same bytes are then pushed by digest, put under
the name that never moves, attested (SLSA provenance and a CycloneDX bill of
materials), and only then do the other names move. An older commit or version
published late moves nothing back. A pull request publishes nothing.

`prune-images.yml` deletes the old `sha-` images every Monday, with
`tools/prune_images.py`; run by hand, it only lists them unless told to delete.

The pages and `lantern-bridge --version` say the channel, and the commit of a
dev image.

## Verifying a release

```sh
gh attestation verify lantern_bridge-X.Y.Z-py3-none-any.whl -R boreale-labs/lantern-bridge
gh attestation verify lantern_bridge-X.Y.Z-py3-none-any.whl -R boreale-labs/lantern-bridge \
    --predicate-type https://cyclonedx.org/bom
gh attestation verify oci://ghcr.io/boreale-labs/lantern-bridge:X.Y.Z -R boreale-labs/lantern-bridge
tools/reproduce.sh release vX.Y.Z      # builds the tag again, compares with SHA256SUMS
```

`reproduce.sh` needs the tools of `tools/release-requirements.txt` in
`$PYTHON` and `uv`; `build-info.txt` in the release names the versions used.

## Set up once (the maintainer)

- The release GitHub App: variable `RELEASE_APP_CLIENT_ID` and secret
  `RELEASE_APP_PRIVATE_KEY`, set for the whole organisation. Without
  them `release-please.yml` fails.
- PyPI: a trusted publisher for `lantern-bridge`: owner `boreale-labs`, repository
  `lantern-bridge`, workflow `release.yml`, environment `pypi`; then the
  variable `PUBLISH_TO_PYPI=true`. The package requires `lantern-protocol`,
  which has to be on PyPI first: until then the release has no PyPI step, and
  the image is the way to run the bridge.
- GHCR: the package `lantern-bridge` is private the first time; make it
  public in the package's settings.

## Refreshing the tools

`tools/release-requirements.in` lists them; the `.txt` is generated (see the
command in the `.in` file) and must be regenerated after any change.
