# Gestire il bridge

Questa pagina è rivolta a chi tiene in funzione un bridge: un'installazione
rafforzata, il container, backup e ripristino, l'indice, le sorgenti che smettono
di rispondere, gli aggiornamenti, l'accesso alle pagine di amministrazione e le
prime cose da controllare quando qualcosa non va. Il README dice che cosa fa
ogni pagina; questa pagina dice come far funzionare il bridge senza sorprese. Le
impostazioni sono in `config.toml`, nella cartella di configurazione (`/config`
nel container). Ogni esempio qui sotto è un valore predefinito rafforzato:
allentalo solo di proposito.

Non è ancora stata pubblicata alcuna versione. Il bridge si esegue con
l'immagine di sviluppo, `ghcr.io/boreale-labs/lantern-bridge:dev`, che segue
ogni modifica e può non funzionare, o da un checkout (vedi il README).

*La versione di riferimento è quella inglese: [operations.md](operations.md).*

## 1. Installazione rafforzata

- **Eseguilo come utente senza privilegi.** L'immagine gira con uid e gid
  `10001`. La cartella di configurazione deve essere scrivibile da
  quell'utente, e non serve che lo sia nient'altro:
  ```sh
  mkdir -p config && sudo chown 10001:10001 config && chmod 0700 config
  ```
- **Monta le librerie in sola lettura.** Una cartella che leggi soltanto resta
  `:ro`; gli hash vengono calcolati sul posto. Apri una cartella alle modifiche
  (`writable = true`) solo se vuoi che le pagine eliminino o convertano file.
- **Blinda il container.** Il bridge non scrive altrove che in `/config`:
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
- **Tienilo privato per impostazione predefinita.** Lascia `public = false`
  (il valore predefinito): ogni percorso della libreria richiede allora un
  dispositivo abbinato. Abbina i dispositivi con
  `docker exec <container> lantern-bridge invite` e approvali dalle pagine.
  `public = true` è solo per una rete di cui ti fidi.
- **Metti HTTPS davanti.** Servi le pagine e la libreria attraverso un reverse
  proxy che termina il TLS. Poi, in `config.toml`:
  ```toml
  trusted_proxies = ["172.17.0.0/16"]   # the addresses the proxy connects from
  admin_hosts = ["bridge.example.org"]  # the name the proxy forwards
  announce_port = 443                   # the port clients use (the proxy's)
  ```
  Trova nel log del bridge l'indirizzo reale del proxy prima di considerarlo
  attendibile. Solo gli indirizzi in `trusted_proxies` possono impostare
  `X-Forwarded-For` o `X-Forwarded-Proto`; fai in modo che il bridge sia
  raggiungibile solo tramite il proxy e che il proxy rimuova quelle intestazioni
  dalle richieste dei client.
- **Senza certificato, solo sulla tua rete.** *Impostazioni › Accesso › Accetta le
  console senza HTTPS sulla rete locale* (`plain_http = true` in
  `config.toml`, disattivato per impostazione predefinita) permette a un'app che
  lo offre di raggiungere il bridge in `http://`, dopo aver avvisato la persona.
  Chiunque sia su quella rete può leggere ciò che passa e cambiare ciò che una
  console scarica e installa. Una richiesta da Internet viene rifiutata (403
  `https_required`), così come una inoltrata da un proxy che `trusted_proxies`
  non nomina: il proxy deve comparire lì e inviare `X-Forwarded-For` e
  `X-Forwarded-Proto`. La pagina iniziale e quella di Stato indicano la riga da
  aggiungere quando una richiesta viene rifiutata. Un bridge senza indirizzo
  `https://` non si annuncia sulla rete.
- **Restringi le pagine di amministrazione.** `admin_lan_only = true` (il valore
  predefinito) le limita agli indirizzi privati. Aggiungi
  `admin_allow = ["192.168.1.0/24"]` per indicare le reti che usi. Il proxy
  userland di Docker può far apparire ogni richiesta come proveniente dal
  gateway, e in tal caso `admin_allow` non protegge nulla; la difesa diventa
  allora la password, quindi usane una robusta.
- **Tieni i segreti nell'ambiente.** Una password, un token o un client secret
  viene letto da una variabile indicata nelle impostazioni (`password_env`,
  `secret_env`), mai scritto in `config.toml`. Passa le variabili con
  `docker run --env-file` o con l'archivio dei segreti del tuo orchestratore, e
  tieni il file fuori dal backup e da Git.
- **Lascia disattivato ciò che non usi.** Le metriche (`metrics = false`),
  l'annuncio (`announce`), il controllo degli aggiornamenti (`update_check`) e
  Atlas (`atlas`) sono configurabili. Atlas è attivo per impostazione predefinita
  ed esegue un `GET` al giorno verso `raw.githubusercontent.com`; imposta
  `atlas = false` se il bridge non deve contattare nulla al di fuori delle tue
  sorgenti. *Impostazioni › Giochi › Schede dei giochi* lo rilegge subito.
  Il bridge legge anche, una volta al giorno, l'elenco di homebrew di Bivouac:
  *Disattivare* in *Homebrew* lo ferma.
  Le schermate e la descrizione dell'eShop (`nlib`) sono disattivate per impostazione
  predefinita: attivate, il bridge chiede a `api.nlib.cc` di ogni gioco Switch che nessuna
  sorgente descrive, uno alla volta.

### L'annuncio dietro Docker

Il bridge si annuncia tramite DNS multicast (`_lantern._tcp`) e risponde a un
datagramma UDP sulla porta 47115. La rete bridge predefinita di Docker
trattiene entrambi dentro il container, quindi i client sulla LAN non lo
troveranno. Due soluzioni:

1. **Digita l'indirizzo.** Lascia l'annuncio attivo o disattivato come
   preferisci, e fornisci ai client `https://bridge.example.org`. È la scelta
   rafforzata: non si deve pubblicare nulla sulla LAN.
2. **Pubblicalo dall'Avahi dell'host.** Lascia il bridge sulla rete predefinita
   e fai annunciare il servizio all'host. Crea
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
   Compila i tre valori TXT con quelli annunciati dal bridge (esegui
   `avahi-browse -rt _lantern._tcp` da un'altra macchina della LAN dopo un primo
   avvio con `network_mode: host`, e copiali), poi
   `systemctl restart avahi-daemon`. Il file è statico: se l'uid del bridge
   cambia, aggiornalo. Verifica il risultato con `avahi-browse` prima di farci
   affidamento.

Non usare `network_mode: host` per il bridge stesso solo per ottenere
l'annuncio: elimina l'isolamento di rete su cui si basa la blindatura descritta
sopra.

### La cartella di arrivo

Facoltativa, disattivata per impostazione predefinita. Metti in una cartella le copie delle tue cartucce e dei tuoi giochi: il ponte le controlla, dà loro un nome e le sistema in una cartella della libreria, e mette da parte ciò che non può sistemare. Nulla viene cancellato né sovrascritto.

- Monta la cartella di arrivo e la cartella della libreria sotto **un'unica** cartella principale, entrambe scrivibili dall'utente del ponte (uid `10001` nell'immagine). Con due montaggi, ogni file viene copiato invece di essere rinominato:

  ```yaml
  volumes:
    - ./config:/config
    - /srv/lantern:/data   # /data/arrival, /data/games
  ```
- Consenti la modifica dei file in quella sorgente (*Sorgenti*), poi attiva la cartella in *Impostazioni › Giochi › Cartella di arrivo*. *Libreria › Arrivi* mostra ciò che è in attesa, ciò che è stato sistemato e ciò che è stato messo da parte.

[Tutto sulla cartella di arrivo](sources.md#the-arrival-folder) (in inglese).

## 2. Backup e ripristino

Esegui il backup delle impostazioni, dell'indice (con gli hash già calcolati) e
della cronologia delle attività. Gli abbinamenti non sono nel backup, quindi
dopo un ripristino i dispositivi vanno abbinati di nuovo.
Il logo scelto dalle pagine viene salvato con le impostazioni.

- **Dalle pagine:** *Impostazioni › Backup* scarica uno zip (ruolo
  proprietario).
- **Dalla riga di comando, mentre il bridge è in funzione.** L'archivio finisce
  nella cartella di configurazione (`./config` sull'host), quindi spostalo
  subito altrove. Non contiene segreti: le password restano nell'ambiente.
  ```sh
  docker exec bridge lantern-bridge backup -o /config/backup-$(date +%F).zip
  mv config/backup-*.zip /srv/backups/
  ```
- **Pianificalo** in `config.toml`, oppure in *Impostazioni › Backup
  pianificato*. È disattivato per impostazione predefinita, perché scrive su
  disco:
  ```toml
  [backup]
  enabled = true
  every = "daily"       # or "weekly" (Mondays)
  hour = 3              # local time of the machine, 0 to 23
  keep = 7              # archives kept, 1 to 365
  directory = "backups" # optional; relative to the settings' folder (/config in the container)
  ```
  All'ora stabilita, il bridge scrive
  `lantern-bridge-backup-YYYYMMDD-HHMMSS.zip` (prima come file nascosto
  `.partial`) e lo rilegge come farebbe un ripristino: manifesto e `schema`,
  impostazioni, integrità dello zip e `PRAGMA integrity_check` su ogni database.
  Viene conservato solo un archivio valido, e solo allora vengono eliminati i
  più vecchi oltre `keep`; nient'altro nella cartella viene toccato. Un bridge
  che era spento all'ora stabilita esegue il backup mancato quando si avvia. Un
  errore viene ritentato un'ora dopo e compare come riga `backup_failed` nella
  cronologia, come avviso `backup` in `/healthz` e come voce in *Home*. In
  un container, gli archivi si trovano in `./config/backups` sull'host: copiali
  fuori dalla macchina (per esempio con un job cron che li sposta in
  `/srv/backups`).
- **Ripristino:** ferma il bridge, poi ripristina l'archivio nel volume di
  configurazione:
  ```sh
  docker stop bridge
  docker run --rm -v ./config:/config lantern-bridge restore /config/backup-2026-12-20.zip
  docker start bridge
  ```
  Il ripristino rifiuta un archivio con uno schema più recente. Conserva ciò che
  sostituisce accanto a ogni file come `<name>.before-restore`: una volta che il
  bridge funziona correttamente, rimuovi quei file da `/config`.
- **Prova un ripristino** su un'altra cartella almeno una volta a trimestre:
  ripristina in una cartella `config` vuota, avvia lì il bridge e controlla la
  libreria e le impostazioni. Un backup che non hai mai ripristinato è
  un'incognita.

### Copia completa, con gli account e gli abbinamenti

Lo zip qui sopra non contiene né gli account né gli abbinamenti. Una copia
completa contiene tutto ciò che nient'altro restituisce, e tutto ciò che questa
guida dice «non nel backup»: account, abbinamenti, token, messaggi, richieste,
salvataggi, telemetria, i segreti sigillati con la loro chiave. Dopo un disco
perso, il bridge torna su un'altra macchina e nessuna console si abbina di nuovo.

- **Crea la tua chiave di recupero** in *Impostazioni › Backup*, oppure con
  `docker exec bridge lantern-bridge recovery-key`. Viene mostrata una sola volta
  e il bridge ne conserva solo la metà pubblica. **Senza questa chiave nessuno può
  leggere le copie, nemmeno tu:** mettila in un gestore di password o su carta,
  lontano dalla macchina.
- **Da quel momento la pianificazione qui sopra scrive copie complete**, chiamate
  `lantern-bridge-backup-YYYYMMDD-HHMMSS.age` (formato
  [age](https://age-encryption.org/v1)). Ognuna viene ripristinata in una cartella
  provvisoria prima di essere tenuta. La cartella riceve anche
  `lantern-bridge-access.age`, riscritto entro un minuto da un cambio di accesso:
  portalo con le copie.
- **Provala con la tua chiave** di tanto in tanto: *Prova un ripristino con la mia
  chiave* nella stessa pagina, oppure `lantern-bridge restore --check FILE`. Non
  cambia nulla.
- **Su un'altra macchina:** ferma prima il vecchio bridge, metti la copia e
  `lantern-bridge-access.age` nella nuova cartella `config`, poi:
  ```sh
  docker run --rm -it -v ./config:/config lantern-bridge restore /config/FILE.age
  ```
  Chiede la chiave (`--key-file` la legge da un file). Rifiuta finché il vecchio
  bridge risponde ancora, e un bridge che incontra più tardi il suo gemello lo
  dice in *Home* e in `/healthz`.
- **Dopo:** niente di ciò che attendeva di partire (e-mail, webhook, messaggi
  programmati) riparte. Con `lantern-bridge-access.age`, ciò che è stato revocato
  dopo la copia resta revocato. Senza, il bridge non può saperlo: chiude i vecchi
  inviti, e *Home* ti chiede di controllare gli account, le console e i token.
- **Non contiene:** i giochi, `prod.keys`, il certificato del tuo reverse proxy, le
  variabili d'ambiente e ciò che il bridge riscarica o misura di nuovo.

**Fuori dalla macchina.** *Impostazioni › Backup › Una copia fuori da questa macchina* invia ogni copia completa anche a S3, WebDAV (Nextcloud) o SFTP, sigillata, e la rilegge. Su una nuova macchina, `lantern-bridge restore --from <indirizzo>` la recupera: vedi [la documentazione](administration.md#a-copy-off-this-machine) (in inglese).

## 3. Integrità dell'indice

L'indice (`index.sqlite3`) contiene gli hash; ricalcolarli per una libreria
grande richiede ore. Il bridge lo controlla all'avvio e poi una volta al giorno
con il `quick_check` di SQLite e le regole che le sue righe devono rispettare.

- Un **file danneggiato all'avvio** viene messo da parte come
  `index.sqlite3.corrupt-<date>` e ricostruito dalle sorgenti. Non si perde
  nulla, ma la scansione successiva ricalcola gli hash. Conserva il file
  `.corrupt-*` per qualche giorno in caso di bisogno, poi eliminalo.
- Un **danno rilevato mentre il bridge è in funzione** fa fallire il controllo
  di integrità (lo segnalano `/healthz` e *Home*). Ferma il bridge, esegui
  il backup della cartella di configurazione, poi riavvialo: il controllo
  all'avvio mette da parte il file danneggiato.
- Dopo un ripristino o una ricostruzione, `lantern-bridge status` mostra
  l'avanzamento del calcolo degli hash e `lantern-bridge rehash` li ricalcola,
  per tutti i titoli o per uno solo (`rehash --title <id>`).
- **I file riletti una volta.** Con l'hash di ogni nuovo file, il bridge calcola
  anche quelli delle sue parti da 4 MiB, così un'app può verificare un download
  mentre arriva. I file con un hash più vecchio vengono riletti una volta, da
  soli: lentamente, ancora più lentamente durante un download, e mai in un
  negozio né in una cartella lenta. Dopo un riavvio si riprende dal file
  successivo. *Diagnostica* dice quanto manca.

## 4. Sorgenti che smettono di rispondere

Una sorgente viene controllata a ogni scansione: una cartella deve esistere, uno
shop deve rispondere con il suo elenco (letto circa ogni cinque minuti) e un
AeroFoil deve accettare il suo accesso. Una sorgente che tace compare in quattro
punti, quindi non devi tenere d'occhio le pagine:

- *Home* e i pallini del menu (rossi se c'è un guasto, ambra se merita
  un'occhiata);
- il controllo di integrità (`/healthz` e `lantern-bridge status`);
- le notifiche, se hai impostato un indirizzo nelle *Impostazioni* (`notify`):
  un breve messaggio quando una sorgente smette di rispondere e un altro quando
  torna;
- MQTT, se configurato: il topic `problems` conta i controlli che non sono a
  posto e `state` elenca ogni sorgente come attiva o non attiva.

Che cosa fare: controlla prima la sorgente stessa (il disco è montato, lo shop
risponde dall'host del bridge, l'accesso ad AeroFoil funziona ancora), poi
guarda nella voce della sorgente in *Sorgenti* il suo ultimo errore. Una
sorgente che non usi più può essere rimossa da lì.

Viene controllato anche lo spazio libero sul volume di stato: il controllo di
integrità avvisa sotto `low_disk_mb` (500 MiB per impostazione predefinita) e
fallisce sotto i 20 MiB. Una cartella piena di giochi non è un guasto; il suo
spazio viene mostrato, non giudicato.

### Un negozio con certificato autofirmato

Quando nessuna autorità nota al bridge garantisce il certificato di un negozio
`https://` (spesso il caso di un Ownfoil in casa), il bridge non legge il
negozio e non gli invia nulla, nemmeno le credenziali. *Sorgenti* mostra allora
l'impronta della chiave del negozio e tre scelte:

- **Accetta per questa volta**: il bridge accetta questa chiave fino al suo
  riavvio.
- **Fissa questa chiave**: il bridge la accetta sempre (`pin_spki` nella
  configurazione).
- **Rifiuta**: il bridge non invia nulla a questo negozio e non chiede più
  (`refuse_spki`). Finché non scegli, non viene comunque inviato nulla.

Qualcuno tra il bridge e il negozio darebbe esattamente lo stesso risultato:
confronta l'impronta prima di accettarla. Sulla macchina del negozio, questo
comando la mostra:

```sh
openssl x509 -in cert.pem -noout -pubkey | openssl pkey -pubin -outform der | openssl sha256
```

Una volta accettata una chiave, il bridge accetta solo quella. Se il negozio ne
presenta un'altra, il bridge smette di leggerlo e te lo chiede di nuovo; un
certificato rinnovato con la stessa chiave resta accettato. Ogni scelta si può
cambiare nella stessa pagina. Un negozio con un certificato riconosciuto
funziona come prima, senza nulla da decidere. Queste regole sono proprie del
bridge; la specifica Lantern non ne tratta.

### I giochi degli shop, conservati sul bridge

Un gioco che una console prende da uno shop viene letto lì una sola volta. Ogni
parte che arriva viene verificata, conservata sul disco del bridge e inviata da
lì a tutte le console che la chiedono, anche mentre il resto sta ancora
arrivando. Un gioco conservato resta disponibile quando il suo shop è spento. I
file delle cartelle non vengono mai copiati.

- **Spazio.** Un quinto di ciò che è libero sul disco, a meno che non si indichi
  una dimensione in *Impostazioni › Giochi conservati*. Un decimo del disco
  resta sempre libero, qualunque sia la dimensione indicata.
- **Quando non c'è più spazio.** Escono per primi i giochi chiesti di recente da
  meno console, mai uno in corso di download. Un gioco meno richiesto di tutti
  quelli conservati viene trasmesso senza essere conservato.
- **Sempre qui.** Si può fissare un gioco nella sua pagina della *Libreria*: il
  gioco, il suo ultimo aggiornamento e i suoi DLC si leggono prima che qualcuno
  li chieda e non lasciano mai il posto ad altri. *Libreria › Giochi conservati*
  dice che cosa c'è qui, e perché.
- **Nuovi aggiornamenti.** L'aggiornamento di un gioco che tre o più console
  possiedono si legge qui di notte, tra l'1 e le 7, così nessuno aspetta lo
  shop. Altre ore si indicano con `ahead_from` e `ahead_to` (la stessa due
  volte: in qualsiasi momento), oppure `ahead = false`.
- **Una cartella lenta.** Una cartella su un NAS con una rete lenta può essere
  trattata come uno shop: *Questa cartella è lenta* in *Sorgenti*, o
  `slow = true` nel suo `[[sources]]`.
- **Dove.** In `cache/`, nella cartella di stato. Se molte console scaricano da
  questo server, meglio una cartella su un disco veloce (in un container, va
  prima montata) che una condivisione di rete.
- **Backup.** I giochi conservati non ci sono: gli shop li hanno ancora. Se si
  copia a mano la cartella di stato, si può lasciare fuori `cache/`.

```toml
[cache]
enabled = true
gib = 0                      # 0: un quinto di ciò che è libero
ahead = true                 # i nuovi aggiornamenti, prima che qualcuno li chieda
ahead_from = 1               # tra queste ore
ahead_to = 7
directory = "/data/games"    # facoltativo
```

Disattivarlo, o scegliere un'altra cartella, elimina ciò che era conservato.

### Un server RomM

Se il bridge può montare la libreria di RomM in sola lettura, aggiungi la sua
`roms/switch` come cartella: è il modo più veloce e funziona anche con RomM
spento. Altrimenti aggiungi RomM stesso (5.3 o successivo):

1. In RomM, crea un utente per il bridge, senza il ruolo di amministratore, e
   un token API per lui con due soli permessi: `roms.read` e `platforms.read`.
2. Metti il token in una variabile d'ambiente del bridge e indica il nome di
   quella variabile in *Sorgenti* (`token_env`). Il token stesso non viene
   scritto né nella configurazione né in un log.

La prima lettura fa passare una volta tutta la libreria Switch attraverso il
bridge, alla velocità `remote_rate`, per calcolare gli hash, e RomM annota ogni
file come un download nel proprio log. Con RomM spento, le altre sorgenti
continuano come sempre e i suoi giochi tornano scaricabili quando riprende. I
pacchetti divisi in parti, gli archivi e gli homebrew vengono lasciati fuori:
*File ignorati* dice perché per ciascuno. Un `.nup` viene servito come da una
cartella, appena il bridge ne ha letto l'intestazione.

Un gioco senza id del titolo nel nome viene riconosciuto dall'intestazione del
suo pacchetto, che il bridge legge con poche piccole richieste (RomM annota
ognuna come un download). Vale per qualsiasi negozio e non serve alcuna chiave.
Una copia di cartuccia (XCI) e un pacchetto senza ticket di solito non dicono
di che gioco si tratta: aggiungi `[id del titolo]` al loro nome. Oppure, come
amministratore, premi *Scegli il gioco* in *Libreria › File ignorati*: cercalo
per nome o scrivi il suo id, e indica se il file è il gioco, un aggiornamento o
un DLC. Il file non viene modificato. La scelta vale finché non la rimuovi o il
file non viene sostituito, non viene usata se il file risulta indicare un altro
gioco, ed è nel backup.

Il bridge prende anche ciò che hai scelto in RomM per ogni gioco: nome, testo,
generi, editore, data, copertina, schermate e classificazione per età. Questi
dati vengono prima di quelli di Atlas; quando più sorgenti descrivono un gioco,
ogni campo viene dalla prima che lo ha, nell'ordine di *Sorgenti*. Un nome che
RomM ha solo letto dal file non viene preso, e una classificazione per età conta
solo se RomM nomina l'ente che l'ha data. Le immagini passano dal bridge e il
token non arriva mai a una console o a un telefono.

Se la cartella di RomM è già una sorgente, aggiungi anche RomM e seleziona
*Prendere solo le schede e le copertine* (`files = false`): i file si leggono
allora sul disco e a RomM si chiedono solo le schede. Un pulsante in *Sorgenti*
permette di passare dall'uno all'altro in seguito.

### Un altro bridge, o un server Lantern

Il tuo bridge può mostrare i giochi di un altro: quello di un familiare, o il
tuo in un altro posto. In *Sorgenti*, scegli *Un altro bridge, o un server
Lantern*, dai il suo indirizzo `https://` e premi *Aggiungi*. La pagina mostra
un codice: chi gestisce l'altro server lo approva in *Abbinamenti*, per
l'account che preferisce. Con un invito, incolla invece il suo link: non c'è
nulla da approvare.

Il tuo bridge ha allora i diritti di quell'account e nessun altro: un limite di
età, una sospensione o un gioco nascosto lì valgono anche qui, e quando
l'accesso viene tolto i suoi giochi lasciano subito la tua libreria. Se l'altro
server è solo spento, i suoi giochi restano in elenco, e quelli conservati qui
continuano a essere inviati.

Un gioco passa per un solo bridge: quelli che l'altro prende da un altro server
ancora vengono lasciati fuori, quindi due bridge possono leggersi a vicenda. Un
bridge aperto a tutti (`public`) non ne legge altri. L'accesso è sigillato in
`links.json`, accanto alle impostazioni. La copia completa lo contiene, lo zip
no: dopo il ripristino di uno zip, connetti di nuovo.

Se quel bridge è di qualcun altro, dillo quando lo aggiungi: nessuno vede i
suoi giochi finché non scegli chi. La pagina *Bridge collegati* dice, per ogni
bridge, che cosa gli dai, che cosa ricevi e chi lo vede, e chiude il
collegamento. [Come funzionano i bridge collegati](linked-bridges.md) (in
inglese).

Un altro bridge può anche essere il **mirror** del tuo, o il tuo il suo:
conserva copie dei giochi che le console chiedono di più e li dà lui stesso.
Sulla scheda della sorgente, *Servi i suoi file come mirror*; sul bridge a cui
appartengono i giochi, *Sorgenti › Mirror*, poi *Accetta*. Una macchina può
anche fare solo questo. Accetta solo una macchina di cui ti fidi: conserva
giochi interi. [Come funzionano i mirror](mirrors.md) (in inglese).

Quando il tuo bridge è fermo, una console continua a prendere i suoi giochi dai
tuoi mirror, con un **lasciapassare** ricevuto all'ultima visita, valido 7
giorni. Non si può richiamare: una console che revochi può continuare fino alla
fine del suo, presso un mirror che non raggiunge il tuo bridge. Il numero di
giorni è in *Impostazioni › Quando questo bridge è fermo*. Dopo un ripristino,
i lasciapassare dati prima non valgono più nulla. [Cosa trovano ancora le
console](mirrors.md#while-your-bridge-is-down) (in inglese).

Due bridge possono anche **sostituirsi** a vicenda: ognuno lascia presso
l'altro una copia sigillata di sé, e il giorno in cui una macchina si guasta,
l'altra riavvia il suo bridge, con gli stessi account e le stesse console.
Scegli che cosa lasciare in *Sorgenti › Riserva*, e fallo accettare là. Nessuno
subentra da solo: serve la tua chiave di recupero (sezione 2). [Come funziona
la riserva](standby.md) (in inglese).

### Homebrew da Bivouac e da altre sorgenti

*Homebrew* legge una volta al giorno
[Bivouac](https://boreale-labs.github.io/Bivouac/), un elenco pubblico di
homebrew. Nulla arriva alle console prima che tu lo scelga: *Scegli homebrew*
mostra ciascuno con prima i rischi noti, poi il livello, che cosa gli serve e
che cosa usare al suo posto quando l'autore ha smesso. Quello che può
danneggiare una console o aprirla ad altri viene proposto solo dopo che hai
spuntato di averne letto il motivo.

Il bridge prende ogni file una sola volta dal suo autore, ne controlla la
dimensione e lo SHA-256, lo conserva e lo serve a tutte le console dal proprio
disco. Un file che non è quello descritto non viene servito. Se più tardi si
viene a sapere di un rischio grave, l'homebrew viene ritirato dalle console e
*Home* lo dice: decidi tu.

*Che cosa propone da sola* può proporre tutto da un livello in su; quelli con
un rischio noto restano fuori, salvo che tu dica altrimenti. *Disattivare*
ferma la lettura e conserva le tue scelte.

*Aggiungi una sorgente* accetta l'indirizzo di qualsiasi altra sorgente nello
stesso formato aperto. La pagina mostra prima il nome e l'host: ne risponde
solo chi la pubblica. Un indirizzo della tua rete viene rifiutato, a meno che
tu dica che è tuo. Alcuni homebrew si installano a mano, perché i loro file
vanno dove un server non può scrivere: lo dice la loro pagina. Le tue scelte
sono in `homebrew-choices.json`, contenuto in entrambi i backup.

## 5. Aggiornamenti

Non è ancora stata pubblicata alcuna versione, quindi un aggiornamento è
un'immagine di sviluppo più recente:

1. Esegui il backup (sezione 2).
2. Scaricala: `docker compose pull`.
3. Riavvia: `docker compose up -d`.

`dev` avanza a ogni modifica. Per scegliere quando aggiornare, o tornare
indietro se un'immagine non funziona, indica l'immagine di un commit,
`ghcr.io/boreale-labs/lantern-bridge:sha-<commit>` (i primi sette caratteri);
viene conservata per 30 giorni. Da un checkout, esegui invece
`git pull && git submodule update --init --recursive` e riavvia.

Le impostazioni salvate dalle pagine si applicano senza riavvio. Solo
l'indirizzo e la porta su cui il server è in ascolto (`--host`, `--port`) ne
richiedono uno. Prima di un aggiornamento, conserva un backup che puoi
ripristinare: un ripristino rifiuta un archivio con uno schema più recente,
quindi tornare a una versione precedente significa ripristinare un archivio
creato da quella versione.

Il bridge controlla su GitHub una volta al giorno se esiste una versione più
recente e lo segnala in *Home* (`update_check = false` disattiva il
controllo). Non scarica nulla.

### Mentre lavori sul server

Per cambiare un disco o spostare i giochi, metti il bridge in manutenzione invece
di fermarlo. Le console vengono avvisate, conservano la loro libreria, lasciano in
attesa i download e poi riprendono da sole, poche alla volta.

Iniziala, prevedila o terminala nella pagina *Stato e log › Manutenzione*:
quanto dura, qualche parola per i giocatori e quante console stanno scaricando.
Finché dura, ogni pagina lo dice in alto. Il comando fa lo stesso:

```sh
docker exec bridge lantern-bridge maintenance on --for 2h --text "Di ritorno alle 23"
docker exec bridge lantern-bridge maintenance on --at 21:00 --until 23:00
docker exec bridge lantern-bridge maintenance status
docker exec bridge lantern-bridge maintenance off
```

- Ciò che era in download continua per 15 minuti (`--grace`), poi attende.
- La manutenzione finisce da sola all'ora che indichi, tranne con `--stay`. Senza
  una fine, termina dopo 24 ore. Un riavvio non cambia nulla.
- Le pagine, `/healthz` e l'API restano aperte, e una console il cui account ha il
  permesso `admin` legge ancora la libreria.
- Una sorgente che nel frattempo non risponde non crea incidenti e non invia avvisi
  prima della fine. Un disco pieno o guasto viene comunque segnalato subito.
- Chi l'ha scelto in *Le mie notifiche* viene avvisato un giorno prima (`--warn 1h`,
  `--warn never`), di nuovo se l'orario cambia, e alla fine se la sua console ha
  dovuto aspettare.
- Se puoi, lascia acceso il bridge: una console che non trova nulla non può sapere
  perché.

## 6. Accesso alle pagine di amministrazione

Il primo avvio scrive nel log un **codice di configurazione** monouso (cerca
`setup code`). Inseriscilo insieme al nome e a una password robusta per il
proprietario. `/admin/start` accompagna un bridge vuoto attraverso la sua prima
sorgente, la sua prima lettura e il suo primo abbinamento. Prima chiede a cosa serve il bridge, e a un bridge senza giochi non viene chiesta alcuna sorgente. Poi:

- **Ruoli.** Sola lettura vede *Home*, la libreria e le attività; gestore
  aggiunge la cronologia, i dispositivi e gli account; amministratore aggiunge
  le sorgenti, le impostazioni, i log e la pagina sviluppatore; proprietario
  aggiunge la creazione e l'assegnazione dei ruoli, il backup e l'esportazione e
  importazione delle impostazioni. Assegna a ciascun account il ruolo più basso
  che gli serve e togli il ruolo a chi non ne ha più bisogno. Il proprietario
  può anche creare altri ruoli con i permessi scelti (*Impostazioni › Ruoli*) e
  darli agli account o ai gruppi di un accesso unico; nessuno concede un diritto
  che non ha.
- **Sessioni.** *Impostazioni › Sessioni* elenca chi ha effettuato l'accesso e da
  dove. Termina una sessione che non riconosci; una sessione termina da sola
  dopo 30 minuti di inattività (8 ore al massimo).
- **Limiti di accesso.** Cinque password errate in cinque minuti da un
  indirizzo, o trenta in quindici minuti per un nome, bloccano per un po' gli
  ulteriori tentativi; la cronologia registra il blocco senza l'indirizzo.
- **Verifica in due passaggi.** Ognuno può attivarla per sé, in *Il mio account*
  o *Sicurezza*: dopo la password, le pagine chiedono un codice di sei cifre di
  un'app di autenticazione o di un gestore di password come 1Password. Dieci
  codici di recupero, mostrati una volta, sostituiscono un telefono perso.
  *Impostazioni › Verifica in due passaggi* la rende obbligatoria per gli
  account con un ruolo, o per tutti, dopo i giorni indicati (`[two_factor]`). Le
  console e i token dell'API non sono interessati. Una modifica importante
  (ruoli, accesso, token, backup) chiede di nuovo la password o il codice dieci
  minuti dopo l'accesso. Per chi ha perso tutto, un amministratore reimposta
  l'account nella sua scheda *Accesso* (qualcuno che non abbia meno diritti di
  quell'account, quando ha un ruolo); dalla macchina, `lantern-bridge account
  reset-two-factor <nome>`. L'orologio della macchina deve essere giusto. I
  segreti sono sigillati con `seal.key`, accanto alle impostazioni e in nessun
  backup; `LANTERN_BRIDGE_SEAL_KEY` indica un altro file (32 byte casuali in
  base64) per tenere la chiave altrove. Senza di essa i codici non funzionano
  più, quelli di recupero sì.
- **Passkey.** Nelle stesse pagine ognuno può aggiungere delle passkey: fanno
  accedere con l'impronta, il volto o un PIN, senza password né codice, e un
  gestore di password come 1Password le conserva su tutti i dispositivi. Le
  pagine richiedono un indirizzo https con un nome e un certificato che il
  browser accetta senza avvisi: un indirizzo IP o il semplice http non
  bastano. Una passkey appartiene a quel nome: se il server cambia nome,
  accedi con la password e aggiungine una nuova. Dietro un proxy, imposta
  `trusted_proxies`, così il server conosce il nome aperto. I comandi qui
  sopra e la reimpostazione dalle pagine rimuovono anche le passkey.
- **Accesso tramite un provider.** Con un proxy di autenticazione, imposta
  `[sign_in.proxy]` e `trusted_proxies` (senza, la modalità si rifiuta di
  avviarsi). Con OpenID Connect, imposta `[sign_in.oidc]` con `issuer`,
  `client_id`, `secret_env` e `public_url`; l'indirizzo di reindirizzamento del
  provider è `<public_url>/admin/login/oidc/callback`. Associa i gruppi del
  provider ai ruoli in `[sign_in.roles]` e imposta `local = false` quando ogni
  persona accede dall'esterno, così non viene proposto alcun modulo con
  password. Chi arriva da fuori entra con il ruolo dei suoi gruppi; *Il mio
  account* permette di creare il proprio account, legato a ciò che il provider o
  il proxy dice di quella persona e mai a un nome, e un account esistente si
  collega dalla sua pagina *Sicurezza*.
- **La cronologia** registra le modifiche (chi, che cosa, quando) senza
  percorsi né segreti. Esportala dalle pagine (`/admin/activity/export`)
  quando devi conservarla. È nella pagina *Attività*, sotto ciò che è in
  corso, e sei filtri lo ordinano: file, console, account, messaggi, accessi,
  bridge. La scheda *Traffico* mostra le velocità, le macchine e gli ultimi
  giorni.

### Invitare qualcuno

- **Un solo modulo.** *Account › Invita qualcuno* chiede un nome e che cosa può
  fare la persona, e crea insieme l'account e il suo invito. Per chi ha già un
  account, usa *Aggiungi una console* nella sua pagina: la console riceve i
  permessi di quell'account.
- **Che cosa dare.** La pagina mostra poi l'indirizzo del server, un codice e
  un codice QR che apre entrambi su un telefono. Un invito vale per una console
  e sette giorni, salvo modifiche in *Opzioni*. Chi ha il codice può usarlo:
  dallo solo a quella persona; *Revoca questo invito* lo ferma subito.
- **L'indirizzo è quello con cui hai aperto le pagine.** Aprile all'indirizzo
  usato dalle console, non a `localhost`: la pagina lo dice quando non ha un
  indirizzo da dare.
- **Segue la console.** Lascia la pagina aperta: dice quando la console si è
  abbinata.

### Le pagine degli account

- **Aprire un account alla sua persona.** Nella scheda *Accesso* della pagina
  dell'account, *Crea un link* dà un link che funziona una sola volta, entro
  sette giorni. La persona sceglie lì una password, oppure accede tramite il
  tuo provider OpenID Connect. Su `/account` vede i suoi dispositivi e la sua
  attività, e approva da sé un nuovo dispositivo, entro i diritti dell'account.
  Non raggiunge mai `/admin/`.
- **Usare un certificato accettato dai browser.** Queste pagine rispondono
  ovunque risponda la libreria, con o senza `admin_lan_only`, e rifiutano
  `http://` da un'altra macchina. Dai al proxy un certificato di un'autorità
  pubblica; per un server raggiungibile solo dalla tua rete, la verifica DNS
  dell'autorità ne fornisce uno senza aprire porte. Nessuno dovrebbe digitare
  una password dopo un avviso del browser: approva tu il dispositivo, oppure
  dai un codice di invito.
- **Provider.** Con OpenID Connect, registra anche
  `<public_url>/account/login/oidc/callback` come indirizzo di
  reindirizzamento.
- **Pagina di stato.** `/status` dice alle persone se il bridge funziona: ogni
  servizio, da quando, e gli incidenti recenti, senza indirizzo, file, versione
  o nome. La vede chi ha effettuato l'accesso a un account; *Impostazioni ›
  Accesso* (`status_page`: `accounts`, `everyone` o `admins`) la apre a tutti o
  la riserva agli amministratori, che la hanno con i dettagli in *Stato e log*.
- **Attività.** `[account_pages]` contiene `activity_days` (30 per impostazione
  predefinita, da 0 a 90; 0 non conserva nulla) ed `enabled` (`false` chiude le
  pagine). Per ogni download l'elenco contiene anche le versioni e quando
  ciascuna è stata scaricata l'ultima volta; la pagina lo dice. Le pagine di
  amministrazione non mostrano questo elenco, ma è in `diary.sqlite3`, che puoi
  aprire: dillo a chi usa il server. Con il loro consenso, *Statistiche* ne
  legge i download (vedi *Telemetria*). La stessa pagina mostra a ogni persona
  quanto hanno ricevuto le sue console, a che velocità e che cosa le ha frenate
  dal lato del server, su 24 ore, 7 giorni o tutto il tempo conservato;
  cancellare l'attività cancella anche questo.
- **Una copia dei propri dati.** *Scarica una copia*, nella loro pagina, dà
  tutto ciò che il bridge conserva sull'account in un file ZIP: dispositivi,
  attività, messaggi, richieste, backup dei salvataggi, backup delle app e
  telemetria. Non contiene password né codici e non nomina alcun amministratore.
  Contiene però l'ultimo indirizzo di rete di ogni dispositivo, e chiunque
  condivida l'account può scaricarlo.
- **Sulla console.** Un'app Lantern che chiede il permesso `account` mostra lo
  stesso account, gli stessi dispositivi e la stessa attività, e può cancellare
  l'attività. *Completo* e *Bambino* hanno questo permesso, *Ospite* no. Un
  dispositivo associato prima che la sua app lo chiedesse va associato di nuovo.
  Ogni dispositivo può disconnettersi da sé: il suo accesso termina anche sul
  server.
- **Backup.** Il backup non contiene né le password (`people.json`) né
  l'attività. Dopo un ripristino, dai nuovi link.

### Messaggi

- **Che cosa sono.** Una persona le scrive dalla sua app Lantern o da
  `/account`, e lei risponde in *Messaggi*. Può anche annunciare qualcosa a
  tutti gli account. Gli amministratori e il proprietario leggono queste
  conversazioni; i gestori e gli account in sola lettura no. Ogni account vede
  solo la propria.
- **Oltre al testo.** Un messaggio può avere un titolo, parole in grassetto,
  elenchi, un'immagine e una priorità, e apparire nell'elenco, come notifica,
  come banner o a schermo intero. Fino a tre pulsanti aprono un gioco, un
  aggiornamento, un homebrew, una schermata dell'app o un link, oppure pongono
  una domanda: *Messaggi* conta allora le risposte e dice chi le ha date.
  Un'anteprima mostra il risultato prima dell'invio. Un'app che non sa mostrare
  tutto questo mostra il testo. `rich = false` in `[messages]` lo disattiva.
- **L'editor.** *Nuovo messaggio* mostra il testo come apparirà (si può
  incollare da altrove, e annullare), con accanto lo schermo della console,
  scuro o chiaro, e ciò che manca prima dell'invio. Ciò che scrive viene salvato
  sul bridge mentre digita, solo per lei: le bozze attendono in *Da inviare* e
  vengono cancellate quando nessuno le tocca per `days` giorni.
- **Provare prima.** *Invialo prima a me* consegna il messaggio all'account che
  sceglie, e a nessun altro. Quando qualcuno risponde a una domanda, le
  notifiche e gli avvisi del dispositivo lo dicono, mai che cosa ha risposto.
- **Più tardi.** *Quando parte* accetta un giorno e un'ora, nel suo fuso orario.
  Chi riceve il messaggio viene stabilito alla partenza. Se in quel momento il
  bridge è spento, lo invia quando torna, con al massimo un'ora di ritardo;
  oltre, il messaggio attende la sua decisione in *Da inviare*. Un riavvio non
  lo invia mai due volte.
- **Dieci secondi per annullare.** Ciò che invia dall'editor parte dieci secondi
  dopo: *Annulla l'invio* lo fa tornare una bozza. Gli altri amministratori
  vedono in *Da inviare* ciò che attende, e possono fermarlo.
- **Modelli.** *Salva come modello* conserva il testo, i pulsanti e come viene
  mostrato, per iniziare un altro messaggio. Il bridge ne porta quattro. I
  modelli sono nel backup; le bozze e ciò che attende no.
- **Visto o no.** *Messaggi inviati* mostra per ogni annuncio chi l'ha visto e
  chi ha risposto, e *Statistiche* ne fa il riepilogo. Solo chi accetta dice che
  cosa ha visto, nella sua app o con *Dire quali messaggi ho visto* sulla sua
  pagina: l'account e il minuto, nient'altro. Gli altri risultano «sconosciuti»,
  mai «non visto». *Interrompi e cancella* cancella quanto è stato detto. `views
  = false`, o la disattivazione dei messaggi, cancella tutte le visualizzazioni
  e tutti i consensi.
- **Ricordare.** Sotto un messaggio di *Messaggi inviati*, alcuni pulsanti
  scrivono a chi non l'ha visto, a chi non ha risposto o a chi ha dato una
  risposta: aprono *Scrivi alle console che sceglie* con quel filtro, e il
  messaggio resta da scrivere. Nulla parte mai da solo. Un promemoria raggiunge
  solo le persone che hanno accettato anche di essere scelte per i messaggi,
  nella telemetria della loro console; il pulsante dice quante sono. «Non
  visto» si dice solo di chi condivide le visualizzazioni. Se si aggiunge un
  altro filtro, le console da non nominare non vengono più guardate: le due
  cose insieme direbbero chi sono.
- **Chi può scrivere.** Un nuovo account con il profilo *Completo* o
  *Bambino*. Un account creato prima dei messaggi non ha questo permesso
  finché non lo spunta in *Messaggi*, e poi i suoi dispositivi devono essere
  abbinati di nuovo: un dispositivo abbinato non ottiene mai un permesso da
  solo. Un invito creato prima mantiene i permessi che aveva.
- **Avvisi.** La cronologia, le notifiche e MQTT dicono chi ha scritto e da
  quale dispositivo, mai il testo.
- **Limiti.** `[messages]` contiene `enabled` (`false` li disattiva), `days`
  (90 per impostazione predefinita, da 1 a 365: poi il messaggio viene
  cancellato), `kept` (500 per conversazione), `per_minute` (10) e `per_day`
  (100) per ciò che un account può scrivere.
- **Cancellazione e backup.** Eliminare un account cancella i suoi messaggi. Il
  backup non ne contiene nessuno (`messages.sqlite3`, `messages-handled.json`,
  `sendings.sqlite3`, `outbox.sqlite3`): dopo un ripristino su una nuova
  macchina, le conversazioni sono perse.

### Richieste di giochi

- **Chi chiede cosa.** Un'app Lantern può chiedere un gioco che la libreria non
  ha. *Richieste di giochi*, nel menu, ha una riga per gioco, con chi l'ha
  chiesto e quando; *Home* mostra le ultime. La pagina di un account ha le sue
  richieste, e la persona le vede su `/account`, dove può ritirarne una.
- **Rispondere.** *Rifiuta* lascia spazio a una parola di spiegazione, *Scrivi*
  apre un messaggio e *Segna come aggiunto* serve per un gioco che il bridge
  non vede. Ogni risposta va a tutti quelli che l'hanno chiesto, o a una sola
  persona dalla pagina del suo account, ed è definitiva. Una richiesta si
  chiude da sola quando il gioco arriva nella libreria.
- **Chi può chiedere.** Un account con il diritto di chiedere giochi: i profili
  *Completo* e *Bambino* lo hanno, *Ospite* no.
- **Chiedere a un amico.** *Chiedi a un amico* passa una richiesta al bridge di
  un'altra persona, una alla volta: legge il nome del gioco e quello del suo
  bridge, mai chi l'ha chiesto. Un bridge collegato che le chiede un gioco ha
  la sua riga. [Come funziona](linked-bridges.md#ask-a-friend-for-a-game) (in
  inglese).
- **Disattivarle.** `enabled = false` in `[requests]`, o *Impostazioni ›
  Richieste di giochi*: nessuno può più chiedere e le pagine spariscono. Ciò
  che è stato chiesto resta finché non le riattivi.
- **Cancellazione e backup.** Il bridge conserva chi ha chiesto quale gioco,
  quando, e la risposta, in `requests.sqlite3`. Eliminare un account cancella
  le sue richieste. Il backup non ne contiene nessuna.

### Desideri, e giochi scelti su un sito

- **I desideri.** Ogni persona ha una lista di giochi da ricordare, *I miei
  desideri* su `/account`. Una console che sincronizza i desideri con questo
  server mostra la stessa lista. Nell'amministrazione lei non la vede.
- **Quando esce un gioco desiderato.** *I miei desideri* mostra il giorno di uscita di ogni gioco, o il mese, il trimestre o l'anno annunciato, con un link alla sua pagina nell'eShop. Chi ha scelto *È uscito un gioco desiderato* in *Le mie notifiche* è avvisato una volta, nel giorno dell'eShop della sua lingua (Europa, America o Giappone), altrimenti il primo conosciuto: sulla pagina, sui suoi dispositivi, per e-mail o nel riepilogo. Il primo desiderio lo attiva, sulla pagina e sui dispositivi. Si annuncia solo un giorno preciso, una data che si sposta non è ripetuta, e un gioco già uscito quando è stato desiderato non è mai annunciato. Un'e-mail nomina il gioco, quindi il servizio che la trasporta legge quel nome; una notifica su un dispositivo non nomina nulla. Le date sono quelle di Atlas (`platforms/switch/dates.json`), lette una volta al giorno e confrontate sul ponte: nulla di un desiderio ne esce. Con `atlas = false`, niente di tutto questo compare.
- **La domotica.** Quando uno dei tuoi [webhook](webhooks.md) riceve *Gioco desiderato uscito*, o l'API è attiva, *Le mie notifiche* propone a ciascuno di avvisarla. È spento finché la casella non è spuntata, e l'evento nomina allora il suo account e il gioco.
- **Giochi in arrivo.** *In arrivo*, accanto ai desideri, elenca mese per mese i giochi annunciati da Atlas, poi quelli di cui si conosce solo il trimestre o l'anno, con copertina, pagina sull'eShop e un pulsante per aggiungerli ai desideri.
- **Seguire un gioco o una serie.** *Ciò che seguo*, su `/account`, avvisa una
  persona degli aggiornamenti e dei DLC di un gioco, o dei nuovi giochi di una
  serie; un gioco dei suoi desideri avvisa quando arriva. Ognuno sceglie dove
  in *Le mie notifiche*. Molti file arrivati insieme sono un solo messaggio, e
  un gioco oltre il limite di età più severo, dell'account o delle sue console,
  non viene mai annunciato.
- **Per lei.** La pagina iniziale di `/account` suggerisce giochi di questo
  server simili a quelli a cui la persona gioca, che ha scaricato qui o segue,
  con il motivo. Il calcolo è quello delle app sulla console: somiglianza (Atlas), serie, studio, generi, notorietà e voti. Ciò a cui gioca e che possiede
  viene dalla telemetria condivisa dalle sue console, mai da un'app accettata
  solo per le classifiche, e non più se lei disattiva la telemetria. Solo
  quella persona vede l'elenco. Un gioco nascosto dal limite di età non è mai
  proposto né nominato. Può scartare un gioco o nascondere la sezione.
- **La pagina di un gioco.** Su `/account` dice prima quale delle loro console
  ha il gioco, in quale versione, e che cosa resta da installare, poi lo spazio
  che occupa e quanto aspetterebbe una console. Conosce solo le console la cui
  app Lantern glielo dice. La tua, nella libreria, dice quante console hanno il
  gioco e quante l'hanno scaricato in 30 giorni, mai quali né di chi, e porta
  alla sua pagina su Atlas.
  Una console con un sistema più vecchio di ciò che scaricherebbe, il gioco
  o il suo aggiornamento, viene segnalata lì e accanto al pulsante di invio,
  con le due versioni; la sua dice quante sono. Servono un pacchetto che
  indichi o implichi un sistema e una console che condivida il proprio.
  La pagina del gioco rimanda allora, su Bivouac, a Goldleaf (rimuovere un
  aggiornamento installato) e Sphaira (opzioni che abbassano il requisito).
- **Inviare un gioco a una console.** Nella pagina di un gioco che ha, *Invia
  a una console* fa scegliere una delle proprie console, o tutte. La console
  viene a prendere il gioco la prossima volta che la sua app Lantern è aperta,
  e chiede prima di scaricarlo, a meno che lì non sia stato scelto altrimenti.
  *I miei invii* dice che cosa aspetta, che cosa è installato e che cosa è
  stato rifiutato o non è riuscito, e permette di annullare. L'app della
  console deve saperlo fare; una console abbinata prima va abbinata di nuovo.
  Un gioco aspetta al massimo 30 giorni e non supera mai un limite di età.
  *Impostazioni › Inviare giochi alle proprie console* disattiva tutto. Gli
  invii sono in `pickups.sqlite3` e riguardano solo chi li ha fatti: lei non
  li vede. Eliminare un account cancella i suoi, e il backup non ne contiene
  nessuno.
- **Arrivare da un sito.** Un sito che presenta giochi può rimandare a uno di
  essi sul suo server, all'indirizzo
  `/.well-known/lantern-title?platform=switch&title_id=0100ABCD00010000`. La
  persona accede e trova il gioco: se il server lo ha, un pulsante per
  chiederglielo e uno per aggiungerlo ai suoi desideri. Aprire il link non
  cambia nulla, e il sito non viene a sapere nulla. Un gioco oltre il limite
  di età di un account appare come un gioco che lei non ha.
- **Inviare la propria lista a un sito.** Un sito come
  [Atlas](https://atlas.boreale.dev) può dire quali giochi sono già sul suo
  server, una volta che la persona gli ha inviato la propria lista: parte dal
  sito, accede e preme un pulsante che nomina il sito. Questo riceve i numeri
  dei giochi che la persona vede, nient'altro, e li conserva nel suo browser.
  *Impostazioni › Siti web*, o `[sites]` con `enabled` e `origins`, dice quali
  siti possono chiederla. È disattivato finché non lo attiva, a meno che la
  sua libreria sia aperta a tutti.
- **Conservare la propria lista per un sito.** Chi segna dei giochi su un sito
  di questo tipo (giocati, posseduti, desiderati) può far conservare quella
  lista dal proprio account qui, per ritrovarla sugli altri dispositivi. Parte
  dal sito, accede e preme un pulsante che lo nomina; il sito unisce allora la
  lista di quel dispositivo con quella conservata qui. Il sito riceve quella
  lista e nient'altro, e non legge nulla da solo: la persona preme il pulsante
  ogni volta. Vede ciò che è conservato, e lo cancella, in *Il mio account*.
  La stessa impostazione dice quali siti possono chiederlo. Le liste sono in
  `site-lists.sqlite3` e riguardano solo chi le ha fatte: le pagine non gliele
  mostrano. Eliminare un account cancella le sue, e solo la copia completa le
  contiene.
- **Disattivare.** Il link risponde solo finché le pagine personali degli
  account sono attive.
- **Cancellazione e backup.** I desideri, e ciò che ogni console dice di avere
  installato, sono in `sync.sqlite3`. Eliminare un account cancella i suoi. Il
  backup non ne contiene nessuno.

### Servizi

*Impostazioni › Servizi* mostra tutto ciò che fa il bridge: una scheda per servizio con le sue parti. Le richieste di giochi, i giochi inviati a una console, i giochi tenuti, i messaggi, i feed RSS, la telemetria, la cronologia, le classifiche e le metriche si attivano e disattivano lì; i backup delle app e i salvataggi di gioco si impostano su *Disattivato*, *Facoltativo* (predefinito), *Proposto* o *Richiesto*; il resto dice se è attivo e porta alla sua pagina. Ciò che è disattivato esce dai menu. Ciò che le persone hanno salvato resta e si può ancora riprendere e cancellare. Una console che chiede un servizio richiesto e il cui utente lo rifiuta non si abbina; quelle già abbinate non vengono mai bloccate, e a un'app troppo vecchia per chiederlo viene detto di aggiornarsi. Anche *Giochi* ha un interruttore: disattivato, il bridge non ha più una libreria. Nessuna fonte viene letta, alle console non viene offerto alcun gioco (homebrew, backup e il resto continuano), e richieste, invii, desideri, trucchi, arrivi, bridge collegati e mirror si fermano con esso. I file dei giochi non vengono toccati e tutto torna con l'interruttore. Con *Giochi* e *Homebrew* entrambi disattivati, si disattiva anche *Download*, e la pagina dice quanti giochi conservati vengono eliminati.

### Backup delle app

- **Che cosa sono.** Un'app della console (un homebrew che parla Lantern) può
  tenere qui un backup dei propri dati: le sue impostazioni e ciò che ha
  registrato. Prima lo cifra sulla console, con una chiave che il bridge non
  ha mai. *Backup delle app* le mostra chi ne tiene quanti, le dimensioni e la
  data dell'ultimo, mai il contenuto. Ogni persona vede e cancella i propri in
  `/account/app-backups`.
- **Chi può.** Un nuovo account con il profilo *Completo* o *Bambino*. Un
  account creato prima non ha questo permesso finché non lo spunta in *Backup
  delle app*, e poi i suoi dispositivi devono essere abbinati di nuovo. Sulla
  console, la persona deve ancora attivare il backup nell'app. Dopo
  l'aggiornamento che li porta, *Home* lo dice finché non preme *Ho
  capito*.
- **Limiti.** `[app_backups]` contiene `size_mib` (8, il backup più grande),
  `kept` (10 per app e per console: il più vecchio se ne va), `device_mib`
  (128 per una console), `account_mib` (256) e `account_kept` (200) per un
  account. Oltre, un nuovo backup viene rifiutato finché non si cancella
  qualcosa.
- **Disattivarli.** Con `enabled = false` non viene accettato nessun nuovo
  backup. I proprietari possono ancora riprendere e cancellare quelli
  presenti; quando non ne resta nessuno, le app non vedono più la funzione.
- **Cancellazione e backup.** Eliminare un account cancella i suoi backup
  delle app. Può anche cancellarli tutti dalla pagina dell'account: l'account
  e i suoi dispositivi restano. Ciò che lascia un account scomparso (per
  esempio dopo un ripristino) resta elencato in *Backup delle app*, dove può
  cancellarlo. Sono nella cartella `app-backups`, accanto agli altri file del
  bridge, e il backup del bridge non li contiene: copi lei quella cartella, a
  bridge fermo, se li vuole dopo un ripristino su una nuova macchina. Nessuno
  può aiutare chi ha perso la chiave: ce l'ha solo la sua app.

### Telemetria

- **Che cos'è.** Una console può parlarle di sé: il suo sistema, i giochi e
  gli homebrew installati e il tempo di gioco per settimana. Un'app che parla
  Lantern lo chiede prima alla persona, sulla console, parte per parte, e non
  invia nulla prima del suo consenso. È attiva per impostazione predefinita.
- **Chi la vede.** Lei e i gestori, in *Console* e nella pagina del
  dispositivo, con il nome dell'account e quello del dispositivo. Ogni persona
  vede in `/account/telemetry` ciò che le sue console hanno inviato e lo
  interrompe lì: una parte, un'app o tutto. Ciò che viene interrotto è
  cancellato qui subito.
- **Cosa chiedi.** *Impostazioni › Cosa chiede questo server* dice, per ogni
  cosa che una console può condividere, se è *Facoltativo* (l'app chiede e la
  riga parte da No), *Proposto* (la riga parte da Sì e la persona può ancora
  dire di no) o *Richiesto* (una console il cui utente rifiuta non si abbina,
  e una che smette più tardi viene trattenuta finché il suo utente non accetta
  di nuovo). All'inizio tutto è facoltativo. Una richiesta obbligatoria vale
  solo insieme a *Vedere ogni console*, *Statistiche*, *Scrivere a console
  scelte* o *Classifiche*. Puoi indicare un giorno fino al quale le console
  già abbinate mantengono l'accesso; *Console* segnala quelle trattenute, e
  trattenere non cancella nulla. Un'app più vecchia di questa scelta non può
  più abbinarsi a un server che richiede qualcosa. Nel diritto europeo una
  casella spuntata in anticipo non è un consenso, e non lo è nemmeno uno da
  cui dipende l'accesso: di ciò che proponi o richiedi rispondi tu. Mentre un
  dispositivo si abbina, la pagina in cui lo approvi mostra che cosa ha
  accettato il suo utente, a che punto è l'abbinamento e il tempo che resta al
  suo codice.
  Ogni cosa può anche essere *Rifiutata*: l'app non la chiede, e il bridge
  non ne conserva nulla, anche se un'app la invia. Rifiutare cancella ciò che
  se ne è già ricevuto, perciò la pagina chiede conferma.
- **Chi scarica che cosa.** *Statistiche* si apre su *Download*: quanto è
  partito da questo server, giorno per giorno; quali console hanno scaricato
  di più; a che ore e in quali giorni; verso quali reti e da quali fonti; e
  che cosa manca: i giochi richiesti, quelli che hanno una versione più
  recente e quelli che le console hanno e questo server no. Il server sa da sé
  quanto ha scaricato ogni console. Quali giochi sono stati scaricati si conta
  solo sulle console per cui la persona ha accettato di condividerlo, e la
  pagina non dice mai quale console ha scaricato quale gioco. Quanto ha
  scaricato ogni console e le ore si conservano 90 giorni, il resto 400.
- **Statistiche.** *Statistiche* conta le console per cui la persona ha
  accettato anche questo: quali sistemi, modelli e app hanno, oggi e in un
  periodo (7, 30, 90 o 365 giorni, o due date), confrontati con il periodo
  precedente se lo chiede. *Console* le elenca una per una, ordinate per la
  colonna che preferisce, se la persona ha accettato anche che siano viste;
  delle altre la pagina dice solo quante sono. *Giochi e homebrew* dice quante
  console hanno ogni gioco e ogni homebrew, e quante hanno una versione meno
  recente dell'ultima: quella di questo server o, per un gioco che non ha,
  quella nota ad Atlas. Mostra anche, giorno per giorno, quante console
  avevano qualcosa di non aggiornato. Un homebrew viene confrontato solo se
  questo server lo offre con lo stesso identificativo. I filtri restringono
  queste pagine: un modello, una versione del sistema o di un'app, un gioco
  installato o no, da quanto tempo una console ha dato notizie. Ogni cifra di
  oggi apre le console che ci sono dietro. Un filtro giudica ciò che ogni
  console ha detto per ultimo, e una console che non l'ha detto non viene mai
  scelta; la pagina dice quante sono. I conteggi dei giorni passati non
  nominano nessuno, quindi non si possono filtrare: con un filtro le cifre
  sono quelle di oggi, e il grafico dei sistemi nel periodo è tracciato dalle
  console che hanno una cronologia (più sotto), ognuna dal giorno in cui
  inizia; la pagina dice quante delle console scelte sono. Se non ce n'è
  nessuna, una frase prende il posto del grafico. *Giochi e homebrew* con un
  filtro mostra solo oggi. L'indirizzo di una pagina contiene il periodo, i
  filtri e l'ordine, quindi può conservarlo. Una volta al giorno il bridge
  annota quante console avevano cosa, per giorno UTC e senza alcun nome.
  Questi conteggi restano 400 giorni, anche quando una persona interrompe o
  cancella la propria telemetria, e la sua pagina lo dice. In un piccolo
  gruppo si può comunque indovinare di chi è una console. Un giorno che il
  bridge non ha contato appare come un vuoto, mai come uno zero. Si trovano in
  `statistics.sqlite3`, che il backup del bridge contiene.
- **Tempo di gioco.** *Statistiche › Tempo di gioco* somma il tempo giocato per
  settimana, per gioco e per console, sulle console per cui la persona ha
  accettato di condividerlo e di farlo contare. Una console non dice chi ha
  giocato, né il giorno né l'ora, quindi un periodo è fatto di settimane
  intere, da lunedì a domenica: l'ultima o le ultime 4 finite, le 12 che una
  console invia (con quella in corso) o le settimane tra due a scelta. Le
  console che hanno una cronologia sono note più indietro: la pagina propone
  allora anche le ultime 26 e 52 settimane, e le ultime 12 finite si possono
  confrontare con le 12 precedenti. Una settimana che una console non copre non
  è nota: viene esclusa e appare come un vuoto se nessuna console la copre, mai
  come uno zero. La pagina dice quante console sono escluse e perché. Il
  confronto con il periodo precedente riguarda le stesse console, quelle che
  coprono entrambi per intero. I filtri sono quelli delle altre pagine, e sono
  nominate solo le console per cui la persona ha accettato che siano viste.
  *Console* ha una colonna con il tempo giocato nelle stesse settimane. Non si
  conserva altro: quando una persona smette di condividerlo, sparisce subito da
  qui.
- **Da una versione.** In ogni pagina di *Statistiche* un periodo può anche
  iniziare quando una versione è arrivata su questo server: scegli tra gli
  ultimi 50 giochi, aggiornamenti o homebrew. La data è il momento in cui il
  bridge l'ha vista arrivare. Per ciò che c'era già, è la data del file; per un
  homebrew, il giorno della pubblicazione. La pagina dice quale. Il tempo di
  gioco inizia allora dalla prima settimana intera che segue.
- **Download.** Un'app può chiedere alla persona un consenso in più: far leggere
  ciò che la sua console ha scaricato qui. *Giochi e homebrew* ha allora una
  colonna *Scaricato*, quante console hanno preso ogni titolo nel periodo, e un
  filtro sceglie le console che l'hanno scaricato, o no, negli ultimi giorni,
  dall'arrivo della versione più recente o tra due momenti (UTC). Per questo non
  si conserva altro: è l'elenco della pagina *Attività* della persona. Una
  console senza questo consenso non viene mai scelta, in un senso o nell'altro.
  Prima che il bridge tenesse quell'elenco, o dopo che una persona l'ha
  cancellato, non lo sa: la pagina lo dice, mai «nessuna». Con `activity_days` a
  0 o le pagine degli account chiuse, nulla di tutto ciò viene chiesto né letto.
- **Classifiche.** Le app possono mostrare a ogni account quattro liste di
  giochi di questo server: i più giocati delle ultime 4 settimane, quelli in
  crescita, i più installati e i più scaricati delle stesse 4 settimane. È un
  consenso in più, che l'app chiede sulla console: è contato solo chi l'ha dato,
  una volta ciascuno. Una lista dà un ordine, mai un nome, un numero di account
  né un tempo. A un gioco servono 10 account per entrarci, e a una lista almeno
  3 giochi. *Impostazioni › Classifiche* accetta 1, 3, 5, 10 o qualsiasi numero
  fino a 1000. **Con 1 o 2, chiunque può indovinare chi gioca a cosa**: solo per
  persone che si conoscono. Le app dicono il numero a ogni persona prima che
  accetti. Se lo abbassa, viene richiesto di nuovo a tutti e nessuno conta
  finché non ha risposto; se lo alza, non si chiede nulla e le liste sono
  ricalcolate subito. Altrimenti lo sono una volta alla settimana, perché
  nessuno possa seguire una persona da un giorno all'altro; chi interrompe ne
  esce al conteggio seguente. *Statistiche › Classifiche* mostra le liste come
  le ricevono le app, e un amministratore può rimuovervi un gioco. È attivo da
  subito, ma nulla è contato prima che le persone accettino. I giochi più
  scaricati sono letti dall'*Attività* degli account, solo per le persone che
  hanno accettato anche la lettura dei loro download; contano il gioco, un
  aggiornamento o un DLC. Questa lista ha bisogno di 4 settimane intere: lasci
  `activity_days` a 29 o più (30 per impostazione predefinita). È calcolata di
  lunedì, quindi dopo una nuova installazione o una modifica può arrivare più
  tardi delle altre; la pagina dice quando. In `[telemetry]`: `rankings`,
  `rankings_accounts`, `rankings_kinds` (`most-played`, `rising`,
  `most-installed`, `most-downloaded`) e `rankings_without` (i giochi rimossi).
- **Scrivere alle console che sceglie.** *Messaggi › Scrivi alle console che
  sceglie* parte dagli stessi filtri, poi scrive agli account delle console
  trovate: quelle con un sistema vecchio, quelle senza un gioco. Si guardano
  solo le console per cui la persona ha accettato anche questo uso, e la pagina
  dice quante ne lascia fuori e perché. Una console è nominata solo se la
  persona ha accettato anche che sia vista. Ogni account riceve il messaggio
  una sola volta; dice che è stato scelto in base a ciò che una console
  condivide e porta a `/account/telemetry`, dove la persona lo interrompe.
  *Messaggi inviati* lo elenca insieme agli annunci. `messages = false` in
  `[telemetry]` lo disattiva: le app non lo chiedono più.
- **Anche quelle che arriveranno dopo.** Invece di essere inviato una sola
  volta, un messaggio così può continuare per 7, 30, 60 o 90 giorni: il bridge
  riguarda i filtri ogni volta che una console dà notizie e scrive agli account
  che arrivano a rispondervi. La pagina dice prima quanti lo ricevono subito e
  quanti altri potrebbero riceverlo dopo. Un account lo riceve al massimo una
  volta, qualunque cosa facciano le sue console. *Messaggi inviati* mostra ciò
  che continua ancora e quanti account ha raggiunto, e lo interrompe in
  qualsiasi momento; ciò che è stato inviato resta. Al massimo 20 continuano
  insieme, e un filtro su un messaggio sceglie una sola volta. Disattivare i
  messaggi o la telemetria li interrompe tutti.
- **Che cosa è cambiato da allora.** I filtri sono conservati con il messaggio,
  senza alcun nome, finché non viene cancellato (`sendings.sqlite3`, non nel
  backup). *Messaggi inviati* dice allora quante di queste console non vi
  rispondono più, quante vi rispondono ancora e quante non sono note:
  silenziose dopo il messaggio, o non più condivise. È ciò che è cambiato dopo
  il messaggio, non la prova che ne sia la causa. Funziona sia che le persone
  condividano ciò che hanno visto, sia che non lo facciano.
- **Velocità dei download.** Un'app può anche condividere a che velocità la
  console scarica da qui (`transfers`): su quattro settimane al massimo, quanti
  download da 200 MB in su, la loro velocità, Wi-Fi o cavo, l'archiviazione e
  che cosa li ha rallentati. Mai il gioco né il giorno. *Attività › Rete* dice
  allora se a rallentare la maggior parte sono le console, il loro luogo o
  questo server, e che cosa aiuta; con meno di tre risposte, non conclude
  nulla. La persona vede la stessa cosa sulla sua pagina. La pagina mostra
  anche l'andamento settimana per settimana: il bridge conserva per 400 giorni
  il numero di console per causa, senza nomi e solo a partire da tre console.
- **Impostazioni.** `[telemetry]` contiene `enabled`, `sections` (`system`,
  `apps`, `homebrew`, `play`, `transfers`: il bridge non chiede altro, e una
  parte tolta viene cancellata per tutte le console) e `days` (180 per
  impostazione predefinita, da 30 a 366: ciò che una console ha inviato è
  cancellato trascorso questo tempo dal suo ultimo invio).
- **La cronologia di una console.** Una persona può anche scegliere, nell'app,
  di far conservare la cronologia della sua console: ogni modifica del
  sistema, dei giochi e degli homebrew, con la data in cui questo server l'ha
  saputa, e il tempo di gioco per settimana oltre le 12 settimane che un'app
  invia. Lei la vede nella pagina della console, la persona in
  `/account/telemetry`. `history = false` non la propone più e cancella tutte
  le cronologie. `history_days` è la sua durata: 365 per impostazione
  predefinita, da 90 a 730, oppure `0` senza scadenza; in tal caso neppure una
  console che tace viene cancellata dopo `days`. Una durata più breve cancella
  subito; una più lunga attende che ogni persona la accetti. Disattivare la
  telemetria cancella anche le cronologie.
- **Disattivarla.** Con `enabled = false`, a nessuna console viene chiesto
  nulla e nulla di nuovo viene accettato. Ciò che era conservato non le viene
  più mostrato; i proprietari possono ancora cancellarlo, e un amministratore
  può cancellare tutto da *Impostazioni › Telemetria*.
- **Cancellazione e backup.** Revocare o disconnettere un dispositivo cancella
  ciò che ha inviato, ed eliminare un account cancella tutto ciò che è suo. Si
  trova in `telemetry.sqlite3`, che il backup del bridge non contiene.
- **Se il suo server è aperto a persone che non conosce,** lei è responsabile
  di ciò che conserva su di loro, e la legge può dare loro dei diritti (il
  GDPR, in Europa). Dica loro chi gestisce il server, perché legge questi dati
  e per quanto tempo li conserva, e chieda solo le parti che usa.

## 7. Monitoraggio

- `/healthz` restituisce il peggiore dei controlli di integrità, per un load
  balancer o un controllo del container.
- `/metrics` (testo Prometheus) risponde solo se `metrics = true`, e solo agli
  indirizzi della rete locale, qualunque sia `admin_lan_only`.
- *Attività › Rete* dice che cosa frena i download: uno shop, il disco, il
  bridge, la connessione o le console ([dettagli](network.md), in inglese). Le
  misure sono in `network.sqlite3`: 48 ore per console, poi solo somme, mai un
  gioco né un indirizzo intero. Il backup non le contiene. I nomi delle reti, come
  *Club* per `192.168.20.0/24`, sono in *Impostazioni › Reti*.
- Le console che scaricano si dividono la velocità in modo equo, senza alcuna
  impostazione, qualunque sia il numero di connessioni che ognuna apre.
  *Impostazioni › Limiti* la limita per tutte, in certe ore, per un luogo, un
  account o una console, e per ciò che si legge dagli shop
  ([dettagli](network.md#sharing-the-speed), in inglese).
- Quando molte console riempiono la linea, quelle la cui app sa aspettare vanno
  a turno invece di procedere tutte lentamente: alcune scaricano bene, le altre
  conoscono il loro posto ([dettagli](queue.md), in inglese). *Attività › Coda*
  mostra chi scarica e chi aspetta, e permette di cambiare l'ordine o di dare un
  pass rapido.
- `lantern-bridge status` stampa dall'interno del container l'avanzamento del
  calcolo degli hash e lo stato delle sorgenti: `docker exec bridge lantern-bridge status`.
- *Diagnostica* (amministratore) produce un testo da incollare in una richiesta
  di supporto, senza password, token o percorsi a meno che tu non spunti la
  casella. Leggilo prima di condividerlo.

### Quando le console aspettano

La [coda](queue.md) (in inglese) non richiede impostazioni, e non c'è finché il
bridge ha posto. Quando ti dicono che aspettano molto:

- Guarda prima *Attività › Rete*. Se è uno shop o il disco a frenare i download,
  non è la coda da cambiare.
- Indica in *Impostazioni › Velocità e disco* quanto può inviare la tua
  connessione (`line_mbps`): il bridge sa meglio quando far aspettare.
- *Impostazioni › Coda* dice quante console serve insieme. Una velocità minima
  più bassa ne fa entrare di più, ognuna più lenta; un turno più corto fa
  avanzare la coda quando alcuni download sono molto grandi.
- A chi non può aspettare, dai un pass rapido da *Attività › Coda*.
- Una [manutenzione](administration.md) congela la coda: nessuno perde il posto.
- In Home Assistant, la prossima versione dell'integrazione Boréale conta le
  console in coda, una volta che le hai dato l'indirizzo del bridge e un token.
  Non ne nomina nessuna.

### Notifiche su un telefono o un computer

- **Dove.** *Le mie notifiche*, sotto il tuo nome nell'amministrazione, e la
  scheda *Notifiche* di `/account` per le persone che ospiti. Ognuno sceglie per
  sé che cosa gli viene comunicato, e se arriva sui suoi dispositivi o resta su
  quella pagina. Nulla è attivo finché non lo attiva.
- **Che cosa può essere comunicato.** Alle persone: un messaggio, la risposta a
  una richiesta, nuovi giochi, un nuovo dispositivo o browser sul loro account.
  Agli amministratori, secondo il ruolo: una sorgente ferma o tornata, un disco
  che si riempie, un backup non riuscito, un indice danneggiato, accessi
  bloccati, un nuovo accesso, un dispositivo da associare, messaggi, richieste,
  conversioni, una versione più recente del bridge. Il testo sullo schermo non
  nomina nessuno e nessun gioco; i nomi sono sulla pagina, per 30 giorni. La
  risposta a una richiesta può arrivare anche sulle loro console, come messaggio
  silenzioso nell'app Lantern.
- **Serve HTTPS.** I browser accettano notifiche solo da un indirizzo `https://`
  con un certificato di cui si fidano. Su `http://` o su un indirizzo IP la pagina
  lo dice, invece di offrire un pulsante che non funziona.
- **iPhone e iPad.** iOS 16.4 o successivo, e solo dalla schermata Home: in
  Safari, *Condividi*, poi *Aggiungi alla schermata Home*, quindi apri il bridge
  dalla sua icona e attiva lì le notifiche. La pagina mostra questi passaggi.
- **Ore di silenzio.** Ciò che accade allora aspetta e arriva in un'unica
  notifica; ciò che è urgente può passare.
- **Per e-mail.** Con l'e-mail configurata e il loro indirizzo confermato, le
  persone che ospiti possono ricevere anche per e-mail i messaggi, le risposte e
  i nuovi giochi, subito o in un riepilogo giornaliero o settimanale. Ogni
  e-mail contiene un link che le ferma. Le impostazioni dell'e-mail limitano
  quante ne partono al giorno. Un indirizzo che rifiuta un messaggio, o il cui
  destinatario ne segnala uno come spam, non ne riceve più finché la persona non
  lo conferma di nuovo o tu non lo consenti nella pagina di accesso
  dell'account.
  Quando scrivi a tutti o a console scelte, spunta *Anche per e-mail*: chi ha
  scelto i messaggi subito ne riceve allora il testo. La pagina dice prima
  quanti sono e quanti giorni servono; *Messaggi inviati* dice a che punto è
  l'invio e lo interrompe.
- **Quando qualcosa non va.** Un amministratore viene avvisato una volta quando
  un problema comincia e una volta quando finisce: subito per un disco quasi
  pieno, un backup non riuscito o un indice danneggiato, dopo dieci minuti per
  una sorgente che non risponde. Una breve interruzione non avvisa nessuno. Per
  riceverlo via e-mail, ogni amministratore indica un indirizzo in *Il mio
  account › Avvisi via e-mail e RSS* e digita il codice ricevuto: ciò che è
  urgente arriva allora subito, il resto in un riepilogo giornaliero, e *Avvisi
  del bridge* cambia entrambi. Quando è l'e-mail a non funzionare, vengono
  avvisati i suoi dispositivi.
- **Che cosa esce dal bridge.** La notifica passa, cifrata, per il servizio di
  invio del browser (Google, Mozilla, Apple o Microsoft): il bridge deve poterlo
  raggiungere via Internet. I dispositivi sono in `push.sqlite3`, le scelte in
  `notices.sqlite3`, la chiave che sigilla i dispositivi in `seal.key`. Nessuno è
  nel backup: dopo un ripristino su un'altra macchina, ognuno riattiva le proprie
  notifiche.

## 8. Quando qualcosa non va

| Che cosa vedi | Primo controllo |
|---|---|
| Le pagine non si aprono | `/healthz`, poi il log del container; la porta in `ports:` e la destinazione del proxy |
| I client non trovano il bridge | La sezione sull'annuncio qui sopra: prima digita l'indirizzo |
| Un dispositivo non riesce ad abbinarsi | Il suo invito è scaduto o esaurito; creane uno nuovo con `invite` |
| Manca un titolo | La sua sorgente in *Sorgenti*, poi `rehash --title <id>` |
| Una sorgente è rossa | Sezione 4: la sorgente stessa, poi il suo accesso o il suo mount |
| L'indice è danneggiato | Sezione 3: conserva il file `.corrupt-*`, riavvia |
| Dall'esterno le pagine dicono «vietato» | `admin_lan_only`, `admin_allow` e `trusted_proxies` |
| Avviso di spazio su disco insufficiente | Libera il volume di stato, o aumenta `low_disk_mb` solo di proposito |

Quando segnali un problema, usa *Diagnostica* e ometti ciò che non vuoi
condividere. I problemi di sicurezza vanno al canale di segnalazione privato
indicato in [SECURITY.md](../SECURITY.md), non in un ticket pubblico.
