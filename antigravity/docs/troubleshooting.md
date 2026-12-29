# 문제 해결

출력에 `next:` 줄이 있으면 먼저 그 줄을 따릅니다. 다음에 할 일이 적혀 있습니다. 실패한 검사의 화면을 읽는 법은 [실패한 실행 읽기](reference/results.md#reading-a-failure)에 있습니다.

<a id="installation"></a>
## 설치·버전·어댑터 문제

| 보이는 것 | 할 일 |
|---|---|
| `reason:java` 실패, 또는 `reason`의 종료 코드 3 | Java 11 이상을 설치합니다. `PATH`나 `SXC_JAVA`의 절대 경로를 확인합니다. 상대 경로는 doctor가 거부합니다. |
| `cube:node` 실패, 또는 `cube-install`의 종료 코드 3 | Node.js 22 이상과 npm, CPU 아키텍처, `PATH`를 확인합니다. 실행 파일은 현재 디렉터리에서 찾지 않습니다. |
| Linux에서 `cube_install:smoke` 실패 | glibc가 x64는 2.34, arm64는 2.30 이상이어야 합니다. `ldd --version`으로 확인합니다. 설치 뒤 시험 실행의 로그는 `.sxc/cube_install/smoke.log`입니다. |
| `reason=adapter_files_changed`, 또는 다른 checkout의 파일로 설치했다는 오류 | `sxc.py cube-install`을 다시 실행합니다. `--force`는 필요하지 않습니다. |
| `cube-install --home DIR`로 설치했는데 다른 단계가 Cube를 찾지 못함 | 다른 단계에서도 `SXC_CUBE_HOME=DIR`을 지정합니다. |

**프록시와 오프라인 설치**

- 로컬 Cube 질의는 `HTTP_PROXY`·`HTTPS_PROXY`·시스템 프록시를 무시합니다. 그래서 `NO_PROXY` 설정이 필요 없습니다.
- `cube-install`은 npm 프록시 설정을 사용합니다. 네이티브 모듈은 `HTTPS_PROXY`로 내려받습니다.
- 오프라인이면 `native-sha256.json`에 적힌 tarball을 따로 받은 뒤 `--native-file`로 넘깁니다. 무결성 검증은 동일합니다.

<a id="database"></a>
## DB 역할·암호·TLS 문제

**두 역할의 암호**

- pg8000은 `~/.pgpass`를 읽지 않습니다.
- `demo`에서는 loader의 `PGPASSWORD`를, 나머지 단계에서는 check의 `PGPASSWORD`를 지정합니다.
- 또는 각 DSN에 암호를 적습니다. DSN에 적는 암호는 URL percent-encoding을 합니다.
- bash에서는 `read -rs PGPASSWORD && export PGPASSWORD`로 화면에 보이지 않게 읽을 수 있습니다.

**TLS**

- 서버 인증서를 검증하는 것은 `sslmode=verify-ca`와 `verify-full`뿐입니다. `PGSSLMODE`와 `PGSSLROOTCERT`로도 지정할 수 있습니다.
- `require`는 인증서를 검증하지 않고 암호화만 합니다.
- `allow`와 `prefer`는 Python 단계에서만 씁니다. 서버가 TLS를 제공할 때만 암호화합니다. Cube는 평문으로 내려가는 대신 종료 코드 3으로 거부합니다.
- 다음도 거부합니다. DSN에 두 번 적은 `sslmode`나 `sslrootcert`, 그리고 `sslcert`·`sslkey`·`channel_binding`·`sslnegotiation`·`target_session_attrs` 같은 미지원 libpq 매개변수와 그에 대응하는 `PG*` 환경 변수입니다. 매개변수 이름은 대소문자를 구분하지 않습니다.
- 전체 규칙은 [TLS 계약](https://github.com/Technoetic/semantic-crosscheck/blob/v0.67.0/SECURITY.md#tls)에 있습니다.

**권한과 데모 테이블**

| 보이는 것 | 할 일 |
|---|---|
| `privileges:no_write` 실패 | 검사 역할이 원본을 바꿀 수 있다는 뜻입니다. 그 권한이나 소유권을 없애거나 다른 검사 역할을 사용합니다. 구체화된 뷰의 `MAINTAIN`도 `REFRESH`로 행을 바꿀 수 있어 실패로 봅니다. |
| `privileges:temporary` 실패 | 검사 역할에 임시 테이블을 위한 `GRANT TEMPORARY`가 필요합니다. |
| `demo`의 종료 코드 2 | 기존 `sxc_demo` 테이블의 열 구조가 다릅니다. `demo`는 테이블을 삭제하지 않습니다. 새 전용 DB를 사용합니다. |
| `demo:load` 오류 | `next:` 줄이 SQLSTATE에 따라 권한, 외래 키, 제약, 다른 세션 같은 원인을 설명합니다. |

<a id="results"></a>
## 결과가 오래되었거나 실행이 실패할 때

**오래된 결과(`reason=stale`)**

- 앞 단계를 나중에 실행했으면 `next:`가 알려 주는 순서로 다시 실행하고 `report`를 만듭니다.
- 설정이나 gold SQL을 고쳤어도 오래된 결과입니다(`why=inputs_changed`). 파일을 바이트 단위로 비교하므로 주석이나 줄 끝만 바꿔도 다시 실행해야 합니다. 원래 내용으로 되돌리면 이전 결과가 다시 유효합니다.
- 단계가 검사를 마치지 못하고 멈췄으면 `why=stopped`입니다(0.68.0부터). 파일이 바뀌었다는 뜻이 아닙니다. 멈춘 이유는 그 단계의 `result.json`에 있고, `report`의 `next:` 줄이 그 단계가 알려 준 할 일을 되풀이합니다. Ctrl+C로 멈췄거나 예상하지 못한 예외로 끝난 단계는 할 일을 남기지 않으므로 `next:` 줄은 그 단계를 다시 실행하는 방법만 알려 줍니다.
- 원본 데이터, 생성한 테이블·뷰·파일, 데이터베이스가 달라졌어도 `report`는 그 단계를 통과로 세지 않습니다. `why`마다 할 일은 [통과한 뒤에 바뀐 것](reference/results.md#changed-after-the-check)에 있습니다.

**실행이 실패함**

| 보이는 것 | 할 일 |
|---|---|
| `--config <name>: no such file`과 종료 코드 2 | 아무 단계도 실행하지 않았습니다. 설정 파일의 경로를 확인합니다. |
| `cube`의 종료 코드 2와 `cube/model`의 파일 이름 | 결과 폴더의 `cube/model/`에 도구가 쓰지 않았거나 그 뒤에 고친 `.yml`·`.yaml` 파일이 있습니다. `cube`는 모델 파일을 하나도 바꾸지 않았습니다. 그 파일을 옮기거나 `--out`으로 다른 폴더를 정합니다. |
| SHACL이나 OWL 검사가 `not_run`(`resource_limit`) | 제한을 넘었습니다. 입력 크기와 `verify.shacl_max_rows`·`verify.owl_max_individuals`를 검토하고 `reason`을 다시 실행합니다. |
| Cube를 쓰는 단계의 종료 코드 3과 정리된 오류 | Cube가 시작하지 못했습니다. `cube/server.log`를 확인합니다. 오류 전문이 필요하면 `SXC_CUBE_DEBUG=1`로 로컬에서 다시 실행합니다. |
| `The connection to the database of SXC_PG_DSN was lost while the stage ran`과 종료 코드 3 | 실행하는 동안 DB 연결이 끊겼습니다. 그 실행은 판정을 남기지 않습니다. 서버가 켜져 있는지 확인하고 `next:` 줄에 나온 단계를 다시 실행합니다. 변수 이름은 그 단계가 쓰는 것으로 나옵니다. 0.67.0까지는 예외 종류만 나왔습니다. |
| 종료 코드 1과 예외 종류·위치 | 예상하지 못한 예외입니다. 로컬에서 `SXC_DEBUG=1`로 traceback을 확인합니다. |
| 예외 종류 대신 `reason=diagnostic_error` 같은 사유 코드 | `SXC_DEBUG`를 읽지 않는 단계입니다. 고정된 사유 코드만 출력합니다([환경 변수](install.md#environment-variables)). |
