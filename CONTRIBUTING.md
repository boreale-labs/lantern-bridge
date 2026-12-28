# Contributing

The bridge follows the [Lantern specification](https://github.com/boreale-labs/lantern)
through the [Lantern SDK](https://github.com/boreale-labs/lantern-sdk): a change
to the protocol is proposed in the specification's repository first, and a
change to the toolkit in the SDK's.

## Questions and problems

Open an issue, saying the bridge's version, the source concerned (folder,
Tinfoil, Ownfoil, AeroFoil, RomM) and its version, and the specification's draft.
A security flaw is not an issue: see [SECURITY.md](SECURITY.md).

## Pull requests

- Titles and commits in [Conventional Commits](https://www.conventionalcommits.org/),
  with the source or area as scope: `feat(folder): …`, `fix(web): …`,
  `ci(python): …`. The scope is required: `pr-title.yml` checks the title,
  which becomes the changelog's entry.
- The checks pass before pushing (the README lists them). The CI
  (`.github/workflows/ci.yml`) runs them and sums them up in one check,
  `all green`: the one branch protection requires. A pull request runs the
  parts its files touch, on a smaller matrix (Python 3.12 and 3.15 on Linux,
  the amd64 image); the whole matrix (every Python, Windows, macOS, both
  image architectures) runs every night, on demand, when `.github/` changes,
  and on a pull request labelled `ci-full`.
- A change of behaviour comes with its test. A source is tested against a
  fake upstream; a fix for a hostile or broken upstream also teaches the
  fake its case.
- Examples and tests use made-up games and names, and only reserved
  addresses (`example.org`, `192.0.2.0/24`): never a real person, game,
  server or e-mail address.
- The SDK is the `sdk/` submodule, fixed on a commit: moving it is its own
  pull request (`chore(sdk): …`), and a change to the toolkit is made in the
  SDK's repository first.
- Every file says its licence ([REUSE](https://reuse.software/)).

Pull requests are merged as one squashed commit.

## Code of conduct

Everyone taking part follows the [code of conduct](CODE_OF_CONDUCT.md).

## Load test

`uv run python tools/bench.py --titles 50000 --batch 10000` makes a fake library of tiny files in a temporary folder and prints how long the first scan, the hashing, a quiet pass, the catalog and a few searches take, with the size of the index and the peak memory. It also reads the header of one package per title (`packages_s`) and reads 15 000 games of Atlas lazily (`atlas_s`, and the traced memory `atlas_mib`). The last figures (`api_…`) are the lists of the API over HTTP, on that library with 1 500 consoles of 1 000 accounts; `uv run python tools/bench_api.py` prints them address by address for 100 to 2 000 consoles, on a small library. Run it before changing the scanner, the index, the catalog, a reader or a list of the API.

Every night the `bench` workflow (`.github/workflows/bench.yml`) runs it on 50 000 titles and compares the figures with the limits of `tools/bench-budget.json` (`--json` writes the figures, `--budget` checks them): a figure over its limit fails the run, which is the alarm. The workflow sets `TMPDIR=/dev/shm`, so the fake library and the index live in memory: the figures are those of the code, not of the runner's disk. The limits are about 2.5 times the first measurement (2026-12-21, kept in the same file) to leave room for a slow runner, except `atlas_mib`, fixed at +50 MiB for 15 000 games by the metadata plan; lower them when a change makes the bridge faster, raise one only with the reason in the pull request. The figures of each run stay as the `bench` artifact for 90 days. It is not part of `all green`.

The network side has its own: `uv run python tools/fleet_bench.py` (it needs Go, 1.22 or newer) pairs up to 5 000 consoles, lets up to 400 of them download at once, and prints how much the bridge sends, how long another request waits, the processor and the memory. `--waiting 2000` adds consoles that wait their turn. Run the same tiers before and after a change to what every request goes through (`traffic.py`, `accounts.py`, the diary, a dependency of the web server), on the same quiet machine: two runs differ by about 20 %, and the figures compare versions, they promise no speed.

- `--tiers 100/15 2000/150`: consoles paired, and downloading at once.
- `--console switch-wifi`: how fast a console takes the bytes (`switch-wired`, `switch2-wifi`, `switch2-wired`, a number of MB/s, or `full` for no limit); `--line 1`: the server's own line, in Gb/s.
- `--cold`: the game comes from a remote shop, and the bench says how many times the shop sent each byte.
- `--pages 1000`: how long the administration pages take with that many consoles that share their telemetry, and how long a console waits meanwhile.

The same workflow runs three tiers every night against `tools/fleet-budget.json`. Its limits leave a slow runner about three times the first measurement; `keeps` compares two tiers of the same run, so it holds on any machine: 2 000 consoles must get at least 60 % of what 100 do (41 % before the devices stopped being read again at the end of every piece). `pages` opens every administration page with 2 000 consoles that share their telemetry: none may take over 2 s, nor make a console wait over 1 s (they took up to 4.3 s and 10 s when they were made in the loop that answers the consoles). A page that reads every console is made apart from that loop (`apart` in `admin/__init__.py`), and what it works out of a console is kept until that console says something else (`BridgeTelemetry.made`).

## A real RomM

The tests use a fake RomM (`tests/fake_romm.py`). `tests/test_real_romm.py` tries the same source against RomM's own image, with a MariaDB, on a library of made-up files; it needs Docker and about three minutes:

```sh
ROMM_IMAGE=ghcr.io/rommapp/romm:latest-slim uv run pytest -m romm -v
```

Every night the `romm` workflow (`.github/workflows/romm.yml`) runs it on the oldest RomM the bridge supports, fixed by digest, and on the newest release. When a night fails, the run fails and one issue, *The nightly check against RomM fails*, is opened; the next failures update it, and the first night that passes closes it. When RomM changed what it answers, teach the fake the same thing in the pull request that fixes the source. When the oldest supported version moves (`OLDEST` in `sources/romm.py`), move the image of the workflow too. It is not part of `all green`.
