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
```

The key and the password are not in it. The page takes them, seals them on the machine (`mail.sqlite3`, with the key in
`seal.key`) and never shows them again; the export of the settings and the backup do not hold them. After a restore on
another machine, write the key again, and people confirm their address again.

## How it leaves

- A message is written on the disk, sealed, before it is sent, so a restart loses none. It goes out by itself, one at a
  time, and is tried again after 30 seconds, 2 minutes, 10 minutes, 1 hour and 4 hours. After a day, or once its link no
  longer serves, it is given up.
- It is never sent twice: each carries an identifier that Resend knows for a day. With SMTP, a message whose
  connection broke right after it was handed over may have left: it is given up rather than tried again.
- When the service refuses the key or the sender, or its allowance is used up, everything waits and the bridge says so:
  on the page, on *Home*, in `/healthz` and on the status page.
- An account causes 20 messages a day at most, and three requests of a new password an hour.

## What is kept, and what is not

- An address is optional. Only its person sees it; an operator only sees that there is one. It is in no log, journal or
  backup. It is in the [copy of the account's data](account-export.md), and goes with the account.
- An address typed for an invitation serves that message only. It is erased with it once it left or was given up.
- The list of the last messages says their kind, their account and what became of them, for 30 days: never the address,
  nor a word of what they said.
- The account's last message, *Your account is closed*, waits sealed for a day at most, then its address is erased too.
- Your mail service sees the address and the text of what it delivers, as any does: its own terms say how long it keeps
  them.

## A forgotten password

The page answers the same whether the account exists or not, and as fast. The link serves once, for 30 minutes, and
stops serving when the password changes. It ends every session, opens none: the person then signs in as usual, with
their two-factor code if they have one. An account that only signs in through your OpenID Connect provider gets no link.

An operator's password is not reset this way, or whoever holds the mailbox would hold the server: run
`lantern-bridge operator reset` on its machine.
