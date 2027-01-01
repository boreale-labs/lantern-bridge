# Exploitation du pont

Cette page s'adresse à la personne qui maintient un pont en marche : une
installation renforcée, le conteneur, les sauvegardes et les restaurations,
l'index, les sources qui cessent de répondre, les mises à jour, l'accès aux pages
d'administration et les premières vérifications à faire quand quelque chose
cloche. Le README explique ce que fait chaque page; la présente page explique
comment exploiter le pont sans surprise. Les réglages se trouvent dans
`config.toml`, dans le dossier de configuration (`/config` dans le conteneur).
Chaque exemple ci-dessous est un réglage par défaut renforcé : n'en assouplissez
un que délibérément.

*La version anglaise, [operations.md](operations.md), fait foi.*

Aucune version n'est encore publiée. Le pont s'exécute avec l'image de
développement, `ghcr.io/boreale-labs/lantern-bridge:dev`, qui suit chaque
changement et peut briser, ou à partir d'un clone du dépôt (voir le README).

## 1. Installation renforcée

- **Exécutez-le avec un utilisateur sans privilèges.** L'image s'exécute avec
  l'uid et le gid `10001`. Cet utilisateur doit pouvoir écrire dans le dossier de
  configuration, et nulle part ailleurs ce n'est nécessaire :
  ```sh
  mkdir -p config && sudo chown 10001:10001 config && chmod 0700 config
  ```
- **Montez les bibliothèques en lecture seule.** Un dossier que vous ne faites que
  lire reste en `:ro`; les empreintes sont calculées sur place. N'ouvrez un
  dossier aux modifications (`writable = true`) que si vous voulez que les pages
  suppriment ou convertissent des fichiers.
- **Verrouillez le conteneur.** Le pont n'écrit nulle part ailleurs que dans `/config` :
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
- **Gardez-le privé par défaut.** Laissez `public = false` (la valeur par
  défaut) : toutes les routes de la bibliothèque exigent alors un appareil
  jumelé. Jumelez des appareils avec `docker exec <container> lantern-bridge invite`
  et approuvez-les dans les pages. `public = true` ne convient qu'à un réseau de
  confiance.
- **Placez HTTPS devant.** Servez les pages et la bibliothèque au moyen d'un
  serveur mandataire inverse qui assure la terminaison TLS. Ensuite, dans
  `config.toml` :
  ```toml
  trusted_proxies = ["172.17.0.0/16"]   # the addresses the proxy connects from
  admin_hosts = ["bridge.example.org"]  # the name the proxy forwards
  announce_port = 443                   # the port clients use (the proxy's)
  ```
  Repérez la véritable adresse du mandataire dans le journal du pont avant de
  vous y fier. Seules les adresses de `trusted_proxies` peuvent définir
  `X-Forwarded-For` ou `X-Forwarded-Proto`; faites en sorte que le pont ne soit
  joignable que par le mandataire, et que celui-ci retire ces en-têtes des
  requêtes des clients.
- **Sans certificat, sur votre réseau seulement.** *Réglages › Accès › Accepter les
  consoles sans HTTPS sur le réseau local* (`plain_http = true` dans
  `config.toml`, désactivé par défaut) permet à une application qui l'offre de
  joindre le bridge en `http://`, après avoir avisé la personne. Toute personne
  sur ce réseau peut lire ce qui passe et changer ce qu'une console télécharge
  et installe. Une requête venue d'Internet est refusée (403 `https_required`),
  tout comme une requête relayée par un proxy que `trusted_proxies` ne nomme
  pas : un proxy doit y figurer et envoyer `X-Forwarded-For` et
  `X-Forwarded-Proto`. La page d'accueil et la page Santé indiquent la ligne à
  ajouter quand une requête est refusée. Un bridge sans adresse `https://` ne
  s'annonce pas sur le réseau.
- **Restreignez les pages d'administration.** `admin_lan_only = true` (la valeur
  par défaut) les limite aux adresses privées. Ajoutez
  `admin_allow = ["192.168.1.0/24"]` pour désigner les réseaux que vous utilisez.
  Le mandataire en espace utilisateur de Docker peut faire paraître toutes les
  requêtes comme provenant de la passerelle, et `admin_allow` ne protège alors
  plus rien; le mot de passe devient la défense, choisissez-en donc un robuste.
- **Conservez les secrets dans l'environnement.** Un mot de passe, un jeton ou un
  secret client est lu dans une variable nommée dans les réglages
  (`password_env`, `secret_env`), et n'est jamais écrit dans `config.toml`.
  Transmettez les variables avec `docker run --env-file` ou le coffre à secrets
  de votre orchestrateur, et gardez ce fichier hors de la sauvegarde et de Git.
- **Laissez désactivé ce que vous n'utilisez pas.** Les métriques
  (`metrics = false`), l'annonce (`announce`), la vérification des mises à jour
  (`update_check`) et Atlas (`atlas`) sont configurables. Atlas est activé par
  défaut et envoie une requête `GET` par jour à `raw.githubusercontent.com`;
  définissez `atlas = false` si le pont ne doit rien joindre en dehors de vos
  sources. *Réglages › Jeux › Fiches des jeux* le relit tout de suite.
  Le pont lit aussi une fois par jour la liste de homebrews de Bivouac :
  *Désactiver* dans *Homebrew* l'arrête.
  Les captures et la description de l'eShop (`nlib`) sont désactivées par défaut :
  activées, le pont interroge `api.nlib.cc` sur chaque jeu Switch qu'aucune source ne
  décrit, un à la fois.

### L'annonce derrière Docker

Le pont s'annonce par DNS multidiffusion (`_lantern._tcp`) et répond à un
datagramme UDP sur le port 47115. Le réseau bridge par défaut de Docker garde les
deux à l'intérieur du conteneur, de sorte que les clients du réseau local ne le
trouveront pas. Deux solutions :

1. **Saisir l'adresse.** Laissez l'annonce activée ou non, à votre guise, et
   donnez aux clients `https://bridge.example.org`. C'est le choix renforcé : rien
   n'a à être publié sur le réseau local.
2. **La publier à partir de l'Avahi de l'hôte.** Gardez le pont sur le réseau par
   défaut et laissez l'hôte annoncer le service. Créez
   `/etc/avahi/services/lantern.service` :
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
   Remplissez les trois valeurs TXT avec celles que le pont annonce (exécutez
   `avahi-browse -rt _lantern._tcp` à partir d'une autre machine du réseau local
   après un premier démarrage avec `network_mode: host`, puis copiez-les), et
   ensuite `systemctl restart avahi-daemon`. Le fichier est statique : si l'uid
   du pont change, mettez-le à jour. Vérifiez le résultat avec `avahi-browse`
   avant de vous y fier.

N'utilisez pas `network_mode: host` pour le pont lui-même simplement pour obtenir
l'annonce : cela supprime l'isolation réseau sur laquelle repose le verrouillage
ci-dessus.

### Le dossier d'arrivée

Facultatif, éteint par défaut. Déposez les copies de vos propres cartouches et jeux dans un dossier : le pont les vérifie, les nomme et les range dans un dossier de la bibliothèque, et met de côté ce qu'il ne peut pas ranger. Rien n'est supprimé ni écrasé.

- Montez le dossier d'arrivée et le dossier de la bibliothèque sous **un seul** parent, tous deux ouverts en écriture à l'utilisateur du pont (uid `10001` dans l'image). Avec deux montages, chaque fichier est copié au lieu d'être renommé :

  ```yaml
  volumes:
    - ./config:/config
    - /srv/lantern:/data   # /data/arrival, /data/games
  ```
- Autorisez la modification des fichiers dans cette source (*Sources*), puis activez le dossier dans *Réglages › Jeux › Dossier d'arrivée*. *Bibliothèque › Arrivées* montre ce qui attend, ce qui a été rangé et ce qui a été mis de côté.

[Tout sur le dossier d'arrivée](sources.md#the-arrival-folder) (en anglais).

## 2. Sauvegarde et restauration

Sauvegardez les réglages, l'index (avec les empreintes déjà calculées) et
l'historique d'activité. Les jumelages ne font pas partie de la sauvegarde : les
appareils doivent donc être jumelés de nouveau après une restauration.
Le logo choisi depuis les pages est sauvegardé avec les réglages.

- **À partir des pages :** *Réglages › Sauvegarde* télécharge un fichier zip (rôle
  propriétaire).
- **En ligne de commande, pendant que le pont fonctionne.** L'archive aboutit dans
  le dossier de configuration (`./config` sur l'hôte); déplacez-la ailleurs sans
  tarder. Elle ne contient aucun secret : les mots de passe restent dans
  l'environnement.
  ```sh
  docker exec bridge lantern-bridge backup -o /config/backup-$(date +%F).zip
  mv config/backup-*.zip /srv/backups/
  ```
- **Planifiez-la** dans `config.toml`, ou dans *Réglages › Sauvegarde planifiée*.
  Elle est désactivée par défaut, puisqu'elle écrit sur le disque :
  ```toml
  [backup]
  enabled = true
  every = "daily"       # or "weekly" (Mondays)
  hour = 3              # local time of the machine, 0 to 23
  keep = 7              # archives kept, 1 to 365
  directory = "backups" # optional; relative to the settings' folder (/config in the container)
  ```
  À l'heure prévue, le pont écrit `lantern-bridge-backup-YYYYMMDD-HHMMSS.zip`
  (d'abord sous forme de fichier caché `.partial`), puis le relit comme le ferait
  une restauration : manifeste et `schema`, réglages, intégrité du zip et
  `PRAGMA integrity_check` sur chaque base de données. Seule une archive valide
  est conservée, et ce n'est qu'alors que les plus anciennes au-delà de `keep`
  sont supprimées; rien d'autre dans le dossier n'est touché. Un pont qui était
  éteint à l'heure prévue effectue la sauvegarde manquée à son démarrage. Un échec
  est retenté une heure plus tard et apparaît sous forme d'une ligne
  `backup_failed` dans le journal, d'un avertissement `backup` dans `/healthz` et
  d'un élément dans *Accueil*. Dans un conteneur, les archives se trouvent
  dans `./config/backups` sur l'hôte : copiez-les hors de la machine (par exemple
  au moyen d'une tâche cron qui les déplace vers `/srv/backups`).
- **Restauration :** arrêtez le pont, puis restaurez l'archive dans le volume de
  configuration :
  ```sh
  docker stop bridge
  docker run --rm -v ./config:/config lantern-bridge restore /config/backup-2026-12-20.zip
  docker start bridge
  ```
  La restauration refuse une archive dont le schéma est plus récent. Elle conserve
  ce qu'elle remplace à côté de chaque fichier sous le nom `<name>.before-restore` :
  une fois que le pont fonctionne correctement, supprimez ces fichiers de `/config`.
- **Mettez une restauration à l'essai** dans un autre dossier au moins une fois par
  trimestre : restaurez dans un dossier `config` vide, démarrez-y le pont et
  vérifiez la bibliothèque et les réglages. Une sauvegarde que vous n'avez jamais
  restaurée reste une supposition.

### Copie complète, avec les comptes et les appairages

L'archive zip ci-dessus ne contient ni les comptes ni les appairages. Une copie
complète contient tout ce que rien d'autre ne rend, et tout ce que ce guide dit
« pas dans la sauvegarde » : comptes, appairages, jetons, messages, demandes,
sauvegardes de jeux, télémétrie, secrets scellés avec leur clé. Après un disque
perdu, le pont revient sur une autre machine et aucune console ne s'appaire de
nouveau.

- **Créez votre clé de récupération** dans *Réglages › Sauvegarde*, ou avec
  `docker exec bridge lantern-bridge recovery-key`. Elle est montrée une seule
  fois et le pont n'en garde que la moitié publique. **Sans cette clé, personne
  ne peut lire les copies, vous compris :** rangez-la dans un gestionnaire de mots
  de passe ou sur papier, loin de la machine.
- **Dès lors, la planification ci-dessus écrit des copies complètes**, nommées
  `lantern-bridge-backup-AAAAMMJJ-HHMMSS.age` (format
  [age](https://age-encryption.org/v1)). Chacune est restaurée dans un dossier
  provisoire avant d'être gardée. Le dossier reçoit aussi
  `lantern-bridge-access.age`, réécrit dans la minute qui suit un changement
  d'accès : emportez-le avec les copies.
- **Essayez avec votre clé** de temps en temps : *Essayer une restauration avec ma
  clé* sur la même page, ou `lantern-bridge restore --check FICHIER`. Rien n'est
  changé.
- **Sur une autre machine :** arrêtez d'abord l'ancien pont, mettez la copie et
  `lantern-bridge-access.age` dans le nouveau dossier `config`, puis :
  ```sh
  docker run --rm -it -v ./config:/config lantern-bridge restore /config/FICHIER.age
  ```
  La clé est demandée (`--key-file` la lit dans un fichier). La restauration
  refuse tant que l'ancien pont répond encore, et un pont qui rencontre son jumeau
  plus tard le dit sur *Accueil* et dans `/healthz`.
- **Ensuite :** rien de ce qui attendait de partir (courriels, webhooks, messages
  programmés) ne repart. Avec `lantern-bridge-access.age`, ce qui a été révoqué
  depuis la copie le reste. Sans lui, le pont ne peut pas le savoir : il ferme les
  anciennes invitations, et *Accueil* vous demande de regarder les comptes, les
  consoles et les jetons.
- **Pas dedans :** les jeux, `prod.keys`, le certificat de votre proxy inverse, les
  variables d'environnement, et ce que le pont retélécharge ou mesure de nouveau.

**Hors de la machine.** *Réglages › Sauvegarde › Une copie hors de cette machine* envoie aussi chaque copie complète sur S3, WebDAV (Nextcloud) ou SFTP, scellée, et la relit. Sur une machine neuve, `lantern-bridge restore --from <adresse>` va la chercher : voir [la documentation](administration.md#a-copy-off-this-machine) (en anglais).

## 3. Intégrité de l'index

L'index (`index.sqlite3`) contient les empreintes; recalculer celles d'une grande
bibliothèque prend des heures. Le pont le vérifie au démarrage, puis une fois par
jour, à l'aide du `quick_check` de SQLite et des règles que ses lignes doivent
respecter.

- Un **fichier endommagé au démarrage** est mis de côté sous le nom
  `index.sqlite3.corrupt-<date>` et reconstruit à partir des sources. Rien n'est
  perdu, mais la prochaine analyse recalcule les empreintes. Gardez le fichier
  `.corrupt-*` quelques jours au cas où vous en auriez besoin, puis supprimez-le.
- **Des dommages détectés pendant que le pont fonctionne** font échouer la
  vérification de santé (`/healthz` et *Accueil* le signalent). Arrêtez le
  pont, sauvegardez le dossier de configuration, puis redémarrez-le : la
  vérification au démarrage met de côté le fichier endommagé.
- Après toute restauration ou reconstruction, `lantern-bridge status` indique la
  progression du calcul des empreintes et `lantern-bridge rehash` les recalcule,
  pour tous les titres ou pour un seul (`rehash --title <id>`).
- **Les fichiers relus une fois.** Avec l'empreinte de chaque nouveau fichier,
  le pont calcule aussi celles de ses morceaux de 4 Mio, pour qu'une application
  vérifie un téléchargement au fur et à mesure. Les fichiers dont l'empreinte
  est plus ancienne sont relus une fois, automatiquement : doucement, plus
  doucement encore pendant un téléchargement, et jamais dans une boutique ni
  dans un dossier lent. Après un redémarrage, le pont reprend au fichier
  suivant. *Diagnostic* indique ce qu'il reste.

## 4. Sources qui cessent de répondre

Chaque source est vérifiée à chaque analyse : un dossier doit exister, une
boutique doit fournir sa liste (lue environ toutes les cinq minutes) et un
AeroFoil doit accepter sa connexion. Une source devenue muette apparaît à quatre
endroits, vous n'avez donc pas à surveiller les pages :

- *Accueil* et les points du menu (rouge en cas de panne, ambre si cela
  mérite un coup d'œil);
- la vérification de santé (`/healthz` et `lantern-bridge status`);
- les notifications, si vous avez défini une adresse dans les *Réglages*
  (`notify`) : un court message quand une source cesse de répondre et un autre
  quand elle revient;
- MQTT, s'il est configuré : le sujet `problems` compte les vérifications qui ne
  sont pas bonnes, et `state` indique pour chaque source si elle est en ligne ou
  hors service.

Quoi faire : vérifiez d'abord la source elle-même (le disque est monté, la
boutique répond à partir de l'hôte du pont, la connexion AeroFoil fonctionne
toujours), puis consultez sa dernière erreur à son entrée dans *Sources*. Vous
pouvez y retirer une source que vous n'utilisez plus.

L'espace libre sur le volume d'état est aussi vérifié : la vérification de santé
émet un avertissement sous `low_disk_mb` (500 Mio par défaut) et échoue sous
20 Mio. Un dossier rempli de jeux n'est pas une anomalie; son espace est affiché,
sans être jugé.

### Une boutique à certificat auto-signé

Quand aucune autorité connue du pont ne garantit le certificat d'une boutique en
`https://` (souvent le cas d'un Ownfoil à la maison), le pont ne lit pas la
boutique et ne lui envoie rien, pas même les identifiants. *Sources* affiche
alors l'empreinte de la clé de la boutique et trois choix :

- **Faire confiance cette fois** : le pont accepte cette clé jusqu'à son
  redémarrage.
- **Épingler cette clé** : le pont l'accepte toujours (`pin_spki` dans la
  configuration).
- **Refuser** : le pont n'envoie rien à cette boutique et ne pose plus la
  question (`refuse_spki`). Tant que vous ne choisissez rien, rien n'est envoyé
  non plus.

Quelqu'un placé entre le pont et la boutique donnerait exactement le même
résultat : comparez l'empreinte avant de l'accepter. Sur la machine de la
boutique, cette commande l'affiche :

```sh
openssl x509 -in cert.pem -noout -pubkey | openssl pkey -pubin -outform der | openssl sha256
```

Une fois une clé acceptée, le pont n'accepte plus qu'elle. Si la boutique en
présente une autre, le pont cesse de la lire et vous redemande; un certificat
renouvelé avec la même clé reste accepté. Chaque choix se change sur la même
page. Une boutique dont le certificat est reconnu fonctionne comme avant, sans
rien à décider. Ces règles sont propres au pont; la spécification Lantern n'en
parle pas.

### Les jeux des boutiques, gardés sur le pont

Un jeu qu'une console prend dans une boutique n'y est lu qu'une fois. Chaque
partie qui arrive est vérifiée, gardée sur le disque du pont, puis envoyée de là
à toutes les consoles qui la demandent, même pendant que la suite arrive encore.
Un jeu gardé reste servi quand sa boutique est éteinte. Les fichiers de vos
dossiers ne sont jamais copiés.

- **Place.** Un cinquième de ce qui est libre sur le disque, sauf si vous donnez
  une taille dans *Réglages › Jeux gardés*. Un dixième du disque reste toujours
  libre, quelle que soit la taille donnée.
- **Quand il n'y a plus de place.** Les jeux demandés par le moins de consoles
  ces derniers temps partent d'abord, jamais un jeu en cours de téléchargement.
  Un jeu moins demandé que tous ceux qui sont gardés est transmis sans être
  gardé.
- **Toujours ici.** Épinglez un jeu sur sa page de la *Bibliothèque* : le jeu,
  sa dernière mise à jour et ses DLC sont lus avant qu'on les demande, et ne
  laissent jamais leur place. *Bibliothèque › Jeux gardés* dit ce qui est ici,
  et pourquoi.
- **Nouvelles mises à jour.** La mise à jour d'un jeu que trois consoles ou plus
  possèdent est lue ici la nuit, entre 1 h et 7 h, pour que personne n'attende
  la boutique. Donnez d'autres heures avec `ahead_from` et `ahead_to` (deux fois
  la même : à tout moment), ou `ahead = false`.
- **Un dossier lent.** Un dossier sur un NAS au bout d'un réseau lent peut être
  gardé comme une boutique : *Ce dossier est lent* dans *Sources*, ou
  `slow = true` dans son `[[sources]]`.
- **Où.** Dans `cache/`, dans le dossier d'état. Si beaucoup de consoles
  téléchargent chez vous, donnez un dossier sur un disque rapide (dans un
  conteneur, montez-le d'abord) plutôt qu'un partage réseau.
- **Sauvegardes.** Les jeux gardés n'y sont pas : les boutiques les ont
  toujours. Laissez `cache/` de côté si vous copiez vous-même le dossier d'état.

```toml
[cache]
enabled = true
gib = 0                      # 0 : un cinquième de ce qui est libre
ahead = true                 # les nouvelles mises à jour, avant qu'on les demande
ahead_from = 1               # entre ces heures
ahead_to = 7
directory = "/data/games"    # facultatif
```

Couper ce réglage, ou choisir un autre dossier, supprime ce qui était gardé.

### Un serveur RomM

Si le pont peut monter la bibliothèque de RomM en lecture seule, ajoutez son
`roms/switch` comme dossier : c'est le plus rapide, et cela marche même RomM
éteint. Sinon, ajoutez RomM lui-même (5.3 ou plus récent) :

1. Dans RomM, créez un utilisateur pour le pont, sans le rôle d'administrateur,
   et un jeton d'API pour lui avec deux droits et pas plus : `roms.read` et
   `platforms.read`.
2. Placez le jeton dans une variable d'environnement du pont et indiquez le nom
   de cette variable dans *Sources* (`token_env`). Le jeton lui-même n'est
   écrit ni dans la configuration ni dans un journal.

La première lecture fait passer une fois toute la bibliothèque Switch par le
pont, à la vitesse `remote_rate`, pour calculer les empreintes, et RomM note
chaque fichier comme un téléchargement dans son propre journal. Quand RomM est
éteint, les autres sources continuent normalement et ses jeux se téléchargent
de nouveau dès son retour. Les paquets coupés en morceaux, les archives et les
homebrews sont laissés de côté : *Fichiers ignorés* dit pourquoi pour chacun. Un
`.nup` est servi comme depuis un dossier, dès que le pont a lu son en-tête.

Un jeu dont le nom ne porte pas d'identifiant de titre est reconnu par
l'en-tête de son paquet, que le pont lit en quelques petites requêtes (RomM
note chacune comme un téléchargement). Cela vaut pour toutes les boutiques et
ne demande aucune clé. Une copie de cartouche (XCI) et un paquet sans ticket ne
disent en général pas de quel jeu il s'agit : ajoutez `[identifiant de titre]`
à leur nom. Ou, si vous êtes administrateur, appuyez sur *Choisir le jeu* dans
*Bibliothèque › Fichiers ignorés* : cherchez-le par son nom ou saisissez son
identifiant, et dites si le fichier est le jeu, une mise à jour ou un DLC. Le
fichier n'est pas modifié. Le choix tient jusqu'à ce que vous le retiriez ou
que le fichier soit remplacé, n'est pas utilisé si le fichier se révèle dire un
autre jeu, et il est dans la sauvegarde.

Le pont reprend aussi ce que vous avez choisi dans RomM pour chaque jeu : nom,
texte, genres, éditeur, date, jaquette, captures et âges conseillés. Ces fiches
passent avant ce que dit Atlas ; quand plusieurs sources décrivent un jeu,
chaque champ vient de la première qui l'a, dans l'ordre de *Sources*. Un nom que
RomM a seulement lu dans le fichier n'est pas repris, et un âge ne compte que si
RomM nomme l'organisme qui l'a donné. Les images passent par le pont, et le
jeton ne va jamais sur une console ni un téléphone.

Si le dossier de RomM est déjà une source, ajoutez aussi RomM et cochez *Ne
prendre que les fiches et les jaquettes* (`files = false`) : les fichiers se
lisent alors sur le disque, et seules les fiches sont demandées à RomM. Un
bouton de *Sources* permet de passer de l'un à l'autre plus tard.

### Un autre pont, ou un serveur Lantern

Votre pont peut montrer les jeux d'un autre : celui d'un proche, ou le vôtre
ailleurs. Dans *Sources*, choisissez *Un autre pont, ou un serveur Lantern*,
donnez son adresse `https://` et appuyez sur *Ajouter*. La page montre un code
: quelqu'un qui gère l'autre serveur l'approuve dans *Appairages*, pour le
compte de son choix. Avec une invitation, collez plutôt son lien : il n'y a
rien à approuver.

Votre pont a alors les droits de ce compte et pas plus : une limite d'âge, une
suspension ou un jeu caché là-bas compte ici, et quand l'accès est retiré, ses
jeux quittent aussitôt votre bibliothèque. Quand l'autre serveur est seulement
éteint, ses jeux restent listés, et ceux qui sont gardés ici continuent d'être
envoyés.

Un jeu ne passe que par un seul pont : ceux que l'autre prend à un autre
serveur encore sont laissés de côté, et deux ponts peuvent donc se lire l'un
l'autre. Un pont ouvert à tous (`public`) n'en lit aucun autre. L'accès est
scellé dans `links.json`, à côté des réglages. La copie complète le contient,
le zip non : après la restauration d'un zip, connectez de nouveau.

Si ce pont est à quelqu'un d'autre, dites-le en l'ajoutant : personne ne voit
ses jeux tant que vous n'avez pas choisi qui. La page *Ponts reliés* dit, pour
chaque pont, ce que vous lui donnez, ce que vous recevez et qui le voit, et
coupe le lien. [Comment marchent les ponts reliés](linked-bridges.md) (en
anglais).

Un autre pont peut aussi être le **miroir** du vôtre, ou le vôtre le sien : il
garde des copies des jeux que les consoles demandent le plus, et les donne
lui-même. Sur la carte de la source, *Servir ses fichiers en miroir*; sur le
pont à qui sont les jeux, *Sources › Miroirs*, puis *Accepter*. Une machine
peut aussi ne faire que cela. N'acceptez qu'une machine de confiance : elle
garde des jeux entiers. [Comment marchent les miroirs](mirrors.md) (en
anglais).

Quand votre pont est en panne, une console continue de prendre ses jeux chez
vos miroirs, avec un **laissez-passer** reçu à sa dernière visite, valable 7
jours. Il ne se rappelle pas : une console que vous révoquez peut continuer
jusqu'à la fin du sien, chez un miroir qui ne joint pas votre pont. Le nombre
de jours est dans *Réglages › Quand ce pont est en panne*. Après une
restauration, les laissez-passer déjà donnés ne valent plus rien. [Ce que les
consoles trouvent encore](mirrors.md#while-your-bridge-is-down) (en anglais).

Deux ponts peuvent aussi se **remplacer** l'un l'autre : chacun laisse chez
l'autre une copie scellée de lui-même, et le jour où une machine tombe en
panne, l'autre redémarre son pont, avec les mêmes comptes et les mêmes
consoles. Choisissez ce que vous laissez dans *Sources › Secours*, et faites-le
accepter là-bas. Personne ne prend le relais tout seul : il faut votre clé de
récupération (section 2). [Comment marche le secours](standby.md) (en anglais).

### Les homebrews de Bivouac et d'autres sources

*Homebrew* lit une fois par jour
[Bivouac](https://boreale-labs.github.io/Bivouac/), une liste publique de
homebrews. Rien n'en arrive aux consoles avant que vous le choisissiez :
*Choisir des homebrews* montre chacun avec d'abord ses risques connus, puis son
niveau, ce qu'il lui faut, et quoi utiliser à la place quand son auteur a
arrêté. Celui qui peut abîmer une console ou l'ouvrir à d'autres n'est proposé
qu'une fois cochée la case qui dit que vous avez lu pourquoi.

Le pont prend chaque fichier une seule fois chez son auteur, vérifie sa taille
et son SHA-256, le garde, et le sert à toutes les consoles depuis son propre
disque. Un fichier qui n'est pas celui décrit n'est pas servi. Si un risque
grave est connu plus tard, le homebrew est retiré des consoles et *Accueil* le
dit : c'est vous qui décidez.

*Ce qu'elle propose d'elle-même* permet de tout proposer à partir d'un niveau;
ceux qui ont un risque connu restent de côté, sauf si vous dites le contraire.
*Désactiver* arrête la lecture et garde vos choix.

*Ajouter une source* prend l'adresse de toute autre source au même format
ouvert. La page montre d'abord son nom et son hôte : seul celui qui la publie
en répond. Une adresse de votre propre réseau est refusée, sauf si vous dites
qu'elle est à vous. Certains homebrews s'installent à la main, parce que leurs
fichiers vont là où un serveur n'a pas le droit d'écrire : leur page le dit.
Vos choix sont dans `homebrew-choices.json`, que les deux sauvegardes
contiennent.

## 5. Mises à jour

Aucune version n'est encore publiée : une mise à jour consiste donc à récupérer
une image de développement plus récente.

1. Faites une sauvegarde (section 2).
2. Téléchargez-la : `docker compose pull`.
3. Redémarrez : `docker compose up -d`.

`dev` avance à chaque changement. Pour choisir quand mettre à jour, ou revenir
en arrière si une image ne fonctionne plus, indiquez l'image d'un commit,
`ghcr.io/boreale-labs/lantern-bridge:sha-<commit>` (les sept premiers
caractères); elle est conservée 30 jours. À partir d'un clone, exécutez plutôt
`git pull && git submodule update --init --recursive`, puis redémarrez.

Les réglages enregistrés dans les pages s'appliquent sans redémarrage. Seuls
l'adresse et le port d'écoute du serveur (`--host`, `--port`) en exigent un. Avant
une mise à jour, conservez une sauvegarde que vous pouvez restaurer : la
restauration refuse une archive dont le schéma est plus récent, de sorte qu'un
retour à une version antérieure suppose de restaurer une archive créée par cette
version.

Le pont interroge GitHub une fois par jour pour savoir s'il existe une version
plus récente et l'indique dans *Accueil* (`update_check = false` désactive
cette fonction). Il ne télécharge rien.

### Pendant que vous travaillez sur le serveur

Pour changer un disque ou déplacer les jeux, mettez le pont en maintenance plutôt
que de l'arrêter. Les consoles en sont avisées, gardent leur bibliothèque, laissent
leurs téléchargements en attente et reprennent d'elles-mêmes ensuite, quelques-unes
à la fois.

Commencez-la, prévoyez-la ou terminez-la sur la page *Santé et journaux ›
Maintenance* : sa durée, quelques mots pour les joueurs, et combien de consoles
téléchargent. Tant qu'elle dure, chaque page le dit en haut. La commande fait la
même chose :

```sh
docker exec bridge lantern-bridge maintenance on --for 2h --text "De retour à 23 h"
docker exec bridge lantern-bridge maintenance on --at 21:00 --until 23:00
docker exec bridge lantern-bridge maintenance status
docker exec bridge lantern-bridge maintenance off
```

- Ce qui se téléchargeait continue 15 minutes (`--grace`), puis attend.
- La maintenance se termine d'elle-même à la fin que vous donnez, sauf avec
  `--stay`. Sans fin, elle se termine au bout de 24 heures. Un redémarrage n'y
  change rien.
- Les pages, `/healthz` et l'API restent ouvertes, et une console dont le compte a
  le droit `admin` lit toujours la bibliothèque.
- Une source qui ne répond pas pendant ce temps ne crée pas d'incident et n'envoie
  aucune alerte avant la fin. Un disque plein ou défaillant est toujours signalé
  immédiatement.
- Ceux qui l'ont choisi dans *Mes notifications* sont prévenus un jour avant
  (`--warn 1h`, `--warn never`), de nouveau si l'horaire change, et à la fin si leur
  console a dû attendre.
- Laissez le pont en marche si vous le pouvez : une console qui ne trouve rien du
  tout ne peut pas savoir pourquoi.

## 6. Accès aux pages d'administration

Au premier démarrage, un **code de configuration** à usage unique est inscrit dans
le journal (cherchez `setup code`). Saisissez-le avec le nom du propriétaire et un
mot de passe robuste. `/admin/start` accompagne un pont vide jusqu'à sa première
source, sa première lecture et son premier jumelage. Il demande d'abord à quoi sert le pont, et un pont sans jeux n'a aucune source à donner. Ensuite :

- **Rôles.** Le rôle lecture seule voit *Accueil*, la bibliothèque et
  l'activité; le gestionnaire ajoute le journal, les appareils et les comptes;
  l'administrateur ajoute les sources, les réglages, les journaux techniques et
  la page développeur; le propriétaire ajoute la création et l'attribution des
  rôles, la sauvegarde ainsi que l'exportation et l'importation des réglages.
  Attribuez à chaque compte le rôle le moins élevé dont il a besoin, et retirez
  son rôle à qui n'en a plus besoin. Le propriétaire peut aussi créer d'autres
  rôles à partir des permissions choisies (*Réglages › Rôles*), et les attribuer
  à des comptes ou aux groupes d'une authentification unique; nul ne donne un
  droit qu'il n'a pas.
- **Sessions.** *Réglages › Sessions* indique qui est connecté et à partir d'où.
  Mettez fin à toute session que vous ne reconnaissez pas; une session se termine
  d'elle-même après 30 minutes d'inactivité (8 heures au maximum).
- **Limites de connexion.** Cinq mots de passe erronés en cinq minutes à partir
  d'une même adresse, ou trente en quinze minutes pour un même nom, bloquent les
  tentatives suivantes pendant un certain temps; le journal consigne le blocage
  sans l'adresse.
- **Double authentification.** Chacun peut l'activer pour soi, dans *Mon compte*
  ou *Sécurité* : après le mot de passe, les pages demandent un code à six
  chiffres d'une application d'authentification ou d'un gestionnaire de mots de
  passe comme 1Password. Dix codes de secours, montrés une fois, remplacent un
  téléphone perdu. *Réglages › Double authentification* la rend obligatoire pour
  les comptes qui ont un rôle, ou pour tout le monde, après le délai que vous
  donnez (`[two_factor]`). Les consoles et les jetons de l'API ne sont pas
  concernés. Un changement important (rôles, accès, jetons, sauvegarde)
  redemande le mot de passe ou le code dix minutes après la connexion. Pour qui
  a tout perdu, un administrateur réinitialise le compte dans son onglet *Accès*
  (quelqu'un qui n'a pas moins de droits que lui, quand ce compte a un rôle) ;
  depuis la machine, `lantern-bridge account reset-two-factor <nom>`. L'horloge
  de la machine doit être à l'heure. Les secrets sont scellés avec `seal.key`, à
  côté des réglages et dans aucune sauvegarde ; `LANTERN_BRIDGE_SEAL_KEY` nomme
  un autre fichier (32 octets aléatoires en base64) pour la garder ailleurs.
  Sans sa clé, les codes ne marchent plus, et les codes de secours marchent
  encore.
- **Clés d'accès (passkeys).** Dans les mêmes pages, chacun peut ajouter des
  clés d'accès : elles connectent avec une empreinte, un visage ou un code
  PIN, sans mot de passe ni code, et un gestionnaire de mots de passe comme
  1Password les garde sur tous vos appareils. Il faut ouvrir les pages en
  https et par un nom, avec un certificat que le navigateur accepte sans
  avertissement : une adresse IP ou du http ne conviennent pas. Une clé
  d'accès est liée à ce nom : si le serveur en change, connectez-vous avec le
  mot de passe et ajoutez-en une nouvelle. Derrière un mandataire, configurez
  `trusted_proxies`, pour que le serveur connaisse le nom ouvert. Les
  commandes ci-dessus et la réinitialisation dans les pages retirent aussi les
  clés d'accès.
- **Connexion par un fournisseur.** Avec un mandataire d'authentification,
  configurez `[sign_in.proxy]` et `trusted_proxies` (le mode refuse de démarrer
  sans ce dernier). Avec OpenID Connect, configurez `[sign_in.oidc]` avec
  `issuer`, `client_id`, `secret_env` et `public_url`; l'adresse de redirection
  chez le fournisseur est `<public_url>/admin/login/oidc/callback`. Associez les
  groupes du fournisseur à des rôles dans `[sign_in.roles]`, et définissez
  `local = false` une fois que tout le monde se connecte par l'extérieur, afin
  qu'aucun formulaire de mot de passe ne soit proposé. Une personne venue de
  l'extérieur entre avec le rôle de ses groupes ; *Mon compte* lui permet de
  créer son compte, lié à ce que le fournisseur ou le mandataire dit d'elle et
  jamais à un nom, et un compte qui existe se lie depuis sa page *Sécurité*.
- **Le journal** consigne les changements (qui, quoi, quand) sans chemins ni
  secrets. Exportez-le à partir des pages (`/admin/activity/export`) lorsque
  vous devez le conserver. Il est sur la page *Activité*, sous ce qui est en
  cours, et six filtres le trient : fichiers, consoles, comptes, messages,
  connexions, pont. L'onglet *Trafic* montre les débits, les machines et les
  derniers jours.

### Inviter quelqu'un

- **Un seul formulaire.** *Comptes › Inviter quelqu'un* demande un nom et ce
  que la personne peut faire, et crée le compte et son invitation ensemble.
  Pour quelqu'un qui a déjà un compte, prenez *Ajouter une console* sur sa page
  : la console reçoit les droits de ce compte.
- **Ce qu'il faut donner.** La page montre ensuite l'adresse du serveur, un
  code, et un QR code qui ouvre les deux sur un téléphone. Une invitation vaut
  pour une console et sept jours, sauf si vous changez cela dans *Options*. Qui
  a le code peut s'en servir : ne le donnez qu'à cette personne ; *Révoquer
  cette invitation* l'arrête tout de suite.
- **L'adresse est celle où vous avez ouvert les pages.** Ouvrez-les à l'adresse
  qu'utilisent les consoles, pas à `localhost` : la page le dit quand elle n'a
  pas d'adresse à donner.
- **Elle suit la console.** Laissez la page ouverte : elle dit quand la console
  s'est appairée.

### Les pages des comptes

- **Ouvrir un compte à sa personne.** Sur l'onglet *Accès* de la page du
  compte, *Créer un lien* donne un lien qui sert une seule fois, dans les sept
  jours. La personne y choisit un mot de passe, ou se connecte par votre
  fournisseur OpenID Connect. Sur `/account`, elle voit ses appareils et son
  activité, et approuve elle-même un nouvel appareil, dans la limite des droits
  du compte. Elle n'accède jamais à `/admin/`.
- **Prendre un certificat accepté par les navigateurs.** Ces pages répondent
  partout où la bibliothèque répond, avec ou sans `admin_lan_only`, et refusent
  `http://` depuis une autre machine. Donnez au proxy un certificat d'une
  autorité publique ; pour un serveur joignable seulement sur votre réseau, le
  défi DNS de l'autorité en donne un sans ouvrir de port. Personne ne devrait
  taper un mot de passe après un avertissement du navigateur : approuvez
  vous-même l'appareil, ou donnez un code d'invitation.
- **Fournisseur.** Avec OpenID Connect, déclarez aussi
  `<public_url>/account/login/oidc/callback` comme adresse de retour.
- **Page de statut.** `/status` dit aux personnes si le pont fonctionne : chaque
  service, depuis quand, et les incidents récents, sans adresse, fichier,
  version ni nom. Toute personne connectée à un compte la voit ; *Réglages ›
  Accès* (`status_page` : `accounts`, `everyone` ou `admins`) l'ouvre à tout le
  monde ou la garde pour les administrateurs, qui l'ont avec les détails dans
  *Santé et journaux*.
- **Activité.** `[account_pages]` contient `activity_days` (30 par défaut, de 0
  à 90 ; 0 ne garde rien) et `enabled` (`false` ferme les pages). Pour chaque
  téléchargement, la liste contient aussi les versions et la date du dernier
  téléchargement de chacune ; la page le dit. Les pages d'administration ne
  montrent pas cette liste, mais elle est dans `diary.sqlite3`, que vous pouvez
  ouvrir : dites-le aux personnes qui utilisent le serveur. Avec leur accord,
  *Statistiques* lit les téléchargements qu'elle contient (voir *Télémétrie*).
  La même page montre à chaque personne combien ses consoles ont reçu, à quelle
  vitesse, et ce qui les a retenues du côté du serveur, sur 24 heures, 7 jours
  ou toute la durée gardée ; *Effacer mon activité* l'efface aussi.
- **Une copie de leurs données.** *Télécharger une copie*, sur leur page, donne
  tout ce que le pont garde sur le compte dans un fichier ZIP : appareils,
  activité, messages, demandes, sauvegardes de parties, sauvegardes d'apps et
  télémétrie. Il ne contient ni mot de passe ni code, et ne nomme aucun
  administrateur. Il contient la dernière adresse réseau de chaque appareil, et
  toutes les personnes qui partagent le compte peuvent le prendre.
- **Sur la console.** Une app Lantern qui demande le droit `account` montre le
  même compte, les mêmes appareils et la même activité, et peut effacer
  l'activité. *Complet* et *Enfant* ont ce droit, pas *Invité*. Un appareil
  appairé avant que son app le demande doit s'appairer de nouveau. Tout appareil
  peut se déconnecter lui-même : son accès prend fin sur le serveur aussi.
- **Sauvegarde.** La sauvegarde ne contient ni les mots de passe
  (`people.json`) ni l'activité. Après une restauration, donnez de nouveaux
  liens.

### Messages

- **Ce que c'est.** Une personne vous écrit depuis son app Lantern ou depuis
  `/account`, et vous répondez dans *Messages*. Vous pouvez aussi annoncer
  quelque chose à tous les comptes. Les administrateurs et le propriétaire
  lisent ces conversations ; les gestionnaires et les comptes en lecture seule,
  non. Chaque compte ne voit que la sienne.
- **Au-delà du texte.** Un message peut avoir un titre, des mots en gras, des
  listes, une image et une priorité, et s'afficher dans la liste, en
  notification, en bannière ou en plein écran. Jusqu'à trois boutons ouvrent un
  jeu, une mise à jour, un homebrew, un écran de l'app ou un lien, ou posent une
  question : *Messages* compte alors les réponses et dit qui les a données. Un
  aperçu montre le résultat avant l'envoi. Une app qui ne sait pas afficher tout
  cela montre le texte. `rich = false` dans `[messages]` le désactive.
- **L'éditeur.** *Nouveau message* montre le texte tel qu'il sera (on peut le
  coller d'ailleurs, et annuler), avec l'écran de la console à côté, sombre ou
  clair, et ce qui manque avant l'envoi. Ce que vous écrivez est gardé sur le
  pont au fil de la frappe, pour vous seul : vos brouillons attendent dans *À
  envoyer*, et sont effacés quand personne n'y touche pendant `days` jours.
- **Essayer d'abord.** *Me l'envoyer d'abord* donne le message au compte que
  vous choisissez, et à personne d'autre. Quand quelqu'un répond à une question,
  les notifications et les alertes de l'appareil le disent, jamais ce qui a été
  répondu.
- **Plus tard.** *Quand il part* prend un jour et une heure, dans votre fuseau
  horaire. Les destinataires sont choisis au moment du départ. Si le pont est
  éteint à ce moment, il envoie le message à son retour, jusqu'à une heure de
  retard ; au-delà, le message attend votre décision dans *À envoyer*. Un
  redémarrage ne l'envoie jamais deux fois.
- **Dix secondes pour annuler.** Ce que vous envoyez depuis l'éditeur part dix
  secondes plus tard : *Annuler l'envoi* en refait un brouillon. Les autres
  administrateurs voient dans *À envoyer* ce qui attend, et peuvent l'arrêter.
- **Modèles.** *Garder comme modèle* garde le texte, les boutons et l'affichage,
  pour commencer un autre message. Quatre sont fournis avec le pont. Les modèles
  sont dans la sauvegarde ; les brouillons et ce qui attend n'y sont pas.
- **Vu ou non.** *Messages envoyés* montre pour chaque annonce qui l'a vue et
  qui a répondu, et *Statistiques* en fait le bilan. Seules les personnes qui
  acceptent disent ce qu'elles ont vu, dans leur app ou avec *Dire quels
  messages j'ai vus* sur leur page : le compte et la minute, rien d'autre. Les
  autres sont « inconnus », jamais « pas vu ». *Arrêter et effacer* efface ce
  qui a été dit. `views = false`, ou la désactivation des messages, efface
  toutes les vues et tous les accords.
- **Relancer.** Sous un message de *Messages envoyés*, des boutons écrivent à
  ceux qui ne l'ont pas vu, qui n'ont pas répondu ou qui ont donné une réponse
  : ils ouvrent *Écrire aux consoles de votre choix* avec ce filtre, et il
  reste à écrire. Rien ne part jamais tout seul. Une relance n'atteint que les
  personnes qui ont aussi accepté d'être choisies pour des messages, dans la
  télémétrie de leur console ; leur nombre est sur le bouton. « Pas vu » ne se
  dit que de celles qui partagent leurs vues. Si vous y ajoutez un autre
  filtre, les consoles à ne pas nommer ne sont plus regardées : les deux
  ensemble diraient qui c'est.
- **Qui peut écrire.** Un nouveau compte avec le préréglage *Complet* ou
  *Enfant*. Un compte créé avant les messages n'a pas ce droit tant que vous
  ne l'avez pas coché dans *Messages*, et ses appareils doivent ensuite se
  jumeler de nouveau : un appareil jumelé ne gagne jamais un droit tout seul.
  Une invitation créée avant garde les droits qu'elle avait.
- **Être prévenu.** Le journal, les notifications et MQTT disent qui a écrit
  et depuis quel appareil, jamais le texte.
- **Limites.** `[messages]` contient `enabled` (`false` les désactive), `days`
  (90 par défaut, de 1 à 365 : un message est effacé ensuite), `kept` (500 par
  conversation), `per_minute` (10) et `per_day` (100) pour ce qu'un compte
  peut écrire.
- **Effacement et sauvegarde.** Supprimer un compte efface ses messages. La
  sauvegarde n'en contient aucun (`messages.sqlite3`, `messages-handled.json`,
  `sendings.sqlite3`, `outbox.sqlite3`) : après une restauration sur une
  nouvelle machine, les conversations sont perdues.

### Demandes de jeux

- **Qui demande quoi.** Une app Lantern peut demander un jeu que la
  bibliothèque n'a pas. *Demandes de jeux*, dans le menu, a une ligne par jeu,
  avec qui l'a demandé et quand; *Accueil* montre les dernières. La page d'un
  compte a ses propres demandes, et la personne les voit sur `/account`, où
  elle peut en retirer une.
- **Répondre.** *Refuser* laisse la place d'un mot d'explication, *Écrire*
  ouvre un message, et *Marquer comme ajouté* sert pour un jeu que le pont ne
  voit pas. Chaque réponse va à tous ceux qui ont demandé, ou à une seule
  personne depuis la page de son compte, et elle est définitive. Une demande se
  ferme toute seule quand le jeu arrive dans la bibliothèque.
- **Qui peut demander.** Un compte qui a le droit de demander des jeux : les
  préréglages *Complet* et *Enfant* l'ont, *Invité* non.
- **Demander à un proche.** *Demander à un proche* passe une demande au pont de
  quelqu'un d'autre, une à la fois : il lit le nom du jeu et celui de votre
  pont, jamais qui l'a demandé. Un pont relié qui vous demande un jeu a sa
  propre ligne. [Comment ça marche](linked-bridges.md#ask-a-friend-for-a-game)
  (en anglais).
- **Tout désactiver.** `enabled = false` dans `[requests]`, ou *Réglages ›
  Demandes de jeux* : plus personne ne peut demander et les pages
  disparaissent. Ce qui a été demandé est gardé jusqu'à ce que vous réactiviez.
- **Effacement et sauvegarde.** Le pont garde qui a demandé quel jeu, quand, et
  la réponse, dans `requests.sqlite3`. Supprimer un compte efface ses demandes.
  La sauvegarde n'en contient aucune.

### Souhaits, et jeux choisis sur un site

- **Les souhaits.** Chaque personne a une liste de jeux à garder en tête, *Mes
  souhaits* sur `/account`. Une console qui synchronise ses souhaits avec ce
  serveur montre la même liste. Vous ne la voyez pas dans l'administration.
- **Quand un jeu souhaité sort.** *Mes souhaits* montre le jour de sortie de chaque jeu, ou le mois, le trimestre ou l'année annoncés, avec un lien vers sa page dans l'eShop. Qui a choisi *Un jeu souhaité est sorti* dans *Mes notifications* est prévenu une fois, le jour de l'eShop de sa langue (Europe, Amérique ou Japon), sinon le plus proche connu : sur la page, sur ses appareils, par courriel ou dans le résumé. Le premier souhait l'active, sur la page et sur les appareils. Seul un jour précis est annoncé, une date qui bouge n'est pas redite, et un jeu déjà sorti quand on l'a souhaité n'est jamais annoncé. Un courriel nomme le jeu : le service qui le transporte lit ce nom ; une notification d'appareil ne nomme rien. Les dates sont celles d'Atlas (`platforms/switch/dates.json`), lues une fois par jour et comparées sur le pont : rien d'un souhait n'en sort. Avec `atlas = false`, rien de cela n'apparaît.
- **La domotique.** Quand l'un de vos [webhooks](webhooks.md) reçoit *Jeu souhaité sorti*, ou que l'API est active, *Mes notifications* propose à chacun de la prévenir aussi. C'est désactivé tant que la case n'est pas cochée, et l'événement nomme alors son compte et le jeu.
- **Les jeux à venir.** *À venir*, à côté de *Mes souhaits*, liste les jeux annoncés par Atlas, mois par mois, puis ceux dont seul le trimestre ou l'année est connu, avec leur jaquette, leur page dans l'eShop et un bouton pour les ajouter aux souhaits.
- **Suivre un jeu ou une série.** *Mes suivis*, sur `/account`, prévient
  une personne des mises à jour et des DLC d'un jeu, ou des nouveaux jeux d'une
  série ; un jeu de ses souhaits annonce son arrivée. Chacun choisit où, dans
  *Mes notifications*. Beaucoup de fichiers arrivés ensemble font un seul
  message, et un jeu au-dessus de la limite d'âge la plus stricte, celle du
  compte ou de ses consoles, n'est jamais annoncé.
- **Pour vous.** L'accueil de `/account` suggère des jeux de ce serveur
  proches de ceux auxquels la personne joue, qu'elle a téléchargés ici ou
  qu'elle suit, avec la raison. Le calcul est celui des apps sur console : proximité (Atlas), série, studio, genres, notoriété et notes. Ce à quoi elle
  joue et ce qu'elle a viennent de la télémétrie que ses consoles partagent,
  jamais d'une app acceptée pour les seuls classements, et plus une fois la
  télémétrie désactivée. Elle seule voit la liste. Un jeu que sa limite d'âge
  cache n'est jamais proposé ni nommé. Elle peut écarter un jeu ou masquer la
  section.
- **La page d'un jeu.** Sur `/account`, elle dit d'abord laquelle de leurs
  consoles a le jeu, dans quelle version, et ce qui reste à installer, puis la
  place qu'il prend et combien de temps une console attendrait. Elle ne connaît
  que les consoles dont l'app Lantern le lui dit. La vôtre, dans
  *Bibliothèque*, dit combien de consoles ont le jeu et combien l'ont
  téléchargé en 30 jours, jamais lesquelles ni à qui elles sont, et mène à sa
  page sur Atlas.
  Une console dont le système est plus ancien que ce qu'elle prendrait, le
  jeu ou sa mise à jour, y est signalée, et à côté du bouton d'envoi, avec
  les deux versions ; la vôtre dit combien il y en a. Il faut un paquet qui
  indique ou implique un système, et une console qui partage le sien.
  La page du jeu renvoie alors, sur Bivouac, vers Goldleaf (retirer une mise
  à jour installée) et Sphaira (des options qui abaissent l'exigence).
- **Envoyer un jeu à une console.** Sur la page d'un jeu que vous avez,
  *Envoyer à une console* laisse choisir une de ses propres consoles, ou
  toutes. La console vient chercher le jeu à la prochaine ouverture de son app
  Lantern, et demande avant de le télécharger, sauf si son propriétaire en a
  décidé autrement là-bas. *Mes envois* dit ce qui attend, ce qui est installé
  et ce qui a été refusé ou a échoué, et permet d'annuler. L'app de la console
  doit savoir le faire ; une console appairée avant doit l'être de nouveau. Un
  jeu attend 30 jours au plus et ne passe jamais une limite d'âge. *Réglages ›
  Envoyer des jeux à ses consoles* désactive le tout. Les envois sont dans
  `pickups.sqlite3` et ne regardent que leur auteur : vous ne les voyez pas.
  Supprimer un compte efface les siens, et la sauvegarde n'en contient aucun.
- **Arriver depuis un site.** Un site qui présente des jeux peut mener à l'un
  d'eux sur votre serveur, à l'adresse
  `/.well-known/lantern-title?platform=switch&title_id=0100ABCD00010000`. La
  personne se connecte et retrouve le jeu : si votre serveur l'a, un bouton
  pour vous le demander et un autre pour l'ajouter à ses souhaits. Ouvrir le
  lien ne change rien, et le site n'en sait rien. Un jeu au-dessus de la
  limite d'âge d'un compte se présente comme un jeu que vous n'avez pas.
- **Envoyer sa liste à un site.** Un site comme
  [Atlas](https://atlas.boreale.dev) peut dire quels jeux sont déjà sur votre
  serveur, une fois que la personne lui a envoyé sa liste : elle part du site,
  se connecte, puis appuie sur un bouton qui nomme le site. Celui-ci reçoit
  les numéros des jeux qu'elle voit, rien d'autre, et les garde dans son
  navigateur. *Réglages › Sites web*, ou `[sites]` avec `enabled` et
  `origins`, dit quels sites peuvent demander. C'est désactivé tant que vous
  ne l'activez pas, sauf si votre bibliothèque est ouverte à tous.
- **Garder sa propre liste pour un site.** Une personne qui marque des jeux
  sur un tel site (joués, possédés, souhaités) peut faire garder cette liste
  par son compte ici, pour la retrouver sur ses autres appareils. Elle part du
  site, se connecte et appuie sur un bouton qui le nomme ; le site réunit
  alors la liste de cet appareil et celle gardée ici. Le site reçoit cette
  liste et rien d'autre, et ne lit rien de lui-même : la personne appuie sur
  le bouton à chaque fois. Elle voit ce qui est gardé, et l'efface, dans *Mon
  compte*. Le même réglage dit quels sites peuvent demander. Les listes sont
  dans `site-lists.sqlite3` et ne regardent que leur auteur : les pages ne
  vous les montrent pas. Supprimer un compte efface les siennes, et seule la
  copie complète les contient.
- **Tout désactiver.** Le lien ne répond que si les pages personnelles des
  comptes sont activées.
- **Effacement et sauvegarde.** Les souhaits, et ce que chaque console dit
  avoir installé, sont dans `sync.sqlite3`. Supprimer un compte efface les
  siens. La sauvegarde n'en contient aucun.

### Services

*Réglages › Services* montre tout ce que fait le bridge, une carte par service avec ses sous-services. Les demandes de jeux, les jeux envoyés à une console, les jeux gardés, les messages, les fils RSS, la télémétrie, l'historique, les classements et les métriques s'y allument et s'y ferment; les sauvegardes d'applis et de jeu s'y règlent sur *Désactivé*, *Facultatif* (par défaut), *Proposé* ou *Exigé*; le reste dit s'il est actif et mène à sa propre page. Ce qui est fermé quitte les menus. Ce que les personnes ont enregistré reste, et peut toujours être repris et effacé. Une console qui demande un service exigé et dont l'utilisateur le refuse ne s'appaire pas; celles déjà appairées ne sont jamais bloquées, et une application trop ancienne pour le demander est invitée à se mettre à jour. *Temps de jeu partagé*, sous *Foyer*, est nouveau et fermé : ouvert (*Facultatif* ou *Proposé*), les consoles d'un même compte se disent le temps joué, scellé, que le bridge ne peut pas lire. Le fermer efface ce qu'elles ont partagé. *Jeux* a aussi son interrupteur : fermé, le bridge n'a plus de bibliothèque. Aucune source n'est lue, les consoles ne se voient offrir aucun jeu (homebrew, sauvegardes et le reste continuent), et les demandes, les envois, les souhaits, la triche, les arrivées, les bridges reliés et les miroirs s'arrêtent avec. Vos fichiers de jeux ne sont pas touchés, et tout revient avec l'interrupteur. *Jeux* et *Homebrew* fermés tous les deux, *Téléchargements* l'est aussi, et la page dit combien de jeux gardés cela supprime.

### Sauvegardes d'apps

- **Ce que c'est.** Une app de la console (un homebrew qui parle Lantern) peut
  garder ici une sauvegarde de ses propres données : ses réglages, ce qu'elle
  a enregistré. Elle la chiffre d'abord sur la console, avec une clé que le
  pont n'a jamais. *Sauvegardes d'apps* vous montre qui en garde combien, leur
  taille et la date de la dernière, jamais leur contenu. Chacun voit et efface
  les siennes dans `/account/app-backups`.
- **Qui peut.** Un nouveau compte avec le préréglage *Complet* ou *Enfant*. Un
  compte créé avant n'a pas ce droit tant que vous ne l'avez pas coché dans
  *Sauvegardes d'apps*, et ses appareils doivent ensuite se jumeler de
  nouveau. Sur la console, la personne doit encore activer la sauvegarde dans
  l'app. Après la mise à jour qui les apporte, *Accueil* le dit
  jusqu'à ce que vous appuyiez sur *Compris*.
- **Limites.** `[app_backups]` contient `size_mib` (8, la plus grosse
  sauvegarde), `kept` (10 par app et par console : la plus ancienne s'en va),
  `device_mib` (128 pour une console), `account_mib` (256) et `account_kept`
  (200) pour un compte. Au-delà, une nouvelle sauvegarde est refusée tant que
  rien n'est effacé.
- **Désactivation.** Avec `enabled = false`, aucune nouvelle sauvegarde n'est
  prise. Celles qui sont là peuvent encore être reprises et effacées par leurs
  propriétaires; quand il n'en reste plus, les apps ne voient plus la
  fonction.
- **Effacement et sauvegarde.** Supprimer un compte efface ses sauvegardes
  d'apps. Vous pouvez aussi les effacer toutes depuis la page du compte : le
  compte et ses appareils restent. Ce que laisse un compte disparu (après une
  restauration, par exemple) reste affiché dans *Sauvegardes d'apps*, où vous
  l'effacez. Elles sont dans le dossier `app-backups`, à côté des autres
  fichiers du pont, et la sauvegarde du pont ne les contient pas : copiez ce
  dossier vous-même, pont arrêté, si vous voulez les retrouver après une
  restauration sur une nouvelle machine. Personne ne peut aider quelqu'un qui
  a perdu la clé : seule son app l'a.

### Télémétrie

- **Ce que c'est.** Une console peut vous parler d'elle-même : son système,
  les jeux et les homebrews installés, et le temps de jeu par semaine. Une app
  qui parle Lantern le demande d'abord à la personne, sur la console, partie
  par partie, et n'envoie rien avant son accord. C'est activé par défaut.
- **Qui la voit.** Vous et les gestionnaires, dans *Consoles* et sur la page
  de l'appareil, avec le nom du compte et celui de l'appareil. Chaque personne
  voit dans `/account/telemetry` ce que ses consoles ont envoyé, et l'arrête
  là : une partie, une app ou tout. Ce qui est arrêté est effacé ici tout de
  suite.
- **Ce que vous demandez.** *Réglages › Ce que ce serveur demande* dit, pour
  chaque chose qu'une console peut partager, si elle est *Facultatif* (l'app
  demande, et la ligne commence à Non), *Proposé* (la ligne commence à Oui, et
  la personne peut encore dire non) ou *Exigé* (une console dont l'utilisateur
  refuse ne s'appaire pas, et celle qui arrête plus tard est retenue jusqu'à
  ce qu'il accepte à nouveau). Tout est facultatif au départ. Une exigence ne
  tient qu'avec l'un de *Voir chaque console*, *Statistiques*, *Écrire à des
  consoles choisies* ou *Classements*. Vous pouvez donner un jour jusqu'auquel
  les consoles déjà appairées gardent leur accès ; *Consoles* signale celles
  qui sont retenues, et retenir n'efface rien. Une app plus ancienne que ce
  choix ne peut plus s'appairer avec un serveur qui exige quelque chose. En
  droit européen, une case cochée d'avance n'est pas un consentement, pas plus
  qu'un consentement dont dépend l'accès : ce que vous proposez ou exigez
  relève de votre responsabilité. Pendant qu'un appareil s'appaire, la page où
  vous l'approuvez montre ce que son utilisateur a accepté, où en est
  l'appairage et le temps qui reste à son code.
  Chaque chose peut aussi être *Refusée* : l'application ne la demande pas,
  et le bridge n'en garde rien, même quand une application l'envoie. Refuser
  efface ce qui en a déjà été reçu : la page demande donc de confirmer.
- **Qui télécharge quoi.** *Statistiques* s'ouvre sur *Téléchargements* :
  combien est parti de ce serveur, jour après jour ; quelles consoles ont le
  plus pris ; à quelles heures et quels jours ; vers quels réseaux et depuis
  quelles sources ; et ce qui manque : les jeux demandés, ceux qui ont une
  version plus récente, et ceux que les consoles ont et pas ce serveur. Le
  serveur sait de lui-même combien chaque console a pris. Les jeux pris ne
  sont comptés que sur les consoles dont la personne a accepté de le partager,
  et la page ne dit jamais quelle console a pris quel jeu. Ce que chaque
  console a pris et les heures sont gardés 90 jours, le reste 400.
- **Statistiques.** *Statistiques* compte les consoles dont la personne a
  aussi accepté cela : quels systèmes, modèles et apps elles ont, aujourd'hui
  et sur une période (7, 30, 90 ou 365 jours, ou deux dates), comparés à la période
  précédente si vous le demandez. *Consoles* les liste une par une, triées par
  la colonne de votre choix, pour celles dont la personne a aussi accepté
  qu'on les voie ; la page dit seulement combien il y en a d'autres. *Jeux et
  homebrews* dit combien de consoles ont chaque jeu et chaque homebrew, et
  combien ont une version plus ancienne que la dernière : celle de ce serveur
  ou, pour un jeu qu'il n'a pas, celle que connaît Atlas. La page montre
  aussi, jour par jour, combien de consoles avaient quelque chose en retard.
  Un homebrew n'est comparé que si ce serveur le propose sous le même
  identifiant. Des filtres resserrent ces pages : un modèle, une version du
  système ou d'une app, un jeu installé ou non, depuis quand une console a
  donné de ses nouvelles. Chaque chiffre du jour ouvre les consoles qui sont
  derrière. Un filtre juge ce que chaque console a dit en dernier, et une
  console qui ne l'a pas dit n'est jamais choisie ; la page dit combien il y
  en a. Les comptes des jours passés ne nomment personne, donc ils ne se
  filtrent pas : avec un filtre, les chiffres sont ceux d'aujourd'hui, et le
  graphique des systèmes sur la période est tracé à partir des consoles qui
  ont un historique (plus bas), chacune depuis le jour où il commence ; la
  page dit combien des consoles choisies cela fait. S'il n'y en a aucune, une
  phrase remplace le graphique. *Jeux et homebrews* ne montre qu'aujourd'hui
  avec un filtre. L'adresse d'une page contient sa période, ses filtres et son
  tri : vous pouvez la garder. Une fois par jour, le pont note combien de
  consoles avaient quoi, par jour UTC, sans aucun nom. Ces comptes restent 400
  jours, même quand une personne arrête ou efface sa télémétrie, et sa page le
  dit. Dans un petit groupe, on peut quand même deviner à qui est une console.
  Un jour que le pont n'a pas compté apparaît comme un trou, jamais comme un
  zéro. Ils sont dans `statistics.sqlite3`, que la sauvegarde du pont
  contient.
- **Temps de jeu.** *Statistiques › Temps de jeu* additionne le temps joué par
  semaine, par jeu et par console, pour les consoles dont la personne a accepté
  de le partager et d'être comptée. Une console ne dit ni qui a joué, ni le
  jour, ni l'heure : une période est donc faite de semaines entières, du lundi
  au dimanche. C'est la dernière semaine finie ou les 4 dernières, les 12
  qu'une console envoie (avec celle en cours), ou les semaines entre deux que
  vous choisissez. Les consoles qui ont un historique sont connues plus loin :
  la page propose alors aussi les 26 et les 52 dernières semaines, et les 12
  dernières finies se comparent aux 12 d'avant. Une semaine qu'une console ne
  couvre pas n'est pas connue : elle est laissée de côté, et apparaît comme un
  trou si aucune console ne la couvre, jamais comme un zéro. La page dit
  combien de consoles sont laissées de côté, et pourquoi. La comparaison avec
  la période précédente porte sur les mêmes consoles, celles qui couvrent les
  deux en entier. Les filtres sont ceux des autres pages, et seules les
  consoles dont la personne a accepté qu'on les voie sont nommées. *Consoles* a
  une colonne avec le temps joué sur ces mêmes semaines. Rien de plus n'est
  gardé : quand une personne cesse de le partager, il disparaît d'ici aussitôt.
- **Depuis une version.** Sur chaque page de *Statistiques*, une période peut
  aussi commencer à l'arrivée d'une version sur ce serveur : choisissez parmi
  les 50 derniers jeux, mises à jour ou homebrews. La date est le moment où le
  bridge l'a vue arriver. Pour ce qui était là avant, c'est la date du fichier ;
  pour un homebrew, le jour de sa publication. La page dit laquelle. Le temps de
  jeu commence alors à la première semaine entière qui suit.
- **Téléchargements.** Une app peut demander à la personne un accord de plus :
  laisser lire ce que sa console a téléchargé ici. *Jeux et homebrews* a alors
  une colonne *Téléchargé*, le nombre de consoles qui ont pris chaque titre
  pendant la période, et un filtre choisit les consoles qui l'ont téléchargé, ou
  pas, dans les derniers jours, depuis l'arrivée de la dernière version ou entre
  deux moments (UTC). Rien de plus n'est gardé pour cela : c'est la liste de la
  page *Activité* de la personne. Une console dont la personne n'a pas donné cet
  accord n'est jamais choisie, dans un sens comme dans l'autre. Avant que le
  bridge ne tienne cette liste, ou après son effacement, il ne sait pas : la
  page le dit, jamais « aucun ». Avec `activity_days` à 0 ou les pages des
  comptes fermées, rien de cela n'est demandé ni lu.
- **Classements.** Les apps peuvent montrer à tous les comptes quatre listes de
  jeux de ce serveur : les plus joués des 4 dernières semaines, ceux en hausse,
  les plus installés, et les plus téléchargés des 4 mêmes semaines. C'est un
  accord de plus, que l'app demande sur la console : seules les personnes qui
  l'ont donné sont comptées, une fois chacune. Une liste donne un ordre, jamais
  un nom, un nombre de comptes ni un temps. Il faut 10 comptes pour qu'un jeu y
  entre, et au moins 3 jeux pour faire une liste. *Réglages › Classements*
  accepte 1, 3, 5, 10 ou tout nombre jusqu'à 1000. **Avec 1 ou 2, chacun peut
  deviner qui joue à quoi** : à garder pour des personnes qui se connaissent.
  Les apps disent ce nombre à chacun avant son accord. Si vous le baissez,
  l'accord est redemandé à tous, et personne n'est compté avant d'avoir
  répondu ; si vous le montez, rien n'est redemandé et les listes sont
  recalculées aussitôt. Sinon elles le sont une fois par semaine, pour qu'on ne
  puisse suivre personne d'un jour à l'autre ; qui arrête les quitte au calcul
  suivant. *Statistiques › Classements* montre les listes telles que les apps
  les reçoivent, et un administrateur peut y retirer un jeu. C'est activé par
  défaut, mais rien n'est compté avant l'accord des personnes. Les jeux les plus
  téléchargés sont lus dans l'*Activité* des comptes, seulement pour les
  personnes qui ont aussi accepté que leurs téléchargements soient lus ; le jeu,
  une mise à jour ou un DLC compte. Cette liste a besoin de 4 semaines
  entières : gardez `activity_days` à 29 ou plus (30 par défaut). Elle est
  calculée un lundi : après une installation ou un changement, elle peut donc
  arriver après les autres ; la page dit quand. Dans `[telemetry]` : `rankings`,
  `rankings_accounts`, `rankings_kinds` (`most-played`, `rising`,
  `most-installed`, `most-downloaded`) et `rankings_without` (les jeux retirés).
- **Écrire aux consoles de votre choix.** *Messages › Écrire aux consoles de
  votre choix* part des mêmes filtres, puis écrit aux comptes des consoles
  trouvées : celles dont le système est ancien, celles qui n'ont pas un jeu.
  Seules les consoles dont la personne a aussi accepté cet usage sont
  regardées, et la page dit combien elle en laisse de côté et pourquoi. Une
  console n'est nommée que si sa personne a aussi accepté qu'elle soit vue.
  Chaque compte reçoit le message une seule fois ; il dit qu'il a été choisi
  d'après ce qu'une console partage, et mène à `/account/telemetry`, où la
  personne l'arrête. *Messages envoyés* le montre avec les annonces. `messages
  = false` dans `[telemetry]` le désactive : les apps ne le demandent plus.
- **Aussi celles qui viendront plus tard.** Au lieu d'être envoyé une seule
  fois, un tel message peut continuer pendant 7, 30, 60 ou 90 jours : le pont
  relit les filtres chaque fois qu'une console donne des nouvelles, et écrit
  aux comptes qui viennent à y répondre. La page dit d'abord combien le
  reçoivent aussitôt, et combien d'autres pourraient le recevoir plus tard. Un
  compte le reçoit une fois au plus, quoi que fassent ses consoles. *Messages
  envoyés* montre ce qui continue encore et combien de comptes ont été
  atteints, et l'arrête à tout moment ; ce qui est envoyé reste. Vingt au plus
  continuent en même temps, et un filtre sur un message ne choisit qu'une fois.
  Désactiver les messages ou la télémétrie les arrête tous.
- **Ce qui a changé depuis.** Les filtres sont gardés avec le message, sans
  aucun nom, jusqu'à ce qu'il soit effacé (`sendings.sqlite3`, absent de la
  sauvegarde). *Messages envoyés* dit alors combien de ces consoles n'y
  répondent plus, combien y répondent toujours, et combien sont inconnues :
  silencieuses depuis le message, ou qui ne partagent plus. C'est ce qui a
  changé après le message, pas la preuve que le message en est la cause. Cela
  marche que les personnes partagent leurs vues ou non.
- **Vitesse des téléchargements.** Une app peut aussi partager la vitesse à
  laquelle la console télécharge d'ici (`transfers`) : sur quatre semaines au
  plus, combien de téléchargements de 200 Mo ou plus, leur vitesse, Wi-Fi ou
  câble, le stockage, et ce qui les a ralentis. Jamais le jeu ni le jour.
  *Activité › Réseau* dit alors si ce sont les consoles, leur lieu ou ce
  serveur qui ralentissent la plupart d'entre elles, et ce qui aide ; à moins
  de trois réponses, la page ne conclut pas. La personne voit la même chose sur
  sa page. La page dit aussi comment cela évolue, semaine par semaine : le pont
  garde le nombre de consoles par cause, sans nom, pendant 400 jours, et
  seulement à partir de trois consoles.
- **Réglages.** `[telemetry]` contient `enabled`, `sections` (`system`, `apps`,
  `homebrew`, `play`, `transfers` : le pont ne demande rien d'autre, et une
  partie retirée est effacée pour toutes les consoles) et `days` (180 par
  défaut, de 30 à 366 : ce qu'une console a envoyé est effacé au bout de ce
  délai après son dernier envoi).
- **L'historique d'une console.** Une personne peut aussi choisir, dans l'app,
  de faire garder l'historique de sa console : chaque changement de son
  système, de ses jeux et de ses homebrews, daté du jour où ce serveur l'a
  appris, et le temps de jeu par semaine au-delà des 12 semaines qu'une app
  envoie. Vous le voyez sur la fiche de la console, et elle dans
  `/account/telemetry`. `history = false` ne le propose plus et efface tous
  les historiques. `history_days` est sa durée : 365 par défaut, de 90 à 730,
  ou `0` sans expiration ; une console silencieuse n'est alors pas effacée non
  plus après `days`. Une durée plus courte efface tout de suite ; une plus
  longue attend que chaque personne l'accepte. Désactiver la télémétrie efface
  aussi les historiques.
- **La désactiver.** Avec `enabled = false`, rien n'est demandé aux consoles
  et rien de nouveau n'est pris. Ce qui était gardé ne vous est plus montré ;
  ses propriétaires peuvent encore l'effacer, et un administrateur peut tout
  effacer depuis *Réglages › Télémétrie*.
- **Effacement et sauvegarde.** Révoquer ou déconnecter un appareil efface ce
  qu'il a envoyé, et supprimer un compte efface tout ce qui est à lui. Elle
  est dans `telemetry.sqlite3`, que la sauvegarde du pont ne contient pas.
- **Si votre serveur est ouvert à des personnes que vous ne connaissez pas,**
  vous êtes responsable de ce qu'il garde sur elles, et la loi peut leur
  donner des droits (la Loi 25 au Québec, le RGPD en Europe). Dites-leur qui
  gère le serveur, pourquoi vous lisez ces données et combien de temps vous
  les gardez, et ne demandez que les parties qui vous servent.

## 7. Surveillance

- `/healthz` renvoie le pire résultat des vérifications de santé, à l'intention
  d'un répartiteur de charge ou d'une vérification de conteneur.
- `/metrics` (texte Prometheus) ne répond que si `metrics = true`, et uniquement
  aux adresses du réseau local, peu importe la valeur de `admin_lan_only`.
- *Activité › Réseau* indique ce qui retient les téléchargements : une boutique,
  le disque, le pont, votre connexion ou les consoles ([détails](network.md), en
  anglais). Les mesures sont dans `network.sqlite3` : 48 heures par console, puis
  des sommes, jamais un jeu ni une adresse complète. La sauvegarde ne les
  contient pas. Les noms de vos réseaux, comme *Club* pour `192.168.20.0/24`,
  sont dans *Réglages › Réseaux*.
- Les consoles qui téléchargent se partagent la vitesse équitablement, sans
  aucun réglage, peu importe le nombre de connexions que chacune ouvre.
  *Réglages › Limites* la plafonne pour toutes, à certaines heures, pour un
  lieu, un compte ou une console, et pour ce qui est lu dans les boutiques
  ([détails](network.md#sharing-the-speed), en anglais).
- Quand beaucoup de consoles remplissent la ligne, celles dont l'application sait
  attendre passent à tour de rôle au lieu d'aller toutes lentement : quelques-unes
  téléchargent bien, les autres connaissent leur place
  ([détails](queue.md), en anglais). *Activité › File d'attente* montre qui
  télécharge et qui attend, et permet de changer l'ordre ou de donner un fast
  pass.
- `lantern-bridge status` affiche la progression du calcul des empreintes et
  l'état des sources à partir de l'intérieur du conteneur : `docker exec bridge lantern-bridge status`.
- *Diagnostic* (administrateur) produit un texte à coller dans une demande de
  soutien, sans mot de passe, jeton ni chemin, à moins que vous ne cochiez la
  case. Relisez-le avant de le transmettre.

### Quand des consoles attendent

La [file d'attente](queue.md) (en anglais) ne demande aucun réglage, et il n'y
en a pas tant que le pont a de la place. Quand on vous dit attendre longtemps :

- Regardez d'abord *Activité › Réseau*. Si une boutique ou le disque freine les
  téléchargements, ce n'est pas la file qu'il faut changer.
- Indiquez dans *Réglages › Vitesse et disque* ce que votre connexion peut
  envoyer (`line_mbps`) : le pont sait alors mieux quand faire attendre.
- *Réglages › File d'attente* dit combien de consoles il sert à la fois. Une
  vitesse minimale plus basse en laisse entrer davantage, chacune plus
  lentement ; un tour plus court fait avancer la file quand certains
  téléchargements sont très gros.
- Pour quelqu'un qui ne peut pas attendre, donnez un fast pass depuis
  *Activité › File d'attente*.
- Une [maintenance](administration.md) gèle la file : personne ne perd sa place.
- Dans Home Assistant, la prochaine version de l'intégration Boréale compte les
  consoles en attente, une fois donnés l'adresse du pont et un jeton. Elle n'en
  nomme aucune.

### Notifications sur un téléphone ou un ordinateur

- **Où.** *Mes notifications*, sous votre nom dans l'administration, et l'onglet
  *Notifications* de `/account` pour les personnes que vous hébergez. Chacun choisit
  pour soi ce qui lui est dit, et si cela va sur ses appareils ou reste sur cette page.
  Rien n'est activé avant qu'il l'active.
- **Ce qui peut être dit.** Aux personnes : un message, la réponse à une
  demande, de nouveaux jeux, un nouvel appareil ou navigateur sur leur compte.
  Aux administrateurs, selon leur rôle : une source en panne ou revenue, un
  disque qui se remplit, une sauvegarde ratée, un index abîmé, des connexions
  bloquées, une nouvelle connexion, un appareil à associer, les messages, les
  demandes, les conversions, une version plus récente du pont. Le message à
  l'écran ne nomme personne ni aucun jeu; les noms sont sur la page, pendant 30
  jours. La réponse à une demande peut aussi s'afficher sur leurs consoles, en
  message discret dans l'app Lantern.
- **HTTPS est nécessaire.** Les navigateurs n'acceptent les notifications que d'une
  adresse `https://` dont ils reconnaissent le certificat. En `http://` ou sur une adresse
  IP, la page le dit au lieu de proposer un bouton qui échoue.
- **iPhone et iPad.** iOS 16.4 ou plus récent, et seulement depuis l'écran d'accueil :
  dans Safari, *Partager*, puis *Sur l'écran d'accueil*, puis ouvrez le pont depuis son
  icône et activez les notifications là. La page montre ces étapes.
- **Heures calmes.** Ce qui se passe pendant ce temps attend et arrive en une seule
  notification; ce qui est urgent peut passer.
- **Par courriel.** Une fois le courriel réglé et leur adresse confirmée, les
  personnes que vous hébergez peuvent aussi recevoir par courriel les messages,
  les réponses et les nouveaux jeux, tout de suite ou dans un résumé du jour ou
  de la semaine. Chaque courriel porte un lien qui les arrête. Les réglages du
  courriel limitent combien partent par jour. Une adresse qui refuse un message,
  ou dont le destinataire en signale un comme indésirable, n'en reçoit plus
  jusqu'à ce que la personne la confirme de nouveau, ou que vous l'autorisiez
  dans l'onglet *Accès* du compte.
  Quand vous écrivez à tout le monde ou à des consoles choisies, cochez *Aussi
  par e-mail* : ceux qui ont choisi les messages tout de suite en reçoivent
  alors le texte. La page dit d'avance combien ils sont et combien de jours il
  faut; *Messages envoyés* dit où en est l'envoi et l'arrête.
- **Quand quelque chose ne va pas.** Un administrateur est prévenu une fois
  quand un problème commence et une fois quand il est fini : tout de suite pour
  un disque presque plein, une sauvegarde ratée ou un index abîmé, au bout de
  dix minutes pour une source qui ne répond pas. Une simple coupure brève ne
  prévient personne. Pour le recevoir par courriel, chaque administrateur donne
  une adresse dans *Mon compte › Alertes par e-mail et RSS* et tape le code reçu
  : ce qui est urgent arrive alors tout de suite, le reste dans un résumé
  quotidien, et *Alertes du pont* change les deux. Quand c'est le courriel qui
  ne marche pas, ses appareils sont prévenus à la place.
- **Ce qui sort du pont.** La notification part, chiffrée, par le service d'envoi du
  navigateur (Google, Mozilla, Apple ou Microsoft) : le pont doit pouvoir le joindre par
  Internet. Les appareils sont dans `push.sqlite3`, les choix dans `notices.sqlite3`, la
  clé qui scelle les appareils dans `seal.key`. Aucun n'est dans la sauvegarde : après une
  restauration sur une autre machine, chacun réactive ses notifications.

## 8. Quand quelque chose ne va pas

| Ce que vous voyez | Première chose à vérifier |
|---|---|
| Les pages ne s'ouvrent pas | `/healthz`, puis le journal du conteneur; le port dans `ports:` et la cible du mandataire |
| Les clients ne trouvent pas le pont | La section sur l'annonce ci-dessus : saisissez d'abord l'adresse |
| Un appareil n'arrive pas à se jumeler | Son invitation est expirée ou épuisée; créez-en une nouvelle avec `invite` |
| Un titre est absent | Sa source dans *Sources*, puis `rehash --title <id>` |
| Une source est en rouge | Section 4 : la source elle-même, puis sa connexion ou son montage |
| L'index est endommagé | Section 3 : conservez le fichier `.corrupt-*`, redémarrez |
| Les pages affichent « interdit » de l'extérieur | `admin_lan_only`, `admin_allow` et `trusted_proxies` |
| Avertissement d'espace disque faible | Libérez le volume d'état, ou augmentez `low_disk_mb` seulement de façon délibérée |

Quand vous signalez un problème, utilisez *Diagnostic* et omettez ce que vous ne
voulez pas communiquer. Les problèmes de sécurité passent par le signalement privé
décrit dans [SECURITY.md](../SECURITY.md), et non par un billet public.
