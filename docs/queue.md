# The waiting line

A line that is full gives everybody little: a hundred consoles on 1 Gb/s get about 1 MB/s each, and all of them wait for hours. With the waiting line some download at a good speed, the others are told their place and about how long it takes, and each begins by itself when its turn comes. All of them have their games sooner, or as soon.

It works without any setting, and there is none as long as there is room: nobody waits, and nothing changes. It needs an app that knows the waiting line of Lantern (§ 25): **by itself, it opens only when at least half of the consoles that download can wait.** With older apps the consoles go on [sharing the speed](network.md#sharing-the-speed), as before.

## When it opens, and for whom

- It opens when the line is 85 % full for twenty seconds and one more console would leave each with less than the least speed, 32 Mb/s (4 MB/s) to begin with. On a small line the least speed is a third of the line, so that three consoles always go together: 29 of them at 1 Gb/s, 3 at 100 Mb/s. A console that is slower by itself counts for what it takes.
- The consoles that are downloading go on. Those that come next wait.
- When those that have their turn leave some of the line unused for ten seconds, one more is let in.
- It closes once nobody waited and there was room for thirty seconds.

What the bridge can send is `line_mbps` (*Settings › Speed and disk*) or the limit of all the consoles together, whichever is lower. When it was told neither, it takes the best minute of the last seven days, and opens only if the consoles are also well under their usual speed: say what your line can send, and it is more sure of itself.

## A turn

- The accounts are served one after the other, however many consoles each has: an account with five consoles does not go five times before the others.
- A turn is for all the games a console asks for. It ends when it has nothing left to take, or after twenty minutes if others wait and more than three minutes are left: it then goes on after the others, from where it was. Nothing that began is cut.
- A turn waits a minute for its console (three after a restart of the bridge). One that was not there is first once it is back, and the next one goes meanwhile.
- A console that says nothing keeps its place for fifteen minutes. A [maintenance](administration.md) does not count: nobody loses a place nor a turn to it. A restart, or a change of the settings, loses none either.
- Files of 256 MiB or less never wait: updates and homebrew leave in a small part of the line, a tenth.

## Who waits differently

| Who | What happens |
|---|---|
| A console sent to a [mirror](mirrors.md) | it takes no place here: the mirror gives its games |
| A mirror that copies | it does not wait, and has the small part of the line: its copy makes the line shorter |
| An app that does not know the line | once the line is open it takes a place like the others, and its games come very slowly until its turn: a twentieth of the line for all of them together |
| Another bridge linked to this one | it goes after the consoles of this one, always: it takes no turn, makes nobody wait, and downloads with [what they leave](linked-bridges.md#how-much-it-may-take) |

## What you see

*Activity › Waiting line* is there once the line was of use, or once you changed something about it. It says who downloads, with what is left, and who waits, in their order and with about how long; you can search for a console, an account or a game. On each place you can give a fast pass, make it the next one, put it after the others or take it away. Observers look, managers act. On a bridge where nobody ever waits, neither the tab nor a word about the line appears elsewhere than in the settings.

*Always first or last* is on the *Access* page of an account or of a console, once the line matters or four consoles are paired, and the page of the line lists those who are.

A player whose console waits sees its place, about how long, and the passes left on the home of their own pages (`/account`), and may use a pass from there. They never see who else waits.

## Fast passes

A fast pass has a console go before the others, once. None is given to begin with:

- `passes_a_week` lets each account use so many a week by itself, from its app or from its own pages. The week begins on Monday, by the clock of the machine. One that was of no use, because the console gave its place back, is not counted.
- From *Activity › Waiting line*, or through the [API](api.md#the-waiting-line), you can give one to a place, have an account or a console always go first, or always last, put a place first or last, and take one away.

So that the line moves for everybody, the passes have half of the turns at most while others wait (`pass_percent`). A console waits its turn also with a pass: it goes before the others, and nobody who downloads is stopped for it.

## The settings

In *Settings › Waiting line*, which says how many consoles your line can serve at once; in `config.toml`, or through the [API](api.md#change-the-settings) (`queue`). All have a value to begin with:

```toml
[queue]
mode = "auto"         # by itself, once the line is full; "fixed": past a number of consoles; "off": never
consoles = 20         # how many download at once, when it is "fixed"
least_mbps = 32       # what each console has at least, in Mb/s; under that, the next one waits
turn_minutes = 20     # after which a console with much left goes behind, when others wait
keep_minutes = 15     # a place is kept for a console that says nothing
small_mib = 256       # files up to that size never wait
small_percent = 10    # of the line, for them while others wait
passes_a_week = 0     # fast passes each account may use by itself
pass_percent = 50     # of the turns, the most that go to the passes while others wait
tell_place = true     # each is told its place and about how long
```

With `fixed`, the line is open whenever more consoles come than `consoles`, whatever the line can send, and older apps are slowed too.

## What is said, and kept

*Activity › Network* says when the line is open, how many wait, and about how long one that comes now would, with a link to its page. The [journal](administration.md) keeps what an operator did of a place, never who waited. The metrics are totals (all start with `lantern_bridge_`):

| Name | What it counts |
|---|---|
| `queue_open` | 1 while a console that asks for a game has to wait |
| `queue_waiting`, `queue_turns` | the consoles that wait, and those that have their turn |
| `queue_wait_seconds` | how long one that comes now would wait; absent when nobody waits |
| `queue_turns_total`, `queue_passes_total` | the turns given to consoles that waited, and the passes used or given, since the start |

A console is told its own place, its own wait and the passes its account has left: never who else waits. The places are in `line.sqlite3`, in the state folder, only while there is a line, with who always goes first or last and the passes of the week. Revoking a console or deleting an account erases what is there of it. A [complete copy](operations.md) holds the file, and a bridge started from it begins with nobody waiting.

In Home Assistant, the next version of the Boréale integration counts the consoles that wait and those that download, with the bridge's address and a token that may see how the bridge is. It reads `GET /queue`, which names nobody.

It is made for large groups: with 2,000 consoles waiting, each is told its place in about 4 ms, and the line takes about half a percent of a processor core (`tools/fleet_bench.py --waiting 2000`).
