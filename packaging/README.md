# Entries for the app catalogs

The files each self-hosted app catalog asks for, ready to be offered once a release exists. Nothing here has been
sent to a catalog, and Lantern is still a draft: none of this is an installation route yet.

| Folder | Catalog | Where it goes | Checked in CI by |
|---|---|---|---|
| `unraid/` | Unraid Community Applications | a public repository submitted at <https://ca.unraid.net/submit> | a run built from the template's own fields (Unraid has no tool to run) |
| `truenas/` | TrueNAS Apps, community train | a pull request to `truenas/apps` | their `.github/scripts/ci.py` |
| `casaos/` | CasaOS and ZimaOS | a pull request to `IceWhaleTech/CasaOS-AppStore` | their `validate_compose.py` |
| `umbrel/` | Umbrel | the official store on request, or a community store | their `lint-apps.mjs` |
| `home-assistant/` | Home Assistant add-on | a repository of its own, which people add to Home Assistant | their add-on linter |

The `packaging` workflow also runs each entry the way its catalog would, with the image built from the commit:
the app answers, prints its setup code, keeps its settings as the expected user and cannot write the games
(`python3 tools/packaging_check.py <target>`). No catalog's own system is booted: each entry still needs a try on
the real one before it is offered.

## What differs from `docs/container.md`

- **Unraid** runs the bridge as `99:100` (nobody:users), the owner of Unraid's shares.
- **TrueNAS** runs it as `568`, TrueNAS's `apps` user, on the host network if the person asks for discovery.
- **CasaOS** first gives the settings folder to `10001` in a short-lived service, since CasaOS creates it as root's.
- **Umbrel** runs it as `1000`. Its proxy already asks for no login of its own, and umbrelOS's subnet is written as
  a trusted proxy on the first start.
- **Home Assistant** starts as root, gives `/data` to `10001`, then drops to it.

Consoles use `https` addresses (a setting, *Settings › Access*, lets an app that offers it use `http` on the local network). Unraid, TrueNAS, CasaOS and Home Assistant need a reverse proxy in front for `https`.

## The arrival folder

Every entry mounts the games read-only, and [the arrival folder](../docs/sources.md#the-arrival-folder) is off by
default, so none of them changes. It needs the arrival folder and the folder that receives its files under **one**
mount, written by the bridge's user:

- **Unraid**: add a path to a share, read/write (`99:100` owns the shares).
- **TrueNAS**: add an entry under *Additional Storage*, writable by user `568`.
- **CasaOS**: add a volume in the app's settings, writable by `10001`.
- **Umbrel**: not possible, the app's volumes cannot be changed by the person.
- **Home Assistant**: not possible, the app sees `media` and `share` read-only.

None of this was tried on the real systems.

## What each catalog is likely to say

- **Unraid**: likely accepted (Ownfoil is listed). A repository holding only templates is strongly advised, with
  `ca_profile.xml` at its root, and two-factor sign-in on the GitHub account is required.
- **TrueNAS**: likely accepted (RomM is listed), at their team's discretion. Icons and screenshots are uploaded to
  their servers during review.
- **CasaOS**: likely accepted (RomM is listed).
- **Umbrel**: the official store would probably refuse a first release. It takes established apps, and its
  standard is that nobody reads a log or types a command, while the bridge's setup code is only in its log. A
  community store has no review.
- **Home Assistant**: no review, but `repository.yaml` must sit at the root of its repository, so the add-on needs
  a repository of its own.

## The day an entry is offered

1. Release first: the entries name the released image, and release-please moves that version with the bridge's.
2. Read the catalog's rules again and raise the pinned commit in `.github/workflows/packaging.yml`.
3. Pin what the catalog asks to be pinned (Umbrel: the image by digest) and add its screenshots.
4. TrueNAS: write the maintainer address every app of theirs carries in `app.yaml`, then run their `ci.py` in a fork
   and commit what it generates (library copy, hash, version).
5. Umbrel: set the pull request's address in `umbrel-app.yml`.
6. Home Assistant: copy `home-assistant/` to the add-on's repository and set its address in `repository.yaml`.
7. Try the entry on the real system, then offer it.
