# 运维网桥

本页面向负责让网桥持续运行的人：加固安装、容器、备份与恢复、索引、停止响应的来源、
更新、管理页面的访问，以及出问题时首先要检查的内容。README 说明每个页面的功能；
本页说明如何让网桥平稳运行、不出意外。设置位于配置文件夹（容器内为 `/config`）中的
`config.toml`。下面的每个示例都是加固后的默认配置：只有在确有需要时才放宽。

目前尚未发布任何版本。网桥可用开发镜像 `ghcr.io/boreale-labs/lantern-bridge:dev` 运行（它随每次更改更新，可能出现故障），也可从代码检出目录运行（见 README）。

*以英文版 [operations.md](operations.md) 为准。*

## 1. 加固安装

- **以非特权用户运行。** 镜像以 uid 和 gid `10001` 运行。配置文件夹必须可由该用户
  写入，其他位置都不需要写权限：
  ```sh
  mkdir -p config && sudo chown 10001:10001 config && chmod 0700 config
  ```
- **以只读方式挂载媒体库。** 只读取的文件夹保持 `:ro`；哈希值就地计算。只有当你希望
  页面删除或转换文件时，才将文件夹开放修改（`writable = true`）。
- **锁定容器。** 网桥除 `/config` 外不在任何地方写入：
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
- **默认保持私有。** 保留 `public = false`（默认值）：这样每个媒体库路由都需要已配对
  的设备。使用 `docker exec <container> lantern-bridge invite` 配对设备，并在页面上
  批准。`public = true` 仅适用于你信任的网络。
- **在前端放置 HTTPS。** 通过终结 TLS 的反向代理提供页面和媒体库。然后在
  `config.toml` 中设置：
  ```toml
  trusted_proxies = ["172.17.0.0/16"]   # the addresses the proxy connects from
  admin_hosts = ["bridge.example.org"]  # the name the proxy forwards
  announce_port = 443                   # the port clients use (the proxy's)
  ```
  在信任代理之前，先在网桥日志中确认代理的实际地址。只有 `trusted_proxies` 中的地址
  可以设置 `X-Forwarded-For` 或 `X-Forwarded-Proto`；让网桥只能通过代理访问，并让
  代理剥除客户端发来的这些请求头。
- **收紧管理页面。** `admin_lan_only = true`（默认值）将其限制为私有地址。添加
  `admin_allow = ["192.168.1.0/24"]` 来指定你使用的网络。Docker 的用户态代理可能让
  所有请求看起来都来自网关，使 `admin_allow` 起不到任何保护作用；这时密码就是防线，
  因此请使用强密码。
- **将机密保存在环境变量中。** 密码、令牌或客户端密钥从设置中指定的变量读取
  （`password_env`、`secret_env`），绝不写入 `config.toml`。使用
  `docker run --env-file` 或编排工具的机密存储传入这些变量，并确保该文件不进入备份，
  也不进入 Git。
- **不用的功能保持关闭。** 指标（`metrics = false`）、广播（`announce`）、更新检查
  （`update_check`）和 Atlas（`atlas`）均可配置。Atlas 默认开启，每天向
  `raw.githubusercontent.com` 发送一次 `GET` 请求；如果网桥不得联系你的来源以外的
  任何地方，请设置 `atlas = false`。

### Docker 之后的服务广播

网桥通过组播 DNS（`_lantern._tcp`）广播自身，并在端口 47115 上响应 UDP 数据报。
Docker 默认的 bridge 网络会将两者都限制在容器内部，因此局域网中的客户端找不到它。
有两种解决办法：

1. **手动输入地址。** 广播开或关都可以，把 `https://bridge.example.org` 告诉客户端
   即可。这是加固的做法：无需在局域网上发布任何内容。
2. **通过宿主机的 Avahi 发布。** 让网桥保持在默认网络上，由宿主机广播该服务。创建
   `/etc/avahi/services/lantern.service`：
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
   用网桥广播的值填写三个 TXT 值（先以 `network_mode: host` 启动一次，再在局域网中
   另一台机器上运行 `avahi-browse -rt _lantern._tcp` 并复制结果），然后执行
   `systemctl restart avahi-daemon`。该文件是静态的：如果网桥的 uid 发生变化，需要
   更新它。在依赖它之前，先用 `avahi-browse` 检查结果。

不要仅仅为了广播而让网桥本身使用 `network_mode: host`：这会取消上述锁定措施所依赖的
网络隔离。

## 2. 备份与恢复

备份设置、索引（含已计算的哈希值）和活动历史。配对信息不在备份中，因此恢复后设备需要
重新配对。
在页面中选择的徽标会随设置一起备份。

- **从页面操作：** *设置 › 备份* 下载一个 zip 文件（需要所有者角色）。
- **在网桥运行时从命令行操作。** 归档文件会生成在配置文件夹中（宿主机上的
  `./config`），请立即将其移到别处。其中不含任何机密：密码保留在环境变量中。
  ```sh
  docker exec bridge lantern-bridge backup -o /config/backup-$(date +%F).zip
  mv config/backup-*.zip /srv/backups/
  ```
- **设置定时备份**，在 `config.toml` 中或在 *设置 › 定时备份* 中设置。默认关闭，因为
  它会写入磁盘：
  ```toml
  [backup]
  enabled = true
  every = "daily"       # or "weekly" (Mondays)
  hour = 3              # local time of the machine, 0 to 23
  keep = 7              # archives kept, 1 to 365
  directory = "backups" # optional; relative to the settings' folder (/config in the container)
  ```
  到点时，网桥写入 `lantern-bridge-backup-YYYYMMDD-HHMMSS.zip`（先写为隐藏的
  `.partial` 文件），并像恢复时那样回读校验：清单与 `schema`、设置、zip 完整性，以及
  对每个数据库执行 `PRAGMA integrity_check`。只有完好的归档会被保留，并且只有在此之后
  才删除超出 `keep` 数量的最旧归档；文件夹中的其他内容不会被改动。如果到点时网桥处于
  关闭状态，它会在启动时补做错过的备份。失败的备份会在一小时后重试，并表现为事件日志
  中的一行 `backup_failed`、`/healthz` 中的 `backup` 警告以及概览中的一个条目。在容器
  中，归档位于宿主机的 `./config/backups`：请将它们复制到本机之外（例如用 cron 任务
  将它们移到 `/srv/backups`）。
- **恢复：** 停止网桥，然后将归档恢复到配置卷：
  ```sh
  docker stop bridge
  docker run --rm -v ./config:/config lantern-bridge restore /config/backup-2026-12-20.zip
  docker start bridge
  ```
  恢复操作会拒绝 schema 版本更新的归档。它将被替换的内容以
  `<name>.before-restore` 保存在各文件旁边：确认网桥运行正常后，从 `/config` 中删除
  这些文件。
- **测试恢复**，每季度至少在另一个文件夹上做一次：恢复到一个空的 `config` 文件夹，
  在那里启动网桥，并检查媒体库和设置。从未恢复过的备份是否可用只能靠猜。

## 3. 索引完整性

索引（`index.sqlite3`）保存哈希值；大型媒体库重新计算哈希需要数小时。网桥在启动时
检查一次，之后每天检查一次，使用 SQLite 的 `quick_check` 以及各行数据必须遵守的规则。

- **启动时发现文件损坏**，会将其另存为 `index.sqlite3.corrupt-<date>` 并从来源重建。
  不会丢失任何内容，但下一次扫描会重新计算哈希值。将 `.corrupt-*` 文件保留几天以备
  需要，然后删除。
- **运行中发现损坏**会使健康检查失败（`/healthz` 和概览会显示）。停止网桥，备份配置
  文件夹，然后重新启动：启动检查会将损坏的文件另行存放。
- 任何恢复或重建之后，`lantern-bridge status` 显示哈希计算进度，
  `lantern-bridge rehash` 重新计算哈希值，可针对所有游戏或单个游戏
  （`rehash --title <id>`）。

## 4. 停止响应的来源

每次扫描都会检查来源：文件夹必须存在，商店必须返回其列表（大约每五分钟读取一次），
AeroFoil 必须接受其登录。停止响应的来源会在四个地方显示，因此你无需一直盯着页面：

- 概览和菜单圆点（红色表示故障，琥珀色表示值得查看）；
- 健康检查（`/healthz` 和 `lantern-bridge status`）；
- 通知（如果你在 *设置* 中设置了地址（`notify`））：来源停止响应时发送一条简短文本，
  恢复时再发送一条；
- MQTT（如已配置）：`problems` 主题统计状态不佳的检查项数量，`state` 列出每个来源
  在线或离线。

处理方法：先检查来源本身（磁盘已挂载、商店能从网桥所在主机访问、AeroFoil 登录仍然
有效），然后在 *来源* 中查看该来源条目的最后一次错误。不再使用的来源可以在那里删除。

状态卷的可用空间也会检查：低于 `low_disk_mb`（默认 500 MiB）时健康检查发出警告，
低于 20 MiB 时判定失败。装满游戏的文件夹不算故障；其剩余空间只作显示，不作评判。

### 使用自签名证书的商店

如果桥接器所知的证书颁发机构都不为某个 `https://` 商店的证书担保（家中的 Ownfoil 常常如此），桥接器就不会读取该商店，也不会向它发送任何内容，包括登录信息。这时 *来源* 会显示商店密钥的指纹和三个选项：

- **本次信任**：桥接器在重启之前接受此密钥。
- **固定此密钥**：桥接器始终接受它（配置中的 `pin_spki`）。
- **拒绝**：桥接器不向该商店发送任何内容，也不再询问（`refuse_spki`）。在你做出选择之前，同样不会发送任何内容。

如果有人处在桥接器与商店之间，看起来会完全一样：接受之前请先比对指纹。在商店所在的机器上，用这条命令显示指纹：

```sh
openssl x509 -in cert.pem -noout -pubkey | openssl pkey -pubin -outform der | openssl sha256
```

接受某个密钥后，桥接器只接受这一个。如果商店出示了另一个密钥，桥接器会停止读取并再次询问你；使用同一密钥续期的证书仍会被接受。每个选择都可以在同一页面更改。证书已被认可的商店照常工作，无需做任何决定。这些规则是桥接器自己的，Lantern 规范并未涉及。

### RomM 服务器

如果网桥能以只读方式挂载 RomM 的媒体库，
请将其中的 `roms/switch` 添加为文件夹：这样最快，
而且 RomM 关闭时也能使用。否则请添加 RomM 本身（5.3 或更高版本）：

1. 在 RomM 中为网桥创建一个不带管理员角色的用户，并为其创建只有两项权限的 API 令牌：
   `roms.read` 和 `platforms.read`。
2. 把令牌放入网桥的一个环境变量，并在 *来源* 中填写该变量的名称（`token_env`）。
   令牌本身不会写入配置，也不会写入任何日志。

首次读取时，整个 Switch 媒体库会以 `remote_rate` 的速度经过网桥一次，
以计算哈希值，RomM 会在自己的日志中把每个文件记为一次下载。RomM 关闭时，
其他来源照常工作，等它恢复后即可再次下载其中的游戏。分卷的安装包、
压缩文件和自制软件不包括在内：*已忽略的文件* 会逐一说明原因。
网桥读取 `.nup` 的文件头后，会像提供文件夹中的 `.nup` 一样提供它。

名称中没有标题 id 的游戏会通过其安装包的文件头识别，网桥只需几次很小的请求即可读取（RomM 会把每次请求记为一次下载）。这适用于任何商店，且不需要密钥。卡带转储（XCI）和没有 ticket 的安装包通常无法说明是哪款游戏：请在名称中加入 `[标题 id]`。或者，以管理员身份在*媒体库 › 已忽略的文件*中点击*选择游戏*：按名称搜索或输入其 id，并指明该文件是游戏、更新还是 DLC。文件不会改动。该选择在您移除它或文件被替换之前一直有效；如果文件自己表明是另一款游戏，则不会使用该选择。它包含在备份中。

网桥还会采用您在 RomM 中为每个游戏选择的内容：名称、简介、类型、发行商、日期、封面、截图和年龄分级。这些内容优先于 Atlas 的信息；当多个来源描述同一个游戏时，每个字段取自*来源*顺序中第一个提供它的来源。RomM 仅从文件名读出的名称不会采用；只有 RomM 指明评级机构时，年龄分级才有效。图片经由网桥提供，令牌绝不会传到主机或手机。

如果 RomM 的文件夹已经是来源，请同时添加 RomM 并勾选*仅获取资料卡和封面*（`files = false`）：文件从磁盘读取，只向 RomM 请求资料卡。以后可用*来源*中的按钮切换。

## 5. 更新

目前尚未发布任何版本，因此更新就是获取更新的开发镜像：

1. 备份（第 2 节）。
2. 下载：`docker compose pull`。
3. 重启：`docker compose up -d`。

`dev` 会随每次更改移动。若要自行决定何时更新，或在出现故障时回退，请指定某个提交的镜像 `ghcr.io/boreale-labs/lantern-bridge:sha-<commit>`（前七个字符）；它会保留 30 天。如果从检出目录运行，请改为执行 `git pull && git submodule update --init --recursive`，然后重启。

在页面上保存的设置无需重启即可生效。只有服务器监听的地址和端口（`--host`、`--port`）
需要重启。更新之前，保留一份可以恢复的备份：恢复操作会拒绝 schema 版本更新的归档，
因此降级意味着要恢复由旧版本生成的归档。

网桥每天向 GitHub 查询一次是否有新版本，并在概览中提示（`update_check = false` 可
关闭）。它不会下载任何内容。

## 6. 管理页面的访问

首次启动会在日志中写入一个一次性的**设置代码**（查找 `setup code`）。将它与所有者的
名称和一个强密码一起输入。`/admin/start` 会引导空网桥完成第一个来源、第一次读取和
第一次配对。之后：

- **角色。** 只读可查看概览、媒体库和活动；经理增加事件日志、设备和账户；管理员增加
  来源、设置、日志和开发者页面；所有者增加操作员、备份以及设置的导出和导入。为每个人
  分配其所需的最低角色，并删除不再使用的操作员。
- **会话。** *管理 › 会话* 列出谁已登录以及从何处登录。结束你不认识的会话；会话在
  空闲 30 分钟后自动结束（最长 8 小时）。
- **登录限制。** 同一地址五分钟内输错五次密码，或同一名称十五分钟内输错三十次，会在
  一段时间内阻止后续尝试；事件日志记录该阻止，但不记录地址。
- **通过身份提供方登录。** 使用认证代理时，设置 `[sign_in.proxy]` 和
  `trusted_proxies`（缺少后者时该模式拒绝启动）。使用 OpenID Connect 时，在
  `[sign_in.oidc]` 中设置 `issuer`、`client_id`、`secret_env` 和 `public_url`；
  提供方的重定向地址为 `<public_url>/admin/login/oidc/callback`。在
  `[sign_in.roles]` 中将提供方的群组映射到角色，当所有人都从外部登录后，设置
  `local = false`，这样就不再提供密码表单。
- **事件日志**记录变更（谁、做了什么、何时），不含路径或机密。需要保存时，从页面导出
  （`/admin/events/export`）。

### 账户自己的页面

- **把账户交给本人。** 在账户页面上，*创建链接* 会给出一个七天内只能使用一次的链接。本人在那里设置密码，或通过您的 OpenID Connect 提供方登录。在 `/account`，他们可以查看自己的设备和活动，并在账户权限范围内自行批准新设备。他们永远无法进入 `/admin/`。
- **使用浏览器认可的证书。** 无论是否设置 `admin_lan_only`，只要资料库能响应的地方，这些页面就会响应，并拒绝来自其他机器的 `http://`。请给代理配置公共证书颁发机构的证书；对于只有您的网络能访问的服务器，可以用该机构的 DNS 验证获取证书，无需开放端口。浏览器发出警告后，任何人都不应输入密码：请由您批准设备，或提供邀请码。
- **提供方。** 使用 OpenID Connect 时，请把 `<public_url>/account/login/oidc/callback` 也登记为重定向地址。
- **活动。** `[account_pages]` 包含 `activity_days`（默认 30，范围 0 到 90；0 表示什么都不保留）和 `enabled`（`false` 会关闭这些页面）。对于每次下载，列表还包含版本以及每个版本最近一次下载的时间，页面上会说明这一点。管理页面不显示这份列表，但它保存在您可以打开的 `diary.sqlite3` 中：请告知使用服务器的人。
- **自己数据的副本。** 用户页面上的 *下载副本* 会把网桥保存的有关该账户的全部内容放进一个 ZIP 文件：设备、活动、消息、请求、存档备份和应用备份。其中不含密码或代码，也不出现任何操作员的名字。其中包含每台设备最近的网络地址，共用该账户的所有人都可以下载。
- **在游戏机上。** 请求 `account` 权限的 Lantern 应用会显示同样的账户、设备和活动，并可以清除活动。“完整”和“儿童”包含此权限，“访客”不包含。在应用请求此权限之前配对的设备需要重新配对。任何设备都可以自行退出登录：它在服务器上的访问权限也随之结束。
- **备份。** 备份既不包含密码（`people.json`），也不包含活动。恢复之后，请重新提供链接。

### 消息

- **说明。** 用户从自己的 Lantern 应用或 `/account` 给您写消息，您在 *消息* 中回复。您也可以向所有账户发布公告。只有管理员和所有者能阅读这些对话；经理和只读操作员不能。每个账户只能看到自己的对话。
- **谁可以写。** 使用 *完整* 或 *儿童* 预设新建的账户。在消息功能出现之前创建的账户没有此权限，直到您在 *消息* 中勾选它；之后其设备必须重新配对：已配对的设备绝不会自动获得权限。之前创建的邀请保持原有权限。
- **通知。** 事件日志、通知和 MQTT 只说明谁从哪台设备写了消息，绝不包含正文。
- **限制。** `[messages]` 包含 `enabled`（`false` 为关闭）、`days`（默认 90，1 到 365：到期后删除消息）、`kept`（每个对话 500 条），以及单个账户可写数量的 `per_minute`（10）和 `per_day`（100）。
- **删除与备份。** 删除账户会删除其消息。备份不包含任何消息（`messages.sqlite3`、`messages-handled.json`）：在新机器上恢复后，对话会丢失。

### 应用备份

- **这是什么。** 主机上的应用（支持 Lantern 的 homebrew）可以在这里保存自身数据的备份：它的设置和记录的内容。应用会先在主机上加密，所用的密钥网桥从来没有。*应用备份* 只显示谁保存了多少份、大小和最近一份的日期，绝不显示内容。每个人在 `/account/app-backups` 查看和清除自己的备份。
- **谁可以使用。** 使用 *完整* 或 *儿童* 预设新建的账户。之前创建的账户在您于 *应用备份* 中勾选之前没有此权限，之后其设备需要重新配对。在主机上，用户还需要在应用中开启备份。在带来此功能的更新之后，概览会一直提示，直到您点击 *知道了*。
- **限制。** `[app_backups]` 包含 `size_mib`（8，单个备份的上限）、`kept`（每台主机每个应用 10 份，最旧的会被删除）、`device_mib`（每台主机 128），以及每个账户的 `account_mib`（256）和 `account_kept`（200）。超出后，新的备份会被拒绝，直到清除一些为止。
- **关闭。** 设为 `enabled = false` 后不再接受新的备份。已保存的仍可由其所有者取回和清除；全部清除后，应用将不再看到此功能。
- **清除与备份。** 删除账户会清除其应用备份。您也可以在账户页面一次全部清除：账户及其设备会保留。已消失的账户留下的备份（例如恢复之后）仍会列在 *应用备份* 中，您可以在那里清除。它们位于网桥其他文件旁边的 `app-backups` 文件夹中，网桥自身的备份不包含它们：如果希望在新机器上恢复后仍有这些备份，请停止网桥并自行复制该文件夹。丢失密钥的人谁也帮不了：只有其应用拥有密钥。

## 7. 监控

- `/healthz` 返回各项健康检查中最差的结果，供负载均衡器或容器检查使用。
- `/metrics`（Prometheus 文本）仅在 `metrics = true` 时响应，且只响应本地网络地址，
  无论 `admin_lan_only` 如何设置。
- `lantern-bridge status` 在容器内打印哈希计算进度和各来源的状态：
  `docker exec bridge lantern-bridge status`。
- *诊断*（管理员）生成一段可粘贴到支持请求中的文本，除非勾选复选框，否则不含密码、
  令牌或路径。分享前请先阅读。

## 8. 出现问题时

| 现象 | 首先检查 |
|---|---|
| 页面打不开 | `/healthz`，然后是容器日志；`ports:` 中的端口和代理的目标 |
| 客户端找不到网桥 | 上面的服务广播一节：先手动输入地址 |
| 设备无法配对 | 邀请已过期或已用完；用 `invite` 创建新邀请 |
| 缺少某个游戏 | *来源* 中对应的来源，然后执行 `rehash --title <id>` |
| 来源显示红色 | 第 4 节：先查来源本身，再查其登录或挂载 |
| 索引损坏 | 第 3 节：保留 `.corrupt-*` 文件，重启 |
| 从外部访问页面显示“禁止访问” | `admin_lan_only`、`admin_allow` 和 `trusted_proxies` |
| 磁盘空间不足警告 | 释放状态卷空间，或仅在确有需要时调整 `low_disk_mb` |

报告问题时，使用 *诊断*，并删去你不想分享的内容。安全问题请通过
[SECURITY.md](../SECURITY.md) 中的私密报告渠道提交，不要发到公开的 issue。
