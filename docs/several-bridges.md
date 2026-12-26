# Several bridges: which one does what

Back to the [README](../README.md). A bridge does its work alone. With a second one, or a machine that keeps copies, games can still be had when a machine is off. This page helps to choose, then says what each machine needs on its network: behind a home router, over Tailscale, and when a bridge moves.

- [Which link for what](#which-link-for-what)
- [What goes on when something stops](#what-goes-on-when-something-stops)
- [Who has to reach whom](#who-has-to-reach-whom)
- [Behind a home router](#behind-a-home-router)
- [Over Tailscale](#over-tailscale)
- [When a bridge moves](#when-a-bridge-moves)
- [What was tried, and what was not](#what-was-tried-and-what-was-not)

## Which link for what

| You want | Use | What it takes |
|---|---|---|
| the games of two bridges in one library | a [linked bridge](linked-bridges.md) | an invitation, and a choice of what is shown |
| a second machine that gives the same files, for speed or while yours is off | a [mirror](mirrors.md) | another bridge, or a machine that does only that |
| your consoles to go on with your other bridge, with the same accounts | [*Let the consoles go on there*](linked-bridges.md#when-your-bridge-is-down-go-on-with-the-other-one) | two bridges of yours, each with its own games |
| your bridge back on another machine, as it was | a [standby](standby.md) | another bridge, and your recovery key |

They add up: a bridge in another house can be all four at once. None is on by itself, and each asks for a yes on the other side.

## What goes on when something stops

| What is off | With nothing else | With a mirror | With your other bridge | With a standby |
|---|---|---|---|---|
| the machine of your bridge | the consoles keep their list and download nothing | they download what the mirrors hold, for 7 days after their last visit | they download what the other bridge has | the same, plus everything else once you started it there |
| the line of your home, seen from outside | nothing from outside; at home, all goes on | as above, from outside | as above, from outside | not needed: your bridge still runs |
| the mirror, or the other bridge | nothing changes | your bridge gives the games itself | your bridge goes on; its games are marked as not available for now | your bridge goes on; no copy leaves until it is back |

This takes an app that knows how: passes ([Lantern spec](https://lantern.boreale.dev/?utm_source=github&utm_medium=docs), § 27) for the mirrors, and going on with another server for the other bridge. One that does not simply waits for your bridge.

**From two places at once.** When a console has both bridges and the same file is on both, an app that can do it takes pieces from each. The bridges do nothing special for that: they list the SHA-256 of the pieces of each file, and the app compares each piece with it. It helps when each line is slower than the console. It does not when the Wi-Fi or the SD card is the limit.

## Who has to reach whom

| Who calls | Whom | At which address |
|---|---|---|
| the bridge that receives games | the one that gives them | `https://` |
| a mirror | the bridge it is a mirror of | `https://` |
| your bridge, every five minutes | its mirrors | the address the consoles use |
| the bridge that leaves its copies | the one that keeps them | `https://` |
| the main bridge | the other one, for the accounts | `https://` |
| a console | your bridge, the mirrors and the other bridge | each at its own address |

Between two bridges `http://` is accepted for this machine alone (`127.0.0.1`). The address of a mirror may be `http://` on a private network, but it then takes [no pass](mirrors.md#what-a-mirror-needs).

The one that only **asks** needs no open port: a bridge that receives games, or leaves its copies elsewhere, works behind any router. The one that **answers** has to be reachable, and so does any machine consoles download from.

## Behind a home router

For the machine that has to be reached from outside:

1. **A name.** A domain you hold is best: it can follow the bridge to another machine. A dynamic DNS name does while the bridge stays where it is.
2. **A name that follows the line.** When the provider changes the address of the line now and then, let the router or a small client update the name.
3. **One port.** Forward TCP 443 of the router to the [reverse proxy](operations.md#1-hardened-install), not to port 8080 of the bridge.
4. **A certificate** for the name, which the proxy gets and renews by itself (Caddy and Traefik do).
5. **`trusted_proxies`** in the bridge, with the address the proxy connects from. Without it every console seems to come from the proxy, on your own network, and no mirror far away is given to it.

The pages stay closed from outside unless you open them (`admin_lan_only`).

**From inside your own network**, some routers do not let a machine reach the public name of another machine at home. The sign: all works on a phone's mobile data, and nothing on the Wi-Fi. Have the name lead to the local address of the proxy inside the house (a local DNS record on the router), the certificate stays good.

**When no port can be opened**, because the provider shares one address between several homes (the address of the line in the router is then in `100.64.0.0/10`, or differs from the one a web site sees), three ways are left:

- IPv6, when both sides have it: open the port for that machine in the router's firewall.
- A private network such as Tailscale, below, between the two bridges.
- A [machine that is only a mirror](mirrors.md#with-a-machine-that-does-only-that), rented elsewhere, for the consoles. It calls your bridge, so your bridge must still be reachable by it.

## Over Tailscale

[Tailscale](https://tailscale.com/kb?utm_source=github&utm_medium=docs) puts machines on a private network, without any open port. It suits **two bridges that call each other**: linked games, accounts, copies for a standby. **Consoles do not run it**: a mirror, or a bridge they go on with, needs an address they can reach.

1. In the console of Tailscale, turn on MagicDNS and HTTPS certificates. The names of the machines are then written in the public certificate logs: choose names that say nothing.
2. On the machine that answers, next to its bridge on port 8080:

   ```sh
   tailscale serve --bg 8080
   ```

   It is then at `https://<machine>.<tailnet>.ts.net`, with a certificate everybody trusts, for the machines of your tailnet alone. `tailscale funnel` would open it to the internet: it is not needed here.
3. Give that address to the other bridge.
4. Put `127.0.0.1` in `trusted_proxies`, as for any proxy on the machine.

**With somebody else's tailnet**, share the one machine rather than let them into your network. The share can be taken back, and the machine is reached by its full name (`….ts.net`).

**In a container**, the bridge that calls has to resolve that name and reach the network of the machine. The simplest is to share the machine's network (`network_mode: host`), or to have Tailscale in a container beside it.

## When a bridge moves

**To another line or another house, on the same machine.** Point its name at the new address, and open the port there. Nothing else changes: the consoles and the other bridges know it by its name.

**To another machine.** Make a [complete copy](operations.md#complete-copy-with-the-accounts-and-the-pairings) and restore it there, or start it from its [standby](standby.md#the-day-a-machine-breaks). Stop the old one first: two bridges with one identity would each go their own way. Bring along what no copy holds: the folders of games at the same paths, `prod.keys`, the secrets given as environment variables, and the certificate with its key when a console or a bridge pinned it.

**To another name.** The other bridges are told of it on the link they already have, as long as the old name still answers. Each then shows the new address on the page of the link, and *Use this address* takes it: nothing changes before somebody agreed. A mirror that changes its address has to be accepted again, in the same way. The consoles are told by nobody: add the new address on each one, or keep the old name alive as long as they use it.

Before a move, look at three things: the recovery key is where you think it is, the name is on a domain you hold, and its record has a short lifetime (five minutes).

## What was tried, and what was not

Two scripts run all this with real processes, on one machine:

- `tools/mirror_trial.py`: two bridges and a lone mirror, forty consoles, a bridge that is cut while a console has a pass, a full disk, an access taken back;
- `tools/standby_trial.py`: a bridge that dies, the one that takes over, and the first that comes back.

**Not tried yet**: two homes, each behind its own router; Tailscale between two bridges; a move from one line to another; real consoles on any of it. What this page says of them comes from how the bridge is written and from the documentation of the tools. Try yours on a quiet evening before you count on it.
