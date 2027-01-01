# De bridge beheren

Deze pagina is voor wie een bridge draaiende houdt: een geharde installatie, de
container, back-ups en herstel, de index, bronnen die niet meer antwoorden,
updates, toegang tot de beheerpagina's en de eerste dingen om te controleren als
er iets mis is. De README beschrijft wat elke pagina doet; deze pagina
beschrijft hoe je de bridge zonder verrassingen draait. De instellingen staan in
`config.toml`, in de configuratiemap (`/config` in de container). Elk voorbeeld
hieronder is een geharde standaard: versoepel er alleen bewust een.

Er is nog niets uitgebracht. De bridge draait met de ontwikkelimage,
`ghcr.io/boreale-labs/lantern-bridge:dev`, die elke wijziging volgt en stuk kan
gaan, of vanuit een checkout (zie de README).

*De Engelse versie is de referentie: [operations.md](operations.md).*

## 1. Geharde installatie

- **Draai hem als onbevoegde gebruiker.** De image draait als uid en gid
  `10001`. De configuratiemap moet schrijfbaar zijn voor die gebruiker, en
  verder hoeft niets dat te zijn:
  ```sh
  mkdir -p config && sudo chown 10001:10001 config && chmod 0700 config
  ```
- **Koppel de bibliotheken alleen-lezen.** Een map die je alleen leest, blijft
  `:ro`; de hashes worden ter plekke berekend. Stel een map alleen open voor
  wijzigingen (`writable = true`) als je wilt dat de pagina's bestanden
  verwijderen of converteren.
- **Grendel de container af.** De bridge schrijft nergens anders dan in
  `/config`:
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
- **Houd hem standaard privé.** Laat `public = false` staan (de standaard):
  elke bibliotheekroute vereist dan een gekoppeld apparaat. Koppel apparaten met
  `docker exec <container> lantern-bridge invite` en keur ze goed op de
  pagina's. `public = true` is alleen voor een netwerk dat je vertrouwt.
- **Zet er HTTPS voor.** Bied de pagina's en de bibliotheek aan via een reverse
  proxy die TLS termineert. Daarna, in `config.toml`:
  ```toml
  trusted_proxies = ["172.17.0.0/16"]   # the addresses the proxy connects from
  admin_hosts = ["bridge.example.org"]  # the name the proxy forwards
  announce_port = 443                   # the port clients use (the proxy's)
  ```
  Zoek in het log van de bridge het echte adres van de proxy op voordat je het
  vertrouwt. Alleen adressen in `trusted_proxies` mogen `X-Forwarded-For` of
  `X-Forwarded-Proto` instellen; zorg dat de bridge alleen via de proxy
  bereikbaar is en laat de proxy die headers van clients verwijderen.
- **Zonder certificaat, alleen op je netwerk.** *Instellingen › Toegang ›
  Consoles zonder HTTPS op het lokale netwerk toestaan* (`plain_http = true` in
  `config.toml`, standaard uit) laat een app die dat aanbiedt de bridge via
  `http://` bereiken, nadat ze heeft gewaarschuwd. Iedereen op dat netwerk kan
  meelezen en veranderen wat een console downloadt en installeert. Een verzoek
  van internet wordt geweigerd (403 `https_required`), net als een verzoek dat
  wordt doorgestuurd door een proxy die niet in `trusted_proxies` staat: een
  proxy moet daar genoemd zijn en `X-Forwarded-For` en `X-Forwarded-Proto`
  meesturen. De startpagina en de pagina Gezondheid zeggen welke regel je toevoegt
  als een verzoek wordt geweigerd. Een bridge zonder `https://`-adres wordt niet
  op het netwerk aangekondigd.
- **Beperk de beheerpagina's.** `admin_lan_only = true` (de standaard) beperkt
  ze tot privéadressen. Voeg `admin_allow = ["192.168.1.0/24"]` toe om de
  netwerken te benoemen die je gebruikt. De userland-proxy van Docker kan elk
  verzoek laten lijken alsof het van de gateway komt, waardoor `admin_allow`
  niets meer beschermt; dan is het wachtwoord de verdediging, gebruik dus een
  sterk wachtwoord.
- **Houd geheimen in de omgeving.** Een wachtwoord, token of client secret wordt
  gelezen uit een variabele die in de instellingen wordt genoemd
  (`password_env`, `secret_env`), en nooit in `config.toml` geschreven. Geef de
  variabelen door met `docker run --env-file` of de geheimenopslag van je
  orchestrator, en houd het bestand buiten de back-up en buiten Git.
- **Laat uit wat je niet gebruikt.** Metrics (`metrics = false`), de
  aankondiging (`announce`), de updatecontrole (`update_check`) en Atlas
  (`atlas`) zijn instelbaar. Atlas staat standaard aan en doet één keer per dag
  een `GET` naar `raw.githubusercontent.com`; stel `atlas = false` in als de
  bridge niets buiten je bronnen mag benaderen. *Instellingen › Games › Gegevens van de spellen* leest het meteen opnieuw.
  De bridge leest ook één keer per dag de homebrewlijst van Bivouac:
  *Uitschakelen* in *Homebrew* stopt dat.
  De schermafbeeldingen en de beschrijving uit de eShop (`nlib`) staan standaard uit:
  ingeschakeld vraagt de bridge `api.nlib.cc` naar elke Switch-game die geen bron
  beschrijft, één voor één.

### Aankondiging achter Docker

De bridge kondigt zichzelf aan via multicast-DNS (`_lantern._tcp`) en
beantwoordt een UDP-datagram op poort 47115. Het standaard bridge-netwerk van
Docker houdt beide binnen de container, dus clients op het LAN vinden hem niet.
Twee uitwegen:

1. **Typ het adres.** Laat de aankondiging naar keuze aan of uit, en geef
   clients `https://bridge.example.org`. Dit is de geharde keuze: er hoeft niets
   op het LAN gepubliceerd te worden.
2. **Publiceer hem vanuit de Avahi van de host.** Houd de bridge op het
   standaardnetwerk en laat de host de dienst adverteren. Maak
   `/etc/avahi/services/lantern.service` aan:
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
   Vul de drie TXT-waarden in met die welke de bridge aankondigt (voer
   `avahi-browse -rt _lantern._tcp` uit vanaf een andere machine op het LAN na
   een eerste start met `network_mode: host`, en neem ze over), daarna
   `systemctl restart avahi-daemon`. Het bestand is statisch: als de uid van de
   bridge verandert, werk het dan bij. Controleer het resultaat met
   `avahi-browse` voordat je erop vertrouwt.

Gebruik `network_mode: host` niet voor de bridge zelf alleen om de aankondiging
te krijgen: daarmee vervalt de netwerkisolatie waarop de vergrendeling
hierboven steunt.

### De aankomstmap

Optioneel en standaard uit. Zet de kopieën van je eigen cartridges en spellen in één map: de brug controleert ze, geeft ze een naam en zet ze in een map van de bibliotheek, en legt apart wat ze niet kan opbergen. Niets wordt verwijderd of overschreven.

- Koppel de aankomstmap en de map van de bibliotheek onder **één** bovenliggende map, beide beschrijfbaar voor de gebruiker van de brug (uid `10001` in de image). Met twee koppelingen wordt elk bestand gekopieerd in plaats van hernoemd:

  ```yaml
  volumes:
    - ./config:/config
    - /srv/lantern:/data   # /data/arrival, /data/games
  ```
- Sta in die bron het wijzigen van bestanden toe (*Bronnen*) en zet de map dan aan in *Instellingen › Spellen › Aankomstmap*. *Bibliotheek › Binnengekomen* toont wat wacht, wat is opgeborgen en wat apart is gelegd.

[Alles over de aankomstmap](sources.md#the-arrival-folder) (in het Engels).

## 2. Back-up en herstel

Maak een back-up van de instellingen, de index (met de al berekende hashes) en
de activiteitengeschiedenis. Koppelingen zitten niet in de back-up, dus na een
herstel moeten apparaten opnieuw gekoppeld worden.
Het logo dat via de pagina's is gekozen, gaat mee met de instellingen.

- **Via de pagina's:** *Instellingen › Back-up* downloadt een zip (rol
  eigenaar).
- **Via de opdrachtregel, terwijl de bridge draait.** Het archief komt in de
  configuratiemap terecht (`./config` op de host), verplaats het dus meteen naar
  een andere plek. Het bevat geen geheimen: wachtwoorden blijven in de omgeving.
  ```sh
  docker exec bridge lantern-bridge backup -o /config/backup-$(date +%F).zip
  mv config/backup-*.zip /srv/backups/
  ```
- **Plan hem in** in `config.toml`, of in *Instellingen › Geplande back-up*.
  Standaard uit, omdat er naar de schijf wordt geschreven:
  ```toml
  [backup]
  enabled = true
  every = "daily"       # or "weekly" (Mondays)
  hour = 3              # local time of the machine, 0 to 23
  keep = 7              # archives kept, 1 to 365
  directory = "backups" # optional; relative to the settings' folder (/config in the container)
  ```
  Op het ingestelde uur schrijft de bridge
  `lantern-bridge-backup-YYYYMMDD-HHMMSS.zip` (eerst als verborgen
  `.partial`-bestand) en leest het terug zoals een herstel dat zou doen:
  manifest en `schema`, instellingen, integriteit van de zip en
  `PRAGMA integrity_check` op elke database. Alleen een goed archief wordt
  bewaard, en pas dan worden de oudste boven `keep` verwijderd; verder wordt
  niets in de map aangeraakt. Een bridge die op dat uur uitstond, maakt de
  gemiste back-up zodra hij start. Een mislukking wordt een uur later opnieuw
  geprobeerd en verschijnt als logboekregel `backup_failed`, als waarschuwing
  `backup` in `/healthz` en als item op *Start*. In een container staan de
  archieven in `./config/backups` op de host: kopieer ze naar een plek buiten de
  machine (bijvoorbeeld met een cronjob die ze naar `/srv/backups` verplaatst).
- **Herstellen:** stop de bridge en zet daarna het archief terug in het
  configuratievolume:
  ```sh
  docker stop bridge
  docker run --rm -v ./config:/config lantern-bridge restore /config/backup-2026-12-20.zip
  docker start bridge
  ```
  Het herstel weigert een archief met een nieuwer schema. Wat het vervangt,
  bewaart het naast elk bestand als `<name>.before-restore`: zodra de bridge
  correct draait, verwijder je die bestanden uit `/config`.
- **Test een herstel** minstens eens per kwartaal in een andere map: herstel in
  een lege map `config`, start de bridge daar en controleer de bibliotheek en de
  instellingen. Een back-up die je niet hebt teruggezet, is een gok.

### Volledige kopie, met de accounts en de koppelingen

De zip hierboven bevat noch de accounts, noch de koppelingen. Een volledige kopie
bevat alles wat niets anders teruggeeft, en alles waarvan deze gids zegt dat het
niet in de back-up zit: accounts, koppelingen, tokens, berichten, verzoeken,
savegames, telemetrie en de verzegelde geheimen met hun sleutel. Na een verloren
schijf komt de bridge op een andere machine terug en hoeft geen console opnieuw te
koppelen.

- **Maak uw herstelsleutel** in *Instellingen › Back-up*, of met
  `docker exec bridge lantern-bridge recovery-key`. Hij wordt één keer getoond en
  de bridge bewaart alleen de openbare helft. **Zonder deze sleutel kan niemand de
  kopieën lezen, ook u niet:** zet hem in een wachtwoordbeheerder of op papier,
  niet op de machine.
- **Vanaf dan schrijft het schema hierboven volledige kopieën**, met de naam
  `lantern-bridge-backup-YYYYMMDD-HHMMSS.age` (formaat
  [age](https://age-encryption.org/v1)). Elke kopie wordt in een tijdelijke map
  hersteld voordat ze wordt bewaard. In de map komt ook
  `lantern-bridge-access.age`, dat binnen een minuut na een wijziging van de
  toegang opnieuw wordt geschreven: neem het mee met de kopieën.
- **Probeer het af en toe met uw sleutel:** *Een herstel proberen met mijn
  sleutel* op dezelfde pagina, of `lantern-bridge restore --check BESTAND`. Er
  verandert niets.
- **Op een andere machine:** stop eerst de oude bridge, zet de kopie en
  `lantern-bridge-access.age` in de nieuwe map `config`, en dan:
  ```sh
  docker run --rm -it -v ./config:/config lantern-bridge restore /config/BESTAND.age
  ```
  Er wordt om de sleutel gevraagd (`--key-file` leest hem uit een bestand). Het
  herstel weigert zolang de oude bridge nog antwoordt, en een bridge die later haar
  tweeling tegenkomt, zegt dat op *Start* en in `/healthz`.
- **Daarna:** niets wat nog moest vertrekken (e-mails, webhooks, geplande
  berichten) vertrekt opnieuw. Met `lantern-bridge-access.age` blijft ingetrokken
  wat sinds de kopie is ingetrokken. Zonder dat bestand kan de bridge het niet
  weten: ze sluit de oude uitnodigingen, en *Start* vraagt u naar de accounts, de
  consoles en de tokens te kijken.
- **Zit er niet in:** de spellen, `prod.keys`, het certificaat van uw reverse
  proxy, de omgevingsvariabelen en wat de bridge opnieuw downloadt of meet.

**Buiten de machine.** *Instellingen › Back-up › Een kopie buiten deze machine* stuurt elke volledige kopie ook verzegeld naar S3, WebDAV (Nextcloud) of SFTP en leest haar terug. Op een nieuwe machine haalt `lantern-bridge restore --from <adres>` haar op: zie [de documentatie](administration.md#a-copy-off-this-machine) (Engels).

## 3. Integriteit van de index

De index (`index.sqlite3`) bevat de hashes; een grote bibliotheek opnieuw hashen
duurt uren. De bridge controleert hem bij het starten en daarna eens per dag met
de `quick_check` van SQLite en de regels waaraan de rijen moeten voldoen.

- Een **bij het starten beschadigd bestand** wordt opzijgezet als
  `index.sqlite3.corrupt-<date>` en opnieuw opgebouwd vanuit de bronnen. Er gaat
  niets verloren, maar de volgende scan hasht opnieuw. Bewaar het
  `.corrupt-*`-bestand een paar dagen voor het geval je het nodig hebt, en
  verwijder het daarna.
- **Schade die tijdens het draaien wordt gevonden** laat de gezondheidscontrole
  mislukken (`/healthz` en *Start* melden dit). Stop de bridge, maak een
  back-up van de configuratiemap en start hem opnieuw: de controle bij het
  starten zet het beschadigde bestand opzij.
- Na een herstel of heropbouw toont `lantern-bridge status` de voortgang van het
  hashen, en `lantern-bridge rehash` berekent de hashes opnieuw, voor alle
  titels of voor één (`rehash --title <id>`).
- **Bestanden die nog één keer worden gelezen.** Bij de hash van elk nieuw
  bestand berekent de bridge ook die van de delen van 4 MiB, zodat een app een
  download kan controleren terwijl die binnenkomt. Bestanden met een oudere hash
  worden vanzelf één keer opnieuw gelezen: langzaam, nog langzamer tijdens een
  download, en nooit bij een winkel of in een trage map. Na een herstart gaat
  het verder met het volgende bestand. *Diagnose* zegt hoeveel er nog over is.

## 4. Bronnen die niet meer antwoorden

Een bron wordt bij elke scan gecontroleerd: een map moet bestaan, een shop moet
zijn lijst leveren (ongeveer elke vijf minuten gelezen) en een AeroFoil moet de
aanmelding accepteren. Een bron die stilvalt, verschijnt op vier plaatsen, dus
je hoeft de pagina's niet in de gaten te houden:

- *Start* en de stippen in het menu (rood bij een defect, oranje als het
  een blik waard is);
- de gezondheidscontrole (`/healthz` en `lantern-bridge status`);
- de meldingen, als je in *Instellingen* een adres hebt ingesteld (`notify`):
  een kort bericht wanneer een bron niet meer antwoordt en nog een wanneer hij
  terug is;
- MQTT, indien ingesteld: het topic `problems` telt de controles die niet in
  orde zijn, en `state` vermeldt van elke bron of hij bereikbaar is of niet.

Wat te doen: controleer eerst de bron zelf (de schijf is aangekoppeld, de shop
antwoordt vanaf de host van de bridge, de AeroFoil-aanmelding werkt nog) en
bekijk daarna bij de bron onder *Bronnen* de laatste foutmelding. Een bron die
je niet meer gebruikt, kun je daar verwijderen.

Ook de vrije ruimte op het statusvolume wordt gecontroleerd: de
gezondheidscontrole waarschuwt onder `low_disk_mb` (standaard 500 MiB) en
mislukt onder 20 MiB. Een map vol games is geen fout; de ruimte ervan wordt
getoond, niet beoordeeld.

### Een shop met een zelfondertekend certificaat

Als geen enkele instantie die de bridge kent instaat voor het certificaat van
een `https://`-shop (vaak het geval bij een Ownfoil thuis), leest de bridge de
shop niet en stuurt hij er niets naartoe, zelfs niet de aanmeldgegevens.
*Bronnen* toont dan de vingerafdruk van de sleutel van de shop en drie keuzes:

- **Deze keer vertrouwen**: de bridge accepteert deze sleutel tot hij opnieuw
  start.
- **Deze sleutel vastzetten**: de bridge accepteert hem altijd (`pin_spki` in de
  configuratie).
- **Weigeren**: de bridge stuurt niets naar deze shop en vraagt het niet meer
  (`refuse_spki`). Zolang je niets kiest, wordt er ook niets verstuurd.

Iemand tussen de bridge en de shop zou er precies hetzelfde uitzien: vergelijk
de vingerafdruk voordat je hem accepteert. Op de machine van de shop toont deze
opdracht hem:

```sh
openssl x509 -in cert.pem -noout -pubkey | openssl pkey -pubin -outform der | openssl sha256
```

Zodra een sleutel is geaccepteerd, accepteert de bridge alleen die. Toont de
shop een andere, dan leest de bridge de shop niet meer en vraagt hij het je
opnieuw; een certificaat dat met dezelfde sleutel is vernieuwd, blijft
geaccepteerd. Elke keuze kun je op dezelfde pagina wijzigen. Een shop met een
erkend certificaat werkt zoals voorheen, zonder dat je iets hoeft te beslissen.
Deze regels zijn van de bridge zelf; de Lantern-specificatie behandelt ze niet.

### De games van de shops, bewaard op de bridge

Een game die een console uit een shop haalt, wordt daar maar één keer gelezen.
Elk deel dat binnenkomt wordt gecontroleerd, op de schijf van de bridge bewaard
en van daaruit naar elke console gestuurd die erom vraagt, ook terwijl de rest
nog binnenkomt. Een bewaarde game blijft beschikbaar als zijn shop uit staat. De
bestanden van uw mappen worden nooit gekopieerd.

- **Ruimte.** Een vijfde van wat vrij is op de schijf, tenzij u een grootte
  opgeeft in *Instellingen › Bewaarde games*. Een tiende van de schijf blijft
  altijd vrij, welke grootte u ook opgeeft.
- **Als er geen ruimte meer is.** De games waar de laatste tijd de minste
  consoles om vroegen gaan eerst weg, nooit een game die wordt gedownload. Een
  game waar minder vraag naar is dan naar alle bewaarde, wordt doorgegeven
  zonder te worden bewaard.
- **Altijd hier.** Zet een game vast op zijn pagina in *Bibliotheek*: de game,
  de nieuwste update en de DLC worden gelezen voordat iemand erom vraagt en
  maken nooit plaats voor andere. *Bibliotheek › Bewaarde games* laat zien wat
  hier is, en waarom.
- **Nieuwe updates.** Een update voor een game die drie of meer consoles hebben,
  wordt hier 's nachts tussen 1 en 7 uur gelezen, zodat niemand op de shop
  wacht. Geef andere uren op met `ahead_from` en `ahead_to` (twee keer
  hetzelfde: op elk moment), of `ahead = false`.
- **Een trage map.** Een map op een NAS achter een traag netwerk kan als een
  shop worden behandeld: *Deze map is traag* bij *Bronnen*, of `slow = true` in
  zijn `[[sources]]`.
- **Waar.** In `cache/`, in de statusmap. Downloaden veel consoles bij u, geef
  dan een map op een snelle schijf (koppel die in een container eerst aan) en
  geen netwerkshare.
- **Back-ups.** De bewaarde games zitten er niet in: de shops hebben ze nog.
  Laat `cache/` weg als u de statusmap zelf kopieert.

```toml
[cache]
enabled = true
gib = 0                      # 0: een vijfde van wat vrij is
ahead = true                 # de nieuwe updates, voordat iemand erom vraagt
ahead_from = 1               # tussen deze uren
ahead_to = 7
directory = "/data/games"    # optioneel
```

Dit uitzetten, of een andere map kiezen, verwijdert wat bewaard was.

### Een RomM-server

Als de bridge de bibliotheek van RomM alleen-lezen kan aankoppelen, voeg dan de
map `roms/switch` daarvan toe: dat is het snelst en werkt ook als RomM uit
staat. Voeg anders RomM zelf toe (5.3 of nieuwer):

1. Maak in RomM een gebruiker voor de bridge aan, zonder de beheerdersrol, en
   een API-token voor die gebruiker met twee rechten en niet meer: `roms.read`
   en `platforms.read`.
2. Zet het token in een omgevingsvariabele van de bridge en geef de naam van
   die variabele op onder *Bronnen* (`token_env`). Het token zelf komt niet in
   de configuratie en niet in een logboek.

Bij de eerste lezing gaat de hele Switch-bibliotheek één keer door de bridge,
met `remote_rate`, om de hashes te berekenen, en RomM noteert elk bestand als
download in zijn eigen logboek. Staat RomM uit, dan werken de andere bronnen
gewoon door en zijn de games ervan weer te downloaden zodra het terug is. In
delen geknipte pakketten, archieven en homebrew worden overgeslagen:
*Genegeerde bestanden* zegt per bestand waarom. Een `.nup` wordt geserveerd zoals
uit een map, zodra de bridge de header heeft gelezen.

Een spel zonder titel-id in de naam wordt herkend aan de header van het pakket,
die de bridge met een paar kleine verzoeken leest (RomM noteert elk ervan als
download). Dat geldt voor elke winkel en vraagt geen sleutel. Een cartridgedump
(XCI) en een pakket zonder ticket zeggen meestal niet welk spel het is: zet
`[titel-id]` in de naam. Of kies als beheerder *Het spel kiezen* onder
*Bibliotheek › Genegeerde bestanden*: zoek het op naam of typ de id, en geef
aan of het bestand het spel, een update of een DLC is. Het bestand wordt niet
gewijzigd. De keuze geldt tot u haar verwijdert of het bestand wordt vervangen,
wordt niet gebruikt als het bestand zelf een ander spel blijkt te noemen, en
zit in de back-up.

De bridge neemt ook over wat u in RomM voor elk spel koos: naam, tekst, genres,
uitgever, datum, cover, schermafbeeldingen en leeftijdsclassificaties. Die gaan
voor op wat Atlas zegt; beschrijven meerdere bronnen een spel, dan komt elk veld
uit de eerste die het heeft, in de volgorde van *Bronnen*. Een naam die RomM
alleen uit het bestand las, wordt niet overgenomen, en een
leeftijdsclassificatie telt alleen als RomM de instantie noemt die haar gaf. De
afbeeldingen lopen via de bridge, en het token komt nooit op een console of
telefoon.

Is de map van RomM al een bron, voeg dan ook RomM toe en vink *Alleen de bladen
en de covers overnemen* aan (`files = false`): de bestanden worden dan op de
schijf gelezen en RomM wordt alleen om de bladen gevraagd. Met een knop bij
*Bronnen* wisselt u later van het een naar het ander.

### Een andere bridge, of een Lantern-server

Je bridge kan de games van een andere tonen: die van een familielid, of die van
jezelf op een andere plek. Kies in *Bronnen* *Een andere bridge, of een
Lantern-server*, geef het `https://`-adres en druk op *Toevoegen*. De pagina
toont een code: wie de andere server beheert, keurt die goed in *Koppelingen*,
voor een account naar keuze. Plak met een uitnodiging de link ervan: er hoeft
niets goedgekeurd te worden.

Je bridge heeft dan de rechten van dat account en niet meer: een
leeftijdsgrens, een blokkering of een verborgen game daar telt ook hier, en als
de toegang wordt ingetrokken, verdwijnen de games meteen uit je bibliotheek.
Staat de andere server alleen uit, dan blijven de games in de lijst en worden
de hier bewaarde nog steeds verstuurd.

Een game gaat over één bridge: wat de andere van nog een andere server haalt,
wordt weggelaten, dus twee bridges kunnen elkaar lezen. Een bridge die voor
iedereen openstaat (`public`), leest geen andere. De toegang staat verzegeld in
`links.json`, naast de instellingen. De volledige kopie bevat die, de zip niet:
maak na het herstellen van een zip opnieuw verbinding.

Is die bridge van iemand anders, zeg dat dan bij het toevoegen: niemand ziet
de games ervan tot je kiest wie. De pagina *Gekoppelde bridges* zegt voor elke
bridge wat je geeft, wat je krijgt en wie het ziet, en verbreekt de koppeling.
[Hoe gekoppelde bridges werken](linked-bridges.md) (in het Engels).

Een andere bridge kan ook de **mirror** van de jouwe zijn, of de jouwe die van
de andere: hij bewaart kopieën van de games waar de consoles het meest om
vragen, en geeft ze zelf. Op de kaart van de bron: *Zijn bestanden als mirror
geven*; op de bridge waarvan de games zijn: *Bronnen › Mirrors*, dan
*Accepteren*. Een machine kan ook alleen dat doen. Accepteer alleen een machine
die je vertrouwt: er staan hele games op. [Hoe mirrors werken](mirrors.md) (in
het Engels).

Als je bridge uitvalt, blijft een console haar games bij je mirrors halen, met
een **pas** van haar laatste bezoek, 7 dagen geldig. Die kan niet worden
teruggeroepen: een console die je intrekt, kan bij een mirror die je bridge
niet bereikt doorgaan tot haar pas afloopt. Het aantal dagen staat in
*Instellingen › Als deze bridge uitvalt*. Na een herstel zijn alle eerder
gegeven passen waardeloos. [Wat de consoles nog
vinden](mirrors.md#while-your-bridge-is-down) (in het Engels).

Twee bridges kunnen ook voor elkaar **invallen**: elke bridge laat bij de
andere een verzegelde kopie van zichzelf achter, en op de dag dat een machine
uitvalt, start de andere haar bridge weer, met dezelfde accounts en consoles.
Kies wat je achterlaat in *Bronnen › Reserve*, en laat het daar accepteren.
Niemand neemt het vanzelf over: je herstelsleutel is nodig (sectie 2). [Hoe de
reserve werkt](standby.md) (in het Engels).

### Homebrew van Bivouac en andere bronnen

*Homebrew* leest één keer per dag
[Bivouac](https://boreale-labs.github.io/Bivouac/), een openbare lijst met
homebrew. Niets ervan bereikt de consoles voordat je het kiest: *Homebrew
kiezen* toont elk met eerst de bekende risico's, dan het niveau, wat het nodig
heeft en wat je in plaats daarvan gebruikt als de maker is gestopt. Wat een
console kan beschadigen of voor anderen kan openen, wordt pas aangeboden als je
aanvinkt dat je hebt gelezen waarom.

De bridge haalt elk bestand één keer bij de maker, controleert de grootte en de
SHA-256, bewaart het en serveert het vanaf de eigen schijf aan elke console.
Een bestand dat niet is wat er beschreven staat, wordt niet geserveerd. Wordt
later een ernstig risico bekend, dan wordt de homebrew bij de consoles
ingetrokken en *Start* meldt het: jij beslist.

*Wat ze uit zichzelf aanbiedt* kan alles vanaf een niveau aanbieden; homebrew
met een bekend risico blijft erbuiten, tenzij je anders zegt. *Uitschakelen*
stopt het lezen en bewaart je keuzes.

*Een bron toevoegen* neemt het adres van elke andere bron in hetzelfde open
formaat. De pagina toont eerst de naam en de host: alleen wie haar publiceert,
staat ervoor in. Een adres in je eigen netwerk wordt geweigerd, tenzij je zegt
dat het van jou is. Sommige homebrew wordt met de hand geïnstalleerd, omdat de
bestanden horen waar een server niet mag schrijven: de pagina zegt het. Je
keuzes staan in `homebrew-choices.json`, dat beide back-ups bevatten.

## 5. Updates

Er is nog niets uitgebracht, dus een update is een nieuwere ontwikkelimage:

1. Maak een back-up (sectie 2).
2. Download die: `docker compose pull`.
3. Herstart: `docker compose up -d`.

`dev` schuift met elke wijziging op. Wil je zelf kiezen wanneer je bijwerkt, of
teruggaan als er een stuk is, geef dan de image van één commit op,
`ghcr.io/boreale-labs/lantern-bridge:sha-<commit>` (de eerste zeven tekens); die
blijft 30 dagen bewaard. Voer vanuit een checkout in plaats daarvan
`git pull && git submodule update --init --recursive` uit en herstart.

Instellingen die op de pagina's zijn opgeslagen, gelden zonder herstart. Alleen
het adres en de poort waarop de server luistert (`--host`, `--port`) vereisen er
een. Bewaar vóór een update een back-up die je kunt terugzetten: een herstel
weigert een archief met een nieuwer schema, dus teruggaan naar een oudere versie
betekent een archief terugzetten dat met die oudere versie is gemaakt.

De bridge controleert eens per dag op GitHub of er een nieuwere release is en
meldt dat op *Start* (`update_check = false` zet dit uit). Hij downloadt
niets.

### Terwijl je aan de server werkt

Zet de bridge in onderhoud in plaats van hem te stoppen als je een schijf vervangt
of de games verplaatst. De consoles krijgen bericht, houden hun bibliotheek, laten
hun downloads wachten en gaan daarna vanzelf verder, een paar tegelijk.

Begin, plan of beëindig het op de pagina *Status en logs › Onderhoud*: hoelang
het duurt, een paar woorden voor de spelers, en hoeveel consoles aan het
downloaden zijn. Zolang het duurt, staat het boven aan elke pagina. De opdracht
doet hetzelfde:

```sh
docker exec bridge lantern-bridge maintenance on --for 2h --text "Terug om 23.00 uur"
docker exec bridge lantern-bridge maintenance on --at 21:00 --until 23:00
docker exec bridge lantern-bridge maintenance status
docker exec bridge lantern-bridge maintenance off
```

- Wat aan het downloaden was, gaat nog 15 minuten door (`--grace`) en wacht daarna.
- Het onderhoud stopt vanzelf op het einde dat je opgeeft, behalve met `--stay`.
  Zonder einde stopt het na 24 uur. Een herstart verandert daar niets aan.
- De pagina's, `/healthz` en de API blijven open, en een console waarvan het account
  het recht `admin` heeft, leest de bibliotheek nog steeds.
- Een bron die intussen niet antwoordt, geeft geen storing en stuurt vóór het einde
  geen melding. Een volle of defecte schijf wordt nog steeds meteen gemeld.
- Wie dat bij *Mijn meldingen* heeft gekozen, krijgt een dag ervoor bericht
  (`--warn 1h`, `--warn never`), opnieuw als de tijd verandert, en na afloop als de
  eigen console moest wachten.
- Laat de bridge draaien als dat kan: een console die helemaal niets vindt, kan niet
  weten waarom.

## 6. Toegang tot de beheerpagina's

Bij de eerste start wordt een eenmalige **installatiecode** naar het log
geschreven (zoek naar `setup code`). Voer die in met de naam en een sterk
wachtwoord voor de eigenaar. `/admin/start` leidt een lege bridge door zijn
eerste bron, eerste inlezing en eerste koppeling. Eerst vraagt die waarvoor de bridge dient, en een bridge zonder games wordt niet om een bron gevraagd. Daarna:

- **Rollen.** Alleen-lezen ziet *Start*, de bibliotheek en de activiteit;
  manager voegt het logboek, de apparaten en de accounts toe; beheerder voegt de
  bronnen, de instellingen, de logs en de ontwikkelaarspagina toe; eigenaar
  voegt het maken en toekennen van rollen, de back-up en het exporteren en
  importeren van instellingen toe. Geef elk account de laagste rol die nodig is
  en neem de rol weer af van wie haar niet meer nodig heeft. De eigenaar kan ook
  andere rollen maken uit gekozen machtigingen (*Instellingen › Rollen*) en ze
  aan accounts of aan de groepen van een single sign-on geven; niemand geeft een
  recht dat hij zelf niet heeft.
- **Sessies.** *Instellingen › Sessies* toont wie waarvandaan is aangemeld. Beëindig
  een sessie die je niet herkent; een sessie eindigt vanzelf na 30 minuten
  inactiviteit (hoogstens 8 uur).
- **Aanmeldlimieten.** Vijf foute wachtwoorden in vijf minuten vanaf één adres,
  of dertig in vijftien minuten voor één naam, blokkeren verdere pogingen een
  tijdje; het logboek noteert de blokkering zonder het adres.
- **Tweestapsverificatie.** Iedereen kan ze voor zichzelf inschakelen, via *Mijn
  account* of *Beveiliging*: na het wachtwoord vragen de pagina's om een code
  van zes cijfers uit een authenticator-app of een wachtwoordmanager zoals
  1Password. Tien herstelcodes, één keer getoond, vervangen een verloren
  telefoon. *Instellingen › Tweestapsverificatie* maakt ze verplicht voor de
  accounts met een rol, of voor iedereen, na het opgegeven aantal dagen
  (`[two_factor]`). Consoles en API-tokens vallen erbuiten. Een belangrijke
  wijziging (rollen, toegang, tokens, back-up) vraagt tien minuten na het
  aanmelden opnieuw om het wachtwoord of de code. Voor wie alles kwijt is, reset
  een beheerder het account op het tabblad *Toegang* (iemand die niet minder mag
  dan dat account, als het een rol heeft); vanaf de machine `lantern-bridge
  account reset-two-factor <naam>`. De klok van de machine moet juist staan. De
  geheimen zijn verzegeld met `seal.key`, naast de instellingen en in geen
  enkele back-up; `LANTERN_BRIDGE_SEAL_KEY` noemt een ander bestand (32
  willekeurige bytes in base64) om de sleutel elders te bewaren. Zonder die
  sleutel werken de codes niet meer, de herstelcodes nog wel.
- **Passkeys.** Op dezelfde pagina's kan iedereen passkeys toevoegen: daarmee
  meld je je aan met een vingerafdruk, een gezicht of een pincode, zonder
  wachtwoord of code, en een wachtwoordmanager zoals 1Password bewaart ze op
  al je apparaten. De pagina's hebben een https-adres met een naam nodig, en
  een certificaat dat de browser zonder waarschuwing vertrouwt: een IP-adres
  of gewoon http volstaat niet. Een passkey hoort bij die naam: verandert de
  naam van de server, meld je dan aan met het wachtwoord en voeg een nieuwe
  toe. Achter een proxy moet `trusted_proxies` ingesteld zijn, zodat de server
  de geopende naam kent. De opdrachten hierboven en het resetten via de
  pagina's verwijderen ook de passkeys.
- **Aanmelden via een provider.** Met een authenticatieproxy stel je
  `[sign_in.proxy]` en `trusted_proxies` in (zonder dat weigert de modus te
  starten). Met OpenID Connect stel je `[sign_in.oidc]` in met `issuer`,
  `client_id`, `secret_env` en `public_url`; het redirectadres bij de provider
  is `<public_url>/admin/login/oidc/callback`. Koppel de groepen van de provider
  aan rollen in `[sign_in.roles]`, en stel `local = false` in zodra iedereen
  zich van buitenaf aanmeldt, zodat er geen wachtwoordformulier wordt
  aangeboden. Wie van buiten komt, komt binnen met de rol van zijn groepen; via
  *Mijn account* maakt die persoon een eigen account, gekoppeld aan wat de
  provider of de proxy over die persoon zegt en nooit aan een naam, en een
  bestaand account koppel je op de pagina *Beveiliging* ervan.
- **Het logboek** registreert wijzigingen (wie, wat, wanneer) zonder paden of
  geheimen. Exporteer het vanaf de pagina's (`/admin/activity/export`) als je
  het moet bewaren. Het staat op de pagina *Activiteit*, onder wat er bezig
  is, en zes filters ordenen het: bestanden, consoles, accounts, berichten,
  aanmeldingen, bridge. Het tabblad *Verkeer* toont de snelheden, de apparaten
  en de laatste dagen.

### Iemand uitnodigen

- **Eén formulier.** *Accounts › Iemand uitnodigen* vraagt een naam en wat de
  persoon mag, en maakt het account en de uitnodiging samen aan. Heeft iemand
  al een account, gebruik dan *Een console toevoegen* op de pagina ervan: de
  console krijgt de rechten van dat account.
- **Wat u geeft.** De pagina toont daarna het adres van de server, een code en
  een QR-code die beide op een telefoon opent. Een uitnodiging geldt voor één
  console en zeven dagen, tenzij u dat bij *Opties* wijzigt. Wie de code heeft,
  kan hem gebruiken: geef hem alleen aan die persoon; *Deze uitnodiging
  intrekken* stopt hem meteen.
- **Het adres is dat waarop u de pagina's hebt geopend.** Open ze op het adres
  dat de consoles gebruiken, niet op `localhost`: de pagina zegt het als ze
  geen adres kan geven.
- **Ze volgt de console.** Laat de pagina open: ze zegt wanneer de console
  gekoppeld is.

### De eigen pagina's van de accounts

- **Een account openen voor de persoon.** Op het tabblad *Toegang* van de
  accountpagina geeft *Link maken* een link die één keer werkt, binnen zeven
  dagen. De persoon kiest daar een wachtwoord, of meldt zich aan via uw OpenID
  Connect-provider. Op `/account` ziet die persoon de eigen apparaten en
  activiteit, en keurt zelf een nieuw apparaat goed, binnen de rechten van het
  account. `/admin/` blijft altijd gesloten.
- **Een certificaat gebruiken dat browsers accepteren.** Deze pagina's
  antwoorden overal waar de bibliotheek antwoordt, met of zonder
  `admin_lan_only`, en weigeren `http://` vanaf een andere machine. Geef de
  proxy een certificaat van een openbare autoriteit; voor een server die alleen
  in uw netwerk bereikbaar is, levert de DNS-challenge van die autoriteit er
  een zonder een poort te openen. Niemand hoort een wachtwoord te typen na een
  browserwaarschuwing: keur het apparaat zelf goed, of geef een
  uitnodigingscode.
- **Provider.** Registreer met OpenID Connect ook
  `<public_url>/account/login/oidc/callback` als omleidingsadres.
- **Statuspagina.** `/status` zegt mensen of de bridge werkt: elke dienst, sinds
  wanneer, en de recente storingen, zonder adres, bestand, versie of naam. Wie
  bij een account is ingelogd, ziet haar; *Instellingen › Toegang*
  (`status_page`: `accounts`, `everyone` of `admins`) opent haar voor iedereen
  of houdt haar voor de beheerders, die haar met de details onder *Status en
  logs* hebben.
- **Activiteit.** `[account_pages]` bevat `activity_days` (standaard 30, van 0
  tot 90; 0 bewaart niets) en `enabled` (`false` sluit de pagina's). Van elke
  download bevat de lijst ook de versies en wanneer elke versie voor het laatst
  is gedownload; de pagina zegt dat. De beheerpagina's tonen deze lijst niet,
  maar hij staat in `diary.sqlite3`, dat u kunt openen: vertel het de mensen
  die de server gebruiken. Met hun toestemming leest *Statistieken* de
  downloads erin (zie *Telemetrie*). Dezelfde pagina toont elke persoon hoeveel
  de eigen consoles ontvingen, hoe snel en wat ze aan de kant van de server
  tegenhield, over 24 uur, 7 dagen of zo lang de activiteit wordt bewaard; de
  activiteit wissen wist dit ook.
- **Een kopie van de eigen gegevens.** *Een kopie downloaden*, op hun pagina,
  geeft alles wat de bridge over het account bewaart in een ZIP-bestand:
  apparaten, activiteit, berichten, verzoeken, back-ups van savegames,
  app-back-ups en telemetrie. Er staat geen wachtwoord of code in, en geen naam
  van een beheerder. Het laatste netwerkadres van elk apparaat staat er wel in,
  en iedereen die het account deelt, kan het downloaden.
- **Op de console.** Een Lantern-app die om het recht `account` vraagt, toont
  hetzelfde account, dezelfde apparaten en dezelfde activiteit, en kan de
  activiteit wissen. *Volledig* en *Kind* hebben dit recht, *Gast* niet. Een
  apparaat dat is gekoppeld voordat de app erom vroeg, moet opnieuw worden
  gekoppeld. Elk apparaat kan zichzelf afmelden: de toegang eindigt dan ook op
  de server.
- **Back-up.** De back-up bevat noch de wachtwoorden (`people.json`), noch de
  activiteit. Geef na een herstel nieuwe links.

### Berichten

- **Wat het is.** Iemand schrijft u vanuit de eigen Lantern-app of vanaf
  `/account`, en u antwoordt in *Berichten*. U kunt ook iets aan alle accounts
  aankondigen. De beheerders en de eigenaar lezen deze gesprekken; de managers
  en de alleen-lezen-accounts niet. Elk account ziet alleen het eigen gesprek.
- **Meer dan tekst.** Een bericht kan een titel, vette woorden, lijsten, een
  afbeelding en een prioriteit hebben, en in de lijst, als melding, als banner
  of op het volledige scherm verschijnen. Tot drie knoppen openen een spel, een
  update, een homebrew, een scherm van de app of een link, of stellen een vraag:
  *Berichten* telt dan de antwoorden en zegt wie ze gaf. Een voorbeeld toont het
  resultaat vóór het verzenden. Een app die dit niet kan tonen, toont de tekst.
  `rich = false` in `[messages]` zet het uit.
- **De editor.** *Nieuw bericht* toont de tekst zoals die eruit zal zien
  (plakken en ongedaan maken kan), met het scherm van de console ernaast, donker
  of licht, en wat er nog ontbreekt voor het verzenden. Wat u schrijft, wordt
  tijdens het typen op de bridge bewaard, alleen voor u: uw concepten wachten in
  *Te sturen* en worden gewist als niemand ze `days` dagen aanraakt.
- **Eerst proberen.** *Eerst naar mij verzenden* geeft het bericht aan het
  account dat u kiest, en aan niemand anders. Als iemand een vraag beantwoordt,
  zeggen de meldingen en de waarschuwingen op het apparaat dat, nooit wat het
  antwoord was.
- **Later.** *Wanneer het vertrekt* neemt een dag en een tijd, in uw eigen
  tijdzone. Wie het bericht ontvangt, wordt bij het vertrek bepaald. Staat de
  bridge dan uit, dan verstuurt hij het bericht zodra hij terug is, tot een uur
  te laat; daarna wacht het bericht in *Te sturen* op uw beslissing. Een
  herstart verstuurt het nooit twee keer.
- **Tien seconden om te annuleren.** Wat u vanuit de editor verstuurt, vertrekt
  tien seconden later: *Verzenden annuleren* maakt er weer een concept van. De
  andere beheerders zien in *Te sturen* wat wacht en kunnen het stoppen.
- **Sjablonen.** *Als sjabloon bewaren* bewaart de tekst, de knoppen en de
  weergave, om een ander bericht mee te beginnen. Vier horen bij de bridge. De
  sjablonen zitten in de back-up; de concepten en wat wacht niet.
- **Gezien of niet.** *Verzonden berichten* toont per aankondiging wie die zag
  en wie antwoordde, en *Statistieken* vat het samen. Alleen wie akkoord gaat,
  zegt wat die zag, in de app of met *Zeggen welke berichten ik heb gezien* op
  de eigen pagina: het account en de minuut, verder niets. De anderen zijn
  “onbekend”, nooit “niet gezien”. *Stoppen en wissen* wist wat er is gezegd.
  `views = false`, of de berichten uitzetten, wist alle weergaven en alle
  akkoorden.
- **Herinneren.** Onder een bericht in *Verzonden berichten* staan knoppen om
  te schrijven aan wie het niet heeft gezien, wie niet heeft geantwoord of wie
  een bepaald antwoord gaf: ze openen *Schrijven aan consoles die u kiest* met
  dat filter, en het bericht schrijft u zelf. Er gaat nooit iets vanzelf uit.
  Een herinnering bereikt alleen mensen die er in de telemetrie van hun console
  ook mee instemden voor berichten gekozen te worden; de knop zegt hoeveel.
  “Niet gezien” geldt alleen voor wie deelt wat er is gezien. Voegt u nog een
  filter toe, dan worden consoles die niet genoemd mogen worden niet meer
  bekeken: beide samen zouden verraden wie het zijn.
- **Wie mag schrijven.** Een nieuw account met het profiel *Volledig* of
  *Kind*. Een account van vóór de berichten heeft dit recht pas als u het in
  *Berichten* aanvinkt, en de apparaten moeten daarna opnieuw worden
  gekoppeld: een gekoppeld apparaat krijgt nooit vanzelf een recht. Een eerder
  gemaakte uitnodiging houdt de rechten die ze had.
- **Op de hoogte.** Het logboek, de meldingen en MQTT zeggen wie heeft
  geschreven en vanaf welk apparaat, nooit de tekst.
- **Limieten.** `[messages]` bevat `enabled` (`false` zet ze uit), `days`
  (standaard 90, van 1 tot 365: daarna wordt een bericht gewist), `kept` (500
  per gesprek), `per_minute` (10) en `per_day` (100) voor wat één account mag
  schrijven.
- **Wissen en back-up.** Een account verwijderen wist de berichten ervan. De
  back-up bevat er geen (`messages.sqlite3`, `messages-handled.json`,
  `sendings.sqlite3`, `outbox.sqlite3`): na een herstel op een nieuwe machine
  zijn de gesprekken weg.

### Spelverzoeken

- **Wie vraagt wat.** Een Lantern-app kan om een spel vragen dat de bibliotheek
  niet heeft. *Spelverzoeken*, in het menu, heeft een regel per spel, met wie
  erom vroeg en wanneer; *Start* toont de laatste. De pagina van een account
  heeft de eigen verzoeken, en de persoon ziet ze op `/account`, waar er een
  kan worden ingetrokken.
- **Antwoorden.** *Weigeren* heeft plaats voor een woord uitleg, *Schrijven*
  opent een bericht en *Markeren als toegevoegd* is voor een spel dat de bridge
  niet ziet. Elk antwoord gaat naar iedereen die erom vroeg, of vanaf de pagina
  van een account alleen naar die persoon, en is definitief. Een verzoek sluit
  vanzelf wanneer het spel in de bibliotheek komt.
- **Wie mag vragen.** Een account met het recht om spellen te vragen: de
  voorinstellingen *Volledig* en *Kind* hebben het, *Gast* niet.
- **Een vriend vragen.** *Een vriend vragen* geeft een verzoek door aan de
  bridge van iemand anders, één tegelijk: die leest de naam van het spel en die
  van uw bridge, nooit wie erom vroeg. Een gekoppelde bridge die u om een spel
  vraagt, heeft een eigen regel. [Hoe het
  werkt](linked-bridges.md#ask-a-friend-for-a-game) (in het Engels).
- **Uitzetten.** `enabled = false` in `[requests]`, of *Instellingen ›
  Spelverzoeken*: niemand kan nog vragen en de pagina's verdwijnen. Wat
  gevraagd is, blijft bewaard tot u het weer aanzet.
- **Wissen en back-up.** De bridge bewaart wie om welk spel vroeg, wanneer, en
  het antwoord, in `requests.sqlite3`. Een account verwijderen wist de
  verzoeken ervan. De back-up bevat er geen.

### Verlanglijst, en spellen gekozen op een website

- **De verlanglijst.** Iedereen heeft een lijst met spellen om te onthouden,
  *Mijn verlanglijst* op `/account`. Een console die haar verlanglijst met
  deze server synchroniseert, toont dezelfde lijst. In het beheer ziet u die
  niet.
- **Wanneer een gewenst spel uitkomt.** *Mijn verlanglijst* toont de dag waarop elk spel uitkomt, of de aangekondigde maand, het kwartaal of jaar, met een link naar de pagina in de eShop. Wie *Een gewenst spel is uit* koos in *Mijn meldingen*, hoort het één keer, op de dag van de eShop van zijn taal (Europa, Amerika of Japan), anders de vroegst bekende: op de pagina, op de apparaten, per e-mail of in de samenvatting. De eerste wens zet het aan, op de pagina en op de apparaten. Alleen een dag wordt gemeld, een verschoven datum niet opnieuw, en een spel dat al uit was toen het werd gewenst nooit. Een e-mail noemt het spel, dus de dienst die hem vervoert leest die naam; een melding op een apparaat noemt niets. De dagen komen van Atlas (`platforms/switch/dates.json`), eenmaal per dag gelezen en op de brug vergeleken: niets over een wens verlaat haar. Met `atlas = false` verschijnt hier niets van.
- **De domotica.** Als een van uw [webhooks](webhooks.md) *Gewenst spel uit* ontvangt, of de API aanstaat, biedt *Mijn meldingen* iedereen aan die ook in te lichten. Het staat uit tot het vakje is aangevinkt, en de gebeurtenis noemt dan het account en het spel.
- **Komende games.** *Binnenkort*, naast je verlanglijst, toont per maand de games die Atlas aankondigt, daarna die waarvan alleen het kwartaal of jaar bekend is, met hoes, eShop-pagina en een knop om ze op de verlanglijst te zetten.
- **Een spel of een serie volgen.** *Wat ik volg*, op `/account`, meldt iemand
  de updates en DLC van een spel, of de nieuwe spellen van een serie; een spel
  van de verlanglijst meldt wanneer het binnenkomt. Ieder kiest waar bij *Mijn
  meldingen*. Veel bestanden die samen binnenkomen zijn één bericht, en een
  spel boven de strengste leeftijdsgrens, van het account of van zijn consoles,
  wordt nooit gemeld.
- **Voor u.** De startpagina van `/account` stelt spellen op deze server voor
  die lijken op wat iemand speelt, hier heeft gedownload of volgt, met de
  reden. De berekening is die van de apps op de console: gelijkenis (Atlas), serie, studio, genres, bekendheid en scores. Wat iemand speelt en heeft, komt uit de
  telemetrie die hun consoles delen, nooit van een app die alleen voor de
  ranglijsten is toegestaan, en niet meer zodra u de telemetrie uitzet. Alleen
  die persoon ziet de lijst. Een spel dat de leeftijdsgrens verbergt, wordt
  nooit voorgesteld of genoemd. Een spel kan worden weggelegd of het onderdeel
  verborgen.
- **De pagina van een game.** Op `/account` zegt die eerst welke van hun
  consoles de game heeft, in welke versie, en wat er nog te installeren is, dan
  de ruimte die hij inneemt en hoe lang een console zou wachten. Ze kent alleen
  de consoles waarvan de Lantern-app het doorgeeft. Jouw pagina, in de
  bibliotheek, zegt hoeveel consoles de game hebben en hoeveel hem in 30 dagen
  hebben gedownload, nooit welke of van wie, en leidt naar zijn pagina op
  Atlas.
  Een console met een ouder systeem dan wat hij zou ophalen, het spel of de
  update, wordt daar en naast de verzendknop gemeld, met beide versies; die
  van u zegt hoeveel het er zijn. Daarvoor is een pakket nodig dat een
  systeem noemt of verraadt, en een console die het zijne deelt.
  De spelpagina verwijst dan op Bivouac naar Goldleaf (een geïnstalleerde
  update verwijderen) en Sphaira (opties die de eis verlagen).
- **Een spel naar een console verzenden.** Op de pagina van een spel dat u
  hebt, laat *Naar een console verzenden* iemand een van de eigen consoles
  kiezen, of allemaal. De console haalt het spel op de volgende keer dat de
  Lantern-app er open is, en vraagt het voor de download, tenzij daar anders
  is gekozen. *Verzonden spellen* zegt wat wacht, wat geïnstalleerd is en wat
  geweigerd of mislukt is, en laat annuleren. De app van de console moet dit
  kunnen; een eerder gekoppelde console moet opnieuw worden gekoppeld. Een
  spel wacht hoogstens 30 dagen en gaat nooit voorbij een leeftijdsgrens.
  *Instellingen › Spellen naar de eigen consoles verzenden* zet alles uit. Wat
  verzonden is, staat in `pickups.sqlite3` en is alleen van wie het verzond: u
  ziet het niet. Een account verwijderen wist het zijne, en de back-up bevat
  er niets van.
- **Vanaf een website.** Een site die spellen toont, kan naar een spel op uw
  server verwijzen, op
  `/.well-known/lantern-title?platform=switch&title_id=0100ABCD00010000`. De
  persoon meldt zich aan en vindt het spel: of uw server het heeft, een knop
  om u erom te vragen en een om het op de verlanglijst te zetten. De link
  openen verandert niets, en de site komt niets te weten. Een spel boven de
  leeftijdsgrens van een account ziet eruit als een spel dat u niet hebt.
- **De eigen lijst naar een site sturen.** Een site zoals
  [Atlas](https://atlas.boreale.dev) kan zeggen welke spellen al op uw server
  staan, zodra iemand haar de eigen lijst stuurt: die begint op de site, meldt
  zich aan en drukt op een knop die de site noemt. De site krijgt de nummers
  van de spellen die de persoon ziet, verder niets, en bewaart ze in diens
  browser. *Instellingen › Websites*, of `[sites]` met `enabled` en `origins`,
  zegt welke sites erom mogen vragen. Het staat uit tot u het aanzet, tenzij
  uw bibliotheek voor iedereen open is.
- **De eigen lijst voor een site bewaren.** Wie op zo'n site spellen markeert
  (gespeeld, in bezit, gewenst), kan die lijst hier in het eigen account laten
  bewaren, om die op andere apparaten terug te vinden. Men begint op de site,
  meldt zich aan en drukt op een knop die de site noemt; de site voegt dan de
  lijst van dat apparaat samen met de lijst die hier wordt bewaard. De site
  krijgt die lijst en verder niets, en leest niets uit zichzelf: elke keer
  moet op de knop worden gedrukt. Onder *Mijn account* ziet men wat wordt
  bewaard en wist men het. Dezelfde instelling zegt welke sites erom mogen
  vragen. De lijsten staan in `site-lists.sqlite3` en gaan alleen de persoon
  zelf aan: de pagina's tonen ze u niet. Een account verwijderen wist de
  lijsten ervan, en alleen de volledige kopie bevat ze.
- **Uitzetten.** De link antwoordt alleen zolang de eigen pagina's van de
  accounts aanstaan.
- **Wissen en back-up.** De verlanglijsten, en wat elke console zegt te hebben
  geïnstalleerd, staan in `sync.sqlite3`. Een account verwijderen wist die van
  dat account. De back-up bevat er geen.

### Diensten

*Instellingen › Diensten* toont alles wat de bridge doet: een kaart per dienst met zijn onderdelen. Gameverzoeken, games die naar een console gaan, bewaarde games, berichten, RSS-feeds, telemetrie, geschiedenis, ranglijsten en meetwaarden zet je daar aan en uit; app-back-ups en savegames zet je daar op *Uit*, *Optioneel* (standaard), *Voorgesteld* of *Vereist*; de rest zegt of het aan staat en verwijst naar de eigen pagina. Wat uit staat verdwijnt uit de menu's. Wat mensen hebben opgeslagen blijft en kan nog worden teruggehaald en gewist. Een console die om een vereiste dienst vraagt en waarvan de gebruiker die weigert, koppelt niet; al gekoppelde consoles worden nooit geblokkeerd, en een app die te oud is om erom te vragen krijgt te horen dat hij moet worden bijgewerkt. Ook *Games* heeft een schakelaar: uit heeft de bridge geen bibliotheek. Er wordt geen bron gelezen, consoles krijgen geen game aangeboden (homebrew, back-ups en de rest gaan door), en verzoeken, verzendingen, wensen, cheats, aanvoer, gekoppelde bridges en mirrors stoppen mee. Uw gamebestanden blijven onaangeroerd en met de schakelaar komt alles terug. Staan *Games* en *Homebrew* allebei uit, dan gaat *Downloads* ook uit, en de pagina zegt hoeveel bewaarde games dat verwijdert.

### App-back-ups

- **Wat het is.** Een app op de console (een homebrew die Lantern spreekt) kan
  hier een back-up van de eigen gegevens bewaren: de instellingen en wat de
  app heeft vastgelegd. De app versleutelt die eerst op de console, met een
  sleutel die de bridge nooit heeft. *App-back-ups* toont u wie er hoeveel
  bewaart, de grootte en de datum van de laatste, nooit de inhoud. Iedereen
  ziet en wist de eigen back-ups op `/account/app-backups`.
- **Wie mag dit.** Een nieuw account met het profiel *Volledig* of *Kind*. Een
  ouder account heeft dit recht pas als u het in *App-back-ups* aanvinkt, en
  de apparaten moeten daarna opnieuw worden gekoppeld. Op de console moet de
  persoon de back-up ook nog in de app aanzetten. Na de update die ze brengt,
  meldt *Start* dit totdat u op *Begrepen* drukt.
- **Limieten.** `[app_backups]` bevat `size_mib` (8, de grootste back-up),
  `kept` (10 per app en per console: de oudste verdwijnt), `device_mib` (128
  voor één console), `account_mib` (256) en `account_kept` (200) voor één
  account. Daarboven wordt een nieuwe back-up geweigerd tot er iets is gewist.
- **Uitzetten.** Met `enabled = false` wordt geen nieuwe back-up aangenomen.
  De eigenaars kunnen de bewaarde back-ups nog terughalen en wissen; als er
  geen meer is, zien de apps de functie niet meer.
- **Wissen en back-up.** Een account verwijderen wist de app-back-ups ervan. U
  kunt ze ook allemaal wissen op de pagina van het account: het account en de
  apparaten blijven. Wat een verdwenen account achterlaat (bijvoorbeeld na een
  herstel), blijft in *App-back-ups* staan, waar u het wist. Ze staan in de
  map `app-backups`, naast de andere bestanden van de bridge, en de back-up
  van de bridge bevat ze niet: kopieer die map zelf, met de bridge gestopt,
  als u ze na een herstel op een nieuwe machine wilt hebben. Wie de sleutel
  kwijt is, kan niemand helpen: alleen de app heeft hem.

### Telemetrie

- **Wat het is.** Een console kan u iets over zichzelf melden: het systeem, de
  geïnstalleerde spellen en homebrew, en de speeltijd per week. Een app die
  Lantern spreekt, vraagt het eerst aan de persoon op de console, deel voor
  deel, en verzendt niets voordat die instemt. Het staat standaard aan.
- **Wie het ziet.** U en de managers, in *Consoles* en
  op de pagina van het apparaat, met de naam van het account en van het
  apparaat. Iedereen ziet op `/account/telemetry` wat de eigen consoles hebben
  verzonden, en stopt het daar: een deel, een app of alles. Wat gestopt is,
  wordt hier meteen gewist.
- **Wat u vraagt.** *Instellingen › Wat deze server vraagt* bepaalt voor alles
  wat een console kan delen of het *Optioneel* is (de app vraagt het en de
  regel begint op Nee), *Voorgesteld* (de regel begint op Ja en de persoon kan
  nog steeds nee zeggen) of *Vereist* (een console waarvan de gebruiker
  weigert, wordt niet gekoppeld, en een console die er later mee stopt, wordt
  tegengehouden tot de gebruiker opnieuw instemt). In het begin is alles
  optioneel. Iets vereisen geldt alleen samen met *Elke console zien*,
  *Statistieken*, *Schrijven aan gekozen consoles* of *Ranglijsten*. U kunt
  een dag opgeven tot wanneer de al gekoppelde consoles hun toegang houden;
  *Consoles* markeert de tegengehouden consoles, en tegenhouden wist niets.
  Een app die ouder is dan deze keuze kan niet meer koppelen met een server
  die iets vereist. In het Europese recht is een vooraf aangevinkt vakje geen
  toestemming, en evenmin een toestemming waarvan de toegang afhangt: voor wat
  u voorstelt of vereist bent u zelf verantwoordelijk. Terwijl een apparaat
  koppelt, toont de pagina waarop u het goedkeurt waarmee de gebruiker heeft
  ingestemd, hoe ver de koppeling is en hoelang de code nog geldig is.
  Elk onderdeel kan ook *Geweigerd* worden: de app vraagt er niet om, en de
  bridge bewaart er niets van, ook als een app het stuurt. Weigeren wist wat
  er al van ontvangen is, daarom vraagt de pagina om bevestiging.
- **Wie downloadt wat.** *Statistieken* opent op *Downloads*: hoeveel er van
  deze server is vertrokken, dag na dag; welke consoles het meest hebben
  gedownload; op welke uren en dagen; naar welke netwerken en uit welke
  bronnen; en wat ontbreekt: de gevraagde spellen, die met een nieuwere versie
  en die op de consoles staan maar niet op deze server. Hoeveel elke console
  heeft gedownload weet de server zelf. Welke spellen zijn gedownload wordt
  alleen geteld bij consoles waarvoor met delen is ingestemd, en de pagina
  zegt nooit welke console welk spel heeft gedownload. Wat elke console heeft
  gedownload en de uren blijven 90 dagen bewaard, de rest 400.
- **Statistieken.** *Statistieken* telt de consoles waarvoor ook daarmee is
  ingestemd: welke systemen, modellen en apps ze hebben, vandaag en over een
  periode (7, 30, 90 of 365 dagen, of twee datums), desgewenst vergeleken met de
  periode ervoor. *Consoles* toont ze één voor één, gesorteerd op elke kolom,
  als er ook met tonen is ingestemd; van de andere zegt de pagina alleen
  hoeveel het er zijn. *Games en homebrew* toont hoeveel consoles elke game en
  elke homebrew hebben, en hoeveel een oudere versie hebben dan de nieuwste:
  die van deze server of, voor een game die hij niet heeft, die welke Atlas
  kent. De pagina toont ook dag voor dag hoeveel consoles iets verouderds
  hadden. Een homebrew wordt alleen vergeleken als deze server die onder
  dezelfde id aanbiedt. Filters maken deze pagina's smaller: een model, een
  versie van het systeem of van een app, een spel dat wel of niet is
  geïnstalleerd, hoe lang geleden een console iets liet horen. Elk cijfer van
  vandaag opent de consoles erachter. Een filter beoordeelt wat elke console
  het laatst zei, en een console die het niet zei, wordt nooit gekozen; de
  pagina zegt hoeveel dat er zijn. De tellingen van voorbije dagen noemen
  niemand en zijn dus niet te filteren: met een filter zijn de cijfers die van
  vandaag, en de grafiek van de systemen over de periode wordt getekend op
  basis van de consoles met een geschiedenis (zie hieronder), elk vanaf de dag
  waarop die begon; de pagina zegt hoeveel van de gekozen consoles dat zijn.
  Zijn er geen, dan staat er een zin in plaats van de grafiek. *Games en
  homebrew* toont met een filter alleen vandaag. Het adres van een pagina
  bevat de periode, de filters en de volgorde, dus u kunt het bewaren. Eén
  keer per dag noteert de bridge hoeveel consoles wat hadden, per UTC-dag en
  zonder enige naam. Deze tellingen blijven 400 dagen, ook wanneer iemand de
  eigen telemetrie stopt of wist, en de pagina van die persoon zegt dat. In
  een kleine groep is toch te raden van wie een console is. Een dag die de
  bridge niet heeft geteld, verschijnt als een gat, nooit als nul. Ze staan in
  `statistics.sqlite3`, en de back-up van de bridge bevat dat bestand wel.
- **Speeltijd.** *Statistieken › Speeltijd* telt de gespeelde tijd op per week,
  per spel en per console, voor de consoles waarvoor met delen en tellen is
  ingestemd. Een console zegt niet wie er speelde, op welke dag of hoe laat,
  dus een periode bestaat uit hele weken, van maandag tot en met zondag: de
  laatste of de laatste 4 die voorbij zijn, de 12 die een console stuurt (met
  de lopende), of de weken tussen twee die u kiest. Consoles met een
  geschiedenis zijn verder terug bekend: de pagina biedt dan ook de laatste 26
  en 52 weken aan, en de laatste 12 die voorbij zijn, zijn te vergelijken met
  de 12 ervoor. Een week die een console niet dekt, is niet bekend: die wordt
  weggelaten en verschijnt als een gat als geen console haar dekt, nooit als
  nul. De pagina zegt hoeveel consoles zijn weggelaten en waarom. De
  vergelijking met de periode ervoor gaat over dezelfde consoles, die beide
  helemaal dekken. De filters zijn die van de andere pagina's, en alleen
  consoles waarvoor ook met tonen is ingestemd, worden genoemd. *Consoles*
  heeft een kolom met de speeltijd over dezelfde weken. Meer wordt niet
  bewaard: wie stopt met delen, ziet het hier meteen verdwijnen.
- **Sinds een versie.** Op elke pagina van *Statistieken* kan een periode ook
  beginnen toen een versie op deze server kwam: kies uit de laatste 50 games,
  updates of homebrew. De datum is het moment waarop de bridge haar zag komen.
  Voor wat er al was, is het de datum van het bestand; voor een homebrew de dag
  van publicatie. De pagina zegt welke. De speeltijd begint dan met de eerste
  hele week daarna.
- **Downloads.** Een app kan om nog een toestemming vragen: dat wordt gelezen
  wat de console hier heeft gedownload. *Games en homebrew* heeft dan een kolom
  *Gedownload*, hoeveel consoles elke titel in de periode hebben gehaald, en een
  filter kiest de consoles die hem hebben gedownload, of niet, in de laatste
  dagen, sinds de nieuwste versie er is of tussen twee tijdstippen (UTC). Er
  wordt niets extra's voor bewaard: het is de lijst van de pagina *Activiteit*
  van de persoon. Een console zonder die toestemming wordt nooit gekozen, hoe u
  het ook vraagt. Van vóór de bridge die lijst bijhield, of nadat iemand haar
  wiste, weet hij het niet: de pagina zegt dat, nooit "geen". Met
  `activity_days` op 0 of gesloten accountpagina's wordt hier niets van gevraagd
  of gelezen.
- **Ranglijsten.** De apps kunnen elk account vier lijsten met games van deze
  server tonen: de meest gespeelde van de laatste 4 weken, de stijgende, de
  meest geïnstalleerde en de meest gedownloade van diezelfde 4 weken. Daarvoor
  is nog een toestemming nodig, die de app op de console vraagt: alleen wie die
  gaf, telt mee, elk één keer. Een lijst geeft een volgorde, nooit een naam, een
  aantal accounts of een tijd. Een game heeft 10 accounts nodig om erin te
  komen, en een lijst minstens 3 games. *Instellingen › Ranglijsten* neemt 1, 3,
  5, 10 of elk getal tot 1000. **Bij 1 of 2 kan iedereen raden wie wat speelt**:
  alleen voor mensen die elkaar kennen. De apps noemen iedereen het aantal vóór
  de toestemming. Verlaagt u het, dan wordt iedereen het opnieuw gevraagd en
  telt niemand mee tot het antwoord; verhoogt u het, dan wordt niets gevraagd en
  worden de lijsten meteen opnieuw geteld. Anders gebeurt dat één keer per week,
  zodat niemand een persoon van dag tot dag kan volgen; wie stopt, verdwijnt bij
  de volgende telling. *Statistieken › Ranglijsten* toont de lijsten zoals de
  apps ze krijgen, en een beheerder kan daar een game verwijderen. Het staat
  standaard aan, maar er wordt niets geteld voordat mensen instemmen. De meest
  gedownloade games worden gelezen uit de *Activiteit* van de accounts, alleen
  voor mensen die er ook mee hebben ingestemd dat hun downloads worden gelezen;
  de game, een update of een DLC telt mee. Deze lijst heeft 4 hele weken nodig:
  houd `activity_days` op 29 of meer (standaard 30). Ze wordt op een maandag
  geteld en kan dus na een nieuwe installatie of een wijziging later komen dan
  de andere; de pagina zegt wanneer. In `[telemetry]`: `rankings`,
  `rankings_accounts`, `rankings_kinds` (`most-played`, `rising`,
  `most-installed`, `most-downloaded`) en `rankings_without` (de verwijderde
  games).
- **Schrijven aan consoles die u kiest.** *Berichten › Schrijven aan consoles
  die u kiest* gaat uit van dezelfde filters en schrijft dan aan de accounts
  van de gevonden consoles: die met een oud systeem, die zonder een bepaald
  spel. Alleen consoles waarvoor ook met dit gebruik is ingestemd, worden
  bekeken, en de pagina zegt hoeveel ze er weglaat en waarom. Een console wordt
  alleen genoemd als de persoon er ook mee instemde dat die gezien wordt. Elk
  account ontvangt het bericht één keer; het zegt dat het gekozen is op basis
  van wat een console deelt, en leidt naar `/account/telemetry`, waar de
  persoon het stopt. *Verzonden berichten* toont het bij de aankondigingen.
  `messages = false` in `[telemetry]` zet het uit: de apps vragen er dan niet
  meer om.
- **Ook wie er later bij komt.** In plaats van één keer te worden verstuurd,
  kan zo'n bericht 7, 30, 60 of 90 dagen doorgaan: de bridge bekijkt de filters
  opnieuw telkens als een console iets laat horen, en schrijft aan de accounts
  die er dan aan voldoen. De pagina zegt vooraf hoeveel accounts het meteen
  ontvangen en hoeveel andere later zouden kunnen volgen. Een account ontvangt
  het hoogstens één keer, wat zijn consoles ook doen. *Verzonden berichten*
  toont wat nog doorgaat en hoeveel accounts zijn bereikt, en stopt het op elk
  moment; wat verzonden is, blijft. Er gaan er hoogstens 20 tegelijk door, en
  een filter over een bericht kiest maar één keer. De berichten of de
  telemetrie uitzetten stopt ze allemaal.
- **Wat er sindsdien is veranderd.** De filters worden bij het bericht bewaard,
  zonder naam, tot het wordt gewist (`sendings.sqlite3`, niet in de back-up).
  *Verzonden berichten* zegt dan hoeveel van deze consoles er niet meer aan
  voldoen, hoeveel nog wel, en hoeveel niet bekend zijn: stil sinds het
  bericht, of niet meer gedeeld. Dat is wat er na het bericht is veranderd,
  geen bewijs dat het bericht de oorzaak is. Het werkt of mensen nu delen wat
  ze zagen of niet.
- **Downloadsnelheid.** Een app kan ook delen hoe snel de console hiervandaan
  downloadt (`transfers`): over hoogstens vier weken hoeveel downloads van 200
  MB of meer, hun snelheid, wifi of kabel, de opslag en wat ze vertraagde.
  Nooit het spel of de dag. *Activiteit › Netwerk* zegt dan of de consoles, hun
  plek of deze server de meeste vertraagt, en wat helpt; bij minder dan drie
  antwoorden trekt de pagina geen conclusie. De persoon ziet hetzelfde op de
  eigen pagina. De pagina toont ook het verloop week na week: de bridge bewaart
  400 dagen het aantal consoles per oorzaak, zonder naam en pas vanaf drie
  consoles.
- **Instellingen.** `[telemetry]` bevat `enabled`, `sections` (`system`,
  `apps`, `homebrew`, `play`, `transfers`: de bridge vraagt niets anders, en
  een deel dat u weghaalt wordt voor alle consoles gewist) en `days` (standaard
  180, van 30 tot 366: wat een console verzond, wordt zo lang na de laatste
  verzending gewist).
- **De geschiedenis van een console.** Iemand kan er in de app ook voor kiezen
  de geschiedenis van de eigen console te laten bewaren: elke wijziging van
  systeem, spellen en homebrew, met de dag waarop deze server ervan hoorde, en
  de speeltijd per week voorbij de 12 weken die een app verzendt. U ziet haar
  op de pagina van de console, de gebruiker op `/account/telemetry`. `history
  = false` biedt haar niet meer aan en wist elke geschiedenis. `history_days`
  is de bewaartermijn: standaard 365, van 90 tot 730, of `0` zonder einde; dan
  wordt ook een console die zwijgt niet na `days` gewist. Een kortere termijn
  wist meteen; een langere wacht tot ieder ermee instemt. Telemetrie uitzetten
  wist ook de geschiedenissen.
- **Uitzetten.** Met `enabled = false` krijgt geen console de vraag en wordt
  er niets nieuws aangenomen. Wat bewaard was, ziet u niet meer; de eigenaars
  kunnen het nog wissen, en een beheerder kan alles wissen vanuit
  *Instellingen › Telemetrie*.
- **Wissen en back-up.** Een apparaat intrekken of afmelden wist wat het
  verzond, en een account verwijderen wist alles van dat account. Het staat in
  `telemetry.sqlite3`, en de back-up van de bridge bevat dat bestand niet.
- **Als uw server openstaat voor mensen die u niet kent,** bent u
  verantwoordelijk voor wat hij over hen bewaart, en de wet kan hun rechten
  geven (in Europa de AVG). Vertel hun wie de server beheert, waarom u dit
  leest en hoelang u het bewaart, en vraag alleen de delen die u gebruikt.

## 7. In de gaten houden

- `/healthz` geeft het slechtste resultaat van de gezondheidscontroles terug,
  voor een load balancer of een containercontrole.
- `/metrics` (Prometheus-tekst) antwoordt alleen als `metrics = true`, en alleen
  aan adressen van het lokale netwerk, wat `admin_lan_only` ook zegt.
- *Activiteit › Netwerk* zegt wat de downloads tegenhoudt: een shop, de schijf,
  de bridge, je verbinding of de consoles ([meer](network.md), in het Engels).
  De metingen staan in `network.sqlite3`: 48 uur per console, daarna alleen
  sommen, nooit een game of een volledig adres. De back-up bevat ze niet.
  Namen voor je netwerken, zoals *Club* voor `192.168.20.0/24`, staan in
  *Instellingen › Netwerken*.
- De consoles die downloaden, delen de snelheid eerlijk, zonder enige
  instelling, hoeveel verbindingen elk ook opent. *Instellingen › Limieten*
  begrenst die voor allemaal, op bepaalde uren, voor een plaats, een account of
  een console, en voor wat bij de shops wordt gelezen
  ([meer](network.md#sharing-the-speed), in het Engels).
- Als veel consoles de lijn vullen, gaan die waarvan de app kan wachten om de
  beurt in plaats van allemaal traag: enkele downloaden goed, de andere kennen
  hun plaats ([meer](queue.md), in het Engels). *Activiteit › Wachtrij* toont
  wie downloadt en wie wacht; je kunt er de volgorde wijzigen of een fastpass
  geven.
- `lantern-bridge status` toont vanuit de container de voortgang van het hashen
  en de toestand van de bronnen: `docker exec bridge lantern-bridge status`.
- *Diagnose* (beheerder) maakt een tekst om in een supportverzoek te plakken,
  zonder wachtwoord, token of pad, tenzij je het vakje aanvinkt. Lees hem
  voordat je hem deelt.

### Als consoles wachten

De [wachtrij](queue.md) (in het Engels) vraagt geen instelling, en er is er geen
zolang de bridge ruimte heeft. Als iemand zegt lang te wachten:

- Kijk eerst bij *Activiteit › Netwerk*. Remt een winkel of de schijf de
  downloads, dan hoef je niet aan de wachtrij te draaien.
- Vul bij *Instellingen › Snelheid en schijf* in wat je verbinding kan versturen
  (`line_mbps`): de bridge weet dan beter wanneer consoles moeten wachten.
- *Instellingen › Wachtrij* zegt hoeveel consoles hij tegelijk bedient. Een
  lagere minimumsnelheid laat er meer binnen, elk trager; een kortere beurt laat
  de rij sneller opschuiven als sommige downloads heel groot zijn.
- Wie niet kan wachten, geef je een fastpass bij *Activiteit › Wachtrij*.
- Een [onderhoudsbeurt](administration.md) bevriest de rij: niemand verliest
  zijn plaats.
- In Home Assistant telt de volgende versie van de Boréale-integratie de
  wachtende consoles, zodra je het adres van de bridge en een token opgeeft. Ze
  noemt er geen.

### Meldingen op een telefoon of computer

- **Waar.** *Mijn meldingen*, onder je naam in het beheer, en het tabblad
  *Meldingen* van `/account` voor de mensen die je host. Iedereen kiest zelf wat
  er gemeld wordt, en of het naar de eigen apparaten gaat of op die pagina
  blijft. Niets staat aan totdat iemand het aanzet.
- **Wat er gemeld kan worden.** Mensen: een bericht, het antwoord op een
  verzoek, nieuwe spellen, een nieuw apparaat of een nieuwe browser op hun
  account. Beheerders, naargelang hun rol: een bron die uitvalt of terug is, een
  schijf die volloopt, een mislukte back-up, een beschadigde index, geblokkeerde
  aanmeldingen, een nieuwe aanmelding, een te koppelen apparaat, berichten,
  verzoeken, conversies, een nieuwere bridge. De tekst op het scherm noemt
  niemand en geen spel; de namen staan 30 dagen op de pagina. Het antwoord op
  een verzoek kan ook op hun consoles verschijnen, als een stil bericht in de
  Lantern-app.
- **HTTPS is nodig.** Browsers aanvaarden meldingen alleen van een
  `https://`-adres met een certificaat dat ze vertrouwen. Op `http://` of een
  IP-adres zegt de pagina dat, in plaats van een knop te tonen die mislukt.
- **iPhone en iPad.** iOS 16.4 of nieuwer, en alleen vanaf het beginscherm: in
  Safari *Deel*, dan *Zet op beginscherm*, open daarna de bridge via het
  pictogram en zet de meldingen daar aan. De pagina toont deze stappen.
- **Stille uren.** Wat dan gebeurt, wacht en komt als één melding; wat dringend is,
  kan worden doorgelaten.
- **Per e-mail.** Als e-mail is ingesteld en hun adres is bevestigd, kunnen de
  mensen die je host berichten, antwoorden en nieuwe games ook per e-mail
  krijgen, meteen of in een dagelijks of wekelijks overzicht. Elke e-mail heeft
  een link die ze stopt. De e-mailinstellingen beperken hoeveel er per dag
  vertrekken. Een adres dat een bericht weigert, of waarvan de ontvanger er een
  als spam meldt, krijgt er geen meer tot de persoon het opnieuw bevestigt of
  jij het weer toestaat op de toegangspagina van het account.
  Als je aan iedereen of aan gekozen consoles schrijft, vink dan *Ook per
  e-mail* aan: wie berichten meteen koos, krijgt dan de tekst zelf. De pagina
  zegt vooraf hoeveel mensen dat zijn en hoeveel dagen het duurt; *Verzonden
  berichten* zegt hoe ver het is en stopt het.
- **Als er iets mis is.** Een beheerder krijgt één melding als een probleem
  begint en één als het voorbij is: meteen bij een bijna volle schijf, een
  mislukte back-up of een beschadigde index, na tien minuten bij een bron die
  niet antwoordt. Een korte onderbreking meldt niets. Voor e-mail geeft elke
  beheerder een adres op onder *Mijn account › Meldingen per e-mail en RSS* en
  typt de ontvangen code: wat dringend is, komt dan meteen, de rest in een
  dagelijks overzicht, en *Bridge-meldingen* wijzigt beide. Als juist de e-mail
  niet werkt, gaat de melding naar hun apparaten.
- **Wat de bridge verlaat.** De melding gaat versleuteld via de pushdienst van de
  browser (Google, Mozilla, Apple of Microsoft): de bridge moet die via internet
  kunnen bereiken. De apparaten staan in `push.sqlite3`, de keuzes in
  `notices.sqlite3`, de sleutel die de apparaten verzegelt in `seal.key`. Niets
  daarvan zit in de back-up: na een herstel op een andere machine zet iedereen de
  meldingen opnieuw aan.

## 8. Als er iets mis is

| Wat je ziet | Eerst controleren |
|---|---|
| De pagina's openen niet | `/healthz`, daarna het containerlog; de poort in `ports:` en het doel van de proxy |
| Clients vinden de bridge niet | De sectie over de aankondiging hierboven: typ eerst het adres |
| Een apparaat kan niet koppelen | De uitnodiging is verlopen of opgebruikt; maak een nieuwe met `invite` |
| Een titel ontbreekt | De bron ervan onder *Bronnen*, daarna `rehash --title <id>` |
| Een bron is rood | Sectie 4: de bron zelf, daarna de aanmelding of koppeling ervan |
| De index is beschadigd | Sectie 3: bewaar het `.corrupt-*`-bestand, herstart |
| Pagina's melden van buitenaf ‘verboden’ | `admin_lan_only`, `admin_allow` en `trusted_proxies` |
| Waarschuwing voor weinig schijfruimte | Maak ruimte op het statusvolume, of verhoog `low_disk_mb` alleen bewust |

Als je een probleem meldt, gebruik dan *Diagnose* en laat weg wat je niet wilt
delen. Beveiligingsproblemen gaan via de privémelding in
[SECURITY.md](../SECURITY.md), niet via een openbaar ticket.
