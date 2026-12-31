# Lantern Bridge

## First start

1. Start the app, then open its **Log** tab: a one-time setup code is printed there.
2. Select **Open web UI**, enter the code and create the owner's account.
3. Add your folder of games. The app sees Home Assistant's `media` and `share` folders, read-only:
   for example `/media/games`.

The [arrival folder](https://github.com/boreale-labs/lantern-bridge/blob/main/docs/sources.md#the-arrival-folder),
which files what you drop there, is not available in this app: it sees `media` and `share` read-only.

## HTTPS

Consoles use `https://` addresses (*Settings › Access* lets an app that offers it use `http://` on your local network, at a risk the page says). Put a reverse proxy in front of the app (for example the
NGINX Home Assistant SSL proxy app), and give the bridge the proxy's address in `trusted_proxies` of
`config.toml`, as the
[operating guide](https://github.com/boreale-labs/lantern-bridge/blob/main/docs/operations.md) says.

The administration pages answer to the local network only.

## Data and backups

Everything the bridge keeps is in the app's own data folder and goes into Home Assistant's backups,
except the games kept from shops.

## Help

[Report a problem](https://github.com/boreale-labs/lantern-bridge/issues). Lantern Bridge is MIT
licensed.
