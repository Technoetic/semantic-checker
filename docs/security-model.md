# 보안 모델

원본 조회 역할(`sxc_check`)과 데모 적재 역할(`sxc_loader`)을 분리하고, 로컬 Cube 어댑터는 `127.0.0.1`에서만 읽기 전용 트랜잭션으로 접속합니다. 결과 파일과 콘솔에는 검사 ID·건수·SQLSTATE만 기록하며 DB 행 값은 출력하지 않습니다.

```mermaid
sequenceDiagram
    participant CLI as CLI (sxc)
    participant PG as PostgreSQL 17
    participant Cube as Cube (127.0.0.1)
    participant Out as 결과 파일·콘솔
    CLI->>PG: demo (sxc_loader) sxc_demo 적재
    CLI->>PG: doctor (sxc_check) READ ONLY 권한·소유권 확인
    CLI->>PG: build (sxc_check) 원본 읽기, sxc_out에만 뷰·폐포 생성
    CLI->>PG: reason·cube·verify (sxc_check) READ ONLY 조회
    PG-->>CLI: 조회 행·카탈로그 반환
    CLI->>Cube: cube(/meta)·verify(/load) 요청 (127.0.0.1, JWT·프록시 미사용)
    Cube->>PG: sxc_check 조회 (default_transaction_read_only=on)
    PG-->>Cube: 조회 행 반환
    Cube-->>CLI: /meta 메타·/load 조회 행 JSON 반환
    Note over CLI: 출력 최소화 경계 (행 값은 결과·콘솔에 미기록)
    CLI->>Out: result.json·report.md·콘솔 (검사 ID·건수·SQLSTATE만 출력)
```

| 경계 | 적용 방식 |
|---|---|
| **두 DB 역할** | loader는 demo 적재에만 사용. check는 원본을 조회하고 생성 객체가 있는 출력 스키마를 소유. `doctor`가 원본 조회·쓰기 불가·소유권·스키마 생성·임시 테이블 권한 검사 |
| **원본 읽기** | doctor·reason·cube·verify·data-rules는 시간 제한이 있는 READ ONLY 트랜잭션(data-rules는 하나의 REPEATABLE READ 스냅샷이며 DB에 쓰지 않음). build는 출력 스키마와 임시 테이블에 쓰며(`[data_rules]`의 `views = true`이면 데이터 규칙 뷰도 생성) 원본 보호는 check 권한으로 강제 |
| **Cube 읽기 전용** | `PGOPTIONS=-c default_transaction_read_only=on`, `cube.query_timeout_s`로 세션 제한 |
| **결과 최소화** | 건수·ID만 보고, DB 행 값·이름·수량을 출력하지 않음. DB 오류는 메시지 대신 SQLSTATE 보존. 검사가 찾은 행은 출력 스키마의 `v_shape_<id>`·`v_rule_<id>`·`v_rules_subjects` 뷰에만 있으며 사용자와 DB에서 조회. 키 파일은 쓰지 않음 |
| **자격 증명·접속** | 환경 변수로 DSN 지정, 설정의 자격 증명 거부. Cube는 127.0.0.1만 수신하며 실행별 API secret 사용, 클라이언트는 프록시 없이 로컬 접속 |
| **공급망 고정** | `npm ci --ignore-scripts`, lockfile·네이티브 파일 크기/SHA-256, 직접 Python 의존성 버전, CI action commit SHA 고정 |
| **SQL 처리** | 식별자 검증·인용과 값 바인딩. gold SQL·`sql_violation`은 신뢰된 코드로 취급하며 보고서에 표시. 데이터 규칙 파일에는 SQL 문장이 없고, 규칙 상수는 data-rules에서 바인딩 값, 규칙 뷰 정의와 `build.sql`에서는 검증된 리터럴로 들어감 |

Cube의 기본 오류 로그에는 오류 클래스·코드·대략적인 범주를 남기고 메시지 전문은 제외합니다(모델 컴파일 오류는 텍스트 보존). **주의:** `SXC_CUBE_DEBUG=1`은 DB 행 값이 포함될 수 있는 Cube 오류 전문을 저장하고, `SXC_DEBUG=1`은 traceback을 출력하므로 디버그 결과는 로컬에서만 확인합니다. [보안 정책·TLS·취약점 제보](../SECURITY.md)
