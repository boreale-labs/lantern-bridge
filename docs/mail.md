# E-mail

Back to the [README](../README.md). The bridge can write to the people who use it. It is off until you set it, and
without it nothing changes: links and codes are handed over by hand, and nobody is asked for an address.

## What is sent

| Message | To whom |
| --- | --- |
| An invitation, with its address and its code | The address an operator types on the page of the invitation |
| *Your account is ready*, with the link to choose how to sign in | The address an operator types on the *Access* tab of the account |
| *Confirm your address* | The address a person types on their *Security* page |
| *Choose a new password* | The confirmed address of the account |
| New sign-in from an unknown browser, password changed, two-factor sign-in turned on, off or reset, address no longer used, account closed | The confirmed address of the account |
| What a person chose on *My notifications*: a message from the server, the answer to a request, new games, what they follow, at once or in a daily or weekly summary | The confirmed address of the account |
| *Confirm your address*, with a code to type | The address an operator types on *My account* |
| What an operator chose on *My notifications*: a problem of the bridge that begins or is over, sign-ins blocked, requests and messages, at once or in a summary | The confirmed address of the operator |
| A message you write to everyone or to consoles you choose, with its text, when you tick *By e-mail too* | Those of its readers who chose messages from the server *At once* |

Each is written in the language of its reader, among the fifteen of the pages, with a text version. A message holds no
tracking pixel and no rewritten link, and reads without its picture.

## With Resend

1. Open an account at [Resend](https://resend.com) (free up to 100 messages a day and 3,000 a month) and add a domain
   that is yours.
2. Copy the lines Resend shows (SPF and DKIM) to the place that manages the domain, and add one for DMARC:
   `_dmarc.example.org TXT "v=DMARC1; p=quarantine"`.
3. In the settings of the domain at Resend, leave *open tracking* and *click tracking* off: turned on, Resend adds a
   pixel and rewrites the links, and the bridge cannot prevent it.
4. Create a key with the permission *Sending access* only.
5. In *Settings › E-mail*, write the key, the address of the sender and the address of this server, in `https://`; turn
   the e-mails on and save. *Check the domain* reads the three lines, and *Try it* sends you a message.

6. Tell the bridge what comes back: see [the webhook](#the-webhook-of-resend) below. It is optional, and needs a server
   that answers from the Internet.

## With an SMTP server

Choose *Another service (SMTP)*, then the name of the server, its port and its encryption (587 with STARTTLS, or 465
with TLS), the user and the password. A server without encryption is only accepted without a user, for a relay on your
own network. The certificate of the server is always checked.

## In `config.toml`

```toml
[mail]
enabled = true
way = "resend"                         # or "smtp"
sender = "bridge@example.org"
name = "The living room"               # empty: the name of the server
reply_to = ""                          # optional; people see it
site = "https://bridge.example.org"    # the links of the messages start with it
# with way = "smtp"
host = "smtp.example.org"
port = 587
security = "starttls"                  # "tls", "starttls" or "none"
user = "bridge"
# with either way
chosen_a_day = 80                      # notifications and summaries, a day; 0: no limit
```

The key and the password are not in it. The page takes them, with the signing secret of the webhook, seals them on the machine (`mail.sqlite3`, with the key in
`seal.key`) and never shows them again; the export of the settings and the backup do not hold them. After a restore on
another machine, write the key again, and people confirm their address again.

## What each one chooses

With a confirmed address, the page *My notifications* of an account has a part *By e-mail*. For messages from the
server, answers to requests, new games, what they follow and the maintenances of the server, its person takes *No*,
*At once* or *In the summary*. Everything is on *No* at first, and an operator cannot turn it on for them.

- **The summary** leaves every day, or every Monday, at the hour the person picks, in their time zone. It says what
  they have not seen yet on the page; when there is nothing, nothing leaves.
- **What it says.** The names of the games (twelve at most, never one hidden by the strictest age limit, of the account or of any of its consoles), and that
  there is a message, not its text, but for [a message to many](#a-message-to-many) that its operator also sends by
  e-mail: it comes whole, instead of the word that says it is there. The summary only counts it.
- **A maintenance** comes with its hours and the words of the operator. The summary leaves out one that is over.
- **Quiet hours** hold what is sent at once, as on a device.
- **To stop them**, each carries a link to a page with one button, which works without signing in, and the headers that
  let a mail program show its own *Unsubscribe* (`List-Unsubscribe` and `List-Unsubscribe-Post`, RFC 8058). Both stop
  every message of this kind, summary included, and drop those that wait. The button of the mail program is pressed by
  the mail service, so it needs a server that answers from the Internet; the page only needs to open for its reader.
- **The security of the account is not a choice**: those messages always come.

The address of that page is a secret of the account. It only stops these messages: it opens nothing. It is in no log of
the bridge, and serves no more once the address changes. The log of a reverse proxy may keep it: leave
`/account/unsubscribe/` out of it, as [for the feeds](feeds.md).

## A message to many

*Messages › New message*, to everyone or to consoles you choose, has a box *By e-mail too*. The message goes to the
consoles and to the accounts' pages as ever, and its text, its image and its signature also leave by e-mail.

- **To whom.** Those who receive the message, chose messages from the server *At once* by e-mail, and have a confirmed
  address that takes mail. Nobody else: you cannot choose for them. The page says how many they are before you send,
  how many are told in their summary instead, and how many addresses take no more mail. It never says who.
- **How long it takes.** Such e-mails share `chosen_a_day` with the rest of what people chose, and leave after it. With
  80 a day, 200 people take three days; the page says so beforehand, and warns you when the message ends before
  everyone has its e-mail. Security and links never wait behind them.
- **When their turn comes**, the bridge looks again: who no longer wants these e-mails, removed their address, lost the
  right or the message, or whose message is over or erased, is left out. Quiet hours are waited for.
- **What becomes of it.** *Messages sent* shows how many e-mails left, wait, did not arrive or were left out, and the
  days that remain. *Stop* ends the rest: what left stays, and so does the message.
- **Once each.** A restart, a second press of *Send* or a message that goes on to later consoles never writes twice to
  the same account.
- **See the e-mail** opens it as a mailbox shows it; nothing leaves. A message whose priority is *Quiet* tells nobody it
  is there, so it cannot go by e-mail, and neither can one to a single person: they are told that it is there if they
  chose so.

The text waits sealed in `mail.sqlite3`, once for everybody, and is erased as soon as nobody waits for it.

## When an address refuses

An address may not exist any more, or its reader may call a message spam. Writing there again harms the domain that
sends, and Resend closes accounts for it. So the bridge stops by itself:

| What happened | What stops | What still leaves |
| --- | --- | --- |
| **The address refused for good**: it does not exist, it is closed, or Resend has it on its suppression list | Everything, the security messages and the link of a forgotten password included | The link that confirms an address, when its person asks for one |
| **Its reader called a message spam** | What the person chose: notifications and summaries, those that wait included | What concerns the security of the account and the link of a forgotten password: otherwise whoever holds the mailbox could silence them |
| A full mailbox, a server that is down, a message refused for its content | Nothing | Everything. The list of the last messages says that this one came back |

- **Its person** sees it on their *Security* page and on *My notifications*. They start it again by confirming the
  address once more, which proves that it works, or by giving another one.
- **An operator** never sees the address. *Settings › E-mail* says how many accounts are concerned, the list of the
  accounts can show them alone (*E-mails stopped*), and the *Access* tab of the account says since when and why, with
  *Write there again*. The journal keeps both moments, with the name of the account.
- **Resend keeps its own list.** An address that refused, or whose reader called a message spam, is also on the
  [suppression list](https://resend.com/docs/dashboard/emails/email-suppressions) of your Resend account, which then
  delivers nothing there, security messages and confirmation links included: after a complaint, the next one makes the
  address count as refused. Take it off that list before you write there again.

### The webhook of Resend

Resend knows the fate of a message after it left, and tells it to a webhook:

1. In *Settings › E-mail*, save the address of this server (`https://`). *What comes back* then shows the address of the
   webhook: `https://bridge.example.org/webhooks/resend`.
2. On the [webhooks page](https://resend.com/webhooks) of Resend, add this address with the three events
   `email.bounced`, `email.complained` and `email.suppressed`. The others are ignored.
3. Copy the *signing secret* Resend shows there (it starts with `whsec_`) to *Signing secret of the webhook*, and save.
4. To check it, write with *Try it* to one of the [test addresses](https://resend.com/docs/dashboard/emails/send-test-emails)
   of Resend: the one that bounces. Within a minute the list of the last messages says *came back*, and the page says
   when Resend last called.

This address must be reachable from the Internet, without a sign-in in front of it; it is the only one Resend needs.
Without a secret it answers 404, as a page that does not exist. With one:

- each call must be signed over its exact bytes, less than five minutes ago (so keep the clock of the machine right);
  the same event counts once;
- nothing is written before the signature is checked; a body over 64 KiB, or too many calls at once, is turned away;
- a call only acts on a message this bridge sent, to the address the account still has. The webhook of a Resend account
  hears of everything the account sends: what other programs sent is ignored.

A refusal shows on the page: the secret is not the one of this webhook, or the clock is wrong. When the bridge is off,
Resend calls again later, for more than a day.

### With SMTP

The bridge only knows what the server answers when it takes the message: when it says that the address does not exist or
is closed (`5.1.1`, `5.2.1` and the like), the address stops as above. A refusal about you, such as a sender or a relay
that is not allowed, stops nobody. What comes back later goes to the mailbox of the sender, which the bridge does not
read, and it never learns of a complaint: look at that mailbox now and then.

## How it leaves

- A message is written on the disk, sealed, before it is sent, so a restart loses none. It goes out by itself, one at a
  time, and is tried again after 30 seconds, 2 minutes, 10 minutes, 1 hour and 4 hours. After a day, or once its link no
  longer serves, it is given up.
- It is never sent twice: each carries an identifier that Resend knows for a day. With SMTP, a message whose
  connection broke right after it was handed over may have left: it is given up rather than tried again.
- When the service refuses the key or the sender, or its allowance is used up, everything waits and the bridge says so:
  on the page, on *Home*, in `/healthz` and on the status page.
- An account causes 20 messages a day at most, and three requests of a new password an hour.
- What people chose leaves after everything else, `chosen_a_day` a day at most: 80 by default, so that the 100 a day of
  a free Resend account keep room for links and security. What is over waits for the next day; with a larger allowance,
  raise it. As soon as an operator has an address, ten of them (a quarter at most of a smaller limit) are kept for
  [what goes wrong](#when-something-is-wrong), which leaves before the rest. An account gets ten notifications sent at once a day at most: the rest stays on its page.

## What is kept, and what is not

- An address is optional. Only its person sees it; an operator only sees that there is one. It is in no log, journal or
  backup. It is in the [copy of the account's data](account-export.md), and goes with the account.
- An address typed for an invitation serves that message only. It is erased with it once it left or was given up.
- The list of the last messages says their kind, their account and what became of them, for 30 days: never the address,
  nor a word of what they said.
- The account's last message, *Your account is closed*, waits sealed for a day at most, then its address is erased too.
- For an address that stopped: why and since when, next to the address, and gone with it. Of a call from Resend, only its
  identifier, for three days, so that it counts once. No log holds the address it is about.
- Of a message to many: its text, sealed, until the last one left; then only who it was for and what became of each, for
  30 days, or until the account goes. The pages show the counts alone.
- The address of an operator is only on their own page and in `mail.sqlite3`; it goes when they erase it, or with them.
- What each one chose is with their other notifications, in `notices.sqlite3`; the secret of the page that stops them is
  in `mail.sqlite3`. Neither is in the backup.
- Your mail service sees the address and the text of what it delivers, names of games included, as any does: its own
  terms say how long it keeps them.

## When something is wrong

An operator may be told by e-mail of what the home page lists under *Needs attention*. On *My account ›
Alerts by e-mail and RSS*, under *E-mail address*: type an address, then the code of eight digits that arrives there (it serves for 30 minutes, with five tries in ten). There is no link
to press, and this address never gives a new password: whoever reads the mailbox opens nothing.

What is urgent is then on *At once* (a source down, a disk nearly full, a failed backup, a damaged index) and the rest in
a daily summary. *My notifications* changes each line, for the operator alone, among what their role may open.

- **One message when a problem begins, one when it is over**, never a reminder in between; the summary lists what still
  goes on. A full disk, a failed backup and a damaged index are told at once; anything else once it has lasted ten
  minutes, so a source that blinks tells nobody. A problem is over once it was gone for five minutes.
- **No flood.** One that comes and goes has each new end told later than the last (one hour, six hours, a day), so it
  makes a few messages a day at most. An operator gets twenty of them a day at most.
- **When e-mail is what fails** (the service refuses, the day's allowance is used up, the address takes no mail), what
  was to come by e-mail goes to the devices where the operator [turned notifications
  on](administration.md#notifications-on-a-device), and stays on the page in any case. An alert that could not leave
  within six hours is dropped.
- **What it says.** The problem in the words of the home page, with the id of the source, and since when. No address,
  path, error text, person, console or game.
- The link that stops them stops them all, as for an account.

## A forgotten password

The page answers the same whether the account exists or not, and as fast. The link serves once, for 30 minutes, and
stops serving when the password changes. It ends every session, opens none: the person then signs in as usual, with
their two-factor code if they have one. An account that only signs in through your OpenID Connect provider gets no link.

The password of an account that holds a role is not reset this way, or whoever holds the mailbox would hold the
server: somebody who manages the roles sets it on the account's *Access* tab, or run
`lantern-bridge account password <name>` on its machine.
