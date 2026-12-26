# Mirrors: other machines that give your games

Back to the [README](../README.md). A mirror is a machine that keeps copies of what your consoles ask for the most, and gives them in the place of your bridge: at a friend's, at a club, on a rented server with a fast line. One mirror serves many consoles. Your bridge goes on giving everything itself, so a console that finds no mirror loses nothing. And when your bridge is down, the mirrors [go on without it](#while-your-bridge-is-down). [Several bridges](several-bridges.md) says which link is for what, and what each machine needs on its network.

- [How it works](#how-it-works)
- [With another bridge](#with-another-bridge)
- [With a machine that does only that](#with-a-machine-that-does-only-that)
- [What a mirror holds](#what-a-mirror-holds)
- [Where a console is sent](#where-a-console-is-sent)
- [One mirror for a network](#one-mirror-for-a-network)
- [Whether a mirror works](#whether-a-mirror-works)
- [While your bridge is down](#while-your-bridge-is-down)
- [Who may have a file](#who-may-have-a-file)
- [When something is wrong](#when-something-is-wrong)
- [Files](#files)

## How it works

The shops and the slow folders are far; the bridge keeps [the games people ask for](sources.md#the-games-of-the-shops-kept-on-the-bridge) on its own disk; a mirror copies those, and only those.

1. A console asks your bridge for the right to a file: a *grant*, signed for that file and a few minutes.
2. The answer names up to eight mirrors that hold it, the best first, each with how busy it is.
3. The console takes the file from the one it chooses, showing its grant, and from your bridge when none will do.

The console's app has to know mirrors ([Lantern spec](https://lantern.boreale.dev/?utm_source=github&utm_medium=docs), § 19). One that does not takes everything from the bridge, as before.

## With another bridge

1. On the other bridge, add yours to its *Sources*, as [another Lantern server](sources.md#another-lantern-server-as-a-source), and have it let in.
2. On the card of that source, open *Serve its files as a mirror*, and give the address **your consoles** reach that bridge at.
3. On your bridge, *Sources › Mirrors* shows it with its address. *Accept*: its copies come, then consoles are sent there.

In the settings file of the other bridge, the second step is one line:

```toml
[[sources]]
id = "home"
kind = "lantern"
url = "https://games.example.org/"
mirror = "https://bridge.example.net/"   # where the consoles of that server reach this bridge
```

It needs its [kept games](sources.md#the-games-of-the-shops-kept-on-the-bridge) turned on: the copies share their folder and their room. The games its own consoles ask for always go first, and copies make room for them. Two bridges can be the mirror of each other.

## With a machine that does only that

No library, no accounts, no pages: a folder and an address.

```sh
lantern-bridge mirror --bridge https://games.example.org --url https://mirror.example.net --host 0.0.0.0
```

Its log shows a code to approve in *Pairings*, for an account that has the right to see the library. It is then on *Sources › Mirrors*, to be accepted. With the link of an invitation instead of the address of the bridge, there is no code to approve.

| Option | What it says |
|---|---|
| `--bridge` | the address of the bridge, or the link of an invitation it made |
| `--url` | where the consoles reach this machine: `https://`, or `http://` at an address of a private network |
| `--invitation` | the code of an invitation, without its link |
| `--name` | what the bridge calls it (`Mirror`) |
| `--state`, `--folder` | where its access is kept (`./mirror`), and where the copies go (inside it) |
| `--gib` | the most room for the copies; without it, the disk but a tenth |
| `--rate` | the most it reads at the bridge, in MiB a second |
| `--line` | what its line can send, in Mb/s: it then knows when it is busy |
| `--spki`, `--bridge-spki` | the SHA-256 of the key of its certificate, or of the bridge's, when no authority vouches for it |
| `--host`, `--port`, `--json-logs` | as for `serve` (`127.0.0.1`, `8080`) |

Each may be a variable instead: `LANTERN_MIRROR_BRIDGE`, `LANTERN_MIRROR_URL`, `LANTERN_MIRROR_GIB`… In a container:

```yaml
services:
  mirror:
    image: ghcr.io/boreale-labs/lantern-bridge:dev
    command: [ "mirror", "--host", "0.0.0.0", "--state", "/config", "--json-logs" ]
    environment:
      LANTERN_MIRROR_BRIDGE: https://games.example.org
      LANTERN_MIRROR_URL: https://mirror.example.net
      LANTERN_MIRROR_LINE: "1000"
    ports: [ "8080:8080" ]
    volumes: [ "./mirror:/config" ]
    healthcheck:
      test: [ "CMD", "python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/healthz', timeout=4)" ]
    restart: unless-stopped
```

Put a reverse proxy with a certificate in front, as for a bridge. It must pass `Range`, `Lantern-Grant` and [what comes with a pass](#what-the-reverse-proxies-must-pass), and not keep the files itself.

## What a mirror holds

What is hot, and what this machine has at hand: the pinned games, the new updates many consoles should ask for, and what was taken lately, the most wanted first, as many as there is room for. Every minute the mirror says what it holds, how busy it is and how much room it has, and hears what is wanted.

- A game of a shop is copied only once it is whole on the bridge. Nothing is read at a shop for a mirror.
- A game that comes from another Lantern server is copied from the bridge's own disk or not at all, and a mirror gives its copies to consoles, never to another mirror. No file goes round.
- The rights of the account the mirror was let in with count: an age limit, or a hidden game, keeps games from it.
- Each part is compared with its SHA-256 as it arrives, and the whole with its own, before anybody is sent there.
- A file that left the library, or was replaced, is deleted from the mirror at the next exchange.

## Where a console is sent

Mirrors on the console's own network come first, by the names you gave in *Settings › Networks*; then the others; and last those that can take no more, near or far.

Between mirrors that would do as well, **each gets consoles by what its line has left**: what it can send, less what it says it is sending, less what the consoles sent there a moment ago will take, each at its usual speed. With 300 Mb/s left on one and 100 on another, three consoles in four go to the first. A hundred consoles that ask in the same second are therefore spread, not all sent to the one that was free a minute ago. A console that asks again usually finds the same mirror.

What a line can send, a mirror says itself: `--line`, or *Settings › Speed and disk* of the bridge that is one. *Its line and its networks*, on the card of the mirror, says it in its place. When nobody said it, its load alone counts.

**A console on a private network is only sent to a mirror on the same named network.** At home, the bridge is nearer than any mirror elsewhere. Behind a reverse proxy or in a container, give [the proxy's address](operations.md) in `trusted_proxies`: otherwise every console seems to come from the private network of the proxy, and none is sent far.

A mirror is named only after you accepted it, once your bridge itself has taken a piece of a file at its address, and while it says something every minute.

## One mirror for a network

*Its line and its networks* also lists the [networks you named](network.md): tick one, and its consoles take their games at that mirror **and nowhere else**. It is for a club or a school that has its own mirror and a thin line to the rest of the world, or for a private network whose consoles your bridge would not send out.

- When that mirror stops, is full of other files or was not given this one yet, your bridge gives the game itself; the other mirrors are not named. While it is *paused*, the network has the others again.
- Ticked at two mirrors, a network has both, which share its consoles.
- A network that gets another name keeps its mirror. One that loses its name loses it.
- The bridge has no groups of accounts: a mirror is given to a place, not to people.

## Whether a mirror works

Every five minutes, your bridge does what a console does: it takes a piece of 256 KiB, anywhere in a file the mirror says it holds, and compares it with its own.

| What it finds | What it does |
|---|---|
| nothing comes | it looks again 15 seconds later; after three failures in a row, no console is sent there |
| it comes again | after three good looks in a row, consoles are sent there again |
| the mirror says it is busy | nothing: it is there |
| something else than the file | your bridge reads its own copy again whole. If that one is right, the mirror is **left out** until you decide |

A mirror that is left out does not come back by itself. *Copy everything again* has it erase its copies and take them again, after which it is looked at afresh; *Refuse* ends it. Nothing wrong was installed: a console checks what it gets, and takes the file elsewhere.

A mirror that stops is told of like any other trouble, once it has lasted ten minutes: *Something is wrong* in *My notifications* and the notification address. It is also on the home page, on the [status page](administration.md) (where it never says that the server is down: the bridge gives the games itself), in the journal, and as `mirror.down` and `mirror.up` for the [webhooks](webhooks.md) and the [API](api.md#act-on-the-mirrors). A mirror you paused is told of by nothing.

## While your bridge is down

A grant ends after a few minutes. For longer, each console gets a **pass** when it visits your bridge, good for 7 days: when your bridge does not answer, it goes on starting downloads at your mirrors, as many as it likes, until its pass ends. It gets a new one at each visit, a day later or more.

A pass is for one console and opens nothing elsewhere:

- It holds the list of the files this console could read on that day: the age limits, the hidden games and the sections are those of its account. A game added since is not on it.
- The console signs each request with its own key. A pass that was copied is worth nothing without the console.
- Only the mirrors of your bridge take it. Nobody of another server gets anything.

The console's app has to know passes ([Lantern spec](https://lantern.boreale.dev/?utm_source=github&utm_medium=docs), § 27), and the console must have paired by itself: a token made by hand is tied to no console, and gets no pass.

### What a mirror needs

Nothing to turn on. It must be `https` at both ends: the address its consoles reach it at, and the one it has for your bridge. Its card then says *Passes: taken*, once it has asked your bridge what was withdrawn, which it does every minute. Behind an address of a private network without `https`, it goes on giving games for grants, and nothing on a pass. A mirror you paused takes none.

A pass names up to eight mirrors: those of the console's network first, then the others, then those that are ill, each console having them in an order of its own. A console at home is told of the mirrors further away too: nobody nearer is left to give it a game.

### What the consoles would still find

*Sources › Mirrors*, *While this bridge is down*, says how many mirrors take the passes, and which **games are on no mirror**: the link lists them in the library. A mirror copies what is asked for the most; [pin](sources.md#the-games-of-the-shops-kept-on-the-bridge) a game for it to be copied too. It also gives the part of the files that are compressed (NSZ, XCZ): a console that installed one cannot give the same file to another, so only mirrors can.

### A console, an account or a game that is taken back

**A pass cannot be called back.** What you take back is written on a list that your bridge signs, and that each mirror reads every minute.

| The mirror | What it does with the pass of a console you revoked |
|---|---|
| reaches your bridge | refuses it, within a minute |
| does not reach it | goes on with what the pass opened, until the pass ends: 7 days at most after its last visit |

It is the same for an account that is frozen or deleted, an age limit that is lowered, a game that is hidden or removed. *Settings › While this bridge is down* says it, with your number of days; there, a smaller number is a shorter risk, and 0 gives no pass at all. A number you lower counts for the next passes: those already given keep their length.

```toml
[offline]
days = 7        # 0 to 30; 0: no pass
peers = false   # whether consoles of this server may give each other games
```

`peers` lets the consoles **of this server**, on the same network, give each other what they installed, with an app that can do it. Each person also decides for their own console, and your bridge vouches for both. It is off by default.

### After a restoration

A [restored copy](operations.md#complete-copy-with-the-accounts-and-the-pairings) cannot know which passes were given or withdrawn since. Your bridge therefore signs with a new key: **every pass given before is worth nothing**, and each console gets another at its next visit. So does a bridge that lost `offline.sqlite3`.

### What the reverse proxies must pass

In front of a mirror **and** of your bridge: the request headers `Lantern-Permit`, `Lantern-Proof`, `Lantern-Holder`, `Signature` and `Signature-Input`, and the `Date` of the answer as it is. Caddy and Traefik do. nginx puts its own `Date`, unless told otherwise:

```nginx
proxy_pass_header Date;
```

A console whose clock is wrong goes by that `Date`. A mirror whose own clock is wrong goes by the time of your bridge.

## Who may have a file

While your bridge answers, the grant is the only key. It says one file, by its SHA-256, and ends after a few minutes; the mirror checks its signature with the public key of your bridge, which it keeps. It asks nothing of your bridge for that, and so goes on while your bridge is down, and after a restart of its own. It cannot make a grant: that takes the secret of your bridge, in `secrets.json`, which never leaves it.

An account that is frozen, or a console that is revoked, gets no new grant. One already given lasts until it ends: ten minutes at most. For the days your bridge is down, see [what a pass opens](#a-console-an-account-or-a-game-that-is-taken-back).

**A mirror holds whole games**, in clear, on a disk that is not yours: accept only a machine you trust. It learns the address of a console and the file it takes, for as long as it sends it, and writes neither down.

*Pause* sends no more consoles there, and keeps the copies. *Refuse* has them erased. Revoking the device of the mirror, in *Consoles*, does both: no console is sent there from that moment, and it erases its copies when it hears it. A mirror that is cut off, or that does not play fair, erases nothing: that is why it matters whom you accept.

During a [maintenance](administration.md#maintenance), the mirrors go on giving what they hold.

## When something is wrong

| *Sources › Mirrors* says | What to look at |
|---|---|
| getting ready | it copies, or no copy was asked for yet: the first ones come when consoles download something |
| left out | it gave something else than a file it says it holds: a failing disk, or a machine that is not to be trusted. *Copy everything again*, or *Refuse* |
| unreachable | your bridge does not get a piece of a file at its address: the port, the certificate, the reverse proxy. A bridge that cannot reach a mirror on its own network by its public address says this too |
| silent | nothing for three minutes and a half: the machine, or its line, is off. It comes back by itself |
| has a new address | nobody is sent there until you accept the new one |
| passes not taken | an address without `https`, at either end; or a version of the mirror that does not know them. It gives nothing while your bridge is down |
| its disk is full | less than a tenth is free, or `--gib` is too low |

On the mirror's side, *The clock of this machine and the one of the server differ* means that grants would seem over, or not begun: set both by a time server.

`tools/mirror_trial.py` tries all this with real processes: two bridges and a lone mirror, forty consoles, a bridge that is cut, a console that has a pass meanwhile, a full mirror, a full disk, an access taken back and a file replaced.

## Files

| File | Where | What it holds |
|---|---|---|
| `mirrors.json` | your bridge | the mirrors you accepted or refused, their address, what you said of their line and their networks, and which are left out (0600, `schema` 1); in the [complete copy](operations.md#complete-copy-with-the-accounts-and-the-pairings) |
| `secrets.json` | your bridge | the secret the grants are signed with; likewise |
| `offline.sqlite3` | your bridge | what was signed for the passes, and what was withdrawn (0600); in no copy, on purpose: see [after a restoration](#after-a-restoration) |
| `mirroring-withdrawn.json` | the mirror | what your bridge last said was withdrawn, and when (0600, `schema` 1); without it, the mirror takes no pass until it has reached your bridge |
| `mirroring.json` | the mirror | whose mirror it is, the public key of that bridge and the list of the copies (0600, `schema` 1); found again when it is lost |
