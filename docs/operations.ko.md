# 브리지 운영

이 페이지는 브리지를 계속 운영하는 사람을 위한 것입니다. 보안을 강화한 설치,
컨테이너, 백업과 복원, 인덱스, 응답하지 않는 소스, 업데이트, 관리 페이지 접근,
그리고 문제가 생겼을 때 가장 먼저 확인할 사항을 다룹니다. 각 페이지의 기능은
README에서 설명하며, 이 페이지에서는 예상치 못한 일 없이 브리지를 운영하는 방법을
설명합니다. 설정은 설정 폴더(컨테이너에서는 `/config`)의 `config.toml`에 있습니다.
아래의 모든 예시는 보안을 강화한 기본 구성이므로, 의도한 경우에만 완화하세요.

아직 릴리스된 것은 없습니다. 브리지는 개발용 이미지 `ghcr.io/boreale-labs/lantern-bridge:dev`(변경될 때마다
갱신되며 작동하지 않을 수도 있음)로 실행하거나 체크아웃한 소스에서 실행합니다(README 참조).

*기준 문서는 영어 페이지 [operations.md](operations.md)입니다.*

## 1. 보안을 강화한 설치

- **권한 없는 사용자로 실행하세요.** 이미지는 uid와 gid `10001`로 실행됩니다. 설정
  폴더는 이 사용자가 쓸 수 있어야 하며, 그 밖에는 쓰기 권한이 필요하지 않습니다.
  ```sh
  mkdir -p config && sudo chown 10001:10001 config && chmod 0700 config
  ```
- **라이브러리는 읽기 전용으로 마운트하세요.** 읽기만 하는 폴더는 `:ro`로 둡니다.
  해시는 제자리에서 계산됩니다. 페이지에서 파일을 삭제하거나 변환하려는 경우에만
  폴더 변경을 허용하세요(`writable = true`).
- **컨테이너를 잠그세요.** 브리지는 `/config` 외에는 어디에도 쓰지 않습니다.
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
- **기본적으로 비공개로 두세요.** `public = false`(기본값)를 유지하세요. 이 경우
  라이브러리의 모든 경로에 페어링된 기기가 필요합니다.
  `docker exec <container> lantern-bridge invite`로 기기를 페어링하고 페이지에서
  승인하세요. `public = true`는 신뢰하는 네트워크에서만 사용합니다.
- **앞단에 HTTPS를 두세요.** TLS를 종료하는 리버스 프록시를 통해 페이지와
  라이브러리를 제공하세요. 그런 다음 `config.toml`에 다음과 같이 설정합니다.
  ```toml
  trusted_proxies = ["172.17.0.0/16"]   # the addresses the proxy connects from
  admin_hosts = ["bridge.example.org"]  # the name the proxy forwards
  announce_port = 443                   # the port clients use (the proxy's)
  ```
  프록시를 신뢰하기 전에 브리지 로그에서 프록시의 실제 주소를 확인하세요.
  `trusted_proxies`에 있는 주소만 `X-Forwarded-For`나 `X-Forwarded-Proto`를 설정할
  수 있습니다. 브리지에는 프록시를 통해서만 접근할 수 있게 하고, 클라이언트가 보낸
  이 헤더들은 프록시에서 제거하세요.
- **관리 페이지 접근 범위를 좁히세요.** `admin_lan_only = true`(기본값)는 관리
  페이지를 사설 주소로 제한합니다. 사용하는 네트워크를 지정하려면
  `admin_allow = ["192.168.1.0/24"]`를 추가하세요. Docker의 userland 프록시는 모든
  요청이 게이트웨이에서 온 것처럼 보이게 할 수 있으며, 그러면 `admin_allow`는 아무것도
  보호하지 못합니다. 이때는 비밀번호가 방어 수단이므로 강력한 비밀번호를 사용하세요.
- **비밀 값은 환경 변수에 보관하세요.** 비밀번호, 토큰, 클라이언트 시크릿은 설정에
  이름을 지정한 변수(`password_env`, `secret_env`)에서 읽으며, `config.toml`에는
  절대 기록하지 않습니다. 변수는 `docker run --env-file`이나 오케스트레이터의 시크릿
  저장소로 전달하고, 해당 파일은 백업과 Git에 포함하지 마세요.
- **사용하지 않는 기능은 꺼 두세요.** 메트릭(`metrics = false`), 알림
  방송(`announce`), 업데이트 확인(`update_check`), Atlas(`atlas`)는 설정할 수
  있습니다. Atlas는 기본적으로 켜져 있으며 하루에 한 번
  `raw.githubusercontent.com`에 `GET` 요청을 보냅니다. 브리지가 소스 외에는 어디에도
  접속하면 안 되는 경우 `atlas = false`로 설정하세요.

### Docker 환경에서의 알림 방송

브리지는 멀티캐스트 DNS(`_lantern._tcp`)로 자신을 알리고 포트 47115의 UDP
데이터그램에 응답합니다. Docker의 기본 브리지 네트워크에서는 둘 다 컨테이너 안에
머물기 때문에 LAN의 클라이언트가 브리지를 찾지 못합니다. 해결 방법은 두 가지입니다.

1. **주소를 직접 입력합니다.** 알림 방송은 켜든 끄든 상관없으며, 클라이언트에
   `https://bridge.example.org`를 알려 주세요. 이것이 보안을 강화한 선택입니다.
   LAN에 아무것도 게시할 필요가 없습니다.
2. **호스트의 Avahi에서 게시합니다.** 브리지는 기본 네트워크에 그대로 두고 호스트가
   서비스를 알리게 합니다. `/etc/avahi/services/lantern.service` 파일을 만듭니다.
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
   TXT 값 세 개는 브리지가 알리는 값으로 채웁니다(`network_mode: host`로 처음 한 번
   시작한 뒤, LAN의 다른 컴퓨터에서 `avahi-browse -rt _lantern._tcp`를 실행하여 값을
   복사하세요). 그런 다음 `systemctl restart avahi-daemon`을 실행합니다. 이 파일은
   정적이므로 브리지의 uid가 바뀌면 업데이트하세요. 이 방식에 의존하기 전에
   `avahi-browse`로 결과를 확인하세요.

알림 방송만을 위해 브리지 자체에 `network_mode: host`를 사용하지 마세요. 위의 잠금
설정이 기반으로 하는 네트워크 격리가 사라집니다.

## 2. 백업과 복원

설정, 인덱스(이미 계산한 해시 포함), 활동 기록을 백업하세요. 페어링 정보는 백업에
포함되지 않으므로 복원 후에는 기기를 다시 페어링해야 합니다.
관리 페이지에서 고른 로고는 설정과 함께 백업됩니다.

- **페이지에서:** *설정 › 백업*에서 zip 파일을 다운로드합니다(소유자 역할).
- **브리지가 실행 중일 때 명령줄에서.** 아카이브는 설정 폴더(호스트의 `./config`)에
  생성되므로 바로 다른 곳으로 옮기세요. 비밀 값은 들어 있지 않습니다. 비밀번호는
  환경 변수에 남습니다.
  ```sh
  docker exec bridge lantern-bridge backup -o /config/backup-$(date +%F).zip
  mv config/backup-*.zip /srv/backups/
  ```
- **예약하기:** `config.toml` 또는 *설정 › 예약 백업*에서 설정합니다. 디스크에
  기록하므로 기본적으로 꺼져 있습니다.
  ```toml
  [backup]
  enabled = true
  every = "daily"       # or "weekly" (Mondays)
  hour = 3              # local time of the machine, 0 to 23
  keep = 7              # archives kept, 1 to 365
  directory = "backups" # optional; relative to the settings' folder (/config in the container)
  ```
  지정한 시각이 되면 브리지는 `lantern-bridge-backup-YYYYMMDD-HHMMSS.zip`을(먼저 숨김
  `.partial` 파일로) 기록한 다음, 복원할 때와 같은 방식으로 다시 읽습니다. 매니페스트와
  `schema`, 설정, zip 무결성, 각 데이터베이스의 `PRAGMA integrity_check`를 확인합니다.
  정상인 아카이브만 보관하며, 그 후에야 `keep`을 초과하는 가장 오래된 아카이브를
  삭제합니다. 폴더의 다른 파일은 건드리지 않습니다. 지정한 시각에 브리지가 꺼져
  있었다면 시작할 때 놓친 백업을 만듭니다. 실패하면 한 시간 뒤에 다시 시도하며,
  저널의 `backup_failed` 줄, `/healthz`의 `backup` 경고, 개요의 항목으로 표시됩니다.
  컨테이너에서는 아카이브가 호스트의 `./config/backups`에 저장됩니다. 다른 컴퓨터로
  복사해 두세요(예: `/srv/backups`로 옮기는 cron 작업).
- **복원:** 브리지를 중지한 다음 아카이브를 설정 볼륨에 복원합니다.
  ```sh
  docker stop bridge
  docker run --rm -v ./config:/config lantern-bridge restore /config/backup-2026-12-20.zip
  docker start bridge
  ```
  복원은 더 새로운 스키마의 아카이브를 거부합니다. 교체되는 파일은 각 파일 옆에
  `<name>.before-restore`로 보관됩니다. 브리지가 정상적으로 실행되는 것을 확인한 뒤
  `/config`에서 해당 파일을 삭제하세요.
- **복원을 테스트하세요.** 적어도 분기에 한 번은 다른 폴더에서 테스트합니다. 빈
  `config` 폴더에 복원하고, 그곳에서 브리지를 시작한 뒤 라이브러리와 설정을
  확인하세요. 복원해 보지 않은 백업은 믿을 수 있는지 알 수 없습니다.

## 3. 인덱스 무결성

인덱스(`index.sqlite3`)에는 해시가 저장되어 있습니다. 큰 라이브러리는 다시 해시하는
데 몇 시간이 걸립니다. 브리지는 시작할 때, 그리고 이후 하루에 한 번 SQLite의
`quick_check`와 행이 따라야 하는 규칙으로 인덱스를 검사합니다.

- **시작할 때 손상된 파일**은 `index.sqlite3.corrupt-<date>`로 따로 보관되고, 인덱스는
  소스에서 다시 만들어집니다. 잃는 것은 없지만 다음 스캔에서 해시를 다시 계산합니다.
  필요할 경우를 대비해 `.corrupt-*` 파일을 며칠 보관한 뒤 삭제하세요.
- **브리지 실행 중에 손상이 발견되면** 상태 검사가 실패합니다(`/healthz`와 개요에
  표시됩니다). 브리지를 중지하고 설정 폴더를 백업한 다음 다시 시작하세요. 시작 시
  검사에서 손상된 파일을 따로 보관합니다.
- 복원이나 재구축 후에는 `lantern-bridge status`로 해시 진행 상황을 확인할 수 있으며,
  `lantern-bridge rehash`는 모든 타이틀 또는 한 타이틀(`rehash --title <id>`)의 해시를
  다시 계산합니다.

## 4. 응답하지 않는 소스

소스는 스캔할 때마다 검사됩니다. 폴더는 존재해야 하고, 샵은 목록을 응답해야
하며(약 5분마다 읽음), AeroFoil은 로그인을 받아들여야 합니다. 응답이 없는 소스는 네
곳에 표시되므로 페이지를 계속 지켜볼 필요가 없습니다.

- 개요와 메뉴의 점(고장 나면 빨간색, 살펴볼 필요가 있으면 주황색)
- 상태 검사(`/healthz`, `lantern-bridge status`)
- 알림(*설정*에서 주소를 지정한 경우, `notify`): 소스가 응답하지 않을 때와 복구되었을
  때 짧은 메시지를 보냅니다
- MQTT(설정한 경우): `problems` 토픽은 정상이 아닌 검사의 수를 나타내고, `state`는 각
  소스의 가동 여부를 나열합니다

대처 방법: 먼저 소스 자체를 확인하고(디스크가 마운트되어 있는지, 브리지 호스트에서
샵이 응답하는지, AeroFoil 로그인이 여전히 작동하는지), 그다음 *소스*의 해당 항목에서
마지막 오류를 살펴보세요. 더 이상 사용하지 않는 소스는 그곳에서 삭제할 수 있습니다.

상태 볼륨의 여유 공간도 검사합니다. 여유 공간이 `low_disk_mb`(기본값 500 MiB)보다
적으면 상태 검사가 경고하고, 20 MiB보다 적으면 실패합니다. 게임으로 가득 찬 폴더는
고장이 아닙니다. 남은 공간은 표시되지만 이상 여부를 판단하지는 않습니다.

### 자체 서명 인증서를 쓰는 상점

브리지가 아는 어떤 인증 기관도 `https://` 상점의 인증서를 보증하지 않으면(집에 둔 Ownfoil에서 흔합니다), 브리지는 그 상점을
읽지 않고 로그인 정보를 포함해 아무것도 보내지 않습니다. 이때 *소스*에 상점 키의 지문과 세 가지 선택지가 표시됩니다.

- **이번만 신뢰**: 브리지가 다시 시작될 때까지 이 키를 받아들입니다.
- **이 키 고정**: 브리지가 이 키를 항상 받아들입니다(설정의 `pin_spki`).
- **거부**: 브리지가 이 상점에 아무것도 보내지 않고 더 묻지 않습니다(`refuse_spki`). 아무것도 고르지 않은 동안에도 아무것도
  보내지 않습니다.

브리지와 상점 사이에 누군가 있어도 똑같이 보입니다. 받아들이기 전에 지문을 비교하세요. 상점이 있는 컴퓨터에서 다음 명령을 실행하면 지문이
표시됩니다.

```sh
openssl x509 -in cert.pem -noout -pubkey | openssl pkey -pubin -outform der | openssl sha256
```

키를 받아들이면 브리지는 그 키만 받아들입니다. 상점이 다른 키를 제시하면 브리지는 읽기를 멈추고 다시 묻습니다. 같은 키로 갱신한 인증서는
계속 받아들여집니다. 모든 선택은 같은 페이지에서 바꿀 수 있습니다. 인증서가 인정된 상점은 이전과 똑같이 동작하며 결정할 것이 없습니다. 이
규칙은 브리지 자체의 것이며 Lantern 사양에서는 다루지 않습니다.

## 5. 업데이트

아직 릴리스된 것이 없으므로 업데이트는 더 새로운 개발용 이미지를 받는 것입니다.

1. 백업합니다(2절).
2. 내려받습니다: `docker compose pull`.
3. 다시 시작합니다: `docker compose up -d`.

`dev`는 변경될 때마다 갱신됩니다. 업데이트 시점을 직접 정하거나 문제가 생겨 되돌리려면 특정 커밋의 이미지
`ghcr.io/boreale-labs/lantern-bridge:sha-<commit>`(앞 7자)를 지정하세요. 이 이미지는 30일 동안
보관됩니다. 체크아웃에서 실행한다면 대신 `git pull && git submodule update --init --recursive` 명령을
실행한 뒤 다시 시작하세요.

페이지에서 저장한 설정은 다시 시작하지 않아도 적용됩니다. 서버가 수신 대기하는 주소와
포트(`--host`, `--port`)를 바꿀 때만 다시 시작해야 합니다. 업데이트하기 전에 복원할
수 있는 백업을 보관하세요. 복원은 더 새로운 스키마의 아카이브를 거부하므로,
다운그레이드하려면 이전 버전으로 만든 아카이브를 복원해야 합니다.

브리지는 하루에 한 번 GitHub에서 새 릴리스를 확인하고 개요에 알려 줍니다
(`update_check = false`로 끌 수 있습니다). 아무것도 다운로드하지 않습니다.

## 6. 관리 페이지 접근

처음 시작하면 일회용 **설정 코드**가 로그에 기록됩니다(`setup code`를 찾으세요). 이
코드를 소유자의 이름 및 강력한 비밀번호와 함께 입력하세요. `/admin/start`는 비어 있는
브리지에서 첫 번째 소스, 첫 번째 읽기, 첫 번째 페어링까지 안내합니다. 그다음:

- **역할.** 읽기 전용은 개요, 라이브러리, 활동을 볼 수 있습니다. 매니저는 저널, 기기,
  계정이 추가됩니다. 관리자는 소스, 설정, 로그, 개발자 페이지가 추가됩니다. 소유자는
  운영자, 백업, 설정 내보내기와 가져오기가 추가됩니다. 각 사용자에게 필요한 가장 낮은
  역할을 부여하고, 더 이상 사용하지 않는 운영자는 삭제하세요.
- **세션.** *관리 › 세션*에는 누가 어디에서 로그인했는지 표시됩니다. 알 수 없는
  세션은 종료하세요. 세션은 30분 동안 활동이 없으면 자동으로 종료됩니다(최대 8시간).
- **로그인 제한.** 한 주소에서 5분 동안 비밀번호를 다섯 번 틀리거나, 한 이름에 대해
  15분 동안 서른 번 틀리면 한동안 추가 시도가 차단됩니다. 저널에는 주소 없이 차단
  사실이 기록됩니다.
- **공급자를 통한 로그인.** 인증 프록시를 사용하는 경우 `[sign_in.proxy]`와
  `trusted_proxies`를 설정하세요(설정하지 않으면 이 모드는 시작되지 않습니다). OpenID
  Connect를 사용하는 경우 `[sign_in.oidc]`에 `issuer`, `client_id`, `secret_env`,
  `public_url`을 설정합니다. 공급자에 등록할 리디렉션 주소는
  `<public_url>/admin/login/oidc/callback`입니다. `[sign_in.roles]`에서 공급자의
  그룹을 역할에 연결하고, 모든 사용자가 외부 공급자를 통해 로그인하게 되면
  `local = false`로 설정하여 비밀번호 입력 양식이 표시되지 않게 하세요.
- **저널**은 경로나 비밀 값 없이 변경 사항(누가, 무엇을, 언제)을 기록합니다. 보관해야
  할 때는 페이지에서 내보내세요(`/admin/events/export`).

### 계정별 페이지

- **계정을 본인에게 열어 주기.** 계정 페이지의 *링크 만들기*는 7일 안에 한 번만 쓸 수 있는 링크를 만듭니다. 본인은 그곳에서 비밀번호를 정하거나 OpenID Connect 제공자로 로그인합니다. `/account`에서 자기 기기와 활동을 보고, 계정 권한 안에서 새 기기를 직접 승인합니다. `/admin/`에는 들어갈 수 없습니다.
- **브라우저가 받아들이는 인증서 쓰기.** 이 페이지는 `admin_lan_only`와 관계없이 라이브러리가 응답하는 곳이면 어디서나 응답하며, 다른 기기에서 오는 `http://`는 거부합니다. 프록시에 공인 인증 기관의 인증서를 넣으세요. 내 네트워크에서만 닿는 서버라면 인증 기관의 DNS 챌린지로 포트를 열지 않고 받을 수 있습니다. 브라우저 경고가 나온 뒤에는 누구도 비밀번호를 입력해서는 안 됩니다. 그럴 때는 직접 기기를 승인하거나 초대 코드를 주세요.
- **제공자.** OpenID Connect를 쓰면 `<public_url>/account/login/oidc/callback`도 리디렉션 주소로 등록하세요.
- **활동.** `[account_pages]`에는 `activity_days`(기본 30, 0~90, 0이면 아무것도 보관하지 않음)와 `enabled`(`false`면 페이지를 닫음)가 있습니다. 관리 페이지에는 이 목록이 보이지 않지만, 직접 열 수 있는 `diary.sqlite3`에 들어 있습니다. 서버를 쓰는 사람들에게 알려 주세요.
- **백업.** 백업에는 비밀번호(`people.json`)도 활동도 들어 있지 않습니다. 복원한 뒤에는 새 링크를 주세요.

## 7. 모니터링

- `/healthz`는 로드 밸런서나 컨테이너 검사를 위해 상태 검사 결과 중 가장 나쁜 것을
  반환합니다.
- `/metrics`(Prometheus 텍스트 형식)는 `metrics = true`인 경우에만 응답하며,
  `admin_lan_only` 설정과 관계없이 로컬 네트워크 주소에만 응답합니다.
- `lantern-bridge status`는 컨테이너 안에서 해시 진행 상황과 소스 상태를 출력합니다:
  `docker exec bridge lantern-bridge status`.
- *진단*(관리자)은 지원 요청에 붙여 넣을 텍스트를 만듭니다. 확인란을 선택하지 않는 한
  비밀번호, 토큰, 경로는 포함되지 않습니다. 공유하기 전에 내용을 읽어 보세요.

## 8. 문제가 생겼을 때

| 증상 | 가장 먼저 확인할 것 |
|---|---|
| 페이지가 열리지 않음 | `/healthz`, 그다음 컨테이너 로그. `ports:`의 포트와 프록시의 대상 |
| 클라이언트가 브리지를 찾지 못함 | 위의 알림 방송 절: 먼저 주소를 직접 입력 |
| 기기를 페어링할 수 없음 | 초대가 만료되었거나 모두 사용됨. `invite`로 새 초대 생성 |
| 타이틀이 보이지 않음 | *소스*에서 해당 소스를 확인한 다음 `rehash --title <id>` |
| 소스가 빨간색임 | 4절: 소스 자체, 그다음 로그인 또는 마운트 |
| 인덱스가 손상됨 | 3절: `.corrupt-*` 파일을 보관하고 다시 시작 |
| 외부에서 접속하면 페이지에 "접근 금지"가 표시됨 | `admin_lan_only`, `admin_allow`, `trusted_proxies` |
| 디스크 공간 부족 경고 | 상태 볼륨의 공간을 확보하거나, 의도한 경우에만 `low_disk_mb`를 높임 |

문제를 신고할 때는 *진단*을 사용하고 공유하고 싶지 않은 내용은 빼세요. 보안 문제는
공개 이슈가 아니라 [SECURITY.md](../SECURITY.md)에 안내된 비공개 신고 창구로
보내 주세요.
