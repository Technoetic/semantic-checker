# 문제 해결

<a id="installation"></a>
## 설치·버전·어댑터 문제

- **Java**: `reason:java` 실패 또는 reason exit 3이면 Java 11 이상을 설치하고 `PATH`나 `SXC_JAVA`의 절대 경로를 확인합니다. 상대 경로는 doctor가 거부합니다.
- **Node.js**: `cube:node` 실패 또는 cube-install exit 3이면 Node.js 22 이상과 npm, CPU 아키텍처, `PATH`를 확인합니다. 실행 파일은 현재 디렉터리에서 찾지 않습니다.
- **glibc**: Linux x64는 2.34, arm64는 2.30 이상이 필요합니다. `ldd --version`으로 확인합니다. 설치 smoke test 로그는 `.sxc/cube_install/smoke.log`입니다.
- **어댑터 변경**: `reason=adapter_files_changed` 또는 설치가 다른 checkout 파일로 만들어졌다는 오류면 `sxc.py cube-install`을 다시 실행합니다. `--force`는 필요하지 않습니다.
- **별도 설치 위치**: `cube-install --home DIR`을 사용했다면 다른 단계에서 `SXC_CUBE_HOME=DIR`을 지정합니다.
- **프록시·오프라인 설치**: 로컬 Cube 질의는 `HTTP_PROXY`·`HTTPS_PROXY`·시스템 프록시를 무시하므로 `NO_PROXY` 설정이 필요 없습니다. cube-install은 npm 프록시 설정과 네이티브 다운로드의 `HTTPS_PROXY`를 사용합니다. 오프라인이면 `native-sha256.json`의 tarball을 별도로 받은 뒤 `--native-file`로 넘깁니다. 무결성 검증은 동일합니다.

<a id="database"></a>
## DB 역할·암호·TLS 문제

- **두 역할의 암호**: pg8000은 `~/.pgpass`를 읽지 않습니다. demo에서는 loader의 `PGPASSWORD`, 나머지에서는 check의 `PGPASSWORD`를 지정하거나 각 DSN에 URL percent-encoding한 암호를 사용합니다. bash에서는 `read -rs PGPASSWORD && export PGPASSWORD`로 화면에 보이지 않게 읽을 수 있습니다.
- **TLS**: `sslmode=verify-ca`·`verify-full`(또는 `PGSSLMODE`·`PGSSLROOTCERT`)만 서버 인증서를 검증합니다. `require`는 인증서 검증 없는 암호화, `allow`·`prefer`는 Python(pg8000)에서만 기회적 TLS이며 Cube에서는 평문 강등 대신 exit 3으로 거부합니다. 대소문자 무관 정규화와 중복 `sslmode`/`sslrootcert`·`sslcert`/`sslkey`/`channel_binding`/`sslnegotiation`/`target_session_attrs` 등 미지원 libpq 매개변수 및 대응 `PG*` 환경변수 거부가 적용됩니다. [TLS 계약](../SECURITY.md#tls)을 참고합니다.
- **권한**: `privileges:no_write`는 원본을 바꿀 권한·소유권을 제거하거나 다른 검사 역할을 사용하라는 뜻입니다. `privileges:temporary`는 임시 테이블을 위한 `GRANT TEMPORARY`가 필요합니다.
- **데모 테이블**: 기존 `sxc_demo` 테이블의 열 구조가 다르면 demo는 exit 2이며 테이블을 삭제하지 않습니다. 새 전용 DB를 사용합니다. `demo:load` 오류의 next 행동은 권한·FK·제약·다른 세션 등의 SQLSTATE를 설명합니다.

<a id="results"></a>
## 결과가 오래되었거나 실행이 실패할 때

- **오래된 결과**: 의존 단계가 나중에 실행되었으면 next가 지시한 순서로 다시 실행하고 report를 만듭니다. 설정·gold SQL 변경도 fingerprint로 검출합니다. 파일을 바이트 단위로 비교하므로 주석이나 줄 끝만 바꿔도 다시 실행해야 하고, 원래 내용으로 되돌리면 이전 결과가 다시 유효합니다. 원본 데이터 변경을 단계 사이에 완전히 묶는 기능은 제공하지 않습니다.
- **설정 경로 오타**: `--config <name>: no such file`과 exit 2는 아무 단계도 실행하지 않았다는 뜻입니다.
- **자원 제한**: SHACL·OWL 제한을 초과하면 not_run입니다. `verify.shacl_max_rows`·`verify.owl_max_individuals`와 입력 크기를 검토하고 reason을 다시 실행합니다.
- **Cube 시작 실패**: exit 3과 정리된 오류가 나오면 `cube/server.log`를 확인합니다. 오류 전문이 필요하면 `SXC_CUBE_DEBUG=1`로 로컬에서 재실행합니다.
- **예상 밖 예외**: exit 1과 예외 종류·위치가 출력됩니다. 로컬에서 `SXC_DEBUG=1`로 traceback을 확인합니다. 진단 단계처럼 `SXC_DEBUG`를 읽지 않는 단계는 예외 종류 대신 고정된 사유 코드(`reason=diagnostic_error` 등)만 출력합니다([환경 변수 표](install.md#environment-variables)).
