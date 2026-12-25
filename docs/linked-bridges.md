# Linked bridges: share games between bridges

Back to the [README](../README.md). Two bridges can each have the games of the other in their own library: yours at home and yours in the holiday house, or yours and that of somebody you know. *Linked bridges*, in the menu, says for each one what goes over there, what comes from there, and who sees it.

- [Link two bridges](#link-two-bridges)
- [What a bridge sees of yours](#what-a-bridge-sees-of-yours)
- [How much it may take](#how-much-it-may-take)
- [Yours, or somebody else's](#yours-or-somebody-elses)
- [Who sees what is received](#who-sees-what-is-received)
- [Ask a friend for a game](#ask-a-friend-for-a-game)
- [What never goes out](#what-never-goes-out)
- [When a bridge is off](#when-a-bridge-is-off)
- [Cut a link](#cut-a-link)
- [Files](#files)

## Link two bridges

Each direction is a choice of its own: start with either, the other one can come later, or never.

**To give**, on your bridge: *Linked bridges › Link a bridge › Give it games of mine*. Name the other bridge, choose its age limit, and send the invitation. It is good for one bridge and for a time; nobody sees anything before you choose what.

**To receive**, on the other bridge: *Linked bridges › Link a bridge › Have its games here*, and paste the link of the invitation. Without one, give the address: the page shows a code that somebody approves over there.

When each gives to the other, one page shows both directions. A bridge that was added earlier in *Sources*, as [another Lantern server](sources.md#another-lantern-server-as-a-source), is on this page too: say under *This bridge is also one of my sources* which one it is.

A bridge gives to 8 others at most, and reads as many as you add.

## What a bridge sees of yours

| Choice | What it sees |
|---|---|
| *Nothing* | nothing: the link stays. This is how each one starts |
| *All my games* | those there are, and those to come |
| *The games of some sources* | what is in these sources, and what comes into them later |
| *Some games* | those you add one by one (5,000 at most), with their updates and their DLC |

An **age limit** applies on top, with the choice to hide the games whose age rating is not known. A game you hide on your bridge is hidden from the others as well.

The other bridge sees a change at its next look. What leaves the choice leaves its library, and its consoles can no longer download it; what they already have stays on them.

To share a game is to give a copy of it. Share only what you may give.

## How much it may take

**Your consoles always go first.** This needs no setting.

- **Speed**: while your consoles download, a linked bridge has what they leave of your connection, and at least 5 % of it, so that its downloads go on. It has all of it once they are done. Say what your connection can send (*Settings › Speed and disk*): the bridge then knows what is left. When it does not, it starts low and goes up until your consoles feel it.
- **Waiting line**: a linked bridge takes no turn and makes nobody wait. It cannot get a fast pass.

**A volume for each month** can be set on its page, under *How much it may take*, in GiB. Empty, the default, means no limit. The page says what it took this month and the month before, also without a limit.

Once the volume is reached:

- its downloads stop, in the middle of a game if need be. They go on from the same place on the 1st of the next month, by the clock of your server, or as soon as you raise the limit;
- it still sees your games;
- its own page says when it may download again. It still gives the games it kept.

What a [mirror](mirrors.md) copies for you is not counted, and is never stopped by the limit.

## Yours, or somebody else's

Say it when you link a bridge; it can be changed on its page.

- **One of yours**: everybody here sees its games, within the age limit of each. It can be a [mirror](mirrors.md) and a [standby](standby.md).
- **Somebody else's**: nobody sees its games until you choose who. It is neither a mirror nor a standby.

In the settings file, it is one line:

```toml
[[sources]]
id = "lakeside"
kind = "lantern"
url = "https://games.example.org/"
friend = true    # somebody else's: its games are shown to whoever is chosen
```

## Who sees what is received

For the bridge of somebody else: *Nobody*, *Everybody here*, or *Some accounts*, added one by one. The operators see its games on the pages of the bridge in every case.

The age limit of each account applies to these games too. One whose age is not known stays hidden from an account that has a limit. When you have a game yourself, yours is the one that is given, whatever the order of the sources, and it is seen as before.

## Ask a friend for a game

Your people ask for games as before, and their requests stay on your bridge. In *Game requests*, an administrator can pass one of them on: *Ask a friend*, then the bridge. Nothing is passed on by itself, and each game is asked one at a time, 50 at most for a bridge.

- **What goes out**: the name of the game and its title id, asked by your bridge. Never who asked for it, nor how many they are.
- **There**, the request is in *Game requests* under the name of your bridge. An administrator who has the game without sharing it with you reads it on that line, with a button to share this game. **You are not told**: a game they keep to themselves looks to you like one they do not have. They can also say no, with a word to explain.
- **Here**, the line of the request says where it stands: asked, refused with their word, or added. The game comes into your library at the next look, and the request closes when the people who asked can see it.
- *Stop asking* takes it back. It is also taken back when the request closes on your bridge.

*Ask a friend* lists the bridges of other people that share with you and can be asked. One of yours is not in it, nor a bridge in an older version, or one that takes no requests. Both sides speak within a minute when the other bridge answers.

A game you have from a bridge cannot be passed on to another one: the page says so on the line of the request.

## What never goes out

- **The other bridge sees one device, yours**: the games asked for, when, and how much was sent. It is told neither who the people are nor what consoles they have.
- **It sees your games and nothing else**: no homebrew, account, backup or message. A request goes to it only when an administrator [asks it](#ask-a-friend-for-a-game), without the people behind it.
- **A game goes through one bridge, never two.** What you have from a bridge is never given to another one, whatever you choose. To have the games of a third bridge, link with it.
- **The games of others are told nowhere**: not in the feed of new games, on a web site that asks what you have, in a message to a chat or a webhook, nor in the lists of games a [public bridge](sources.md#another-lantern-server-as-a-source) shows. A public bridge reads no other bridge at all.

## When a bridge is off

Its games stay listed, marked as not available for now, and those [kept on your bridge](sources.md#the-games-of-the-shops-kept-on-the-bridge) can still be downloaded. The bridge of somebody else may be off at night: this is not reported as a fault. After 30 days without a word its games are set aside, for the consoles and the pages alike. They come back by themselves with it.

## Cut a link

*Cut the link*, at the end of its page, ends both directions:

- the other bridge is let in no more, at once: its account, its pairing and its invitation are deleted;
- its games leave your library, and the copies kept on your disk are erased within a day;
- what the consoles have downloaded stays on them, here and over there.

The other bridge can do the same on its side, or take back your access: its games then leave your library by themselves.

## Files

What you share, what each bridge took in the last two months, what you asked of each, and who sees what is in `shares.json`, in the state directory. The [complete copy](operations.md#complete-copy-with-the-accounts-and-the-pairings) holds it, with the accounts it is about; the zip holds neither. When this file cannot be read, or was written by a newer version, the bridge leaves it as it is and closes what it governs: linked bridges see nothing, and the games of others are shown to nobody. The logs and the pages say so.
