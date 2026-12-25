# Where the downloads slow down

*Activity › Network* says in one sentence what holds the downloads back, if anything does, and draws it on the way the bytes go: your shops, the disk, the bridge, your connection, the consoles. It needs no setting to work, and one to be complete: *Settings › Speed and disk › What your connection can send* (`line_mbps`, in megabits a second; 0, the default, means you do not know). It is the upload speed of the server's line, or of its network port when everybody is at home. It limits nothing: it only lets the page say when the line is full. The limits have [their own page](#sharing-the-speed).

## Give your networks a name

*Settings › Networks* lists the networks the consoles downloaded from, and takes a name for each: a home, a club, a town. The page then says "Club" instead of `192.168.20.0/24`, for the past too. Two ranges with the same name count as one place, which is what you want when one site has several. In `config.toml`:

```toml
[[networks]]
name = "Club"
ranges = ["192.168.20.0/24", "2001:db8:20::/48"]
```

A range may be wider than what the bridge measures (`/24`, `/64` in IPv6), never narrower; when two ranges hold the same network, the narrower one names it.

## What the page says

| It says | It saw | What helps |
|---|---|---|
| Your limits hold the downloads back | more than half of the time spent waiting for a limit you set, or for the others to have their part | raising them, if there is room |
| The bridge has too much to do | a processor core busy at 85 % or more, and another request waiting 150 ms or more, or half of the time of the downloads | a faster processor |
| Too much is read at the shops | more than half of the time spent waiting for them, more than half of what leaves just read there, and three consoles or more, or games that had been here | [keeping the games here](sources.md), then more room for them |
| A shop gives its games slowly | more than half of the time spent waiting for it, otherwise | [keeping its games here](sources.md), with more room |
| The disk is too slow | more than half of the time spent reading it, or waiting for a turn at it | an SSD for the kept games |
| The bridge takes long to answer | more than a third of the time spent on who asks, and for what, with a processor that has time | its state folder on an SSD |
| Your connection is full | 85 % of `line_mbps` leaving, for three consoles or more | a faster line, or fewer at once |
| The consoles share a network that is full | most of them well under their usual speed, with nothing here in the way | the line, then the Wi-Fi: a second access point, or a cable |
| *Club*: the consoles share a network that is full | the same, for three consoles or more of that network only | the line of that place, then its Wi-Fi |
| One console is slower than usual | the others at their usual speed | its Wi-Fi, then its memory card |
| As fast as the consoles can | each at its usual speed | nothing here |

The time is that of the consoles' downloads, the moments between two pieces of a game included: a console asks for a game piece by piece, and the system takes each one from the bridge well before the console has it.

A verdict is said once it held for four of the last five minutes. A console's **usual speed** is learnt: the best it keeps when nothing here is in its way. The bridge cannot tell whether that is its Wi-Fi, its bus or its card, and does not pretend to.

*Kept games* that made room for others and were asked for again are counted: a lot of them means more room would spare the shops.

## What the consoles say

The bridge sees the bytes leave; only the console knows what it does with them. An app can share it, once its user agreed on the console (the part *Download speed* of the [telemetry](administration.md#telemetry)): over four weeks at most, how many downloads, their usual speed, over Wi-Fi with its signal or by cable, to the SD card or the console's memory, and what slowed them. Only downloads of 200 MB and one minute or more count, and neither the game nor the day is said.

*Activity › Network* then adds, under what it saw by itself, how many consoles are slowed by themselves, by their place, or by this bridge, with what helps:

| What slows them | How the bridge knows | What helps |
|---|---|---|
| A weak Wi-Fi signal | the console, with one bar or none | moving it closer to the router |
| The Wi-Fi of the console alone | the network slows it, and most of its place does well, with three consoles or more there | its distance to the router, then the 5 GHz network |
| The network of *Club* | the network slows at least three consoles of that place, and most of them | the line of that place, then its Wi-Fi |
| The network, not known where | the network slows it, and too few others of its place share their speeds | its Wi-Fi first |
| Your connection, often full | the network slows it, and your line was often full these weeks (needs `line_mbps`) | a faster line, or fewer at once |
| A cable link limited to 100 Mb/s | a cable that stays between 9.5 and 12 MB/s | the adapter, the cable, the router |
| Decompressing and verifying | the console | games that are not compressed |
| Writing to the SD card | the console | a newer card |
| Your limits, others at the same time, a shop read first | what the bridge told the console | the limits, fewer at once, keeping the games here |

A console counts from three downloads on, and the page concludes from three consoles on; under that it says there are too few answers. When most of them are slowed by nothing, it says so. Those that share nothing are not a fault: they were not asked, or keep it to themselves, and nobody is named for it. A console is named here only if its user agreed to be seen.

The person sees the same finding for their own console at `/account/telemetry`, and can stop it there: it is erased at once. Take `transfers` out of `[telemetry] sections` and no app asks for it.

*Week by week* shows how it evolves: for each week, how many consoles each thing slowed over the four weeks up to it. The bridge keeps these counts for 400 days in `statistics.sqlite3`, without a console, an account nor the name of a place, and only when three consoles or more said enough. They stay when a person stops, as their page says. A week with too few answers is a gap.

## What each person sees

At `/account/activity`, under *Network*, a person sees what their own consoles took over 24 hours, 7 days or as long as the activity is kept (`activity_days`), how fast, and what of the bridge held them back for half of the time or more: a limit, others downloading at the same time (your line is full), a network that several consoles share, or the server itself (its disk, a shop, its processor). When nothing here did, the page says that the rest is their connection, its Wi-Fi and the console. Each download of the list has its speed. Nobody else sees it there; *Erase my activity* erases it, and so does deleting the account.

## What a console can take

These figures were published by players and testers; none was measured by us on a console. Yours may differ: the page shows what each one really does.

| Link | Usual, MB/s | Seen |
|---|---|---|
| Switch 1, Wi-Fi | 10 | [6 to 12](https://gbatemp.net/threads/using-tinfoil-and-nut-over-lan.611359/), [up to 15](https://gbatemp.net/threads/nintendo-switch-maxing-out-the-wifi-speed.620179/) |
| Switch 1, wired (dock or USB-C) | 35 | [30 to 45](https://gbatemp.net/threads/using-tinfoil-and-nut-over-lan.611359/), [23](https://www.gigazine.net/gsc_news/en/20250816-usb-c-lan-cable-sanwa-supply) |
| A 100 Mb/s adapter | 11 | computed |
| Switch 2, Wi-Fi | 30 | [10 to 50](https://www.nintendolife.com/features/poll-how-are-your-download-speeds-on-switch-2) |
| Switch 2, wired (dock) | 40 | [15 to 106](https://www.nintendolife.com/features/poll-how-are-your-download-speeds-on-switch-2), often held back by the player's own line |

The side ports of the first dock are [USB 2.0](https://www.nintendo.com/us/gaming-systems/switch/tech-specs/): a gigabit adapter never gives a Switch 1 a gigabit. Writing is rarely the limit over Wi-Fi: a good microSD takes [about 60 MB/s](https://github.com/dominatorul/sdbench-results/issues/11), a microSD Express in a Switch 2 [70 to 91](https://www.memorywolf.com/blogs/reviews/fastest-512gb-microsd-express-cards-nintendo-switch-2). An old card can be slower than a cable.

How many of them fill the server's line, at the usual speeds above:

| Line, sending | Switch 1, Wi-Fi | Switch 1, wired | Switch 2, Wi-Fi | Switch 2, wired |
|---|---|---|---|---|
| 100 Mb/s | 2 | 1 | 1 | 1 |
| 500 Mb/s | 6 | 2 | 2 | 2 |
| 1 Gb/s | 12 | 4 | 4 | 3 |
| 2.5 Gb/s | 30 | 9 | 10 | 8 |
| 10 Gb/s | 118 | 34 | 40 | 30 |

A Wi-Fi access point is shared too: fifteen consoles behind one do not get fifteen times 10 MB/s.

## Sharing the speed

**Without any setting, the consoles share fairly.** A console counts for one, whether its app opens one connection or eight. The bridge does not know how much your line, your disk or a Wi-Fi can give, so it finds out: when a console gets much less than another, the fast ones are held back a little for five seconds. If the slow one speeds up, they were in its way, and what goes through is shared from then on, first between the consoles of a place, then between all of them. If it does not, it is as fast as it can be: the others are let go, and nothing is tried again for a minute, then two, then four, up to an hour. Nobody is held back once there is room. A [linked bridge](linked-bridges.md#how-much-it-may-take) is not one of them: it has what the consoles leave.

**A limit is for what you want to keep for the rest.** *Settings › Limits* has them all, in megabits a second; 0 means none, and none is set to begin with. The lowest one that applies wins, and what one console does not use goes to the others.

```toml
[limits]
total_mbps = 400     # all the consoles together
account_mbps = 0     # the consoles of an account together
console_mbps = 0     # each console
shops_mbps = 0       # the games read at the shops, all of them together
hours = [{ start = "18:00", end = "23:00", mbps = 160 }]   # all together, by the clock of the machine

[limits.places]      # the consoles of a network, by the name you gave it
Club = 200
```

An hour may pass midnight (`22:00` to `06:30`). A limit changes at once, downloads under way included. A limit of less than 80 Mb/s for a console slows down even a Switch 1 on Wi-Fi.

Nothing is refused, and a connection is never silent for more than ten seconds, so that no app gives up: with a very low limit and very many consoles, a little more than the limit can leave. Answers of 64 KiB or less, the pages and the covers do not wait.

The console is told: while it is held back, the answers of its files carry `Lantern-Pace` (Lantern § 6.7), `limited` for a limit and `busy` when it shares with the others, and its app can say so in its own words. *Activity › Network* says which consoles are held back, and why.

**When there are too many for the line**, sharing leaves each with very little. Those whose app can wait then [take turns](queue.md), and *Activity › Waiting line* shows them.

## What is kept

The names of the networks are in the settings. The measurements are in `network.sqlite3`, in the state folder: one line a minute for 48 hours, one an hour for 90 days, one a day for 400 days, with sums and no detail of who took what. A console has lines of its own for 48 hours only, and one number that stays, its usual speed, dropped after 90 days without a download. What each person reads of their own consoles is kept apart, by hour, with the activity of their account (`diary.sqlite3`). Networks are cut to their `/24` (`/64` in IPv6). No game, no file and no whole address is written. Revoking a console erases what is known of it. It takes a few megabytes at home, and about 150 for a thousand consoles that never stop. The file is not in the bridge's backup, and the bridge starts a new one when it is gone.

## Metrics

With `metrics = true`, `/metrics` has the same measurements, as totals: never a console, an account or an address. All start with `lantern_bridge_`.

| Name | What it counts |
|---|---|
| `sent_bytes_total`, `files_sent_total` | what left, and how many answers |
| `source_sent_bytes_total{source}` | the same bytes, by source |
| `source_read_bytes_total{source}`, `source_reading_seconds_total{source}` | what was read at the shops, and for how long |
| `kept_read_again_bytes_total` | what was read again after it had made room |
| `kept_early_bytes_total`, `kept_waiting`, `kept_no_room` | what was [read ahead](sources.md#the-games-of-the-shops-kept-on-the-bridge), the files still to be, and those there is no room for |
| `download_seconds_total{stage}` | where the time went in the bridge: `wait`, `decide`, `disk`, `shop`, `held` (for a limit, or for the others), `send` (until the system took the last byte, not until the console had it) |
| `download_errors_total{kind}` | `cut` (by the console), `refused`, `source`, `server` |
| `first_byte_seconds`, `request_wait_seconds` | histograms: until a file starts, and how long another request waits meanwhile |
| `consoles_downloading`, `line_bytes_per_second`, `cpu_seconds_total` | now, what you said of the line, the processor |
| `consoles_held_back{by}` | held back now by the limit of a `console`, of an `account`, of a `place`, by the `total`, to `share` with the others, or because they wait their turn (`queue`) |
| `queue_*` | the [waiting line](queue.md#what-is-said-and-kept) |
| `mirrors`, `mirrors_serving` | the [mirrors](mirrors.md) that were accepted, and those consoles are sent to now |
| `mirrors_sending`, `mirrors_sent_bytes_per_second` | the files they are sending, and how fast, by their own word |
| `download_limit{by}` | 1 for what holds the downloads back now |
