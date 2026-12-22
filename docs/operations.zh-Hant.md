# 維運橋接器

本頁寫給負責讓橋接器持續運作的人：強化安裝、容器、備份與還原、索引、停止回應的來源、
更新、管理頁面的存取，以及出問題時要先檢查的項目。README 說明每個頁面的功能；本頁
說明如何讓橋接器穩定運作、不出意外。設定位於組態資料夾（容器內為 `/config`）中的
`config.toml`。以下每個範例都是強化後的預設值：只有在確實需要時才放寬。

目前尚未發行任何版本。橋接器可用開發映像檔 `ghcr.io/boreale-labs/lantern-bridge:dev` 執行（它隨每次變更更新，可能發生故障），也可從原始碼簽出目錄執行（見 README）。

*以英文版 [operations.md](operations.md) 為準。*

## 1. 強化安裝

- **以非特權使用者執行。** 映像檔以 uid 與 gid `10001` 執行。組態資料夾必須可由該
  使用者寫入，其他地方都不需要寫入權限：
  ```sh
  mkdir -p config && sudo chown 10001:10001 config && chmod 0700 config
  ```
- **以唯讀方式掛載媒體庫。** 只讀取的資料夾維持 `:ro`；雜湊值就地計算。只有當你希望
  頁面刪除或轉換檔案時，才開放資料夾修改（`writable = true`）。
- **鎖定容器。** 橋接器除了 `/config` 之外不寫入任何地方：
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
- **預設保持私有。** 保留 `public = false`（預設值）：如此每個媒體庫路由都需要已配對
  的裝置。使用 `docker exec <container> lantern-bridge invite` 配對裝置，並在頁面上
  核准。`public = true` 僅適用於你信任的網路。
- **在前端加上 HTTPS。** 透過終結 TLS 的反向代理提供頁面與媒體庫。接著在
  `config.toml` 中設定：
  ```toml
  trusted_proxies = ["172.17.0.0/16"]   # the addresses the proxy connects from
  admin_hosts = ["bridge.example.org"]  # the name the proxy forwards
  announce_port = 443                   # the port clients use (the proxy's)
  ```
  在信任代理之前，先從橋接器的記錄檔確認代理的實際位址。只有 `trusted_proxies` 中的
  位址可以設定 `X-Forwarded-For` 或 `X-Forwarded-Proto`；讓橋接器只能透過代理連線，
  並讓代理移除用戶端送來的這些標頭。
- **收緊管理頁面。** `admin_lan_only = true`（預設值）將其限制於私有位址。加入
  `admin_allow = ["192.168.1.0/24"]` 指定你使用的網路。Docker 的使用者空間代理可能讓
  所有請求看起來都來自閘道，使 `admin_allow` 完全起不了保護作用；此時密碼就是防線，
  因此請使用高強度密碼。
- **將機密保存在環境變數中。** 密碼、權杖或用戶端密鑰從設定中指定的變數讀取
  （`password_env`、`secret_env`），絕不寫入 `config.toml`。使用
  `docker run --env-file` 或編排工具的機密儲存區傳入這些變數，並讓該檔案不進入備份，
  也不進入 Git。
- **用不到的功能保持關閉。** 指標（`metrics = false`）、廣播（`announce`）、更新檢查
  （`update_check`）與 Atlas（`atlas`）皆可設定。Atlas 預設啟用，每天向
  `raw.githubusercontent.com` 送出一次 `GET` 請求；若橋接器不得聯繫你的來源以外的
  任何對象，請設定 `atlas = false`。

### Docker 後方的服務廣播

橋接器透過多點傳播 DNS（`_lantern._tcp`）廣播自己，並在連接埠 47115 回應 UDP 資料
封包。Docker 預設的 bridge 網路會將兩者都侷限在容器內，因此區域網路上的用戶端找不到
它。有兩種解決方法：

1. **手動輸入位址。** 廣播開或關皆可，將 `https://bridge.example.org` 告訴用戶端即可。
   這是強化的做法：不必在區域網路上發佈任何東西。
2. **由主機的 Avahi 發佈。** 讓橋接器留在預設網路，由主機廣播服務。建立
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
   以橋接器廣播的值填入三個 TXT 值（先以 `network_mode: host` 啟動一次，再從區域網路
   上另一台機器執行 `avahi-browse -rt _lantern._tcp` 並複製結果），然後執行
   `systemctl restart avahi-daemon`。此檔案是靜態的：若橋接器的 uid 改變，需要更新它。
   在依賴它之前，先用 `avahi-browse` 檢查結果。

不要只為了廣播而讓橋接器本身使用 `network_mode: host`：這會移除上述鎖定措施所仰賴的
網路隔離。

## 2. 備份與還原

備份設定、索引（含已計算的雜湊值）與活動紀錄。配對資訊不在備份中，因此還原後裝置需要
重新配對。
在頁面中選擇的標誌會隨設定一起備份。

- **從頁面操作：** *設定 › 備份* 下載一個 zip 檔（需要擁有者角色）。
- **在橋接器執行時從命令列操作。** 封存檔會產生在組態資料夾（主機上的 `./config`），
  請立即移到別處。其中不含任何機密：密碼留在環境變數中。
  ```sh
  docker exec bridge lantern-bridge backup -o /config/backup-$(date +%F).zip
  mv config/backup-*.zip /srv/backups/
  ```
- **排定備份**，可在 `config.toml` 或 *設定 › 排程備份* 中設定。預設關閉，因為它會
  寫入磁碟：
  ```toml
  [backup]
  enabled = true
  every = "daily"       # or "weekly" (Mondays)
  hour = 3              # local time of the machine, 0 to 23
  keep = 7              # archives kept, 1 to 365
  directory = "backups" # optional; relative to the settings' folder (/config in the container)
  ```
  到了指定時刻，橋接器寫入 `lantern-bridge-backup-YYYYMMDD-HHMMSS.zip`（先寫成隱藏的
  `.partial` 檔），再像還原時那樣讀回驗證：資訊清單與 `schema`、設定、zip 完整性，
  以及對每個資料庫執行 `PRAGMA integrity_check`。只有完好的封存檔會保留，而且在此
  之後才刪除超出 `keep` 數量的最舊封存檔；資料夾中的其他內容不會被更動。若到了時刻時
  橋接器處於關閉狀態，它會在啟動時補做錯過的備份。失敗的備份會在一小時後重試，並顯示
  為事件紀錄中的一行 `backup_failed`、`/healthz` 中的 `backup` 警告，以及總覽中的一個
  項目。使用容器時，封存檔位於主機的 `./config/backups`：請將它們複製到本機以外
  （例如用 cron 工作將它們移到 `/srv/backups`）。
- **還原：** 停止橋接器，然後將封存檔還原到組態磁碟區：
  ```sh
  docker stop bridge
  docker run --rm -v ./config:/config lantern-bridge restore /config/backup-2026-12-20.zip
  docker start bridge
  ```
  還原作業會拒絕 schema 較新的封存檔。它會將被取代的內容以
  `<name>.before-restore` 保存在各檔案旁：確認橋接器運作正常後，從 `/config` 移除
  這些檔案。
- **測試還原**，每季至少在另一個資料夾做一次：還原到空的 `config` 資料夾，在那裡啟動
  橋接器，並檢查媒體庫與設定。從未還原過的備份能不能用只能靠猜。

## 3. 索引完整性

索引（`index.sqlite3`）保存雜湊值；大型媒體庫重新計算雜湊需要數小時。橋接器在啟動時
檢查一次，之後每天檢查一次，使用 SQLite 的 `quick_check` 以及各資料列必須遵守的規則。

- **啟動時發現檔案損毀**，會將其另存為 `index.sqlite3.corrupt-<date>` 並從來源重建。
  不會遺失任何內容，但下次掃描會重新計算雜湊值。將 `.corrupt-*` 檔案保留幾天以備
  不時之需，然後刪除。
- **執行中發現損毀**會使健康檢查失敗（`/healthz` 與總覽會顯示）。停止橋接器，備份
  組態資料夾，再重新啟動：啟動檢查會將損毀的檔案另行存放。
- 任何還原或重建之後，`lantern-bridge status` 顯示雜湊計算進度，
  `lantern-bridge rehash` 重新計算雜湊值，可針對所有遊戲或單一遊戲
  （`rehash --title <id>`）。

## 4. 停止回應的來源

每次掃描都會檢查來源：資料夾必須存在，商店必須回傳清單（約每五分鐘讀取一次），
AeroFoil 必須接受其登入。停止回應的來源會出現在四個地方，因此你不必一直盯著頁面：

- 總覽與選單圓點（紅色代表故障，琥珀色代表值得查看）；
- 健康檢查（`/healthz` 與 `lantern-bridge status`）；
- 通知（若你在 *設定* 中設定了位址（`notify`））：來源停止回應時傳送一則簡短文字，
  恢復時再傳送一則；
- MQTT（若已設定）：`problems` 主題統計狀態不佳的檢查項目數，`state` 列出每個來源
  上線或離線。

處理方式：先檢查來源本身（磁碟已掛載、商店可從橋接器主機連上、AeroFoil 登入仍有效），
再到 *來源* 查看該來源項目的最後一次錯誤。不再使用的來源可在那裡移除。

狀態磁碟區的可用空間也會檢查：低於 `low_disk_mb`（預設 500 MiB）時健康檢查發出警告，
低於 20 MiB 時判定失敗。裝滿遊戲的資料夾不算故障；其剩餘空間只顯示，不評判。

### 使用自簽憑證的商店

如果橋接器所知的憑證機構都不為某個 `https://` 商店的憑證擔保（家中的 Ownfoil 常常如此），橋接器就不會讀取該商店，也不會向它傳送任何內容，包括登入資訊。這時 *來源* 會顯示商店金鑰的指紋和三個選項：

- **本次信任**：橋接器在重新啟動之前接受此金鑰。
- **釘選此金鑰**：橋接器一律接受它（設定中的 `pin_spki`）。
- **拒絕**：橋接器不向該商店傳送任何內容，也不再詢問（`refuse_spki`）。在你做出選擇之前，同樣不會傳送任何內容。

如果有人處在橋接器與商店之間，看起來會完全一樣：接受之前請先比對指紋。在商店所在的機器上，用這個指令顯示指紋：

```sh
openssl x509 -in cert.pem -noout -pubkey | openssl pkey -pubin -outform der | openssl sha256
```

接受某個金鑰後，橋接器只接受這一個。如果商店出示了另一個金鑰，橋接器會停止讀取並再次詢問你；使用同一金鑰續期的憑證仍會被接受。每個選擇都可以在同一頁面更改。憑證已獲認可的商店照常運作，無需做任何決定。這些規則是橋接器自己的，Lantern 規範並未涉及。

### RomM 伺服器

如果橋接器能以唯讀方式掛載 RomM 的媒體庫，
請將其中的 `roms/switch` 新增為資料夾：這樣最快，
而且 RomM 關閉時也能使用。否則請新增 RomM 本身（5.3 或更新版本）：

1. 在 RomM 中為橋接器建立一個不具管理員角色的使用者，
   並為其建立只有兩項權限的 API 權杖：
   `roms.read` 與 `platforms.read`。
2. 把權杖放入橋接器的一個環境變數，
   並在 *來源* 中填寫該變數的名稱（`token_env`）。權杖本身不會寫入設定，
   也不會寫入任何記錄檔。

首次讀取時，
整個 Switch 媒體庫會以 `remote_rate` 的速度經過橋接器一次，
以計算雜湊值，RomM 會在自己的記錄中把每個檔案記為一次下載。RomM 關閉時，
其他來源照常運作，等它恢復後即可再次下載其中的遊戲。分割的安裝檔、
壓縮檔和自製軟體不包括在內：*已忽略的檔案* 會逐一說明原因。
橋接器讀取 `.nup` 的檔頭後，會像提供資料夾中的 `.nup` 一樣提供它。

名稱中沒有標題 id 的遊戲會透過其安裝檔的檔頭辨識，橋接器只需幾次很小的請求即可讀取（RomM 會把每次請求記為一次下載）。這適用於任何商店，且不需要金鑰。卡帶傾印（XCI）和沒有 ticket 的安裝檔通常無法說明是哪款遊戲：請在名稱中加入 `[標題 id]`。或者，以管理員身分在*媒體庫 › 已忽略的檔案*中點選*選擇遊戲*：依名稱搜尋或輸入其 id，並指明該檔案是遊戲、更新還是 DLC。檔案不會變更。此選擇在您移除它或檔案被取代之前一直有效；如果檔案自己表明是另一款遊戲，則不會使用此選擇。它包含在備份中。

橋接器也會採用您在 RomM 中為每個遊戲選擇的內容：名稱、簡介、類型、發行商、日期、封面、截圖和年齡分級。這些內容優先於 Atlas 的資訊；當多個來源描述同一個遊戲時，每個欄位取自*來源*順序中第一個提供它的來源。RomM 僅從檔名讀出的名稱不會採用；只有 RomM 指明分級機構時，年齡分級才有效。圖片經由橋接器提供，權杖絕不會傳到主機或手機。

如果 RomM 的資料夾已經是來源，請同時新增 RomM 並勾選*僅取得資料卡和封面*（`files = false`）：檔案從磁碟讀取，只向 RomM 請求資料卡。之後可用*來源*中的按鈕切換。

## 5. 更新

目前尚未發行任何版本，因此更新就是取得較新的開發映像檔：

1. 備份（第 2 節）。
2. 下載：`docker compose pull`。
3. 重新啟動：`docker compose up -d`。

`dev` 會隨每次變更移動。若要自行決定何時更新，或在發生故障時退回，請指定某個提交的映像檔 `ghcr.io/boreale-labs/lantern-bridge:sha-<commit>`（前七個字元）；它會保留 30 天。如果從簽出目錄執行，請改為執行 `git pull && git submodule update --init --recursive`，然後重新啟動。

在頁面上儲存的設定不需重新啟動即可生效。只有伺服器監聽的位址與連接埠（`--host`、
`--port`）需要重新啟動。更新前，保留一份可以還原的備份：還原作業會拒絕 schema 較新的
封存檔，因此降級代表要還原由舊版本產生的封存檔。

橋接器每天向 GitHub 查詢一次是否有新版本，並在總覽上提示（`update_check = false` 可
關閉）。它不會下載任何東西。

## 6. 管理頁面的存取

首次啟動會在記錄檔寫入一組一次性的**設定代碼**（搜尋 `setup code`）。將它與擁有者的
名稱及一組高強度密碼一起輸入。`/admin/start` 會引導空的橋接器完成第一個來源、第一次
讀取與第一次配對。之後：

- **角色。** 唯讀可查看總覽、媒體庫與活動；經理增加事件紀錄、裝置與帳號；管理員增加
  來源、設定、記錄檔與開發人員頁面；擁有者增加操作員、備份，以及設定的匯出與匯入。
  給每個人所需的最低角色，並移除不再使用的操作員。
- **工作階段。** *管理 › 工作階段* 列出誰已登入、從何處登入。結束你不認得的工作階段；
  工作階段閒置 30 分鐘後自動結束（最長 8 小時）。
- **登入限制。** 同一位址五分鐘內輸錯五次密碼，或同一名稱十五分鐘內輸錯三十次，會在
  一段時間內阻擋後續嘗試；事件紀錄會記下阻擋事件，但不記錄位址。
- **透過身分提供者登入。** 使用驗證代理時，設定 `[sign_in.proxy]` 與
  `trusted_proxies`（缺少後者時該模式拒絕啟動）。使用 OpenID Connect 時，在
  `[sign_in.oidc]` 中設定 `issuer`、`client_id`、`secret_env` 與 `public_url`；
  提供者端的重新導向位址為 `<public_url>/admin/login/oidc/callback`。在
  `[sign_in.roles]` 中將提供者的群組對應到角色，當所有人都從外部登入後，設定
  `local = false`，如此便不再提供密碼表單。
- **事件紀錄**記下變更（誰、做了什麼、何時），不含路徑或機密。需要保存時，從頁面匯出
  （`/admin/events/export`）。

### 帳號自己的頁面

- **把帳號交給本人。** 在帳號頁面上，*建立連結* 會給出一個七天內只能使用一次的連結。本人在那裡設定密碼，或透過您的 OpenID Connect 提供者登入。在 `/account`，他們可以查看自己的裝置和活動，並在帳號權限範圍內自行核准新裝置。他們永遠無法進入 `/admin/`。
- **使用瀏覽器認可的憑證。** 無論是否設定 `admin_lan_only`，只要資料庫能回應的地方，這些頁面就會回應，並拒絕來自其他機器的 `http://`。請給代理設定公開憑證機構的憑證；對於只有您的網路能連到的伺服器，可以用該機構的 DNS 驗證取得憑證，不必開放連接埠。瀏覽器發出警告後，任何人都不應輸入密碼：請由您核准裝置，或提供邀請碼。
- **提供者。** 使用 OpenID Connect 時，請把 `<public_url>/account/login/oidc/callback` 也登記為重新導向位址。
- **活動。** `[account_pages]` 包含 `activity_days`（預設 30，範圍 0 到 90；0 表示什麼都不保留）和 `enabled`（`false` 會關閉這些頁面）。對於每次下載，清單還包含版本以及每個版本最近一次下載的時間，頁面上會說明這一點。管理頁面不顯示這份清單，但它保存在您可以開啟的 `diary.sqlite3` 中：請告知使用伺服器的人。
- **自己資料的副本。** 使用者頁面上的 *下載副本* 會把橋接器保存的有關該帳號的全部內容放進一個 ZIP 檔案：裝置、活動、訊息、請求、存檔備份和應用程式備份。其中不含密碼或代碼，也不出現任何操作員的名字。其中包含每台裝置最近的網路位址，共用該帳號的所有人都可以下載。
- **在遊戲機上。** 要求 `account` 權限的 Lantern 應用程式會顯示相同的帳號、裝置與活動，並可清除活動。「完整」與「兒童」包含此權限，「訪客」則不包含。在應用程式要求此權限之前配對的裝置需要重新配對。任何裝置都可以自行登出：它在伺服器上的存取權也隨之結束。
- **備份。** 備份既不包含密碼（`people.json`），也不包含活動。還原之後，請重新提供連結。

### 訊息

- **說明。** 使用者從自己的 Lantern 應用程式或 `/account` 寫訊息給您，您在 *訊息* 中回覆。您也可以向所有帳號發布公告。只有管理員和擁有者能閱讀這些對話；經理和唯讀操作員不能。每個帳號只能看到自己的對話。
- **誰可以寫。** 使用 *完整* 或 *兒童* 預設新建的帳號。在訊息功能出現之前建立的帳號沒有此權限，直到您在 *訊息* 中勾選它；之後其裝置必須重新配對：已配對的裝置絕不會自動獲得權限。之前建立的邀請保持原有權限。
- **通知。** 事件紀錄、通知和 MQTT 只說明誰從哪台裝置寫了訊息，絕不包含內文。
- **限制。** `[messages]` 包含 `enabled`（`false` 為關閉）、`days`（預設 90，1 到 365：到期後刪除訊息）、`kept`（每個對話 500 則），以及單一帳號可寫數量的 `per_minute`（10）和 `per_day`（100）。
- **刪除與備份。** 刪除帳號會刪除其訊息。備份不包含任何訊息（`messages.sqlite3`、`messages-handled.json`）：在新機器上還原後，對話會遺失。

### 應用程式備份

- **這是什麼。** 主機上的應用程式（支援 Lantern 的 homebrew）可以在這裡保存自身資料的備份：它的設定和記錄的內容。應用程式會先在主機上加密，所用的金鑰橋接器從來沒有。*應用程式備份* 只顯示誰保存了多少份、大小和最近一份的日期，絕不顯示內容。每個人在 `/account/app-backups` 檢視和清除自己的備份。
- **誰可以使用。** 使用 *完整* 或 *兒童* 預設組合新建的帳號。先前建立的帳號在您於 *應用程式備份* 中勾選之前沒有此權限，之後其裝置需要重新配對。在主機上，使用者還需要在應用程式中開啟備份。在帶來此功能的更新之後，總覽會一直提示，直到您點選 *知道了*。
- **限制。** `[app_backups]` 包含 `size_mib`（8，單一備份的上限）、`kept`（每台主機每個應用程式 10 份，最舊的會被刪除）、`device_mib`（每台主機 128），以及每個帳號的 `account_mib`（256）和 `account_kept`（200）。超出後，新的備份會被拒絕，直到清除一些為止。
- **關閉。** 設為 `enabled = false` 後不再接受新的備份。已保存的仍可由其擁有者取回和清除；全部清除後，應用程式將不再看到此功能。
- **清除與備份。** 刪除帳號會清除其應用程式備份。您也可以在帳號頁面一次全部清除：帳號及其裝置會保留。已消失的帳號留下的備份（例如還原之後）仍會列在 *應用程式備份* 中，您可以在那裡清除。它們位於橋接器其他檔案旁邊的 `app-backups` 資料夾中，橋接器本身的備份不包含它們：如果希望在新機器上還原後仍有這些備份，請停止橋接器並自行複製該資料夾。遺失金鑰的人誰也幫不了：只有其應用程式擁有金鑰。

## 7. 監控

- `/healthz` 回傳各項健康檢查中最差的結果，供負載平衡器或容器檢查使用。
- `/metrics`（Prometheus 文字格式）只在 `metrics = true` 時回應，且僅回應區域網路
  位址，無論 `admin_lan_only` 如何設定。
- `lantern-bridge status` 在容器內印出雜湊計算進度與各來源狀態：
  `docker exec bridge lantern-bridge status`。
- *診斷*（管理員）產生一段可貼到支援請求中的文字，除非勾選核取方塊，否則不含密碼、
  權杖或路徑。分享前請先閱讀。

## 8. 出狀況時

| 你看到的現象 | 首先檢查 |
|---|---|
| 頁面打不開 | `/healthz`，再看容器記錄檔；`ports:` 中的連接埠與代理的目標 |
| 用戶端找不到橋接器 | 上面的服務廣播一節：先手動輸入位址 |
| 裝置無法配對 | 邀請已過期或已用完；用 `invite` 建立新邀請 |
| 缺少某個遊戲 | *來源* 中的對應來源，然後執行 `rehash --title <id>` |
| 來源顯示紅色 | 第 4 節：先查來源本身，再查其登入或掛載 |
| 索引損毀 | 第 3 節：保留 `.corrupt-*` 檔案，重新啟動 |
| 從外部存取頁面顯示「禁止存取」 | `admin_lan_only`、`admin_allow` 與 `trusted_proxies` |
| 磁碟空間不足警告 | 清出狀態磁碟區空間，或僅在確實需要時調整 `low_disk_mb` |

回報問題時，使用 *診斷*，並刪去你不想分享的內容。安全性問題請透過
[SECURITY.md](../SECURITY.md) 中的私密回報管道提交，不要發到公開的 issue。
