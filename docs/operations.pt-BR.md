# Operando a ponte

Esta página é para quem mantém uma ponte no ar: instalação reforçada, contêiner,
backups e restaurações, índice, fontes que param de responder, atualizações,
acesso às páginas de administração e as primeiras verificações quando algo dá
errado. O README diz o que cada página faz; esta página diz como rodar a ponte
sem surpresas. As configurações ficam em `config.toml`, na pasta de configuração
(`/config` no contêiner). Todos os exemplos abaixo são padrões reforçados: só
afrouxe algum de propósito.

Nenhuma versão foi lançada ainda. A ponte roda com a imagem de desenvolvimento,
`ghcr.io/boreale-labs/lantern-bridge:dev`, que acompanha cada mudança e pode
quebrar, ou a partir de um clone do repositório (veja o README).

*A referência é a versão em inglês, [operations.md](operations.md).*

## 1. Instalação reforçada

- **Rode com um usuário sem privilégios.** A imagem roda com uid e gid `10001`.
  A pasta de configuração precisa permitir escrita a esse usuário, e nada mais
  precisa disso:
  ```sh
  mkdir -p config && sudo chown 10001:10001 config && chmod 0700 config
  ```
- **Monte as bibliotecas somente para leitura.** Uma pasta que só é lida fica
  em `:ro`; os hashes são calculados no próprio local. Abra uma pasta a
  alterações (`writable = true`) apenas quando quiser que as páginas excluam ou
  convertam arquivos.
- **Tranque o contêiner.** A ponte não grava em nenhum lugar além de `/config`:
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
- **Mantenha-a privada por padrão.** Deixe `public = false` (o padrão): assim,
  toda rota da biblioteca exige um dispositivo pareado. Pareie dispositivos com
  `docker exec <container> lantern-bridge invite` e aprove-os nas páginas.
  `public = true` serve apenas para uma rede de confiança.
- **Coloque HTTPS na frente.** Sirva as páginas e a biblioteca por meio de um
  proxy reverso que termine o TLS. Depois, em `config.toml`:
  ```toml
  trusted_proxies = ["172.17.0.0/16"]   # the addresses the proxy connects from
  admin_hosts = ["bridge.example.org"]  # the name the proxy forwards
  announce_port = 443                   # the port clients use (the proxy's)
  ```
  Descubra o endereço real do proxy no log da ponte antes de confiar nele.
  Somente os endereços em `trusted_proxies` podem definir `X-Forwarded-For` ou
  `X-Forwarded-Proto`; mantenha a ponte acessível apenas pelo proxy e faça o
  proxy remover esses cabeçalhos dos clientes.
- **Sem certificado, somente na sua rede.** *Configurações › Acesso › Aceitar
  consoles sem HTTPS na rede local* (`plain_http = true` em `config.toml`,
  desativado por padrão) permite que um app que ofereça isso acesse o bridge por
  `http://`, depois de avisar a pessoa. Quem estiver nessa rede pode ler o que
  trafega e alterar o que um console baixa e instala. Uma solicitação vinda da
  internet é recusada (403 `https_required`), assim como uma encaminhada por um
  proxy que `trusted_proxies` não lista: o proxy precisa estar lá e enviar
  `X-Forwarded-For` e `X-Forwarded-Proto`. A página inicial e a de Integridade dizem
  qual linha adicionar quando uma solicitação é recusada. Um bridge sem endereço
  `https://` não é anunciado na rede.
- **Restrinja as páginas de administração.** `admin_lan_only = true` (o padrão)
  as limita a endereços privados. Adicione `admin_allow = ["192.168.1.0/24"]`
  para indicar as redes que você usa. O proxy em espaço de usuário do Docker
  pode mostrar toda requisição como vinda do gateway, o que faz `admin_allow`
  não proteger nada; nesse caso, a senha é a defesa, então use uma forte.
- **Mantenha os segredos no ambiente.** Uma senha, um token ou um segredo de
  cliente é lido de uma variável indicada nas configurações (`password_env`,
  `secret_env`), nunca escrito em `config.toml`. Passe as variáveis com
  `docker run --env-file` ou com o cofre de segredos do seu orquestrador, e
  mantenha o arquivo fora do backup e do Git.
- **Deixe desligado o que você não usa.** As métricas (`metrics = false`), o
  anúncio (`announce`), a verificação de atualizações (`update_check`) e o Atlas
  (`atlas`) são configuráveis. O Atlas vem ligado por padrão e faz um `GET`
  diário para `raw.githubusercontent.com`; defina `atlas = false` se a ponte não
  puder contatar nada fora das suas fontes. *Configurações › Jogos › Fichas dos jogos* lê o arquivo de novo na hora.
  A ponte também lê uma vez por dia a lista de homebrew do Bivouac: *Desativar*
  em *Homebrew* interrompe isso.
  As capturas de tela e a descrição da eShop (`nlib`) vêm desativadas por padrão:
  ativadas, a ponte pergunta a `api.nlib.cc` sobre cada jogo do Switch que nenhuma fonte
  descreve, um por vez.

### Anúncio por trás do Docker

A ponte se anuncia por DNS multicast (`_lantern._tcp`) e responde a um datagrama
UDP na porta 47115. A rede bridge padrão do Docker mantém os dois dentro do
contêiner, então os clientes na rede local não a encontram. Há duas saídas:

1. **Digitar o endereço.** Deixe o anúncio ligado ou desligado, como preferir, e
   passe aos clientes `https://bridge.example.org`. Essa é a escolha reforçada:
   nada precisa ser publicado na rede local.
2. **Publicar pelo Avahi do host.** Mantenha a ponte na rede padrão e deixe o
   host anunciar o serviço. Crie `/etc/avahi/services/lantern.service`:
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
   Preencha os três valores TXT com os que a ponte anuncia (rode
   `avahi-browse -rt _lantern._tcp` em outra máquina da rede local depois de uma
   primeira inicialização com `network_mode: host`, e copie-os), e então
   `systemctl restart avahi-daemon`. O arquivo é estático: se o uid da ponte
   mudar, atualize-o. Confira o resultado com `avahi-browse` antes de depender
   dele.

Não use `network_mode: host` na própria ponte só para obter o anúncio: isso
remove o isolamento de rede do qual dependem as restrições acima.

### A pasta de chegada

Opcional e desativada por padrão. Coloque em uma pasta as cópias dos seus próprios cartuchos e jogos: a ponte as verifica, dá nomes a elas e as organiza em uma pasta da biblioteca, e separa o que não consegue organizar. Nada é apagado nem sobrescrito.

- Monte a pasta de chegada e a pasta da biblioteca sob **um único** diretório, ambas com permissão de escrita para o usuário da ponte (uid `10001` na imagem). Com duas montagens, cada arquivo é copiado em vez de renomeado:

  ```yaml
  volumes:
    - ./config:/config
    - /srv/lantern:/data   # /data/arrival, /data/games
  ```
- Permita alterar arquivos nessa fonte (*Fontes*) e ative a pasta em *Configurações › Jogos › Pasta de chegada*. *Biblioteca › Chegadas* mostra o que está esperando, o que foi organizado e o que foi separado.

[Tudo sobre a pasta de chegada](sources.md#the-arrival-folder) (em inglês).

## 2. Backup e restauração

Faça backup das configurações, do índice (com os hashes já calculados) e do
histórico de atividade. Os pareamentos não entram no backup, então os
dispositivos são pareados de novo depois de uma restauração.
O logotipo escolhido pelas páginas vai junto com as configurações.

- **Pelas páginas:** *Configurações › Backup* baixa um zip (função de
  proprietário).
- **Pela linha de comando, com a ponte rodando.** O arquivo vai para a pasta de
  configuração (`./config` no host), então mova-o logo para outro lugar. Ele não
  contém nenhum segredo: as senhas ficam no ambiente.
  ```sh
  docker exec bridge lantern-bridge backup -o /config/backup-$(date +%F).zip
  mv config/backup-*.zip /srv/backups/
  ```
- **Agende** em `config.toml`, ou em *Configurações › Cópia de segurança
  agendada*. Desligado por padrão, porque grava no disco:
  ```toml
  [backup]
  enabled = true
  every = "daily"       # or "weekly" (Mondays)
  hour = 3              # local time of the machine, 0 to 23
  keep = 7              # archives kept, 1 to 365
  directory = "backups" # optional; relative to the settings' folder (/config in the container)
  ```
  Na hora marcada, a ponte grava `lantern-bridge-backup-YYYYMMDD-HHMMSS.zip`
  (primeiro como um arquivo oculto `.partial`) e o lê de volta como uma
  restauração faria: manifesto e `schema`, configurações, integridade do zip e
  `PRAGMA integrity_check` em cada banco de dados. Só um arquivo íntegro é
  mantido, e só então os mais antigos além de `keep` são excluídos; nada mais na
  pasta é tocado. Uma ponte que estava desligada na hora marcada faz o backup
  perdido quando inicia. Uma falha é tentada de novo uma hora depois e aparece
  como uma linha `backup_failed` no diário, um aviso `backup` em `/healthz` e um
  item em *Início*. Em um contêiner, os arquivos ficam em `./config/backups`
  no host: copie-os para fora da máquina (por exemplo, com uma tarefa cron que os
  mova para `/srv/backups`).
- **Restaurar:** pare a ponte e restaure o arquivo no volume de configuração:
  ```sh
  docker stop bridge
  docker run --rm -v ./config:/config lantern-bridge restore /config/backup-2026-12-20.zip
  docker start bridge
  ```
  A restauração recusa um arquivo de esquema mais novo. Ela guarda o que
  substitui ao lado de cada arquivo como `<name>.before-restore`: assim que a
  ponte estiver rodando corretamente, remova esses arquivos de `/config`.
- **Teste uma restauração** em outra pasta pelo menos uma vez por trimestre:
  restaure em uma pasta `config` vazia, inicie a ponte ali e confira a
  biblioteca e as configurações. Um backup que você nunca restaurou é uma
  aposta.

### Cópia completa, com as contas e os pareamentos

O zip acima não contém nem as contas nem os pareamentos. Uma cópia completa contém
tudo o que nada mais devolve, e tudo o que este guia diz não estar no backup:
contas, pareamentos, tokens, mensagens, solicitações, saves, telemetria e os
segredos lacrados com a sua chave. Depois de um disco perdido, a ponte volta em
outra máquina e nenhum console precisa parear de novo.

- **Crie a sua chave de recuperação** em *Configurações › Backup*, ou com
  `docker exec bridge lantern-bridge recovery-key`. Ela é mostrada uma única vez e
  a ponte só guarda a metade pública. **Sem esta chave ninguém consegue ler as
  cópias, nem você:** coloque-a em um gerenciador de senhas ou no papel, longe da
  máquina.
- **A partir daí, o agendamento acima grava cópias completas**, com o nome
  `lantern-bridge-backup-YYYYMMDD-HHMMSS.age` (formato
  [age](https://age-encryption.org/v1)). Cada uma é restaurada em uma pasta
  temporária antes de ser guardada. A pasta recebe também
  `lantern-bridge-access.age`, regravado no minuto seguinte a uma mudança de
  acesso: leve-o com as cópias.
- **Teste com a sua chave** de vez em quando: *Testar uma restauração com a minha
  chave* na mesma página, ou `lantern-bridge restore --check ARQUIVO`. Nada é
  alterado.
- **Em outra máquina:** pare primeiro a ponte antiga, coloque a cópia e
  `lantern-bridge-access.age` na nova pasta `config`, e depois:
  ```sh
  docker run --rm -it -v ./config:/config lantern-bridge restore /config/ARQUIVO.age
  ```
  A chave é pedida (`--key-file` a lê de um arquivo). A restauração recusa enquanto
  a ponte antiga ainda responder, e uma ponte que encontrar a sua gêmea mais tarde
  avisa em *Início* e em `/healthz`.
- **Depois:** nada do que esperava para sair (e-mails, webhooks, mensagens
  agendadas) sai de novo. Com `lantern-bridge-access.age`, o que foi revogado desde
  a cópia continua revogado. Sem ele, a ponte não tem como saber: ela fecha os
  convites antigos, e *Início* pede que você veja as contas, os consoles e os
  tokens.
- **Não contém:** os jogos, `prod.keys`, o certificado do seu proxy reverso, as
  variáveis de ambiente e o que a ponte baixa ou mede de novo.

**Fora da máquina.** *Configurações › Backup › Uma cópia fora desta máquina* também envia cada cópia completa para S3, WebDAV (Nextcloud) ou SFTP, selada, e a relê. Em uma máquina nova, `lantern-bridge restore --from <endereço>` vai buscá-la: veja [a documentação](administration.md#a-copy-off-this-machine) (em inglês).

## 3. Integridade do índice

O índice (`index.sqlite3`) guarda os hashes; recalcular os hashes de uma
biblioteca grande leva horas. A ponte o verifica na inicialização e depois uma
vez por dia com o `quick_check` do SQLite e as regras que suas linhas devem
seguir.

- Um **arquivo danificado na inicialização** é separado como
  `index.sqlite3.corrupt-<date>` e reconstruído a partir das fontes. Nada se
  perde, mas a próxima varredura recalcula os hashes. Guarde o arquivo
  `.corrupt-*` por alguns dias, caso precise dele, e depois exclua-o.
- **Danos encontrados com a ponte rodando** fazem a verificação de integridade
  falhar (`/healthz` e *Início* avisam). Pare a ponte, faça backup da pasta
  de configuração e reinicie-a: a verificação de inicialização separa o arquivo
  danificado.
- Depois de qualquer restauração ou reconstrução, `lantern-bridge status` mostra
  o progresso do cálculo dos hashes e `lantern-bridge rehash` os calcula de
  novo, para todos os títulos ou para um só (`rehash --title <id>`).
- **Os arquivos lidos mais uma vez.** Com o hash de cada arquivo novo, a ponte
  calcula também os das suas partes de 4 MiB, para que um aplicativo verifique
  um download conforme ele chega. Os arquivos com um hash mais antigo são lidos
  de novo uma vez, sozinhos: devagar, mais devagar ainda durante um download, e
  nunca em uma loja nem em uma pasta lenta. Depois de uma reinicialização,
  continua no arquivo seguinte. *Diagnóstico* diz quanto falta.

## 4. Fontes que param de responder

Cada fonte é verificada a cada varredura: uma pasta precisa existir, uma loja
precisa responder com sua listagem (lida aproximadamente a cada cinco minutos) e
um AeroFoil precisa aceitar o login. Uma fonte que fica muda aparece em quatro
lugares, para que você não precise ficar de olho nas páginas:

- *Início* e os pontos do menu (vermelho quando quebrou, âmbar quando vale
  olhar);
- a verificação de integridade (`/healthz` e `lantern-bridge status`);
- as notificações, se você definir um endereço em *Configurações* (`notify`): um
  texto curto quando uma fonte para de responder e outro quando ela volta;
- o MQTT, se configurado: o tópico `problems` conta as verificações que não estão
  bem, e `state` lista cada fonte como ativa ou fora do ar.

O que fazer: primeiro verifique a própria fonte (o disco está montado, a loja
responde a partir do host da ponte, o login do AeroFoil ainda funciona) e depois
veja o último erro na entrada da fonte em *Fontes*. Uma fonte que você não usa
mais pode ser removida ali.

O espaço livre no volume de estado também é verificado: a integridade emite um
aviso abaixo de `low_disk_mb` (500 MiB por padrão) e falha abaixo de 20 MiB. Uma
pasta cheia de jogos não é um defeito; o espaço dela é mostrado, não julgado.

### Uma loja com certificado autoassinado

Quando nenhuma autoridade conhecida pela ponte garante o certificado de uma loja
`https://` (muitas vezes o caso de um Ownfoil em casa), a ponte não lê a loja e
não envia nada a ela, nem mesmo as credenciais. *Fontes* mostra então a
impressão digital da chave da loja e três opções:

- **Confiar desta vez**: a ponte aceita esta chave até reiniciar.
- **Fixar esta chave**: a ponte sempre a aceita (`pin_spki` na configuração).
- **Recusar**: a ponte não envia nada a esta loja e para de perguntar
  (`refuse_spki`). Enquanto você não escolher, nada é enviado também.

Alguém entre a ponte e a loja daria exatamente o mesmo resultado: compare a
impressão digital antes de aceitá-la. Na máquina da loja, este comando a mostra:

```sh
openssl x509 -in cert.pem -noout -pubkey | openssl pkey -pubin -outform der | openssl sha256
```

Depois que uma chave é aceita, a ponte só aceita essa. Se a loja apresentar
outra, a ponte para de lê-la e pergunta de novo a você; um certificado renovado
com a mesma chave continua aceito. Cada escolha pode ser alterada na mesma
página. Uma loja com um certificado reconhecido funciona como antes, sem nada
para decidir. Estas regras são próprias da ponte; a especificação Lantern não
trata delas.

### Os jogos das lojas, guardados na ponte

Um jogo que um console pega de uma loja é lido lá uma única vez. Cada parte que
chega é verificada, guardada no disco da ponte e enviada dali a todos os
consoles que a pedem, mesmo enquanto o resto ainda está chegando. Um jogo
guardado continua sendo servido quando a sua loja está desligada. Os arquivos
das suas pastas nunca são copiados.

- **Espaço.** Um quinto do que está livre no disco, a menos que você informe um
  tamanho em *Configurações › Jogos guardados*. Um décimo do disco fica sempre
  livre, seja qual for o tamanho informado.
- **Quando não há mais espaço.** Saem primeiro os jogos que menos consoles
  pediram ultimamente, nunca um que esteja sendo baixado. Um jogo menos pedido
  do que todos os guardados é transmitido sem ser guardado.
- **Sempre aqui.** Fixe um jogo na página dele na *Biblioteca*: o jogo, a sua
  atualização mais recente e os seus DLC são lidos antes que alguém os peça e
  nunca dão lugar a outros. *Biblioteca › Jogos guardados* diz o que está aqui,
  e por quê.
- **Novas atualizações.** A atualização de um jogo que três ou mais consoles têm
  é lida aqui à noite, entre 1 e 7 horas, para que ninguém espere pela loja.
  Informe outras horas com `ahead_from` e `ahead_to` (a mesma duas vezes: a
  qualquer momento), ou `ahead = false`.
- **Uma pasta lenta.** Uma pasta em um NAS com uma rede lenta pode ser tratada
  como uma loja: *Esta pasta é lenta* em *Fontes*, ou `slow = true` no seu
  `[[sources]]`.
- **Onde.** Em `cache/`, na pasta de estado. Se muitos consoles baixam do seu
  servidor, informe uma pasta em um disco rápido (em um contêiner, monte-a
  primeiro), e não um compartilhamento de rede.
- **Backups.** Os jogos guardados não estão neles: as lojas continuam com eles.
  Deixe `cache/` de fora se copiar a pasta de estado por conta própria.

```toml
[cache]
enabled = true
gib = 0                      # 0: um quinto do que está livre
ahead = true                 # as novas atualizações, antes que alguém as peça
ahead_from = 1               # entre estas horas
ahead_to = 7
directory = "/data/games"    # opcional
```

Desligar isso, ou escolher outra pasta, exclui o que estava guardado.

### Um servidor RomM

Se a ponte puder montar a biblioteca do RomM somente para leitura, adicione a
pasta `roms/switch` dela: é o jeito mais rápido e funciona mesmo com o RomM
desligado. Caso contrário, adicione o próprio RomM (5.3 ou mais recente):

1. No RomM, crie um usuário para a ponte, sem a função de administrador, e um
   token de API para ele com duas permissões e nenhuma outra: `roms.read` e
   `platforms.read`.
2. Coloque o token em uma variável de ambiente da ponte e indique o nome dessa
   variável em *Fontes* (`token_env`). O token em si não é gravado na
   configuração nem em nenhum log.

A primeira leitura faz toda a biblioteca Switch passar uma vez pela ponte, na
velocidade `remote_rate`, para calcular os hashes, e o RomM anota cada arquivo
como um download no próprio log. Com o RomM desligado, as outras fontes
continuam normalmente e os jogos dele voltam a poder ser baixados quando ele
voltar. Pacotes cortados em partes, arquivos compactados e homebrew ficam de
fora: *Arquivos ignorados* diz o motivo de cada um. Um `.nup` é servido como se
estivesse em uma pasta, assim que a ponte lê o cabeçalho dele.

Um jogo sem id do título no nome é reconhecido pelo cabeçalho do pacote, que a
ponte lê com algumas requisições pequenas (o RomM anota cada uma como um
download). Vale para qualquer loja e não precisa de nenhuma chave. Uma cópia de
cartucho (XCI) e um pacote sem ticket normalmente não dizem que jogo são:
acrescente `[id do título]` ao nome. Ou, como administrador, clique em
*Escolher o jogo* em *Biblioteca › Arquivos ignorados*: busque pelo nome ou
digite o id, e indique se o arquivo é o jogo, uma atualização ou um DLC. O
arquivo não é alterado. A escolha vale até você removê-la ou até o arquivo ser
substituído, não é usada se o arquivo acabar indicando outro jogo, e está no
backup.

A ponte também usa o que você escolheu no RomM para cada jogo: nome, texto,
gêneros, editora, data, capa, capturas de tela e classificação indicativa. Esses
dados vêm antes dos do Atlas; quando várias fontes descrevem um jogo, cada campo
vem da primeira que o tem, na ordem de *Fontes*. Um nome que o RomM apenas leu
do arquivo não é usado, e uma classificação indicativa só conta se o RomM
informar o órgão que a deu. As imagens passam pela ponte, e o token nunca chega
a um console nem a um celular.

Se a pasta do RomM já for uma fonte, adicione também o RomM e marque *Usar só
as fichas e as capas* (`files = false`): os arquivos são então lidos no disco,
e ao RomM só se pedem as fichas. Um botão em *Fontes* permite trocar de uma
opção para a outra depois.

### Outra ponte, ou um servidor Lantern

Sua ponte pode mostrar os jogos de outra: a de um parente, ou a sua em outro
lugar. Em *Fontes*, escolha *Outra ponte, ou um servidor Lantern*, informe o
endereço `https://` e pressione *Adicionar*. A página mostra um código: quem
administra o outro servidor o aprova em *Pareamentos*, para a conta que
escolher. Com um convite, cole o link dele: não há nada a aprovar.

Sua ponte tem então os direitos dessa conta e nenhum outro: um limite de idade,
uma suspensão ou um jogo oculto lá conta aqui também, e quando o acesso é
retirado os jogos saem na hora da sua biblioteca. Se o outro servidor só está
desligado, os jogos continuam na lista, e os guardados aqui continuam sendo
enviados.

Um jogo passa por uma só ponte: os que a outra pega de mais um servidor ficam
de fora, então duas pontes podem ler uma à outra. Uma ponte aberta a todos
(`public`) não lê nenhuma outra. O acesso fica lacrado em `links.json`, ao lado
das configurações. A cópia completa o contém, o zip não: depois de restaurar um
zip, conecte de novo.

Se essa ponte é de outra pessoa, diga isso ao adicioná-la: ninguém vê os jogos
dela até você escolher quem. A página *Pontes conectadas* diz, para cada
ponte, o que você dá, o que recebe e quem vê, e corta a conexão. [Como
funcionam as pontes conectadas](linked-bridges.md) (em inglês).

Outra ponte também pode ser o **espelho** da sua, ou a sua o da outra: ela
guarda cópias dos jogos que os consoles mais pedem e os entrega ela mesma. No
cartão da fonte, *Servir os seus arquivos como espelho*; na ponte a que
pertencem os jogos, *Fontes › Espelhos* e depois *Aceitar*. Uma máquina também
pode fazer só isso. Aceite apenas uma máquina de confiança: ela guarda jogos
inteiros. [Como funcionam os espelhos](mirrors.md) (em inglês).

Quando a sua ponte está fora do ar, um console continua pegando seus jogos nos
seus espelhos, com um **passe** recebido na última visita, válido por 7 dias.
Ele não pode ser chamado de volta: um console que você revoga pode continuar
até o fim do passe, em um espelho que não alcança a sua ponte. O número de dias
fica em *Configurações › Quando esta ponte está fora do ar*. Depois de uma
restauração, os passes dados antes não valem mais nada. [O que os consoles
ainda encontram](mirrors.md#while-your-bridge-is-down) (em inglês).

Duas pontes também podem **substituir-se** uma à outra: cada uma deixa na outra
uma cópia selada de si própria e, no dia em que uma máquina quebra, a outra
reinicia a ponte dela, com as mesmas contas e consoles. Escolha o que deixa em
*Fontes › Reserva*, e peça que o aceitem lá. Ninguém assume sozinho: é preciso
ter a sua chave de recuperação (seção 2). [Como funciona a reserva](standby.md)
(em inglês).

### Homebrew do Bivouac e de outras fontes

*Homebrew* lê uma vez por dia o
[Bivouac](https://boreale-labs.github.io/Bivouac/), uma lista pública de
homebrew. Nada dela chega aos consoles antes de você escolher: *Escolher
homebrew* mostra cada um com os riscos conhecidos primeiro, o nível, do que
precisa e o que usar no lugar quando o autor parou. O que pode danificar um
console ou abri-lo a outras pessoas só é oferecido depois que você marca que
leu o motivo.

A ponte pega cada arquivo uma só vez com o autor, confere o tamanho e o
SHA-256, guarda e serve a todos os consoles a partir do próprio disco. Um
arquivo que não é o descrito não é servido. Se mais tarde um risco grave for
conhecido, o homebrew é retirado dos consoles e *Início* avisa: você decide.

*O que oferece por si só* pode oferecer tudo a partir de um nível; os que têm
um risco conhecido ficam de fora, a menos que você diga o contrário.
*Desativar* para a leitura e mantém as suas escolhas.

*Adicionar uma fonte* aceita o endereço de qualquer outra fonte no mesmo
formato aberto. A página mostra primeiro o nome e o host: só quem a publica
responde por ela. Um endereço da sua própria rede é recusado, a menos que você
diga que é seu. Alguns homebrew são instalados manualmente, porque os arquivos
vão para onde um servidor não pode escrever: a página avisa. As suas escolhas
ficam em `homebrew-choices.json`, que os dois backups contêm.

## 5. Atualizações

Nenhuma versão foi lançada ainda, então uma atualização é uma imagem de
desenvolvimento mais nova:

1. Faça backup (seção 2).
2. Baixe-a: `docker compose pull`.
3. Reinicie: `docker compose up -d`.

`dev` avança a cada mudança. Para escolher quando atualizar, ou para voltar
atrás se uma imagem quebrar, indique a imagem de um commit,
`ghcr.io/boreale-labs/lantern-bridge:sha-<commit>` (os sete primeiros
caracteres); ela é mantida por 30 dias. A partir de um clone, execute
`git pull && git submodule update --init --recursive` em vez disso e reinicie.

As configurações salvas nas páginas valem sem reiniciar. Só o endereço e a porta
em que o servidor escuta (`--host`, `--port`) exigem isso. Antes de uma
atualização, mantenha um backup que você consiga restaurar: uma restauração
recusa um arquivo de esquema mais novo, então voltar de versão significa
restaurar um arquivo feito pela versão anterior.

A ponte consulta o GitHub uma vez por dia em busca de uma versão mais nova e
avisa em *Início* (`update_check = false` desliga isso). Ela não baixa nada.

### Enquanto você trabalha no servidor

Para trocar um disco ou mover os jogos, coloque a ponte em manutenção em vez de
pará-la. Os consoles são avisados, mantêm sua biblioteca, deixam os downloads em
espera e continuam sozinhos depois, alguns de cada vez.

Comece, planeje ou termine a manutenção na página *Estado e logs › Manutenção*:
quanto tempo dura, algumas palavras para os jogadores e quantos consoles estão
baixando. Enquanto ela dura, cada página avisa no topo. O comando faz o mesmo:

```sh
docker exec bridge lantern-bridge maintenance on --for 2h --text "De volta às 23h"
docker exec bridge lantern-bridge maintenance on --at 21:00 --until 23:00
docker exec bridge lantern-bridge maintenance status
docker exec bridge lantern-bridge maintenance off
```

- O que estava sendo baixado continua por 15 minutos (`--grace`) e depois espera.
- A manutenção termina sozinha no horário que você indicar, exceto com `--stay`. Sem
  fim, termina depois de 24 horas. Reiniciar não muda nada.
- As páginas, `/healthz` e a API continuam abertas, e um console cuja conta tem a
  permissão `admin` continua lendo a biblioteca.
- Uma fonte que não responde nesse meio-tempo não cria incidente nem envia alertas
  antes do fim. Um disco cheio ou com falhas continua sendo avisado na hora.
- Quem escolheu isso em *Minhas notificações* é avisado um dia antes (`--warn 1h`,
  `--warn never`), de novo se o horário mudar, e no fim se o console teve de esperar.
- Deixe a ponte ligada se puder: um console que não encontra nada não tem como saber
  o motivo.

## 6. Acesso às páginas de administração

A primeira inicialização grava no log um **código de configuração** de uso único
(procure `setup code`). Informe-o junto com o nome e uma senha forte para o
proprietário. `/admin/start` guia uma ponte vazia pela primeira fonte, pela
primeira leitura e pelo primeiro pareamento. Primeiro ele pergunta para que serve a ponte, e uma ponte sem jogos não precisa de fonte. Depois:

- **Funções.** Somente leitura vê *Início*, a biblioteca e a atividade; gestor
  adiciona o diário, os dispositivos e as contas; administrador adiciona as
  fontes, as configurações, os logs e a página do desenvolvedor; proprietário
  adiciona a criação e atribuição de funções, o backup e a exportação e
  importação das configurações. Dê a cada conta a função mais baixa de que ela
  precisa e retire a função de quem não precisa mais dela. O proprietário também
  pode criar outros papéis com as permissões escolhidas (*Configurações ›
  Papéis*) e dá-los a contas ou aos grupos de um login único; ninguém dá um
  direito que não tem.
- **Sessões.** *Configurações › Sessões* lista quem está conectado e de onde. Encerre uma
  sessão que você não reconheça; uma sessão termina sozinha após 30 minutos de
  inatividade (8 horas no máximo).
- **Limites de login.** Cinco senhas erradas em cinco minutos a partir de um
  endereço, ou trinta em quinze minutos para um nome, bloqueiam novas tentativas
  por um tempo; o diário registra o bloqueio sem o endereço.
- **Autenticação de dois fatores.** Cada pessoa pode ativá-la para si, em *A
  minha conta* ou *Segurança*: depois da senha, as páginas pedem um código de
  seis dígitos de um app autenticador ou de um gerenciador de senhas como o
  1Password. Dez códigos de recuperação, mostrados uma só vez, substituem um
  celular perdido. *Configurações › Autenticação de dois fatores* a torna
  obrigatória para as contas com uma função, ou para todos, após os dias
  indicados (`[two_factor]`). Os consoles e os tokens da API não são afetados.
  Uma alteração importante (funções, acesso, tokens, backup) pede de novo a
  senha ou o código dez minutos depois do login. Para quem perdeu tudo, um
  administrador redefine a conta na aba *Acesso* (alguém que não tenha menos
  direitos do que ela, quando ela tem uma função); a partir da máquina,
  `lantern-bridge account reset-two-factor <nome>`. O relógio da máquina precisa
  estar certo. Os segredos são selados com `seal.key`, ao lado das configurações
  e em nenhum backup; `LANTERN_BRIDGE_SEAL_KEY` indica outro arquivo (32 bytes
  aleatórios em base64) para guardar a chave em outro lugar. Sem ela os códigos
  deixam de funcionar, e os de recuperação continuam valendo.
- **Chaves de acesso (passkeys).** Nas mesmas páginas, cada pessoa pode
  adicionar chaves de acesso: elas fazem o login com a digital, o rosto ou um
  PIN, sem senha nem código, e um gerenciador de senhas como o 1Password as
  guarda em todos os dispositivos. As páginas precisam de um endereço https
  com um nome e de um certificado que o navegador aceite sem avisos: um
  endereço IP ou http simples não serve. Uma chave de acesso pertence a esse
  nome: se o servidor mudar de nome, entre com a senha e adicione uma nova.
  Atrás de um proxy, defina `trusted_proxies`, para que o servidor conheça o
  nome aberto. Os comandos acima e a redefinição nas páginas também removem as
  chaves de acesso.
- **Login por um provedor.** Com um proxy de autenticação, defina
  `[sign_in.proxy]` e `trusted_proxies` (sem isso, o modo se recusa a iniciar).
  Com OpenID Connect, defina `[sign_in.oidc]` com `issuer`, `client_id`,
  `secret_env` e `public_url`; o endereço de redirecionamento no provedor é
  `<public_url>/admin/login/oidc/callback`. Mapeie os grupos do provedor para
  funções em `[sign_in.roles]` e defina `local = false` quando todas as pessoas
  fizerem login por fora, para que nenhum formulário de senha seja oferecido.
  Quem vem de fora entra com a função dos seus grupos; a página da conta permite
  criar uma conta, ligada ao que o provedor ou o proxy diz sobre a pessoa e
  nunca a um nome, e uma conta que já existe é ligada pela sua página de
  *Segurança*.
- **O diário** registra as alterações (quem, o quê, quando) sem caminhos nem
  segredos. Exporte-o pelas páginas (`/admin/activity/export`) quando precisar
  guardá-lo. Ele fica na página *Activity*, abaixo do que está em andamento, e
  seis filtros o organizam: arquivos, consoles, contas, mensagens, entradas e
  ponte. A aba *Traffic* mostra as velocidades, as máquinas e os últimos dias.

### Convidar alguém

- **Um só formulário.** *Contas › Convidar alguém* pede um nome e o que a
  pessoa pode fazer, e cria a conta e o convite juntos. Para quem já tem conta,
  use *Adicionar um console* na página dela: o console recebe as permissões
  dessa conta.
- **O que dar.** A página mostra depois o endereço do servidor, um código e um
  código QR que abre os dois em um celular. Um convite vale para um console e
  sete dias, a menos que você mude isso em *Opções*. Quem tiver o código pode
  usá-lo: dê só a essa pessoa; *Revogar este convite* o encerra na hora.
- **O endereço é aquele em que você abriu as páginas.** Abra-as no endereço que
  os consoles usam, não em `localhost`: a página avisa quando não tem um
  endereço para dar.
- **Ela acompanha o console.** Deixe a página aberta: ela diz quando o console
  foi pareado.

### As páginas das contas

- **Abrir uma conta à sua pessoa.** Na aba *Acesso* da página da conta, *Criar
  um link* dá um link que funciona uma única vez, em até sete dias. A pessoa
  escolhe ali uma senha, ou entra pelo seu provedor OpenID Connect. Em
  `/account` ela vê seus dispositivos e sua atividade, e aprova por conta
  própria um dispositivo novo, dentro dos direitos da conta. Ela nunca chega a
  `/admin/`.
- **Usar um certificado que os navegadores aceitem.** Estas páginas respondem
  onde quer que a biblioteca responda, com ou sem `admin_lan_only`, e recusam
  `http://` a partir de outra máquina. Dê ao proxy um certificado de uma
  autoridade pública; para um servidor acessível só na sua rede, o desafio DNS
  da autoridade fornece um sem abrir nenhuma porta. Ninguém deveria digitar uma
  senha depois de um aviso do navegador: aprove você o dispositivo, ou dê um
  código de convite.
- **Provedor.** Com OpenID Connect, registre também
  `<public_url>/account/login/oidc/callback` como endereço de redirecionamento.
- **Página de status.** `/status` diz às pessoas se a ponte funciona: cada
  serviço, desde quando, e os incidentes recentes, sem endereço, arquivo, versão
  nem nome. Quem fez login em uma conta pode vê-la; *Configurações › Acesso*
  (`status_page`: `accounts`, `everyone` ou `admins`) abre a página para todos
  ou a reserva aos administradores, que a têm com os detalhes em *Estado e
  logs*.
- **Atividade.** `[account_pages]` contém `activity_days` (30 por padrão, de 0
  a 90; 0 não guarda nada) e `enabled` (`false` fecha as páginas). De cada
  download, a lista contém também as versões e quando cada uma foi baixada pela
  última vez; a página informa isso. As páginas de administração não mostram
  esta lista, mas ela está em `diary.sqlite3`, que você pode abrir: avise quem
  usa o servidor. Com o acordo da pessoa, *Estatísticas* lê os downloads que
  ela contém (veja *Telemetria*). A mesma página mostra a cada pessoa quanto os
  consoles dela receberam, a que velocidade e o que os travou do lado do
  servidor, em 24 horas, 7 dias ou todo o tempo guardado; apagar a atividade
  também apaga isto.
- **Uma cópia dos seus dados.** *Baixar uma cópia*, na página da pessoa, dá tudo
  o que a ponte guarda sobre a conta em um arquivo ZIP: dispositivos, atividade,
  mensagens, solicitações, backups de saves, backups de apps e telemetria. Não
  contém senhas nem códigos, nem nomeia nenhum administrador. Contém o último
  endereço de rede de cada dispositivo, e todas as pessoas que compartilham a
  conta podem baixá-lo.
- **No console.** Um app Lantern que pede a permissão `account` mostra a mesma
  conta, os mesmos dispositivos e a mesma atividade, e pode apagar a atividade.
  *Completo* e *Criança* têm essa permissão; *Convidado* não. Um dispositivo
  pareado antes de o app pedi-la precisa ser pareado de novo. Qualquer
  dispositivo pode encerrar a própria sessão: o acesso termina também no
  servidor.
- **Backup.** O backup não contém nem as senhas (`people.json`) nem a
  atividade. Depois de uma restauração, dê novos links.

### Mensagens

- **O que são.** Uma pessoa escreve para você pelo aplicativo Lantern ou por
  `/account`, e você responde em *Mensagens*. Você também pode anunciar algo a
  todas as contas. Os administradores e o proprietário leem estas conversas; os
  gestores e as contas somente leitura, não. Cada conta vê apenas a sua.
- **Mais do que texto.** Uma mensagem pode ter um título, palavras em negrito,
  listas, uma imagem e uma prioridade, e aparecer na lista, como notificação,
  como banner ou em tela cheia. Até três botões abrem um jogo, uma atualização,
  um homebrew, uma tela do aplicativo ou um link, ou fazem uma pergunta:
  *Mensagens* então conta as respostas e diz quem as deu. Uma prévia mostra o
  resultado antes do envio. Um aplicativo que não sabe mostrar tudo isso mostra
  o texto. `rich = false` em `[messages]` desativa isso.
- **O editor.** *Nova mensagem* mostra o texto como ele vai ficar (dá para colar
  de outro lugar, e desfazer), com a tela do console ao lado, escura ou clara, e
  o que falta antes do envio. O que você escreve fica salvo na ponte enquanto
  digita, só para você: seus rascunhos esperam em *Por enviar* e são apagados
  quando ninguém mexe neles por `days` dias.
- **Testar primeiro.** *Enviar para mim primeiro* entrega a mensagem à conta que
  você escolher, e a mais ninguém. Quando alguém responde a uma pergunta, as
  notificações e os alertas do dispositivo avisam, nunca dizendo o que foi
  respondido.
- **Mais tarde.** *Quando sai* aceita um dia e uma hora, no seu fuso horário.
  Quem recebe a mensagem é decidido quando ela sai. Se a ponte estiver desligada
  nesse momento, ela envia a mensagem quando voltar, com no máximo uma hora de
  atraso; depois disso, a mensagem espera a sua decisão em *Por enviar*. Uma
  reinicialização nunca a envia duas vezes.
- **Dez segundos para cancelar.** O que você envia pelo editor sai dez segundos
  depois: *Cancelar o envio* faz dela um rascunho de novo. Os outros
  administradores veem em *Por enviar* o que espera, e podem parar.
- **Modelos.** *Salvar como modelo* guarda o texto, os botões e a forma de
  mostrar, para começar outra mensagem. A ponte traz quatro. Os modelos estão no
  backup; os rascunhos e o que espera, não.
- **Vista ou não.** *Mensagens enviadas* mostra, para cada anúncio, quem o viu e
  quem respondeu, e *Estatísticas* faz o resumo. Só quem aceita diz o que viu,
  no aplicativo ou com *Dizer quais mensagens eu vi* na própria página: a conta
  e o minuto, nada mais. Os outros ficam como “desconhecido”, nunca como “não
  visto”. *Parar e apagar* apaga o que foi dito. `views = false`, ou desativar
  as mensagens, apaga todas as visualizações e todos os acordos.
- **Lembrar.** Abaixo de uma mensagem em *Mensagens enviadas*, há botões para
  escrever para quem não a viu, quem não respondeu ou quem deu uma resposta:
  eles abrem *Escrever aos consoles que escolher* com esse filtro, e a mensagem
  ainda fica por escrever. Nada é enviado sozinho. Um lembrete só chega às
  pessoas que também aceitaram ser escolhidas para mensagens, na telemetria do
  console delas; o botão diz quantas são. “Não vista” só se diz de quem
  compartilha o que viu. Se você juntar outro filtro, os consoles que não podem
  ser nomeados deixam de ser considerados: as duas coisas juntas diriam quem
  são.
- **Quem pode escrever.** Uma conta nova com o perfil *Completo* ou *Criança*.
  Uma conta anterior às mensagens não tem essa permissão até você marcá-la em
  *Mensagens*, e depois os dispositivos dela precisam ser pareados de novo: um
  dispositivo pareado nunca ganha uma permissão sozinho. Um convite anterior
  mantém as permissões que tinha.
- **Avisos.** O diário, as notificações e o MQTT dizem quem escreveu e de qual
  dispositivo, nunca o texto.
- **Limites.** `[messages]` contém `enabled` (`false` as desativa), `days` (90
  por padrão, de 1 a 365: depois a mensagem é apagada), `kept` (500 por
  conversa), `per_minute` (10) e `per_day` (100) para o que uma conta pode
  escrever.
- **Exclusão e backup.** Excluir uma conta apaga as mensagens dela. O backup não
  contém nenhuma (`messages.sqlite3`, `messages-handled.json`,
  `sendings.sqlite3`, `outbox.sqlite3`): depois de uma restauração em uma
  máquina nova, as conversas se perdem.

### Solicitações de jogos

- **Quem pede o quê.** Um app Lantern pode pedir um jogo que a biblioteca não
  tem. *Solicitações de jogos*, no menu, tem uma linha por jogo, com quem pediu
  e quando; *Início* mostra as últimas. A página de uma conta tem as próprias
  solicitações, e a pessoa as vê em `/account`, onde pode retirar uma.
- **Responder.** *Recusar* deixa espaço para uma palavra de explicação,
  *Escrever* abre uma mensagem e *Marcar como adicionado* serve para um jogo
  que a ponte não vê. Cada resposta vai para todos os que pediram, ou para uma
  só pessoa a partir da página da conta dela, e é definitiva. Uma solicitação
  se fecha sozinha quando o jogo chega à biblioteca.
- **Quem pode pedir.** Uma conta com o direito de pedir jogos: as predefinições
  *Completo* e *Criança* têm esse direito, *Convidado* não.
- **Pedir a um amigo.** *Pedir a um amigo* passa uma solicitação à ponte de
  outra pessoa, uma de cada vez: ela lê o nome do jogo e o da sua ponte, nunca
  quem o pediu. Uma ponte conectada que pede um jogo a você tem a própria
  linha. [Como funciona](linked-bridges.md#ask-a-friend-for-a-game) (em
  inglês).
- **Desativar.** `enabled = false` em `[requests]`, ou *Configurações ›
  Solicitações de jogos*: ninguém mais pode pedir e as páginas somem. O que foi
  pedido fica guardado até você ativar de novo.
- **Exclusão e backup.** A ponte guarda quem pediu qual jogo, quando, e a
  resposta, em `requests.sqlite3`. Excluir uma conta apaga as solicitações
  dela. O backup não contém nenhuma.

### Desejos, e jogos escolhidos em um site

- **Os desejos.** Cada pessoa tem uma lista de jogos que quer lembrar, *Meus
  desejos* em `/account`. Um console que sincroniza os desejos com este
  servidor mostra a mesma lista. Você não a vê na administração.
- **Quando um jogo desejado é lançado.** *Meus desejos* mostra o dia de lançamento de cada jogo, ou o mês, trimestre ou ano anunciado, com um link para a página dele na eShop. Quem escolheu *Um jogo desejado foi lançado* em *Minhas notificações* é avisado uma vez, no dia da eShop do seu idioma (Europa, América ou Japão), senão no primeiro conhecido: na página, nos aparelhos, por e-mail ou no resumo. O primeiro desejo liga o aviso, na página e nos aparelhos. Só um dia certo é anunciado, uma data que muda não é repetida, e um jogo já lançado quando foi desejado nunca é anunciado. Um e-mail cita o jogo, então o serviço que o transporta lê esse nome; uma notificação no aparelho não cita nada. As datas são as do Atlas (`platforms/switch/dates.json`), lidas uma vez por dia e comparadas na ponte: nada de um desejo sai dela. Com `atlas = false`, nada disso aparece.
- **A automação residencial.** Quando um dos seus [webhooks](webhooks.md) recebe *Jogo desejado lançado*, ou a API está ligada, *Minhas notificações* oferece a cada pessoa avisá-la também. Fica desligado até que a caixa seja marcada, e o evento então informa a conta e o jogo.
- **Jogos a caminho.** *Em breve*, ao lado dos desejos, lista mês a mês os jogos anunciados pelo Atlas, depois os que só têm trimestre ou ano, com a capa, a página na eShop e um botão para adicioná-los aos desejos.
- **Seguir um jogo ou uma série.** *O que sigo*, em `/account`, avisa uma
  pessoa das atualizações e dos DLCs de um jogo, ou dos novos jogos de uma
  série; um jogo dos seus desejos avisa quando chega. Cada um escolhe onde em
  *Minhas notificações*. Muitos arquivos que chegam juntos são uma só mensagem,
  e um jogo acima do limite de idade mais rigoroso, da conta ou dos seus
  consoles, nunca é anunciado.
- **Para você.** A página inicial de `/account` sugere jogos deste servidor
  parecidos com os que a pessoa joga, baixou aqui ou segue, com o motivo. O cálculo é o dos apps no console: semelhança (Atlas), série, estúdio, gêneros, fama e notas. O que ela joga e tem vem da telemetria que os
  consoles dela compartilham, nunca de um app aceito só para os rankings, e
  deixa de ser usado se você desativar a telemetria. Só essa pessoa vê a
  lista. Um jogo que o limite de idade esconde nunca é proposto nem citado.
  Ela pode deixar um jogo de lado ou ocultar a seção.
- **A página de um jogo.** Em `/account`, ela diz primeiro qual dos seus
  consoles tem o jogo, em qual versão, e o que falta instalar; depois, o espaço
  que ele ocupa e quanto tempo um console esperaria. Ela só conhece os consoles
  cujo app Lantern informa isso. A sua, na biblioteca, diz quantos consoles têm
  o jogo e quantos o baixaram em 30 dias, nunca quais nem de quem, e leva à
  página dele no Atlas.
  Um console com um sistema mais antigo do que aquilo que ele baixaria, o
  jogo ou a atualização, é apontado ali e ao lado do botão de envio, com as
  duas versões; a sua diz quantos são. É preciso um pacote que informe ou
  indique um sistema e um console que compartilhe o dele.
  A página do jogo então leva, no Bivouac, ao Goldleaf (remover uma
  atualização instalada) e ao Sphaira (opções que reduzem a exigência).
- **Enviar um jogo para um console.** Na página de um jogo que você tem,
  *Enviar para um console* deixa escolher um dos próprios consoles, ou todos.
  O console vem buscar o jogo na próxima vez que o app Lantern dele estiver
  aberto, e pergunta antes de baixar, a não ser que o dono tenha escolhido
  outra coisa nele. *Meus envios* diz o que espera, o que está instalado e o
  que foi recusado ou falhou, e permite cancelar. O app do console precisa
  saber fazer isso; um console pareado antes precisa ser pareado de novo. Um
  jogo espera no máximo 30 dias e nunca passa de um limite de idade.
  *Configurações › Enviar jogos para os próprios consoles* desativa tudo. Os
  envios ficam em `pickups.sqlite3` e só dizem respeito a quem os fez: você
  não os vê. Excluir uma conta apaga os dela, e o backup não contém nenhum.
- **Vir de um site.** Um site que mostra jogos pode apontar para um deles no
  seu servidor, em
  `/.well-known/lantern-title?platform=switch&title_id=0100ABCD00010000`. A
  pessoa entra e encontra o jogo: se o servidor o tem, um botão para
  solicitá-lo a você e outro para adicioná-lo aos desejos. Abrir o link não
  muda nada, e o site não fica sabendo de nada. Um jogo acima do limite de
  idade de uma conta aparece como um jogo que você não tem.
- **Enviar sua lista a um site.** Um site como o
  [Atlas](https://atlas.boreale.dev) pode dizer quais jogos já estão no seu
  servidor, depois que a pessoa envia sua lista a ele: ela parte do site,
  entra na conta e pressiona um botão que indica o site. Ele recebe os números
  dos jogos que ela vê, mais nada, e os guarda no navegador dela.
  *Configurações › Sites*, ou `[sites]` com `enabled` e `origins`, diz quais
  sites podem pedir. Fica desativado até você ativar, exceto se a sua
  biblioteca estiver aberta a todos.
- **Guardar a própria lista para um site.** Quem marca jogos em um site assim
  (jogados, que tem, desejados) pode fazer com que sua conta aqui guarde essa
  lista, para encontrá-la nos seus outros dispositivos. A pessoa parte do
  site, entra na conta e pressiona um botão que o indica; o site então junta a
  lista desse dispositivo com a guardada aqui. O site recebe essa lista e mais
  nada, e não lê nada sozinho: a pessoa pressiona o botão a cada vez. Ela vê o
  que é guardado, e apaga, em *Minha conta*. A mesma configuração diz quais
  sites podem pedir. As listas ficam em `site-lists.sqlite3` e só dizem
  respeito a quem as fez: as páginas não as mostram a você. Excluir uma conta
  apaga as dela, e só a cópia completa as contém.
- **Desativar.** O link só responde enquanto as páginas próprias das contas
  estiverem ativadas.
- **Exclusão e backup.** Os desejos, e o que cada console diz ter instalado,
  ficam em `sync.sqlite3`. Excluir uma conta apaga os dela. O backup não
  contém nenhum.

### Serviços

*Configurações › Serviços* mostra tudo o que o bridge faz: um cartão por serviço com suas partes. Os pedidos de jogos, os jogos enviados a um console, os jogos em cache, as mensagens, os feeds RSS, a telemetria, o histórico, os rankings e as métricas são ligados e desligados ali; os backups de apps e os jogos salvos são definidos como *Desativado*, *Opcional* (padrão), *Proposto* ou *Exigido*; o resto diz se está ativo e leva à própria página. O que está desativado sai dos menus. O que as pessoas salvaram fica e ainda pode ser recuperado e apagado. Um console que pede um serviço exigido e cujo usuário o recusa não pareia; os já pareados nunca são bloqueados, e um app antigo demais para pedir recebe o aviso para se atualizar. *Jogos* também tem uma chave: desativado, o bridge não tem biblioteca. Nenhuma fonte é lida, os consoles não recebem nenhum jogo (homebrew, backups e o resto continuam), e os pedidos, os envios, os desejos, as trapaças, as chegadas, as bridges vinculadas e os espelhos param junto. Seus arquivos de jogos não são tocados e tudo volta com a chave. Com *Jogos* e *Homebrew* desativados, *Downloads* também é desativado, e a página diz quantos jogos mantidos isso exclui.

### Backups de apps

- **O que são.** Um app do console (um homebrew que fala Lantern) pode guardar
  aqui um backup dos próprios dados: suas configurações e o que registrou.
  Antes, ele criptografa o backup no console, com uma chave que a ponte nunca
  tem. *Backups de apps* mostra a você quem guarda quantos, o tamanho e a data
  do último, nunca o conteúdo. Cada pessoa vê e apaga os seus em
  `/account/app-backups`.
- **Quem pode.** Uma conta nova com o perfil *Completo* ou *Criança*. Uma
  conta anterior não tem essa permissão até você marcá-la em *Backups de
  apps*, e depois os dispositivos dela precisam ser pareados de novo. No
  console, a pessoa ainda precisa ativar o backup no app. Depois da
  atualização que os traz, *Início* avisa até você clicar em *Entendi*.
- **Limites.** `[app_backups]` contém `size_mib` (8, o maior backup), `kept`
  (10 por app e por console: o mais antigo sai), `device_mib` (128 para um
  console), `account_mib` (256) e `account_kept` (200) para uma conta. Acima
  disso, um novo backup é recusado até que algo seja apagado.
- **Desativar.** Com `enabled = false`, nenhum backup novo é aceito. Os donos
  ainda podem recuperar e apagar os que existem; quando não resta nenhum, os
  apps deixam de ver a função.
- **Exclusão e backup.** Excluir uma conta apaga os backups de apps dela. Você
  também pode apagar todos na página da conta: a conta e os dispositivos
  ficam. O que uma conta desaparecida deixa (depois de uma restauração, por
  exemplo) continua listado em *Backups de apps*, onde você o apaga. Eles
  ficam na pasta `app-backups`, ao lado dos outros arquivos da ponte, e o
  backup da ponte não os contém: copie essa pasta você mesmo, com a ponte
  parada, se quiser tê-los depois de uma restauração em uma máquina nova.
  Ninguém pode ajudar quem perdeu a chave: só o app a tem.

### Telemetria

- **O que é.** Um console pode falar de si mesmo para você: o sistema, os
  jogos e o homebrew instalados, e o tempo de jogo por semana. Um app que fala
  Lantern pergunta primeiro à pessoa, no console, parte por parte, e não envia
  nada antes do acordo dela. Vem ativada por padrão.
- **Quem vê.** Você e os gerentes, em *Consoles* e na página do dispositivo,
  com o nome da conta e o do dispositivo. Cada pessoa vê em
  `/account/telemetry` o que os seus consoles enviaram, e para por ali: uma
  parte, um app ou tudo. O que é parado é apagado aqui na hora.
- **O que você pede.** *Configurações › O que este servidor pede* indica, para
  cada coisa que um console pode compartilhar, se ela é *Opcional* (o app
  pergunta e a linha começa em Não), *Proposto* (a linha começa em Sim e a
  pessoa ainda pode dizer não) ou *Exigido* (um console cuja pessoa recusa não
  pareia, e um que deixa de compartilhar depois fica retido até a pessoa
  aceitar de novo). No início, tudo é opcional. Exigir só vale junto com *Ver
  cada console*, *Estatísticas*, *Escrever a consoles escolhidos* ou
  *Classificações*. Você pode indicar um dia até o qual os consoles já
  pareados mantêm o acesso; *Consoles* marca os retidos, e reter não apaga
  nada. Um app anterior a esta escolha não pode mais parear com um servidor
  que exige alguma coisa. No direito europeu, uma caixa marcada de antemão não
  é consentimento, nem o é um consentimento do qual o acesso dependa: o que
  você propõe ou exige é responsabilidade sua. Enquanto um dispositivo pareia,
  a página em que você o aprova mostra o que a pessoa aceitou, em que ponto
  está o pareamento e o tempo que resta ao código.
  Cada coisa também pode ficar *Recusada*: o app não pergunta, e o bridge não
  guarda nada dela, mesmo que um app envie. Recusar apaga o que já foi
  recebido, por isso a página pede confirmação.
- **Quem baixa o quê.** *Estatísticas* abre em *Downloads*: quanto saiu deste
  servidor, dia a dia; quais consoles baixaram mais; em que horas e em que
  dias; para quais redes e de quais fontes; e o que falta: os jogos pedidos,
  os que têm uma versão mais recente e os que os consoles têm e este servidor
  não. O servidor sabe por si só quanto cada console baixou. Quais jogos foram
  baixados só é contado nos consoles cuja pessoa aceitou compartilhar isso, e
  a página nunca diz qual console baixou qual jogo. O que cada console baixou
  e as horas ficam guardados por 90 dias; o resto, por 400.
- **Estatísticas.** *Estatísticas* conta os consoles cuja pessoa também
  aceitou isso: quais sistemas, modelos e apps eles têm, hoje e ao longo de um
  período (7, 30, 90 ou 365 dias, ou duas datas), comparado com o período anterior
  se você pedir. *Consoles* os mostra um a um, ordenados pela coluna que você
  escolher, se a pessoa também aceitou que fossem vistos; dos outros, a página
  só diz quantos são. *Jogos e homebrew* diz quantos consoles têm cada jogo e
  cada homebrew, e quantos têm uma versão mais antiga do que a mais recente: a
  deste servidor ou, para um jogo que ele não tem, a que o Atlas conhece.
  Também mostra, dia a dia, quantos consoles tinham algo desatualizado. Um
  homebrew só é comparado se este servidor o oferecer com o mesmo
  identificador. Os filtros restringem essas páginas: um modelo, uma versão do
  sistema ou de um app, um jogo instalado ou não, há quanto tempo um console
  deu notícias. Cada número de hoje abre os consoles que estão por trás. Um
  filtro avalia o que cada console disse por último, e um console que não
  disse nunca é escolhido; a página diz quantos são. As contagens dos dias
  passados não nomeiam ninguém, então não podem ser filtradas: com um filtro,
  os números são os de hoje, e o gráfico dos sistemas no período é desenhado a
  partir dos consoles que têm um histórico (mais abaixo), cada um desde o dia
  em que ele começa; a página diz quantos dos escolhidos são. Se não houver
  nenhum, uma frase ocupa o lugar do gráfico. *Jogos e homebrew* mostra apenas
  o dia de hoje com um filtro. O endereço de uma página contém o período, os
  filtros e a ordem, então você pode guardá-lo. Uma vez por dia, a ponte anota
  quantos consoles tinham o quê, por dia UTC e sem nenhum nome. Essas
  contagens ficam 400 dias, mesmo quando uma pessoa para ou apaga a própria
  telemetria, e a página dela diz isso. Em um grupo pequeno, ainda dá para
  adivinhar de quem é um console. Um dia que a ponte não contou aparece como
  uma lacuna, nunca como zero. Ficam em `statistics.sqlite3`, que o backup da
  ponte contém.
- **Tempo de jogo.** *Estatísticas › Tempo de jogo* soma o tempo jogado por
  semana, por jogo e por console, nos consoles cuja pessoa aceitou
  compartilhá-lo e que fosse contado. Um console não diz quem jogou, nem o dia
  nem a hora, então um período é feito de semanas inteiras, de segunda-feira a
  domingo: a última ou as 4 últimas terminadas, as 12 que um console envia (com
  a que está em andamento) ou as semanas entre duas que você escolher. Os
  consoles que têm um histórico são conhecidos desde mais longe: a página
  oferece então também as últimas 26 e 52 semanas, e as 12 últimas terminadas
  podem ser comparadas com as 12 anteriores. Uma semana que um console não
  cobre não é conhecida: fica de fora e aparece como uma lacuna se nenhum
  console a cobrir, nunca como zero. A página diz quantos consoles ficam de
  fora e por quê. A comparação com o período anterior é entre os mesmos
  consoles, os que cobrem os dois por inteiro. Os filtros são os das outras
  páginas, e só são nomeados os consoles cuja pessoa aceitou que fossem vistos.
  *Consoles* tem uma coluna com o tempo jogado nessas mesmas semanas. Nada mais
  é guardado: quando uma pessoa deixa de compartilhá-lo, ele some daqui na
  hora.
- **Desde uma versão.** Em cada página de *Estatísticas*, um período também pode
  começar quando uma versão chegou a este servidor: escolha entre os últimos 50
  jogos, atualizações ou homebrew. A data é o momento em que a ponte a viu
  chegar. Para o que já estava aqui, é a data do arquivo; para um homebrew, o
  dia em que foi publicado. A página diz qual. O tempo de jogo começa então na
  primeira semana inteira seguinte.
- **Downloads.** Um app pode pedir à pessoa mais um acordo: que seja lido o que
  o seu console baixou aqui. *Jogos e homebrew* tem então uma coluna *Baixado*,
  quantos consoles pegaram cada título durante o período, e um filtro escolhe os
  consoles que o baixaram, ou não, nos últimos dias, desde que chegou a versão
  mais recente ou entre dois momentos (UTC). Nada mais é guardado para isso: é a
  lista da página *Atividade* da pessoa. Um console sem esse acordo nunca é
  escolhido, seja qual for a pergunta. Antes de a ponte manter essa lista, ou
  depois que uma pessoa a apaga, não se sabe: a página informa isso, nunca
  "nenhum". Com `activity_days` em 0 ou as páginas das contas fechadas, nada
  disso é pedido nem lido.
- **Classificações.** Os apps podem mostrar a todas as contas quatro listas de
  jogos deste servidor: os mais jogados das últimas 4 semanas, os que estão em
  alta, os mais instalados e os mais baixados dessas mesmas 4 semanas. É mais um
  acordo, que o app pede no console: só é contado quem o deu, uma vez cada um.
  Uma lista dá uma ordem, nunca um nome, um número de contas nem um tempo. Um
  jogo precisa de 10 contas para entrar, e uma lista de pelo menos 3 jogos.
  *Configurações › Classificações* aceita 1, 3, 5, 10 ou qualquer número até
  1000. **Com 1 ou 2, qualquer um pode adivinhar quem joga o quê**: só para
  pessoas que se conhecem. Os apps dizem o número a cada pessoa antes que ela
  aceite. Se você o diminuir, todos são perguntados de novo e ninguém conta até
  responder; se o aumentar, ninguém é perguntado e as listas são recalculadas na
  hora. Caso contrário, são calculadas uma vez por semana, para que não se possa
  seguir ninguém de um dia para o outro; quem para sai delas na contagem
  seguinte. *Estatísticas › Classificações* mostra as listas como os apps as
  recebem, e um administrador pode remover um jogo ali. Vem ativado por padrão,
  mas nada é contado antes que as pessoas aceitem. Os jogos mais baixados são
  lidos da *Atividade* das contas, só para as pessoas que também aceitaram que
  seus downloads sejam lidos; conta o jogo, uma atualização ou um DLC. Essa
  lista precisa de 4 semanas inteiras: mantenha `activity_days` em 29 ou mais
  (30 por padrão). Ela é calculada em uma segunda-feira, por isso, após uma nova
  instalação ou uma mudança, pode chegar depois das outras; a página diz quando.
  Em `[telemetry]`: `rankings`, `rankings_accounts`, `rankings_kinds`
  (`most-played`, `rising`, `most-installed`, `most-downloaded`) e
  `rankings_without` (os jogos removidos).
- **Escrever aos consoles que escolher.** *Mensagens › Escrever aos consoles
  que escolher* parte dos mesmos filtros e depois escreve às contas dos
  consoles encontrados: os que têm um sistema antigo, os que não têm um jogo.
  Só são vistos os consoles cuja pessoa também aceitou esse uso, e a página diz
  quantos deixa de fora e por quê. Um console só é nomeado se a pessoa também
  aceitou que ele fosse visto. Cada conta recebe a mensagem uma única vez; ela
  diz que foi escolhida pelo que um console compartilha e leva a
  `/account/telemetry`, onde a pessoa interrompe isso. *Mensagens enviadas* a
  mostra junto com os anúncios. `messages = false` em `[telemetry]` desativa
  isso: os apps deixam de pedir.
- **Também os que vierem mais tarde.** Em vez de ser enviada uma só vez, uma
  mensagem assim pode continuar por 7, 30, 60 ou 90 dias: a ponte olha de novo
  os filtros sempre que um console dá notícias, e escreve às contas que passam
  a responder a eles. A página diz antes quantas a recebem na hora e quantas
  outras poderiam recebê-la mais tarde. Uma conta a recebe no máximo uma vez,
  não importa o que façam seus consoles. *Mensagens enviadas* mostra o que
  ainda continua e quantas contas alcançou, e o para a qualquer momento; o que
  foi enviado fica. No máximo 20 continuam ao mesmo tempo, e um filtro sobre
  uma mensagem só escolhe uma vez. Desativar as mensagens ou a telemetria para
  todas elas.
- **O que mudou desde então.** Os filtros são guardados com a mensagem, sem
  nenhum nome, até ela ser apagada (`sendings.sqlite3`, fora do backup).
  *Mensagens enviadas* diz então quantos desses consoles não respondem mais a
  eles, quantos ainda respondem e de quantos não se sabe: sem notícias desde a
  mensagem, ou que não compartilham mais. É o que mudou depois da mensagem, não
  a prova de que ela seja a causa. Funciona quer as pessoas compartilhem o que
  viram, quer não.
- **Velocidade dos downloads.** Um app também pode compartilhar a velocidade
  com que o console baixa daqui (`transfers`): em quatro semanas no máximo,
  quantos downloads de 200 MB ou mais, a velocidade deles, Wi-Fi ou cabo, o
  armazenamento e o que os atrasou. Nunca o jogo nem o dia. *Atividade › Rede*
  diz então se são os consoles, o local deles ou este servidor que atrasam a
  maioria, e o que ajuda; com menos de três respostas, não conclui nada. A
  pessoa vê o mesmo na página dela. A página mostra também a evolução semana a
  semana: a ponte guarda por 400 dias o número de consoles por causa, sem nomes
  e só a partir de três consoles.
- **Configurações.** `[telemetry]` contém `enabled`, `sections` (`system`,
  `apps`, `homebrew`, `play`, `transfers`: a ponte não pede mais nada, e uma
  parte retirada é apagada para todos os consoles) e `days` (180 por padrão, de
  30 a 366: o que um console enviou é apagado depois desse prazo, contado do
  último envio).
- **O histórico de um console.** Uma pessoa também pode escolher, no app, que
  o histórico do seu console seja guardado: cada mudança do sistema, dos jogos
  e do homebrew, com o dia em que este servidor soube dela, e o tempo de jogo
  por semana além das 12 semanas que um app envia. Você o vê na página do
  console, e a pessoa em `/account/telemetry`. `history = false` deixa de
  oferecê-lo e apaga todos os históricos. `history_days` é a duração: 365 por
  padrão, de 90 a 730, ou `0` sem expiração; nesse caso, um console em
  silêncio também não é apagado após `days`. Uma duração menor apaga na hora;
  uma maior espera que cada pessoa a aceite. Desativar a telemetria também
  apaga os históricos.
- **Desativar.** Com `enabled = false`, nada é pedido aos consoles e nada de
  novo é aceito. O que estava guardado não é mais mostrado a você; os donos
  ainda podem apagar, e um administrador pode apagar tudo em *Configurações › Telemetria*.
- **Apagar e backup.** Revogar ou desconectar um dispositivo apaga o que ele
  enviou, e excluir uma conta apaga tudo o que é dela. Fica em
  `telemetry.sqlite3`, que o backup da ponte não contém.
- **Se o seu servidor é aberto a pessoas que você não conhece,** você é
  responsável pelo que ele guarda sobre elas, e a lei pode dar direitos a elas
  (a LGPD, no Brasil). Diga quem administra o servidor, por que você lê esses
  dados e por quanto tempo os guarda, e peça apenas as partes que usa.

## 7. Monitoramento

- `/healthz` devolve o pior resultado das verificações de integridade, para um
  balanceador de carga ou uma verificação de contêiner.
- `/metrics` (texto Prometheus) só responde se `metrics = true`, e apenas a
  endereços da rede local, seja qual for o valor de `admin_lan_only`.
- *Atividade › Rede* diz o que trava os downloads: uma loja, o disco, a ponte,
  sua conexão ou os consoles ([mais](network.md), em inglês). As medições ficam
  em `network.sqlite3`: 48 horas por console, depois apenas somas, nunca um jogo
  nem um endereço completo. O backup não as contém. Os nomes das suas
  redes, como *Club* para `192.168.20.0/24`, ficam em *Configurações › Redes*.
- Os consoles que baixam dividem a velocidade de forma justa, sem nenhuma
  configuração, seja qual for o número de conexões que cada um abre.
  *Configurações › Limites* limita-a para todos, em certos horários, para um
  local, uma conta ou um console, e para o que é lido nas lojas
  ([mais](network.md#sharing-the-speed), em inglês).
- Quando muitos consoles enchem a linha, aqueles cujo aplicativo sabe esperar
  baixam em turnos em vez de irem todos devagar: alguns baixam bem, os outros
  sabem o seu lugar na fila ([mais](queue.md), em inglês). *Atividade › Fila de
  espera* mostra quem baixa e quem espera, e permite mudar a ordem ou dar um
  passe rápido.
- `lantern-bridge status` mostra o progresso do cálculo dos hashes e o estado das
  fontes de dentro do contêiner: `docker exec bridge lantern-bridge status`.
- *Diagnóstico* (administrador) gera um texto para colar em um pedido de suporte,
  sem senha, token ou caminho, a menos que você marque a caixa. Leia antes de
  compartilhar.

### Quando há consoles esperando

A [fila de espera](queue.md) (em inglês) não precisa de nenhuma configuração, e
não existe enquanto a ponte tiver lugar. Quando disserem que esperam muito:

- Veja primeiro *Atividade › Rede*. Se for uma loja ou o disco segurando os
  downloads, não é a fila que se deve mudar.
- Informe em *Configurações › Velocidade e disco* o que sua conexão consegue
  enviar (`line_mbps`): assim a ponte sabe melhor quando fazer esperar.
- *Configurações › Fila de espera* diz quantos consoles ela atende ao mesmo
  tempo. Uma velocidade mínima menor deixa entrar mais, cada um mais devagar;
  uma vez mais curta faz a fila andar quando há downloads muito grandes.
- Para quem não pode esperar, dê um passe rápido em *Atividade › Fila de espera*.
- Uma [manutenção](administration.md) congela a fila: ninguém perde o lugar.
- No Home Assistant, a próxima versão da integração Boréale conta os consoles em
  espera, depois que você informa o endereço da ponte e um token. Não cita
  nenhum.

### Notificações no celular ou no computador

- **Onde.** *Minhas notificações*, sob o seu nome na administração, e a aba
  *Notificações* de `/account` para as pessoas que você hospeda. Cada uma escolhe
  o que lhe é comunicado, e se chega aos seus dispositivos ou fica nessa página.
  Nada está ativo até que a pessoa ative.
- **O que pode ser comunicado.** Às pessoas: uma mensagem, a resposta a um
  pedido, jogos novos, um novo dispositivo ou navegador na conta. Aos
  administradores, conforme a função: uma fonte fora do ar ou de volta, um disco
  que enche, um backup que falhou, um índice danificado, logins bloqueados, um
  novo login, um dispositivo para parear, mensagens, pedidos, conversões, uma
  versão mais recente da ponte. O texto na tela não nomeia ninguém nem nenhum
  jogo; os nomes ficam na página, por 30 dias. A resposta a um pedido também
  pode chegar aos consoles, como uma mensagem silenciosa no app Lantern.
- **É preciso HTTPS.** Os navegadores só aceitam notificações de um endereço
  `https://` com um certificado em que confiam. Em `http://` ou em um endereço IP,
  a página diz isso em vez de mostrar um botão que falha.
- **iPhone e iPad.** iOS 16.4 ou posterior, e só pela Tela de Início: no Safari,
  *Compartilhar*, depois *Adicionar à Tela de Início*; então abra a ponte pelo
  ícone e ative as notificações ali. A página mostra estes passos.
- **Horas de silêncio.** O que acontece nesse período espera e chega em uma única
  notificação; o que é urgente pode passar.
- **Por e-mail.** Com o e-mail configurado e o endereço confirmado, as pessoas
  que você hospeda também podem receber por e-mail as mensagens, as respostas e
  os jogos novos, na hora ou em um resumo diário ou semanal. Cada e-mail tem um
  link que interrompe os envios. As configurações do e-mail limitam quantos saem
  por dia. Um endereço que recusa uma mensagem, ou cujo destinatário marca uma
  como spam, não recebe mais nenhuma até a pessoa confirmá-lo de novo ou você
  permitir na página de acesso da conta.
  Quando escrever a todos ou a consoles escolhidos, marque *Também por e-mail*:
  quem escolheu as mensagens na hora recebe então o texto. A página diz antes
  quantos são e quantos dias leva; *Mensagens enviadas* mostra em que ponto está
  o envio e o interrompe.
- **Quando algo dá errado.** Um administrador é avisado uma vez quando um
  problema começa e outra quando termina: na hora para um disco quase cheio, um
  backup que falhou ou um índice danificado, depois de dez minutos para uma
  fonte que não responde. Uma falha breve não avisa ninguém. Para receber por
  e-mail, cada administrador informa um endereço em *Minha conta › Alertas por
  e-mail e RSS* e digita o código recebido: o que é urgente chega então na hora,
  o resto em um resumo diário, e *Alertas da ponte* muda os dois. Quando é o
  e-mail que não funciona, os dispositivos são avisados.
- **O que sai da ponte.** A notificação passa, criptografada, pelo serviço de envio
  do navegador (Google, Mozilla, Apple ou Microsoft): a ponte precisa alcançá-lo
  pela Internet. Os dispositivos ficam em `push.sqlite3`, as escolhas em
  `notices.sqlite3`, a chave que sela os dispositivos em `seal.key`. Nada disso
  está no backup: depois de uma restauração em outra máquina, cada pessoa ativa as
  notificações de novo.

## 8. Quando algo dá errado

| O que você vê | Primeira coisa a verificar |
|---|---|
| As páginas não abrem | `/healthz`, depois o log do contêiner; a porta em `ports:` e o destino do proxy |
| Os clientes não encontram a ponte | A seção sobre o anúncio acima: digite o endereço primeiro |
| Um dispositivo não consegue parear | O convite expirou ou já foi todo usado; crie um novo com `invite` |
| Falta um título | A fonte dele em *Fontes*, depois `rehash --title <id>` |
| Uma fonte está vermelha | Seção 4: a própria fonte, depois o login ou a montagem |
| O índice está danificado | Seção 3: guarde o arquivo `.corrupt-*` e reinicie |
| As páginas dizem "proibido" vindo de fora | `admin_lan_only`, `admin_allow` e `trusted_proxies` |
| Aviso de pouco espaço em disco | Libere o volume de estado, ou aumente `low_disk_mb` só de propósito |

Ao relatar um problema, use *Diagnóstico* e deixe de fora o que não quiser
compartilhar. Problemas de segurança vão para o canal privado de relato descrito
em [SECURITY.md](../SECURITY.md), não para uma issue pública.
