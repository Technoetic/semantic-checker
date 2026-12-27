# 합성 반례와 데이터 버전 추적

`counterexample`은 전용 시험 DB에서 두 SQL 파일을 같은 합성 CTE 데이터(NULL·중복 조인·BOM 다중 경로·날짜 경계)로 실행해 차이를 드러내고, 결과 차이가 유지되는 행만 남겨 재현용 `fixture.json`을 만듭니다. `[source]`의 `data_revision_sql_file`과 `runtime_evidence = true`를 선택 설정하면 데이터 버전과 실제 실행 환경 해시를 검증 시작·종료와 보고서에 묶을 수 있습니다.

| 기능 | 핵심 옵션 · 설정 | 안내 문서 |
|---|---|---|
| SQL 쌍 반례·구조 축소·유한 도메인 | `--shrink-strategy structured`, `--witness-schema FILE`, `--constraints FILE`, `--constraint-audit FILE` | [반례 생성 안내](../skills/semantic-crosscheck/references/counterexamples.md) · [제약 감사](constraint-audit.md) |
| BOM 변환 검사 · 전수(3,486건) | `--metamorphic-sql FILE`, `--scenario bom_exhaustive` | [반례 생성 안내](../skills/semantic-crosscheck/references/counterexamples.md) |
| 독립 검산 · 변이·OWL 합성 예제 | V3 `v3:closure_oracle:<h>`, `--mutation-operator`, `reason --synthetic-witnesses` | [검증 계약](design.md#7-verification-semantics) |
| 데이터 버전 · 실행 환경 바인딩 | `[source]` `data_revision_sql_file`, `runtime_evidence = true` | [설정 안내](../skills/semantic-crosscheck/references/config.md#actual-runtime-binding-opt-in) |

<a id="counterexamples"></a>
## 상세 규약과 실행 예

- **반례 탐색과 축소:** 차이가 발견되면 비교 실패(exit 1), 예산 안에서 발견하지 못하면 `not_run`입니다. 쿼리 오류는 반례로 세지 않고, 행 삭제에 대한 최소성과 전체 최소를 구분합니다. 두 SQL 파일 비교에서는 `--shrink-strategy structured`로 FK 의존 행 묶음 삭제와 비키 값 단순화를 선택할 수 있으며(기본 `rows`), 실제 불일치와 무결성을 유지한 변환만 수용합니다.
- **제약 감사와 유한 도메인:** 선택 기능 [`--constraint-audit FILE`](constraint-audit.md)은 같은 SQL 쌍을 선언된 제약과 명시적으로 완화한 제약 밖에서 각각 유한 탐색합니다(제약 밖 불일치는 `not_run` 진단; [합성 COUNT 예제](../examples/constraint-audit/)). `--witness-schema FILE`은 사용자가 선언한 타입·유한 값 목록·행 수 범위에서 시험 데이터를 생성하며 `python -m pip install -r requirements/witness.txt`와 `--solver-timeout-ms 3000`을 사용합니다. 실제 PostgreSQL 비교로 반례를 확인하며, 미발견·UNSAT·시간 초과·Z3 미설치는 동등성 증명이나 PASS가 아닙니다. 축소·재생도 선언 범위를 유지하며, 이 두 기능은 mutation/metamorphic 모드와 조합할 수 없고 스키마 모드는 `--scenario`를 대체합니다([입력 형식과 상한](../skills/semantic-crosscheck/references/counterexamples.md#structured-reduction-and-typed-finite-domain-inputs)). `--constraints examples/counterexamples/constraints.json`을 추가하면 선언한 PK·UNIQUE·NOT NULL·FK·CHECK를 지키는 데이터만 실행·축소하며 재현할 때도 같은 프로필 파일이 필요합니다(실제 운영 DB 제약을 자동 증명하는 기능은 아님).
- **BOM 메타모픽 · 전수 검사:** `--metamorphic-sql examples/counterexamples/bom_diamond-reference.sql`은 정답 SQL 없이 다이아몬드 펼침·간선 수량 배수·분리 성분 추가·단위 중간 노드 삽입 네 가지 변환에서 경로 곱 합 관계를 정확한 십진수로 비교합니다(위반 시 exit 1과 `fixture.json`, 미적용 시 `not_run`; 변환에 불변인 간선 방향·수량 열 오류는 잡지 못하며 gold 비교를 대신하지 않음). v0.6.0부터 `--scenario bom_exhaustive`를 함께 주면 부품 2~4개·BOM 줄 1~5개·쌍마다 최대 2줄·`qty_per` 1 또는 2인 연결된 비순환 BOM 1,743종(동형 대표)을 두 가지 부품 이름 배치로 모두 실행하고(3,486건), 각 결과를 독립 폐포 검산의 정확한 수량과 비교합니다(`counterexample:metamorphic:oracle`). 허용 사례를 모두 비교해야 통과하며(`--constraints` 제외 사례는 `not_proven`), 첫 실패 중단이나 단건 재현 시 나머지는 `not_run`입니다. `--max-examples`는 생략하거나 3,486 이상이어야 합니다.
- **BOM 독립 검산 (v0.5.0~):** V3가 원본 연결과 저장된 폐포를 같은 읽기 전용 스냅샷에서 읽고, 별도의 Python 계산으로 소요 수량·논리 경로 수·최단/최장 깊이를 대조합니다. 같은 두 부품의 여러 BOM 줄은 수량을 합친 하나의 연결로 계산하며 논리 경로 수는 중복 BOM 줄 수를 세지 않습니다. 미지원 자료형·계산 상한은 `not_run`, 오류 모드의 순환과 최대 깊이 초과는 실패입니다. v0.6.0부터 순환 보고 모드(`on_cycle = "report"`)도 Tarjan 강연결요소로 순환 안의 연결을 지운 뒤 비교하고 지운 연결 수를 `not_proven`에 밝힙니다.
- **변이·OWL 합성 예제 (v0.5.0~):** `--mutation-operator`는 V4의 9개 연산자 이름을 지원하며, `--gold-sql`을 함께 주면 원본과 기준 SQL이 일치할 때만 기준 SQL이 변이를 검출했다고 기록합니다(실제 Cube 모델 대응은 별도 확인, 실제 데이터의 V4 판정을 바꾸지 않음). `reason --synthetic-witnesses`는 정의된 분류의 양성·대조 예제를 HermiT·SQL·독립 기대 결과로 검사하며, 실제 데이터에서 비어 있는 분류의 `not_proven`은 유지합니다(미분류를 명시적 부정 사실로 해석하지 않고 실제 열 자료형 전체를 검증하지 않음).

```text
python skills/semantic-crosscheck/scripts/sxc.py reason --config crosscheck.toml --synthetic-witnesses
python skills/semantic-crosscheck/scripts/sxc.py counterexample --mutation-operator measure_agg_to_max --reference-sql examples/counterexamples/mutation_agg-original.sql --candidate-sql examples/counterexamples/mutation_agg-mutant.sql --gold-sql examples/counterexamples/mutation_agg-gold.sql --constraints examples/counterexamples/constraints.json --out .sxc
```

두 번째 명령의 차이 검출은 정상적인 `fail`/exit 1입니다. 같은 입력에 `--replay .sxc/counterexample/fixture.json`을 추가하면 재현합니다. 일반 검증 파이프라인의 최종 판정과 구분해서 읽습니다.

- **데이터 버전과 실행 환경 바인딩:** `[source]`의 `data_revision_sql_file`을 지정하면 검증 시작·종료와 보고서에서 실제 DB 버전을 조회해 해시로 연결합니다(데이터 소유자가 관련 변경과 같은 트랜잭션에서 갱신하고 과거 값을 재사용하지 않아야 함). 버전·엔진·조회 파일이 달라지면 기존 PASS를 재사용하지 않으며, 미설정 시 데이터 최신성은 미확인으로 표시됩니다(SQL과 Cube의 여러 세션에 공통 스냅샷을 제공하지는 않음). `[source]`에 `runtime_evidence = true`를 지정하면 실제 PostgreSQL 버전·의미 설정, Node·Java 버전, 사용한 HermiT와 Cube 설치 파일의 해시도 연결합니다(기본값 꺼짐, 전체 실행 환경이 설치돼 있어야 함).
