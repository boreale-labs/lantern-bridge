# Lantern Bridge

[Lantern Bridge](https://bridge.lantern.boreale.dev) presents the game library you already have
(plain folders, Tinfoil, Ownfoil, AeroFoil or RomM) as a Lantern server, with accounts, paired devices
and administration pages.

After the first start, open the web UI and enter the one-time setup code printed in the app's logs.
Consoles only accept https:// addresses: put a reverse proxy in front of the app.

The arrival folder (off by default) needs one entry under *Additional Storage* that holds both the arrival folder
and the folder of the library that receives its files, writable by user `568`.
