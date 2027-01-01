# Die Bridge betreiben

Diese Seite richtet sich an alle, die eine Bridge am Laufen halten: gehärtete
Installation, Container, Sicherung und Wiederherstellung, Index, Quellen, die
nicht mehr antworten, Updates, Zugriff auf die Verwaltungsseiten und die ersten
Prüfungen, wenn etwas nicht stimmt. Das README beschreibt, was jede Seite tut;
diese Seite beschreibt, wie man die Bridge ohne Überraschungen betreibt. Die
Einstellungen stehen in `config.toml` im Konfigurationsordner (`/config` im
Container). Jedes Beispiel unten ist eine gehärtete Voreinstellung: Lockern Sie
sie nur bewusst.

Noch ist nichts veröffentlicht. Die Bridge läuft aus dem Entwicklungs-Image
`ghcr.io/boreale-labs/lantern-bridge:dev`, das jeder Änderung folgt und
fehlerhaft sein kann, oder aus einem Checkout (siehe README).

*Maßgeblich ist die englische Fassung: [operations.md](operations.md).*

## 1. Gehärtete Installation

- **Als unprivilegierter Benutzer ausführen.** Das Image läuft mit uid und gid
  `10001`. Der Konfigurationsordner muss für diesen Benutzer beschreibbar sein,
  sonst nichts:
  ```sh
  mkdir -p config && sudo chown 10001:10001 config && chmod 0700 config
  ```
- **Die Bibliotheken schreibgeschützt einbinden.** Ein Ordner, den Sie nur
  lesen, bleibt `:ro`; die Hashes werden an Ort und Stelle berechnet. Geben Sie
  einen Ordner nur dann für Änderungen frei (`writable = true`), wenn die Seiten
  Dateien löschen oder konvertieren sollen.
- **Den Container abriegeln.** Die Bridge schreibt ausschließlich nach `/config`:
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
- **Standardmäßig privat halten.** Belassen Sie `public = false` (die
  Voreinstellung): Jede Bibliotheksroute verlangt dann ein gekoppeltes Gerät.
  Koppeln Sie Geräte mit `docker exec <container> lantern-bridge invite` und
  bestätigen Sie sie auf den Seiten. `public = true` ist nur für ein
  vertrauenswürdiges Netzwerk gedacht.
- **HTTPS davorschalten.** Stellen Sie die Seiten und die Bibliothek über einen
  Reverse-Proxy bereit, der TLS terminiert. Dann in `config.toml`:
  ```toml
  trusted_proxies = ["172.17.0.0/16"]   # the addresses the proxy connects from
  admin_hosts = ["bridge.example.org"]  # the name the proxy forwards
  announce_port = 443                   # the port clients use (the proxy's)
  ```
  Ermitteln Sie im Log der Bridge die tatsächliche Adresse des Proxys, bevor Sie
  ihr vertrauen. Nur Adressen in `trusted_proxies` dürfen `X-Forwarded-For` oder
  `X-Forwarded-Proto` setzen; sorgen Sie dafür, dass die Bridge nur über den
  Proxy erreichbar ist und der Proxy diese Header aus Client-Anfragen entfernt.
- **Ohne Zertifikat, nur in deinem Netzwerk.** *Einstellungen › Zugriff › Konsolen
  ohne HTTPS im lokalen Netzwerk zulassen* (`plain_http = true` in
  `config.toml`, standardmäßig aus) erlaubt einer App, die das anbietet, die
  Bridge über `http://` zu erreichen, nachdem sie gewarnt hat. Wer in diesem
  Netzwerk ist, kann mitlesen und ändern, was eine Konsole herunterlädt und
  installiert. Eine Anfrage aus dem Internet wird abgelehnt (403
  `https_required`), ebenso eine, die ein nicht in `trusted_proxies`
  genannter Proxy weiterleitet: Ein Proxy muss dort stehen und
  `X-Forwarded-For` und `X-Forwarded-Proto` senden. Start- und Zustandsseite
  sagen, welche Zeile fehlt, wenn eine Anfrage abgelehnt wird. Eine Bridge ohne
  `https://`-Adresse kündigt sich im Netzwerk nicht an.
- **Die Verwaltungsseiten eingrenzen.** `admin_lan_only = true` (die
  Voreinstellung) beschränkt sie auf private Adressen. Fügen Sie
  `admin_allow = ["192.168.1.0/24"]` hinzu, um die von Ihnen genutzten Netzwerke
  zu benennen. Der Userland-Proxy von Docker kann jede Anfrage so erscheinen
  lassen, als käme sie vom Gateway, wodurch `admin_allow` nichts mehr schützt;
  dann ist das Passwort die Verteidigung, verwenden Sie also ein starkes.
- **Geheimnisse in der Umgebung halten.** Ein Passwort, ein Token oder ein
  Client-Secret wird aus einer Variablen gelesen, die in den Einstellungen
  benannt ist (`password_env`, `secret_env`), und nie in `config.toml`
  geschrieben. Übergeben Sie die Variablen mit `docker run --env-file` oder dem
  Secret-Speicher Ihres Orchestrators und halten Sie die Datei aus der Sicherung
  und aus Git heraus.
- **Ungenutztes ausgeschaltet lassen.** Metriken (`metrics = false`), die
  Ankündigung (`announce`), die Update-Prüfung (`update_check`) und Atlas
  (`atlas`) sind konfigurierbar. Atlas ist standardmäßig aktiv und führt einmal
  täglich ein `GET` an `raw.githubusercontent.com` aus; setzen Sie
  `atlas = false`, wenn die Bridge außerhalb Ihrer Quellen nichts kontaktieren
  darf. Unter *Einstellungen › Spiele › Angaben zu den Spielen* lässt sie sich sofort neu lesen.
  Die Bridge liest außerdem einmal täglich die Homebrew-Liste von Bivouac:
  *Ausschalten* unter *Homebrew* beendet das.
  Die Screenshots und die Beschreibung aus dem eShop (`nlib`) sind standardmäßig aus:
  eingeschaltet fragt die Bridge `api.nlib.cc` nach jedem Switch-Spiel, das keine Quelle
  beschreibt, eines nach dem anderen.

### Ankündigung hinter Docker

Die Bridge kündigt sich per Multicast-DNS an (`_lantern._tcp`) und beantwortet
ein UDP-Datagramm auf Port 47115. Das Standard-Bridge-Netzwerk von Docker hält
beides innerhalb des Containers, sodass Clients im LAN sie nicht finden. Zwei
Auswege:

1. **Die Adresse eintippen.** Lassen Sie die Ankündigung nach Belieben ein- oder
   ausgeschaltet und geben Sie den Clients `https://bridge.example.org`. Das ist
   die gehärtete Wahl: Im LAN muss nichts veröffentlicht werden.
2. **Über das Avahi des Hosts veröffentlichen.** Belassen Sie die Bridge im
   Standardnetzwerk und lassen Sie den Host den Dienst bekannt geben. Legen Sie
   `/etc/avahi/services/lantern.service` an:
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
   Füllen Sie die drei TXT-Werte mit denen, die die Bridge ankündigt (führen Sie
   nach einem ersten Start mit `network_mode: host` auf einem anderen Rechner im
   LAN `avahi-browse -rt _lantern._tcp` aus und übernehmen Sie sie), danach
   `systemctl restart avahi-daemon`. Die Datei ist statisch: Ändert sich die uid
   der Bridge, aktualisieren Sie sie. Prüfen Sie das Ergebnis mit
   `avahi-browse`, bevor Sie sich darauf verlassen.

Verwenden Sie `network_mode: host` nicht für die Bridge selbst, nur um die
Ankündigung zu bekommen: Damit entfällt die Netzwerkisolation, auf der die
obige Abriegelung beruht.

### Der Eingangsordner

Optional, standardmäßig aus. Legen Sie die Kopien Ihrer eigenen Spielkarten und Spiele in einen Ordner: Die Brücke prüft sie, benennt sie und sortiert sie in einen Ordner der Bibliothek ein. Was sie nicht einsortieren kann, legt sie beiseite. Nichts wird gelöscht oder überschrieben.

- Binden Sie den Eingangsordner und den Ordner der Bibliothek unter **einem** gemeinsamen Verzeichnis ein, beide beschreibbar für den Benutzer der Brücke (uid `10001` im Image). Bei zwei Einbindungen wird jede Datei kopiert statt umbenannt:

  ```yaml
  volumes:
    - ./config:/config
    - /srv/lantern:/data   # /data/arrival, /data/games
  ```
- Erlauben Sie in dieser Quelle die Änderung von Dateien (*Quellen*) und schalten Sie den Ordner dann unter *Einstellungen › Spiele › Eingangsordner* ein. *Bibliothek › Neuzugänge* zeigt, was wartet, was einsortiert und was beiseitegelegt wurde.

[Alles zum Eingangsordner](sources.md#the-arrival-folder) (auf Englisch).

## 2. Sicherung und Wiederherstellung

Sichern Sie die Einstellungen, den Index (mit den bereits berechneten Hashes) und
den Aktivitätsverlauf. Kopplungen sind nicht in der Sicherung enthalten, Geräte
werden nach einer Wiederherstellung also neu gekoppelt.
Das Logo, das über die Seiten gewählt wurde, wird mit den Einstellungen gesichert.

- **Über die Seiten:** *Einstellungen › Backup* lädt ein Zip herunter (Rolle
  Eigentümer).
- **Über die Kommandozeile, während die Bridge läuft.** Das Archiv landet im
  Konfigurationsordner (`./config` auf dem Host), verschieben Sie es also sofort
  an einen anderen Ort. Es enthält kein Geheimnis: Passwörter bleiben in der
  Umgebung.
  ```sh
  docker exec bridge lantern-bridge backup -o /config/backup-$(date +%F).zip
  mv config/backup-*.zip /srv/backups/
  ```
- **Zeitgesteuert einrichten** in `config.toml` oder unter *Einstellungen ›
  Geplante Sicherung*. Standardmäßig deaktiviert, weil dabei auf die Festplatte
  geschrieben wird:
  ```toml
  [backup]
  enabled = true
  every = "daily"       # or "weekly" (Mondays)
  hour = 3              # local time of the machine, 0 to 23
  keep = 7              # archives kept, 1 to 365
  directory = "backups" # optional; relative to the settings' folder (/config in the container)
  ```
  Zur festgelegten Stunde schreibt die Bridge
  `lantern-bridge-backup-YYYYMMDD-HHMMSS.zip` (zunächst als versteckte
  `.partial`-Datei) und liest es wieder ein, wie es eine Wiederherstellung täte:
  Manifest und `schema`, Einstellungen, Integrität des Zips und
  `PRAGMA integrity_check` auf jeder Datenbank. Nur ein einwandfreies Archiv wird
  behalten, und erst dann werden die ältesten über `keep` hinaus gelöscht; nichts
  anderes im Ordner wird angerührt. War die Bridge zur festgelegten Stunde
  ausgeschaltet, holt sie die verpasste Sicherung beim Start nach. Ein
  Fehlschlag wird eine Stunde später wiederholt und erscheint als Journalzeile
  `backup_failed`, als Warnung `backup` in `/healthz` und als Eintrag auf
 *Start*. Bei einem Container liegen die Archive auf dem Host in
  `./config/backups`: Kopieren Sie sie von der Maschine weg (zum Beispiel mit
  einem Cronjob, der sie nach `/srv/backups` verschiebt).
- **Wiederherstellen:** Stoppen Sie die Bridge und spielen Sie dann das Archiv in
  das Konfigurations-Volume ein:
  ```sh
  docker stop bridge
  docker run --rm -v ./config:/config lantern-bridge restore /config/backup-2026-12-20.zip
  docker start bridge
  ```
  Die Wiederherstellung lehnt ein Archiv mit neuerem Schema ab. Was sie ersetzt,
  bewahrt sie neben jeder Datei als `<name>.before-restore` auf: Sobald die
  Bridge korrekt läuft, entfernen Sie diese Dateien aus `/config`.
- **Eine Wiederherstellung testen**, mindestens einmal im Quartal und in einem
  anderen Ordner: Stellen Sie in einen leeren Ordner `config` wieder her, starten
  Sie die Bridge dort und prüfen Sie Bibliothek und Einstellungen. Eine
  Sicherung, die Sie nie wiederhergestellt haben, ist eine Vermutung.

### Vollständige Kopie, mit Konten und Kopplungen

Das Zip oben enthält weder die Konten noch die Kopplungen. Eine vollständige
Kopie enthält alles, was sonst nichts zurückbringt, und alles, was laut diesem
Leitfaden „nicht in der Sicherung“ ist: Konten, Kopplungen, Tokens, Nachrichten,
Anfragen, Spielstände, Telemetrie, die versiegelten Geheimnisse mit ihrem
Schlüssel. Nach einem Festplattenausfall kommt die Bridge auf einem anderen
Rechner zurück, und keine Konsole wird neu gekoppelt.

- **Erstellen Sie Ihren Wiederherstellungsschlüssel** unter *Einstellungen ›
  Backup* oder mit `docker exec bridge lantern-bridge recovery-key`. Er wird nur
  einmal angezeigt, und die Bridge behält nur seine öffentliche Hälfte. **Ohne
  diesen Schlüssel kann niemand die Kopien lesen, auch Sie nicht:** Bewahren Sie
  ihn in einem Passwortmanager oder auf Papier auf, nicht auf dem Rechner.
- **Von da an schreibt der Zeitplan oben vollständige Kopien** mit dem Namen
  `lantern-bridge-backup-YYYYMMDD-HHMMSS.age` (Format
  [age](https://age-encryption.org/v1)). Jede wird in einem Arbeitsordner
  wiederhergestellt, bevor sie behalten wird. Im Ordner liegt außerdem
  `lantern-bridge-access.age`, das binnen einer Minute nach einer Änderung der
  Zugänge neu geschrieben wird: Nehmen Sie es mit den Kopien mit.
- **Proben Sie es ab und zu mit Ihrem Schlüssel:** *Wiederherstellung mit meinem
  Schlüssel proben* auf derselben Seite oder
  `lantern-bridge restore --check DATEI`. Dabei wird nichts geändert.
- **Auf einem anderen Rechner:** Stoppen Sie zuerst die alte Bridge, legen Sie die
  Kopie und `lantern-bridge-access.age` in den neuen Ordner `config`, dann:
  ```sh
  docker run --rm -it -v ./config:/config lantern-bridge restore /config/DATEI.age
  ```
  Es wird nach dem Schlüssel gefragt (`--key-file` liest ihn aus einer Datei). Die
  Wiederherstellung weigert sich, solange die alte Bridge noch antwortet, und eine
  Bridge, die später ihrem Zwilling begegnet, meldet es auf *Start* und in
  `/healthz`.
- **Danach:** Nichts, was noch hinausgehen sollte (E-Mails, Webhooks, geplante
  Nachrichten), geht ein zweites Mal hinaus. Mit `lantern-bridge-access.age`
  bleibt widerrufen, was seit der Kopie widerrufen wurde. Ohne diese Datei kann
  die Bridge das nicht wissen: Sie schließt die alten Einladungen, und *Start*
  bittet Sie, Konten, Konsolen und Tokens durchzusehen.
- **Nicht enthalten:** die Spiele, `prod.keys`, das Zertifikat Ihres
  Reverse-Proxys, die Umgebungsvariablen und was die Bridge wieder herunterlädt
  oder neu misst.

**Außerhalb des Rechners.** *Einstellungen › Sicherung › Eine Kopie außerhalb dieses Rechners* sendet jede vollständige Kopie auch versiegelt an S3, WebDAV (Nextcloud) oder SFTP und liest sie zurück. Auf einem neuen Rechner holt `lantern-bridge restore --from <Adresse>` sie ab: siehe [die Dokumentation](administration.md#a-copy-off-this-machine) (Englisch).

## 3. Integrität des Index

Der Index (`index.sqlite3`) enthält die Hashes; eine große Bibliothek neu zu
hashen dauert Stunden. Die Bridge prüft ihn beim Start und dann einmal täglich
mit dem `quick_check` von SQLite und den Regeln, die seine Zeilen erfüllen
müssen.

- Eine **beim Start beschädigte Datei** wird als `index.sqlite3.corrupt-<date>`
  beiseitegelegt und aus den Quellen neu aufgebaut. Nichts geht verloren, aber
  der nächste Scan hasht erneut. Bewahren Sie die Datei `.corrupt-*` für alle
  Fälle einige Tage auf und löschen Sie sie dann.
- **Im laufenden Betrieb festgestellte Schäden** lassen die Zustandsprüfung
  fehlschlagen (`/healthz` und *Start* melden das). Stoppen Sie die Bridge,
  sichern Sie den Konfigurationsordner und starten Sie sie neu: Die Prüfung beim
  Start legt die beschädigte Datei beiseite.
- Nach jeder Wiederherstellung oder jedem Neuaufbau zeigt `lantern-bridge status`
  den Fortschritt des Hashens, und `lantern-bridge rehash` berechnet die Hashes
  neu, für alle Titel oder für einen (`rehash --title <id>`).
- **Dateien, die noch einmal gelesen werden.** Mit dem Hash jeder neuen Datei
  berechnet die Bridge auch die Hashes ihrer 4-MiB-Teile, damit eine App einen
  Download schon während der Übertragung prüfen kann. Dateien, deren Hash älter
  ist, liest sie von selbst einmal neu: langsam, während eines Downloads noch
  langsamer, und nie aus einem Shop oder einem langsamen Ordner. Nach einem
  Neustart geht es mit der nächsten Datei weiter. *Diagnose* zeigt, wie viel
  noch fehlt.

## 4. Quellen, die nicht mehr antworten

Eine Quelle wird bei jedem Scan geprüft: Ein Ordner muss vorhanden sein, ein
Shop muss seine Liste ausliefern (etwa alle fünf Minuten gelesen), und ein
AeroFoil muss die Anmeldung annehmen. Eine verstummte Quelle zeigt sich an vier
Stellen, Sie müssen also die Seiten nicht beobachten:

- *Start* und die Punkte im Menü (rot bei einem Defekt, gelb, wenn sich
  ein Blick lohnt);
- die Zustandsprüfung (`/healthz` und `lantern-bridge status`);
- die Benachrichtigungen, wenn Sie in den *Einstellungen* eine Adresse festgelegt
  haben (`notify`): eine kurze Nachricht, wenn eine Quelle nicht mehr antwortet,
  und eine weitere, wenn sie wieder da ist;
- MQTT, falls konfiguriert: Das Topic `problems` zählt die Prüfungen, die nicht
  in Ordnung sind, und `state` führt jede Quelle als erreichbar oder nicht
  erreichbar auf.

Was zu tun ist: Prüfen Sie zuerst die Quelle selbst (der Datenträger ist
eingebunden, der Shop antwortet vom Host der Bridge aus, die AeroFoil-Anmeldung
funktioniert noch) und sehen Sie dann beim Eintrag der Quelle unter *Quellen*
nach ihrem letzten Fehler. Eine Quelle, die Sie nicht mehr nutzen, können Sie
dort entfernen.

Auch der freie Speicher auf dem Zustands-Volume wird geprüft: Die
Zustandsprüfung warnt unterhalb von `low_disk_mb` (standardmäßig 500 MiB) und
schlägt unterhalb von 20 MiB fehl. Ein Ordner voller Spiele ist kein Fehler; sein
Platz wird angezeigt, nicht bewertet.

### Ein Shop mit selbstsigniertem Zertifikat

Wenn keine der Bridge bekannte Stelle für das Zertifikat eines `https://`-Shops
bürgt (bei einem Ownfoil zu Hause häufig), liest die Bridge den Shop nicht und
sendet ihm nichts, nicht einmal die Anmeldedaten. *Quellen* zeigt dann den
Fingerabdruck des Shop-Schlüssels und drei Möglichkeiten:

- **Dieses Mal vertrauen**: Die Bridge akzeptiert diesen Schlüssel bis zu ihrem
  Neustart.
- **Diesen Schlüssel anheften**: Die Bridge akzeptiert ihn immer (`pin_spki` in
  der Konfiguration).
- **Ablehnen**: Die Bridge sendet diesem Shop nichts und fragt nicht mehr
  (`refuse_spki`). Solange Sie nichts wählen, wird ebenfalls nichts gesendet.

Jemand zwischen der Bridge und dem Shop sähe genauso aus: Vergleichen Sie den
Fingerabdruck, bevor Sie ihn akzeptieren. Auf dem Rechner des Shops gibt ihn
dieser Befehl aus:

```sh
openssl x509 -in cert.pem -noout -pubkey | openssl pkey -pubin -outform der | openssl sha256
```

Sobald ein Schlüssel akzeptiert ist, akzeptiert die Bridge nur noch diesen.
Zeigt der Shop einen anderen, liest die Bridge ihn nicht mehr und fragt Sie
erneut; ein mit demselben Schlüssel erneuertes Zertifikat bleibt akzeptiert.
Jede Entscheidung lässt sich auf derselben Seite ändern. Ein Shop mit
anerkanntem Zertifikat funktioniert wie bisher, ohne dass Sie etwas entscheiden
müssen. Diese Regeln gehören zur Bridge; die Lantern-Spezifikation behandelt sie
nicht.

### Die Spiele der Shops, auf der Bridge behalten

Ein Spiel, das eine Konsole aus einem Shop holt, wird dort nur einmal gelesen.
Jeder ankommende Teil wird geprüft, auf dem Datenträger der Bridge behalten und
von dort an alle Konsolen gesendet, die ihn anfordern, auch während der Rest
noch ankommt. Ein behaltenes Spiel wird weiter angeboten, wenn sein Shop aus
ist. Die Dateien Ihrer Ordner werden nie kopiert.

- **Platz.** Ein Fünftel des freien Platzes, sofern Sie unter *Einstellungen ›
  Behaltene Spiele* keine Größe angeben. Ein Zehntel des Datenträgers bleibt
  immer frei, egal welche Größe Sie angeben.
- **Wenn kein Platz mehr da ist.** Zuerst gehen die Spiele, die in letzter Zeit
  die wenigsten Konsolen angefordert haben, nie eines, das gerade
  heruntergeladen wird. Ein Spiel, das weniger gefragt ist als alle behaltenen,
  wird weitergereicht, ohne behalten zu werden.
- **Immer hier.** Heften Sie ein Spiel auf seiner Seite in *Bibliothek* an: Das
  Spiel, sein neuestes Update und seine DLC werden gelesen, bevor jemand sie
  anfragt, und machen nie Platz für andere. *Bibliothek › Behaltene Spiele*
  zeigt, was hier ist und warum.
- **Neue Updates.** Ein Update für ein Spiel, das drei oder mehr Konsolen haben,
  wird nachts zwischen 1 und 7 Uhr hier eingelesen, damit niemand auf den Shop
  wartet. Andere Stunden geben Sie mit `ahead_from` und `ahead_to` an (zweimal
  dieselbe: jederzeit), oder `ahead = false`.
- **Ein langsamer Ordner.** Ein Ordner auf einem NAS in einem langsamen Netzwerk
  kann wie ein Shop behandelt werden: *Dieser Ordner ist langsam* unter
  *Quellen*, oder `slow = true` in seinem `[[sources]]`.
- **Wo.** In `cache/` im Zustandsordner. Wenn viele Konsolen bei Ihnen
  herunterladen, geben Sie einen Ordner auf einem schnellen Datenträger an (im
  Container zuerst einhängen), keine Netzwerkfreigabe.
- **Backups.** Die behaltenen Spiele sind nicht darin: Die Shops haben sie noch.
  Lassen Sie `cache/` aus, wenn Sie den Zustandsordner selbst kopieren.

```toml
[cache]
enabled = true
gib = 0                      # 0: ein Fünftel des freien Platzes
ahead = true                 # die neuen Updates, bevor jemand sie anfragt
ahead_from = 1               # zwischen diesen Stunden
ahead_to = 7
directory = "/data/games"    # optional
```

Wer dies ausschaltet oder einen anderen Ordner wählt, löscht das Behaltene.

### Ein RomM-Server

Wenn die Bridge die Bibliothek von RomM schreibgeschützt einbinden kann, fügen
Sie ihr `roms/switch` als Ordner hinzu: Das ist am schnellsten und funktioniert
auch bei ausgeschaltetem RomM. Andernfalls fügen Sie RomM selbst hinzu (ab
5.3):

1. Legen Sie in RomM einen Benutzer für die Bridge an, ohne Administratorrolle,
   und erstellen Sie für ihn ein API-Token mit genau zwei Rechten: `roms.read`
   und `platforms.read`.
2. Legen Sie das Token in einer Umgebungsvariablen der Bridge ab und geben Sie
   den Namen dieser Variablen unter *Quellen* an (`token_env`). Das Token
   selbst steht weder in der Konfiguration noch in einem Protokoll.

Beim ersten Lesen läuft die gesamte Switch-Bibliothek einmal durch die Bridge,
mit `remote_rate`, um die Prüfsummen zu berechnen, und RomM vermerkt jede Datei
in seinem eigenen Protokoll als Download. Ist RomM ausgeschaltet, arbeiten die
anderen Quellen normal weiter, und seine Spiele lassen sich wieder laden,
sobald es zurück ist. In Teile zerlegte Pakete, Archive und Homebrew werden
ausgelassen: *Ignorierte Dateien* nennt jeweils den Grund. Eine `.nup`-Datei
wird wie aus einem Ordner ausgeliefert, sobald die Bridge ihren Kopf gelesen
hat.

Ein Spiel ohne Titel-ID im Namen wird am Kopf seines Pakets erkannt, den die
Bridge mit wenigen kleinen Anfragen liest (RomM vermerkt jede als Download).
Das gilt für jeden Shop und braucht keinen Schlüssel. Ein Modul-Abbild (XCI)
und ein Paket ohne Ticket sagen meist nicht, welches Spiel sie sind: Ergänzen
Sie `[Titel-ID]` im Namen. Oder wählen Sie als Administrator unter *Bibliothek
› Ignorierte Dateien* die Schaltfläche *Spiel wählen*: Suchen Sie das Spiel
nach seinem Namen oder geben Sie seine ID ein, und geben Sie an, ob die Datei
das Spiel, ein Update oder ein DLC ist. Die Datei wird nicht geändert. Die Wahl
gilt, bis Sie sie entfernen oder die Datei ersetzt wird, wird nicht verwendet,
wenn die Datei selbst ein anderes Spiel nennt, und ist in der Sicherung
enthalten.

Die Bridge übernimmt auch, was Sie in RomM für jedes Spiel gewählt haben: Name,
Text, Genres, Publisher, Datum, Cover, Screenshots und Altersfreigaben. Diese
Angaben gehen denen von Atlas vor; beschreiben mehrere Quellen ein Spiel, kommt
jedes Feld aus der ersten, die es hat, in der Reihenfolge unter *Quellen*. Ein
Name, den RomM nur aus der Datei gelesen hat, wird nicht übernommen, und eine
Altersfreigabe zählt nur, wenn RomM die Stelle nennt, die sie vergeben hat. Die
Bilder laufen über die Bridge, und das Token gelangt nie auf eine Konsole oder
ein Telefon.

Ist der Ordner von RomM bereits eine Quelle, fügen Sie zusätzlich RomM hinzu
und wählen Sie *Nur die Datenblätter und die Cover übernehmen* (`files =
false`): Die Dateien werden dann von der Festplatte gelesen, und RomM wird nur
nach den Datenblättern gefragt. Eine Schaltfläche unter *Quellen* wechselt
später zwischen beidem.

### Eine andere Bridge oder ein Lantern-Server

Ihre Bridge kann die Spiele einer anderen zeigen: die eines Angehörigen oder
Ihre eigene an einem anderen Ort. Wählen Sie unter *Quellen* *Eine andere
Bridge oder ein Lantern-Server*, geben Sie die `https://`-Adresse an und
drücken Sie *Hinzufügen*. Die Seite zeigt einen Code: Wer den anderen Server
betreibt, genehmigt ihn dort unter *Kopplungen* für ein Konto seiner Wahl. Mit
einer Einladung fügen Sie stattdessen deren Link ein: Dann gibt es nichts zu
genehmigen.

Ihre Bridge hat dann die Rechte dieses Kontos und nicht mehr: Eine
Altersgrenze, eine Sperre oder ein verstecktes Spiel dort gilt auch hier, und
wird der Zugang entzogen, verlassen seine Spiele sofort Ihre Bibliothek. Ist
der andere Server nur ausgeschaltet, bleiben seine Spiele aufgeführt, und die
hier aufbewahrten werden weiter gesendet.

Ein Spiel geht nur über eine einzige Bridge: Was die andere von einem weiteren
Server bezieht, wird ausgelassen, daher können zwei Bridges einander lesen.
Eine für alle offene Bridge (`public`) liest keine andere. Der Zugang liegt
versiegelt in `links.json`, neben den Einstellungen. Die vollständige Kopie
enthält ihn, das Zip nicht: Verbinden Sie nach der Wiederherstellung eines Zips
erneut.

Gehört die andere Bridge jemand anderem, sagen Sie es beim Hinzufügen: Ihre
Spiele sieht niemand, bevor Sie wählen, wer. Die Seite *Verknüpfte Bridges*
sagt für jede Bridge, was Sie ihr geben, was Sie bekommen und wer es sieht,
und trennt die Verknüpfung. [So arbeiten verknüpfte
Bridges](linked-bridges.md) (auf Englisch).

Eine andere Bridge kann auch der **Spiegel** Ihrer Bridge sein, oder Ihre der
Spiegel der anderen: Sie behält Kopien der Spiele, die die Konsolen am meisten
anfragen, und gibt sie selbst aus. Auf der Karte der Quelle: *Seine Dateien als
Spiegel ausgeben*; auf der Bridge, der die Spiele gehören: *Quellen › Spiegel*,
dann *Annehmen*. Ein Rechner kann auch nur das tun. Nehmen Sie nur einen
Rechner an, dem Sie vertrauen: Er behält ganze Spiele. [So arbeiten
Spiegel](mirrors.md) (auf Englisch).

Wenn Ihre Bridge ausfällt, holt eine Konsole ihre Spiele weiter bei Ihren
Spiegeln, mit einem **Passierschein** von ihrem letzten Besuch, der 7 Tage
gilt. Er lässt sich nicht zurückrufen: Eine gesperrte Konsole kann bei einem
Spiegel, der Ihre Bridge nicht erreicht, bis zu seinem Ende weitermachen. Die
Zahl der Tage steht unter *Einstellungen › Wenn diese Bridge ausfällt*. Nach
einer Wiederherstellung sind alle früheren Passierscheine wertlos. [Was die
Konsolen noch finden](mirrors.md#while-your-bridge-is-down) (auf Englisch).

Zwei Bridges können auch füreinander **einspringen**: Jede lässt bei der
anderen eine versiegelte Kopie von sich, und fällt eine Maschine aus, startet
die andere deren Bridge wieder, mit denselben Konten und Konsolen. Wählen Sie
unter *Quellen › Ersatz*, was Sie dort lassen, und lassen Sie es dort annehmen.
Niemand übernimmt von selbst: Es braucht Ihren Wiederherstellungsschlüssel
(Abschnitt 2). [So funktioniert der Ersatz](standby.md) (auf Englisch).

### Homebrew von Bivouac und anderen Quellen

*Homebrew* liest einmal täglich
[Bivouac](https://boreale-labs.github.io/Bivouac/), eine öffentliche Liste von
Homebrew. Nichts davon erreicht die Konsolen, bevor Sie es auswählen: *Homebrew
auswählen* zeigt jedes mit seinen bekannten Risiken zuerst, dann seine Stufe,
was es braucht und was stattdessen zu verwenden ist, wenn der Autor aufgehört
hat. Was eine Konsole beschädigen oder für andere öffnen kann, wird erst
angeboten, wenn Sie ankreuzen, dass Sie den Grund gelesen haben.

Die Bridge holt jede Datei einmal bei ihrem Autor, prüft Größe und SHA-256,
behält sie und stellt sie allen Konsolen von der eigenen Festplatte bereit.
Eine Datei, die nicht der Beschreibung entspricht, wird nicht bereitgestellt.
Wird später ein ernstes Risiko bekannt, wird das Homebrew von den Konsolen
zurückgezogen, und *Start* meldet es: Sie entscheiden.

*Was sie von selbst anbietet* kann alles ab einer Stufe anbieten; Homebrew mit
bekanntem Risiko bleibt draußen, sofern Sie nichts anderes sagen. *Ausschalten*
beendet das Lesen und behält Ihre Auswahl.

*Quelle hinzufügen* nimmt die Adresse jeder anderen Quelle im selben offenen
Format. Die Seite zeigt zuerst ihren Namen und ihren Host: Nur wer sie
veröffentlicht, steht für sie ein. Eine Adresse in Ihrem eigenen Netzwerk wird
abgelehnt, es sei denn, Sie sagen, dass sie Ihnen gehört. Manches Homebrew wird
von Hand installiert, weil seine Dateien dorthin gehören, wo ein Server nicht
schreiben darf: Seine Seite sagt es. Ihre Auswahl steht in
`homebrew-choices.json`, das beide Sicherungen enthalten.

## 5. Updates

Noch ist nichts veröffentlicht, ein Update ist also ein neueres
Entwicklungs-Image:

1. Sichern (Abschnitt 2).
2. Herunterladen: `docker compose pull`.
3. Neu starten: `docker compose up -d`.

`dev` wandert mit jeder Änderung weiter. Um den Zeitpunkt eines Updates selbst
zu wählen oder bei einem Fehler zurückzugehen, geben Sie das Image eines Commits
an, `ghcr.io/boreale-labs/lantern-bridge:sha-<commit>` (die ersten sieben
Zeichen); es wird 30 Tage aufbewahrt. Bei einem Checkout führen Sie stattdessen
`git pull && git submodule update --init --recursive` aus und starten neu.

Auf den Seiten gespeicherte Einstellungen gelten ohne Neustart. Nur Adresse und
Port, auf denen der Server lauscht (`--host`, `--port`), erfordern einen.
Bewahren Sie vor einem Update eine Sicherung auf, die Sie wiederherstellen
können: Eine Wiederherstellung lehnt ein Archiv mit neuerem Schema ab, ein
Downgrade bedeutet also, ein Archiv wiederherzustellen, das mit der älteren
Version erstellt wurde.

Die Bridge fragt GitHub einmal täglich nach einer neueren Version und meldet das
auf *Start* (`update_check = false` schaltet dies ab). Sie lädt nichts
herunter.

### Während Sie am Server arbeiten

Um eine Festplatte zu tauschen oder die Spiele zu verschieben, versetzen Sie die
Bridge in Wartung, statt sie anzuhalten. Die Konsolen erfahren davon, behalten
ihre Bibliothek, lassen ihre Downloads warten und machen danach von selbst
weiter, immer nur einige gleichzeitig.

Beginnen, planen oder beenden Sie sie auf der Seite *Zustand und Logs ›
Wartung*: wie lange sie dauert, ein paar Worte für die Spieler und wie viele
Konsolen gerade herunterladen. Solange sie dauert, steht es oben auf jeder
Seite. Der Befehl kann dasselbe:

```sh
docker exec bridge lantern-bridge maintenance on --for 2h --text "Um 23 Uhr zurück"
docker exec bridge lantern-bridge maintenance on --at 21:00 --until 23:00
docker exec bridge lantern-bridge maintenance status
docker exec bridge lantern-bridge maintenance off
```

- Laufende Downloads gehen noch 15 Minuten weiter (`--grace`), dann warten sie.
- Die Wartung endet von selbst zum angegebenen Ende, außer mit `--stay`. Ohne
  Ende ist sie nach 24 Stunden vorbei. Ein Neustart ändert daran nichts.
- Die Seiten, `/healthz` und die API bleiben offen, und eine Konsole, deren Konto
  das Recht `admin` hat, liest die Bibliothek weiterhin.
- Eine Quelle, die währenddessen nicht antwortet, erzeugt keine Störung und
  meldet sich vor dem Ende nicht. Eine volle oder fehlerhafte Festplatte wird
  weiterhin sofort gemeldet.
- Wer es unter *Meine Benachrichtigungen* gewählt hat, bekommt einen Tag vorher
  Bescheid (`--warn 1h`, `--warn never`), noch einmal, wenn sich die Zeit ändert, und
  am Ende, wenn die eigene Konsole warten musste.
- Lassen Sie die Bridge möglichst laufen: Eine Konsole, die gar nichts findet,
  kann den Grund nicht kennen.

## 6. Zugriff auf die Verwaltungsseiten

Beim ersten Start wird ein einmaliger **Einrichtungscode** ins Log geschrieben
(suchen Sie nach `setup code`). Geben Sie ihn zusammen mit dem Namen und einem
starken Passwort für den Eigentümer ein. `/admin/start` führt eine leere Bridge
durch ihre erste Quelle, ihr erstes Einlesen und ihre erste Kopplung. Zuerst fragt sie, wozu die Bridge da ist; eine Bridge ohne Spiele wird nach keiner Quelle gefragt. Danach:

- **Rollen.** Schreibgeschützt sieht *Start*, die Bibliothek und die Aktivität;
  Manager kommen das Journal, die Geräte und die Konten hinzu; Administrator die
  Quellen, die Einstellungen, die Logs und die Entwicklerseite; Eigentümer das
  Anlegen und Vergeben von Rollen, die Sicherung sowie Export und Import der
  Einstellungen. Geben Sie jedem Konto die niedrigste Rolle, die es braucht, und
  nehmen Sie die Rolle wieder weg, wenn sie nicht mehr gebraucht wird.
  Eigentümer können außerdem eigene Rollen aus ausgewählten Berechtigungen
  anlegen (*Einstellungen › Rollen*) und sie Konten oder den Gruppen einer
  Einmalanmeldung geben; niemand vergibt ein Recht, das er selbst nicht hat.
- **Sitzungen.** *Einstellungen › Sitzungen* listet auf, wer von wo angemeldet ist.
  Beenden Sie eine Sitzung, die Sie nicht erkennen; eine Sitzung endet von selbst
  nach 30 Minuten Inaktivität (höchstens 8 Stunden).
- **Anmeldebeschränkungen.** Fünf falsche Passwörter in fünf Minuten von einer
  Adresse, oder dreißig in fünfzehn Minuten für einen Namen, sperren weitere
  Versuche für eine Weile; das Journal vermerkt die Sperre ohne die Adresse.
- **Zwei-Faktor-Anmeldung.** Jede Person kann sie für sich einschalten, unter
  *Mein Konto* oder *Sicherheit*: Nach dem Passwort fragen die Seiten nach einem
  sechsstelligen Code aus einer Authenticator-App oder einem Passwortmanager wie
  1Password. Zehn Wiederherstellungscodes, einmal angezeigt, ersetzen ein
  verlorenes Telefon. *Einstellungen › Zwei-Faktor-Anmeldung* macht sie für die
  Konten mit einer Rolle oder für alle zur Pflicht, nach der Frist, die Sie
  setzen (`[two_factor]`). Konsolen und API-Token sind nicht betroffen. Eine
  wichtige Änderung (Rollen, Zugriff, Token, Sicherung) fragt zehn Minuten nach
  der Anmeldung erneut nach dem Passwort oder dem Code. Wer alles verloren hat:
  Ein Administrator setzt das Konto auf dessen Reiter *Zugriff* zurück (jemand,
  der nicht weniger darf als dieses Konto, wenn es eine Rolle hat); auf dem
  Rechner `lantern-bridge account reset-two-factor <Name>`. Die Uhr des Rechners
  muss stimmen. Die Geheimnisse sind mit `seal.key` versiegelt, neben den
  Einstellungen und in keiner Sicherung; `LANTERN_BRIDGE_SEAL_KEY` nennt eine
  andere Datei (32 zufällige Bytes in Base64), um den Schlüssel anderswo
  aufzubewahren. Ohne ihn funktionieren die Codes nicht mehr, die
  Wiederherstellungscodes schon.
- **Passkeys.** Auf denselben Seiten kann jede Person Passkeys hinzufügen: Sie
  melden mit Fingerabdruck, Gesicht oder PIN an, ohne Passwort und ohne Code,
  und ein Passwortmanager wie 1Password hält sie auf allen Geräten bereit. Die
  Seiten brauchen eine https-Adresse mit einem Namen und ein Zertifikat, dem
  der Browser ohne Warnung vertraut: Eine IP-Adresse oder einfaches http
  genügt nicht. Ein Passkey gehört zu diesem Namen: Ändert sich der Name des
  Servers, melden Sie sich mit dem Passwort an und fügen einen neuen hinzu.
  Hinter einem Proxy muss `trusted_proxies` gesetzt sein, damit der Server den
  geöffneten Namen kennt. Die Befehle oben und das Zurücksetzen auf den Seiten
  entfernen auch die Passkeys.
- **Anmeldung über einen Anbieter.** Mit einem Authentifizierungs-Proxy setzen
  Sie `[sign_in.proxy]` und `trusted_proxies` (ohne diese Angabe startet der
  Modus nicht). Mit OpenID Connect setzen Sie `[sign_in.oidc]` mit `issuer`,
  `client_id`, `secret_env` und `public_url`; die Weiterleitungsadresse beim
  Anbieter ist `<public_url>/admin/login/oidc/callback`. Ordnen Sie die Gruppen
  des Anbieters in `[sign_in.roles]` Rollen zu und setzen Sie `local = false`,
  sobald sich alle extern anmelden, damit kein Passwortformular angeboten wird.
  Wer von außen kommt, meldet sich mit der Rolle seiner Gruppen an; unter *Mein
  Konto* lässt sich ein eigenes Konto anlegen, verknüpft mit dem, was Anbieter
  oder Proxy über die Person sagen, und nie mit einem Namen. Ein bestehendes
  Konto wird auf seiner Seite *Sicherheit* verknüpft.
- **Das Journal** hält Änderungen fest (wer, was, wann), ohne Pfade oder
  Geheimnisse. Exportieren Sie es über die Seiten (`/admin/activity/export`),
  wenn Sie es aufbewahren müssen. Es steht auf der Seite *Aktivität* unter
  dem, was gerade läuft, und sechs Filter ordnen es: Dateien, Konsolen,
  Konten, Nachrichten, Anmeldungen, Bridge. Der Reiter *Datenverkehr* zeigt
  die Übertragungsraten, die Geräte und die letzten Tage.

### Jemanden einladen

- **Ein Formular.** *Konten › Jemanden einladen* fragt nach einem Namen und
  danach, was die Person darf, und legt Konto und Einladung zusammen an. Hat
  jemand schon ein Konto, nehmen Sie *Konsole hinzufügen* auf dessen Seite: Die
  Konsole erhält die Rechte dieses Kontos.
- **Was Sie weitergeben.** Die Seite zeigt dann die Adresse des Servers, einen
  Code und einen QR-Code, der beides auf einem Telefon öffnet. Eine Einladung
  gilt für eine Konsole und sieben Tage, außer Sie ändern das unter *Optionen*.
  Wer den Code hat, kann ihn nutzen: Geben Sie ihn nur dieser Person; *Diese
  Einladung widerrufen* beendet sie sofort.
- **Die Adresse ist die, unter der Sie die Seiten geöffnet haben.** Öffnen Sie
  sie unter der Adresse, die die Konsolen verwenden, nicht unter `localhost`:
  Die Seite sagt es, wenn sie keine Adresse angeben kann.
- **Sie folgt der Konsole.** Lassen Sie die Seite offen: Sie sagt, wann die
  Konsole gekoppelt ist.

### Die eigenen Seiten der Konten

- **Ein Konto für seine Person öffnen.** Auf dem Tab *Zugriff* der Kontoseite
  erstellt *Link erstellen* einen Link, der einmal und innerhalb von sieben
  Tagen funktioniert. Die Person wählt dort ein Passwort oder meldet sich über
  Ihren OpenID-Connect-Anbieter an. Unter `/account` sieht sie ihre Geräte und
  ihre Aktivität und genehmigt ein neues Gerät selbst, im Rahmen der Rechte des
  Kontos. `/admin/` erreicht sie nie.
- **Ein Zertifikat verwenden, das Browser akzeptieren.** Diese Seiten antworten
  überall, wo die Bibliothek antwortet, mit oder ohne `admin_lan_only`, und
  lehnen `http://` von einem anderen Rechner ab. Geben Sie dem Proxy ein
  Zertifikat einer öffentlichen Zertifizierungsstelle; für einen Server, der
  nur in Ihrem Netz erreichbar ist, liefert deren DNS-Challenge eines, ohne
  einen Port zu öffnen. Niemand sollte nach einer Browserwarnung ein Passwort
  eingeben: Genehmigen Sie das Gerät selbst oder geben Sie einen
  Einladungscode.
- **Anbieter.** Mit OpenID Connect registrieren Sie auch
  `<public_url>/account/login/oidc/callback` als Weiterleitungsadresse.
- **Statusseite.** `/status` sagt den Personen, ob die Bridge funktioniert:
  jeder Dienst, seit wann, und die letzten Störungen, ohne Adresse, Datei,
  Version oder Namen. Wer bei einem Konto angemeldet ist, sieht sie;
  *Einstellungen › Zugriff* (`status_page`: `accounts`, `everyone` oder
  `admins`) öffnet sie für alle oder behält sie den Administratoren vor, die sie
  mit den Einzelheiten unter *Zustand und Logs* haben.
- **Aktivität.** `[account_pages]` enthält `activity_days` (standardmäßig 30,
  von 0 bis 90; 0 behält nichts) und `enabled` (`false` schließt die Seiten).
  Zu jedem Download enthält die Liste auch die Versionen und wann jede zuletzt
  heruntergeladen wurde; die Seite sagt es. Die Verwaltungsseiten zeigen diese
  Liste nicht, sie steht aber in `diary.sqlite3`, das Sie öffnen können: Sagen
  Sie es den Personen, die den Server benutzen. Mit ihrer Zustimmung liest
  *Statistik* die Downloads darin (siehe *Telemetrie*). Dieselbe Seite zeigt
  jeder Person, wie viel ihre Konsolen erhielten, wie schnell und was sie auf
  Seiten des Servers bremste, über 24 Stunden, 7 Tage oder so lange, wie die
  Aktivität aufbewahrt wird; *Meine Aktivität löschen* löscht auch das.
- **Eine Kopie der eigenen Daten.** *Kopie herunterladen* auf der Seite des
  Kontos liefert alles, was die Bridge zum Konto speichert, als ZIP-Datei:
  Geräte, Aktivität, Nachrichten, Anfragen, Spielstand-Sicherungen,
  App-Sicherungen und Telemetrie. Sie enthält weder Passwörter noch Codes und
  nennt keinen Administrator. Sie enthält aber die letzte Netzwerkadresse jedes
  Geräts, und alle, die das Konto teilen, können sie herunterladen.
- **Auf der Konsole.** Eine Lantern-App, die das Recht `account` anfragt, zeigt
  dasselbe Konto, dieselben Geräte und dieselbe Aktivität und kann die
  Aktivität löschen. *Voll* und *Kind* haben dieses Recht, *Gast* nicht. Ein
  Gerät, das gekoppelt wurde, bevor seine App danach fragte, muss neu gekoppelt
  werden. Jedes Gerät kann sich selbst abmelden: Sein Zugang endet dann auch
  auf dem Server.
- **Sicherung.** Die Sicherung enthält weder die Passwörter (`people.json`)
  noch die Aktivität. Geben Sie nach einer Wiederherstellung neue Links.

### Nachrichten

- **Was das ist.** Eine Person schreibt Ihnen aus ihrer Lantern-App oder unter
  `/account`, und Sie antworten unter *Nachrichten*. Sie können auch allen
  Konten etwas ankündigen. Die Administratoren und der Eigentümer lesen diese
  Unterhaltungen, die Manager und die schreibgeschützten Konten nicht. Jedes
  Konto sieht nur seine eigene.
- **Mehr als Text.** Eine Nachricht kann einen Titel, fette Wörter, Listen, ein
  Bild und eine Priorität haben und in der Liste, als Benachrichtigung, als
  Banner oder als Vollbild erscheinen. Bis zu drei Schaltflächen öffnen ein
  Spiel, ein Update, ein Homebrew, einen Bildschirm der App oder einen Link oder
  stellen eine Frage: *Nachrichten* zählt dann die Antworten und sagt, von wem
  sie sind. Eine Vorschau zeigt das Ergebnis vor dem Senden. Eine App, die das
  nicht darstellen kann, zeigt den Text. `rich = false` in `[messages]` schaltet
  es aus.
- **Der Editor.** *Neue Nachricht* zeigt den Text so, wie er aussehen wird (er
  lässt sich einfügen und rückgängig machen), daneben den Bildschirm der
  Konsole, dunkel oder hell, und was vor dem Senden noch fehlt. Was Sie
  schreiben, speichert die Bridge beim Tippen, nur für Sie: Ihre Entwürfe warten
  unter *Zu senden* und werden gelöscht, wenn sie `days` Tage lang niemand
  anrührt.
- **Zuerst ausprobieren.** *Zuerst an mich senden* gibt die Nachricht nur dem
  Konto, das Sie auswählen. Beantwortet jemand eine Frage, melden es die
  Benachrichtigungen und die Hinweise auf dem Gerät, nie die Antwort selbst.
- **Später.** *Wann sie hinausgeht* nimmt einen Tag und eine Uhrzeit in Ihrer
  Zeitzone. Wer die Nachricht erhält, wird erst beim Versand bestimmt. Ist die
  Bridge dann aus, sendet sie die Nachricht bei ihrer Rückkehr, bis zu eine
  Stunde später; danach wartet die Nachricht unter *Zu senden* auf Ihre
  Entscheidung. Ein Neustart sendet sie nie zweimal.
- **Zehn Sekunden zum Abbrechen.** Was Sie im Editor senden, geht zehn Sekunden
  später hinaus: *Senden abbrechen* macht daraus wieder einen Entwurf. Die
  anderen Administratoren sehen unter *Zu senden*, was wartet, und können es
  anhalten.
- **Vorlagen.** *Als Vorlage speichern* behält Text, Schaltflächen und Anzeige,
  um damit eine andere Nachricht zu beginnen. Vier bringt die Bridge mit. Die
  Vorlagen sind in der Sicherung, die Entwürfe und was wartet nicht.
- **Gesehen oder nicht.** *Gesendete Nachrichten* zeigt zu jeder Ankündigung,
  wer sie gesehen und wer geantwortet hat; *Statistik* fasst es zusammen. Nur
  wer zustimmt, teilt mit, was er gesehen hat, in der App oder mit *Mitteilen,
  welche Nachrichten ich gesehen habe* auf der eigenen Seite: das Konto und die
  Minute, sonst nichts. Die anderen gelten als „unbekannt“, nie als „nicht
  gesehen“. *Beenden und löschen* löscht das Mitgeteilte. `views = false` oder
  das Ausschalten der Nachrichten löscht alle Angaben und alle Zustimmungen.
- **Erinnern.** Unter einer Nachricht in *Gesendete Nachrichten* schreiben
  Schaltflächen an alle, die sie nicht gesehen haben, nicht geantwortet haben
  oder eine bestimmte Antwort gegeben haben: Sie öffnen *An ausgewählte
  Konsolen schreiben* mit diesem Filter, die Nachricht schreiben Sie selbst.
  Nichts wird je von allein gesendet. Eine Erinnerung erreicht nur Personen,
  die in der Telemetrie ihrer Konsole auch der Auswahl für Nachrichten
  zugestimmt haben; die Schaltfläche nennt ihre Zahl. „Nicht gesehen“ gilt nur
  für Personen, die mitteilen, was sie gesehen haben. Kommt ein weiterer Filter
  hinzu, werden Konsolen, die nicht genannt werden dürfen, nicht mehr
  berücksichtigt: Beides zusammen würde verraten, wer sie sind.
- **Wer schreiben darf.** Ein neues Konto mit der Vorgabe *Voll* oder *Kind*.
  Ein Konto aus der Zeit vor den Nachrichten hat dieses Recht erst, wenn Sie
  es unter *Nachrichten* ankreuzen, und seine Geräte müssen danach erneut
  gekoppelt werden: Ein gekoppeltes Gerät erhält nie von selbst ein Recht.
  Eine früher erstellte Einladung behält ihre Rechte.
- **Benachrichtigung.** Das Journal, die Benachrichtigungen und MQTT sagen,
  wer geschrieben hat und von welchem Gerät, nie den Text.
- **Grenzen.** `[messages]` enthält `enabled` (`false` schaltet sie aus),
  `days` (standardmäßig 90, von 1 bis 365: danach wird eine Nachricht
  gelöscht), `kept` (500 je Unterhaltung), `per_minute` (10) und `per_day`
  (100) für das, was ein Konto schreiben darf.
- **Löschen und Sicherung.** Wird ein Konto gelöscht, werden seine Nachrichten
  gelöscht. Die Sicherung enthält keine davon (`messages.sqlite3`,
  `messages-handled.json`, `sendings.sqlite3`, `outbox.sqlite3`): Nach einer
  Wiederherstellung auf einem neuen Rechner sind die Unterhaltungen weg.

### Spielwünsche

- **Wer sich was wünscht.** Eine Lantern-App kann um ein Spiel bitten, das die
  Bibliothek nicht hat. *Spielwünsche* im Menü zeigt eine Zeile pro Spiel, mit
  wem und wann; *Start* zeigt die neuesten. Die Seite eines Kontos zeigt dessen
  Wünsche, und die Person sieht sie unter `/account`, wo sie einen zurückziehen
  kann.
- **Antworten.** *Ablehnen* bietet Platz für ein Wort zur Erklärung,
  *Schreiben* öffnet eine Nachricht, und *Als hinzugefügt markieren* ist für
  ein Spiel, das die Bridge nicht sieht. Jede Antwort geht an alle, die gefragt
  haben, oder von der Seite eines Kontos aus nur an diese Person, und ist
  endgültig. Ein Wunsch schließt sich von selbst, wenn das Spiel in der
  Bibliothek ankommt.
- **Wer fragen darf.** Ein Konto mit dem Recht, sich Spiele zu wünschen: Die
  Vorlagen *Voll* und *Kind* haben es, *Gast* nicht.
- **Freunde fragen.** *Freunde fragen* gibt einen Wunsch an die Bridge einer
  anderen Person weiter, immer nur einen: Sie liest den Namen des Spiels und
  den Ihrer Bridge, nie, wer es sich gewünscht hat. Eine verknüpfte Bridge, die
  Sie nach einem Spiel fragt, hat ihre eigene Zeile. [So funktioniert
  es](linked-bridges.md#ask-a-friend-for-a-game) (auf Englisch).
- **Ausschalten.** `enabled = false` in `[requests]` oder *Einstellungen ›
  Spielwünsche*: Niemand kann mehr fragen, und die Seiten verschwinden.
  Bestehende Wünsche bleiben, bis Sie wieder einschalten.
- **Löschen und Sicherung.** Die Bridge bewahrt in `requests.sqlite3` auf, wer
  sich wann welches Spiel gewünscht hat, und die Antwort. Wird ein Konto
  gelöscht, werden seine Wünsche gelöscht. Die Sicherung enthält keine davon.

### Merkliste und auf einer Website ausgewählte Spiele

- **Die Merkliste.** Jede Person hat eine Liste von Spielen, die sie sich
  merken möchte: *Meine Merkliste* unter `/account`. Eine Konsole, die ihre
  Merkliste mit diesem Server synchronisiert, zeigt dieselbe Liste. In der
  Verwaltung sehen Sie sie nicht.
- **Wenn ein gewünschtes Spiel erscheint.** *Meine Merkliste* zeigt zu jedem Spiel den Erscheinungstag, oder den angekündigten Monat, das Quartal oder Jahr, mit einem Link zu seiner Seite im eShop. Wer in *Meine Benachrichtigungen* *Ein gewünschtes Spiel ist erschienen* gewählt hat, erfährt es einmal, am Tag des eShops seiner Sprache (Europa, Amerika oder Japan), sonst am frühesten bekannten: auf der Seite, auf seinen Geräten, per E-Mail oder in der Zusammenfassung. Der erste Wunsch schaltet es ein, auf der Seite und auf den Geräten. Nur ein Tag wird gemeldet, ein verschobenes Datum nicht erneut, und ein beim Wünschen schon erschienenes Spiel nie. Eine E-Mail nennt das Spiel, der Dienst, der sie befördert, liest also den Namen; eine Gerätebenachrichtigung nennt nichts. Die Tage stammen von Atlas (`platforms/switch/dates.json`), werden einmal täglich gelesen und auf der Brücke verglichen: Nichts über einen Wunsch verlässt sie. Mit `atlas = false` erscheint nichts davon.
- **Die Hausautomation.** Nimmt einer Ihrer [Webhooks](webhooks.md) *Gewünschtes Spiel erschienen* entgegen oder ist die API an, bietet *Meine Benachrichtigungen* jeder Person an, auch ihr Bescheid zu geben. Das ist aus, bis sie es ankreuzt; das Ereignis nennt dann ihr Konto und das Spiel.
- **Kommende Spiele.** *Demnächst*, neben der Wunschliste, zeigt die von Atlas angekündigten Spiele Monat für Monat, danach die, von denen nur Quartal oder Jahr bekannt ist, mit Cover, eShop-Seite und einem Knopf, um sie auf die Wunschliste zu setzen.
- **Einem Spiel oder einer Serie folgen.** *Was ich verfolge* unter `/account`
  meldet einer Person die Updates und DLC eines Spiels oder die neuen Spiele
  einer Serie; ein Spiel ihrer Merkliste meldet, wenn es eintrifft. Wo, wählt
  jede Person unter *Meine Benachrichtigungen*. Viele Dateien, die zusammen
  eintreffen, sind eine Nachricht, und ein Spiel über der strengsten
  Altersgrenze, der des Kontos oder seiner Konsolen, wird nie gemeldet.
- **Für Sie.** Die Startseite von `/account` schlägt Spiele dieses Servers
  vor, die denen ähneln, die die Person spielt, hier heruntergeladen hat oder
  verfolgt, mit Begründung. Gerechnet wird wie in den Apps auf der Konsole: Ähnlichkeit (Atlas), Reihe, Studio, Genres, Bekanntheit und Wertungen. Was sie spielt
  und hat, stammt aus der Telemetrie, die ihre Konsolen teilen, nie von einer
  App, der nur die Ranglisten erlaubt wurden, und nicht mehr, sobald Sie die
  Telemetrie ausschalten. Nur diese Person sieht die Liste. Ein Spiel, das die
  Altersgrenze verbirgt, wird nie vorgeschlagen oder genannt. Sie kann ein
  Spiel aussortieren oder den Bereich ausblenden.
- **Die Seite eines Spiels.** Unter `/account` sagt sie zuerst, welche der
  eigenen Konsolen das Spiel hat, in welcher Version, und was noch zu
  installieren ist, dann den Platz, den es braucht, und wie lange eine Konsole
  warten würde. Sie kennt nur die Konsolen, deren Lantern-App es ihr mitteilt.
  Ihre Seite in der Bibliothek sagt, wie viele Konsolen das Spiel haben und wie
  viele es in 30 Tagen geladen haben, nie welche und nie wessen, und führt zu
  seiner Seite auf Atlas.
  Eine Konsole, deren System älter ist als das, was sie laden würde, das
  Spiel oder sein Update, wird dort und neben der Schaltfläche zum Senden
  genannt, mit beiden Versionen; Ihre Seite sagt, wie viele es sind. Dazu
  braucht es ein Paket, das ein System angibt oder erkennen lässt, und eine
  Konsole, die ihres mitteilt.
  Die Seite des Spiels verweist dann auf Bivouac: Goldleaf (ein installiertes
  Update entfernen) und Sphaira (Optionen, die die Anforderung herabsetzen).
- **Ein Spiel an eine Konsole senden.** Auf der Seite eines Spiels, das Sie
  haben, wählt eine Person mit *An eine Konsole senden* eine ihrer eigenen
  Konsolen oder alle. Die Konsole holt das Spiel, sobald ihre Lantern-App das
  nächste Mal offen ist, und fragt vor dem Download, sofern dort nichts
  anderes gewählt wurde. *Gesendete Spiele* zeigt, was wartet, was installiert
  ist und was abgelehnt wurde oder fehlschlug; dort lässt es sich auch
  abbrechen. Die App der Konsole muss das können; eine früher gekoppelte
  Konsole muss neu gekoppelt werden. Ein Spiel wartet höchstens 30 Tage und
  überschreitet nie eine Altersgrenze. *Einstellungen › Spiele an die eigenen
  Konsolen senden* schaltet alles aus. Die Sendungen liegen in
  `pickups.sqlite3` und gehen nur die Person selbst an: Sie sehen sie nicht.
  Wird ein Konto gelöscht, werden seine gelöscht, und die Sicherung enthält
  nichts davon.
- **Von einer Website kommend.** Eine Website, die Spiele zeigt, kann auf
  eines davon auf Ihrem Server verlinken, unter
  `/.well-known/lantern-title?platform=switch&title_id=0100ABCD00010000`. Die
  Person meldet sich an und findet das Spiel: ob Ihr Server es hat, eine
  Schaltfläche, um es sich zu wünschen, und eine für ihre Merkliste. Das
  Öffnen des Links ändert nichts, und die Website erfährt nichts. Ein Spiel
  über der Altersgrenze eines Kontos sieht aus wie eines, das Sie nicht haben.
- **Einer Website die eigene Liste senden.** Eine Website wie
  [Atlas](https://atlas.boreale.dev) kann zeigen, welche Spiele schon auf
  Ihrem Server sind, sobald die Person ihr ihre Liste gesendet hat: Sie
  beginnt auf der Website, meldet sich an und drückt eine Schaltfläche, die
  die Website nennt. Diese erhält die Nummern der Spiele, die die Person
  sieht, sonst nichts, und behält sie im Browser der Person. *Einstellungen ›
  Websites* oder `[sites]` mit `enabled` und `origins` legt fest, welche
  Websites fragen dürfen. Es ist aus, bis Sie es einschalten, außer wenn Ihre
  Bibliothek für alle offen ist.
- **Die eigene Liste für eine Website aufbewahren.** Wer auf einer solchen
  Website Spiele markiert (gespielt, im Besitz, gewünscht), kann diese Liste
  hier im eigenen Konto aufbewahren lassen und findet sie so auf den anderen
  Geräten wieder. Man beginnt auf der Website, meldet sich an und drückt eine
  Schaltfläche, die sie nennt; die Website führt dann die Liste dieses Geräts
  mit der hier aufbewahrten zusammen. Sie erhält diese Liste und sonst nichts
  und liest nichts von selbst: Die Schaltfläche ist jedes Mal zu drücken.
  Unter *Mein Konto* sieht man, was aufbewahrt wird, und löscht es. Dieselbe
  Einstellung legt fest, welche Websites fragen dürfen. Die Listen liegen in
  `site-lists.sqlite3` und gehen nur die Person selbst an: Die Seiten zeigen
  sie Ihnen nicht. Wird ein Konto gelöscht, werden seine Listen gelöscht, und
  nur die vollständige Kopie enthält sie.
- **Ausschalten.** Der Link antwortet nur, solange die eigenen Seiten der
  Konten eingeschaltet sind.
- **Löschen und Sicherung.** Die Merklisten und das, was jede Konsole als
  installiert meldet, liegen in `sync.sqlite3`. Wird ein Konto gelöscht,
  werden seine Einträge gelöscht. Die Sicherung enthält nichts davon.

### Dienste

*Einstellungen › Dienste* zeigt alles, was die Bridge tut: eine Karte je Dienst mit seinen Teilen. Spielanfragen, an eine Konsole gesendete Spiele, behaltene Spiele, Nachrichten, RSS-Feeds, Telemetrie, Verlauf, Ranglisten und Metriken werden dort ein- und ausgeschaltet; App-Sicherungen und Spielstände stehen dort auf *Aus*, *Optional* (Vorgabe), *Vorgeschlagen* oder *Erforderlich*; der Rest sagt, ob er an ist, und führt zur eigenen Seite. Ausgeschaltetes verschwindet aus den Menüs. Was Personen gespeichert haben, bleibt und kann weiterhin zurückgeholt und gelöscht werden. Eine Konsole, die einen erforderlichen Dienst anfragt und deren Benutzer ihn ablehnt, wird nicht gekoppelt; bereits gekoppelte werden nie blockiert, und eine App, die zu alt ist, um zu fragen, soll sich aktualisieren. *Spiele* hat auch einen Schalter: ausgeschaltet hat die Bridge keine Bibliothek. Keine Quelle wird gelesen, den Konsolen wird kein Spiel angeboten (Homebrew, Sicherungen und der Rest laufen weiter), und Spielwünsche, Sendungen, Wunschlisten, Cheats, Neuzugänge, verbundene Bridges und Spiegel stoppen mit. Ihre Spieledateien bleiben unberührt, und mit dem Schalter kommt alles zurück. Sind *Spiele* und *Homebrew* beide aus, ist auch *Downloads* aus, und die Seite sagt, wie viele behaltene Spiele das löscht.

### App-Sicherungen

- **Was das ist.** Eine App auf der Konsole (ein Homebrew, das Lantern
  spricht) kann hier eine Sicherung ihrer eigenen Daten ablegen: ihre
  Einstellungen und was sie aufgezeichnet hat. Sie verschlüsselt sie vorher
  auf der Konsole, mit einem Schlüssel, den die Bridge nie hat.
  *App-Sicherungen* zeigt Ihnen, wer wie viele ablegt, ihre Größe und das
  Datum der letzten, nie den Inhalt. Jede Person sieht und löscht ihre eigenen
  unter `/account/app-backups`.
- **Wer das darf.** Ein neues Konto mit der Vorgabe *Voll* oder *Kind*. Ein
  älteres Konto hat dieses Recht erst, wenn Sie es unter *App-Sicherungen*
  ankreuzen, und seine Geräte müssen danach erneut gekoppelt werden. Auf der
  Konsole muss die Person die Sicherung außerdem in der App einschalten. Nach
  dem Update, das sie bringt, weist *Start* darauf hin, bis Sie auf
  *Verstanden* drücken.
- **Grenzen.** `[app_backups]` enthält `size_mib` (8, die größte Sicherung),
  `kept` (10 je App und Konsole: die älteste fällt weg), `device_mib` (128 für
  eine Konsole), `account_mib` (256) und `account_kept` (200) für ein Konto.
  Darüber hinaus wird eine neue Sicherung abgelehnt, bis etwas gelöscht ist.
- **Ausschalten.** Mit `enabled = false` wird keine neue Sicherung angenommen.
  Die vorhandenen können ihre Besitzer weiterhin zurückholen und löschen; ist
  keine mehr da, sehen die Apps die Funktion nicht mehr.
- **Löschen und Sicherung.** Wird ein Konto gelöscht, werden seine
  App-Sicherungen gelöscht. Sie können sie auch alle auf der Seite des Kontos
  löschen: Das Konto und seine Geräte bleiben. Was ein verschwundenes Konto
  hinterlässt (etwa nach einer Wiederherstellung), bleibt unter
  *App-Sicherungen* aufgeführt, und Sie löschen es dort. Sie liegen im Ordner
  `app-backups` neben den anderen Dateien der Bridge, und die Sicherung der
  Bridge enthält sie nicht: Kopieren Sie diesen Ordner selbst, bei gestoppter
  Bridge, wenn Sie sie nach einer Wiederherstellung auf einem neuen Rechner
  brauchen. Wer den Schlüssel verloren hat, dem kann niemand helfen: Nur die
  App hat ihn.

### Telemetrie

- **Was das ist.** Eine Konsole kann Ihnen etwas über sich melden: ihr System,
  die installierten Spiele und Homebrew und die Spielzeit pro Woche. Eine App,
  die Lantern spricht, fragt zuerst die Person auf der Konsole, Teil für Teil,
  und sendet nichts vor ihrer Zustimmung. Es ist standardmäßig eingeschaltet.
- **Wer sie sieht.** Sie und die Manager, unter *Konsolen* und auf der
  Seite des Geräts, mit dem Namen des Kontos und des Geräts. Jede Person sieht
  unter `/account/telemetry`, was ihre Konsolen gesendet haben, und beendet es
  dort: einen Teil, eine App oder alles. Was beendet wird, wird hier sofort
  gelöscht.
- **Was Sie verlangen.** *Einstellungen › Was dieser Server verlangt* legt für
  alles, was eine Konsole teilen kann, fest, ob es *Optional* ist (die App
  fragt, und die Zeile beginnt bei Nein), *Vorgeschlagen* (die Zeile beginnt
  bei Ja, und die Person kann weiterhin Nein sagen) oder *Erforderlich* (eine
  Konsole, deren Nutzer ablehnt, wird nicht gekoppelt, und eine, die es später
  beendet, wird zurückgehalten, bis ihr Nutzer wieder zustimmt). Anfangs ist
  alles optional. Etwas zu verlangen gilt nur zusammen mit *Jede Konsole
  sehen*, *Statistik*, *An ausgewählte Konsolen schreiben* oder *Ranglisten*.
  Sie können einen Tag angeben, bis zu dem bereits gekoppelte Konsolen ihren
  Zugriff behalten; *Konsolen* kennzeichnet die zurückgehaltenen, und
  Zurückhalten löscht nichts. Eine App, die älter ist als diese Wahl, kann
  sich nicht mehr mit einem Server koppeln, der etwas verlangt. Im
  europäischen Recht ist ein vorab angekreuztes Kästchen keine Einwilligung,
  ebenso wenig eine, von der der Zugang abhängt: Was Sie vorschlagen oder
  verlangen, verantworten Sie selbst. Während ein Gerät gekoppelt wird, zeigt
  die Seite, auf der Sie es genehmigen, wozu sein Nutzer zugestimmt hat, wie
  weit die Kopplung ist und wie lange der Code noch gilt.
  Jede Angabe kann auch *Abgelehnt* werden: Die App fragt nicht danach, und
  die Bridge behält nichts davon, auch wenn eine App es sendet. Ablehnen
  löscht, was davon schon empfangen wurde; deshalb verlangt die Seite eine
  Bestätigung.
- **Wer was herunterlädt.** *Statistik* beginnt mit *Downloads*: wie viel
  diesen Server verlassen hat, Tag für Tag; welche Konsolen am meisten geladen
  haben; zu welchen Stunden und an welchen Tagen; in welche Netzwerke und aus
  welchen Quellen; und was fehlt: die gewünschten Spiele, die mit einer
  neueren Version und die, die auf den Konsolen sind, aber nicht auf diesem
  Server. Wie viel jede Konsole geladen hat, weiß der Server von selbst.
  Welche Spiele geladen wurden, zählt er nur bei Konsolen, für die dem Teilen
  zugestimmt wurde, und die Seite sagt nie, welche Konsole welches Spiel
  geladen hat. Was jede Konsole geladen hat und die Stunden bleiben 90 Tage
  gespeichert, der Rest 400.
- **Statistik.** *Statistik* zählt die Konsolen, für die auch dem zugestimmt
  wurde: welche Systeme, Modelle und Apps sie haben, heute und über einen
  Zeitraum (7, 30, 90 oder 365 Tage oder zwei Daten), auf Wunsch verglichen mit dem
  Zeitraum davor. *Konsolen* listet sie einzeln auf, nach jeder Spalte
  sortierbar, sofern auch der Anzeige zugestimmt wurde; von den übrigen nennt
  die Seite nur die Anzahl. *Spiele und Homebrew* zeigt, wie viele Konsolen
  jedes Spiel und jede Homebrew haben und wie viele davon eine ältere Version
  als die neueste: die dieses Servers oder, bei einem Spiel, das er nicht hat,
  die, die Atlas kennt. Die Seite zeigt auch Tag für Tag, wie viele Konsolen
  etwas Veraltetes hatten. Eine Homebrew wird nur verglichen, wenn dieser
  Server sie unter derselben Kennung anbietet. Filter grenzen diese Seiten
  ein: ein Modell, eine Version des Systems oder einer App, ein installiertes
  oder fehlendes Spiel, wie lange die letzte Meldung her ist. Jede Zahl von
  heute öffnet die Konsolen dahinter. Ein Filter beurteilt, was jede Konsole
  zuletzt gemeldet hat; eine Konsole, die es nicht gemeldet hat, wird nie
  ausgewählt, und die Seite nennt ihre Anzahl. Die Zahlen vergangener Tage
  enthalten keine Namen und lassen sich deshalb nicht filtern: Mit einem
  Filter sind die Zahlen die von heute, und das Diagramm der Systeme über den
  Zeitraum entsteht aus den Konsolen mit einem Verlauf (siehe unten), jede ab
  dem Tag, an dem ihr Verlauf beginnt; die Seite sagt, wie viele der
  ausgewählten das sind. Gibt es keine, steht ein Satz an der Stelle des
  Diagramms. *Spiele und Homebrew* zeigt mit einem Filter nur den heutigen
  Tag. Die Adresse einer Seite enthält Zeitraum, Filter und Sortierung, Sie
  können sie also aufheben. Einmal am Tag hält die Bridge fest, wie viele
  Konsolen was hatten, nach UTC-Tagen und ohne Namen. Diese Zahlen bleiben 400
  Tage, auch wenn jemand die eigene Telemetrie beendet oder löscht, und die
  Seite der Person sagt das. In einer kleinen Gruppe lässt sich trotzdem
  erraten, wem eine Konsole gehört. Ein Tag, den die Bridge nicht gezählt hat,
  erscheint als Lücke, nie als Null. Die Zahlen liegen in
  `statistics.sqlite3`, und die Sicherung der Bridge enthält diese Datei.
- **Spielzeit.** *Statistik › Spielzeit* zählt die gespielte Zeit nach Woche,
  Spiel und Konsole zusammen, für die Konsolen, bei denen dem Teilen und dem
  Zählen zugestimmt wurde. Eine Konsole nennt weder, wer gespielt hat, noch Tag
  oder Stunde. Ein Zeitraum besteht deshalb aus ganzen Wochen, von Montag bis
  Sonntag: die letzte oder die letzten 4 abgeschlossenen Wochen, die 12, die
  eine Konsole sendet (mit der laufenden), oder die Wochen zwischen zwei
  gewählten. Konsolen mit einem Verlauf sind weiter zurück bekannt: Die Seite
  bietet dann auch die letzten 26 und 52 Wochen an, und die letzten 12
  abgeschlossenen lassen sich mit den 12 davor vergleichen. Eine Woche, die
  eine Konsole nicht abdeckt, ist nicht bekannt: Sie wird ausgelassen und
  erscheint als Lücke, wenn keine Konsole sie abdeckt, nie als Null. Die Seite
  sagt, wie viele Konsolen ausgelassen sind und warum. Der Vergleich mit dem
  Zeitraum davor gilt denselben Konsolen, nämlich denen, die beide ganz
  abdecken. Die Filter sind die der anderen Seiten, und nur Konsolen, bei denen
  auch der Anzeige zugestimmt wurde, werden genannt. *Konsolen* zeigt die
  Spielzeit derselben Wochen als Spalte. Mehr wird nicht aufbewahrt: Wer das
  Teilen beendet, dessen Spielzeit verschwindet hier sofort.
- **Seit einer Version.** Auf jeder Seite von *Statistik* kann ein Zeitraum auch
  beginnen, als eine Version auf diesem Server eintraf: Wählen Sie eines der
  letzten 50 Spiele, Updates oder Homebrews. Das Datum ist der Moment, in dem
  die Bridge es eintreffen sah. Bei dem, was schon vorher da war, ist es das
  Datum der Datei, bei einem Homebrew der Tag der Veröffentlichung. Die Seite
  sagt, welches. Die Spielzeit beginnt dann mit der ersten ganzen Woche danach.
- **Downloads.** Eine App kann um eine weitere Zustimmung bitten: dass gelesen
  wird, was die Konsole hier heruntergeladen hat. *Spiele und Homebrew* hat dann
  eine Spalte *Heruntergeladen*, wie viele Konsolen jeden Titel im Zeitraum
  geholt haben, und ein Filter wählt die Konsolen, die ihn heruntergeladen haben
  oder nicht: in den letzten Tagen, seit dem Eintreffen der neuesten Version
  oder zwischen zwei Zeitpunkten (UTC). Dafür wird nichts weiter aufbewahrt: Es
  ist die Liste der Seite *Aktivität* der Person. Eine Konsole ohne diese
  Zustimmung wird nie ausgewählt, egal wie Sie fragen. Bevor die Bridge diese
  Liste führte oder nachdem eine Person sie gelöscht hat, weiß sie es nicht: Die
  Seite sagt das, nie „keine“. Mit `activity_days` auf 0 oder geschlossenen
  Kontoseiten wird nichts davon gefragt oder gelesen.
- **Ranglisten.** Die Apps können jedem Konto vier Spielelisten dieses Servers
  zeigen: die in den letzten 4 Wochen meistgespielten, die im Aufwind, die am
  meisten installierten und die in denselben 4 Wochen am meisten
  heruntergeladenen. Dafür braucht es eine weitere Zustimmung, um die die App
  auf der Konsole bittet: Gezählt wird nur, wer zugestimmt hat, je einmal. Eine
  Liste zeigt eine Reihenfolge, nie einen Namen, eine Zahl von Konten oder eine
  Zeit. Ein Spiel braucht 10 Konten, um hineinzukommen, und eine Liste
  mindestens 3 Spiele. *Einstellungen › Ranglisten* nimmt 1, 3, 5, 10 oder jede
  Zahl bis 1000. **Bei 1 oder 2 kann jeder erraten, wer was spielt**: nur für
  Leute, die sich kennen. Die Apps nennen jeder Person die Zahl vor der
  Zustimmung. Senken Sie sie, werden alle erneut gefragt, und niemand zählt,
  bevor er geantwortet hat; erhöhen Sie sie, wird niemand gefragt, und die
  Listen werden sofort neu gezählt. Sonst wird einmal pro Woche gezählt, damit
  niemand eine Person von Tag zu Tag verfolgen kann; wer aufhört, verschwindet
  bei der nächsten Zählung. *Statistik › Ranglisten* zeigt die Listen so, wie
  die Apps sie bekommen, und ein Administrator kann dort ein Spiel entfernen. Es
  ist von Haus aus eingeschaltet, doch ohne Zustimmung wird nichts gezählt. Die
  am meisten heruntergeladenen Spiele werden aus der *Aktivität* der Konten
  gelesen, nur bei Personen, die auch dem Lesen ihrer Downloads zugestimmt
  haben; das Spiel, ein Update oder ein DLC zählt. Diese Liste braucht 4 ganze
  Wochen: Lassen Sie `activity_days` bei mindestens 29 (Standard: 30). Sie wird
  an einem Montag gezählt und kann deshalb nach einer neuen Installation oder
  einer Änderung später kommen als die anderen; die Seite sagt, wann. In
  `[telemetry]`: `rankings`, `rankings_accounts`, `rankings_kinds`
  (`most-played`, `rising`, `most-installed`, `most-downloaded`) und
  `rankings_without` (die entfernten Spiele).
- **An ausgewählte Konsolen schreiben.** *Nachrichten › An ausgewählte Konsolen
  schreiben* geht von denselben Filtern aus und schreibt dann an die Konten der
  gefundenen Konsolen: solche mit altem System, solche ohne ein bestimmtes
  Spiel. Berücksichtigt werden nur Konsolen, für die auch dieser Verwendung
  zugestimmt wurde, und die Seite sagt, wie viele sie auslässt und warum. Eine
  Konsole wird nur genannt, wenn ihre Person auch zugestimmt hat, gesehen zu
  werden. Jedes Konto erhält die Nachricht einmal; sie sagt, dass sie nach den
  Angaben einer Konsole ausgewählt wurde, und führt zu `/account/telemetry`, wo
  die Person es beendet. *Gesendete Nachrichten* führt sie zusammen mit den
  Ankündigungen auf. `messages = false` in `[telemetry]` schaltet es aus: Die
  Apps fragen dann nicht mehr danach.
- **Auch die, die später dazukommen.** Statt einmal gesendet zu werden, kann
  eine solche Nachricht 7, 30, 60 oder 90 Tage weiterlaufen: Die Bridge prüft
  die Filter jedes Mal neu, wenn eine Konsole etwas meldet, und schreibt an die
  Konten, die ihnen nun entsprechen. Die Seite sagt vorher, wie viele sie
  sofort erhalten und wie viele andere später dazukommen könnten. Ein Konto
  erhält sie höchstens einmal, was auch immer seine Konsolen tun. *Gesendete
  Nachrichten* zeigt, was noch läuft und wie viele Konten erreicht wurden, und
  beendet es jederzeit; was gesendet wurde, bleibt. Höchstens 20 laufen
  gleichzeitig, und ein Filter zu einer Nachricht wählt nur einmal aus. Werden
  die Nachrichten oder die Telemetrie ausgeschaltet, enden alle.
- **Was sich seitdem geändert hat.** Die Filter werden mit der Nachricht
  aufbewahrt, ohne Namen, bis sie gelöscht wird (`sendings.sqlite3`, nicht in
  der Sicherung). *Gesendete Nachrichten* sagt dann, wie viele dieser Konsolen
  ihnen nicht mehr entsprechen, wie viele noch, und wie viele nicht bekannt
  sind: seit der Nachricht still oder nicht mehr geteilt. Das ist, was sich
  nach der Nachricht geändert hat, kein Beweis, dass sie der Grund ist. Es
  funktioniert, ob die Personen ihre Ansichten teilen oder nicht.
- **Download-Geschwindigkeit.** Eine App kann auch teilen, wie schnell die
  Konsole von hier herunterlädt (`transfers`): über höchstens vier Wochen die
  Zahl der Downloads ab 200 MB, ihre Geschwindigkeit, WLAN oder Kabel, den
  Speicherort und was sie gebremst hat. Nie das Spiel oder den Tag. *Aktivität
  > Netzwerk* sagt dann, ob die Konsolen, ihr Ort oder dieser Server die
  meisten bremst, und was hilft; bei weniger als drei Antworten zieht die Seite
  keinen Schluss. Die Person sieht dasselbe auf ihrer Seite. Die Seite zeigt
  auch die Entwicklung Woche für Woche: Die Bridge bewahrt die Zahl der
  Konsolen je Ursache 400 Tage auf, ohne Namen und erst ab drei Konsolen.
- **Einstellungen.** `[telemetry]` enthält `enabled`, `sections` (`system`,
  `apps`, `homebrew`, `play`, `transfers`: nach mehr fragt die Bridge nicht,
  und ein entfernter Teil wird für alle Konsolen gelöscht) und `days`
  (standardmäßig 180, 30 bis 366: so lange nach der letzten Sendung einer
  Konsole wird das Gesendete gelöscht).
- **Der Verlauf einer Konsole.** Eine Person kann in der App auch wählen, den
  Verlauf ihrer Konsole speichern zu lassen: jede Änderung an System, Spielen
  und Homebrew, datiert auf den Tag, an dem dieser Server davon erfuhr, und
  die Spielzeit pro Woche über die 12 Wochen hinaus, die eine App sendet. Sie
  sehen ihn auf der Seite der Konsole, die Person unter `/account/telemetry`.
  `history = false` bietet ihn nicht mehr an und löscht alle Verläufe.
  `history_days` ist die Aufbewahrungsdauer: standardmäßig 365, 90 bis 730,
  oder `0` für unbegrenzt; dann wird auch eine schweigende Konsole nach `days`
  nicht gelöscht. Eine kürzere Dauer löscht sofort; eine längere gilt erst,
  wenn die Person ihr zustimmt. Wird die Telemetrie ausgeschaltet, werden auch
  die Verläufe gelöscht.
- **Ausschalten.** Mit `enabled = false` wird keine Konsole gefragt und nichts
  Neues angenommen. Gespeichertes wird Ihnen nicht mehr gezeigt; seine
  Besitzer können es weiterhin löschen, und ein Administrator kann unter
  *Einstellungen › Telemetrie* alles löschen.
- **Löschen und Sicherung.** Wird ein Gerät widerrufen oder abgemeldet, wird
  gelöscht, was es gesendet hat; mit einem Konto wird alles gelöscht, was ihm
  gehört. Die Daten liegen in `telemetry.sqlite3`, und die Sicherung der
  Bridge enthält diese Datei nicht.
- **Wenn Ihr Server Personen offensteht, die Sie nicht kennen,** sind Sie für
  das verantwortlich, was er über sie speichert, und das Gesetz kann ihnen
  Rechte geben (in Europa die DSGVO). Sagen Sie ihnen, wer den Server
  betreibt, warum Sie diese Daten lesen und wie lange Sie sie behalten, und
  fragen Sie nur nach den Teilen, die Sie nutzen.

## 7. Überwachen

- `/healthz` liefert das schlechteste Ergebnis der Zustandsprüfungen, für einen
  Load Balancer oder eine Container-Prüfung.
- `/metrics` (Prometheus-Textformat) antwortet nur, wenn `metrics = true` gesetzt
  ist, und nur Adressen des lokalen Netzwerks, unabhängig von `admin_lan_only`.
- *Aktivität › Netzwerk* sagt, was die Downloads bremst: ein Shop, das Laufwerk,
  die Bridge, Ihre Verbindung oder die Konsolen ([mehr](network.md), auf
  Englisch). Die Messungen liegen in `network.sqlite3`: 48 Stunden je Konsole,
  danach nur Summen, nie ein Spiel oder eine vollständige Adresse. Die Sicherung
  enthält sie nicht. Namen für Ihre Netzwerke,
  etwa *Club* für `192.168.20.0/24`, stehen unter *Einstellungen › Netzwerke*.
- Die Konsolen, die herunterladen, teilen sich die Geschwindigkeit gerecht, ohne
  jede Einstellung und unabhängig davon, wie viele Verbindungen jede öffnet.
  *Einstellungen › Limits* begrenzt sie für alle, zu bestimmten Zeiten, für
  einen Ort, ein Konto oder eine Konsole sowie für das Lesen bei den Shops
  ([mehr](network.md#sharing-the-speed), auf Englisch).
- Wenn viele Konsolen die Leitung füllen, kommen die, deren App warten kann,
  nacheinander an die Reihe, statt dass alle langsam laden: Einige laden zügig,
  die anderen erfahren ihren Platz ([mehr](queue.md), auf Englisch). *Aktivität
  › Warteschlange* zeigt, wer herunterlädt und wer wartet; dort ändern Sie die
  Reihenfolge oder vergeben einen Fast Pass.
- `lantern-bridge status` gibt aus dem Container heraus den Fortschritt des
  Hashens und den Zustand der Quellen aus: `docker exec bridge lantern-bridge status`.
- *Diagnose* (Administrator) erzeugt einen Text zum Einfügen in eine
  Supportanfrage, ohne Passwort, Token oder Pfad, sofern Sie nicht das
  Kästchen ankreuzen. Lesen Sie ihn, bevor Sie ihn weitergeben.

### Wenn Konsolen warten

Die [Warteschlange](queue.md) (auf Englisch) braucht keine Einstellung, und es
gibt keine, solange die Bridge Platz hat. Wenn jemand sagt, es dauere lange:

- Sieh zuerst unter *Aktivität › Netzwerk* nach. Bremst ein Shop oder die
  Festplatte die Downloads, ist nicht die Warteschlange zu ändern.
- Trage unter *Einstellungen › Geschwindigkeit und Speicherplatz* ein, was deine
  Leitung senden kann (`line_mbps`): Dann weiß die Bridge besser, wann Konsolen
  warten sollen.
- *Einstellungen › Warteschlange* sagt, wie viele Konsolen sie gleichzeitig
  bedient. Eine niedrigere Mindestgeschwindigkeit lässt mehr hinein, jede
  langsamer; ein kürzerer Durchgang bringt die Schlange schneller voran, wenn
  manche Downloads sehr groß sind.
- Wer nicht warten kann, bekommt unter *Aktivität › Warteschlange* einen Fast
  Pass.
- Eine [Wartung](administration.md) friert die Schlange ein: Niemand verliert
  seinen Platz.
- In Home Assistant zählt die nächste Version der Boréale-Integration die
  wartenden Konsolen, sobald sie die Adresse der Bridge und ein Token hat. Sie
  nennt keine.

### Benachrichtigungen auf einem Telefon oder Computer

- **Wo.** *Meine Benachrichtigungen* unter Ihrem Namen in der Verwaltung und der
  Reiter *Benachrichtigungen* von `/account` für die Personen auf Ihrem Server.
  Alle wählen selbst, was ihnen mitgeteilt wird und ob es auf ihre Geräte geht
  oder auf dieser Seite bleibt. Nichts ist aktiv, bis sie es einschalten.
- **Was mitgeteilt werden kann.** Personen: eine Nachricht, die Antwort auf
  einen Spielwunsch, neue Spiele, ein neues Gerät oder ein neuer Browser im
  eigenen Konto. Administratoren, je nach Rolle: eine Quelle, die ausfällt oder
  zurückkehrt, eine volle Festplatte, eine fehlgeschlagene Sicherung, ein
  beschädigter Index, gesperrte Anmeldungen, eine neue Anmeldung, ein Gerät zum
  Koppeln, Nachrichten, Spielwünsche, Konvertierungen, eine neuere Bridge. Der
  Text auf dem Bildschirm nennt weder Personen noch Spiele; die Namen stehen 30
  Tage auf der Seite. Die Antwort auf einen Spielwunsch kann auch auf ihren
  Konsolen erscheinen, als leise Nachricht in der Lantern-App.
- **HTTPS ist nötig.** Browser nehmen Benachrichtigungen nur von einer
  `https://`-Adresse an, deren Zertifikat sie vertrauen. Bei `http://` oder einer
  IP-Adresse sagt die Seite das, statt eine Schaltfläche zu zeigen, die scheitert.
- **iPhone und iPad.** iOS 16.4 oder neuer, und nur vom Home-Bildschirm aus: in
  Safari *Teilen*, dann *Zum Home-Bildschirm*, dann die Bridge über ihr Symbol
  öffnen und die Benachrichtigungen dort einschalten. Die Seite zeigt die Schritte.
- **Ruhezeiten.** Was dann geschieht, wartet und kommt als eine einzige
  Benachrichtigung; Dringendes kann durchkommen.
- **Per E-Mail.** Ist E-Mail eingerichtet und ihre Adresse bestätigt, können die
  Personen, die Sie beherbergen, Nachrichten, Antworten und neue Spiele auch per
  E-Mail bekommen, sofort oder in einer täglichen oder wöchentlichen Übersicht.
  Jede E-Mail enthält einen Link, der sie beendet. Die E-Mail-Einstellungen
  begrenzen, wie viele pro Tag hinausgehen. Eine Adresse, die eine Nachricht
  ablehnt oder deren Empfänger eine als Spam meldet, bekommt keine mehr, bis die
  Person sie erneut bestätigt oder Sie es auf der Zugangsseite des Kontos wieder
  erlauben.
  Wenn Sie an alle oder an ausgewählte Konsolen schreiben, kreuzen Sie *Auch per
  E-Mail* an: Wer Nachrichten sofort gewählt hat, bekommt dann den Text selbst.
  Die Seite sagt vorher, wie viele das sind und wie viele Tage es dauert;
  *Gesendete Nachrichten* zeigt, wie weit der Versand ist, und beendet ihn.
- **Wenn etwas nicht stimmt.** Administratoren werden einmal benachrichtigt,
  wenn ein Problem beginnt, und einmal, wenn es vorbei ist: sofort bei einer
  fast vollen Festplatte, einer fehlgeschlagenen Sicherung oder einem
  beschädigten Index, nach zehn Minuten bei einer Quelle, die nicht antwortet.
  Ein kurzer Aussetzer meldet nichts. Für E-Mails gibt jeder Administrator unter
  *Mein Konto › Meldungen per E-Mail und RSS* eine Adresse an und tippt den
  zugesandten Code ein: Dringendes kommt dann sofort, der Rest in einer
  täglichen Übersicht; beides lässt sich unter *Bridge-Meldungen* ändern.
  Funktioniert die E-Mail selbst nicht, geht die Meldung stattdessen an die
  Geräte.
- **Was die Bridge verlässt.** Die Benachrichtigung geht verschlüsselt über den
  Push-Dienst des Browsers (Google, Mozilla, Apple oder Microsoft): Die Bridge
  muss ihn über das Internet erreichen. Die Geräte stehen in `push.sqlite3`, die
  Auswahl in `notices.sqlite3`, der Schlüssel, der die Geräte versiegelt, in
  `seal.key`. Nichts davon ist in der Sicherung: Nach einer Wiederherstellung auf
  einem anderen Rechner schalten alle ihre Benachrichtigungen wieder ein.

## 8. Wenn etwas nicht stimmt

| Was Sie sehen | Zuerst prüfen |
|---|---|
| Die Seiten öffnen sich nicht | `/healthz`, dann das Log des Containers; den Port in `ports:` und das Ziel des Proxys |
| Clients finden die Bridge nicht | Den Abschnitt zur Ankündigung oben: zuerst die Adresse eintippen |
| Ein Gerät lässt sich nicht koppeln | Seine Einladung ist abgelaufen oder verbraucht; mit `invite` eine neue erstellen |
| Ein Titel fehlt | Seine Quelle unter *Quellen*, dann `rehash --title <id>` |
| Eine Quelle ist rot | Abschnitt 4: die Quelle selbst, dann ihre Anmeldung oder Einbindung |
| Der Index ist beschädigt | Abschnitt 3: die Datei `.corrupt-*` behalten, neu starten |
| Die Seiten melden von außen „verboten“ | `admin_lan_only`, `admin_allow` und `trusted_proxies` |
| Warnung zu wenig Speicherplatz | Das Zustands-Volume freiräumen oder `low_disk_mb` nur bewusst erhöhen |

Wenn Sie ein Problem melden, verwenden Sie *Diagnose* und lassen Sie weg, was Sie
nicht teilen möchten. Sicherheitsprobleme gehören in den privaten Meldeweg aus
[SECURITY.md](../SECURITY.md), nicht in ein öffentliches Ticket.
