# Operar a ponte

Esta página destina-se a quem mantém uma ponte em funcionamento: instalação
reforçada, contentor, cópias de segurança e restauros, índice, fontes que deixam
de responder, atualizações, acesso às páginas de administração e as primeiras
verificações quando algo corre mal. O README diz o que faz cada página; esta
página diz como manter a ponte a funcionar sem surpresas. As definições estão em
`config.toml`, na pasta de configuração (`/config` no contentor). Todos os
exemplos abaixo são predefinições reforçadas: só as alivie de propósito.

Ainda nenhuma versão foi publicada. A ponte corre com a imagem de
desenvolvimento, `ghcr.io/boreale-labs/lantern-bridge:dev`, que segue cada
alteração e pode falhar, ou a partir de um clone do repositório (ver o README).

*A referência é a versão inglesa, [operations.md](operations.md).*

## 1. Instalação reforçada

- **Execute-a com um utilizador sem privilégios.** A imagem corre com o uid e o
  gid `10001`. A pasta de configuração tem de permitir a escrita a esse
  utilizador, e nada mais precisa disso:
  ```sh
  mkdir -p config && sudo chown 10001:10001 config && chmod 0700 config
  ```
- **Monte as bibliotecas só de leitura.** Uma pasta que apenas é lida mantém-se
  em `:ro`; os hashes são calculados no local. Abra uma pasta a alterações
  (`writable = true`) apenas quando quiser que as páginas eliminem ou convertam
  ficheiros.
- **Restrinja o contentor.** A ponte não escreve em lado nenhum além de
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
- **Mantenha-a privada por predefinição.** Deixe `public = false` (a
  predefinição): todas as rotas da biblioteca exigem então um dispositivo
  emparelhado. Emparelhe dispositivos com
  `docker exec <container> lantern-bridge invite` e aprove-os nas páginas.
  `public = true` destina-se apenas a uma rede de confiança.
- **Coloque HTTPS à frente.** Sirva as páginas e a biblioteca através de um proxy
  inverso que termine o TLS. Depois, em `config.toml`:
  ```toml
  trusted_proxies = ["172.17.0.0/16"]   # the addresses the proxy connects from
  admin_hosts = ["bridge.example.org"]  # the name the proxy forwards
  announce_port = 443                   # the port clients use (the proxy's)
  ```
  Descubra o endereço real do proxy no registo da ponte antes de confiar nele.
  Só os endereços em `trusted_proxies` podem definir `X-Forwarded-For` ou
  `X-Forwarded-Proto`; mantenha a ponte acessível apenas através do proxy e faça
  com que este retire esses cabeçalhos dos clientes.
- **Sem certificado, apenas na sua rede.** *Definições › Acesso › Aceitar consolas
  sem HTTPS na rede local* (`plain_http = true` em `config.toml`, desativado por
  predefinição) permite que uma aplicação que o ofereça chegue ao bridge por
  `http://`, depois de avisar a pessoa. Quem estiver nessa rede pode ler o que
  passa e alterar o que uma consola transfere e instala. Um pedido vindo da
  Internet é recusado (403 `https_required`), tal como um reencaminhado por um
  proxy que `trusted_proxies` não indica: o proxy tem de lá estar e enviar
  `X-Forwarded-For` e `X-Forwarded-Proto`. A página inicial e a de Estado de saúde dizem
  que linha acrescentar quando um pedido é recusado. Um bridge sem endereço
  `https://` não se anuncia na rede.
- **Restrinja as páginas de administração.** `admin_lan_only = true` (a
  predefinição) limita-as a endereços privados. Acrescente
  `admin_allow = ["192.168.1.0/24"]` para indicar as redes que utiliza. O proxy
  em espaço de utilizador do Docker pode apresentar todos os pedidos como vindos
  do gateway, o que faz com que `admin_allow` não proteja nada; nesse caso, a
  palavra-passe é a defesa, por isso use uma forte.
- **Mantenha os segredos no ambiente.** Uma palavra-passe, um token ou um segredo
  de cliente é lido de uma variável indicada nas definições (`password_env`,
  `secret_env`), nunca escrito em `config.toml`. Passe as variáveis com
  `docker run --env-file` ou com o cofre de segredos do seu orquestrador, e
  mantenha o ficheiro fora da cópia de segurança e do Git.
- **Deixe desligado o que não usa.** As métricas (`metrics = false`), o anúncio
  (`announce`), a verificação de atualizações (`update_check`) e o Atlas
  (`atlas`) são configuráveis. O Atlas está ativo por predefinição e faz um
  `GET` diário a `raw.githubusercontent.com`; defina `atlas = false` se a ponte
  não puder contactar nada fora das suas fontes. *Definições › Jogos › Fichas dos jogos* volta a lê-lo de imediato.
  A ponte também lê uma vez por dia a lista de homebrew do Bivouac: *Desativar*
  em *Homebrew* para essa leitura.
  As capturas de ecrã e a descrição da eShop (`nlib`) estão desativadas por omissão:
  ativadas, a ponte pergunta a `api.nlib.cc` por cada jogo da Switch que nenhuma fonte
  descreve, um de cada vez.

### Anúncio atrás do Docker

A ponte anuncia-se por DNS multicast (`_lantern._tcp`) e responde a um datagrama
UDP na porta 47115. A rede bridge predefinida do Docker mantém ambos dentro do
contentor, por isso os clientes na rede local não a encontram. Há duas soluções:

1. **Escrever o endereço.** Deixe o anúncio ligado ou desligado, como preferir, e
   dê aos clientes `https://bridge.example.org`. É a opção reforçada: não é
   preciso publicar nada na rede local.
2. **Publicá-la a partir do Avahi do anfitrião.** Mantenha a ponte na rede
   predefinida e deixe o anfitrião anunciar o serviço. Crie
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
   Preencha os três valores TXT com os que a ponte anuncia (execute
   `avahi-browse -rt _lantern._tcp` noutra máquina da rede local depois de um
   primeiro arranque com `network_mode: host`, e copie-os), e depois
   `systemctl restart avahi-daemon`. O ficheiro é estático: se o uid da ponte
   mudar, atualize-o. Confirme o resultado com `avahi-browse` antes de contar com
   ele.

Não use `network_mode: host` na própria ponte só para obter o anúncio: isso
elimina o isolamento de rede em que assentam as restrições acima.

### A pasta de chegada

Opcional e desligada por predefinição. Coloque numa pasta as cópias dos seus próprios cartuchos e jogos: a ponte verifica-as, dá-lhes um nome e arruma-as numa pasta da biblioteca, e põe de lado o que não consegue arrumar. Nada é apagado nem substituído.

- Monte a pasta de chegada e a pasta da biblioteca sob **uma única** pasta principal, ambas com permissão de escrita para o utilizador da ponte (uid `10001` na imagem). Com duas montagens, cada ficheiro é copiado em vez de ter o nome mudado:

  ```yaml
  volumes:
    - ./config:/config
    - /srv/lantern:/data   # /data/arrival, /data/games
  ```
- Permita alterar ficheiros nessa fonte (*Fontes*) e ligue a pasta em *Definições › Jogos › Pasta de chegada*. *Biblioteca › Chegadas* mostra o que espera, o que foi arrumado e o que foi posto de lado.

[Tudo sobre a pasta de chegada](sources.md#the-arrival-folder) (em inglês).

## 2. Cópia de segurança e restauro

Faça cópia de segurança das definições, do índice (com os hashes já calculados) e
do histórico de atividade. Os emparelhamentos não estão na cópia, por isso os
dispositivos voltam a emparelhar depois de um restauro.
O logótipo escolhido nas páginas é copiado com as definições.

- **A partir das páginas:** *Definições › Cópia de segurança* transfere um zip
  (função de proprietário).
- **A partir da linha de comandos, com a ponte em execução.** O arquivo fica na
  pasta de configuração (`./config` no anfitrião), por isso mova-o logo para
  outro lado. Não contém nenhum segredo: as palavras-passe ficam no ambiente.
  ```sh
  docker exec bridge lantern-bridge backup -o /config/backup-$(date +%F).zip
  mv config/backup-*.zip /srv/backups/
  ```
- **Agende-a** em `config.toml`, ou em *Definições › Cópia de segurança
  agendada*. Desativada por predefinição, porque escreve no disco:
  ```toml
  [backup]
  enabled = true
  every = "daily"       # or "weekly" (Mondays)
  hour = 3              # local time of the machine, 0 to 23
  keep = 7              # archives kept, 1 to 365
  directory = "backups" # optional; relative to the settings' folder (/config in the container)
  ```
  À hora marcada, a ponte escreve `lantern-bridge-backup-YYYYMMDD-HHMMSS.zip`
  (primeiro como ficheiro oculto `.partial`) e volta a lê-lo tal como um restauro
  faria: manifesto e `schema`, definições, integridade do zip e
  `PRAGMA integrity_check` em cada base de dados. Só um arquivo em bom estado é
  mantido, e só então os mais antigos para além de `keep` são eliminados; nada
  mais na pasta é alterado. Uma ponte que estivesse desligada à hora marcada faz
  a cópia em falta quando arranca. Uma falha é repetida uma hora depois e aparece
  como uma linha `backup_failed` no diário, um aviso `backup` em `/healthz` e um
  item em *Início*. Num contentor, os arquivos ficam em `./config/backups` no
  anfitrião: copie-os para fora da máquina (por exemplo, com uma tarefa cron que
  os mova para `/srv/backups`).
- **Restaurar:** pare a ponte e restaure o arquivo para o volume de
  configuração:
  ```sh
  docker stop bridge
  docker run --rm -v ./config:/config lantern-bridge restore /config/backup-2026-12-20.zip
  docker start bridge
  ```
  O restauro recusa um arquivo com um esquema mais recente. Guarda o que
  substitui ao lado de cada ficheiro como `<name>.before-restore`: assim que a
  ponte funcionar corretamente, remova esses ficheiros de `/config`.
- **Teste um restauro** noutra pasta pelo menos uma vez por trimestre: restaure
  para uma pasta `config` vazia, arranque aí a ponte e verifique a biblioteca e
  as definições. Uma cópia de segurança que nunca restaurou é uma incógnita.

### Cópia completa, com as contas e os emparelhamentos

O zip acima não contém nem as contas nem os emparelhamentos. Uma cópia completa
contém tudo o que mais nada devolve, e tudo o que este guia diz não estar na cópia
de segurança: contas, emparelhamentos, tokens, mensagens, pedidos, jogos
guardados, telemetria e os segredos selados com a sua chave. Depois de um disco
perdido, a ponte volta noutra máquina e nenhuma consola emparelha de novo.

- **Crie a sua chave de recuperação** em *Definições › Cópia de segurança*, ou com
  `docker exec bridge lantern-bridge recovery-key`. É mostrada uma só vez e a ponte
  só guarda a sua metade pública. **Sem esta chave ninguém consegue ler as cópias,
  nem você:** ponha-a num gestor de palavras-passe ou em papel, longe da máquina.
- **A partir daí, o agendamento acima escreve cópias completas**, com o nome
  `lantern-bridge-backup-YYYYMMDD-HHMMSS.age` (formato
  [age](https://age-encryption.org/v1)). Cada uma é restaurada numa pasta
  provisória antes de ser guardada. A pasta recebe também
  `lantern-bridge-access.age`, reescrito no minuto que se segue a uma mudança de
  acesso: leve-o com as cópias.
- **Experimente com a sua chave** de vez em quando: *Experimentar um restauro com a
  minha chave* na mesma página, ou `lantern-bridge restore --check FICHEIRO`. Nada
  é mudado.
- **Noutra máquina:** pare primeiro a ponte antiga, ponha a cópia e
  `lantern-bridge-access.age` na nova pasta `config`, e depois:
  ```sh
  docker run --rm -it -v ./config:/config lantern-bridge restore /config/FICHEIRO.age
  ```
  É pedida a chave (`--key-file` lê-a de um ficheiro). O restauro recusa enquanto a
  ponte antiga ainda responder, e uma ponte que encontre mais tarde a sua gémea
  di-lo em *Início* e em `/healthz`.
- **Depois:** nada do que esperava para sair (e-mails, webhooks, mensagens
  agendadas) volta a sair. Com `lantern-bridge-access.age`, o que foi revogado
  desde a cópia continua revogado. Sem ele, a ponte não o pode saber: fecha os
  convites antigos, e *Início* pede-lhe que veja as contas, as consolas e os
  tokens.
- **Não contém:** os jogos, `prod.keys`, o certificado do seu proxy inverso, as
  variáveis de ambiente e o que a ponte volta a transferir ou a medir.

**Fora da máquina.** *Definições › Cópia de segurança › Uma cópia fora desta máquina* envia também cada cópia completa para S3, WebDAV (Nextcloud) ou SFTP, selada, e volta a lê-la. Numa máquina nova, `lantern-bridge restore --from <endereço>` vai buscá-la: ver [a documentação](administration.md#a-copy-off-this-machine) (em inglês).

## 3. Integridade do índice

O índice (`index.sqlite3`) guarda os hashes; voltar a calculá-los para uma
biblioteca grande demora horas. A ponte verifica-o no arranque e depois uma vez
por dia com o `quick_check` do SQLite e as regras que as suas linhas têm de
cumprir.

- Um **ficheiro danificado no arranque** é posto de lado como
  `index.sqlite3.corrupt-<date>` e reconstruído a partir das fontes. Nada se
  perde, mas a análise seguinte volta a calcular os hashes. Guarde o ficheiro
  `.corrupt-*` durante uns dias, caso precise dele, e depois elimine-o.
- **Danos detetados com a ponte em execução** fazem falhar a verificação de
  estado (`/healthz` e *Início* indicam-no). Pare a ponte, faça uma cópia da
  pasta de configuração e volte a arrancá-la: a verificação de arranque põe de
  lado o ficheiro danificado.
- Depois de qualquer restauro ou reconstrução, `lantern-bridge status` mostra o
  progresso do cálculo dos hashes e `lantern-bridge rehash` volta a calculá-los,
  para todos os títulos ou só para um (`rehash --title <id>`).
- **Os ficheiros lidos mais uma vez.** Com o hash de cada ficheiro novo, a ponte
  calcula também os das suas partes de 4 MiB, para que uma aplicação verifique
  uma transferência à medida que chega. Os ficheiros com um hash mais antigo são
  lidos de novo uma vez, sozinhos: devagar, ainda mais devagar durante uma
  transferência, e nunca numa loja nem numa pasta lenta. Depois de um reinício,
  continua no ficheiro seguinte. *Diagnóstico* diz quanto falta.

## 4. Fontes que deixam de responder

Uma fonte é verificada em cada análise: uma pasta tem de existir, uma loja tem de
responder com a sua listagem (lida aproximadamente de cinco em cinco minutos) e
um AeroFoil tem de aceitar o início de sessão. Uma fonte que se cale aparece em
quatro sítios, para não ter de vigiar as páginas:

- *Início* e os pontos do menu (vermelho quando há avaria, âmbar quando
  convém ver);
- a verificação de estado (`/healthz` e `lantern-bridge status`);
- as notificações, se tiver definido um endereço em *Definições* (`notify`): um
  texto curto quando uma fonte deixa de responder e outro quando volta;
- o MQTT, se configurado: o tópico `problems` conta as verificações que não estão
  bem, e `state` indica se cada fonte está ativa ou em baixo.

O que fazer: verifique primeiro a própria fonte (o disco está montado, a loja
responde a partir do anfitrião da ponte, o início de sessão no AeroFoil ainda
funciona) e depois consulte o último erro na entrada da fonte em *Fontes*. Uma
fonte que já não use pode ser removida aí.

O espaço livre no volume de estado também é verificado: o estado passa a aviso
abaixo de `low_disk_mb` (500 MiB por predefinição) e a falha abaixo de 20 MiB.
Uma pasta cheia de jogos não é uma avaria; o seu espaço é mostrado, não
avaliado.

### Uma loja com certificado autoassinado

Quando nenhuma autoridade conhecida da ponte garante o certificado de uma loja
`https://` (muitas vezes o caso de um Ownfoil em casa), a ponte não lê a loja e
não lhe envia nada, nem sequer as credenciais. *Fontes* mostra então a impressão
digital da chave da loja e três opções:

- **Confiar desta vez**: a ponte aceita esta chave até reiniciar.
- **Fixar esta chave**: a ponte aceita-a sempre (`pin_spki` na configuração).
- **Recusar**: a ponte não envia nada a esta loja e deixa de perguntar
  (`refuse_spki`). Enquanto não escolher, também nada é enviado.

Alguém entre a ponte e a loja daria exatamente o mesmo resultado: compare a
impressão digital antes de a aceitar. Na máquina da loja, este comando mostra-a:

```sh
openssl x509 -in cert.pem -noout -pubkey | openssl pkey -pubin -outform der | openssl sha256
```

Depois de aceitar uma chave, a ponte só aceita essa. Se a loja apresentar outra,
a ponte deixa de a ler e volta a perguntar-lhe; um certificado renovado com a
mesma chave continua aceite. Cada escolha pode ser alterada na mesma página. Uma
loja com um certificado reconhecido funciona como antes, sem nada para decidir.
Estas regras são próprias da ponte; a especificação Lantern não as aborda.

### Os jogos das lojas, guardados na ponte

Um jogo que uma consola tira de uma loja é lido lá uma só vez. Cada parte que
chega é verificada, guardada no disco da ponte e enviada daí a todas as consolas
que a pedem, mesmo enquanto o resto ainda está a chegar. Um jogo guardado
continua a ser servido quando a sua loja está desligada. Os ficheiros das suas
pastas nunca são copiados.

- **Espaço.** Um quinto do que está livre no disco, a não ser que indique um
  tamanho em *Definições › Jogos guardados*. Um décimo do disco fica sempre
  livre, seja qual for o tamanho indicado.
- **Quando não há mais espaço.** Saem primeiro os jogos que menos consolas
  pediram ultimamente, nunca um que esteja a ser descarregado. Um jogo menos
  pedido do que todos os guardados é transmitido sem ser guardado.
- **Sempre aqui.** Fixe um jogo na página dele na *Biblioteca*: o jogo, a sua
  atualização mais recente e os seus DLC são lidos antes que alguém os peça e
  nunca dão lugar a outros. *Biblioteca › Jogos guardados* diz o que está aqui,
  e porquê.
- **Novas atualizações.** A atualização de um jogo que três ou mais consolas têm
  é lida aqui à noite, entre a 1 e as 7, para que ninguém espere pela loja.
  Indique outras horas com `ahead_from` e `ahead_to` (a mesma duas vezes: a
  qualquer momento), ou `ahead = false`.
- **Uma pasta lenta.** Uma pasta num NAS com uma rede lenta pode ser tratada
  como uma loja: *Esta pasta é lenta* em *Fontes*, ou `slow = true` no seu
  `[[sources]]`.
- **Onde.** Em `cache/`, na pasta de estado. Se muitas consolas descarregam do
  seu servidor, indique uma pasta num disco rápido (num contentor, monte-a
  primeiro) e não uma partilha de rede.
- **Cópias de segurança.** Os jogos guardados não estão nelas: as lojas
  continuam a tê-los. Deixe `cache/` de fora se copiar a pasta de estado à mão.

```toml
[cache]
enabled = true
gib = 0                      # 0: um quinto do que está livre
ahead = true                 # as novas atualizações, antes que alguém as peça
ahead_from = 1               # entre estas horas
ahead_to = 7
directory = "/data/games"    # opcional
```

Desligar isto, ou escolher outra pasta, elimina o que estava guardado.

### Um servidor RomM

Se a ponte puder montar a biblioteca do RomM só para leitura, adicione a pasta
`roms/switch` dela: é a forma mais rápida e funciona mesmo com o RomM
desligado. Caso contrário, adicione o próprio RomM (5.3 ou posterior):

1. No RomM, crie um utilizador para a ponte, sem a função de administrador, e
   um token de API para ele com duas permissões e mais nenhuma: `roms.read` e
   `platforms.read`.
2. Coloque o token numa variável de ambiente da ponte e indique o nome dessa
   variável em *Fontes* (`token_env`). O token em si não é escrito na
   configuração nem em nenhum registo.

A primeira leitura faz passar uma vez toda a biblioteca Switch pela ponte, à
velocidade `remote_rate`, para calcular os hashes, e o RomM anota cada ficheiro
como uma transferência no seu próprio registo. Com o RomM desligado, as outras
fontes continuam como habitualmente e os jogos dele voltam a poder ser
transferidos quando regressar. Os pacotes cortados em partes, os arquivos
comprimidos e o homebrew ficam de fora: *Ficheiros ignorados* diz porquê em
cada caso. Um `.nup` é servido como a partir de uma pasta, assim que a ponte
lê o seu cabeçalho.

Um jogo sem id do título no nome é reconhecido pelo cabeçalho do seu pacote,
que a ponte lê com alguns pedidos pequenos (o RomM anota cada um como uma
transferência). Vale para qualquer loja e não precisa de nenhuma chave. Uma
cópia de cartucho (XCI) e um pacote sem ticket normalmente não dizem que jogo
são: acrescente `[id do título]` ao nome. Ou, como administrador, prima
*Escolher o jogo* em *Biblioteca › Ficheiros ignorados*: procure-o pelo nome ou
escreva o id, e indique se o ficheiro é o jogo, uma atualização ou um DLC. O
ficheiro não é alterado. A escolha vale até a remover ou até o ficheiro ser
substituído, não é usada se o ficheiro afinal indicar outro jogo, e está na
cópia de segurança.

A ponte usa também o que escolheu no RomM para cada jogo: nome, texto, géneros,
editora, data, capa, capturas e classificação etária. Estes dados vêm antes dos
do Atlas; quando várias fontes descrevem um jogo, cada campo vem da primeira que
o tem, pela ordem de *Fontes*. Um nome que o RomM apenas leu do ficheiro não é
usado, e uma classificação etária só conta se o RomM indicar o organismo que a
deu. As imagens passam pela ponte, e o token nunca chega a uma consola nem a um
telemóvel.

Se a pasta do RomM já for uma fonte, adicione também o RomM e assinale *Usar só
as fichas e as capas* (`files = false`): os ficheiros são então lidos no disco
e ao RomM só se pedem as fichas. Um botão em *Fontes* permite mudar de uma
opção para a outra mais tarde.

### Outra ponte, ou um servidor Lantern

A sua ponte pode mostrar os jogos de outra: a de um familiar, ou a sua noutro
lugar. Em *Fontes*, escolha *Outra ponte, ou um servidor Lantern*, indique o
endereço `https://` e prima *Adicionar*. A página mostra um código: quem gere o
outro servidor aprova-o em *Emparelhamentos*, para a conta que escolher. Com um
convite, cole antes a ligação dele: não há nada a aprovar.

A sua ponte tem então os direitos dessa conta e mais nenhuns: um limite de
idade, uma suspensão ou um jogo oculto lá conta também aqui, e quando o acesso
é retirado os jogos saem logo da sua biblioteca. Se o outro servidor está
apenas desligado, os jogos continuam na lista, e os que estão guardados aqui
continuam a ser enviados.

Um jogo passa por uma só ponte: os que a outra vai buscar ainda a outro
servidor ficam de fora, pelo que duas pontes podem ler-se uma à outra. Uma
ponte aberta a todos (`public`) não lê nenhuma outra. O acesso está selado em
`links.json`, ao lado das definições. A cópia completa contém-no, o zip não:
depois de restaurar um zip, ligue de novo.

Se essa ponte é de outra pessoa, diga-o ao adicioná-la: ninguém vê os jogos
dela até escolher quem. A página *Pontes ligadas* diz, para cada ponte, o que
lhe dá, o que recebe e quem o vê, e corta a ligação. [Como funcionam as pontes
ligadas](linked-bridges.md) (em inglês).

Outra ponte também pode ser o **espelho** da sua, ou a sua o da outra: guarda
cópias dos jogos que as consolas mais pedem e entrega-os ela mesma. No cartão
da fonte, *Servir os seus ficheiros como espelho*; na ponte a que pertencem os
jogos, *Fontes › Espelhos* e depois *Aceitar*. Uma máquina também pode fazer só
isso. Aceite apenas uma máquina de confiança: guarda jogos inteiros. [Como
funcionam os espelhos](mirrors.md) (em inglês).

Quando a sua ponte está em baixo, uma consola continua a levar os seus jogos
dos seus espelhos, com um **passe** recebido na última visita, válido 7 dias.
Não pode ser chamado de volta: uma consola que revoga pode continuar até ao fim
do seu, num espelho que não alcança a sua ponte. O número de dias está em
*Definições › Quando esta ponte está em baixo*. Depois de um restauro, os
passes dados antes já não valem nada. [O que as consolas ainda
encontram](mirrors.md#while-your-bridge-is-down) (em inglês).

Duas pontes também podem **substituir-se** uma à outra: cada uma deixa na outra
uma cópia selada de si própria e, no dia em que uma máquina avaria, a outra
volta a iniciar a ponte dela, com as mesmas contas e consolas. Escolha o que
deixa em *Fontes › Reserva*, e peça que o aceitem lá. Ninguém assume sozinho: é
precisa a sua chave de recuperação (secção 2). [Como funciona a
reserva](standby.md) (em inglês).

### Homebrew do Bivouac e de outras fontes

*Homebrew* lê uma vez por dia o
[Bivouac](https://boreale-labs.github.io/Bivouac/), uma lista pública de
homebrew. Nada dela chega às consolas antes de o escolher: *Escolher homebrew*
mostra cada um com os riscos conhecidos primeiro, o nível, do que precisa e o
que usar em vez dele quando o autor parou. O que pode danificar uma consola ou
abri-la a outros só é proposto depois de assinalar que leu porquê.

A ponte obtém cada ficheiro uma só vez junto do autor, verifica o tamanho e o
SHA-256, guarda-o e serve-o a todas as consolas a partir do seu próprio disco.
Um ficheiro que não é o descrito não é servido. Se mais tarde for conhecido um
risco grave, o homebrew é retirado das consolas e *Início* di-lo: a decisão é
sua.

*O que propõe por si só* pode propor tudo a partir de um nível; os que têm um
risco conhecido ficam de fora, salvo indicação em contrário. *Desativar* para a
leitura e mantém as suas escolhas.

*Adicionar uma fonte* aceita o endereço de qualquer outra fonte no mesmo
formato aberto. A página mostra primeiro o nome e o anfitrião: só quem a
publica responde por ela. Um endereço da sua própria rede é recusado, salvo se
disser que é seu. Algum homebrew instala-se à mão, porque os seus ficheiros vão
para onde um servidor não pode escrever: a página di-lo. As suas escolhas estão
em `homebrew-choices.json`, que as duas cópias de segurança contêm.

## 5. Atualizações

Ainda nenhuma versão foi publicada, por isso uma atualização é uma imagem de
desenvolvimento mais recente:

1. Faça uma cópia de segurança (secção 2).
2. Transfira-a: `docker compose pull`.
3. Reinicie: `docker compose up -d`.

`dev` avança com cada alteração. Para escolher quando atualizar, ou para voltar
atrás se uma imagem falhar, indique a imagem de um commit,
`ghcr.io/boreale-labs/lantern-bridge:sha-<commit>` (os sete primeiros
caracteres); é guardada durante 30 dias. A partir de um clone, execute antes
`git pull && git submodule update --init --recursive` e reinicie.

As definições guardadas nas páginas aplicam-se sem reiniciar. Só o endereço e a
porta em que o servidor escuta (`--host`, `--port`) o exigem. Antes de uma
atualização, mantenha uma cópia de segurança que possa restaurar: um restauro
recusa um arquivo com um esquema mais recente, por isso regressar a uma versão
anterior implica restaurar um arquivo feito pela versão mais antiga.

A ponte consulta o GitHub uma vez por dia à procura de uma versão mais recente e
indica-o em *Início* (`update_check = false` desativa isto). Não transfere
nada.

### Enquanto trabalha no servidor

Para trocar um disco ou mover os jogos, coloque a ponte em manutenção em vez de a
parar. As consolas são avisadas, mantêm a sua biblioteca, deixam as transferências
em espera e continuam sozinhas depois, algumas de cada vez.

Comece-a, preveja-a ou termine-a na página *Estado e registos › Manutenção*:
quanto tempo dura, algumas palavras para os jogadores e quantas consolas estão a
transferir. Enquanto dura, cada página di-lo no topo. O comando faz o mesmo:

```sh
docker exec bridge lantern-bridge maintenance on --for 2h --text "De volta às 23h"
docker exec bridge lantern-bridge maintenance on --at 21:00 --until 23:00
docker exec bridge lantern-bridge maintenance status
docker exec bridge lantern-bridge maintenance off
```

- O que estava a ser transferido continua durante 15 minutos (`--grace`) e depois
  espera.
- A manutenção termina sozinha na hora que indicar, exceto com `--stay`. Sem fim,
  termina ao fim de 24 horas. Um reinício não altera nada.
- As páginas, `/healthz` e a API continuam abertas, e uma consola cuja conta tenha o
  direito `admin` continua a ler a biblioteca.
- Uma fonte que não responda entretanto não cria nenhum incidente nem envia alertas
  antes do fim. Um disco cheio ou com falhas continua a ser assinalado de imediato.
- Quem o escolheu em *As minhas notificações* é avisado um dia antes (`--warn 1h`,
  `--warn never`), de novo se o horário mudar, e no fim se a sua consola teve de
  esperar.
- Deixe a ponte a funcionar se puder: uma consola que não encontra nada não pode
  saber porquê.

## 6. Acesso às páginas de administração

O primeiro arranque escreve no registo um **código de configuração** de
utilização única (procure `setup code`). Introduza-o com o nome e uma
palavra-passe forte para o proprietário. `/admin/start` guia uma ponte vazia pela
primeira fonte, pela primeira leitura e pelo primeiro emparelhamento. Primeiro pergunta para que serve a ponte, e a uma ponte sem jogos não é pedida nenhuma fonte. Depois:

- **Funções.** Só de leitura vê *Início*, a biblioteca e a atividade; gestor
  acrescenta o diário, os dispositivos e as contas; administrador acrescenta as
  fontes, as definições, os registos e a página de programador; proprietário
  acrescenta a criação e atribuição de funções, a cópia de segurança e a
  exportação e importação das definições. Dê a cada conta a função mais baixa de
  que precisa e retire a função a quem já não precisa dela. O proprietário
  também pode criar outras funções com as permissões escolhidas (*Definições ›
  Funções*) e atribuí-las a contas ou aos grupos de um início de sessão único;
  ninguém dá um direito que não tem.
- **Sessões.** *Definições › Sessões* lista quem tem sessão iniciada e a partir de
  onde. Termine uma sessão que não reconheça; uma sessão termina por si ao fim de
  30 minutos de inatividade (8 horas no máximo).
- **Limites de início de sessão.** Cinco palavras-passe erradas em cinco minutos
  a partir de um endereço, ou trinta em quinze minutos para um nome, bloqueiam
  novas tentativas durante algum tempo; o diário regista o bloqueio sem o
  endereço.
- **Autenticação de dois fatores.** Cada pessoa pode ativá-la para si, em *A
  minha conta* ou *Segurança*: depois da palavra-passe, as páginas pedem um
  código de seis dígitos de uma aplicação de autenticação ou de um gestor de
  palavras-passe como o 1Password. Dez códigos de recuperação, mostrados uma só
  vez, substituem um telemóvel perdido. *Definições › Autenticação de dois
  fatores* torna-a obrigatória para as contas com uma função, ou para todos,
  passados os dias indicados (`[two_factor]`). As consolas e os tokens da API
  não são afetados. Uma alteração importante (funções, acesso, tokens, cópia de
  segurança) volta a pedir a palavra-passe ou o código dez minutos depois do
  início de sessão. Para quem perdeu tudo, um administrador repõe a conta no
  separador *Acesso* (alguém que não tenha menos direitos do que ela, quando tem
  uma função); a partir da máquina, `lantern-bridge account reset-two-factor
  <nome>`. O relógio da máquina tem de estar certo. Os segredos são selados com
  `seal.key`, ao lado das definições e em nenhuma cópia de segurança;
  `LANTERN_BRIDGE_SEAL_KEY` indica outro ficheiro (32 bytes aleatórios em
  base64) para guardar a chave noutro local. Sem ela os códigos deixam de
  funcionar, e os de recuperação continuam a servir.
- **Chaves de acesso (passkeys).** Nas mesmas páginas, cada pessoa pode
  adicionar chaves de acesso: iniciam sessão com a impressão digital, o rosto
  ou um PIN, sem palavra-passe nem código, e um gestor de palavras-passe como
  o 1Password guarda-as em todos os dispositivos. As páginas precisam de um
  endereço https com um nome e de um certificado que o navegador aceite sem
  avisos: um endereço IP ou http simples não serve. Uma chave de acesso
  pertence a esse nome: se o servidor mudar de nome, inicie sessão com a
  palavra-passe e adicione uma nova. Atrás de um proxy, defina
  `trusted_proxies`, para que o servidor conheça o nome aberto. Os comandos
  acima e a reposição nas páginas também removem as chaves de acesso.
- **Início de sessão através de um fornecedor.** Com um proxy de autenticação,
  defina `[sign_in.proxy]` e `trusted_proxies` (sem isso, o modo recusa-se a
  arrancar). Com OpenID Connect, defina `[sign_in.oidc]` com `issuer`,
  `client_id`, `secret_env` e `public_url`; o endereço de redirecionamento no
  fornecedor é `<public_url>/admin/login/oidc/callback`. Associe os grupos do
  fornecedor a funções em `[sign_in.roles]` e defina `local = false` quando
  todas as pessoas iniciarem sessão do exterior, para que não seja apresentado
  nenhum formulário de palavra-passe. Quem vem de fora entra com a função dos
  seus grupos; *A minha conta* permite-lhe criar a sua conta, ligada ao que o
  fornecedor ou o proxy diz sobre essa pessoa e nunca a um nome, e uma conta que
  já existe liga-se a partir da sua página *Segurança*.
- **O diário** regista as alterações (quem, o quê, quando) sem caminhos nem
  segredos. Exporte-o a partir das páginas (`/admin/activity/export`) quando
  precisar de o guardar. Está na página *Atividade*, por baixo do que está em
  curso, e seis filtros organizam-no: ficheiros, consolas, contas, mensagens,
  inícios de sessão e ponte. O separador *Tráfego* mostra as velocidades, as
  máquinas e os últimos dias.

### Convidar alguém

- **Um só formulário.** *Contas › Convidar alguém* pede um nome e o que a
  pessoa pode fazer, e cria a conta e o convite em conjunto. Para quem já tem
  conta, use *Adicionar uma consola* na página dela: a consola recebe as
  permissões dessa conta.
- **O que dar.** A página mostra depois o endereço do servidor, um código e um
  código QR que abre ambos num telemóvel. Um convite vale para uma consola e
  sete dias, salvo se o alterar em *Opções*. Quem tiver o código pode usá-lo:
  dê-o só a essa pessoa; *Revogar este convite* termina-o de imediato.
- **O endereço é aquele em que abriu as páginas.** Abra-as no endereço que as
  consolas usam, não em `localhost`: a página avisa quando não tem um endereço
  para dar.
- **Acompanha a consola.** Deixe a página aberta: ela diz quando a consola
  emparelhou.

### As páginas das contas

- **Abrir uma conta à sua pessoa.** No separador *Acesso* da página da conta,
  *Criar uma ligação* dá uma ligação que funciona uma só vez, no prazo de sete
  dias. A pessoa escolhe aí uma palavra-passe, ou inicia sessão através do seu
  fornecedor OpenID Connect. Em `/account` vê os seus dispositivos e a sua
  atividade, e aprova ela própria um dispositivo novo, dentro dos direitos da
  conta. Nunca chega a `/admin/`.
- **Usar um certificado que os navegadores aceitem.** Estas páginas respondem
  onde quer que a biblioteca responda, com ou sem `admin_lan_only`, e recusam
  `http://` a partir de outra máquina. Dê ao proxy um certificado de uma
  autoridade pública; para um servidor acessível apenas na sua rede, o desafio
  DNS da autoridade dá um sem abrir nenhuma porta. Ninguém deve escrever uma
  palavra-passe depois de um aviso do navegador: aprove o dispositivo, ou dê um
  código de convite.
- **Fornecedor.** Com OpenID Connect, registe também
  `<public_url>/account/login/oidc/callback` como endereço de redirecionamento.
- **Página de estado.** `/status` diz às pessoas se a ponte funciona: cada
  serviço, desde quando, e os incidentes recentes, sem endereço, ficheiro,
  versão nem nome. Vê-a quem iniciou sessão numa conta; *Definições › Acesso*
  (`status_page`: `accounts`, `everyone` ou `admins`) abre-a a toda a gente ou
  reserva-a aos administradores, que a têm com os detalhes em *Estado e
  registos*.
- **Atividade.** `[account_pages]` contém `activity_days` (30 por predefinição,
  de 0 a 90; 0 não guarda nada) e `enabled` (`false` fecha as páginas). De cada
  transferência, a lista contém também as versões e quando cada uma foi
  transferida pela última vez; a página di-lo. As páginas de administração não
  mostram esta lista, mas ela está em `diary.sqlite3`, que pode abrir: diga-o a
  quem usa o servidor. Com o seu acordo, *Estatísticas* lê as transferências
  que ela contém (ver *Telemetria*). A mesma página mostra a cada pessoa quanto
  as suas consolas receberam, a que velocidade e o que as travou do lado do
  servidor, em 24 horas, 7 dias ou todo o tempo guardado; apagar a atividade
  apaga também isto.
- **Uma cópia dos seus dados.** *Transferir uma cópia*, na página da pessoa, dá
  tudo o que a ponte guarda sobre a conta num ficheiro ZIP: dispositivos,
  atividade, mensagens, pedidos, cópias de jogos guardados, cópias de apps e
  telemetria. Não contém palavras-passe nem códigos, nem nomeia nenhum
  administrador. Contém o último endereço de rede de cada dispositivo, e todas
  as pessoas que partilham a conta podem transferi-lo.
- **Na consola.** Uma aplicação Lantern que pede a permissão `account` mostra a
  mesma conta, os mesmos dispositivos e a mesma atividade, e pode apagar a
  atividade. *Completo* e *Criança* têm esta permissão; *Convidado* não. Um
  dispositivo emparelhado antes de a aplicação a pedir tem de ser emparelhado de
  novo. Qualquer dispositivo pode terminar a própria sessão: o acesso acaba
  também no servidor.
- **Cópia de segurança.** A cópia não contém nem as palavras-passe
  (`people.json`) nem a atividade. Depois de um restauro, dê novas ligações.

### Mensagens

- **O que são.** Uma pessoa escreve-lhe a partir da sua aplicação Lantern ou de
  `/account`, e responde em *Mensagens*. Também pode anunciar algo a todas as
  contas. Os administradores e o proprietário leem estas conversas; os gestores
  e as contas só de leitura, não. Cada conta só vê a sua.
- **Mais do que texto.** Uma mensagem pode ter um título, palavras a negrito,
  listas, uma imagem e uma prioridade, e aparecer na lista, como notificação,
  como faixa ou em ecrã inteiro. Até três botões abrem um jogo, uma atualização,
  um homebrew, um ecrã da aplicação ou uma ligação, ou fazem uma pergunta:
  *Mensagens* conta então as respostas e diz quem as deu. Uma pré-visualização
  mostra o resultado antes do envio. Uma aplicação que não sabe mostrar tudo
  isto mostra o texto. `rich = false` em `[messages]` desativa-o.
- **O editor.** *Nova mensagem* mostra o texto tal como ficará (pode ser colado
  de outro lado, e anulado), com o ecrã da consola ao lado, escuro ou claro, e o
  que falta antes do envio. O que escreve fica guardado na ponte à medida que
  digita, só para si: os seus rascunhos esperam em *Por enviar* e são apagados
  quando ninguém lhes mexe durante `days` dias.
- **Experimentar primeiro.** *Enviar-me primeiro* entrega a mensagem à conta que
  escolher, e a mais ninguém. Quando alguém responde a uma pergunta, as
  notificações e os alertas do dispositivo dizem-no, nunca o que foi respondido.
- **Mais tarde.** *Quando sai* aceita um dia e uma hora, no seu fuso horário.
  Quem recebe a mensagem é decidido quando ela sai. Se a ponte estiver desligada
  nesse momento, envia-a quando voltar, com uma hora de atraso no máximo; depois
  disso, a mensagem espera a sua decisão em *Por enviar*. Um reinício nunca a
  envia duas vezes.
- **Dez segundos para cancelar.** O que envia a partir do editor sai dez
  segundos depois: *Cancelar o envio* torna-o de novo um rascunho. Os outros
  administradores veem em *Por enviar* o que espera, e podem pará-lo.
- **Modelos.** *Guardar como modelo* guarda o texto, os botões e a forma de
  mostrar, para começar outra mensagem. A ponte traz quatro. Os modelos estão na
  cópia de segurança; os rascunhos e o que espera, não.
- **Vista ou não.** *Mensagens enviadas* mostra, para cada anúncio, quem o viu e
  quem respondeu, e *Estatísticas* faz o resumo. Só quem aceita diz o que viu,
  na sua aplicação ou com *Dizer que mensagens vi* na sua página: a conta e o
  minuto, mais nada. Os outros ficam como «desconhecido», nunca como «não
  visto». *Parar e apagar* apaga o que foi dito. `views = false`, ou desativar
  as mensagens, apaga todas as visualizações e todos os acordos.
- **Lembrar.** Por baixo de uma mensagem em *Mensagens enviadas*, há botões
  para escrever a quem não a viu, a quem não respondeu ou a quem deu uma
  resposta: abrem *Escrever às consolas que escolher* com esse filtro, e a
  mensagem fica por escrever. Nada é enviado sozinho. Um lembrete só chega às
  pessoas que também aceitaram ser escolhidas para mensagens, na telemetria da
  sua consola; o botão diz quantas são. «Não vista» só se diz de quem partilha
  o que viu. Se juntar outro filtro, as consolas que não podem ser nomeadas
  deixam de ser consideradas: as duas coisas juntas diriam quem são.
- **Quem pode escrever.** Uma conta nova com o perfil *Completo* ou *Criança*.
  Uma conta anterior às mensagens não tem esta permissão até a assinalar em
  *Mensagens*, e os seus dispositivos têm depois de ser emparelhados de novo:
  um dispositivo emparelhado nunca ganha uma permissão sozinho. Um convite
  anterior conserva as permissões que tinha.
- **Avisos.** O diário, as notificações e o MQTT dizem quem escreveu e a
  partir de que dispositivo, nunca o texto.
- **Limites.** `[messages]` contém `enabled` (`false` desativa-as), `days` (90
  por predefinição, de 1 a 365: depois a mensagem é apagada), `kept` (500 por
  conversa), `per_minute` (10) e `per_day` (100) para o que uma conta pode
  escrever.
- **Apagar e cópia de segurança.** Eliminar uma conta apaga as suas mensagens. A
  cópia de segurança não contém nenhuma (`messages.sqlite3`,
  `messages-handled.json`, `sendings.sqlite3`, `outbox.sqlite3`): depois de um
  restauro numa máquina nova, as conversas perdem-se.

### Pedidos de jogos

- **Quem pede o quê.** Uma app Lantern pode pedir um jogo que a biblioteca não
  tem. *Pedidos de jogos*, no menu, tem uma linha por jogo, com quem o pediu e
  quando; *Início* mostra os últimos. A página de uma conta tem os seus
  próprios pedidos, e a pessoa vê-os em `/account`, onde pode retirar um.
- **Responder.** *Recusar* deixa espaço para uma palavra de explicação,
  *Escrever* abre uma mensagem e *Marcar como adicionado* serve para um jogo
  que a ponte não vê. Cada resposta vai para todos os que pediram, ou para uma
  só pessoa a partir da página da sua conta, e é definitiva. Um pedido fecha-se
  sozinho quando o jogo chega à biblioteca.
- **Quem pode pedir.** Uma conta com o direito de pedir jogos: as predefinições
  *Completo* e *Criança* têm-no, *Convidado* não.
- **Pedir a um amigo.** *Pedir a um amigo* passa um pedido à ponte de outra
  pessoa, um de cada vez: ela lê o nome do jogo e o da sua ponte, nunca quem o
  pediu. Uma ponte ligada que lhe pede um jogo tem a sua própria linha. [Como
  funciona](linked-bridges.md#ask-a-friend-for-a-game) (em inglês).
- **Desativar.** `enabled = false` em `[requests]`, ou *Definições › Pedidos de
  jogos*: já ninguém pode pedir e as páginas desaparecem. O que foi pedido fica
  guardado até voltar a ativar.
- **Apagar e cópia de segurança.** A ponte guarda quem pediu que jogo, quando,
  e a resposta, em `requests.sqlite3`. Eliminar uma conta apaga os seus
  pedidos. A cópia de segurança não contém nenhum.

### Desejos, e jogos escolhidos num site

- **Os desejos.** Cada pessoa tem uma lista de jogos que quer ter em mente,
  *Os meus desejos* em `/account`. Uma consola que sincroniza os desejos com
  este servidor mostra a mesma lista. Na administração não a vê.
- **Quando sai um jogo desejado.** *Os meus desejos* mostra o dia de saída de cada jogo, ou o mês, trimestre ou ano anunciado, com uma ligação à sua página na eShop. Quem escolheu *Saiu um jogo desejado* em *As minhas notificações* é avisado uma vez, no dia da eShop da sua língua (Europa, América ou Japão), senão no primeiro conhecido: na página, nos seus dispositivos, por e-mail ou no resumo. O primeiro desejo liga-o, na página e nos dispositivos. Só se anuncia um dia certo, uma data que muda não é repetida, e um jogo que já tinha saído quando foi desejado nunca é anunciado. Um e-mail nomeia o jogo, por isso o serviço que o transporta lê esse nome; uma notificação num dispositivo não nomeia nada. As datas são as do Atlas (`platforms/switch/dates.json`), lidas uma vez por dia e comparadas na ponte: nada de um desejo sai dela. Com `atlas = false`, nada disto aparece.
- **A domótica.** Quando um dos seus [webhooks](webhooks.md) recebe *Jogo desejado lançado*, ou a API está ligada, *As minhas notificações* propõe a cada pessoa avisá-la também. Está desligado até que a caixa seja marcada, e o evento indica então a conta e o jogo.
- **Jogos a chegar.** *Em breve*, ao lado dos desejos, lista mês a mês os jogos anunciados pelo Atlas, depois os que só têm trimestre ou ano, com a capa, a página na eShop e um botão para os juntar aos desejos.
- **Seguir um jogo ou uma série.** *O que sigo*, em `/account`, avisa uma
  pessoa das atualizações e dos DLC de um jogo, ou dos novos jogos de uma
  série; um jogo dos seus desejos avisa quando chega. Cada um escolhe onde em
  *As minhas notificações*. Muitos ficheiros que chegam juntos são uma só
  mensagem, e um jogo acima do limite de idade mais rigoroso, da conta ou das
  suas consolas, nunca é anunciado.
- **Para si.** A página inicial de `/account` sugere jogos deste servidor
  parecidos com os que a pessoa joga, transferiu aqui ou segue, com o motivo.
  O cálculo é o das apps na consola: semelhança (Atlas), série, estúdio, géneros, fama e notas. O que joga e tem vem da telemetria que as
  consolas dela partilham, nunca de uma app aceite só para as classificações,
  e deixa de ser usado se desligar a telemetria. Só essa pessoa vê a lista. Um
  jogo que o limite de idade esconde nunca é proposto nem nomeado. Pode pôr um
  jogo de lado ou ocultar a secção.
- **A página de um jogo.** Em `/account`, diz primeiro qual das suas consolas
  tem o jogo, em que versão, e o que falta instalar; depois, o espaço que ocupa
  e quanto tempo uma consola esperaria. Só conhece as consolas cuja app Lantern
  lho diz. A sua, na biblioteca, diz quantas consolas têm o jogo e quantas o
  descarregaram em 30 dias, nunca quais nem de quem, e leva à página dele no
  Atlas.
  Uma consola com um sistema mais antigo do que aquilo que iria buscar, o
  jogo ou a atualização, é assinalada aí e junto ao botão de envio, com as
  duas versões; a sua diz quantas são. É preciso um pacote que indique ou
  implique um sistema e uma consola que partilhe o seu.
  A página do jogo liga então, no Bivouac, ao Goldleaf (remover uma
  atualização instalada) e ao Sphaira (opções que baixam a exigência).
- **Enviar um jogo para uma consola.** Na página de um jogo que tem, *Enviar
  para uma consola* deixa escolher uma das próprias consolas, ou todas. A
  consola vem buscar o jogo da próxima vez que a sua aplicação Lantern estiver
  aberta, e pergunta antes de o transferir, a não ser que o dono tenha
  escolhido outra coisa lá. *Os meus envios* diz o que espera, o que está
  instalado e o que foi recusado ou falhou, e permite cancelar. A aplicação da
  consola tem de o saber fazer; uma consola emparelhada antes tem de ser
  emparelhada de novo. Um jogo espera 30 dias no máximo e nunca passa um
  limite de idade. *Definições › Enviar jogos para as suas consolas* desativa
  tudo. Os envios estão em `pickups.sqlite3` e só dizem respeito a quem os
  fez: não os vê. Eliminar uma conta apaga os dela, e a cópia de segurança não
  contém nenhum.
- **Vir de um site.** Um site que mostra jogos pode apontar para um deles no
  seu servidor, em
  `/.well-known/lantern-title?platform=switch&title_id=0100ABCD00010000`. A
  pessoa inicia sessão e encontra o jogo: se o servidor o tem, um botão para
  lho pedir e outro para o adicionar aos seus desejos. Abrir a ligação não
  muda nada, e o site não fica a saber de nada. Um jogo acima do limite de
  idade de uma conta aparece como um jogo que não tem.
- **Enviar a sua lista a um site.** Um site como o
  [Atlas](https://atlas.boreale.dev) pode dizer que jogos já estão no seu
  servidor, depois de a pessoa lhe enviar a sua lista: parte do site, inicia
  sessão e carrega num botão que indica o site. Este recebe os números dos
  jogos que ela vê, mais nada, e guarda-os no navegador dela. *Definições ›
  Sites*, ou `[sites]` com `enabled` e `origins`, diz que sites podem pedi-la.
  Está desativado até o ativar, exceto se a sua biblioteca estiver aberta a
  todos.
- **Guardar a própria lista para um site.** Quem marca jogos num site destes
  (jogados, que tem, desejados) pode fazer com que a sua conta aqui guarde
  essa lista, para a encontrar nos seus outros dispositivos. Parte do site,
  inicia sessão e carrega num botão que o indica; o site junta então a lista
  desse dispositivo com a guardada aqui. O site recebe essa lista e mais nada,
  e não lê nada por si: a pessoa carrega no botão de cada vez. Vê o que é
  guardado, e apaga-o, em *A minha conta*. A mesma definição diz que sites
  podem pedi-lo. As listas estão em `site-lists.sqlite3` e só dizem respeito a
  quem as fez: as páginas não lhas mostram. Eliminar uma conta apaga as suas,
  e só a cópia completa as contém.
- **Desativar.** A ligação só responde enquanto as páginas próprias das contas
  estiverem ativadas.
- **Apagar e cópia de segurança.** Os desejos, e o que cada consola diz ter
  instalado, estão em `sync.sqlite3`. Eliminar uma conta apaga os seus. A
  cópia de segurança não contém nenhum.

### Serviços

*Definições › Serviços* mostra tudo o que o bridge faz: um cartão por serviço com as suas partes. Os pedidos de jogos, os jogos enviados a uma consola, os jogos guardados em cache, as mensagens, os feeds RSS, a telemetria, o histórico, as classificações e as métricas ligam-se e desligam-se ali; as cópias de apps e os jogos guardados definem-se como *Desativado*, *Facultativo* (predefinição), *Proposto* ou *Exigido*; o resto diz se está ativo e leva à sua própria página. O que está desativado sai dos menus. O que as pessoas guardaram fica e continua a poder ser recuperado e apagado. Uma consola que pede um serviço exigido e cujo utilizador o recusa não emparelha; as já emparelhadas nunca são bloqueadas, e a uma aplicação demasiado antiga para o pedir é dito que se atualize. *Jogos* também tem interruptor: desativado, o bridge não tem biblioteca. Nenhuma fonte é lida, as consolas não recebem nenhum jogo (homebrew, cópias e o resto continuam), e os pedidos, os envios, os desejos, as batotas, as chegadas, as bridges ligadas e os espelhos param com ele. Os seus ficheiros de jogos não são tocados e tudo volta com o interruptor. Com *Jogos* e *Homebrew* desativados, *Transferências* também é desativado, e a página diz quantos jogos guardados isso elimina.

### Cópias de apps

- **O que são.** Uma aplicação da consola (um homebrew que fala Lantern) pode
  guardar aqui uma cópia dos seus próprios dados: as suas definições e o que
  registou. Primeiro cifra-a na consola, com uma chave que a ponte nunca tem.
  *Cópias de apps* mostra-lhe quem guarda quantas, o tamanho e a data da
  última, nunca o conteúdo. Cada pessoa vê e apaga as suas em
  `/account/app-backups`.
- **Quem pode.** Uma conta nova com o perfil *Completo* ou *Criança*. Uma
  conta anterior não tem esta permissão até a assinalar em *Cópias de apps*, e
  os seus dispositivos têm depois de ser emparelhados de novo. Na consola, a
  pessoa ainda tem de ativar a cópia na aplicação. Depois da atualização que
  as traz, *Início* di-lo até carregar em *Percebi*.
- **Limites.** `[app_backups]` contém `size_mib` (8, a maior cópia), `kept`
  (10 por aplicação e por consola: a mais antiga sai), `device_mib` (128 para
  uma consola), `account_mib` (256) e `account_kept` (200) para uma conta.
  Acima disso, uma cópia nova é recusada até se apagar alguma coisa.
- **Desativar.** Com `enabled = false`, não é aceite nenhuma cópia nova. Os
  proprietários ainda podem recuperar e apagar as que existem; quando não
  resta nenhuma, as aplicações deixam de ver a função.
- **Apagar e cópia de segurança.** Eliminar uma conta apaga as suas cópias de
  apps. Também pode apagá-las todas na página da conta: a conta e os seus
  dispositivos ficam. O que uma conta desaparecida deixa (depois de um
  restauro, por exemplo) continua listado em *Cópias de apps*, onde o apaga.
  Estão na pasta `app-backups`, ao lado dos outros ficheiros da ponte, e a
  cópia de segurança da ponte não as contém: copie essa pasta, com a ponte
  parada, se as quiser depois de um restauro numa máquina nova. Ninguém pode
  ajudar quem perdeu a chave: só a aplicação a tem.

### Telemetria

- **O que é.** Uma consola pode falar-lhe de si mesma: o seu sistema, os jogos
  e o homebrew instalados, e o tempo de jogo por semana. Uma aplicação que
  fala Lantern pergunta primeiro à pessoa, na consola, parte por parte, e não
  envia nada antes do seu acordo. Está ligada por predefinição.
- **Quem a vê.** Os administradores e os gestores, em *Consolas* e na página do
  dispositivo, com o nome da conta e o do dispositivo. Cada pessoa vê em
  `/account/telemetry` o que as suas consolas enviaram, e para-o aí: uma
  parte, uma aplicação ou tudo. O que é parado é apagado aqui de imediato.
- **O que pede.** *Definições › O que este servidor pede* indica, para cada
  coisa que uma consola pode partilhar, se é *Facultativo* (a aplicação
  pergunta e a linha começa em Não), *Proposto* (a linha começa em Sim e a
  pessoa ainda pode dizer que não) ou *Exigido* (uma consola cujo utilizador
  recuse não emparelha, e uma que o deixe de fazer mais tarde fica retida até
  o utilizador voltar a aceitar). No início, tudo é facultativo. Exigir só
  vale em conjunto com *Ver cada consola*, *Estatísticas*, *Escrever a
  consolas escolhidas* ou *Classificações*. Pode indicar um dia até ao qual as
  consolas já emparelhadas mantêm o acesso; *Consolas* assinala as retidas, e
  reter não apaga nada. Uma aplicação anterior a esta escolha já não pode
  emparelhar com um servidor que exija alguma coisa. No direito europeu, uma
  caixa assinalada de antemão não é consentimento, nem o é um consentimento do
  qual dependa o acesso: o que propõe ou exige é responsabilidade sua.
  Enquanto um dispositivo emparelha, a página onde o aprova mostra o que o
  utilizador aceitou, em que ponto está o emparelhamento e o tempo que resta
  ao código.
  Cada coisa pode também ficar *Recusada*: a aplicação não a pede, e o bridge
  não guarda nada dela, mesmo que uma aplicação a envie. Recusar apaga o que
  já foi recebido, por isso a página pede confirmação.
- **Quem transfere o quê.** *Estatísticas* abre em *Transferências*: quanto
  saiu deste servidor, dia a dia; que consolas transferiram mais; a que horas
  e em que dias; para que redes e de que fontes; e o que falta: os jogos
  pedidos, os que têm uma versão mais recente e os que as consolas têm e este
  servidor não. O servidor sabe por si quanto cada consola transferiu. Que
  jogos foram transferidos só é contado nas consolas cuja pessoa aceitou
  partilhá-lo, e a página nunca diz que consola transferiu que jogo. O que
  cada consola transferiu e as horas ficam guardados 90 dias; o resto, 400.
- **Estatísticas.** *Estatísticas* conta as consolas cuja pessoa também
  aceitou isso: que sistemas, modelos e aplicações têm, hoje e ao longo de um
  período (7, 30, 90 ou 365 dias, ou duas datas), comparado com o período anterior
  se o pedir. *Consolas* mostra-as uma a uma, ordenadas pela coluna que
  escolher, se a pessoa também aceitou que fossem vistas; das outras, a página
  só diz quantas são. *Jogos e homebrew* diz quantas consolas têm cada jogo e
  cada homebrew, e quantas têm uma versão mais antiga do que a mais recente: a
  deste servidor ou, para um jogo que ele não tem, a que o Atlas conhece.
  Mostra também, dia a dia, quantas consolas tinham algo desatualizado. Um
  homebrew só é comparado se este servidor o oferecer com o mesmo
  identificador. Os filtros restringem estas páginas: um modelo, uma versão do
  sistema ou de uma aplicação, um jogo instalado ou não, há quanto tempo uma
  consola deu notícias. Cada número de hoje abre as consolas que estão por
  trás. Um filtro avalia o que cada consola disse por último, e uma consola
  que não o disse nunca é escolhida; a página diz quantas são. As contagens
  dos dias passados não nomeiam ninguém, por isso não se podem filtrar: com um
  filtro, os números são os de hoje, e o gráfico dos sistemas no período é
  desenhado a partir das consolas que têm um histórico (mais abaixo), cada uma
  desde o dia em que ele começa; a página diz quantas das escolhidas são. Se
  não houver nenhuma, uma frase ocupa o lugar do gráfico. *Jogos e homebrew*
  mostra apenas o dia de hoje com um filtro. O endereço de uma página contém o
  período, os filtros e a ordem, por isso pode guardá-lo. Uma vez por dia, a
  ponte anota quantas consolas tinham o quê, por dia UTC e sem nenhum nome.
  Estas contagens ficam 400 dias, mesmo quando uma pessoa para ou apaga a sua
  telemetria, e a página dela di-lo. Num grupo pequeno, ainda se pode
  adivinhar de quem é uma consola. Um dia que a ponte não contou aparece como
  uma falha, nunca como zero. Estão em `statistics.sqlite3`, que a cópia de
  segurança da ponte contém.
- **Tempo de jogo.** *Estatísticas › Tempo de jogo* soma o tempo jogado por
  semana, por jogo e por consola, nas consolas cuja pessoa aceitou partilhá-lo
  e que fosse contado. Uma consola não diz quem jogou, nem o dia nem a hora,
  por isso um período é feito de semanas inteiras, de segunda-feira a domingo:
  a última ou as 4 últimas terminadas, as 12 que uma consola envia (com a que
  está em curso) ou as semanas entre duas que escolher. As consolas que têm um
  histórico são conhecidas desde mais longe: a página oferece então também as
  últimas 26 e 52 semanas, e as 12 últimas terminadas podem comparar-se com as
  12 anteriores. Uma semana que uma consola não cobre não é conhecida: fica de
  fora e aparece como uma falha se nenhuma consola a cobrir, nunca como zero.
  A página diz quantas consolas ficam de fora e porquê. A comparação com o
  período anterior faz-se entre as mesmas consolas, as que cobrem os dois por
  inteiro. Os filtros são os das outras páginas, e só são nomeadas as consolas
  cuja pessoa aceitou que fossem vistas. *Consolas* tem uma coluna com o tempo
  jogado nessas mesmas semanas. Nada mais é guardado: quando uma pessoa deixa
  de o partilhar, desaparece daqui de imediato.
- **Desde uma versão.** Em cada página de *Estatísticas*, um período também pode
  começar quando uma versão chegou a este servidor: escolha entre os últimos 50
  jogos, atualizações ou homebrew. A data é o momento em que a ponte a viu
  chegar. Para o que já cá estava, é a data do ficheiro; para um homebrew, o dia
  em que foi publicado. A página diz qual. O tempo de jogo começa então na
  primeira semana inteira que se segue.
- **Transferências.** Uma app pode pedir à pessoa mais um acordo: que seja lido
  o que a sua consola transferiu aqui. *Jogos e homebrew* tem então uma coluna
  *Transferido*, quantas consolas obtiveram cada título durante o período, e um
  filtro escolhe as consolas que o transferiram, ou não, nos últimos dias, desde
  que chegou a versão mais recente ou entre dois momentos (UTC). Nada mais é
  guardado para isso: é a lista da página *Atividade* da pessoa. Uma consola sem
  esse acordo nunca é escolhida, seja qual for a pergunta. Antes de a ponte
  manter essa lista, ou depois de uma pessoa a apagar, não se sabe: a página
  di-lo, nunca «nenhuma». Com `activity_days` a 0 ou as páginas das contas
  fechadas, nada disto é pedido nem lido.
- **Classificações.** As apps podem mostrar a todas as contas quatro listas de
  jogos deste servidor: os mais jogados das últimas 4 semanas, os que estão em
  alta, os mais instalados e os mais transferidos dessas mesmas 4 semanas. É
  mais um acordo, que a app pede na consola: só é contado quem o deu, uma vez
  cada um. Uma lista dá uma ordem, nunca um nome, um número de contas nem um
  tempo. Um jogo precisa de 10 contas para entrar, e uma lista de pelo menos 3
  jogos. *Definições › Classificações* aceita 1, 3, 5, 10 ou qualquer número até
  1000. **Com 1 ou 2, qualquer um pode adivinhar quem joga a quê**: só para
  pessoas que se conhecem. As apps dizem o número a cada pessoa antes de ela
  aceitar. Se o baixar, volta a perguntar-se a todos e ninguém conta até
  responder; se o aumentar, não se pergunta a ninguém e as listas são
  recalculadas de imediato. Caso contrário, são calculadas uma vez por semana,
  para que não se possa seguir ninguém de um dia para o outro; quem para sai
  delas na contagem seguinte. *Estatísticas › Classificações* mostra as listas
  tal como as apps as recebem, e um administrador pode remover aí um jogo. Está
  ativado por predefinição, mas nada é contado antes de as pessoas aceitarem. Os
  jogos mais transferidos são lidos da *Atividade* das contas, só para as
  pessoas que também aceitaram que as suas transferências sejam lidas; conta o
  jogo, uma atualização ou um DLC. Esta lista precisa de 4 semanas inteiras:
  mantenha `activity_days` em 29 ou mais (30 por predefinição). É calculada a
  uma segunda-feira, por isso, após uma nova instalação ou uma alteração, pode
  chegar depois das outras; a página diz quando. Em `[telemetry]`: `rankings`,
  `rankings_accounts`, `rankings_kinds` (`most-played`, `rising`,
  `most-installed`, `most-downloaded`) e `rankings_without` (os jogos
  removidos).
- **Escrever às consolas que escolher.** *Mensagens › Escrever às consolas que
  escolher* parte dos mesmos filtros e escreve depois às contas das consolas
  encontradas: as que têm um sistema antigo, as que não têm um jogo. Só são
  vistas as consolas cuja pessoa também aceitou esse uso, e a página diz
  quantas deixa de fora e porquê. Uma consola só é nomeada se a pessoa também
  aceitou que fosse vista. Cada conta recebe a mensagem uma só vez; esta diz
  que foi escolhida pelo que uma consola partilha e leva a
  `/account/telemetry`, onde a pessoa o para. *Mensagens enviadas* mostra-a com
  os anúncios. `messages = false` em `[telemetry]` desliga-o: as aplicações
  deixam de o pedir.
- **Também as que vierem mais tarde.** Em vez de ser enviada uma só vez, uma
  mensagem destas pode continuar durante 7, 30, 60 ou 90 dias: a ponte volta a
  ver os filtros sempre que uma consola dá notícias, e escreve às contas que
  passam a responder-lhes. A página diz antes quantas a recebem de imediato e
  quantas outras a poderão receber mais tarde. Uma conta recebe-a uma vez no
  máximo, façam o que fizerem as suas consolas. *Mensagens enviadas* mostra o
  que ainda continua e quantas contas alcançou, e para-o a qualquer momento; o
  que foi enviado fica. No máximo 20 continuam ao mesmo tempo, e um filtro
  sobre uma mensagem só escolhe uma vez. Desligar as mensagens ou a telemetria
  para-as todas.
- **O que mudou desde então.** Os filtros são guardados com a mensagem, sem
  nenhum nome, até ela ser apagada (`sendings.sqlite3`, fora da cópia de
  segurança). *Mensagens enviadas* diz então quantas destas consolas já não
  lhes respondem, quantas ainda respondem e de quantas não se sabe: sem
  notícias desde a mensagem, ou que já não partilham. É o que mudou depois da
  mensagem, não a prova de que ela seja a causa. Funciona quer as pessoas
  partilhem o que viram, quer não.
- **Velocidade das transferências.** Uma aplicação também pode partilhar a
  velocidade a que a consola transfere daqui (`transfers`): em quatro semanas
  no máximo, quantas transferências de 200 MB ou mais, a sua velocidade, Wi-Fi
  ou cabo, o armazenamento e o que as atrasou. Nunca o jogo nem o dia.
  *Atividade › Rede* diz então se são as consolas, o local delas ou este
  servidor que atrasam a maioria, e o que ajuda; com menos de três respostas,
  não conclui nada. A pessoa vê o mesmo na sua página. A página mostra também a
  evolução semana a semana: a ponte guarda durante 400 dias o número de
  consolas por causa, sem nomes e só a partir de três consolas.
- **Definições.** `[telemetry]` contém `enabled`, `sections` (`system`, `apps`,
  `homebrew`, `play`, `transfers`: a ponte não pede mais nada, e uma parte
  retirada é apagada para todas as consolas) e `days` (180 por predefinição, de
  30 a 366: o que uma consola enviou é apagado passado esse prazo desde o
  último envio).
- **O histórico de uma consola.** Uma pessoa também pode escolher, na
  aplicação, que o histórico da sua consola seja guardado: cada alteração do
  sistema, dos jogos e do homebrew, com o dia em que este servidor soube dela,
  e o tempo de jogo por semana para além das 12 semanas que uma aplicação
  envia. O histórico aparece na página da consola, e para a pessoa em
  `/account/telemetry`. `history = false` deixa de o propor e apaga todos os
  históricos. `history_days` é a sua duração: 365 por predefinição, de 90 a
  730, ou `0` sem expiração; nesse caso, uma consola em silêncio também não é
  apagada após `days`. Uma duração mais curta apaga de imediato; uma mais
  longa espera que cada pessoa a aceite. Desligar a telemetria também apaga os
  históricos.
- **Desligá-la.** Com `enabled = false`, nada é pedido às consolas e nada de
  novo é aceite. O que estava guardado deixa de lhe ser mostrado; os donos
  ainda o podem apagar, e um administrador pode apagar tudo em *Definições › Telemetria*.
- **Apagar e cópia de segurança.** Revogar um dispositivo ou terminar a sua
  sessão apaga o que ele enviou, e eliminar uma conta apaga tudo o que é dela.
  Está em `telemetry.sqlite3`, que a cópia de segurança da ponte não contém.
- **Se o seu servidor está aberto a pessoas que não conhece,** é responsável
  pelo que ele guarda sobre elas, e a lei pode dar-lhes direitos (o RGPD, na
  Europa). Diga-lhes quem gere o servidor, porque lê estes dados e durante
  quanto tempo os guarda, e peça apenas as partes que usa.

## 7. Vigiar

- `/healthz` devolve o pior resultado das verificações de estado, para um
  balanceador de carga ou uma verificação de contentor.
- `/metrics` (texto Prometheus) só responde se `metrics = true`, e apenas a
  endereços da rede local, seja qual for o valor de `admin_lan_only`.
- *Atividade › Rede* diz o que trava as transferências: uma loja, o disco, a
  ponte, a sua ligação ou as consolas ([mais](network.md), em inglês). As
  medições estão em `network.sqlite3`: 48 horas por consola, depois apenas somas,
  nunca um jogo nem um endereço completo. A cópia de segurança não as contém.
  Os nomes das suas redes, como *Club* para `192.168.20.0/24`, estão em
  *Definições › Redes*.
- As consolas que transferem dividem a velocidade de forma justa, sem nenhuma
  definição, seja qual for o número de ligações que cada uma abre. *Definições ›
  Limites* limita-a para todas, a certas horas, para um local, uma conta ou uma
  consola, e para o que é lido nas lojas ([mais](network.md#sharing-the-speed),
  em inglês).
- Quando muitas consolas enchem a linha, aquelas cuja aplicação sabe esperar vão
  à vez em vez de irem todas devagar: algumas transferem bem, as outras sabem o
  seu lugar ([mais](queue.md), em inglês). *Atividade › Fila de espera* mostra
  quem transfere e quem espera, e permite mudar a ordem ou dar um passe rápido.
- `lantern-bridge status` mostra o progresso do cálculo dos hashes e o estado das
  fontes a partir de dentro do contentor:
  `docker exec bridge lantern-bridge status`.
- *Diagnóstico* (administrador) produz um texto para colar num pedido de apoio,
  sem palavra-passe, token ou caminho, a menos que assinale a caixa. Leia-o antes
  de o partilhar.

### Quando há consolas à espera

A [fila de espera](queue.md) (em inglês) não precisa de qualquer definição, e não
existe enquanto a ponte tiver lugar. Quando lhe disserem que esperam muito:

- Veja primeiro *Atividade › Rede*. Se for uma loja ou o disco a travar as
  transferências, não é a fila que deve mudar.
- Indique em *Definições › Velocidade e disco* o que a sua ligação consegue
  enviar (`line_mbps`): assim a ponte sabe melhor quando fazer esperar.
- *Definições › Fila de espera* diz quantas consolas serve ao mesmo tempo. Uma
  velocidade mínima mais baixa deixa entrar mais, cada uma mais devagar; uma vez
  mais curta faz a fila avançar quando há transferências muito grandes.
- A quem não pode esperar, dê um passe rápido em *Atividade › Fila de espera*.
- Uma [manutenção](administration.md) congela a fila: ninguém perde o lugar.
- No Home Assistant, a próxima versão da integração Boréale conta as consolas à
  espera, depois de lhe dar o endereço da ponte e um token. Não nomeia nenhuma.

### Notificações num telemóvel ou computador

- **Onde.** *As minhas notificações*, sob o seu nome na administração, e o
  separador *Notificações* de `/account` para as pessoas que aloja. Cada uma
  escolhe o que lhe é comunicado, e se chega aos seus dispositivos ou fica nessa
  página. Nada está ativo até que o ative.
- **O que pode ser comunicado.** Às pessoas: uma mensagem, a resposta a um
  pedido, jogos novos, um novo dispositivo ou navegador na sua conta. Aos
  administradores, conforme a função: uma fonte em baixo ou de volta, um disco
  que se enche, uma cópia de segurança falhada, um índice danificado, inícios de
  sessão bloqueados, um novo início de sessão, um dispositivo por emparelhar,
  mensagens, pedidos, conversões, uma versão mais recente da ponte. O texto no
  ecrã não nomeia ninguém nem nenhum jogo; os nomes ficam na página, durante 30
  dias. A resposta a um pedido também pode chegar às suas consolas, como uma
  mensagem silenciosa na app Lantern.
- **É preciso HTTPS.** Os navegadores só aceitam notificações de um endereço
  `https://` com um certificado em que confiam. Em `http://` ou num endereço IP, a
  página di-lo em vez de mostrar um botão que falha.
- **iPhone e iPad.** iOS 16.4 ou posterior, e só a partir do ecrã principal: no
  Safari, *Partilhar*, depois *Adicionar ao ecrã principal*; abra então a ponte
  pelo ícone e ative aí as notificações. A página mostra estes passos.
- **Horas de silêncio.** O que acontece nesse período espera e chega numa única
  notificação; o que é urgente pode passar.
- **Por e-mail.** Com o e-mail configurado e o endereço confirmado, as pessoas
  que aloja também podem receber por e-mail as mensagens, as respostas e os
  jogos novos, de imediato ou num resumo diário ou semanal. Cada e-mail tem uma
  ligação que os para. As definições do e-mail limitam quantos partem por dia.
  Um endereço que recusa uma mensagem, ou cujo destinatário marca uma como spam,
  deixa de as receber até a pessoa o confirmar de novo ou você o permitir na
  página de acesso da conta.
  Quando escrever a todos ou a consolas escolhidas, assinale *Também por
  e-mail*: quem escolheu as mensagens de imediato recebe então o texto. A página
  diz antes quantos são e quantos dias demora; *Mensagens enviadas* diz em que
  ponto está o envio e para-o.
- **Quando algo corre mal.** Um administrador é avisado uma vez quando um
  problema começa e outra quando acaba: de imediato para um disco quase cheio,
  uma cópia de segurança falhada ou um índice danificado, ao fim de dez minutos
  para uma fonte que não responde. Uma falha breve não avisa ninguém. Para o
  receber por e-mail, cada administrador indica um endereço em *A minha conta ›
  Alertas por e-mail e RSS* e escreve o código recebido: o que é urgente chega
  então de imediato, o resto num resumo diário, e *Alertas da ponte* muda ambos.
  Quando é o e-mail que não funciona, são avisados os seus dispositivos.
- **O que sai da ponte.** A notificação passa, cifrada, pelo serviço de envio do
  navegador (Google, Mozilla, Apple ou Microsoft): a ponte tem de o conseguir
  alcançar pela Internet. Os dispositivos estão em `push.sqlite3`, as escolhas em
  `notices.sqlite3`, a chave que sela os dispositivos em `seal.key`. Nada disto
  está na cópia de segurança: depois de um restauro noutra máquina, cada pessoa
  volta a ativar as suas notificações.

## 8. Quando algo corre mal

| O que vê | Primeira coisa a verificar |
|---|---|
| As páginas não abrem | `/healthz`, depois o registo do contentor; a porta em `ports:` e o destino do proxy |
| Os clientes não encontram a ponte | A secção sobre o anúncio acima: escreva primeiro o endereço |
| Um dispositivo não consegue emparelhar | O convite expirou ou esgotou-se; crie um novo com `invite` |
| Falta um título | A respetiva fonte em *Fontes*, depois `rehash --title <id>` |
| Uma fonte está a vermelho | Secção 4: a própria fonte, depois o seu início de sessão ou a montagem |
| O índice está danificado | Secção 3: guarde o ficheiro `.corrupt-*` e reinicie |
| As páginas dizem «proibido» a partir do exterior | `admin_lan_only`, `admin_allow` e `trusted_proxies` |
| Aviso de pouco espaço em disco | Liberte o volume de estado, ou aumente `low_disk_mb` apenas de propósito |

Quando comunicar um problema, use *Diagnóstico* e omita o que não quiser
partilhar. Os problemas de segurança seguem pela comunicação privada indicada em
[SECURITY.md](../SECURITY.md), não por uma issue pública.
