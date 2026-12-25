# The list a person made on a web site

A site about games, such as [Atlas](https://atlas.boreale.dev), lets its visitors
mark theirs (owned, being played, finished) and keeps them in the browser, without
an account. This bridge can keep that list in the person's account here, so that
the site finds it on their other devices. The site has no access to the bridge: a
page of the bridge, which the person opens and where they press a button each
time, hands the list over in the browser.

This is the bridge's own, not a part of the Lantern specification. It follows the
rules of its § 24 (*Links from a web site*). *Settings › Web sites* (`[sites]`)
says which sites may ask, as for the list of the server's games.

## The page

The site opens, on a click, in a window that keeps its opener:

`/account/site-list/open?origin=https%3A%2F%2Fgames.example.org&state=…`

- `origin`: the site's, as a browser writes it, one of those the operator chose
  (`403` for another);
- `state`: 22 to 64 letters, digits, `_` and `-`, drawn at random for this time.

The person signs in if need be. The page names the site and says how many games
are kept from it. Opening it changes nothing and tells the site nothing. A bridge
that does not know this page answers `404`: a site cannot read that, and should
say what to look at while the window is open.

## The messages

Once the button is pressed, the two windows talk by `postMessage`, each to the
exact origin of the other. Every message has `"schema": 1`, `"lantern":
"site-list"`, the `state`, and a `step`:

| `step` | From | With |
|---|---|---|
| `kept` | the bridge | `token`: the version kept here (`null`: nothing is), `past`: those before it, the latest first, 200 at most, `list`: the document (`null`: none) |
| `keep` | the site | `token`: the one it was just given, `list`: the document to keep in its place |
| `stop` | the site | nothing: it changes nothing here, for instance because the list has a newer `schema` than it reads |
| `done` | the bridge | `token`: the version of what is now kept. The window closes |

- When another device wrote the list in between, the bridge sends `kept` again
  with what there is now, up to four times: the site joins again and answers.
- The site changes its own list on `done`, not before.
- The site has 30 seconds to answer.
- A site reads a message only from the bridge's origin, the window it opened and
  with its `state`, and drops any other.

## Joining the two lists

The bridge does not join them, the site does. It keeps the `token` of the last
time beside what the list was then:

- its `token` is the one kept here, or among `past`: it knows what changed on each
  side since, so that a game taken off on one device goes from the other;
- it is not: the list is of another account or another bridge, or was erased, or
  this device stayed away for too long. The site then only adds, and takes nothing
  off.

## The document

A JSON object with `schema` (an integer from 1), `format` (lowercase letters,
digits and `-`) and `games` (a list of objects, 50,000 at most), 8 MiB at most. The
rest is the site's: it is kept and given back as it is. Atlas's is
[A visitor's library](https://github.com/boreale-labs/Atlas/blob/main/docs/data-files.md#a-visitors-library).

## What is kept

One list for each site and account, in `site-lists.sqlite3`. The person sees the
sites, the number of games and the date under *My account*, erases a list there,
and finds it in [the copy of their account](account-export.md). The administration
does not show it. It goes with the account, and only the
[complete copy](administration.md#complete-copy) of the bridge holds it.
