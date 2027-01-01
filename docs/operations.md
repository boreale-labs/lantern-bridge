# Operating the bridge

This page is for whoever keeps a bridge running: a hardened install, the
container, backups and restores, the index, sources that stop answering,
updates, access to the administration pages, and the first things to check
when something is wrong. The README says what each page does; this page says
how to run the bridge without surprises. Settings are in `config.toml`, in
the configuration folder (`/config` in the container). Every example below
is a hardened default: loosen one only on purpose.

Nothing is released yet. The bridge runs from the development image,
`ghcr.io/boreale-labs/lantern-bridge:dev`, which follows every change and can
break, or from a checkout (see the README).

## 1. Hardened install

- **Run it as the unprivileged user.** The image runs as uid and gid
  `10001`. The configuration folder must be writable by that user, and
  nothing else needs to be:
  ```sh
  mkdir -p config && sudo chown 10001:10001 config && chmod 0700 config
  ```
- **Mount the libraries read-only.** A folder you only read stays `:ro`; the
  hashes are computed in place. Open a folder to changes (`writable = true`)
  only when you want the pages to delete files or convert them.
- **Lock the container down.** The bridge writes nowhere but `/config`:
  ```yaml
  # compose.yaml
  services:
    bridge:
      image: ghcr.io/boreale-labs/lantern-bridge:dev
      ports: [ "127.0.0.1:8080:8080" ]   # reached through the proxy below
      volumes:
        - ./config:/config
        - /srv/games:/games:ro
      read_only: true
      tmpfs: [ /tmp ]
      cap_drop: [ ALL ]
      security_opt: [ "no-new-privileges:true" ]
      restart: unless-stopped
  ```
- **Keep it private by default.** Leave `public = false` (the default): every
  library route then needs a paired device. Pair devices with
  `docker exec <container> lantern-bridge invite` and approve them on the
  pages. `public = true` is for a network you trust only.
- **Put HTTPS in front.** Serve the pages and the library through a reverse
  proxy that terminates TLS. Then, in `config.toml`:
  ```toml
  trusted_proxies = ["172.17.0.0/16"]   # the addresses the proxy connects from
  admin_hosts = ["bridge.example.org"]  # the name the proxy forwards
  announce_port = 443                   # the port clients use (the proxy's)
  ```
  Find the proxy's real address in the bridge's log before you trust it.
  Only addresses in `trusted_proxies` may set `X-Forwarded-For` or
  `X-Forwarded-Proto`; keep the bridge reachable only through the proxy and
  have the proxy strip those headers from clients.
- **Without a certificate, on your network only.** *Settings › Access › Accept
  consoles without HTTPS on the local network* (`plain_http = true` in
  `config.toml`, off by default) lets an app that offers it reach the bridge
  over `http://`, after it has warned its user. Whoever is on that network can
  read what passes and change what a console downloads and installs. A request
  from the internet is refused (403 `https_required`), and so is one forwarded
  by a proxy that `trusted_proxies` does not name: a proxy has to be named and
  to send `X-Forwarded-For` and `X-Forwarded-Proto`. The Health page and the
  home page say which line to add when a request is refused. A bridge with no
  `https://` address is not announced to the network.
- **Narrow the administration pages.** `admin_lan_only = true` (the default)
  limits them to private addresses. Add `admin_allow = ["192.168.1.0/24"]` to
  name the networks you use. Docker's userland proxy can show every request
  as coming from the gateway, which makes `admin_allow` protect nothing; then
  the password is the defence, so use a strong one.
- **Keep secrets in the environment.** A password, a token or a client secret
  is read from a variable named in the settings (`password_env`,
  `secret_env`), never written in `config.toml`. Pass the variables with
  `docker run --env-file` or your orchestrator's secret store, and keep the
  file out of the backup and out of Git.
- **Leave what you do not use off.** Metrics (`metrics = false`), the
  announcement (`announce`), the update check (`update_check`) and Atlas
  (`atlas`) are configurable. Atlas is on by default and makes one daily
  `GET` to `raw.githubusercontent.com`; set `atlas = false` if the bridge
  must contact nothing outside your sources. *Settings › Games › Game details* reads it again at once.
  The bridge also reads Bivouac's list of homebrew once a day: *Turn off* in
  *Homebrew* stops it.
  The eShop's screenshots and description (`nlib`) are off by default: turned on, the
  bridge asks `api.nlib.cc` about each Switch game no source describes, one at a time.

### Announcement behind Docker

The bridge announces itself over multicast DNS (`_lantern._tcp`) and answers
a UDP datagram on port 47115. Docker's default bridge network keeps both
inside the container, so clients on the LAN will not find it. Two ways out:

1. **Type the address.** Leave the announcement on or off as you like, and
   give clients `https://bridge.example.org`. This is the hardened choice:
   nothing has to be published on the LAN.
2. **Publish it from the host's Avahi.** Keep the bridge on the default
   network, and let the host advertise the service. Create
   `/etc/avahi/services/lantern.service`:
   ```xml
   <?xml version="1.0" standalone='no'?>
   <!DOCTYPE service-group SYSTEM "avahi-service.dtd">
   <service-group>
     <name replace-wildcards="yes">Lantern Bridge on %h</name>
     <service>
       <type>_lantern._tcp</type>
       <port>443</port>
       <txt-record>uid=…</txt-record>
       <txt-record>path=…</txt-record>
       <txt-record>v=…</txt-record>
     </service>
   </service-group>
   ```
   Fill the three TXT values with the ones the bridge announces (run
   `avahi-browse -rt _lantern._tcp` from another LAN machine after a first
   start with `network_mode: host`, and copy them), then
   `systemctl restart avahi-daemon`. The file is static: if the bridge's uid
   changes, update it. Check the result with `avahi-browse` before you rely
   on it.

Do not use `network_mode: host` for the bridge itself just to get the
announcement: it removes the network isolation that the lock-down above
relies on.

### The arrival folder

Optional, off by default. Drop the copies of your own cartridges and games in one folder: the bridge checks them, names them and files them in a folder of the library, and sets aside what it cannot file. Nothing is deleted or written over.

- Mount the arrival folder and the folder of the library under **one** parent, both writable by the bridge's user (uid `10001` in the image). With two mounts, each file is copied instead of renamed:

  ```yaml
  volumes:
    - ./config:/config
    - /srv/lantern:/data   # /data/arrival, /data/games
  ```
- Allow changing files in that source (*Sources*), then turn it on in *Settings › Games › Arrival folder*. *Library › Arrivals* shows what waits, what was filed and what was set aside.

[Everything about the arrival folder](sources.md#the-arrival-folder).

## 2. Backup and restore

Back up the settings, the index (with the hashes already computed) and the
activity history. Pairings are not in the backup, so devices pair again after
a restore.
The logo the pages keep goes with the settings.

- **From the pages:** *Settings › Backup* downloads a zip (owner role).
- **From the command line, while the bridge runs.** The archive lands in the
  configuration folder (`./config` on the host), so move it somewhere else
  straight away. It contains no secret: passwords stay in the environment.
  ```sh
  docker exec bridge lantern-bridge backup -o /config/backup-$(date +%F).zip
  mv config/backup-*.zip /srv/backups/
  ```
- **Schedule it** in `config.toml`, or in *Settings › Scheduled backup*. Off
  by default, because it writes to the disk:
  ```toml
  [backup]
  enabled = true
  every = "daily"       # or "weekly" (Mondays)
  hour = 3              # local time of the machine, 0 to 23
  keep = 7              # archives kept, 1 to 365
  directory = "backups" # optional; relative to the settings' folder (/config in the container)
  ```
  At the hour, the bridge writes `lantern-bridge-backup-YYYYMMDD-HHMMSS.zip`
  (first as a hidden `.partial` file) and reads it back as a restore would:
  manifest and `schema`, settings, zip integrity and `PRAGMA integrity_check`
  on each database. Only a good archive is kept, and only then are the oldest
  beyond `keep` deleted; nothing else in the folder is touched. A bridge that
  was off at the hour makes the missed backup when it starts. A failure is
  retried an hour later and shows as a `backup_failed` journal line, a
  `backup` warning in `/healthz`, and an item in *Home*. In a container,
  the archives sit in `./config/backups` on the host: copy them off the machine
  (for example with a cron job that moves them to `/srv/backups`).
- **Restore:** stop the bridge, then restore the archive into the configuration
  volume:
  ```sh
  docker stop bridge
  docker run --rm -v ./config:/config lantern-bridge restore /config/backup-2026-12-20.zip
  docker start bridge
  ```
  The restore refuses an archive of a newer schema. It keeps what it replaces
  beside each file as `<name>.before-restore`: once the bridge runs correctly,
  remove those files from `/config`.
- **Test a restore** on another folder at least once a quarter: restore into
  an empty `config` folder, start the bridge there, and check the library and
  the settings. A backup you have not restored is a guess.

### Complete copy, with the accounts and the pairings

The zip above holds neither the accounts nor the pairings. A complete copy
holds all that nothing else gives back, and everything this guide calls "not in
the backup": accounts, pairings, tokens, messages, requests, saves, telemetry,
the sealed secrets with their key. After a lost disk, the bridge comes back on
another machine and no console pairs again.

- **Make your recovery key** in *Settings › Backup*, or with
  `docker exec bridge lantern-bridge recovery-key`. It is shown once and the
  bridge keeps only its public half. **Without this key nobody can read the
  copies, you included:** put it in a password manager or on paper, away from
  the machine.
- **From then on the schedule above writes complete copies**, named
  `lantern-bridge-backup-YYYYMMDD-HHMMSS.age` ([age](https://age-encryption.org/v1)
  format). Each one is restored in a scratch folder before it is kept. The folder
  also gets `lantern-bridge-access.age`, rewritten within a minute of a change of
  access: take it with the copies.
- **Try it with your key** now and then: *Try a restoration with my key* on the
  same page, or `lantern-bridge restore --check FILE`. Nothing is changed.
- **On another machine:** stop the old bridge first, put the copy and
  `lantern-bridge-access.age` in the new `config` folder, then:
  ```sh
  docker run --rm -it -v ./config:/config lantern-bridge restore /config/FILE.age
  ```
  It asks for the key (`--key-file` reads it from a file). It refuses while the
  old bridge still answers, and a bridge that meets its twin later says so on
  *Home* and in `/healthz`.
- **After it:** nothing that was waiting to leave (e-mail, webhooks, scheduled
  messages) leaves again. With `lantern-bridge-access.age`, what was revoked since
  the copy stays revoked. Without it, the bridge cannot know: it closes the old
  invitations, and *Home* asks you to look at the accounts, consoles and tokens.
- **Not in it:** the games, `prod.keys`, your reverse proxy's certificate, the
  environment variables, and what the bridge downloads or measures again.

**Off the machine.** *Settings › Backup › A copy off this machine* also sends each complete copy to S3, WebDAV (Nextcloud) or SFTP, sealed, and reads it back. On a new machine, `lantern-bridge restore --from <address>` fetches it: see [a copy off this machine](administration.md#a-copy-off-this-machine).

## 3. Index integrity

The index (`index.sqlite3`) holds the hashes; a large library takes hours to
hash again. The bridge checks it on start and then once a day with SQLite's
`quick_check` and the rules its rows must follow.

- A **damaged file at start** is set aside as `index.sqlite3.corrupt-<date>`
  and rebuilt from the sources. Nothing is lost, but the next scan hashes
  again. Keep the `.corrupt-*` file for a few days in case you need it, then
  delete it.
- **Damage found while the bridge runs** makes the health check fail
  (`/healthz` and *Home* say so). Stop the bridge, back up the
  configuration folder, then restart it: the start check sets the damaged
  file aside.
- After any restore or rebuild, `lantern-bridge status` shows the hashing
  progress and `lantern-bridge rehash` computes the hashes again, for every
  title or for one (`rehash --title <id>`).
- **The files read once more.** With each new file's hash, the bridge also works
  out the hashes of its 4 MiB parts, so that an app can check a download as it
  comes. The files hashed before it did are read again once, by itself: slowly,
  slower still while something is being downloaded, and never at a shop or in a
  slow folder. A restart goes on with the next file. *Diagnostic* says how much
  is left.

## 4. Sources that stop answering

A source is checked on each scan: a folder must exist, a shop must answer
its listing (read about every five minutes), and an AeroFoil must accept its
login. A source that goes quiet shows up in four places, so you do not have
to watch the pages:

- *Home* and the menu dots (red when broken, amber when worth a look);
- the health check (`/healthz`, and `lantern-bridge status`);
- the notifications, if you set an address in *Settings* (`notify`): a short
  text when a source stops answering and another when it is back;
- MQTT, if configured: the `problems` topic counts the checks that are not
  good, and `state` lists each source up or down.

What to do: first check the source itself (the disk is mounted, the shop
answers from the bridge's host, the AeroFoil login still works), then look at
the source's entry in *Sources* for its last error. A source you no longer
use can be removed there.

Free space on the state volume is checked too: the health warns below
`low_disk_mb` (500 MiB by default) and fails below 20 MiB. A folder full of
games is not a fault; its room is shown, not judged.

### A shop with a self-signed certificate

When no authority the bridge knows vouches for the certificate of an `https://`
shop (often the case of an Ownfoil at home), the bridge does not read the shop
and sends it nothing, not even the login. *Sources* then shows the fingerprint
of the shop's key and three choices:

- **Trust this time**: the bridge accepts this key until it restarts.
- **Pin this key**: the bridge always accepts it (`pin_spki` in the
  configuration).
- **Refuse**: the bridge sends nothing to this shop and stops asking
  (`refuse_spki`). As long as you choose nothing, nothing is sent either.

Someone between the bridge and the shop would look just the same: compare the
fingerprint before you accept it. On the shop's machine, this command prints it:

```sh
openssl x509 -in cert.pem -noout -pubkey | openssl pkey -pubin -outform der | openssl sha256
```

Once a key is accepted, the bridge accepts only that one. If the shop shows
another, the bridge stops reading it and asks you again; a certificate renewed
with the same key stays accepted. Every choice can be changed on the same page.
A shop whose certificate is recognised works as before, with nothing to decide.
These rules are the bridge's own; the Lantern specification does not cover them.

### The games of the shops, kept on the bridge

A game a console takes from a shop is read there only once. Each part that
arrives is checked, kept on the disk of the bridge, and sent from there to every
console that asks for it, even while the rest is still arriving. A kept game
goes on being served while its shop is off. The files of your folders are never
copied.

- **Room.** A fifth of what is free on the disk, unless you give a size in
  *Settings › Kept games*. A tenth of the disk always stays free, whatever size
  you give.
- **When there is no room left.** The games the fewest consoles asked for lately
  go first, and never one that is being downloaded. A game asked for less than
  all the kept ones is passed on without being kept.
- **Always here.** Pin a game on its page in *Library*: the game, its newest
  update and its DLC are read before anybody asks, and never make room for
  others. *Library › Kept games* lists what is here, and why.
- **New updates.** An update for a game that three consoles or more have is read
  here at night, between 1 and 7, so that nobody waits for the shop. Give other
  hours with `ahead_from` and `ahead_to` (the same one twice: at any time), or
  `ahead = false`.
- **A slow folder.** A folder on a NAS over a slow network can be kept like a
  shop: *This folder is slow* in *Sources*, or `slow = true` in its
  `[[sources]]`.
- **Where.** In `cache/`, in the state folder. If many consoles download from
  you, give a folder on a fast disk (in a container, mount it first), rather
  than a network share.
- **Backups.** The kept games are not in them: the shops still have them. Leave
  `cache/` out if you copy the state folder yourself.

```toml
[cache]
enabled = true
gib = 0                      # 0: a fifth of what is free
ahead = true                 # the new updates, before anybody asks
ahead_from = 1               # between these hours
ahead_to = 7
directory = "/data/games"    # optional
```

Turning this off, or choosing another folder, deletes what was kept.

### A RomM server

If the bridge can mount RomM's library read-only, add its `roms/switch` as a
folder: that is the fastest way, and it works with RomM off. Otherwise add RomM
itself (5.3 or later):

1. In RomM, make a user for the bridge, without the administrator role, and
   create an API token for it with two rights and no more: `roms.read` and
   `platforms.read`.
2. Put the token in an environment variable of the bridge and give the name of
   that variable in *Sources* (`token_env`). The token itself is written
   neither in the configuration nor in a log.

The first read passes the whole Switch library through the bridge once, at
`remote_rate`, to compute the hashes, and RomM notes each file as a download in
its own log. When RomM is off, the other sources go on as usual and its games
can be downloaded again once it is back. Packages cut in parts, archives and
homebrew are left out: *Ignored files* says why for each. A `.nup` is served as
it is from a folder, once the bridge has read its header.

A game whose name carries no title id is known by the header of its package,
which the bridge reads in a few small requests (RomM notes each as a download).
It works for any shop, and needs no key. A cartridge dump (XCI) and a package
without a ticket usually do not say which game they are: add `[title id]` to
their name. Or, as an administrator, press *Choose the game* on *Library ›
Ignored files*: search for it by name or type its id, and say whether the file
is the game, an update or a DLC. The file is not changed. The choice holds
until you remove it or the file is replaced, is not used if the file turns out
to say another game, and is in the backup.

The bridge also takes what you chose in RomM for each game: its name, text,
genres, publisher, date, cover, screenshots and age ratings. They come before
what Atlas says; when several sources describe a game, each field comes from the
first one, in the order of *Sources*, that has it. A name RomM only read from
the file is not taken, and an age rating counts only when RomM names the
organisation that gave it. The images pass through the bridge, and the token
never goes to a console or a phone.

If RomM's folder is already a source, add RomM too and tick *Take only the
sheets and the covers* (`files = false`): the files are then read on the disk,
and RomM is asked for the sheets only. A button in *Sources* switches from one
to the other later.

### Another bridge, or a Lantern server

Your bridge can show the games of another one: that of a relative, or yours in
another place. In *Sources*, choose *Another bridge, or a Lantern server*, give
its `https://` address, and press *Add*. The page shows a code: somebody who
runs the other server approves it in *Pairings*, for the account of their
choice. With an invitation, paste its link instead: there is nothing to
approve.

Your bridge then has the rights of that account and no more: an age limit, a
pause or a hidden game over there counts here, and when the access is taken
back its games leave your library at once. When the other server is only off,
its games stay listed, and those kept here are still sent.

A game goes through one bridge only: those the other one takes from yet another
server are left out, so two bridges can read each other. A bridge open to
everybody (`public`) reads no other. The access is sealed in `links.json`,
beside the settings. The complete copy holds it, the zip does not: after
restoring a zip, connect again.

When that bridge is somebody else's, say so when you add it: its games are
shown to nobody before you choose who. The page *Linked bridges* says, for
each bridge, what you give it, what you receive and who sees it, and cuts the
link. [How linked bridges work](linked-bridges.md).

The other way round, that bridge can be a **mirror** of yours, or yours of it:
it keeps copies of the games your consoles ask for the most, and gives them
itself. On the card of the source, *Serve its files as a mirror*; on the bridge
whose games they are, *Sources › Mirrors*, then *Accept*. A machine can also do
only that. Accept only a machine you trust: it holds whole games. [How mirrors
work](mirrors.md).

When your bridge is down, a console goes on taking its games from your mirrors,
with a **pass** it got at its last visit, good for 7 days. A pass cannot be
called back: a console you revoke may go on until its pass ends, at a mirror
that does not reach your bridge. The number of days is in *Settings › While
this bridge is down*. After a restoration, every pass given before is worth
nothing. [What the consoles still find](mirrors.md#while-your-bridge-is-down).

Two bridges can also **stand in** for each other: each leaves a sealed copy of
itself with the other, and the day a machine breaks, the other starts its
bridge again, with the same accounts and consoles. Choose what you leave in
*Sources › Standby*, and have it accepted over there. Nothing takes over by
itself: it takes your recovery key (section 2). [How the standby
works](standby.md).

### Homebrew from Bivouac and other sources

*Homebrew* reads [Bivouac](https://boreale-labs.github.io/Bivouac/), a public
list of homebrew, once a day. Nothing of it reaches the consoles before you
choose it: *Choose homebrew* shows each one with its known risks first, its
level, what it needs, and what to use instead when its author has stopped. One
that may damage a console or open it to others is offered only once you tick
that you have read why.

The bridge takes each file once from its author, checks its size and its
SHA-256, keeps it, and serves it to every console from its own disk. A file
that is not the one described is not served. If a serious risk becomes known
later, the homebrew is withdrawn from the consoles and *Home* says so: you
decide.

*What it offers by itself* can offer everything from a level up; those with a
known risk stay out unless you say otherwise. *Turn off* stops the reading and
keeps your choices.

*Add a source* takes the address of any other source in the same open format.
The page first shows its name and its host: nobody but its publisher answers
for it. An address in your own network is refused unless you say that it is
yours. Some homebrew is installed by hand, because its files go where a server
may not write: its page says so. Your choices are in `homebrew-choices.json`,
which both backups hold.

## 5. Updates

Nothing is released yet, so an update is a newer development image:

1. Back up (section 2).
2. Download it: `docker compose pull`.
3. Restart: `docker compose up -d`.

`dev` moves with every change. To choose when to update, or to go back when one
breaks, name the image of one commit,
`ghcr.io/boreale-labs/lantern-bridge:sha-<commit>` (the first seven characters);
it is kept for 30 days. From a checkout, run
`git pull && git submodule update --init --recursive` instead, then restart.

Settings saved on the pages apply without a restart. Only the address and port
the server listens on (`--host`, `--port`) need one. Before an update, keep a
backup you can restore: a restore refuses an archive of a newer schema, so a
downgrade means restoring an archive made by the older version.

The bridge checks GitHub once a day for a newer release and says so on
*Home* (`update_check = false` turns it off). It downloads nothing.

### While you work on the server

To change a disk or move the games, put the bridge in maintenance rather than
stop it. The consoles are told, keep their library, let their downloads wait
and go on by themselves afterwards, a few at a time.

Begin it, plan it or end it on the page *Health and logs › Maintenance*: how
long, a few words for the players, and how many consoles are downloading. Every
page says so at its top while it lasts. The command does the same:

```sh
docker exec bridge lantern-bridge maintenance on --for 2h --text "Back at 11 pm"
docker exec bridge lantern-bridge maintenance on --at 21:00 --until 23:00
docker exec bridge lantern-bridge maintenance status
docker exec bridge lantern-bridge maintenance off
```

- What was downloading goes on for 15 minutes (`--grace`), then waits.
- It is over by itself at the end you give, unless you add `--stay`. Without an
  end it is over after 24 hours. A restart changes nothing of it.
- The pages, `/healthz` and the API stay open, and a console whose account has
  the scope `admin` still reads the library.
- A source that does not answer meanwhile makes no incident and sends no alert
  about it before the end. A full or failing disk is still told at once.
- Those who chose it in *My notifications* are told a day before (`--warn 1h`,
  `--warn never`), again if the hours change, and that it is over if their console
  had to wait.
- Keep the bridge running if you can: a console that finds nothing at all cannot
  know why.

## 6. Access to the administration pages

The first start writes a one-time **setup code** to the log (look for
`setup code`). Enter it with the name and a strong password for the owner.
`/admin/start` walks an empty bridge through its first source, its first read
and its first pairing. It first asks what the bridge is for, and a bridge without games is asked for no source. Then:

- **Roles.** Read-only sees *Home*, the library and the activity; manager adds
  the journal, the devices and the accounts; administrator adds the sources, the
  settings, the logs and the developer page; owner adds making and giving roles,
  the backup and the export and import of settings. Give each account the lowest
  role it needs, and take a role back from whoever no longer needs it. The owner
  can also make other roles from chosen permissions (*Settings › Roles*), and
  give them to accounts or to the groups of a single sign-on; nobody gives a
  right they do not have.
- **Sessions.** *Settings › Sessions* lists who is signed in, from where. End a
  session you do not recognise; a session ends by itself after 30 idle
  minutes (8 hours at most).
- **Sign-in limits.** Five wrong passwords in five minutes from one address,
  or thirty in fifteen minutes for one name, block further attempts for a
  while; the journal logs the block without the address.
- **Two-factor sign-in.** Everybody can turn it on for themselves, from *My
  account* or *Security*: after the password, the pages ask for a six-digit code
  from an authenticator app or a password manager such as 1Password. Ten
  recovery codes, shown once, stand in for a lost phone. *Settings › Two-factor
  sign-in* makes it compulsory for the accounts with a role, or for everyone,
  after the days you give (`[two_factor]`). Consoles and API tokens are not
  concerned. A change that matters (roles, access, tokens, backup) asks for the
  password or the code again ten minutes after the sign-in. For somebody who
  lost everything, an administrator resets the account on its *Access* tab
  (somebody who holds no less than it, when it has a role); from the machine,
  `lantern-bridge account reset-two-factor <name>`. The clock of the machine has
  to be right. The secrets are sealed with `seal.key`, beside the settings and
  in no backup; `LANTERN_BRIDGE_SEAL_KEY` names another file (32 random bytes in
  base64) to keep it elsewhere. Without its key the codes no longer work, and
  the recovery codes still do.
- **Passkeys.** On the same pages, everybody can add passkeys: they sign in
  with a fingerprint, a face or a PIN, without a password nor a code, and a
  password manager such as 1Password keeps them on all their devices. The
  pages need an https address by name, with a certificate the browser trusts
  without a warning: an IP address or plain http does not do. A passkey
  belongs to that name: if the name of the server changes, sign in with the
  password and add a new one. Behind a proxy, `trusted_proxies` has to be set,
  so that the server knows the name you opened. The commands above and the
  reset in the pages remove the passkeys too.
- **Sign in through a provider.** With an authentication proxy, set
  `[sign_in.proxy]`, and `trusted_proxies` (the mode refuses to start
  without it). With OpenID Connect, set `[sign_in.oidc]` with `issuer`,
  `client_id`, `secret_env` and `public_url`; the provider's redirect address
  is `<public_url>/admin/login/oidc/callback`. Map the provider's groups to
  roles in `[sign_in.roles]`, and set `local = false` once every person signs
  in from outside, so no password form is offered. A person from outside
  gets in with the role of their groups; *My account* lets them make their
  account, tied to who the provider or the proxy says they are and never to
  a name, and an account that exists is tied from its *Security* page.
- **The journal** records changes (who, what, when) without paths or secrets.
  Export it from the pages (`/admin/activity/export`) when you need to keep
  it. It is on the *Activity* page, under what is going on, and six filters
  sort it: files, consoles, accounts, messages, sign-ins, bridge. The
  *Traffic* tab has the rates, the machines and the last days.

### Invite someone

- **One form.** *Accounts › Invite someone* asks for a name and what the person
  may do, and makes the account and its invitation together. For somebody who
  has an account already, use *Add a console* on their page: the console gets
  the rights of that account.
- **What to give.** The page then shows the address of the server, a code, and
  a QR code that opens both on a phone. An invitation is for one console and
  seven days unless you say otherwise under *Options*. Whoever has the code can
  use it, so give it to that person only; *Revoke this invitation* stops it at
  once.
- **The address is the one you opened the pages at.** Open them at the address
  the consoles use, not at `localhost`: the page says so when it has no address
  to give.
- **It follows the console.** Leave the page open: it says when the console has
  paired.

### The accounts' own pages

- **Open an account to its person.** On the *Access* tab of the account's page,
  *Make a link* gives a link that works once, within seven days. The person
  chooses a password there, or signs in through your OpenID Connect provider.
  At `/account` they see their devices and their activity, and approve a new
  device for themselves, within the account's rights. They never reach
  `/admin/`.
- **Use a certificate browsers accept.** These pages answer wherever the
  library does, `admin_lan_only` or not, and refuse `http://` from another
  machine. Give the proxy a certificate from a public authority; for a server
  only your network reaches, the authority's DNS challenge gives one without
  opening a port. Nobody should type a password after a browser warning:
  approve their device yourself, or give an invitation code.
- **Provider.** With OpenID Connect, also register
  `<public_url>/account/login/oidc/callback` as a redirect address.
- **Status page.** `/status` tells people whether the bridge works: each
  service, since when, and the recent incidents, with no address, file, version
  or name. Those who signed in to an account see it; *Settings › Access*
  (`status_page`: `accounts`, `everyone` or `admins`) opens it to everyone or
  keeps it for the administrators, who have it with the details in *Health and
  logs*.
- **Activity.** `[account_pages]` holds `activity_days` (30 by default, 0 to
  90; 0 keeps nothing) and `enabled` (`false` closes the pages). For each
  download, the list also holds the versions and when each was last downloaded;
  the page says so. The administration pages do not show this list, but it is
  in `diary.sqlite3`, which you can open: tell the people who use the server.
  With their agreement, *Statistics* reads the downloads in it (see
  *Telemetry*). The same page shows each person how much their consoles took,
  how fast, and what of the server held them back, over 24 hours, 7 days or as
  long as the activity is kept; their *Erase my activity* erases it too.
- **A copy of their data.** *Download a copy*, on their page, gives everything
  the bridge keeps about the account in a ZIP file: devices, activity, messages,
  requests, save backups, app backups and telemetry. It holds no password and no
  code, and names no administrator. It does hold the last network address of
  each device, and everybody who shares the account can take it.
- **On the console.** A Lantern app that asks for the right `account` shows the
  same account, devices and activity, and can erase the activity. *Full* and
  *Child* have this right; *Guest* does not. A device paired before its app
  asked for it has to pair again. Any device can sign itself out: its access
  ends on the server too.
- **Backup.** The backup holds neither the passwords (`people.json`) nor the
  activity. After a restore, give new links.

### Messages

- **What they are.** A person writes to you from their Lantern app or from
  `/account`, and you answer in *Messages*. You can also announce something to
  every account. The administrators and the owner read these conversations; the
  managers and the read-only accounts do not. Each account sees only its own.
- **Beyond the text.** A message can have a title, bold words, lists, an image
  and a priority, and be shown in the list, as a notification, as a banner or on
  the full screen. Up to three buttons open a game, an update, a homebrew, a
  screen of the app or a link, or ask a question: *Messages* then counts the
  answers and says who gave them. A preview shows the result before you send. An
  app that cannot show all this shows the text. `rich = false` in `[messages]`
  turns it off.
- **The editor.** *New message* shows the text as it will look (it can be pasted
  from elsewhere, and undone), with the console's screen beside it, dark or
  light, and what is missing before it can go. What you write is kept on the
  bridge as you type, for you alone: your drafts wait in *To send*, and are
  erased when nobody touches them for `days` days.
- **Try it first.** *Send it to me first* gives the message to the account you
  choose, and to nobody else. When somebody answers a question, the
  notifications say so, never what was answered.
- **Later.** *When it leaves* takes a day and a time, in your own time zone. Who
  receives the message is worked out when it leaves. If the bridge is off then,
  it sends the message when it is back, up to an hour late; after that the
  message waits in *To send* until you decide. A restart never sends it twice.
- **Ten seconds to cancel.** What you send from the editor leaves ten seconds
  later: *Cancel the sending* makes it a draft again. The other administrators
  see in *To send* what waits, and can stop it.
- **Templates.** *Keep it as a template* keeps the text, the buttons and how the
  message is shown, to start another from. Four come with the bridge. The
  templates are in the backup; the drafts and what waits are not.
- **Seen, or not.** *Messages sent* shows each announcement with who saw it and
  who answered, and *Statistics* sums them up. Only people who agree say what
  they saw, in their app or with *Say which messages I saw* on their page: the
  account and the minute, nothing else. The others are “not known”, never “not
  seen”. *Stop and erase* erases what was said. `views = false`, or turning the
  messages off, erases every view and every agreement.
- **Reminding.** Under a message in *Messages sent*, buttons write to those who
  have not seen it, who have not answered or who gave an answer: they open
  *Write to consoles you choose* with that filter, and the message is still
  yours to write. Nothing is ever sent by itself. A reminder reaches only the
  people who also agreed to be chosen for messages, in the telemetry of their
  console; the button says how many. "Not seen" is said only of those who share
  their views. If you add another filter, the consoles that may not be named
  are no longer looked at: the two together would say who they are.
- **Who may write.** A new account with the *Full* or *Child* preset. An
  account made before messages existed has no such right until you tick it in
  *Messages*, and its devices then have to pair again: a paired device never
  gains a right by itself. An invitation made before keeps the rights it had.
- **Being told.** The journal, the notifications and MQTT say who wrote and
  from which device, never the text.
- **Limits.** `[messages]` holds `enabled` (`false` turns them off), `days`
  (90 by default, 1 to 365: a message is erased after), `kept` (500 in each
  conversation), `per_minute` (10) and `per_day` (100) for what one account
  may write.
- **Erasing and backup.** Deleting an account erases its messages. The backup
  does not hold any of them (`messages.sqlite3`, `messages-handled.json`,
  `sendings.sqlite3`, `outbox.sqlite3`): after a restore on a new machine, the
  conversations are gone.

### Game requests

- **Who asks for what.** A Lantern app can ask for a game the library does not
  have. *Game requests*, in the menu, has a line for each game, with who asked
  and when; *Home* shows the latest ones. The page of an account has its own
  requests, and the person sees them on `/account`, where they can take one
  back.
- **Answering.** *Decline* has room for a word to explain, *Write* opens a
  message, and *Mark as added* is for a game the bridge does not see. Each
  answer goes to everybody who asked, or to one person from the page of their
  account, and is final. A request closes by itself when the game arrives in
  the library.
- **Who can ask.** An account with the right to ask for games: the presets
  *Full* and *Child* have it, *Guest* does not.
- **Asking a friend.** *Ask a friend* passes a request on to the bridge of
  somebody else, one at a time: it reads the name of the game and that of your
  bridge, never who asked. A linked bridge that asks you for a game has its own
  line. [How it works](linked-bridges.md#ask-a-friend-for-a-game).
- **Turning it off.** `enabled = false` in `[requests]`, or *Settings › Game
  requests*: nobody can ask any more and the pages leave. What was asked is
  kept until you turn it on again.
- **Erasing and backup.** The bridge keeps who asked for which game, when, and
  the answer, in `requests.sqlite3`. Deleting an account erases its requests.
  The backup does not hold any of them.

### Wishes, and games chosen on a web site

- **The wishes.** Each person has a list of games they want to remember, *My
  wishes* on `/account`. A console that syncs its wishes with this server
  shows the same list. You do not see it in the administration.
- **When a wished game comes out.** *My wishes* shows the day each game comes
  out, or the month, quarter or year announced, with a link to its page in the
  eShop. Whoever chose *A wished game is out* in *My notifications* is told
  once, on the day of the eShop of their language (Europe, America or Japan),
  else the earliest known: on the page, on their devices, by e-mail or in the
  summary. The first wish turns it on, on the page and on the devices. Only a
  day is announced, a date that moves is not told again, and a game already out
  when it was wished is never told. An e-mail names the game, so the service
  that carries it reads that name; a device notification names nothing. The
  days are those of Atlas (`platforms/switch/dates.json`), read once a day and
  compared on the bridge: nothing about a wish leaves it, unless its owner
  agrees to tell the home automation. With `atlas = false`, none of this shows.
- **The home automation.** When one of your [webhooks](webhooks.md) takes
  *Wished game out*, or the API is on, *My notifications* offers each person to
  tell it too when a wished game comes out. It is off until they tick it, and
  the event then names their account and the game.
- **Games still to come.** *Upcoming*, beside *My wishes*, lists the games Atlas
  announces, month by month, those with only a quarter or a year after them,
  with their cover, their page in the eShop and a button that adds one to the
  wishes. An account with an age limit sees only what that limit allows. A
  Switch 2 Edition is not listed, as it cannot be wished for. Until Atlas
  publishes its dates, the page says there is nothing to show yet.
- **Following a game or a series.** *What I follow*, on `/account`, tells a
  person of the updates and DLC of a game, or of the new games of a series; a
  game of their wishes tells when it arrives. Each one chooses where on *My
  notifications*. Many files that arrive together are one message, and a game
  above the strictest age limit, of the account or of its consoles, is never
  told.
- **For you.** The home page of `/account` suggests games of this server like
  those the person plays, downloaded here or follows, with the reason. It reckons as the apps do on a console: likeness (Atlas), series, studio, genres, and how well known and liked a game is. What they play and have comes from the telemetry
  their consoles share, never from an app that only agreed to the rankings,
  and not once you turn telemetry off. Only that person sees the list. A game
  their age limit hides is never proposed nor named. They can put a game aside
  or hide the section.
- **The page of a game.** On `/account` it says first which of their consoles
  has the game, in which version, and what is left to install, then the space
  it takes and how long a console would wait. It knows only the consoles whose
  Lantern app tells it. Yours, in *Library*, says how many consoles have the
  game and how many downloaded it over 30 days, never which ones nor whose,
  and *From Atlas* leads to its page there.
  A console on a system older than what it would take, the game or its
  update, is said so there and beside the button that sends it, with both
  versions; yours says how many of them there are. It takes a package that
  states or implies a system and a console that shares which one it runs.
  The game's page then links, on Bivouac, to Goldleaf (remove an installed
  update) and Sphaira (install options that lower what a package asks for).
- **Sending a game to a console.** On the page of a game you have, *Send to a
  console* lets a person choose one of their own consoles, or all of them. The
  console comes for the game the next time its Lantern app is open, and asks
  before it downloads it unless its owner chose otherwise there. *Sent to my
  consoles* says what waits, what is installed and what was declined or
  failed, and a person can cancel there. The app of the console has to know
  how; a console paired before has to pair again. A game waits 30 days at
  most, and never goes past an age limit. *Settings › Sending games to their
  consoles* turns it all off. What was sent is in `pickups.sqlite3`, for its
  owner only: you do not see it. Deleting an account erases its own, and the
  backup does not hold any of it.
- **Coming from a web site.** A site that shows games can link to one on your
  server, at
  `/.well-known/lantern-title?platform=switch&title_id=0100ABCD00010000`. The
  person signs in and finds the game: whether your server has it, a button to
  ask you for it and one to add it to their wishes. Opening the link changes
  nothing, and the site is told nothing. A game above the age limit of an
  account looks like a game you do not have.
- **Sending a site their list.** A site such as
  [Atlas](https://atlas.boreale.dev) can say which games are already on your
  server, once a person sends it their list: they open it from the site, sign
  in, and press a button that names the site. It gets the numbers of the games
  they see, nothing else, and keeps them in their browser. *Settings › Web
  sites*, or `[sites]` with `enabled` and `origins`, says which sites may ask.
  It is off until you turn it on, unless your library is open to everyone.
- **Keeping their own list for a site.** A person who marks games on such a
  site (played, owned, wanted) may have their account here keep that list, to
  find it on their other devices. They start from the site, sign in and press
  a button that names it; the site then joins the list of this device with the
  one kept here. The site gets that list and nothing else, and reads nothing
  by itself: a person presses the button each time. They see what is kept, and
  erase it, under *My account*. The same setting says which sites may ask. The
  lists are in `site-lists.sqlite3`, for their owner only: the pages do not
  show them to you. Deleting an account erases its own, and only the [complete
  copy](administration.md#complete-copy) holds them.
- **Turning it off.** The link answers only while the accounts' own pages are
  on.
- **Erasing and backup.** The wishes, and what each console says it has
  installed, are in `sync.sqlite3`. Deleting an account erases its own. The
  backup does not hold any of them.

### Services

*Settings › Services* shows everything the bridge does, one card a service with its parts. Game requests, games sent to a console, kept games, messages, RSS feeds, telemetry, history, rankings and metrics are turned on and off there; app backups and game saves are set there to *Off*, *Optional* (the default), *Proposed* or *Required*; the rest says whether it is on and links to its own page. What is off leaves the menus. What people saved stays, and can still be taken back and erased. A console that asks for a required service and whose person refuses it does not pair; those already paired are never blocked, and an app too old to ask is told to update. *Shared play time*, under *Household*, is new and off: turned on (*Optional* or *Proposed*), the consoles of one account tell one another the time played, sealed, so the bridge cannot read it. Turning it off erases what they shared. *Games* has a switch too: turned off, the bridge has no library. No source is read, consoles are offered no game (homebrew, backups and the rest go on), and game requests, sends, wishes, cheats, arrivals, linked bridges and mirrors stop with it. Your game files are not touched, and everything comes back with the switch. With *Games* and *Homebrew* both off, *Downloads* goes off too, and the page says how many kept games that deletes.

### App backups

- **What they are.** An app on a console (a homebrew that speaks Lantern) may
  keep a backup of its own data here: its settings, what it recorded. It
  encrypts it on the console first, under a key the bridge never has. *App
  backups* shows you who keeps how many, their size and the date of the last
  one, never what is in them. Each person sees and erases theirs at
  `/account/app-backups`.
- **Who may.** A new account with the *Full* or *Child* preset. An account
  made before has no such right until you tick it in *App backups*, and its
  devices then have to pair again. On the console, the person still has to
  turn it on in the app. After the update that brings them, *Home* says
  so until you press *Got it*.
- **Limits.** `[app_backups]` holds `size_mib` (8, the largest backup), `kept`
  (10 of each app on each console: the oldest goes), `device_mib` (128 for one
  console), `account_mib` (256) and `account_kept` (200) for one account. Past
  those, a new backup is refused until some are erased.
- **Turning them off.** With `enabled = false`, no new backup is taken. Those
  kept can still be taken back and erased by their owners; once none is left,
  the apps no longer see the feature.
- **Erasing and backup.** Deleting an account erases its app backups. You can
  also erase them all from the account's page: the account and its devices
  stay. What an account left when it vanished (after a restore, for example)
  stays listed in *App backups*, and you erase it there. They are in the
  `app-backups` folder, beside the bridge's other files, and the bridge's own
  backup does not hold them: copy that folder yourself, with the bridge
  stopped, if you want them after a restore on a new machine. Nobody can help
  a person who lost the key: only their app has it.

### Telemetry

- **What it is.** A console can tell you about itself: its system, the games
  and the homebrew installed, and the time played by week. An app that speaks
  Lantern asks its user on the console first, part by part, and sends nothing
  before they agree. It is on by default.
- **Who sees it.** You and the managers, in *Consoles* and on the device's
  page, with the name of the account and of the device. Each person sees at
  `/account/telemetry` what their consoles sent, and stops it there: one part,
  one app or everything. What is stopped is erased here at once.
- **What a backup of an app says it holds.** On the same page, *Refused*,
  *Optional* (the default), *Proposed* or *Required*. Where the person agrees in
  the app, you see the kinds of data in a backup and the app's version, never
  the data. *Required* stops only new backups that do not say it. *Refused*
  erases what was said, and keeps the backups.
- **What you ask for.** *Settings › What this server asks for* says, for each
  thing a console can share, whether it is *Optional* (the app asks, and the
  line starts at No), *Proposed* (the line starts at Yes, and the person may
  still say no) or *Required* (a console whose user refuses it does not pair,
  and one that stops it later is held until its user agrees again). Everything
  is optional at first. Requiring only holds with one of *See each console*,
  *Statistics*, *Write to chosen consoles* or *Rankings*. You can give a day
  until which the consoles already paired keep their access; *Consoles* marks
  the held ones, and holding erases nothing. An app older than this choice can
  no longer pair with a server that requires something. In European law, a box
  ticked in advance is no consent, and neither is one that access depends on:
  what you propose or require is yours to answer for. While a device pairs,
  the page where you approve it shows what its user agreed to, where the
  pairing stands and the time left on its code.
  Each thing can also be *Refused*: the app does not ask for it, and the
  bridge keeps nothing of it, even when an app sends it. Refusing erases what
  was already received of it, so the page asks you to confirm.
- **Who downloads what.** *Statistics* opens on *Downloads*: how much left
  this server, day by day; which consoles took the most; at what hours and on
  which days; to which networks and from which sources; and what is missing:
  the games people ask for, those that have a newer version, and those the
  consoles have and this server has not. The server knows how much each
  console took by itself. Which games were taken is counted only on the
  consoles whose user agreed to share it, and the page never says which
  console took which game. What each console took and the hours are kept 90
  days, the rest 400.
- **Statistics.** *Statistics* counts the consoles whose user agreed to that
  too: which systems, models and apps they have, today and over a period (7,
  30, 90 or 365 days, or two dates), compared with the period before if you ask.
  *Consoles* lists them one by one, sorted by any column, for those who also
  agreed to be seen; the page only says how many others there are. *Games and
  homebrew* tells how many consoles have each game and each homebrew, and how
  many have an older version than the newest: this server's or, for a game it
  does not have, the one Atlas knows. It also shows, day by day, how many
  consoles had something outdated. A homebrew is compared only when this
  server offers it under the same identifier. Filters narrow these pages down:
  a model, a version of the system or of an app, a game installed or not, how
  long ago a console was heard. Each figure of today opens the consoles behind
  it. A filter judges what each console said last, and a console that did not
  say is never chosen; the page says how many there are. The counts of past
  days name nobody, so they cannot be filtered. With a filter, the figures are
  those of today, and the chart of the systems over the period is drawn from
  the consoles that have a history (see below), each from the day its history
  began; the page says how many of the chosen ones that is. With none, a
  sentence takes the place of the chart. *Games and homebrew* shows today
  alone with a filter. The address of a page holds its period, its filters and
  its order, so you can keep it. Once a day the bridge notes how many consoles
  had what, by UTC day, with nobody's name. These counts stay 400 days, even
  after a person stops or erases their telemetry, and their page says so. In a
  small group, one can still guess whose console it is. A day the bridge did
  not count is shown as a gap, never as zero. They are in
  `statistics.sqlite3`, which the bridge's own backup does hold.
- **Play time.** *Statistics › Play time* adds up the time played, by week, by
  game and by console, for the consoles whose user agreed to share it and to be
  counted. A console says neither who played, nor the day, nor the hour, so a
  period is made of whole weeks, Monday to Sunday: the last week or the last 4
  that are over, the 12 a console sends (with the one under way), or the weeks
  between two you pick. The consoles that have a history are known further
  back: the page then offers the last 26 and 52 weeks too, and the last 12 that
  are over can be compared with the 12 before. A week a console does not cover
  is not known: it is left out and shown as a gap when no console covers it,
  never as zero. The page says how many consoles are left out, and why. A
  comparison with the period before is between the same consoles, those that
  cover both whole. The filters are those of the other pages, and only consoles
  whose user agreed to be seen are named. *Consoles* has the time played over
  the same weeks as a column. Nothing more is kept: when a person stops sharing
  it, it is gone from here at once.
- **Since a version.** On every page of *Statistics*, a period can also start
  when a version came to this server: pick one of the last 50 games, updates or
  homebrew. The date is the moment the bridge saw it come. For what was there
  before, it is the date of the file; for a homebrew, the day it was published.
  The page says which. Play time then starts with the first whole week after it.
- **Downloads.** An app can ask its user for one more agreement: to have what
  their console downloaded here read. *Games and homebrew* then has a
  *Downloaded* column, how many consoles took each title over the period, and a
  filter chooses the consoles that downloaded it, or did not, in the last days,
  since the newest version came or between two times (UTC). Nothing more is kept
  for it: it is the list of the person's *Activity* page. A console whose user
  did not agree is never chosen, whichever way you ask. Before the bridge kept
  that list, or after a person erased it, it does not know: the page says so,
  never "none". With `activity_days` at 0 or the accounts' pages closed, nothing
  of it is asked nor read.
- **Rankings.** The apps can show every account four lists of games of this
  server: the most played over the last 4 weeks, those on the rise, the most
  installed, and the most downloaded over the same 4 weeks. It is one more
  agreement, which an app asks on the console: only the people who agreed are
  counted, once each. A list gives an order, never a name, a number of accounts
  or a time. A game needs 10 accounts to be in one, and a list needs at least 3
  games. *Settings › Rankings* takes 1, 3, 5, 10 or any number up to 1000.
  **With 1 or 2, anyone can guess who plays what**: keep that for people who
  know each other. The apps tell each person the number before they agree. If
  you lower it, everybody is asked again and nobody counts until they answer; if
  you raise it, nobody is asked and the lists are counted again at once.
  Otherwise they are counted once a week, so that nobody can follow a person
  from one day to the next; who stops leaves them at the next count. *Statistics
  › Rankings* shows the lists as the apps get them, and an administrator can
  remove a game there. It is on by default, but nothing is counted before people
  agree. The most downloaded games are read from the accounts' *Activity*, only
  for the people who also agreed to have their downloads read; the game, an
  update or a DLC counts. That list needs 4 whole weeks: keep `activity_days` at
  29 or more (it is 30 by default). It is counted on a Monday, so after a new
  installation or a change it may come later than the others; the page says
  when. In `[telemetry]`: `rankings`, `rankings_accounts`, `rankings_kinds`
  (`most-played`, `rising`, `most-installed`, `most-downloaded`) and
  `rankings_without` (the games removed).
- **Writing to the consoles you choose.** *Messages › Write to consoles you
  choose* starts from the same filters, then writes to the accounts of the
  consoles found: those on an old system, those without a game. Only the
  consoles whose user agreed to that use too are looked at, and the page says
  how many it leaves out and why. A console is named only if its user also
  agreed to be seen. Each account receives the message once; it says that it
  was chosen by what a console shares, and leads to `/account/telemetry`, where
  the person stops it. *Messages sent* lists it with the announcements.
  `messages = false` in `[telemetry]` turns it off: the apps no longer ask for
  it.
- **Also those that come later.** Instead of being sent once, such a message
  can go on for 7, 30, 60 or 90 days: the bridge looks at the filters again
  each time a console sends news, and writes to the accounts that come to match
  them. The page says first how many receive it at once, and how many others
  could later. An account receives it once at most, whatever its consoles do.
  *Messages sent* shows what still goes on and how many accounts it reached,
  and stops it at any time; what was sent stays. At most 20 go on together, and
  a filter about a message chooses only once. Turning the messages or the
  telemetry off ends them all.
- **What changed since.** The filters are kept with the message, without a
  name, until it is erased (`sendings.sqlite3`, not in the backup). *Messages
  sent* then says how many of these consoles no longer match them, how many
  still do, and how many are not known: silent since the message, or no longer
  shared. That is what changed after the message, not proof that the message is
  why. It works whether people share what they saw or not.
- **Download speeds.** An app can also share how fast the console downloads
  from here (`transfers`): over four weeks at most, how many downloads of 200
  MB or more, their speed, Wi-Fi or cable, the storage, and what slowed them.
  Never the game nor the day. *Activity › Network* then says whether the
  consoles, their place or this server slow most of them, and what helps; under
  three answers, it draws no conclusion. The person sees the same on their
  page. The page also says how it went week by week: the bridge keeps the count
  of consoles by cause, without a name, for 400 days, only from three consoles
  on.
- **Settings.** `[telemetry]` holds `enabled`, `sections` (`system`, `apps`,
  `homebrew`, `play`, `transfers`: the bridge asks for nothing else, and a part
  you take out is erased for every console) and `days` (180 by default, 30 to
  366: what a console sent is erased that long after its last sending).
- **A console's history.** A person can also choose, in the app, to have the
  history of their console kept: each change of its system, games and
  homebrew, dated by the day this server learned of it, and the time played by
  week beyond the 12 weeks an app sends. It is on the console's page for you,
  and on `/account/telemetry` for them. `history = false` stops offering it
  and erases every history. `history_days` is how long it is kept: 365 by
  default, 90 to 730, or `0` for no end; then a console that is silent is not
  erased after `days` either. A shorter duration erases at once; a longer one
  waits for each person to agree again. Turning telemetry off erases the
  histories too.
- **Turning it off.** With `enabled = false`, no console is asked and nothing
  new is taken. What was kept is no longer shown to you; its owners can still
  erase it, and an administrator can erase it all from *Settings › Telemetry*.
- **Erasing and backup.** Revoking or signing out a device erases what it
  sent, and deleting an account erases all of its own. It is in
  `telemetry.sqlite3`, which the bridge's own backup does not hold.
- **If your server is open to people you do not know,** you are responsible
  for what it keeps about them, and the law may give them rights (the GDPR, in
  Europe). Tell them who runs the server, why you read this and for how long
  you keep it, and ask only for the parts you use.

## 7. Watching it

- `/healthz` returns the worst of the health checks, for a load balancer or
  a container check.
- `/metrics` (Prometheus text) answers only if `metrics = true`, and only to
  addresses of the local network, whatever `admin_lan_only` says.
- *Activity › Network* says what holds the downloads back: a shop, the disk,
  the bridge, your connection or the consoles ([more](network.md)). Its
  measurements are in `network.sqlite3`: 48 hours for each console, sums after
  that, never a game nor a whole address. The backup does not hold them. Names
  for your networks, such as *Club* for `192.168.20.0/24`, are in *Settings ›
  Networks*.
- The consoles that download share the speed fairly, without any setting,
  whatever the number of connections each opens. *Settings › Limits* caps it for
  all of them, at some hours, for a place, an account or a console, and for what
  is read at the shops ([more](network.md#sharing-the-speed)).
- When many consoles fill the line, those whose app can wait take turns instead
  of all going slowly: some download well, the others are told their place
  ([more](queue.md)). *Activity › Waiting line* shows who downloads and who
  waits, and lets you change the order or give a fast pass.
- `lantern-bridge status` prints the hashing progress and the state of the
  sources from inside the container: `docker exec bridge lantern-bridge status`.
- *Diagnostic* (administrator) produces a text to paste into a support
  request, with no password, token or path unless you tick the box. Read it
  before you share it.

### When consoles wait

The [waiting line](queue.md) needs no setting, and there is none as long as the
bridge has room. When people say they wait long:

- Look at *Activity › Network* first. If a shop or the disk holds the downloads
  back, the line is not what to change.
- Say in *Settings › Speed and disk* what your connection can send
  (`line_mbps`): the bridge is then surer of when to make consoles wait.
- *Settings › Waiting line* says how many consoles it serves at once. A lower
  least speed lets more in, each slower; a shorter turn moves the line faster
  when some downloads are very large.
- For somebody who cannot wait, give a fast pass from *Activity › Waiting line*.
- A [maintenance](administration.md) freezes the line: nobody loses a place.
- In Home Assistant, the next version of the Boréale integration counts the
  consoles that wait, once you give it the bridge's address and a token. It
  names none.

### Notifications on a phone or a computer

- **Where.** *My notifications*, under your name in the administration, and the
  *Notifications* tab of `/account` for the people you host. Each one chooses for
  themselves what they are told, and whether it goes to their devices or stays
  on that page. Nothing is on until they turn it on.
- **What they can be told.** People: a message, the answer to a request, new
  games, a new device or browser on their account. Administrators, by their
  role: a source down or back, a disk that fills up, a failed backup, a damaged
  index, blocked sign-ins, a new sign-in, a device to pair, messages, requests,
  conversions, a newer bridge. The message on the screen names nobody and no
  game; the names are on the page, for 30 days. The answer to a request can also
  be written to their consoles, as a quiet message in the Lantern app.
- **HTTPS is needed.** Browsers accept notifications only from an `https://`
  address whose certificate they trust. On `http://` or on an IP address the
  page says so instead of offering a button that fails.
- **iPhone and iPad.** iOS 16.4 or newer, and only from the Home Screen: in
  Safari, *Share*, then *Add to Home Screen*, then open the bridge from its icon
  and turn notifications on there. The page shows these steps.
- **Quiet hours.** What happens then waits and arrives as one notification;
  what is urgent can come through.
- **By e-mail.** Once e-mail is set and their address is confirmed, the people
  you host may also get messages, answers and new games by e-mail, at once or in
  a daily or weekly summary. Each e-mail has a link that stops them. *Settings ›
  E-mail* limits how many leave a day. An address that refuses a message, or
  whose reader calls one spam, gets no more of them until its person confirms it
  again, or you allow it on the *Access* tab of the account.
  When you write to everyone or to consoles you choose, tick *By e-mail too*:
  those who chose messages at once then get the text itself. The page says
  beforehand how many they are and how many days it takes, and *Messages sent*
  says how far it is and stops it.
- **When something is wrong.** An administrator is told once when a problem
  begins and once when it is over: at once for a disk that is nearly full, a
  failed backup or a damaged index, after ten minutes for a source that does not
  answer. One that only blinks tells nobody. To get this by e-mail, each
  administrator gives an address on *My account › Alerts by e-mail and RSS* and
  types the code sent there: what is urgent then comes at once, the rest in a
  daily summary, and *Bridge alerts* changes both. When it is e-mail that does
  not work, their devices are told instead.
- **What leaves the bridge.** The notification goes, encrypted, through the push
  service of the browser (Google, Mozilla, Apple or Microsoft): the bridge must
  reach it over the Internet. The devices are in `push.sqlite3`, the choices in
  `notices.sqlite3`, the key that seals the devices in `seal.key`. None is in the
  backup: after a restoration on another machine, each one turns notifications
  on again.

## 8. When something is wrong

| What you see | First thing to check |
|---|---|
| The pages do not open | `/healthz`, then the container log; the port in `ports:` and the proxy's target |
| Clients do not find the bridge | The announcement section above: type the address first |
| A device cannot pair | Its invitation has expired or is used up; create a new one with `invite` |
| A title is missing | Its source in *Sources*, then `rehash --title <id>` |
| A source is red | Section 4: the source itself, then its login or mount |
| The index is damaged | Section 3: keep the `.corrupt-*` file, restart |
| Pages say "forbidden" from outside | `admin_lan_only`, `admin_allow`, and `trusted_proxies` |
| Low disk warning | Free the state volume, or raise `low_disk_mb` only on purpose |

When you report a problem, use *Diagnostic* and leave out what you do not
want to share. Security problems go to the private reporting in
[SECURITY.md](../SECURITY.md), not to a public issue.
