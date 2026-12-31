# 보안 모델

무엇을 읽고, 어디에 쓰고, 무엇을 남기지 않는지 설명합니다. 위협별 대응, 보호의 한계, TLS, 취약점을 알리는 방법은 [보안 정책](https://github.com/Technoetic/semantic-crosscheck/blob/v0.69.0/SECURITY.md)에 있습니다.

- **두 DB 역할을 나눕니다.** 적재 역할(`sxc_loader`)은 `demo`가 가상 데이터를 넣을 때만 씁니다. 검사 역할(`sxc_check`)은 원본을 읽기만 하고, 생성한 객체를 두는 출력 스키마(`sxc_out`)를 소유합니다.
- **Cube는 이 컴퓨터에서만 돕니다.** 로컬 Cube 어댑터는 `127.0.0.1`에서만 접속을 받고, DB는 읽기 전용 트랜잭션으로 조회합니다.
- **행 값을 남기지 않습니다.** 결과 파일과 콘솔에는 검사 ID, 설정 항목이나 모델 멤버의 이름, 건수, SQLSTATE만 나옵니다.

```mermaid
sequenceDiagram
    participant CLI as CLI (sxc)
    participant PG as PostgreSQL 17
    participant Cube as Cube (127.0.0.1)
    participant Out as 결과 파일·콘솔
    CLI->>PG: demo (sxc_loader) sxc_demo 적재
    CLI->>PG: doctor (sxc_check) READ ONLY 권한·소유권 확인
    CLI->>PG: build (sxc_check) 원본 읽기, sxc_out에만 뷰·폐포 생성
    CLI->>PG: reason·cube·verify·report (sxc_check) READ ONLY 조회
    PG-->>CLI: 조회 행·카탈로그 반환
    CLI->>Cube: cube(/meta)·verify(/load) 요청 (127.0.0.1, JWT·프록시 미사용)
    Cube->>PG: sxc_check 조회 (default_transaction_read_only=on)
    PG-->>Cube: 조회 행 반환
    Cube-->>CLI: /meta 메타·/load 조회 행 JSON 반환
    Note over CLI: 출력 최소화 경계 (행 값은 결과·콘솔에 미기록)
    CLI->>Out: result.json·report.md·콘솔 (검사 ID·건수·SQLSTATE만 출력)
```

## 경계마다 적용하는 방식

| 경계 | 적용 방식 |
|---|---|
| **DB 권한** | `doctor`가 검사 역할의 원본 조회, 쓰기 불가, 소유권, 스키마 생성, 임시 테이블 권한을 검사합니다. |
| **원본 읽기** | `doctor`·`reason`·`cube`·`verify`·`report`·`check-model`은 시간 제한이 있는 `READ ONLY` 트랜잭션으로 읽습니다. 선택 단계 `data-rules`는 하나의 `REPEATABLE READ` 스냅샷으로 읽고 DB에 쓰지 않습니다. |
| **쓰기** | `build`는 출력 스키마와 임시 테이블에 씁니다. `[data_rules]`의 `views = true`이면 데이터 규칙 뷰도 만듭니다. `build`에서 원본을 지키는 것은 검사 역할의 권한입니다. |
| **Cube의 DB 세션** | `PGOPTIONS=-c default_transaction_read_only=on`과 `cube.query_timeout_s`로 제한합니다. |
| **결과 최소화** | 건수와 ID만 보고합니다. DB 행 값, 이름, 수량은 출력하지 않습니다. DB 오류는 메시지 대신 SQLSTATE를 남깁니다. 키 파일은 쓰지 않습니다. |
| **검사가 찾은 행** | 출력 스키마의 `v_shape_<id>`·`v_rule_<id>`·`v_rules_subjects` 뷰에만 있습니다. 사용자가 DB에서 조회합니다. |
| **자격 증명** | DSN은 환경 변수로 지정합니다. 설정 파일에 적은 자격 증명은 거부합니다. |
| **Cube 접속** | 127.0.0.1만 수신하고 실행마다 다른 API secret을 씁니다. 클라이언트는 프록시 없이 로컬로 접속합니다. |
| **Cube 모델의 코드** | `check-model`은 모델의 JavaScript를 이 컴퓨터에서 사용자의 권한으로 실행합니다. 그 코드는 사용자의 파일과 그 실행의 DB 접속을 읽을 수 있습니다. 믿는 모델만 검사합니다. |
| **공급망 고정** | `npm ci --ignore-scripts`, lockfile, 네이티브 파일의 크기와 SHA-256, 직접 Python 의존성의 버전, CI action의 commit SHA를 고정합니다. |
| **SQL 처리** | 식별자를 검증하고 인용합니다. 값은 바인딩합니다. gold SQL과 `sql_violation`은 신뢰된 코드로 다루며 보고서에 그렇게 표시합니다. |
| **데이터 규칙의 상수** | 규칙 파일에는 SQL 문장이 없습니다. 규칙 상수는 `data-rules`에서 바인딩 값으로 씁니다. 규칙 뷰 정의와 `build.sql`에는 검증된 리터럴로 들어갑니다. |

## 로그와 디버그 출력

Cube의 기본 오류 로그에는 오류 클래스, 코드, 대략적인 범주만 남습니다. 메시지 전문은 뺍니다. 모델 컴파일 오류는 텍스트를 보존합니다.

> [!WARNING]
> `SXC_CUBE_DEBUG=1`은 DB 행 값이 포함될 수 있는 Cube 오류 전문을 저장합니다. `SXC_DEBUG=1`은 traceback을 출력합니다. 두 출력은 로컬에서만 확인합니다.
