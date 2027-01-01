# Operación del puente

Esta página es para quien mantiene un puente en funcionamiento: una instalación
reforzada, el contenedor, los respaldos y las restauraciones, el índice, las
fuentes que dejan de responder, las actualizaciones, el acceso a las páginas de
administración y lo primero que hay que revisar cuando algo anda mal. El README
explica qué hace cada página; esta explica cómo operar el puente sin sorpresas.
La configuración está en `config.toml`, en la carpeta de configuración
(`/config` en el contenedor). Todos los ejemplos siguientes son valores
reforzados por defecto: relaja alguno solo a propósito.

*La versión en inglés, [operations.md](operations.md), es la de referencia.*

Todavía no se ha publicado ninguna versión. El puente se ejecuta con la imagen
de desarrollo, `ghcr.io/boreale-labs/lantern-bridge:dev`, que sigue cada cambio
y puede fallar, o desde un clon del repositorio (consulta el README).

## 1. Instalación reforzada

- **Ejecútalo con un usuario sin privilegios.** La imagen se ejecuta con el uid y
  el gid `10001`. Ese usuario debe poder escribir en la carpeta de
  configuración, y no se necesita escritura en ningún otro lugar:
  ```sh
  mkdir -p config && sudo chown 10001:10001 config && chmod 0700 config
  ```
- **Monta las bibliotecas en solo lectura.** Una carpeta que solo se lee se queda
  en `:ro`; los hashes se calculan sin mover los archivos. Abre una carpeta a
  cambios (`writable = true`) solo si quieres que las páginas eliminen o
  conviertan archivos.
- **Restringe el contenedor.** El puente no escribe en ningún lado excepto en `/config`:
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
- **Mantenlo privado por defecto.** Deja `public = false` (el valor
  predeterminado): así todas las rutas de la biblioteca requieren un dispositivo
  vinculado. Vincula dispositivos con `docker exec <container> lantern-bridge invite`
  y apruébalos en las páginas. `public = true` es solo para una red de confianza.
- **Pon HTTPS al frente.** Sirve las páginas y la biblioteca a través de un proxy
  inverso que termine el TLS. Luego, en `config.toml`:
  ```toml
  trusted_proxies = ["172.17.0.0/16"]   # the addresses the proxy connects from
  admin_hosts = ["bridge.example.org"]  # the name the proxy forwards
  announce_port = 443                   # the port clients use (the proxy's)
  ```
  Busca la dirección real del proxy en el registro del puente antes de confiar en
  ella. Solo las direcciones de `trusted_proxies` pueden definir
  `X-Forwarded-For` o `X-Forwarded-Proto`; mantén el puente accesible únicamente
  a través del proxy y haz que este elimine esos encabezados de las solicitudes
  de los clientes.
- **Sin certificado, solo en tu red.** *Ajustes › Acceso › Aceptar consolas sin
  HTTPS en la red local* (`plain_http = true` en `config.toml`, desactivado de
  forma predeterminada) permite que una app que lo ofrezca llegue al bridge por
  `http://`, después de avisar a la persona. Cualquiera en esa red puede leer lo
  que pasa y cambiar lo que una consola descarga e instala. Una petición desde
  Internet se rechaza (403 `https_required`), igual que una reenviada por un
  proxy que `trusted_proxies` no nombra: el proxy debe figurar ahí y enviar
  `X-Forwarded-For` y `X-Forwarded-Proto`. La página de inicio y la de Estado
  indican qué línea agregar cuando se rechaza una petición. Un bridge sin
  dirección `https://` no se anuncia en la red.
- **Limita las páginas de administración.** `admin_lan_only = true` (el valor
  predeterminado) las limita a direcciones privadas. Agrega
  `admin_allow = ["192.168.1.0/24"]` para indicar las redes que usas. El proxy en
  espacio de usuario de Docker puede hacer que todas las solicitudes parezcan
  venir de la puerta de enlace, con lo que `admin_allow` no protege nada; en ese
  caso la defensa es la contraseña, así que usa una segura.
- **Guarda los secretos en el entorno.** Una contraseña, un token o un secreto de
  cliente se leen de una variable indicada en la configuración (`password_env`,
  `secret_env`), y nunca se escriben en `config.toml`. Pasa las variables con
  `docker run --env-file` o con el almacén de secretos de tu orquestador, y deja
  ese archivo fuera del respaldo y fuera de Git.
- **Deja apagado lo que no uses.** Las métricas (`metrics = false`), el anuncio
  (`announce`), la búsqueda de actualizaciones (`update_check`) y Atlas (`atlas`)
  se pueden configurar. Atlas está activado por defecto y hace un `GET` diario a
  `raw.githubusercontent.com`; define `atlas = false` si el puente no debe
  contactar nada fuera de tus fuentes. *Ajustes › Juegos › Fichas de los juegos* lo vuelve a leer al momento.
  El puente también lee una vez al día la lista de homebrew de Bivouac:
  *Desactivar* en *Homebrew* lo detiene.
  Las capturas y la descripción de la eShop (`nlib`) están desactivadas por defecto:
  activadas, el puente le pregunta a `api.nlib.cc` por cada juego de Switch que ninguna
  fuente describe, uno a la vez.

### El anuncio detrás de Docker

El puente se anuncia por DNS multidifusión (`_lantern._tcp`) y responde a un
datagrama UDP en el puerto 47115. La red bridge predeterminada de Docker deja
ambos dentro del contenedor, así que los clientes de la red local no lo van a
encontrar. Hay dos salidas:

1. **Escribir la dirección.** Deja el anuncio activado o desactivado, como
   prefieras, y dales a los clientes `https://bridge.example.org`. Esta es la
   opción reforzada: no hay que publicar nada en la red local.
2. **Publicarlo desde el Avahi del host.** Mantén el puente en la red
   predeterminada y deja que el host anuncie el servicio. Crea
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
   Completa los tres valores TXT con los que anuncia el puente (ejecuta
   `avahi-browse -rt _lantern._tcp` desde otra máquina de la red local después de
   un primer arranque con `network_mode: host`, y cópialos), y luego
   `systemctl restart avahi-daemon`. El archivo es estático: si cambia el uid del
   puente, actualízalo. Verifica el resultado con `avahi-browse` antes de
   confiar en él.

No uses `network_mode: host` para el puente mismo solo para obtener el anuncio:
elimina el aislamiento de red del que dependen las restricciones anteriores.

### La carpeta de llegada

Opcional y desactivada de forma predeterminada. Deja en una carpeta las copias de tus propios cartuchos y juegos: el puente las comprueba, les pone nombre y las coloca en una carpeta de la biblioteca, y aparta lo que no puede colocar. No se borra ni se sobrescribe nada.

- Monta la carpeta de llegada y la carpeta de la biblioteca bajo **un solo** directorio, ambas con permiso de escritura para el usuario del puente (uid `10001` en la imagen). Con dos montajes, cada archivo se copia en lugar de renombrarse:

  ```yaml
  volumes:
    - ./config:/config
    - /srv/lantern:/data   # /data/arrival, /data/games
  ```
- Permite modificar archivos en esa fuente (*Fuentes*) y activa la carpeta en *Ajustes › Juegos › Carpeta de llegada*. *Biblioteca › Llegadas* muestra lo que espera, lo que se colocó y lo que se apartó.

[Todo sobre la carpeta de llegada](sources.md#the-arrival-folder) (en inglés).

## 2. Respaldo y restauración

Respalda la configuración, el índice (con los hashes ya calculados) y el
historial de actividad. Las vinculaciones no se incluyen en el respaldo, así que
los dispositivos se vuelven a vincular después de una restauración.
El logotipo elegido desde las páginas se respalda con la configuración.

- **Desde las páginas:** *Ajustes › Copia de seguridad* descarga un zip (rol de
  propietario).
- **Desde la línea de comandos, con el puente en funcionamiento.** El archivo
  queda en la carpeta de configuración (`./config` en el host), así que muévelo
  de inmediato a otro lugar. No contiene ningún secreto: las contraseñas se
  quedan en el entorno.
  ```sh
  docker exec bridge lantern-bridge backup -o /config/backup-$(date +%F).zip
  mv config/backup-*.zip /srv/backups/
  ```
- **Prográmalo** en `config.toml`, o en *Ajustes › Copia de seguridad
  programada*. Está desactivado por defecto, porque escribe en el disco:
  ```toml
  [backup]
  enabled = true
  every = "daily"       # or "weekly" (Mondays)
  hour = 3              # local time of the machine, 0 to 23
  keep = 7              # archives kept, 1 to 365
  directory = "backups" # optional; relative to the settings' folder (/config in the container)
  ```
  A la hora indicada, el puente escribe `lantern-bridge-backup-YYYYMMDD-HHMMSS.zip`
  (primero como un archivo oculto `.partial`) y lo vuelve a leer como lo haría
  una restauración: manifiesto y `schema`, configuración, integridad del zip y
  `PRAGMA integrity_check` en cada base de datos. Solo se conserva un archivo
  correcto, y solo entonces se eliminan los más antiguos que excedan `keep`; no
  se toca nada más en la carpeta. Un puente que estaba apagado a esa hora hace el
  respaldo pendiente al arrancar. Una falla se reintenta una hora después y
  aparece como una línea `backup_failed` en el historial, una advertencia
  `backup` en `/healthz` y un elemento en *Inicio*. En un contenedor, los
  archivos quedan en `./config/backups` en el host: cópialos fuera de la máquina
  (por ejemplo, con una tarea cron que los mueva a `/srv/backups`).
- **Restaurar:** detén el puente y luego restaura el archivo en el volumen de
  configuración:
  ```sh
  docker stop bridge
  docker run --rm -v ./config:/config lantern-bridge restore /config/backup-2026-12-20.zip
  docker start bridge
  ```
  La restauración rechaza un archivo con un esquema más reciente. Conserva lo que
  reemplaza junto a cada archivo como `<name>.before-restore`: una vez que el
  puente funcione correctamente, elimina esos archivos de `/config`.
- **Prueba una restauración** en otra carpeta al menos una vez por trimestre:
  restaura en una carpeta `config` vacía, arranca el puente allí y revisa la
  biblioteca y la configuración. Un respaldo que no has restaurado es una
  suposición.

### Copia completa, con las cuentas y las vinculaciones

El zip anterior no contiene ni las cuentas ni las vinculaciones. Una copia
completa contiene todo lo que nada más devuelve, y todo lo que esta guía dice que
no está en el respaldo: cuentas, vinculaciones, tokens, mensajes,
solicitudes, partidas guardadas, telemetría y los secretos sellados con su clave.
Si se pierde el disco, el puente vuelve en otra máquina y ninguna consola se
vincula de nuevo.

- **Cree su clave de recuperación** en *Ajustes › Copia de seguridad*, o con
  `docker exec bridge lantern-bridge recovery-key`. Se muestra una sola vez y el
  puente solo guarda su mitad pública. **Sin esta clave nadie puede leer las
  copias, tampoco usted:** guárdela en un gestor de contraseñas o en papel, lejos
  de la máquina.
- **Desde entonces, la programación anterior escribe copias completas**, llamadas
  `lantern-bridge-backup-YYYYMMDD-HHMMSS.age` (formato
  [age](https://age-encryption.org/v1)). Cada una se restaura en una carpeta
  provisional antes de conservarse. La carpeta recibe también
  `lantern-bridge-access.age`, reescrito en el minuto que sigue a un cambio de
  acceso: lléveselo con las copias.
- **Pruébela con su clave** de vez en cuando: *Probar una restauración con mi
  clave* en la misma página, o `lantern-bridge restore --check ARCHIVO`. No se
  cambia nada.
- **En otra máquina:** detenga primero el puente antiguo, ponga la copia y
  `lantern-bridge-access.age` en la nueva carpeta `config`, y luego:
  ```sh
  docker run --rm -it -v ./config:/config lantern-bridge restore /config/ARCHIVO.age
  ```
  Pide la clave (`--key-file` la lee de un archivo). Se niega mientras el puente
  antiguo siga respondiendo, y un puente que encuentra a su gemelo más tarde lo
  dice en *Inicio* y en `/healthz`.
- **Después:** nada de lo que esperaba salir (correos, webhooks, mensajes
  programados) vuelve a salir. Con `lantern-bridge-access.age`, lo que se revocó
  desde la copia sigue revocado. Sin él, el puente no puede saberlo: cierra las
  invitaciones antiguas, e *Inicio* le pide que revise las cuentas, las consolas
  y los tokens.
- **No contiene:** los juegos, `prod.keys`, el certificado de su proxy inverso,
  las variables de entorno y lo que el puente vuelve a descargar o a medir.

**Fuera de la máquina.** *Ajustes › Copia de seguridad › Una copia fuera de esta máquina* envía además cada copia completa a S3, WebDAV (Nextcloud) o SFTP, sellada, y la vuelve a leer. En una máquina nueva, `lantern-bridge restore --from <dirección>` la recupera: consulta [la documentación](administration.md#a-copy-off-this-machine) (en inglés).

## 3. Integridad del índice

El índice (`index.sqlite3`) guarda los hashes; volver a calcularlos en una
biblioteca grande toma horas. El puente lo revisa al arrancar y después una vez
al día con el `quick_check` de SQLite y las reglas que deben cumplir sus filas.

- Un **archivo dañado al arrancar** se aparta como `index.sqlite3.corrupt-<date>`
  y se reconstruye a partir de las fuentes. No se pierde nada, pero el siguiente
  escaneo vuelve a calcular los hashes. Conserva el archivo `.corrupt-*` unos
  días por si lo necesitas y luego elimínalo.
- **Un daño detectado con el puente en funcionamiento** hace fallar la
  verificación de estado (`/healthz` y *Inicio* lo indican). Detén el
  puente, respalda la carpeta de configuración y vuelve a iniciarlo: la revisión
  de arranque aparta el archivo dañado.
- Después de cualquier restauración o reconstrucción, `lantern-bridge status`
  muestra el avance del cálculo y `lantern-bridge rehash` vuelve a calcular los
  hashes, de todos los títulos o de uno (`rehash --title <id>`).
- **Los archivos que se leen una vez más.** Con el hash de cada archivo nuevo,
  el puente calcula también los de sus partes de 4 MiB, para que una aplicación
  verifique una descarga a medida que llega. Los archivos cuyo hash es anterior
  se vuelven a leer una vez, sin que hagas nada: despacio, más despacio aún
  durante una descarga, y nunca en una tienda ni en una carpeta lenta. Después
  de un reinicio, sigue con el archivo siguiente. *Diagnóstico* dice cuánto
  falta.

## 4. Fuentes que dejan de responder

Cada fuente se revisa en cada escaneo: una carpeta debe existir, una tienda debe
responder con su listado (que se lee aproximadamente cada cinco minutos) y un
AeroFoil debe aceptar su inicio de sesión. Una fuente que se queda callada
aparece en cuatro lugares, así que no tienes que vigilar las páginas:

- *Inicio* y los puntos del menú (rojo si está caída, ámbar si vale la
  pena mirarla);
- la verificación de estado (`/healthz` y `lantern-bridge status`);
- las notificaciones, si configuras una dirección en *Ajustes* (`notify`): un
  texto corto cuando una fuente deja de responder y otro cuando vuelve;
- MQTT, si está configurado: el tópico `problems` cuenta las verificaciones que
  no están bien y `state` indica si cada fuente está activa o caída.

Qué hacer: primero revisa la fuente en sí (el disco está montado, la tienda
responde desde el host del puente, el inicio de sesión de AeroFoil todavía
funciona) y luego consulta el último error en la entrada de la fuente en
*Fuentes*. Ahí mismo puedes quitar una fuente que ya no uses.

También se revisa el espacio libre del volumen de estado: la verificación
advierte por debajo de `low_disk_mb` (500 MiB por defecto) y falla por debajo de
20 MiB. Una carpeta llena de juegos no es una falla; su espacio se muestra, no
se juzga.

### Una tienda con certificado autofirmado

Cuando ninguna autoridad conocida por el puente avala el certificado de una
tienda `https://` (algo habitual con un Ownfoil en casa), el puente no lee la
tienda y no le envía nada, ni siquiera las credenciales. *Fuentes* muestra
entonces la huella de la clave de la tienda y tres opciones:

- **Confiar esta vez**: el puente acepta esta clave hasta que se reinicie.
- **Fijar esta clave**: el puente la acepta siempre (`pin_spki` en la
  configuración).
- **Rechazar**: el puente no envía nada a esta tienda y deja de preguntar
  (`refuse_spki`). Mientras no elijas nada, tampoco se envía nada.

Alguien ubicado entre el puente y la tienda daría exactamente el mismo
resultado: compara la huella antes de aceptarla. En la computadora de la tienda,
este comando la muestra:

```sh
openssl x509 -in cert.pem -noout -pubkey | openssl pkey -pubin -outform der | openssl sha256
```

Una vez aceptada una clave, el puente solo acepta esa. Si la tienda presenta
otra, el puente deja de leerla y vuelve a preguntarte; un certificado renovado
con la misma clave sigue aceptado. Cada decisión puede cambiarse en la misma
página. Una tienda con un certificado reconocido funciona como antes, sin nada
que decidir. Estas reglas son propias del puente; la especificación de Lantern
no las trata.

### Los juegos de las tiendas, guardados en el puente

Un juego que una consola toma de una tienda se lee allí una sola vez. Cada parte
que llega se comprueba, se guarda en el disco del puente y se envía desde ahí a
todas las consolas que la piden, incluso mientras el resto sigue llegando. Un
juego guardado se sigue sirviendo cuando su tienda está apagada. Los archivos de
sus carpetas nunca se copian.

- **Espacio.** Una quinta parte de lo que está libre en el disco, salvo que
  indique un tamaño en *Ajustes › Juegos guardados*. Una décima parte del disco
  siempre queda libre, sea cual sea el tamaño indicado.
- **Cuando no queda espacio.** Salen primero los juegos que menos consolas han
  pedido últimamente, nunca uno que se esté descargando. Un juego menos pedido
  que todos los guardados se transmite sin guardarse.
- **Siempre aquí.** Fije un juego en su página de la *Biblioteca*: el juego, su
  última actualización y sus DLC se leen antes de que nadie los pida y nunca
  dejan sitio a otros. *Biblioteca › Juegos guardados* dice qué hay aquí y por
  qué.
- **Actualizaciones nuevas.** La actualización de un juego que tienen tres
  consolas o más se lee aquí por la noche, entre la 1 y las 7, para que nadie
  espere a la tienda. Indique otras horas con `ahead_from` y `ahead_to` (la
  misma dos veces: en cualquier momento), o `ahead = false`.
- **Una carpeta lenta.** Una carpeta en un NAS con una red lenta puede tratarse
  como una tienda: *Esta carpeta es lenta* en *Fuentes*, o `slow = true` en su
  `[[sources]]`.
- **Dónde.** En `cache/`, en la carpeta de estado. Si muchas consolas descargan
  de su servidor, indique una carpeta en un disco rápido (en un contenedor,
  móntela antes) y no un recurso de red.
- **Copias de seguridad.** Los juegos guardados no están en ellas: las tiendas
  los siguen teniendo. Deje fuera `cache/` si copia usted mismo la carpeta de
  estado.

```toml
[cache]
enabled = true
gib = 0                      # 0: una quinta parte de lo libre
ahead = true                 # las actualizaciones nuevas, antes de que nadie las pida
ahead_from = 1               # entre estas horas
ahead_to = 7
directory = "/data/games"    # opcional
```

Desactivarlo, o elegir otra carpeta, elimina lo que estaba guardado.

### Un servidor RomM

Si el puente puede montar la biblioteca de RomM en solo lectura, agrega su
`roms/switch` como carpeta: es lo más rápido y funciona incluso con RomM
apagado. Si no, agrega el propio RomM (5.3 o posterior):

1. En RomM, crea un usuario para el puente, sin el rol de administrador, y un
   token de API para él con dos permisos y ninguno más: `roms.read` y
   `platforms.read`.
2. Pon el token en una variable de entorno del puente e indica el nombre de esa
   variable en *Fuentes* (`token_env`). El token en sí no se escribe ni en la
   configuración ni en ningún registro.

La primera lectura hace pasar una vez toda la biblioteca de Switch por el
puente, a la velocidad `remote_rate`, para calcular los hashes, y RomM anota
cada archivo como una descarga en su propio registro. Con RomM apagado, las
demás fuentes siguen como siempre y sus juegos vuelven a poder descargarse
cuando regresa. Los paquetes cortados en partes, los archivos comprimidos y el
homebrew se dejan fuera: *Archivos ignorados* dice por qué en cada caso. Un
`.nup` se sirve igual que desde una carpeta, en cuanto el puente ha leído su
encabezado.

Un juego sin id de título en el nombre se reconoce por el encabezado de su
paquete, que el puente lee con unas pocas solicitudes pequeñas (RomM anota cada
una como una descarga). Sirve para cualquier tienda y no necesita ninguna
clave. Un volcado de cartucho (XCI) y un paquete sin ticket no suelen decir qué
juego son: agrega `[id de título]` a su nombre. O, como administrador, presiona
*Elegir el juego* en *Biblioteca › Archivos ignorados*: búscalo por su nombre o
escribe su id, e indica si el archivo es el juego, una actualización o un DLC.
El archivo no se modifica. La elección vale hasta que la quites o el archivo
sea reemplazado, no se usa si el archivo resulta decir otro juego, y está en la
copia de seguridad.

El puente toma también lo que elegiste en RomM para cada juego: nombre, texto,
géneros, editor, fecha, portada, capturas y clasificación por edades. Estos
datos van antes que los de Atlas; cuando varias fuentes describen un juego, cada
campo viene de la primera que lo tiene, en el orden de *Fuentes*. Un nombre que
RomM solo leyó del archivo no se toma, y una clasificación por edades solo
cuenta si RomM nombra el organismo que la dio. Las imágenes pasan por el puente,
y el token no llega nunca a una consola ni a un teléfono.

Si la carpeta de RomM ya es una fuente, agrega también RomM y marca *Tomar solo
las fichas y las portadas* (`files = false`): los archivos se leen entonces en
el disco y a RomM solo se le piden las fichas. Un botón en *Fuentes* permite
cambiar de una opción a otra más tarde.

### Otro puente, o un servidor Lantern

Tu puente puede mostrar los juegos de otro: el de un familiar, o el tuyo en
otro lugar. En *Fuentes*, elige *Otro puente, o un servidor Lantern*, indica su
dirección `https://` y presiona *Agregar*. La página muestra un código: quien
administra el otro servidor lo aprueba en *Vinculaciones*, para la cuenta que
elija. Con una invitación, pega su enlace: no hay nada que aprobar.

Tu puente tiene entonces los derechos de esa cuenta y ninguno más: un límite de
edad, una suspensión o un juego oculto allí cuenta también aquí, y cuando se
retira el acceso sus juegos salen de tu biblioteca al momento. Si el otro
servidor solo está apagado, sus juegos siguen en la lista, y los guardados aquí
se siguen enviando.

Un juego pasa por un solo puente: los que el otro toma de otro servidor más se
dejan fuera, así que dos puentes pueden leerse el uno al otro. Un puente
abierto a todos (`public`) no lee ningún otro. El acceso está sellado en
`links.json`, junto a la configuración. La copia completa lo contiene, el zip
no: tras restaurar un zip, vuelve a conectar.

Si ese puente es de otra persona, indícalo al agregarlo: nadie ve sus juegos
hasta que elijas quién. La página *Puentes conectados* dice, para cada puente,
lo que le das, lo que recibes y quién lo ve, y corta la conexión. [Cómo
funcionan los puentes conectados](linked-bridges.md) (en inglés).

Otro puente también puede ser el **espejo** del tuyo, o el tuyo el del otro:
guarda copias de los juegos que más piden las consolas y los entrega él mismo.
En la tarjeta de la fuente, *Servir sus archivos como espejo*; en el puente al
que pertenecen los juegos, *Fuentes › Espejos* y luego *Aceptar*. Una máquina
también puede hacer solo eso. Acepta solo una máquina de confianza: guarda
juegos enteros. [Cómo funcionan los espejos](mirrors.md) (en inglés).

Cuando tu puente está caído, una consola sigue tomando sus juegos de tus
espejos, con un **pase** recibido en su última visita, válido 7 días. No se
puede anular: una consola que revocas puede seguir hasta que termine el suyo,
en un espejo que no alcanza tu puente. El número de días está en *Ajustes ›
Cuando este puente está caído*. Tras una restauración, los pases dados antes ya
no valen nada. [Lo que las consolas siguen
encontrando](mirrors.md#while-your-bridge-is-down) (en inglés).

Dos puentes también pueden **sustituirse** el uno al otro: cada uno deja en el
otro una copia sellada de sí mismo, y el día en que una máquina falla, la otra
vuelve a iniciar su puente, con las mismas cuentas y consolas. Elige lo que
dejas en *Fuentes › Relevo*, y haz que lo acepten allí. Nadie toma el relevo
por sí solo: hace falta tu clave de recuperación (sección 2). [Cómo funciona el
relevo](standby.md) (en inglés).

### Homebrew de Bivouac y de otras fuentes

*Homebrew* lee una vez al día
[Bivouac](https://boreale-labs.github.io/Bivouac/), una lista pública de
homebrew. Nada de ella llega a las consolas antes de que lo elijas: *Elegir
homebrew* muestra cada uno con sus riesgos conocidos primero, su nivel, lo que
necesita y qué usar en su lugar cuando su autor lo dejó. El que puede dañar una
consola o abrirla a otros solo se ofrece cuando marcas que leíste por qué.

El puente toma cada archivo una sola vez de su autor, comprueba su tamaño y su
SHA-256, lo guarda y lo sirve a todas las consolas desde su propio disco. Un
archivo que no es el descrito no se sirve. Si más tarde se conoce un riesgo
grave, el homebrew se retira de las consolas e *Inicio* lo dice: tú decides.

*Lo que ofrece por sí sola* permite ofrecer todo a partir de un nivel; los que
tienen un riesgo conocido quedan fuera salvo que digas lo contrario.
*Desactivar* detiene la lectura y conserva lo que elegiste.

*Agregar una fuente* acepta la dirección de cualquier otra fuente en el mismo
formato abierto. La página muestra primero su nombre y su host: solo responde
de ella quien la publica. Una dirección de tu propia red se rechaza salvo que
digas que es tuya. Algunos homebrew se instalan a mano, porque sus archivos van
donde un servidor no puede escribir: su página lo dice. Lo que elegiste está en
`homebrew-choices.json`, que contienen los dos respaldos.

## 5. Actualizaciones

Todavía no se ha publicado ninguna versión, así que actualizar significa traer
una imagen de desarrollo más reciente:

1. Haz un respaldo (sección 2).
2. Descárgala: `docker compose pull`.
3. Reinicia: `docker compose up -d`.

`dev` avanza con cada cambio. Para elegir cuándo actualizar, o para volver atrás
si una imagen falla, indica la imagen de un commit,
`ghcr.io/boreale-labs/lantern-bridge:sha-<commit>` (los primeros siete
caracteres); se conserva 30 días. Desde un clon, ejecuta en su lugar
`git pull && git submodule update --init --recursive` y reinicia.

La configuración guardada desde las páginas se aplica sin reiniciar. Solo la
dirección y el puerto en los que escucha el servidor (`--host`, `--port`) lo
requieren. Antes de actualizar, conserva un respaldo que puedas restaurar: una
restauración rechaza un archivo con un esquema más reciente, así que volver a
una versión anterior implica restaurar un archivo creado por esa versión.

El puente consulta GitHub una vez al día para saber si hay una versión más
reciente y lo indica en *Inicio* (`update_check = false` lo desactiva).
No descarga nada.

### Mientras trabajas en el servidor

Para cambiar un disco o mover los juegos, pon el puente en mantenimiento en lugar
de detenerlo. Las consolas reciben el aviso, conservan su biblioteca, dejan sus
descargas en espera y continúan solas después, unas pocas a la vez.

Empiézalo, planifícalo o termínalo en la página *Estado y registros ›
Mantenimiento*: cuánto dura, unas palabras para los jugadores y cuántas consolas
están descargando. Mientras dura, cada página lo dice arriba. El comando hace lo
mismo:

```sh
docker exec bridge lantern-bridge maintenance on --for 2h --text "De vuelta a las 23:00"
docker exec bridge lantern-bridge maintenance on --at 21:00 --until 23:00
docker exec bridge lantern-bridge maintenance status
docker exec bridge lantern-bridge maintenance off
```

- Lo que se estaba descargando sigue 15 minutos (`--grace`) y luego espera.
- El mantenimiento termina solo a la hora que indiques, salvo con `--stay`. Sin
  hora de fin, termina a las 24 horas. Un reinicio no cambia nada.
- Las páginas, `/healthz` y la API siguen abiertas, y una consola cuya cuenta tiene
  el permiso `admin` sigue leyendo la biblioteca.
- Una fuente que no responde mientras tanto no crea ningún incidente ni envía
  alertas antes del final. Un disco lleno o con fallas se sigue avisando de
  inmediato.
- Quienes lo eligieron en *Mis notificaciones* reciben un aviso un día antes
  (`--warn 1h`, `--warn never`), otro si cambia el horario, y al final si su consola
  tuvo que esperar.
- Deja el puente en marcha si puedes: una consola que no encuentra nada no puede
  saber por qué.

## 6. Acceso a las páginas de administración

El primer arranque escribe en el registro un **código de configuración** de un
solo uso (busca `setup code`). Ingrésalo junto con el nombre y una contraseña
segura para el propietario. `/admin/start` guía un puente vacío por su primera
fuente, su primera lectura y su primera vinculación. Primero pregunta para qué sirve el puente, y a un puente sin juegos no se le pide ninguna fuente. Después:

- **Roles.** Solo lectura ve *Inicio*, la biblioteca y la actividad; gestor
  agrega el historial, los dispositivos y las cuentas; administrador agrega las
  fuentes, la configuración, los registros y la página de desarrollador;
  propietario agrega la creación y asignación de roles, el respaldo y la
  exportación e importación de la configuración. Dale a cada cuenta el rol más
  bajo que necesite y quítale el rol a quien ya no lo necesite. El propietario
  también puede crear otros roles con los permisos elegidos (*Ajustes › Roles*)
  y darlos a cuentas o a los grupos de un inicio de sesión único; nadie da un
  derecho que no tiene.
- **Sesiones.** *Ajustes › Sesiones* muestra quién tiene la sesión iniciada y
  desde dónde. Cierra las sesiones que no reconozcas; una sesión termina sola
  después de 30 minutos de inactividad (8 horas como máximo).
- **Límites de inicio de sesión.** Cinco contraseñas incorrectas en cinco minutos
  desde una dirección, o treinta en quince minutos para un mismo nombre,
  bloquean los intentos siguientes por un rato; el historial registra el bloqueo
  sin la dirección.
- **Verificación en dos pasos.** Cada persona puede activarla para sí, en *Mi
  cuenta* o *Seguridad*: después de la contraseña, las páginas piden un código
  de seis dígitos de una aplicación de autenticación o de un gestor de
  contraseñas como 1Password. Diez códigos de recuperación, mostrados una sola
  vez, sustituyen a un teléfono perdido. *Ajustes › Verificación en dos pasos*
  la hace obligatoria para las cuentas con un rol, o para todos, pasados los
  días indicados (`[two_factor]`). Las consolas y los tokens de la API no se ven
  afectados. Un cambio importante (roles, acceso, tokens, copia de seguridad)
  vuelve a pedir la contraseña o el código diez minutos después de iniciar
  sesión. Para quien lo ha perdido todo, un administrador restablece la cuenta
  en su pestaña *Acceso* (alguien que no tenga menos permisos que ella, cuando
  tiene un rol); desde la máquina, `lantern-bridge account reset-two-factor
  <nombre>`. El reloj de la máquina debe estar en hora. Los secretos se sellan
  con `seal.key`, junto a los ajustes y en ninguna copia de seguridad;
  `LANTERN_BRIDGE_SEAL_KEY` indica otro archivo (32 bytes aleatorios en base64)
  para guardar la clave en otro lugar. Sin ella los códigos dejan de funcionar,
  y los de recuperación siguen sirviendo.
- **Llaves de acceso (passkeys).** En las mismas páginas, cada persona puede
  agregar llaves de acceso: inician sesión con la huella, el rostro o un PIN,
  sin contraseña ni código, y un gestor de contraseñas como 1Password las
  guarda en todos los dispositivos. Las páginas necesitan una dirección https
  con un nombre y un certificado que el navegador acepte sin avisos: una
  dirección IP o http no sirven. Una llave de acceso pertenece a ese nombre:
  si el servidor cambia de nombre, inicia sesión con la contraseña y agrega
  una nueva. Detrás de un proxy, configura `trusted_proxies` para que el
  servidor conozca el nombre abierto. Los comandos anteriores y el
  restablecimiento desde las páginas también quitan las llaves de acceso.
- **Inicio de sesión mediante un proveedor.** Con un proxy de autenticación,
  configura `[sign_in.proxy]` y `trusted_proxies` (el modo se niega a arrancar
  sin él). Con OpenID Connect, configura `[sign_in.oidc]` con `issuer`,
  `client_id`, `secret_env` y `public_url`; la dirección de redirección en el
  proveedor es `<public_url>/admin/login/oidc/callback`. Asigna los grupos del
  proveedor a roles en `[sign_in.roles]` y define `local = false` cuando todas
  las personas inicien sesión desde fuera, para que no se ofrezca ningún
  formulario de contraseña. Quien viene de fuera entra con el rol de sus grupos;
  *Mi cuenta* le permite crear su cuenta, ligada a lo que el proveedor o el
  proxy dice de esa persona y nunca a un nombre, y una cuenta que ya existe se
  liga desde su página *Seguridad*.
- **El historial** registra los cambios (quién, qué, cuándo) sin rutas ni
  secretos. Expórtalo desde las páginas (`/admin/activity/export`) cuando
  necesites conservarlo. Está en la página *Actividad*, debajo de lo que está
  en curso, y seis filtros lo ordenan: archivos, consolas, cuentas, mensajes,
  inicios de sesión y puente. La pestaña *Tráfico* muestra las velocidades,
  los equipos y los últimos días.

### Invitar a alguien

- **Un solo formulario.** *Cuentas › Invitar a alguien* pide un nombre y lo que
  la persona puede hacer, y crea la cuenta y su invitación a la vez. Para
  alguien que ya tiene cuenta, use *Agregar una consola* en su página: la
  consola recibe los permisos de esa cuenta.
- **Qué dar.** La página muestra después la dirección del servidor, un código y
  un código QR que abre ambos en un teléfono. Una invitación vale para una
  consola y siete días, salvo que lo cambie en *Opciones*. Quien tenga el
  código puede usarlo: déselo solo a esa persona; *Revocar esta invitación* la
  detiene al momento.
- **La dirección es la que usó para abrir las páginas.** Ábralas en la
  dirección que usan las consolas, no en `localhost`: la página lo dice cuando
  no tiene una dirección que dar.
- **Sigue a la consola.** Deje la página abierta: dice cuándo se ha vinculado
  la consola.

### Las páginas de las cuentas

- **Abrir una cuenta a su persona.** En la pestaña *Acceso* de la página de la
  cuenta, *Crear un enlace* da un enlace que sirve una sola vez, en un plazo de
  siete días. La persona elige allí una contraseña, o inicia sesión con su
  proveedor de OpenID Connect. En `/account` ve sus dispositivos y su
  actividad, y aprueba ella misma un dispositivo nuevo, dentro de los derechos
  de la cuenta. Nunca llega a `/admin/`.
- **Usar un certificado que los navegadores acepten.** Estas páginas responden
  allí donde responde la biblioteca, con o sin `admin_lan_only`, y rechazan
  `http://` desde otra máquina. Dé al proxy un certificado de una autoridad
  pública; para un servidor accesible solo en su red, el desafío DNS de la
  autoridad da uno sin abrir ningún puerto. Nadie debería escribir una
  contraseña tras una advertencia del navegador: apruebe usted el dispositivo,
  o dé un código de invitación.
- **Proveedor.** Con OpenID Connect, registre también
  `<public_url>/account/login/oidc/callback` como dirección de redirección.
- **Página de estado.** `/status` dice a las personas si el puente funciona:
  cada servicio, desde cuándo, y los incidentes recientes, sin dirección,
  archivo, versión ni nombre. La ve quien haya iniciado sesión en una cuenta;
  *Ajustes › Acceso* (`status_page`: `accounts`, `everyone` o `admins`) la abre
  a todo el mundo o la reserva a los administradores, que la tienen con los
  detalles en *Estado y registros*.
- **Actividad.** `[account_pages]` contiene `activity_days` (30 de forma
  predeterminada, de 0 a 90; 0 no guarda nada) y `enabled` (`false` cierra las
  páginas). De cada descarga, la lista contiene también las versiones y cuándo
  se descargó cada una por última vez; la página lo dice. Las páginas de
  administración no muestran esta lista, pero está en `diary.sqlite3`, que
  usted puede abrir: dígaselo a quienes usan el servidor. Con su acuerdo,
  *Estadísticas* lee las descargas que contiene (véase *Telemetría*). La misma
  página muestra a cada persona cuánto recibieron sus consolas, a qué velocidad
  y qué las frenó del lado del servidor, en 24 horas, 7 días o todo el tiempo
  que se conserva; borrar la actividad también borra esto.
- **Una copia de sus datos.** *Descargar una copia*, en su página, da todo lo
  que el puente guarda sobre la cuenta en un archivo ZIP: dispositivos,
  actividad, mensajes, solicitudes, copias de partidas, copias de apps y
  telemetría. No contiene contraseñas ni códigos, ni nombra a ningún
  administrador. Sí contiene la última dirección de red de cada dispositivo, y
  todas las personas que comparten la cuenta pueden descargarlo.
- **En la consola.** Una app Lantern que pide el permiso `account` muestra la
  misma cuenta, los mismos dispositivos y la misma actividad, y puede borrar la
  actividad. *Completo* e *Infantil* tienen este permiso; *Invitado* no. Un
  dispositivo vinculado antes de que su app lo pidiera debe vincularse de nuevo.
  Todo dispositivo puede cerrar su propia sesión: su acceso termina también en
  el servidor.
- **Copia de seguridad.** La copia no contiene ni las contraseñas
  (`people.json`) ni la actividad. Después de una restauración, dé enlaces
  nuevos.

### Mensajes

- **Qué son.** Una persona le escribe desde su aplicación Lantern o desde
  `/account`, y usted responde en *Mensajes*. También puede anunciar algo a
  todas las cuentas. Los administradores y el propietario leen estas
  conversaciones; los gestores y las cuentas de solo lectura, no. Cada cuenta
  solo ve la suya.
- **Más que texto.** Un mensaje puede tener un título, palabras en negrita,
  listas, una imagen y una prioridad, y mostrarse en la lista, como
  notificación, como banner o a pantalla completa. Hasta tres botones abren un
  juego, una actualización, un homebrew, una pantalla de la aplicación o un
  enlace, o hacen una pregunta: *Mensajes* cuenta entonces las respuestas y dice
  quién las dio. Una vista previa muestra el resultado antes de enviarlo. Una
  aplicación que no sabe mostrar todo esto muestra el texto. `rich = false` en
  `[messages]` lo desactiva.
- **El editor.** *Mensaje nuevo* muestra el texto tal como quedará (se puede
  pegar de otro sitio, y deshacer), con la pantalla de la consola al lado,
  oscura o clara, y lo que falta antes de enviarlo. Lo que escribe se guarda en
  el puente mientras teclea, solo para usted: sus borradores esperan en *Por
  enviar* y se borran cuando nadie los toca durante `days` días.
- **Probar antes.** *Enviármelo primero* entrega el mensaje a la cuenta que
  usted elija, y a nadie más. Cuando alguien responde a una pregunta, las
  notificaciones y los avisos del dispositivo lo dicen, nunca qué respondió.
- **Más tarde.** *Cuándo sale* toma un día y una hora, en su zona horaria. Quién
  recibe el mensaje se decide cuando sale. Si el puente está apagado en ese
  momento, lo envía al volver, con una hora de retraso como máximo; después, el
  mensaje espera su decisión en *Por enviar*. Un reinicio nunca lo envía dos
  veces.
- **Diez segundos para cancelar.** Lo que envía desde el editor sale diez
  segundos después: *Cancelar el envío* lo convierte de nuevo en borrador. Los
  demás administradores ven en *Por enviar* lo que espera, y pueden detenerlo.
- **Plantillas.** *Guardar como plantilla* guarda el texto, los botones y cómo
  se muestra, para empezar otro mensaje. El puente trae cuatro. Las plantillas
  están en la copia de seguridad; los borradores y lo que espera, no.
- **Visto o no.** *Mensajes enviados* muestra quién vio cada anuncio y quién
  respondió, y *Estadísticas* lo resume. Solo quienes aceptan dicen lo que
  vieron, en su aplicación o con *Decir qué mensajes he visto* en su página: la
  cuenta y el minuto, nada más. Los demás constan como «desconocido», nunca como
  «no visto». *Detener y borrar* borra lo que se dijo. `views = false`, o
  desactivar los mensajes, borra todas las vistas y todos los acuerdos.
- **Recordar.** Debajo de un mensaje de *Mensajes enviados*, unos botones
  escriben a quienes no lo han visto, no han respondido o dieron una respuesta:
  abren *Escribir a las consolas que elija* con ese filtro, y el mensaje queda
  por escribir. Nada se envía nunca solo. Un recordatorio solo llega a las
  personas que también aceptaron ser elegidas para mensajes, en la telemetría
  de su consola; el botón dice cuántas son. «No visto» solo se dice de quienes
  comparten lo que han visto. Si agrega otro filtro, las consolas que no se
  pueden nombrar dejan de mirarse: ambas cosas juntas dirían quiénes son.
- **Quién puede escribir.** Una cuenta nueva con el perfil *Completo* o
  *Infantil*. Una cuenta anterior a los mensajes no tiene ese permiso hasta
  que usted la marque en *Mensajes*, y después sus dispositivos tienen que
  vincularse de nuevo: un dispositivo vinculado nunca gana un permiso por sí
  solo. Una invitación anterior conserva los permisos que tenía.
- **Avisos.** El historial, las notificaciones y MQTT dicen quién escribió y
  desde qué dispositivo, nunca el texto.
- **Límites.** `[messages]` contiene `enabled` (`false` los desactiva), `days`
  (90 de forma predeterminada, de 1 a 365: después se borra el mensaje),
  `kept` (500 por conversación), `per_minute` (10) y `per_day` (100) para lo
  que puede escribir una cuenta.
- **Borrado y copia de seguridad.** Al eliminar una cuenta se borran sus
  mensajes. La copia de seguridad no contiene ninguno (`messages.sqlite3`,
  `messages-handled.json`, `sendings.sqlite3`, `outbox.sqlite3`): tras una
  restauración en una computadora nueva, las conversaciones se pierden.

### Peticiones de juegos

- **Quién pide qué.** Una app Lantern puede pedir un juego que la biblioteca no
  tiene. *Peticiones de juegos*, en el menú, tiene una línea por juego, con
  quién lo pidió y cuándo; *Inicio* muestra las últimas. La página de una
  cuenta tiene sus propias peticiones, y la persona las ve en `/account`, donde
  puede retirar una.
- **Responder.** *Rechazar* deja espacio para una palabra de explicación,
  *Escribir* abre un mensaje y *Marcar como agregado* sirve para un juego que
  el puente no ve. Cada respuesta va a todos los que lo pidieron, o a una sola
  persona desde la página de su cuenta, y es definitiva. Una petición se cierra
  sola cuando el juego llega a la biblioteca.
- **Quién puede pedir.** Una cuenta con derecho a pedir juegos: los ajustes
  *Completo* e *Infantil* lo tienen, *Invitado* no.
- **Pedir a un amigo.** *Pedir a un amigo* pasa una petición al puente de otra
  persona, de una en una: lee el nombre del juego y el de su puente, nunca
  quién lo pidió. Un puente conectado que le pide un juego tiene su propia
  línea. [Cómo funciona](linked-bridges.md#ask-a-friend-for-a-game) (en
  inglés).
- **Desactivarlo.** `enabled = false` en `[requests]`, o *Ajustes › Peticiones
  de juegos*: nadie puede pedir ya y las páginas desaparecen. Lo pedido se
  conserva hasta que vuelva a activarlo.
- **Borrado y copia de seguridad.** El puente guarda quién pidió qué juego,
  cuándo, y la respuesta, en `requests.sqlite3`. Al eliminar una cuenta se
  borran sus peticiones. La copia de seguridad no contiene ninguna.

### Deseados y juegos elegidos en un sitio web

- **Los deseados.** Cada persona tiene una lista de juegos que quiere
  recordar, *Mis deseados* en `/account`. Una consola que sincroniza sus
  deseados con este servidor muestra la misma lista. Usted no la ve en la
  administración.
- **Cuando sale un juego deseado.** *Mis deseados* muestra el día de salida de cada juego, o el mes, trimestre o año anunciado, con un enlace a su página en la eShop. Quien eligió *Ha salido un juego deseado* en *Mis notificaciones* recibe el aviso una vez, el día de la eShop de su idioma (Europa, América o Japón) o, si no, el más temprano conocido: en la página, en sus dispositivos, por correo o en el resumen. El primer deseo lo activa, en la página y en los dispositivos. Solo se anuncia un día concreto, una fecha que se mueve no se repite, y un juego que ya había salido al desearlo no se anuncia. Un correo nombra el juego, así que el servicio que lo transporta lee ese nombre; una notificación en un dispositivo no nombra nada. Las fechas son las de Atlas (`platforms/switch/dates.json`), leídas una vez al día y comparadas en el puente: nada de un deseo sale de él. Con `atlas = false`, nada de esto aparece.
- **La domótica.** Cuando uno de sus [webhooks](webhooks.md) recibe *Juego deseado publicado*, o la API está activa, *Mis notificaciones* ofrece a cada persona avisarla también. Está desactivado hasta que lo marque, y el evento nombra entonces su cuenta y el juego.
- **Seguir un juego o una serie.** *Lo que sigo*, en `/account`, avisa a una
  persona de las actualizaciones y los DLC de un juego, o de los juegos nuevos
  de una serie; un juego de sus deseados avisa cuando llega. Cada persona elige
  dónde en *Mis notificaciones*. Muchos archivos que llegan juntos son un solo
  mensaje, y un juego por encima del límite de edad más estricto, el de la
  cuenta o el de sus consolas, nunca se anuncia.
- **Para usted.** La página de inicio de `/account` sugiere juegos de este
  servidor parecidos a los que la persona juega, ha descargado aquí o sigue,
  con el motivo. Se calcula como en las apps de la consola: parecido (Atlas), saga, estudio, géneros, fama y notas. Lo que juega y tiene sale de la
  telemetría que comparten sus consolas, nunca de una app aceptada solo para
  las clasificaciones, y deja de usarse si usted desactiva la telemetría. Solo
  esa persona ve la lista. Un juego que su límite de edad oculta nunca se
  propone ni se nombra. Puede descartar un juego u ocultar la sección.
- **La página de un juego.** En `/account` dice primero cuál de sus consolas
  tiene el juego, en qué versión y qué falta por instalar; después, el espacio
  que ocupa y cuánto esperaría una consola. Solo conoce las consolas cuya app
  Lantern se lo dice. La tuya, en la biblioteca, dice cuántas consolas tienen el
  juego y cuántas lo descargaron en 30 días, nunca cuáles ni de quién, y lleva a
  su página en Atlas.
  Una consola con un sistema más antiguo que lo que descargaría, el juego o
  su actualización, se señala allí y junto al botón de envío, con las dos
  versiones; la suya dice cuántas hay. Hace falta un paquete que indique o
  implique un sistema y una consola que comparta el suyo.
  La página del juego enlaza entonces, en Bivouac, a Goldleaf (quitar una
  actualización instalada) y a Sphaira (opciones que rebajan lo exigido).
- **Enviar un juego a una consola.** En la página de un juego que usted tiene,
  *Enviar a una consola* deja elegir una de las consolas propias, o todas. La
  consola viene a buscar el juego la próxima vez que se abre su aplicación
  Lantern, y pregunta antes de descargarlo, salvo que su dueño haya elegido
  otra cosa allí. *Mis envíos* dice qué espera, qué está instalado y qué se
  rechazó o falló, y permite cancelar. La aplicación de la consola tiene que
  saber hacerlo; una consola vinculada antes tiene que vincularse de nuevo. Un
  juego espera 30 días como máximo y nunca pasa un límite de edad. *Ajustes ›
  Enviar juegos a sus consolas* lo desactiva todo. Los envíos están en
  `pickups.sqlite3` y son solo de quien los hizo: usted no los ve. Al eliminar
  una cuenta se borran los suyos, y la copia de seguridad no contiene ninguno.
- **Llegar desde un sitio web.** Un sitio que muestra juegos puede enlazar a
  uno en su servidor, en
  `/.well-known/lantern-title?platform=switch&title_id=0100ABCD00010000`. La
  persona inicia sesión y encuentra el juego: si su servidor lo tiene, un
  botón para pedírselo y otro para agregarlo a sus deseados. Abrir el enlace
  no cambia nada, y el sitio no se entera de nada. Un juego por encima del
  límite de edad de una cuenta se muestra como uno que usted no tiene.
- **Enviar su lista a un sitio.** Un sitio como
  [Atlas](https://atlas.boreale.dev) puede decir qué juegos están ya en su
  servidor, una vez que la persona le envía su lista: parte del sitio, inicia
  sesión y presiona un botón que nombra el sitio. Este recibe los números de
  los juegos que ella ve, nada más, y los guarda en su navegador. *Ajustes ›
  Sitios web*, o `[sites]` con `enabled` y `origins`, dice qué sitios pueden
  pedirla. Está desactivado hasta que usted lo active, salvo si su biblioteca
  está abierta a todos.
- **Guardar su propia lista para un sitio.** Quien marca juegos en un sitio
  así (jugados, en propiedad, deseados) puede hacer que su cuenta de aquí
  guarde esa lista, para encontrarla en sus otros dispositivos. Parte del
  sitio, inicia sesión y presiona un botón que lo nombra; el sitio une
  entonces la lista de ese dispositivo con la guardada aquí. El sitio recibe
  esa lista y nada más, y no lee nada por sí mismo: la persona presiona el
  botón cada vez. Ve lo que se guarda, y lo borra, en *Mi cuenta*. El mismo
  ajuste dice qué sitios pueden pedirlo. Las listas están en
  `site-lists.sqlite3` y son solo de quien las hizo: las páginas no se las
  muestran a usted. Al eliminar una cuenta se borran las suyas, y solo la
  copia completa las contiene.
- **Desactivarlo.** El enlace solo responde mientras las páginas propias de
  las cuentas estén activadas.
- **Borrado y copia de seguridad.** Los deseados, y lo que cada consola dice
  tener instalado, están en `sync.sqlite3`. Al eliminar una cuenta se borran
  los suyos. La copia de seguridad no contiene ninguno.

### Servicios

*Configuración › Servicios* muestra todo lo que hace el bridge: una tarjeta por servicio con sus partes. Las solicitudes de juegos, los juegos enviados a una consola, los juegos en caché, los mensajes, los feeds RSS, la telemetría, el historial, las clasificaciones y las métricas se activan y desactivan allí; los respaldos de apps y las partidas guardadas se ponen en *Desactivado*, *Opcional* (predeterminado), *Propuesto* o *Exigido*; el resto dice si está activo y lleva a su propia página. Lo desactivado sale de los menús. Lo que las personas guardaron se queda y se puede seguir recuperando y borrando. Una consola que pide un servicio exigido y cuyo usuario lo rechaza no se vincula; las ya vinculadas nunca se bloquean, y a una aplicación demasiado antigua para pedirlo se le indica que se actualice. *Juegos* también tiene interruptor: desactivado, el bridge no tiene biblioteca. No se lee ninguna fuente, las consolas no reciben ningún juego (el homebrew, los respaldos y lo demás siguen), y las solicitudes, los envíos, los deseos, los trucos, las llegadas, los bridges vinculados y los espejos se detienen con él. Sus archivos de juegos no se tocan y todo vuelve con el interruptor. Con *Juegos* y *Homebrew* desactivados, *Descargas* también se desactiva, y la página dice cuántos juegos guardados borra.

### Copias de apps

- **Qué son.** Una app de la consola (un homebrew que habla Lantern) puede
  guardar aquí una copia de sus propios datos: su configuración y lo que
  registró. Antes la cifra en la consola, con una clave que el puente nunca
  tiene. *Copias de apps* le muestra quién guarda cuántas, su tamaño y la
  fecha de la última, nunca su contenido. Cada persona ve y borra las suyas en
  `/account/app-backups`.
- **Quién puede.** Una cuenta nueva con el perfil *Completo* o *Infantil*. Una
  cuenta anterior no tiene ese permiso hasta que usted la marque en *Copias de
  apps*, y después sus dispositivos tienen que vincularse de nuevo. En la
  consola, la persona todavía debe activar la copia en la app. Tras la
  actualización que las trae, *Inicio* lo indica hasta que pulse
  *Entendido*.
- **Límites.** `[app_backups]` contiene `size_mib` (8, la copia más grande),
  `kept` (10 por app y por consola: se va la más antigua), `device_mib` (128
  para una consola), `account_mib` (256) y `account_kept` (200) para una
  cuenta. Más allá, una copia nueva se rechaza hasta que se borre algo.
- **Desactivarlas.** Con `enabled = false` no se acepta ninguna copia nueva.
  Sus propietarios todavía pueden recuperar y borrar las que hay; cuando no
  queda ninguna, las apps dejan de ver la función.
- **Borrado y copia de seguridad.** Al eliminar una cuenta se borran sus
  copias de apps. También puede borrarlas todas desde la página de la cuenta:
  la cuenta y sus dispositivos se quedan. Lo que deja una cuenta desaparecida
  (por ejemplo, tras una restauración) sigue en la lista de *Copias de apps*,
  donde usted lo borra. Están en la carpeta `app-backups`, junto a los demás
  archivos del puente, y la copia de seguridad del puente no las contiene:
  copie usted esa carpeta, con el puente detenido, si las quiere tras una
  restauración en una computadora nueva. Nadie puede ayudar a quien perdió la
  clave: solo su app la tiene.

### Telemetría

- **Qué es.** Una consola puede hablarle de sí misma: su sistema, los juegos y
  el homebrew instalados, y el tiempo de juego por semana. Una app que habla
  Lantern lo pregunta antes a la persona, en la consola, parte por parte, y no
  envía nada antes de su acuerdo. Está activada de forma predeterminada.
- **Quién la ve.** Usted y los gestores, en *Consolas* y en la página del
  dispositivo, con el nombre de la cuenta y el del dispositivo. Cada persona
  ve en `/account/telemetry` lo que enviaron sus consolas, y lo detiene allí:
  una parte, una app o todo. Lo que se detiene se borra aquí de inmediato.
- **Lo que usted pide.** *Ajustes › Lo que pide este servidor* indica, para
  cada cosa que una consola puede compartir, si es *Opcional* (la aplicación
  pregunta y la línea empieza en No), *Propuesto* (la línea empieza en Sí y la
  persona aún puede decir que no) o *Exigido* (una consola cuyo usuario lo
  rechace no se vincula, y una que deje de hacerlo después queda retenida
  hasta que su usuario vuelva a aceptar). Al principio todo es opcional.
  Exigir solo vale junto con *Ver cada consola*, *Estadísticas*, *Escribir a
  consolas elegidas* o *Clasificaciones*. Puede indicar un día hasta el cual
  las consolas ya vinculadas conservan su acceso; *Consolas* señala las
  retenidas, y retener no borra nada. Una aplicación anterior a esta opción ya
  no puede vincularse con un servidor que exige algo. En el derecho europeo,
  una casilla marcada de antemano no es un consentimiento, como tampoco lo es
  uno del que dependa el acceso: lo que proponga o exija es responsabilidad
  suya. Mientras un dispositivo se vincula, la página donde usted lo aprueba
  muestra lo que su usuario aceptó, en qué punto está la vinculación y el
  tiempo que le queda a su código.
  Cada cosa puede también quedar *Rechazada*: la app no la pide, y el bridge
  no guarda nada de ella, aunque una app la envíe. Rechazar borra lo que ya
  se había recibido, por eso la página pide confirmación.
- **Quién descarga qué.** *Estadísticas* se abre en *Descargas*: cuánto salió
  de este servidor, día a día; qué consolas descargaron más; a qué horas y qué
  días; hacia qué redes y desde qué fuentes; y lo que falta: los juegos que se
  piden, los que tienen una versión más reciente y los que están en las
  consolas y no en este servidor. El servidor sabe por sí mismo cuánto
  descargó cada consola. Qué juegos se descargaron solo se cuenta en las
  consolas cuya persona aceptó compartirlo, y la página nunca dice qué consola
  descargó qué juego. Lo que descargó cada consola y las horas se guardan 90
  días; el resto, 400.
- **Estadísticas.** *Estadísticas* cuenta las consolas cuya persona también
  aceptó eso: qué sistemas, modelos y apps tienen, hoy y durante un período
  (7, 30, 90 o 365 días, o dos fechas), comparado con el período anterior si lo
  pide. *Consolas* las muestra una por una, ordenadas por la columna que
  elija, si la persona también aceptó que se vean; de las demás, la página
  solo dice cuántas hay. *Juegos y homebrew* dice cuántas consolas tienen cada
  juego y cada homebrew, y cuántas tienen una versión anterior a la más nueva:
  la de este servidor o, para un juego que no tiene, la que conoce Atlas.
  También muestra, día a día, cuántas consolas tenían algo desactualizado. Un
  homebrew solo se compara si este servidor lo ofrece con el mismo
  identificador. Los filtros acotan estas páginas: un modelo, una versión del
  sistema o de una app, un juego instalado o no, cuánto hace que una consola
  dio noticias. Cada cifra de hoy abre las consolas que hay detrás. Un filtro
  juzga lo último que dijo cada consola, y una consola que no lo dijo nunca se
  elige; la página dice cuántas hay. Los recuentos de los días pasados no
  nombran a nadie, así que no se pueden filtrar: con un filtro, las cifras son
  las de hoy, y el gráfico de los sistemas durante el período se dibuja con
  las consolas que tienen un historial (más abajo), cada una desde el día en
  que empieza; la página dice cuántas de las elegidas son. Si no hay ninguna,
  una frase ocupa el lugar del gráfico. *Juegos y homebrew* solo muestra el
  día de hoy con un filtro. La dirección de una página contiene su período,
  sus filtros y su orden, así que puede guardarla. Una vez al día, el puente
  anota cuántas consolas tenían qué, por día UTC y sin ningún nombre. Estos
  recuentos se quedan 400 días, incluso cuando una persona detiene o borra su
  telemetría, y su página lo dice. En un grupo pequeño, aún se puede adivinar
  de quién es una consola. Un día que el puente no contó aparece como un
  hueco, nunca como un cero. Están en `statistics.sqlite3`, que la copia de
  seguridad del puente sí contiene.
- **Tiempo de juego.** *Estadísticas › Tiempo de juego* suma el tiempo jugado
  por semana, por juego y por consola, en las consolas cuya persona aceptó
  compartirlo y que se cuente. Una consola no dice quién jugó, ni el día ni la
  hora, así que un período se compone de semanas enteras, de lunes a domingo:
  la última o las 4 últimas terminadas, las 12 que envía una consola (con la
  que está en curso) o las semanas entre dos que elija. Las consolas que
  tienen un historial se conocen desde más atrás: la página ofrece entonces
  también las últimas 26 y 52 semanas, y las 12 últimas terminadas se pueden
  comparar con las 12 anteriores. Una semana que una consola no cubre no se
  conoce: se excluye y aparece como un hueco si ninguna consola la cubre,
  nunca como un cero. La página dice cuántas consolas se excluyen y por qué.
  La comparación con el período anterior se hace entre las mismas consolas,
  las que cubren los dos enteros. Los filtros son los de las otras páginas, y
  solo se nombran las consolas cuya persona aceptó que se vean. *Consolas*
  tiene una columna con el tiempo jugado en esas mismas semanas. No se guarda
  nada más: cuando una persona deja de compartirlo, desaparece de aquí
  enseguida.
- **Desde una versión.** En cada página de *Estadísticas*, un período también
  puede empezar cuando una versión llegó a este servidor: elija entre los
  últimos 50 juegos, actualizaciones o homebrew. La fecha es el momento en que
  el puente la vio llegar. Para lo que ya estaba, es la fecha del archivo; para
  un homebrew, el día en que se publicó. La página dice cuál. El tiempo de juego
  empieza entonces en la primera semana completa que sigue.
- **Descargas.** Una app puede pedir a la persona un acuerdo más: que se lea lo
  que su consola descargó aquí. *Juegos y homebrew* tiene entonces una columna
  *Descargado*, cuántas consolas tomaron cada título durante el período, y un
  filtro elige las consolas que lo descargaron, o no, en los últimos días, desde
  que llegó la versión más reciente o entre dos momentos (UTC). No se guarda
  nada más para ello: es la lista de la página *Actividad* de la persona. Una
  consola sin ese acuerdo nunca se elige, se pregunte como se pregunte. Antes de
  que el puente llevara esa lista, o después de que una persona la borre, no lo
  sabe: la página lo dice, nunca «ninguna». Con `activity_days` en 0 o las
  páginas de las cuentas cerradas, no se pide ni se lee nada de esto.
- **Clasificaciones.** Las apps pueden mostrar a todas las cuentas cuatro listas
  de juegos de este servidor: los más jugados de las últimas 4 semanas, los que
  están en alza, los más instalados y los más descargados de esas mismas 4
  semanas. Es un acuerdo más, que la app pide en la consola: solo se cuenta a
  quien lo dio, una vez cada uno. Una lista da un orden, nunca un nombre, un
  número de cuentas ni un tiempo. Un juego necesita 10 cuentas para entrar, y
  una lista al menos 3 juegos. *Ajustes › Clasificaciones* acepta 1, 3, 5, 10 o
  cualquier número hasta 1000. **Con 1 o 2, cualquiera puede adivinar quién
  juega a qué**: resérvelo para personas que se conocen. Las apps dicen el
  número a cada persona antes de que acepte. Si lo baja, se vuelve a preguntar a
  todos y nadie cuenta hasta responder; si lo sube, no se pregunta a nadie y las
  listas se recalculan de inmediato. Si no, se calculan una vez por semana, para
  que no se pueda seguir a nadie de un día a otro; quien lo detiene sale de
  ellas en el recuento siguiente. *Estadísticas › Clasificaciones* muestra las
  listas tal como las reciben las apps, y un administrador puede quitar allí un
  juego. Está activado por defecto, pero no se cuenta nada antes de que las
  personas acepten. Los juegos más descargados se leen de la *Actividad* de las
  cuentas, solo para las personas que también aceptaron que se lean sus
  descargas; cuenta el juego, una actualización o un DLC. Esa lista necesita 4
  semanas enteras: deje `activity_days` en 29 o más (30 de forma
  predeterminada). Se calcula un lunes, así que tras una instalación nueva o un
  cambio puede llegar después de las demás; la página dice cuándo. En
  `[telemetry]`: `rankings`, `rankings_accounts`, `rankings_kinds`
  (`most-played`, `rising`, `most-installed`, `most-downloaded`) y
  `rankings_without` (los juegos quitados).
- **Escribir a las consolas que elija.** *Mensajes › Escribir a las consolas
  que elija* parte de los mismos filtros y escribe después a las cuentas de las
  consolas encontradas: las que tienen un sistema antiguo, las que no tienen un
  juego. Solo se miran las consolas cuya persona también aceptó ese uso, y la
  página dice cuántas deja fuera y por qué. Una consola solo se nombra si su
  persona aceptó también que se vea. Cada cuenta recibe el mensaje una sola
  vez; este dice que se eligió por lo que comparte una consola y lleva a
  `/account/telemetry`, donde la persona lo detiene. *Mensajes enviados* lo
  muestra junto a los anuncios. `messages = false` en `[telemetry]` lo
  desactiva: las apps dejan de pedirlo.
- **También las que lleguen más adelante.** En lugar de enviarse una sola vez,
  un mensaje así puede continuar durante 7, 30, 60 o 90 días: el puente vuelve
  a mirar los filtros cada vez que una consola da noticias y escribe a las
  cuentas que llegan a responder a ellos. La página dice antes cuántas lo
  reciben de inmediato y cuántas otras podrían recibirlo después. Una cuenta lo
  recibe una vez como máximo, hagan lo que hagan sus consolas. *Mensajes
  enviados* muestra lo que aún continúa y a cuántas cuentas ha llegado, y lo
  detiene en cualquier momento; lo enviado se queda. Como máximo continúan 20 a
  la vez, y un filtro sobre un mensaje solo elige una vez. Desactivar los
  mensajes o la telemetría los detiene todos.
- **Qué ha cambiado desde entonces.** Los filtros se guardan con el mensaje,
  sin ningún nombre, hasta que se borra (`sendings.sqlite3`, fuera de la copia
  de seguridad). *Mensajes enviados* dice entonces cuántas de esas consolas ya
  no responden a ellos, cuántas siguen respondiendo y de cuántas no se sabe:
  sin noticias desde el mensaje, o que ya no comparten. Es lo que cambió
  después del mensaje, no la prueba de que el mensaje sea la causa. Funciona
  tanto si las personas comparten lo que han visto como si no.
- **Velocidad de descarga.** Una app también puede compartir a qué velocidad
  descarga la consola desde aquí (`transfers`): en cuatro semanas como máximo,
  cuántas descargas de 200 MB o más, su velocidad, Wi-Fi o cable, el
  almacenamiento y qué las frenó. Nunca el juego ni el día. *Actividad › Red*
  dice entonces si son las consolas, su lugar o este servidor lo que frena a la
  mayoría, y qué ayuda; con menos de tres respuestas, no concluye nada. La
  persona ve lo mismo en su página. La página muestra también la evolución
  semana a semana: el puente conserva 400 días el número de consolas por causa,
  sin nombres y solo a partir de tres consolas.
- **Configuración.** `[telemetry]` contiene `enabled`, `sections` (`system`,
  `apps`, `homebrew`, `play`, `transfers`: el puente no pide nada más, y una
  parte que se quita se borra para todas las consolas) y `days` (180 de forma
  predeterminada, de 30 a 366: lo que envió una consola se borra pasado ese
  plazo desde su último envío).
- **El historial de una consola.** Una persona también puede elegir, en la
  app, que se guarde el historial de su consola: cada cambio de su sistema, de
  sus juegos y de su homebrew, con la fecha en que este servidor lo supo, y el
  tiempo de juego por semana más allá de las 12 semanas que envía una app.
  Usted lo ve en la ficha de la consola, y esa persona en
  `/account/telemetry`. `history = false` deja de ofrecerlo y borra todos los
  historiales. `history_days` es su duración: 365 por defecto, de 90 a 730, o
  `0` sin caducidad; en ese caso, una consola en silencio tampoco se borra
  después de `days`. Una duración más corta borra de inmediato; una más larga
  espera a que cada persona la acepte. Desactivar la telemetría también borra
  los historiales.
- **Desactivarla.** Con `enabled = false`, no se pregunta a ninguna consola y
  no se acepta nada nuevo. Lo guardado ya no se le muestra; sus dueños aún
  pueden borrarlo, y un administrador puede borrarlo todo desde *Ajustes › Telemetría*.
- **Borrado y copia de seguridad.** Revocar un dispositivo o cerrar su sesión
  borra lo que envió, y eliminar una cuenta borra todo lo suyo. Está en
  `telemetry.sqlite3`, que la copia de seguridad del puente no contiene.
- **Si su servidor está abierto a personas que no conoce,** usted es
  responsable de lo que guarda sobre ellas, y la ley puede darles derechos (el
  RGPD, en Europa). Dígales quién administra el servidor, por qué lee estos
  datos y cuánto tiempo los guarda, y pida solo las partes que utiliza.

## 7. Monitoreo

- `/healthz` devuelve el peor resultado de las verificaciones de estado, para un
  balanceador de carga o una verificación del contenedor.
- `/metrics` (texto de Prometheus) solo responde si `metrics = true`, y solo a
  direcciones de la red local, sin importar lo que diga `admin_lan_only`.
- *Actividad › Red* dice qué frena las descargas: una tienda, el disco, el
  puente, tu conexión o las consolas ([más](network.md), en inglés). Las
  mediciones están en `network.sqlite3`: 48 horas por consola, después solo
  sumas, nunca un juego ni una dirección completa. El respaldo no las incluye. Los
  nombres de tus redes, como *Club* para `192.168.20.0/24`, están en *Ajustes ›
  Redes*.
- Las consolas que descargan se reparten la velocidad de forma justa, sin ningún
  ajuste, sin importar cuántas conexiones abra cada una. *Ajustes › Límites* la
  limita para todas, a ciertas horas, para un lugar, una cuenta o una consola, y
  para lo que se lee en las tiendas ([más](network.md#sharing-the-speed), en
  inglés).
- Cuando muchas consolas llenan la línea, aquellas cuya aplicación sabe esperar
  pasan por turnos en lugar de ir todas lento: unas descargan bien y las demás
  conocen su lugar en la fila ([más](queue.md), en inglés). *Actividad › Fila de
  espera* muestra quién descarga y quién espera, y permite cambiar el orden o
  dar un pase rápido.
- `lantern-bridge status` muestra el avance del cálculo de hashes y el estado de
  las fuentes desde dentro del contenedor: `docker exec bridge lantern-bridge status`.
- *Diagnóstico* (administrador) genera un texto para pegar en una solicitud de
  soporte, sin contraseñas, tokens ni rutas a menos que marques la casilla.
  Léelo antes de compartirlo.

### Cuando hay consolas esperando

La [fila de espera](queue.md) (en inglés) no necesita ningún ajuste, y no la hay
mientras al puente le quede lugar. Cuando te digan que esperan mucho:

- Mira primero *Actividad › Red*. Si es una tienda o el disco lo que frena las
  descargas, no es la fila lo que hay que cambiar.
- Indica en *Ajustes › Velocidad y disco* lo que puede enviar tu conexión
  (`line_mbps`): así el puente sabe mejor cuándo hacer esperar.
- *Ajustes › Fila de espera* dice a cuántas consolas atiende a la vez. Una
  velocidad mínima más baja deja entrar más, cada una más despacio; un turno más
  corto hace avanzar la fila cuando algunas descargas son muy grandes.
- A quien no pueda esperar, dale un pase rápido desde *Actividad › Fila de
  espera*.
- Un [mantenimiento](administration.md) congela la fila: nadie pierde su lugar.
- En Home Assistant, la próxima versión de la integración Boréale cuenta las
  consolas en espera, una vez que le das la dirección del puente y un token. No
  nombra ninguna.

### Notificaciones en un teléfono o una computadora

- **Dónde.** *Mis notificaciones*, bajo tu nombre en la administración, y la
  pestaña *Notificaciones* de `/account` para las personas que alojas. Cada una
  elige qué se le comunica, y si llega a sus dispositivos o se queda en esa
  página. Nada está activado hasta que lo activa.
- **Qué se puede comunicar.** A las personas: un mensaje, la respuesta a una
  solicitud, juegos nuevos, un dispositivo o navegador nuevo en su cuenta. A los
  administradores, según su rol: una fuente caída o recuperada, un disco que se
  llena, un respaldo fallido, un índice dañado, inicios de sesión bloqueados, un
  inicio de sesión nuevo, un dispositivo por emparejar, mensajes, solicitudes,
  conversiones, una versión más reciente del puente. El texto en pantalla no
  nombra a nadie ni ningún juego; los nombres están en la página, 30 días. La
  respuesta a una solicitud también puede llegar a sus consolas, como un mensaje
  silencioso en la app Lantern.
- **Se necesita HTTPS.** Los navegadores solo aceptan notificaciones de una
  dirección `https://` con un certificado en el que confían. En `http://` o en
  una dirección IP, la página lo dice en lugar de ofrecer un botón que falla.
- **iPhone y iPad.** iOS 16.4 o posterior, y solo desde la pantalla de inicio: en
  Safari, *Compartir*, luego *Agregar a inicio*; después abre el puente desde su
  ícono y activa ahí las notificaciones. La página muestra estos pasos.
- **Horas de silencio.** Lo que ocurre entonces espera y llega en una sola
  notificación; lo urgente puede pasar.
- **Por correo.** Con el correo configurado y su dirección confirmada, las
  personas que alojas también pueden recibir por correo los mensajes, las
  respuestas y los juegos nuevos, al momento o en un resumen diario o semanal.
  Cada correo lleva un enlace que los detiene. La configuración del correo
  limita cuántos salen por día. Una dirección que rechaza un mensaje, o cuyo
  destinatario marca uno como spam, no recibe más hasta que la persona la
  confirme de nuevo o tú lo permitas en la página de acceso de la cuenta.
  Cuando escribas a todos o a consolas elegidas, marca *También por correo*:
  quienes eligieron los mensajes al momento reciben entonces el texto. La página
  dice antes cuántos son y cuántos días hacen falta, y *Mensajes enviados* dice
  por dónde va el envío y lo detiene.
- **Cuando algo anda mal.** Se avisa a cada administrador una vez cuando empieza
  un problema y otra cuando termina: al momento si el disco está casi lleno,
  falla un respaldo o el índice está dañado; a los diez minutos si una fuente no
  responde. Un corte breve no avisa a nadie. Para recibirlo por correo, cada
  administrador indica una dirección en *Mi cuenta › Avisos por correo y RSS* y
  escribe el código recibido: lo urgente llega entonces al momento, el resto en
  un resumen diario, y *Avisos del puente* cambia ambas cosas. Cuando lo que
  falla es el correo, se avisa a sus dispositivos.
- **Qué sale del puente.** La notificación pasa, cifrada, por el servicio de envío
  del navegador (Google, Mozilla, Apple o Microsoft): el puente debe poder
  alcanzarlo por Internet. Los dispositivos están en `push.sqlite3`, las
  elecciones en `notices.sqlite3` y la clave que sella los dispositivos en
  `seal.key`. Nada de esto está en el respaldo: tras una restauración en otra
  máquina, cada persona vuelve a activar sus notificaciones.

## 8. Cuando algo anda mal

| Lo que ves | Qué revisar primero |
|---|---|
| Las páginas no abren | `/healthz` y luego el registro del contenedor; el puerto en `ports:` y el destino del proxy |
| Los clientes no encuentran el puente | La sección anterior sobre el anuncio: primero escribe la dirección |
| Un dispositivo no puede vincularse | Su invitación venció o ya se agotó; crea una nueva con `invite` |
| Falta un título | Su fuente en *Fuentes* y luego `rehash --title <id>` |
| Una fuente está en rojo | Sección 4: la fuente en sí y luego su inicio de sesión o su montaje |
| El índice está dañado | Sección 3: conserva el archivo `.corrupt-*` y reinicia |
| Las páginas dicen «prohibido» desde fuera | `admin_lan_only`, `admin_allow` y `trusted_proxies` |
| Advertencia de poco espacio en disco | Libera el volumen de estado, o sube `low_disk_mb` solo a propósito |

Cuando reportes un problema, usa *Diagnóstico* y omite lo que no quieras
compartir. Los problemas de seguridad van por el canal privado indicado en
[SECURITY.md](../SECURITY.md), no en un issue público.
