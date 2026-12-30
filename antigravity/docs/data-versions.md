# 데이터 버전 추적과 합성 반례

앞부분은 검사 결과를 데이터와 실행 환경에 묶는 설정입니다. 뒷부분은 합성 데이터로 두 SQL의 차이를 찾는 선택 단계 `counterexample`입니다. 처음 보는 말은 [용어](concepts.md#terms)에 있습니다.

<a id="data-binding"></a>
## 결과를 데이터와 실행 환경에 묶기

통과는 검사한 때의 데이터에만 해당합니다. 무엇이 바뀌면 다시 검사해야 하는지는 `crosscheck.toml`의 `[source]`에 있는 세 설정이 정합니다.

| 설정 | 기본값 | 무엇을 견주나 |
|---|---|---|
| `data_fingerprint` | `"require"` | 검사할 때 읽은 원본 데이터의 내용 |
| `data_revision_sql_file` | 없음 | 데이터 소유자가 관리하는 버전 값 |
| `runtime_evidence` | `false` | 실제로 쓴 PostgreSQL, Node.js, Java, HermiT, Cube |

세 설정 모두 SQL과 Cube의 여러 세션에 공통 스냅샷을 제공하지는 않습니다. 검사하는 동안에는 데이터를 바꾸지 않습니다.

### 데이터의 내용: `data_fingerprint`

`build`·`reason`·`cube`·`verify`는 시작과 끝에 원본 테이블을 읽어 해시를 남깁니다. `report`는 한 번 더 읽어 견줍니다. 내용이 달라진 단계는 통과로 세지 않습니다. 화면에 나오는 이유와 할 일은 [통과한 뒤에 바뀐 것](reference/results.md#changed-after-the-check)에 있습니다.

- 계속 바뀌는 DB에서는 `"disclose"`로 둡니다. 통과를 막지 않고, 달라진 항목을 `NOT PROVEN` 줄로 알립니다.
- `"off"`는 원본 데이터를 읽지 않습니다.
- 두 번 읽는 사이에 바뀌었다가 되돌아온 데이터는 보지 못합니다.

어떤 열을 읽는지와 읽는 데 드는 시간은 [설정 레퍼런스](../skills/semantic-crosscheck/references/config.md#what-a-pass-belongs-to-data_fingerprint)에 있습니다.

### 데이터의 버전: `data_revision_sql_file`

버전 값 하나를 돌려주는 SQL 파일을 지정합니다. 단계의 시작과 끝, 그리고 `report`가 실제 DB에서 버전을 조회하고 해시로 연결합니다. 버전, 엔진, 조회 파일이 달라지면 기존 통과를 재사용하지 않습니다.

데이터 소유자는 두 가지를 지켜야 합니다.

- 관련 데이터를 바꿀 때마다 같은 트랜잭션에서 버전을 갱신합니다.
- 과거의 버전 값을 다시 쓰지 않습니다.

설정하지 않으면 `data revision is unbound`로 시작하는 `NOT PROVEN` 줄이 나옵니다.

### 실행 환경: `runtime_evidence`

`runtime_evidence = true`로 두면 다음을 결과에 연결합니다. 전체 실행 환경이 설치되어 있어야 합니다.

- 실제 PostgreSQL의 버전과 의미 설정(시간대, 정렬 규칙 등)
- Node.js와 Java의 버전
- 사용한 HermiT와 Cube 설치 파일의 해시

꺼져 있으면 `runtime evidence is unbound`로 시작하는 `NOT PROVEN` 줄이 나옵니다. 자세한 규칙은 [설정 안내](../skills/semantic-crosscheck/references/config.md#actual-runtime-binding-opt-in)에 있습니다.

<a id="counterexamples"></a>
## 합성 반례: `counterexample`

두 SQL 파일을 같은 합성 데이터로 실행해 답이 달라지는 경우를 찾습니다. 합성 데이터는 NULL, 중복 조인, BOM의 여러 경로, 날짜 경계 같은 상황을 다룹니다. 차이가 나오면 차이가 유지되는 행만 남겨 재현용 `fixture.json`을 만듭니다. 전용 시험 DB에서 실행합니다.

```text
python skills/semantic-crosscheck/scripts/sxc.py counterexample --reference-sql examples/counterexamples/nulls-reference.sql --candidate-sql examples/counterexamples/nulls-candidate.sql --scenario nulls --seed 7 --out .sxc
```

- **차이를 찾으면 `fail`이고 종료 코드는 1입니다.** 반례를 찾았다는 정상적인 결과입니다. 같은 명령에 `--replay .sxc/counterexample/fixture.json`을 추가하면 재현합니다.
- **정해진 횟수 안에서 찾지 못하면 `not_run`입니다.** 두 SQL이 같다는 증명이 아닙니다.
- **쿼리 오류는 반례로 세지 않습니다.**
- **SQL은 합성한 표만 읽을 수 있습니다.** `part`·`bom_line`·`sales_order`·`stock`이거나 `--witness-schema`로 선언한 표입니다. 다른 표, 스키마를 붙인 이름, `:date_from` 같은 파라미터가 있으면 실행하기 전에 거부합니다. 종료 코드는 2입니다. 내 gold SQL을 비교하려면 사본에서 스키마 이름을 지우고 파라미터 자리에 값을 씁니다.
- 줄인 데이터가 행을 하나씩 더 지울 수 없는 상태인지, 전체에서 가장 작은지는 구분해서 적습니다.
- 일반 검증 파이프라인의 최종 판정(`report`)과 구분해서 읽습니다.

나머지 기능은 옵션으로 고릅니다. 입력 형식과 상한은 [반례 생성 안내](../skills/semantic-crosscheck/references/counterexamples.md)에 있습니다.

| 하려는 일 | 옵션 | 알아 둘 것 |
|---|---|---|
| 반례를 더 줄이기 | `--shrink-strategy structured` | 외래 키로 이어진 행 묶음을 지우고 키가 아닌 값을 단순하게 바꿉니다. 불일치와 무결성을 유지한 변환만 받아들입니다. 기본은 `rows`입니다. |
| 선언한 제약을 지키는 데이터만 쓰기 | `--constraints FILE` | PK·UNIQUE·NOT NULL·FK·CHECK를 적은 파일입니다. 재현할 때도 같은 파일이 필요합니다. 실제 운영 DB의 제약을 증명하지는 않습니다. |
| 선언한 타입과 값 목록에서 데이터 만들기 | `--witness-schema FILE` | `python -m pip install -r requirements/witness.txt`가 필요합니다. `--scenario`를 대신합니다. |
| 제약 밖의 데이터에서도 비교하기 | `--constraint-audit FILE` | 선언한 제약 안과, 일부러 완화한 제약 밖을 따로 탐색합니다. 제약 밖의 불일치는 `not_run` 진단입니다. `--constraints`와 `--witness-schema`를 함께 줍니다. [제약 감사](constraint-audit.md) · [합성 COUNT 예제](../examples/constraint-audit/) |
| 정답 SQL 없이 BOM 계산 검사하기 | `--metamorphic-sql FILE` | 아래 [BOM 변환 검사](#bom-relations) |
| 작은 BOM을 빠짐없이 검사하기 | `--scenario bom_exhaustive` | 아래 [BOM 변환 검사](#bom-relations) |
| 변이를 합성 데이터에서 구분하기 | `--mutation-operator NAME`, `--gold-sql FILE` | 아래 [변이와 OWL 합성 예제](#synthetic-examples) |

`--witness-schema`에서 반례가 나오지 않거나, 가능한 데이터가 없거나(UNSAT), 시간이 초과되거나, 풀이기 Z3이 없는 것은 모두 통과가 아닙니다. 풀이 시간은 `--solver-timeout-ms 3000`으로 정합니다. 반례는 실제 PostgreSQL에서 비교해 확인합니다.

`--witness-schema`와 `--constraint-audit`은 `--mutation-operator`·`--metamorphic-sql`과 함께 쓸 수 없습니다.

<a id="bom-relations"></a>
### BOM 변환 검사

SQL 하나가 BOM의 소요 수량을 맞게 계산하는지, 정답 SQL 없이 검사합니다. 데이터를 정해진 방법으로 바꾸면 답이 어떻게 바뀌어야 하는지 미리 알 수 있기 때문입니다(메타모픽 검사).

```text
python skills/semantic-crosscheck/scripts/sxc.py counterexample --metamorphic-sql examples/counterexamples/bom_diamond-reference.sql --scenario bom_exhaustive --out .sxc
```

- 바꾸는 방법은 네 가지입니다. 여러 경로로 만나는 부품을 따로 펼치기, 연결 하나의 수량을 배로 늘리기, 상관없는 부품 묶음을 더하기, 연결 중간에 수량 1인 부품을 끼우기입니다.
- 답은 정확한 십진수로 비교합니다. 관계가 깨지면 종료 코드 1과 `fixture.json`이 나옵니다. 적용할 수 없는 관계는 `not_run`입니다.
- `--scenario bom_exhaustive`를 주면 작은 BOM 1,743종을 두 가지 부품 이름 배치로 모두 실행합니다(3,486건). 순환이 없고 하나로 이어진 BOM이며, 모양이 같은 것은 하나만 셉니다. 부품은 2~4개, BOM 줄은 1~5개, 같은 두 부품 사이의 줄은 최대 2개, `qty_per`는 1 또는 2입니다. 각 결과를 독립 폐포 검산의 정확한 수량과도 비교합니다(`counterexample:metamorphic:oracle`).
- 허용한 사례를 모두 비교해야 통과합니다. `--constraints`로 제외한 사례는 `not_proven`에 적습니다. 첫 실패에서 멈추거나 한 건만 재현하면 나머지는 `not_run`입니다. `--max-examples`는 생략하거나 3,486 이상이어야 합니다.
- 변환해도 그대로인 오류는 잡지 못합니다. 연결의 방향을 거꾸로 읽거나 다른 수량 열을 쓴 때가 그렇습니다. gold SQL과의 비교를 대신하지 않습니다.

<a id="synthetic-examples"></a>
### 변이와 OWL 합성 예제

```text
python skills/semantic-crosscheck/scripts/sxc.py counterexample --mutation-operator measure_agg_to_max --reference-sql examples/counterexamples/mutation_agg-original.sql --candidate-sql examples/counterexamples/mutation_agg-mutant.sql --gold-sql examples/counterexamples/mutation_agg-gold.sql --constraints examples/counterexamples/constraints.json --out .sxc
python skills/semantic-crosscheck/scripts/sxc.py reason --config crosscheck.toml --synthetic-witnesses
```

첫 명령은 원본 SQL과 일부러 바꾼 SQL을 비교합니다. 차이를 찾으므로 `fail`과 종료 코드 1이 정상입니다.

- `--mutation-operator`는 V4의 9개 연산자 이름을 받습니다.
- `--gold-sql`을 함께 주면, 원본과 기준 SQL이 일치할 때만 기준 SQL이 변이를 검출했다고 기록합니다.
- 실제 Cube 모델의 변이와 대응하는지는 따로 확인해야 합니다. 실제 데이터의 V4 판정은 바꾸지 않습니다.

둘째 명령은 설정에 정의한 분류를 작은 합성 데이터로 검사합니다. 분류에 드는 예와 들지 않는 예를 HermiT, SQL, 따로 정한 기대 결과로 견줍니다.

- 실제 데이터에서 비어 있는 분류의 `not_proven`은 그대로 남습니다.
- 분류에 들지 않았다는 것을 명시적인 부정으로 해석하지 않습니다.
- 실제 열 자료형 전체를 검증하지는 않습니다.
