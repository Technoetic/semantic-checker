# 검증 한계와 not_proven

**통과(PASS)는 이 데이터에서 수행한 검사들이 불일치를 찾지 못했다는 뜻입니다.** 모든 업무 규칙의 정확성이나 일반적인 모델의 무결성을 보증하지 않습니다.

통과한 검사가 증명하지 못한 부분은 콘솔의 `NOT PROVEN` 줄과 `result.json`의 `not_proven`에 나옵니다. 처음 보는 말은 [용어](concepts.md#terms)에 있습니다.

<a id="not-proven"></a>
## 통과가 증명하지 못하는 것

### 두 쪽이 같은 실수를 하면 일치합니다

**gold SQL과 설정.** 둘에 같은 오류가 있으면 일치할 수 있습니다. 같은 명세를 똑같이 잘못 읽은 때가 그렇습니다. 그래서 기준 질의는 생성 객체와 별도로 작성합니다. 근거의 종류 `authored`는 누가 썼는지만 말하며, 그 SQL이 옳다는 뜻은 아닙니다.

**기대 행.** `expect` 단계는 업무 명세에서 쓴 기대 행(`[[gold.expect]]`, `source = "authored"`)을 gold SQL·Cube와 함께 비교합니다. 공유된 실수는 `common_mode`로 실패합니다. 확인하는 범위는 사례가 쓰는 시험용 DB의 행과 사례의 파라미터뿐입니다. 기대 행이 명세를 잘못 옮기면 그 오류는 남습니다.

**생성 계층끼리의 일치.** `generated` 검사는 같은 `crosscheck.toml`에서 만든 두 계층이 이 데이터에서 같다는 것만 보입니다. V3 대부분, `shacl:<id>`, `v5:closure:<h>`, `closure_apply:<h>`가 여기에 듭니다. 지표 필터를 잘못 적은 것 같은 설정의 오류는 두 쪽에 똑같이 들어가므로 잡지 못합니다.

- 이런 오류는 사람이 쓴 gold SQL, [기대 행](../examples/expect-boundaries/fixture-spec.md), [원시 행 독립 검산](measure-oracle.md)으로 점검할 수 있습니다. 원시 행 독립 검산은 따로 실행하는 선택 단계입니다.
- 지표마다 어떤 근거가 있는지는 보고서의 첫 표와 `report.json`의 `metric_evidence`에 나옵니다.

**gold SQL에 옮긴 생성 텍스트.** 출력 스키마 이름, 생성한 관계의 이름, 지표 필터 조건절을 그대로 옮긴 gold SQL은 `generated`로 셉니다. 중간 뷰를 거치거나 식을 바꿔 쓴 의존성은 기본 텍스트 검사가 놓칠 수 있습니다. [뷰 정의를 선언](gold-lineage.md)하면 확인된 간접 참조는 `generated`로 세고, 해석하지 못한 경로는 독립 근거에서 뺍니다.

**데이터 규칙.** 선택 단계 [`data-rules`](data-rules.md)는 규칙을 PostgreSQL과 Python으로 따로 평가합니다. 두 평가는 같은 규칙 파일을 읽습니다. 그래서 일치해도 규칙이나 그 상수가 올바른 업무 규칙이라는 증명은 아닙니다.

- 업무 규칙에서 쓴 예제(`[[rule.example]]`)는 담은 사례만 고정합니다. 예제가 그 오해를 다루지 않으면 `common_mode`로도 드러나지 않습니다.
- 조회 뷰는 검사 시점의 행과만 같습니다. 규칙 상수는 뷰 정의와 `build.sql`에 보입니다.
- 두 정규식 엔진은 같은 시작 위치에서 서로 다른 일치를 고를 수 있습니다. 그 때문에 규칙의 출력이 달라지면 통과가 아니라 불일치(`paths_disagree`)로 남습니다.
- 계층의 노드 키는 한 열이어야 합니다.

### 비교할 것이 없으면 통과합니다

- **빈 층.** 그 종류의 데이터가 없으면 V2가 비교할 대상이 없습니다.
- **0행 비교.** 양쪽 모두 0행인 V1·V2 비교는 통과합니다. 이런 검사는 모두 verify와 report의 `evidence`에 나옵니다. 그중 사람이 쓴 gold SQL의 검사는 report의 `EVIDENCE` 0행 줄에도 나옵니다. 실행한 모든 비교가 0행인 gold 질의에는 `not_proven` 줄이 남습니다.
- **생성 계층끼리의 빈 비교.** 아래 검사는 그대로 통과합니다. 대신 `detail`에 `empty: true`를 남기고 `not_proven` 줄에 이름을 적습니다. `verify.gold_observation = "require"`에서도 판정은 같습니다.
  - pySHACL과 SQL 뷰가 모두 위반 키를 찾지 않은 `shacl:<id>`와 `shacl:pair:<id>`. 내보낸 행이 하나도 없던 검사는 따로 적습니다.
  - OWL과 SQL 모두 폐포 쌍이 없는 `v5:closure:<h>`
  - OWL과 SQL 모두 멤버가 없는 정의 클래스(`v5:defined:<name>`)
  - 키를 하나도 비교하지 않은 `v3:pair:<member>+<member>`
  - 기대 행, gold SQL, Cube가 모두 0행인 `expect` 사례

비교한 행이 있는 바인딩, 층, 파라미터를 더하는 일은 사용자 몫입니다. 원본 표가 비었거나, 계층에 부모와 자식이 모두 있는 행이 없거나, 지표에 값이 하나도 없던 실행은 통과가 아니라 `not_run`입니다([근거의 종류 읽기](reference/results.md#evidence-kinds)).

### 계층의 층에서는 값을 몇 개만 골라 비교합니다

gold 질의의 파라미터를 계층의 층(`strata`)에서 고르면, V2는 층마다 `verify.sweep_k`(기본 40)를 층의 수로 나눈 만큼(올림)만 비교합니다. 다시 실행하면 같은 값입니다. 층에 값이 더 있으면 gold 질의마다 `not_proven` 한 줄이 몇 개 가운데 몇 개를 비교했는지 알리고, 검사의 `detail`에 층의 크기(`stratum_size`)가 남습니다. 비교하지 않은 값에서만 나타나는 불일치는 놓칠 수 있습니다. `sweep_k`를 늘리면 더 많이 비교하며, 값마다 gold 질의와 Cube 질의가 하나씩 늘어납니다.

### 키가 많으면 지표 쌍은 표본만 비교합니다

지표 두 개를 함께 묻는 V3 검사는 키가 2,000개를 넘으면 2,000개를 골라 비교합니다. 다시 실행하면 같은 표본입니다. 표본 밖의 불일치와 NULL 키 그룹은 놓칠 수 있습니다.

- 완전한 표본에는 95% 탐지 한계(`d95_keys`)를 함께 알립니다. 틀린 키가 이 수 이상이면 95% 확률로 찾는다는 뜻입니다. 틀린 키가 표본 순서와 무관하다고 가정한 값입니다.
- `verify.pair_key_budget`(기본 2000)을 키의 수까지 올리면 모든 키와 NULL 그룹을 최대 2,000키씩 나눠 비교합니다. 키를 메모리에 담으며, 조회 시간 제한을 넘으면 오류가 됩니다.
- 원본에 해당 행이 없는 키는 Cube의 답에서도 빠집니다. 0.68.0부터 `verify`는 빠진 키에 정말 행이 없는지 PostgreSQL에서 Cube 질의 앞뒤로 두 번 읽습니다(`v3w:pair_witness:<member>+<member>`). 행이 없고 두 지표를 함께 물은 값도 비어 있으면 비교한 키로 셉니다(`no_row_keys`).
- 그 밖의 이유로 빠진 키가 있으면 `not_run`(`keys_not_answered`)입니다. 불일치나 중복이 확인되면 실패입니다.
- 이 확인은 같은 설정의 필터로 읽으므로 필터가 옳다는 증명은 아닙니다. NULL 키 그룹은 다루지 않습니다. `verify.existence_witness = false`로 끄면 빠진 키가 하나라도 있는 검사는 `not_run`으로 남습니다.
- 키의 목록은 시작할 때 한 번 읽습니다. 각 Cube 질의는 서로, 그리고 SQL과 스냅샷을 공유하지 않습니다.

자세한 규칙은 [설계 문서](design.md)의 "V3 query shapes", "Existence witness", "Chunked pair tests"에 있습니다.

### 변이 검사(V4)가 말하지 않는 것

- **동등 변이.** 현재 데이터에서는 모델을 바꿔도 결과가 같은 변이가 있습니다. V4는 이런 변이를 구분하지 못합니다. 결과가 달라질 수 있는데도 아무 검사도 실패하지 않은 변이는 V4 실패로 보고합니다.
- **처음 실패한 항목만 압니다.** V4는 처음 실패한 항목에서 멈춥니다. 그래서 `detection`은 그 항목의 종류만 말합니다.
- **다시 실행하는 범위가 좁습니다.** V1은 첫 바인딩, V2는 층마다 처음 `verify.mutant_bindings`개의 바인딩만 다시 실행합니다. `detection`은 이 바인딩에 대해서만 정확합니다.
- **facet의 범위.** facet은 gold 질의가 비교할 수 있는 지표·계층의 한 부분입니다. 지표, 계층, 모델의 조인, 분류 열만 다룹니다. 그 밖의 엔터티 차원은 이름을 대지 않습니다.
- **변이가 없는 facet.** `max_depth`, `pairs`, 조상 cube, 노드 조인, 분류 열에는 망가뜨리는 연산자가 없습니다. 값이 있는 행의 비교로만 근거를 얻습니다.
- **값이 있는 행의 비교.** 값이 있는 행을 비교했다는 것은 틀린 값이 드러난다는 뜻이 아닙니다. 표본 행에서 틀린 값이 맞는 값과 같을 수 있습니다.

### SQL로만 검사하는 규칙

`sql_violation`으로 적은 데이터 규칙은 SHACL로 옮기지 않고 SQL로만 검사합니다. 선택 항목 `verify.shacl_pairs = true`를 켜면 일부를 SHACL과도 비교합니다(`shacl:pair:<id>`).

- 다른 제약 없이 전체가 정확히 `t.<a> <op> t.<b>`(`>`·`>=`·`<`·`<=`)인 규칙만 비교합니다. 주석, 형 변환, 식, `=`, `<>`가 있는 규칙은 계속 SQL로만 검사합니다.
- 두 열은 `smallint`·`integer`·`bigint`·`numeric`이고, NaN과 무한대가 없고, 대상 키가 중복되지 않아야 합니다. 아니면 `not_run`입니다.
- `not_run`인 쌍 검사가 있으면 `reason`과 `report`는 통과할 수 없습니다. 열 형식이나 데이터를 고치거나 `verify.shacl_pairs = false`로 끕니다.
- 통과는 이 스냅샷에서 pySHACL과 SQL 뷰가 같은 행을 가리킨다는 뜻입니다. 규칙이 옳다는 증명은 아닙니다.
- `[ontology]`가 없고 모든 규칙이 SHACL로 옮길 수 없는 `sql_violation`이면 `report`는 `reason`을 요구하지 않습니다. 대신 SQL로만 검사했다는 줄을 `not_proven`에 남깁니다.

### 합성 예제와 선택 단계

- 합성 SQL·OWL 예제는 지정한 SQL의 차이와 합성 그래프의 논리만 검사합니다. 실제 Cube 변이와의 대응, 실제 열 자료형, 업무 규칙 전체의 정확성은 따로 확인해야 합니다.
- 설치하지 않은 구성 요소와 실행하지 않은 선택 단계는 아무것도 확인하지 않습니다.

<a id="data-changes"></a>
## 데이터가 바뀌면

- 통과는 검사한 때의 데이터에만 해당합니다. `report`는 단계가 기록한 원본 데이터를 지금 데이터와 견줍니다. 달라졌으면 그 단계를 통과로 세지 않습니다([통과한 뒤에 바뀐 것](reference/results.md#changed-after-the-check)).
- PostgreSQL과 Cube의 모든 세션이 스냅샷 하나를 공유하지는 않습니다. 검사하는 동안에는 데이터를 바꾸지 않습니다.
- 단계의 시작과 끝 사이에 바뀌었다가 되돌아온 데이터는 보지 못합니다.
- 데이터 버전을 따로 관리하면 단계를 그 버전에 묶을 수 있습니다([데이터의 버전](data-versions.md#data-binding)).

<a id="size-limits"></a>
## 크기의 한도

| 무엇 | 한도 | 한도를 넘으면 |
|---|---|---|
| 계층 폐포의 독립 검산 `v3:closure_oracle:<h>` | 원본 관계 1,000,000줄, 노드 200,000개, 폐포 2,000,000쌍, 그리고 계산 횟수. `verify.closure_max_*`로 바꿉니다. | `not_run`. 표본 통과로 대신하지 않습니다. |
| Cube의 답 | 질의마다 50,000행 | 오류. 부분 비교로 통과시키지 않습니다. |
| 층마다 비교하는 값 | `verify.sweep_k`(기본 40)를 층의 수로 나눈 수 | 층의 일부만 비교 |
| 지표 쌍의 키 | 2,000개. `verify.pair_key_budget`으로 바꿉니다. | 표본 2,000개만 비교 |
| SHACL로 내보내는 행 | 200,000행. `verify.shacl_max_rows`로 바꿉니다. | `not_run` |
| OWL의 개체 | 50,000개. `verify.owl_max_individuals`로 바꿉니다. | `not_run` |

폐포 검산의 한도는 네 설정으로 바꿉니다. `[verify]`의 `closure_max_lines`·`closure_max_nodes`·`closure_max_pairs`·`closure_max_operations`입니다. 기본값의 10배까지 올릴 수 있습니다. 한도를 넘을 계층이 있으면 `WARN` 줄이 먼저 알리고 충분한 값을 말합니다. `doctor`는 줄과 노드의 수만 보고, `build`는 폐포의 쌍과 계산 횟수까지 네 가지를 모두 봅니다.

가상 데이터로 두세 번씩 재 본 시간과 메모리입니다.

| 계층 | 관계 | 노드 | 폐포 쌍 | 검산 시간 | Python 메모리 |
|---|---|---|---|---|---|
| 12단계까지 내려가는 BOM | 105,000 | 15,600 | 901,322 | 10~18초 | 0.2 GB |
| 기본 한도에 가까운 계층 | 997,680 | 198,784 | 1,967,880 | 36~73초 | 0.7 GB |

첫째 계층으로 실행한 전체 파이프라인은 세 번 재어 4분 51초에서 7분 48초 사이였습니다. 잰 조건과 `reason`의 시간은 [설정 레퍼런스](../skills/semantic-crosscheck/references/config.md#how-large-a-hierarchy-may-be)에 있습니다.

두 끝의 키 자료형이 다르거나 Python이 PostgreSQL과 똑같이 비교할 수 없는 자료형이면 독립 검산은 `not_run`입니다. 이때도 `doctor`와 `build`가 먼저 알립니다. 순환을 보고만 하는 설정(`on_cycle = "report"`)에서는 순환에 든 연결을 지운 뒤 비교합니다.

V4는 변이마다 Cube 프로세스를 새로 시작하므로 `verify`가 오래 걸립니다.

<a id="supported"></a>
## 지원하는 모델과 실행 환경

- **지표의 종류.** `crosscheck.toml`의 지표는 `sum`, `count`, `min`, `max`, `avg`, `count_distinct`입니다. 다른 지표로 만드는 `combine`(더하고 빼기)과 `ratio`(비율)도 있습니다. 지표 하나는 표 하나의 열을 읽고, 키로 찾은 [다른 표의 열](../skills/semantic-crosscheck/references/config.md#looking-up-another-table)도 필터나 단위 환산에 씁니다. 그 밖의 식, 두 열을 견주는 필터, 키로 찾을 수 없는 행은 [뷰에 담아](../skills/semantic-crosscheck/references/config.md#what-still-needs-a-view) 씁니다. 최근 30일처럼 움직이는 기간, 날마다의 누계, 앞 달과 견준 값은 행을 기간마다 되풀이하는 [뷰로](../skills/semantic-crosscheck/references/config.md#moving-windows-and-earlier-periods) 만듭니다. 중앙값과 백분위수, 합계끼리 곱한 값은 지원하지 않습니다.
- **`real`과 `double precision` 열.** 합계·최솟값·최댓값의 마지막 자릿수가 Cube와 PostgreSQL에서 다를 수 있고, 합은 더하는 순서에 따라 달라집니다. 그래서 데이터가 옳아도 비교가 실패할 수 있습니다. 열을 `numeric`으로 바꾼 뷰를 엔터티의 `table`로 쓰고, gold SQL도 그 뷰를 읽게 합니다. 한쪽만 바꾸면 차이가 남습니다.
- **gold 질의의 파라미터.** 값을 바꿔 가며 도는 파라미터는 질의마다 하나입니다. 여러 파라미터는 `param_sets`에 적습니다. [조합 범위](parameter-pair-coverage.md)를 선언하면 실제 V2 비교에서 확인된 쌍과 남은 쌍을 볼 수 있습니다.
- **gold 질의의 날짜.** `timeDimensions`의 날짜 범위는 `dateRange`로 적습니다. 기간별로 묶으려면 `granularity`에 `day`·`week`·`month`·`quarter`·`year` 가운데 하나를 적고, `map`에는 `<cube>.<시간 차원>.<granularity>`로 적습니다.
- **계층에 이은 지표.** `closure_join`에는 정확히 하나의 계층이 필요합니다. 여러 키의 값을 더할 수 없는 `avg`·`count_distinct`·`ratio`에는 쓸 수 없습니다.
- **OWL.** OWL은 적혀 있지 않은 것을 거짓으로 보지 않습니다(열린 세계 의미론). 그래서 SQL과 의미가 맞는 지원 정의만 비교합니다. 범용 RDF/OWL 가져오기·동기화 서비스는 제공하지 않습니다.
- **Cube의 응답 형식.** 응답이 약속된 형식이 아니거나 요청한 멤버가 빠져 있으면 `error`입니다. 빈 결과, NULL, 0으로 읽지 않습니다. 멤버가 있고 값이 NULL인 것은 허용합니다. V4는 이런 응답을 받은 항목을 한 번 재시도합니다. 다시 그러면 변이를 `suite_error`(판정 보류)로 남기고 검출로 세지 않습니다. 오류의 종류는 [자주 틀리는 곳](../skills/semantic-crosscheck/references/pitfalls.md)에 있습니다.
- **이름.** 소문자 SQL 이름만 지원합니다. 인용한 혼합 대소문자 이름은 지원하지 않습니다.
- **버전.** Cube는 1.8.47로 고정합니다. `crosscheck.toml`을 쓰는 단계는 PostgreSQL 17 이전 버전을 지원하지 않습니다. `check-model`은 13부터 실행됩니다.
- **접속.** 클라이언트 인증서는 지원하지 않습니다.
