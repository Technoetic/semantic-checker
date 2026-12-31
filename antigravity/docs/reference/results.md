# 결과 읽기

단계 결과(`result.json`)와 `report`의 화면을 읽는 법입니다. 무엇을 증명하지 못하는지는 [검증 한계와 not_proven](../limits.md)에 있습니다.


각 단계의 `result.json`에는 `status`, `checks`의 ID·상태·`config_ref`·건수 정보, `not_proven`, `next_safe_action`이 들어갑니다.

```mermaid
flowchart TD
    A["report가 필수 단계와 검사 확인"] --> B{"오류 error?"}
    B -->|"있음"| E["ERROR · exit 1"]
    B -->|"없음"| C{"실패 fail?"}
    C -->|"있음"| F["FAIL · exit 1"]
    C -->|"없음"| D{"미실행·누락<br/>또는 오래된 결과?"}
    D -->|"있음"| N["NOT RUN<br/>exit 1"]
    D -->|"없음"| P["PASS · exit 0<br/>not_proven<br/>범위도 확인"]
    classDef blocked fill:#fff1f2,stroke:#e11d48,color:#881337
    classDef passed fill:#f0fdf4,stroke:#16a34a,color:#14532d
    class E,F,N blocked
    class P passed
```

| 표시 | 어떻게 읽는가 |
|---|---|
| `error` / `fail` | 검사 자체의 오류 또는 조건 불충족 |
| `not_run` | 실행하지 못했거나 제외된 검사 · **통과로 바뀌지 않음** |
| `not_proven` | 통과한 검사가 증명하지 못한 부분 · 판정과 함께 제시 |
| `config_ref` | 검사가 속한 `crosscheck.toml` 항목. `v1:`·`v2:`에서는 차이를 알아낸 gold 질의이고 그 질의가 옳을 수도 있으므로, 먼저 고칠 곳은 `next_safe_action`에서 확인 |
| `WARN` | `severity = "warning"`인 규칙을 어긴 행이 있음(`violations=<건수>`). 검사는 통과이고 종료 코드도 그대로이며, 규칙을 검사한 단계와 `report`가 콘솔에, `report.md`가 `## Warnings`에 한 줄로 알림. 0.68.0부터 `cube`는 지표의 필터 값과 대소문자나 앞뒤 공백만 다른 행의 수도 같은 줄로 알림(`cube:filter_spelling:<measure>:<column>`). `doctor`와 `build`도 0.68.0부터 `verify`가 다시 계산하지 못할 계층(한도를 넘는 크기, 비교할 수 없는 키 자료형, 부동소수점 수량)을 `WARN` 줄로 미리 알림. 크기는 `doctor`가 줄과 노드만, `build`가 쌍과 계산 횟수까지 봄. 이 두 단계의 줄은 판정을 바꾸지 않으며 `report`와 `result.json`에는 나오지 않고, 고칠 내용은 다음 단계(`next_safe_action`)에도 적힘 |
| `mismatched_columns` | gold 질의와 Cube의 값이 다른 열과 행 수. 콘솔과 `report.md`에 `on_hand=12, consigned=3`처럼 많은 순서로 다섯 개까지 표시 |
| `next_safe_action` | 원인을 처리하고 다음에 수행할 행동. gold 비교가 실패하면 차이가 난 열의 값을 정하는 설정 항목(`measures.<m>`, `hierarchies.<h>`, `entities.<e>`)과 gold SQL에 먼저 견줄 설정 키를 말하고, 다른 gold 질의가 그 항목을 확인했으면 `gold[i]`를 말함. 노드 엔터티의 키로 찾은 값이 하나도 없거나 모두 다르면 `entities.<e>.key`를 맨 앞에 말함(V3 없이 좁힌 실행에서는 그 키를 찾는 열이 서로 다를 때만). 어느 쪽이 틀렸는지는 비교만으로 알 수 없음([예](#gold-difference)) |

판정 우선순위는 **error → fail → not_run → 모두 pass**입니다. 자원 제한을 넘긴 SHACL·OWL도 `reason=resource_limit`과 명시적 `not_run`을 남깁니다. `--only`·`--gold`·`--hierarchy`·`--rule`로 좁힌 실행을 전체 검증의 완료 근거로 사용하지 않습니다.

`report`는 `build`·`cube`·`verify`를 요구합니다. 설정에 `[ontology]`가 있거나 `reason`이 SHACL로 비교할 수 있는 `[[shapes]]` 항목이 있으면 `reason`도 필요합니다. `[ontology]` 없이 모든 항목이 SHACL로 나타낼 수 없는 `sql_violation`이거나 `[[shapes]]` 항목이 없으면 비교할 것이 없으므로 요구하지 않습니다. 0.67.0부터 이때 `build`는 다음 단계로 `cube`를 알려 주고, `report`는 `reason`을 실행했든 안 했든 그런 규칙마다 SQL로만 검사했다고 `not_proven`에 한 번씩 적습니다. 의존 단계보다 먼저 실행한 결과는 오래된 것으로 처리합니다: `build`는 `demo` 뒤, `reason`·`cube`는 `build` 뒤, `verify`는 `build`·`cube` 뒤에 실행합니다. 검사를 마치지 못하고 멈춘 단계는 `why=stopped`로 알리고, 그 단계에서 먼저 할 일을 `next:` 줄에 적습니다(0.68.0부터). 선택 단계인 `doctor`·`demo`도 실행 결과가 실패이면 보고서를 실패시킵니다.

> [!IMPORTANT]
> 설정과 gold SQL의 fingerprint가 바뀌면 관련 결과는 `why=inputs_changed`로 오래된 상태가 됩니다. fingerprint는 파일의 모든 바이트로 계산하므로 주석이나 줄 끝 문자(CRLF·LF)만 바뀌어도 해당합니다. 파일을 이전 내용으로 되돌리면 다시 실행하지 않아도 그 결과가 유효합니다. 데이터 버전은 선택 설정 [`source.data_revision_sql_file`](../../skills/semantic-crosscheck/references/config.md#source)로 연결할 수 있지만, **PostgreSQL·Cube의 모든 세션이 하나의 MVCC snapshot을 공유하지는 않습니다.** 한 번의 검증 동안 입력 데이터를 안정적으로 유지해야 합니다.

<a id="changed-after-the-check"></a>
## 통과한 뒤에 바뀐 것

0.67.0부터 `build`·`reason`·`cube`·`verify`는 무엇을 검사했는지도 결과에 남깁니다(`origin`: 데이터베이스, 원본 데이터, 생성한 테이블·뷰·파일). `report`는 지금 상태를 다시 읽어 기록과 견주고, 다른 단계는 통과로 세지 않습니다. 이때 `stage:<name>`에는 `reason=stale`과 이유(`why`), 달라진 설정 항목·파일(`names`)이 나옵니다.

| `why` | 무엇이 달라졌나 | 할 일 |
|---|---|---|
| `data_changed` | 단계가 읽은 원본 행이나 원본 뷰의 내용 | `build`부터 모든 단계를 다시 실행 |
| `generated_tables_changed` | 폐포 테이블이나 생성한 뷰를 `build`가 아닌 다른 것이 바꾸거나 지움 | `build`부터 모든 단계를 다시 실행 |
| `generated_files_changed` | `build/`나 `cube/model/`의 파일을 고치거나 지움, 또는 `cube/model/`에 파일을 더함. 어느 단계도 읽지 않는 `build/fk_review.sql`은 세지 않으므로 고치거나 지워도 됨 | 표시된 단계부터 다시 실행. `cube/model/`에서 고치거나 더한 `.yml`·`.yaml` 파일은 다음 할 일에 나온 대로 먼저 다른 곳으로 옮김(그대로 두면 `cube`가 멈춤). 생성한 파일이 아니라 `crosscheck.toml`을 고침 |
| `database_changed` | 지금 변수가 가리키는 DB가 검사한 DB가 아니거나, 단계마다 다른 DB에서 실행함 | 변수를 바로잡고 `report`를 다시 실행하거나, 쓰려는 DB에서 모든 단계를 다시 실행 |
| `database_unreachable` | DSN 변수는 있는데 DB에 연결할 수 없음 | 서버를 켜거나 변수를 바로잡고 `report`를 다시 실행 |
| `data_unverified` | 시간 제한이나 권한 때문에 읽지 못해 견줄 수 없거나, 결과에 기록이 없음 | `source.statement_timeout_ms`를 늘리거나 조회 권한을 주거나 `source.data_fingerprint = "disclose"`로 두고, `build`부터 다시 실행 |

- 행의 순서, 인덱스, `VACUUM`, 아무 데서도 쓰지 않는 열의 추가와 개명은 바뀐 것으로 보지 않습니다.
- 단계가 실행되는 동안 원본이 바뀌면 그 단계가 어느 항목인지 `NOT PROVEN` 줄로 알립니다. 그때 비교까지 실패했다면 설정이나 gold SQL을 고치기 전에, 바뀌지 않는 DB 사본에서 단계를 다시 실행합니다.
- 계속 바뀌는 DB에서는 `[source] data_fingerprint = "disclose"`로 두면 통과를 막지 않고 달라진 항목만 `NOT PROVEN` 줄로 알립니다. `"off"`는 원본 데이터를 읽지 않습니다. 무엇을 견주고 무엇을 보지 못하는지는 [설정 레퍼런스](../../skills/semantic-crosscheck/references/config.md)의 "What a pass belongs to"에 있습니다.
- DSN 변수가 없으면 `report`는 DB에 연결하지 않고 저장된 결과만으로 판정하며, 그 뒤에 바뀐 것은 알 수 없다는 `NOT PROVEN` 줄을 남깁니다.
- 0.68.0부터 `--universe`로 고른 선택도 견줍니다. 선택지는 같은 `crosscheck.toml`에서 다른 값을 내기 때문입니다. 다른 선택으로 만든 결과, 또는 한쪽만 `--universe`를 쓴 결과는 `why=universe_changed`로 표시하고 통과로 세지 않습니다. `report`와 `report-audit`에도 단계를 실행할 때와 같은 `--universe ID`를 주면 됩니다. 그 판정은 고른 선택에 대한 것이며, 선택하지 않은 설정 자체는 판정하지 않았다는 `NOT PROVEN` 줄이 함께 나옵니다.
- 결과 파일에는 서명이 없어 누구나 손으로 통과한 결과를 만들 수 있습니다. **전달받은 결과 폴더는 근거가 아니므로** 단계를 직접 실행해 확인합니다.

<a id="evidence-kinds"></a>
## 근거의 종류 읽기

0.23.0부터 모든 검사에는 근거의 종류가 하나 있습니다. 종류는 검사가 비교하는 두 쪽이 무엇인지를 말할 뿐, 어느 쪽이 옳다는 뜻은 아닙니다. 판정 규칙과 전체 표는 [설계 문서의 Evidence kinds](../design.md#evidence-kinds)에 있습니다.

| 종류 | 두 쪽 | 예 |
|---|---|---|
| `authored` | 한쪽이 사람이 쓴 gold SQL의 행이며, 그 SQL에 생성한 텍스트가 그대로 들어 있지 않음. 누가 썼는지만 말하며 gold SQL이 옳거나 설정과 독립이라는 뜻은 아님 | `v1:<gold>`, `v2:<gold>:<stratum>` |
| `recomputed` | 한쪽을 생성기 모듈을 가져오지 않는 엔진 코드가 원본 행에서 다시 계산. 생성기 코드와 독립일 뿐 설정 항목과 독립은 아님 | `v3:closure_oracle:<h>` |
| `generated` | 두 쪽 모두 `crosscheck.toml`에서 생성기로 만들었거나, 한 생성 계층을 자기 자신과 비교. 두 번째 엔진(HermiT)을 써도 입력을 생성기가 만들면 여기에 속함 | `v3:closure_oracle:<h>`를 뺀 `v3:*`, `shacl:<id>`, `v5:closure:<h>`, `closure_apply:<h>` |
| `structural` | 한쪽뿐: 데이터·설정·환경·제공된 모델에 대한 규칙, 실행 범위의 기록 | `shape:<id>`, `cube:meta`, `scope:v1` |
| `mutation` | V4 변이 검사. 무엇이 변이를 검출했는지는 `detection`에 따로 기록 | `v4:<operator>:<target>` |

gold SQL에 생성한 텍스트가 그대로 있으면(출력 스키마 이름, 생성한 관계의 이름 `<h>_closure`·`<h>_cycles`·`v_shape_<id>`·`v_rule_<id>`·`v_rules_subjects`, 지표 필터의 조건절을 그대로 옮긴 것) 그 gold 질의의 `v1`·`v2` 검사는 generated로 세고, verify가 무엇이 일치했는지 `not_proven` 줄로 알립니다. 규칙 뷰는 일치한 글자 대신 항상 한 항목 `relation:v_rule_*`로 적고, 대소문자는 ASCII 범위에서만 같게 봅니다. 표현을 바꿔 옮긴 복사는 찾지 못합니다.

**V4의 `detection`.** V4 suite는 사람이 쓴 gold 항목을 먼저, 생성한 텍스트가 있는 gold 항목을 그다음, V3 항목을 마지막에 실행하고 처음 통과하지 않은 항목에서 멈춥니다. `v4:<operator>:<target>` 검사의 detail에는 `killed_by`(처음 실패한 항목)와 함께 `detection`, `facet`(연산자가 바꾸는 부분), `gold_comparing`(그 facet을 비교하는 사람이 쓴 gold 질의)이 있습니다.

| `detection` | 뜻 |
|---|---|
| `authored` | 다시 실행한 사람이 쓴 gold 항목이 변형 모델에서 실패함. gold 질의가 이 변화를 검출했다는 표시는 이것뿐 |
| `generated_only` | 다시 실행한 사람이 쓴 gold 항목은 모두 통과했고, 생성 계층끼리의 검사(V3 항목 또는 생성한 텍스트가 있는 gold 항목)만 실패함. 기본 모드에서는 verify가 연산자별 처방을 담은 `not_proven` 줄을 남기고, `"require"` 모드에서는 그 줄 대신 검사가 `fail`이 되어 다음 할 일을 알림(suite 항목이 빠졌으면 `not_run`과 그 사실을 적은 줄) |
| `unattributed` | 어떤 근거 규칙도 분류하지 못한 항목이 실패함 |
| `none` | 실패한 항목이 없음(변이가 살아남음) |

다시 실행하는 항목은 V1의 첫 바인딩과 층마다 처음 `verify.mutant_bindings`개의 바인딩뿐이므로, `generated_only`는 이 바인딩에 대해서만 정확합니다. suite가 처음 실패한 항목에서 멈추므로 그 뒤의 항목도 검출했을지는 알 수 없습니다.

**report의 `EVIDENCE` 줄.** verify 결과가 있으면 `report`는 `report.json`에 `evidence` 키, `report.md`에 `## Evidence` 절을 쓰고, 콘솔의 `NOT PROVEN` 줄 뒤·`next:` 앞에 `  EVIDENCE  `로 시작하는 줄을 출력합니다(`--quiet`이면 출력하지 않음). 판정은 바꾸지 않습니다. 줄에는 다음이 나옵니다.

- 종류별 검사 수(통과/전체)와, authored 검사 중 양쪽 모두 0행을 비교한 수
- 변이: 선택한 연산자 수, 사람이 쓴 항목이 검출한 수, 생성 계층끼리의 검사만 검출한 수와 그 검사 ID, 귀속하지 못한 수, `verify.accepted_gaps`로 허용한 수, 살아남은 수, 판정하지 못한 수, 이 데이터에서 동등한 수, 적용할 수 없는 수
- facet: 사람이 쓴 gold SQL이 값이 있는 행으로 비교한 수, 사람이 쓴 항목의 변이 검출로 더해진 수, 사람이 쓴 근거가 없는 facet과 그 이유
- 사람이 기대 행(`[[gold.expect]]`, `source = "authored"`)을 적은 gold 질의 수. 이 행은 별도 단계 `expect`가 비교합니다. gold SQL과 `crosscheck.toml`이 같은 실수를 담고 있으면 파이프라인의 단계는 모두 통과합니다. 그런 실수는 둘과 따로 쓴 것에서만 드러나며, 이 기대 행과 SUM·COUNT 하나를 따로 정의하는 `measure-oracle`이 그 예입니다
- 독립된 근거가 없는 규칙: `[[shapes]]`와 `ontology.no_children` 항목의 수와 이름(다섯 개까지). 한 규칙의 SQL 뷰·SHACL·OWL 검사가 모두 같은 항목을 읽으므로, 규칙이 너무 느슨하거나 빠져 있어도 통과합니다
- 0행: 양쪽 모두 0행을 비교한 authored 검사(이름이 `empty`인 층의 것은 따로), 모든 비교가 0행이었던 gold 질의, 생성한 텍스트가 있는 gold SQL

facet은 지표·계층·`ontology.class_column`에서 gold 질의가 비교할 수 있는 한 부분입니다(예: `m_<m>.value`, `m_<m>.ts`, `<h>_closure.qty`, 노드 cube와 지표의 조인 `<node>+m_<m>`; 모델의 어느 엔터티 cube에도 분류 열이 없으면 `*.<class_column>` 하나가 `not_in_model` 빈틈으로 남음). 행을 비교했어도 gold 쪽 값이 모두 NULL·0·빈 문자열이면 비교한 것으로 세지 않습니다. 값이 있는 행을 비교했다는 것도 틀린 값을 잡아낸다는 뜻은 아니며, 변화를 보았다는 근거는 사람이 쓴 항목의 변이 검출뿐입니다. 그래서 0.68.0의 `m_<m>.value[scale]`처럼 대괄호가 붙은 facet(값이 의존하는 설정 하나)은 값이 맞는 것만으로는 채워지지 않고, 그 설정을 바꾼 변이를 사람이 쓴 gold 질의가 검출했을 때만 채워집니다. facet은 범위를 좁히지 않은 verify 실행에서만 판정하고, 좁힌 실행에서는 `not judged (narrowed verify run)`으로 나옵니다.

**값이 하나도 없던 지표.** 0.67.0부터 범위를 좁히지 않은 verify 실행은 두 모드 모두 `gold_values` 검사 하나를 더합니다. gold 질의가 비교하는 지표인데 어느 비교에서도 값이 없었으면 `not_run`(`no_values_compared`)이고, `empty`에 그 지표의 이름이 나옵니다. 표가 비었거나 필터가 고르는 행이 없으면 Cube는 NULL을 돌려줍니다. gold SQL은 `coalesce(..., 0)`으로 0을 쓰고 `zero_if_null`은 둘을 같다고 보므로, 나머지 검사는 아무것도 비교하지 않은 채 모두 통과합니다. 행이 있는데 합이 0이면 Cube가 0을 돌려주며, 이것은 값으로 셉니다. 이미 아는 상태라면 `verify.accepted_gaps`에 `measures.<m>`을 적습니다. 그러면 검사는 통과하고 `not_proven` 줄이 남습니다. 지표만 적고 gold 질의·규칙·계층·데이터 규칙 뷰는 하나도 적지 않은 설정에서도 이 검사가 `not_run`(`no_gold_queries`)입니다. 비교한 두 쪽이 모두 같은 설정에서 나와 잘못 적은 열이나 필터가 드러나지 않으므로, gold 질의를 더합니다.

**행이 없는 표.** 0.67.0부터 `build`는 `[entities]`에 적은 표마다 행이 있는지 `source:rows` 검사 하나로 확인합니다. 빈 표가 있으면 `not_run`(`empty_source`)이고, `empty`에 그 엔터티의 이름이 나옵니다. 빈 표에는 규칙에 걸릴 행도 비교할 값도 없어서 나머지 검사가 모두 통과하기 때문입니다. 비어 있는 것이 맞는 표라면 `[entities.<name>]`에 `allow_empty = true`를 적습니다. 그러면 검사는 통과하고 `not_proven` 줄이 남습니다. 0.68.0부터는 계층의 표에 행이 있어도 부모와 자식이 모두 있는 행이 하나도 없으면 이 검사가 `not_run`이고, `empty`에 계층의 이름이 나옵니다. 단계가 없는 목록이 맞으면 `[hierarchies.<name>]`에 `allow_empty = true`를 적습니다.

**고르지 않은 변이 연산자.** `verify.mutation_operators`에 이 설정의 연산자(모든 설정에 있는 아홉 개와, 0.68.0부터 지표의 종류와 설정에 따라 더해지는 것) 가운데 일부만 적으면, 0.67.0부터 두 모드 모두 `verify`와 `report`가 빠진 연산자의 이름을 `not_proven` 한 줄로 알립니다. 그 종류의 변화를 알아채는지는 이 결과로 알 수 없다는 뜻입니다. 빈 목록은 V4 전체를 조용히 빼므로 설정 오류(종료 코드 2)입니다.

**두 가지 모드.** `[verify] gold_observation`의 기본값 `"disclose"`는 알리기만 하고 상태를 바꾸지 않습니다. 예외가 하나 있습니다. gold SQL에 생성한 텍스트가 있으면 그 gold 항목은 V4 suite에서 사람이 쓴 항목 뒤로 가므로, 그런 설정에서는 `killed_by`와 V4 상태가 어느 쪽으로든(`error`·`not_run`이 `pass`로, `pass`가 `error`·`not_run`으로) 달라질 수 있습니다. 선택 값 `"require"`는 알리던 내용을 상태로 바꾸며, 통과를 실패나 `not_run`으로만 바꿉니다. 생성 계층끼리의 검사만 검출한 변이는 `fail`(`generated_only`, `unattributed`)이고 suite 항목이 빠졌으면 `not_run`(`suite_incomplete`), 전체 범위 실행에서는 지표·계층·`ontology.class_column`마다 `gold_evidence:<element>` 검사가 생기며, 모든 비교가 0행인 gold 질의의 통과한 `v1:<gold>`는 `not_run`(`no_rows_compared`)입니다. `error`는 바꾸지 않습니다. `verify.accepted_gaps`에 이미 아는 빈틈(요소, facet, `v4:<operator>:<target>`)을 적으면 그 항목은 실패하지 않고 `accepted by verify.accepted_gaps` 줄로 남습니다. 두 키는 [설정 레퍼런스](../../skills/semantic-crosscheck/references/config.md)에 있습니다.

<a id="reading-a-failure"></a>
## 실패한 실행 읽기

아래는 `build`의 검사 두 개가 실패했을 때의 콘솔 출력입니다. 테스트의 기준 출력 파일 [`build_fail/console.txt`](https://github.com/Technoetic/semantic-crosscheck/blob/v0.69.0/tests/fixtures/compat_v0_21_1/build_fail/console.txt)에서 그대로 옮겼습니다. 파일 첫 줄의 `exit 1`은 종료 코드 기록이라 뺐고, `<out>`은 출력 디렉터리 자리입니다. 이 출력은 데모 설정으로 `build`를 실행하되, 실제 DB 대신 고정된 합성 건수를 돌려주는 테스트용 연결을 써서 얻은 것입니다. 단위 테스트(`tests/test_data_rules_compat.py`)가 현재 코드의 출력과 바이트 단위로 같은지 확인합니다. 실제 DB에서 dirty 데모를 실행하면 심어 둔 결함이 더 많아 실패하는 검사가 더 많습니다.

```text
[sxc build] FAIL  checks: 6 pass, 2 fail, 0 error, 0 not_run  -> <out>/build/result.json
  FAIL    shape:child_exists  [shapes[0] child_exists]  violations=2 severity=violation kind=class view=sxc_out.v_shape_child_exists
  FAIL    shape:open_le_total  [shapes[3] open_le_total]  violations=3 severity=violation kind=sql view=sxc_out.v_shape_open_le_total trusted_sql=True
  WARN    shape:stock_nonnegative  [shapes[2] stock_nonnegative]  violations=1 severity=warning kind=bound view=sxc_out.v_shape_stock_nonnegative
  NOT PROVEN  runtime evidence is unbound: actual PostgreSQL, Node, Java, HermiT and selected Cube installation were not bound; local engine/package metadata alone does not establish the executing runtime
  NOT PROVEN  data revision is unbound: no owner-maintained revision was checked; separate database sessions and cached gold answers are not proven to observe one data version
  NOTE  sxc_out: 4 view(s) now depend on 4 source table(s), so PostgreSQL refuses ALTER COLUMN TYPE, DROP COLUMN and DROP TABLE on what they read. Run `sxc.py build --clean=views` before such a change; the next build creates the views again
  next: shapes failed: inspect the violating keys in sxc_out.v_shape_child_exists, sxc_out.v_shape_open_le_total, then fix the data or the [[shapes]] entries; then rerun build
```

| 출력에서 볼 곳 | 읽는 법 |
|---|---|
| 첫 줄의 `6 pass, 2 fail, 0 error, 0 not_run` | 단계 판정과 검사 수입니다. 실패한 검사가 있어 단계가 FAIL이고 종료 코드는 1입니다. 통과한 검사 6개 가운데 경고 등급이라 위반 1건을 보고하고 통과한 `shape:stock_nonnegative`만 `WARN` 줄로 나옵니다. 전체 목록은 `result.json`에 있습니다. |
| `shape:child_exists` | 실패한 검사의 ID입니다. |
| `[shapes[0] child_exists]` | `config_ref`, 곧 점검할 설정 위치입니다. `crosscheck.toml`의 `[[shapes]]` 항목을 0부터 세어 0번(첫 번째)이고 `id`가 `child_exists`입니다. |
| `violations=2`, `view=sxc_out.v_shape_child_exists` | 규칙을 어긴 행이 2건입니다. 행 값은 출력하지 않습니다. 어긴 행은 출력 스키마의 이 뷰에 있으므로 DB에서 조회합니다. |
| `kind=sql`, `trusted_sql=True` | 설정에 적은 `sql_violation` 조건으로 검사한 규칙이라는 표시입니다. |
| `WARN`, `severity=warning` | 규칙을 어긴 행이 1건 있지만 설정에서 경고로 정한 규칙이라 판정과 종료 코드는 바뀌지 않습니다. |
| `NOT PROVEN` 두 줄 | 이 실행이 증명하지 못한 범위입니다. 통과한 실행에도 나오며 판정을 바꾸지 않습니다. |
| `NOTE` | 0.67.0부터 나오는 알림이며 판정과 관계없습니다. build가 만든 뷰 4개가 원본 표 4개를 읽고 있어, 그 열의 형식 변경·삭제와 표 삭제를 PostgreSQL이 거절합니다. 그런 변경 전에는 `build --clean=views`로 뷰를 지웁니다. |
| `next:` | 다음에 할 일입니다. 두 뷰에서 어긴 행의 키를 확인하고, 데이터나 `[[shapes]]` 항목을 고친 뒤 `build`를 다시 실행하라고 합니다. |

이 상태에서 `report`를 실행하면 최종 판정은 다음과 같습니다([`report_fail/console.txt`](https://github.com/Technoetic/semantic-crosscheck/blob/v0.69.0/tests/fixtures/compat_v0_21_1/report_fail/console.txt), 같은 실행의 [`report.md`](https://github.com/Technoetic/semantic-crosscheck/blob/v0.69.0/tests/fixtures/compat_v0_21_1/report_fail/report.md)).

```text
[sxc report] FAIL  checks: 0 pass, 1 fail, 0 error, 3 not_run  -> <out>/report/result.json
  FAIL    stage:build  [shapes[0] child_exists]  pass=6 fail=2 error=0 not_run=0 not_proven=2 required=True
  NOT_RUN stage:reason  reason=missing required=True
  NOT_RUN stage:cube  reason=missing required=True
  NOT_RUN stage:verify  reason=missing required=True
  WARN    shape:stock_nonnegative  [shapes[2] stock_nonnegative]  violations=1 stage=build
  NOT PROVEN  data revision is unbound: no owner-maintained revision was checked; separate database sessions and cached gold answers are not proven to observe one data version
  NOT PROVEN  stage doctor was not run, so the check role's privileges (read-only on the source tables) and the optional components were not verified
  next: fix build first (fail): shapes failed: inspect the violating keys in sxc_out.v_shape_child_exists, sxc_out.v_shape_open_le_total, then fix the data or the [[shapes]] entries; then rerun build
```

- `report`는 필수 단계마다 `stage:<name>` 검사를 하나씩 둡니다(선택 단계 `doctor`·`demo`는 판정에 쓸 결과가 있을 때만). `stage:build`는 build 결과의 검사 수를 다시 세어 FAIL로 판정하고, 대괄호에는 그 단계에서 처음으로 통과하지 못한 검사의 `config_ref`를 보여 줍니다.
- `NOT_RUN`과 `reason=missing`은 필수 단계 `reason`·`cube`·`verify`의 결과가 없다는 뜻입니다. 실행하지 않은 단계는 통과로 세지 않습니다.
- `WARN`은 앞 단계에서 통과한 경고 규칙의 위반 건수를 되풀이합니다. `stage=`는 그 규칙을 검사한 단계입니다. 여러 단계가 같은 규칙을 검사했어도 한 번만 나오고, 오래된 단계의 건수는 나오지 않습니다.
- `next:`는 먼저 고칠 단계를 알려 줍니다. 여기서는 build의 `next:`를 그대로 되풀이합니다.

**다음에 할 일**

1. `view=`에 나온 뷰를 DB에서 사용자와 함께 조회해 어긴 행을 확인합니다. 예: `SELECT * FROM sxc_out.v_shape_child_exists;`
2. 데이터가 틀렸으면 원본 데이터를 고치고, 규칙이 틀렸으면 `config_ref`가 가리키는 `crosscheck.toml` 항목을 고칩니다. 생성된 SQL·YAML은 고치지 않습니다.
3. 실패한 단계(`build`)를 다시 실행한 뒤, 그 뒤의 단계(`reason`·`cube`·`verify`)와 `report`를 순서대로 실행합니다.

<a id="gold-difference"></a>
## gold 질의와 Cube가 다를 때

아래는 데모에서 `measures.on_hand`의 `agg`를 `"sum"` 대신 `"max"`로 적고 `verify`를 실행했을 때의 두 줄입니다.

```text
  FAIL    v1:q03_stock  [gold[2] q03_stock]  mismatched_columns: on_hand=88; stratum=values gold_rows=450 cube_rows=450 matched_rows=450 missing_in_cube=0 extra_in_cube=0 duplicate_keys_gold=0 duplicate_keys_cube=0 empty=False declared_null_as_zero=546
  next: measures.on_hand: column on_hand differs in q03_stock; either measures.on_hand or the gold SQL is wrong. Compare its entity (entities.stock), column (qty), agg (max), by (part_id) and filter_normalized (location_id) with the gold SQL of q03_stock first, correct the wrong side, then rerun build, cube and verify
```

- `mismatched_columns`는 값이 다른 열과 그 행 수입니다. 여기서는 450행이 모두 짝이 맞았고 88행에서 `on_hand` 값만 다릅니다.
- 대괄호의 `gold[2] q03_stock`은 차이를 알아낸 질의입니다. 틀린 곳은 `next:`가 말하는 항목(`measures.on_hand`)이거나 gold SQL입니다. 어느 쪽인지는 비교만으로 알 수 없으므로, 괄호 안의 설정을 gold SQL과 하나씩 견준 뒤 틀린 쪽을 고칩니다.
- `next:`가 `gold[2] q03_stock:`처럼 질의로 시작하면 그 질의의 `map`·`cube_query`·`zero_if_null`부터 봅니다. 다른 비교가 나머지 항목을 확인했거나, 그중 하나를 바꾸어 다시 견주니 행이 맞았다는 뜻입니다. 같은 키가 두 번 이상 나왔을 때도 질의로 시작하는데, 어느 쪽에서 겹쳤는지를 함께 알려 줍니다. Cube 쪽만 겹치면(`duplicate_keys_cube`) `cube_query`의 `filters`와 `dimensions`, 그리고 `map`에서 `key` 열에 적은 멤버를, gold SQL 쪽만 겹치면(`duplicate_keys_gold`) gold SQL의 조인과 `WHERE`·`GROUP BY`부터 봅니다. 그 행들이 맞는 것이라면 행을 구분하는 열을 `dimensions`·`map`·`key`에 빠뜨린 것이니 세 곳에 더합니다. 양쪽 모두 겹치면 `key`에 적은 열이 모자랄 때가 많습니다.
- `next:`가 열을 `real`이나 `double precision`이라고 하면 데이터가 옳아도 다를 수 있습니다. 이런 값은 마지막 자릿수가 Cube와 PostgreSQL에서 다르게 나오기도 하고, 합은 더하는 순서에 따라 달라집니다. 그 열을 `numeric`으로 바꾼 뷰를 만들어 엔터티의 `table`로 쓰고, gold SQL도 그 뷰를 읽게 고친 뒤 `build`부터 다시 실행합니다. gold SQL이 원래 열을 그대로 읽으면 차이가 남습니다.
