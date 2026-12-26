# Standby: another bridge that takes over from yours

Back to the [README](../README.md). Two linked bridges can stand in for each other. Yours leaves a sealed copy of itself with the other; the day your machine breaks, the other one starts your bridge again on its own machine. The accounts, the consoles, the messages and the settings are those of the last copy: nobody pairs anything again. [Several bridges](several-bridges.md) says which link is for what, and what each machine needs on its network.

Nothing takes over by itself. A bridge that is only slow, or being updated, would otherwise run twice, and each would go its own way. A person decides, with the [recovery key](operations.md#complete-copy-with-the-accounts-and-the-pairings).

- [Setting it up](#setting-it-up)
- [What a copy holds](#what-a-copy-holds)
- [The day a machine breaks](#the-day-a-machine-breaks)
- [The address](#the-address)
- [Coming back](#coming-back)
- [What the person who keeps your copies can do](#what-the-person-who-keeps-your-copies-can-do)
- [When something is wrong](#when-something-is-wrong)
- [Files](#files)

## Setting it up

1. Make a [recovery key](operations.md#complete-copy-with-the-accounts-and-the-pairings) in *Settings › Backup*, and keep it away from the machine. Without it no copy can be sealed, and nobody can start your bridge again.
2. Add the other bridge to the *Sources* of yours, as [another Lantern server](sources.md#another-lantern-server-as-a-source).
3. In *Sources › Standby*, choose what you leave there: *All but the app backups*, or *Everything*.
4. On the other bridge, *Sources › Standby* shows yours: *Accept*. The first copy leaves within a minute.

For each to stand in for the other, do the same the other way round. In the settings file, step 3 is one line:

```toml
[[sources]]
id = "harbor"
kind = "lantern"
url = "https://harbor.example.org/"
copies = "light"   # or "whole": with the backups the apps make
```

Your bridge calls the other one, never the reverse: only the machine that keeps the copies needs an address yours can reach. A machine that is [only a mirror](mirrors.md#with-a-machine-that-does-only-that) keeps no copy, since it cannot run a bridge.

## What a copy holds

It is the [complete copy](administration.md#complete-copy) of *Settings › Backup*, sealed for your recovery key before it leaves.

- **Every 15 minutes when something changed**, once a day in any case. An access that is given or taken back leaves within a minute, on its own: a console you revoked stays revoked.
- **The app backups of your players are optional**, since they weigh the most. Without them, a bridge that takes over starts with none; yours has them all when it comes back.
- **Not in it:** the games, `prod.keys`, the certificate of your reverse proxy, the secrets given as environment variables. The machine that takes over reads the game folders at the same paths, when it has them, and the shops and servers of your sources as you do.
- **The passes of the consoles** ([mirrors](mirrors.md#while-your-bridge-is-down)) are not in it either. The bridge that takes over signs with a new key, so those given before open nothing any more, and each console gets another at its next visit.

The other bridge keeps the last three copies, and one of each of three earlier days.

## The day a machine breaks

On the other bridge, *Sources › Standby*, on the card of the one that is silent: *Start it here…* asks for its recovery key and a port. That bridge then runs beside the first, with its own accounts, pages and port; the two share nothing.

- It refuses while the other one still answers. You can insist, for a bridge that answers and should not.
- The key is used once, and written nowhere.
- The page names the secrets its settings read and the machine does not have (`ROMM_TOKEN`…). Give them to the bridge that hosts it as environment variables, then start it again.
- It stops and starts with the bridge that hosts it. *Stop it* and *Erase what ran here* end it by hand.
- **In a container**, the port has to be published too: `ports: [ "8080:8080", "8090:8090" ]`.

## The address

The consoles look for your bridge at the address they know. For them to find it, that name has to lead to the machine that took over:

1. Where the name is kept (your registrar, your dynamic DNS), point it at that machine.
2. In its reverse proxy, send that name to the port of the stand-in, with a certificate for it.

A name on a domain you hold is what makes this possible: with a bare IP address, or a name that belongs to your line, the consoles have to be told the new address one by one. A console that pinned a home-made certificate accepts only the same key: bring the certificate and its key over. Nothing asks for the pairing again.

A short lifetime of the name's record (five minutes) makes the change quick. Test it once, on a quiet evening.

## Coming back

Every restoration raises a number the bridge carries. When the old machine is started again, it asks the bridge that keeps its copies, and its own address, before it serves anybody. If it hears of a higher number, it **stays closed**: its consoles are not answered by two bridges. If it can reach nobody, it starts.

Its page, *Sources › Standby*, is then the only one that opens:

- **Come back here**, with the recovery key. The stand-in closes and leaves a last copy with all that was done there; the old machine fetches it, checks it and starts again with it; the stand-in stops for good. Point the address back.
- **Use the latest copy** appears when no last copy came for five minutes, because the stand-in is off.
- **Open it as it is**: for when the stand-in is gone, or should never have started. What was done there is not taken.

What was made on the old machine after its last copy, and that the stand-in never had, is not mixed in. The page lists it (accounts, consoles, app backups), to *Take back* or to *Leave* one by one.

If the old machine gives up on the way, or is not heard of for half an hour, the stand-in opens again by itself.

## What the person who keeps your copies can do

They hold sealed files. Without your recovery key they read nothing in them, not even the names of your players. They see the name and the address of your bridge, the size of the copies and their hour.

Nor can they put a bridge of their own in the place of yours: when you [come back](#coming-back), your machine takes a copy only when it holds a secret that your bridge and its stand-in alone know. Otherwise the page says that it is the copy of another bridge, and nothing changes.

**Whoever has the recovery key and a copy has your whole bridge**: every account, every message, the secrets of the sources. Give the key to nobody you would not give the machine to. The simplest is to type it yourself, on their page, the day it is needed.

*Refuse* erases the copies that are there. Accepting, taking a place and coming back are for the owner of a bridge only; the administrators read the page.

## When something is wrong

| *Sources › Standby* says | What to look at |
|---|---|
| to be accepted over there | somebody has to accept on the other bridge |
| not leaving | the reason is written under it: no recovery key, a full disk over there, an access taken back |
| this server keeps no copies | the other server is not a bridge, or is too old |
| silent | nothing for a while: the machine, or its line, is off |
| it does not stay up | the logs of the bridge that hosts it hold those of the stand-in |

*Home* says it too, when copies do not leave or a bridge that leaves its own goes silent.

## Files

All are readable by the user of the bridge only, and carry `schema` 1.

| File | What it holds |
|---|---|
| `standby.json` | which machine this one is, what was left where, and why it is closed when it is |
| `deposits.json`, `deposits/` | the bridges that leave their copies here, and the sealed copies |
| `stand-ins/` | a bridge that runs here in the place of another: its whole state |

`deposits.json` is in the [complete copy](administration.md#complete-copy); the copies of others, and their stand-ins, are not.

## Tried for real

`tools/standby_trial.py` tries all this with real processes: a bridge that dies, another one that takes over with the consoles' own tokens, and the first that comes back with what was done meanwhile.
