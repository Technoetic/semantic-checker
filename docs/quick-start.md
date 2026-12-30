# 빠른 시작

가상의 부품·자재 명세서(BOM)·주문·재고 데이터를 전용 PostgreSQL 17 데이터베이스에 넣고 끝까지 검사합니다. 먼저 정상 데이터(`clean`)로, 그다음 일부러 오류를 넣은 데이터(`dirty`)로 실행합니다. 처음 보는 말은 [용어](concepts.md#terms)에 있습니다.

필요한 것은 Python 3.11 이상, PostgreSQL 17 이상과 psql, Java 11 이상, Node.js 22 이상과 npm입니다([실행 환경](install.md#requirements)).

> [!CAUTION]
> `demo`는 loader 역할로 데모 테이블을 적재하고, 다시 실행하면 새로 적재합니다. 버려도 되는 전용 DB에서 실행합니다.

## 1. Python 패키지 · 전용 DB · 두 역할 준비

`requirements/reason.txt`는 모든 단계의 패키지를 설치합니다. `reason`을 쓰지 않으면 `requirements/core.txt`로 충분합니다.

역할을 만들려면 psql이 필요합니다. PostgreSQL의 superuser로 실행하는 것이 가장 간단합니다. superuser가 아니면 [역할 템플릿](setup-roles.sql)의 첫머리에 적힌 권한이 필요합니다. 서버에 맞게 `-h`와 `-p`를 덧붙입니다.

```bash
git clone https://github.com/Technoetic/semantic-crosscheck
cd semantic-crosscheck
python -m venv .venv
. .venv/bin/activate              # Windows: .venv\Scripts\activate
python -m pip install -r requirements/reason.txt

createdb -U postgres sxc_demo_db
psql -U postgres -d sxc_demo_db -v loader_role=sxc_loader -v check_role=sxc_check -v source_schema=sxc_demo -v output_schema=sxc_out -f docs/setup-roles.sql
```

암호 인증을 쓰면 psql 안에서 `\password sxc_loader`와 `\password sxc_check`로 암호를 입력합니다. 이렇게 하면 암호가 파일이나 셸 이력에 남지 않습니다([역할 템플릿](setup-roles.sql)).

## 2. 접속 환경 지정 · Cube 어댑터 설치

- loader 역할은 `demo`에서만 씁니다. 나머지 DB 단계는 check 역할을 씁니다.
- DSN에 암호가 없으면 `PGPASSWORD`를 씁니다([두 역할의 암호](troubleshooting.md#database)).
- Java를 `PATH`에 넣거나 `SXC_JAVA`로 지정합니다.
- `cube-install`은 npm으로 고정된 패키지를, 그다음 SHA-256을 확인하는 네이티브 모듈을 내려받습니다. 설치한 뒤에는 약 355 MB를 씁니다.

```bash
export SXC_PG_OWNER_DSN=postgresql://sxc_loader@localhost:5432/sxc_demo_db
export SXC_PG_DSN=postgresql://sxc_check@localhost:5432/sxc_demo_db
python skills/semantic-crosscheck/scripts/sxc.py cube-install
```

PowerShell에서는 `export` 대신 `$env:SXC_PG_DSN = "postgresql://..."`처럼 지정합니다.

데이터를 넣기 전에 `python skills/semantic-crosscheck/scripts/sxc.py doctor --require core,reason,cube`로 환경을 미리 확인할 수 있습니다. 결과는 `./.sxc/doctor`에 남습니다. 원본 테이블에 대한 권한은 데모 테이블을 만든 뒤 3단계의 `doctor`가 확인합니다.

## 3. 정상 데이터(clean) 7단계 검증

```bash
python skills/semantic-crosscheck/scripts/sxc.py demo --config demo/crosscheck.toml --variant clean
python skills/semantic-crosscheck/scripts/sxc.py doctor --config demo/crosscheck.toml --require core,reason,cube
python skills/semantic-crosscheck/scripts/sxc.py build --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py reason --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py cube --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py verify --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py report --config demo/crosscheck.toml
```

모든 명령의 기대 종료 코드는 **0**입니다. 결과는 `demo/.sxc/`에 단계별 `result.json`으로 남습니다. 마지막에 `report.md`와 `report.json`이 생깁니다. 순서를 지켜야 하는 까닭과 결과를 읽는 법은 [결과 읽기](reference/results.md)에 있습니다.

`verify`가 가장 오래 걸립니다. 모델을 하나 망가뜨릴 때마다 Cube를 새로 시작하기 때문입니다. 일곱 명령이 모두 끝나기까지 56초 걸렸고, 그 가운데 `verify`가 39초입니다(가상 코어 4개, 메모리 16GB인 GitHub 리눅스 실행기에서 잰 값). 다른 작업이 많은 컴퓨터에서는 몇 배가 걸릴 수 있습니다.

<a id="expected-output"></a>
## 정상 데모의 기대 출력과 NOT PROVEN 23줄

실제 출력에서 `next:` 줄만 뺐습니다. 검사 수와 `NOT PROVEN`·`EVIDENCE` 줄은 통합 테스트가 실제 실행과 대조합니다.

```text
[sxc demo] PASS  checks: 5 pass, 0 fail, 0 error, 0 not_run  -> .../demo/.sxc/demo/result.json
[sxc doctor] PASS  checks: 21 pass, 0 fail, 0 error, 0 not_run  -> .../demo/.sxc/doctor/result.json
  NOT PROVEN  privileges:no_write: not checked are other views, rules, triggers, foreign keys with CASCADE or SET NULL and foreign servers through which the check role could write to a source table, what functions do inside, and the privileges MAINTAIN and REFERENCES, which change no rows of a table
[sxc build] PASS  checks: 8 pass, 0 fail, 0 error, 0 not_run  -> .../demo/.sxc/build/result.json
  NOT PROVEN  runtime evidence is unbound: actual PostgreSQL, Node, Java, HermiT and selected Cube installation were not bound; local engine/package metadata alone does not establish the executing runtime
  NOT PROVEN  data revision is unbound: no owner-maintained revision was checked; separate database sessions and cached gold answers are not proven to observe one data version
  NOTE  sxc_out: 4 view(s) now depend on 4 source table(s), so PostgreSQL refuses ALTER COLUMN TYPE, DROP COLUMN and DROP TABLE on what they read. Run `sxc.py build --clean=views` before such a change; the next build creates the views again
[sxc reason] PASS  checks: 10 pass, 0 fail, 0 error, 0 not_run  -> .../demo/.sxc/reason/result.json
  NOT PROVEN  Generated SHACL preflight checks only the available shacl-shacl syntax subset; this does not prove complete syntax coverage or business-rule semantics
  NOT PROVEN  shacl:open_le_total: no SHACL form (sql_violation); checked only in SQL (shape:open_le_total in build)
  NOT PROVEN  shacl:child_exists, shacl:qty_positive, shacl:stock_nonnegative: neither pySHACL nor the SQL view flagged a key, so a pass shows only that neither engine flagged a row of this data, not that both would flag the same violating row
  NOT PROVEN  v5:defined:ProductUsedAsPart: the class has no members in OWL or in SQL, so the comparison holds vacuously
  NOT PROVEN  runtime evidence is unbound: actual PostgreSQL, Node, Java, HermiT and selected Cube installation were not bound; local engine/package metadata alone does not establish the executing runtime
  NOT PROVEN  data revision is unbound: no owner-maintained revision was checked; separate database sessions and cached gold answers are not proven to observe one data version
[sxc cube] PASS  checks: 7 pass, 0 fail, 0 error, 0 not_run  -> .../demo/.sxc/cube/result.json
  NOT PROVEN  filters over text: no row of this data holds a filter value in another spelling (capital letters, blanks around it), so nothing shows whether such rows are meant too. Ask, and use filter_normalized if they are
  NOT PROVEN  runtime evidence is unbound: actual PostgreSQL, Node, Java, HermiT and selected Cube installation were not bound; local engine/package metadata alone does not establish the executing runtime
  NOT PROVEN  data revision is unbound: no owner-maintained revision was checked; separate database sessions and cached gold answers are not proven to observe one data version
[sxc verify] PASS  checks: 48 pass, 0 fail, 0 error, 0 not_run  -> .../demo/.sxc/verify/result.json
  NOT PROVEN  v2:q01_explosion: compared 8 of 377 values in top, 8 of 666 in mid, 8 of 1043 in deep, 8 of 466 in leaf_parent, 8 of 957 in empty; a larger verify.sweep_k compares more
  NOT PROVEN  v2:q02_where_used: compared 10 of 736 values in shared, 10 of 666 in mid, 10 of 597 in leaf, 10 of 377 in top; a larger verify.sweep_k compares more
  NOT PROVEN  v4:measure_normalization_drop:on_hand equivalent on this data
  NOT PROVEN  v4:measure_normalization_drop:consigned equivalent on this data
  NOT PROVEN  v4:measure_agg_to_max:firm_open: killed by v3:total:m_firm_open.value, a check between generated layers; no replayed gold item detected this change to measures.firm_open (gold queries that compare m_firm_open.value: q02_where_used); a gold query that returns one row per key of measures.firm_open cannot see this change, because the measure cube holds one pre-aggregated row per key; add a gold query that aggregates measures.firm_open over more than one key
  NOT PROVEN  v4:measure_agg_to_max:on_hand: killed by v3:total:m_on_hand.value, a check between generated layers; no replayed gold item detected this change to measures.on_hand (gold queries that compare m_on_hand.value: q03_stock); a gold query that returns one row per key of measures.on_hand cannot see this change, because the measure cube holds one pre-aggregated row per key; add a gold query that aggregates measures.on_hand over more than one key
  NOT PROVEN  v4:measure_agg_to_max:consigned: killed by v3:total:m_consigned.value, a check between generated layers; no replayed gold item detected this change to measures.consigned (gold queries that compare m_consigned.value: q03_stock); a gold query that returns one row per key of measures.consigned cannot see this change, because the measure cube holds one pre-aggregated row per key; add a gold query that aggregates measures.consigned over more than one key
  NOT PROVEN  measures.firm_open: no authored evidence for part+m_firm_open (no_gold_reads); only checks between generated layers cover these facets; add a gold query, stratum or parameter set that compares them, or list them in verify.accepted_gaps
  NOT PROVEN  runtime evidence is unbound: actual PostgreSQL, Node, Java, HermiT and selected Cube installation were not bound; local engine/package metadata alone does not establish the executing runtime
  NOT PROVEN  data revision is unbound: no owner-maintained revision was checked; separate database sessions and cached gold answers are not proven to observe one data version
[sxc report] PASS  checks: 6 pass, 0 fail, 0 error, 0 not_run  -> .../demo/.sxc/report/result.json
  NOT PROVEN  data revision is unbound: no owner-maintained revision was checked; separate database sessions and cached gold answers are not proven to observe one data version
  EVIDENCE  checks by kind (pass of all): authored 17/17 (1+1 compared no row), recomputed 1/1, generated 26/26, structural 43/43, mutation 12/12
  EVIDENCE  mutants (9 of 9 operators selected): 9 killed with authored detection, 3 killed by generated checks only (v4:measure_agg_to_max:firm_open, v4:measure_agg_to_max:on_hand, v4:measure_agg_to_max:consigned), 0 unattributed, 0 accepted, 0 survived, 0 not judged, 2 equivalent, 0 not applicable
  EVIDENCE  facets: 15 of 17 compared with rows holding values by authored gold SQL, 1 more detected by an authored mutant kill; no authored evidence: part+m_firm_open (no_gold_reads)
  EVIDENCE  zero rows: 1 authored check(s) compared no row (v2:q02_where_used:top), 1 more in strata named empty; gold queries that compared no row: none; gold SQL with generated text: none
  EVIDENCE  gold queries with authored expected rows: 0 of 5 (separate stage: expect)
  EVIDENCE  rules without independent evidence: 5 (shapes[0] child_exists, shapes[1] qty_positive, shapes[2] stock_nonnegative, shapes[3] open_le_total, ontology.no_children[0]); every check of a rule reads the same entry, so a rule that is too weak or missing passes
```

`NOT PROVEN` 23줄은 정상 데모에서도 나옵니다. 통과한 검사가 확인하지 못한 것을 알려 주며, 판정을 바꾸지 않습니다.

- 기본 데모에는 데이터 버전을 알려 주는 조회가 없습니다. 그래서 build·reason·cube·verify·report 각각에 데이터 버전 미확인 안내가 나옵니다(5줄).
- 실제 실행 환경을 결과에 묶는 `runtime_evidence` 설정은 기본값이 꺼짐입니다. 그래서 build·reason·cube·verify 각각에 실행 환경 미확인 안내가 나옵니다(4줄).
- 나머지 14줄은 doctor의 1줄, reason의 4줄, cube의 1줄, verify의 8줄입니다.

| 나머지 줄 | 뜻 |
|---|---|
| doctor의 `privileges:no_write` | 검사 역할이 원본 테이블에 쓸 수 있는 길 가운데 확인하지 않은 것을 적습니다. |
| reason의 SHACL preflight | 생성한 SHACL의 사전 검사는 구문 규칙의 일부만 확인합니다. |
| reason의 `shacl:open_le_total` | 이 규칙은 SQL로만 검사합니다. |
| reason의 `shacl:child_exists` 등 세 규칙 | 정상 데이터라서 pySHACL도 SQL 뷰도 위반을 찾지 않은 채 통과합니다(`empty: true`). 두 엔진이 같은 위반 행을 찾는다는 것까지는 보여 주지 않습니다. |
| reason의 `v5:defined:ProductUsedAsPart` | 부품으로 쓰인 제품이라는 분류가 양쪽 모두 비어 있습니다. |
| cube의 `filters over text` | 지표의 필터 값이 다른 대소문자나 앞뒤 공백으로 적힌 행이 이 데이터에 없습니다. 그런 행도 세야 하는지는 이 데이터로 알 수 없습니다. |
| verify의 `v2:*` 두 줄(`q01_explosion`, `q02_where_used`) | gold 질의의 값을 계층의 층(`top`·`mid` 등)마다 몇 개씩 골라 비교합니다. 층에 있는 값 가운데 몇 개를 비교했는지 적습니다. `verify.sweep_k`(기본 40)를 늘리면 더 많이 비교합니다. |
| verify의 `v4:measure_normalization_drop:on_hand`, `v4:measure_normalization_drop:consigned` | 위치 코드에 공백이나 대소문자 변형이 없는 데이터입니다. 그래서 정규화를 뺀 두 변이가 원래 결과와 같습니다. |
| verify의 `v4:measure_agg_to_max:firm_open`, `v4:measure_agg_to_max:on_hand`, `v4:measure_agg_to_max:consigned` | 집계를 `max`로 바꾼 세 변이는 생성 계층끼리의 검사 `v3:total:*`만 검출했습니다. 지표 cube는 키마다 미리 집계한 한 행을 둡니다. 키마다 한 행을 돌려주는 gold 질의로는 이 변화를 볼 수 없습니다. |
| verify의 `measures.firm_open` | 부품 cube와 `firm_open` 지표의 조인(`part+m_firm_open`)을 비교하는 gold 질의가 없습니다. 사람이 쓴 근거가 없다는 뜻입니다. |

build의 `NOTE` 줄은 판정과 상관없는 안내입니다. build가 만든 뷰가 원본 테이블을 읽고 있으므로, 테이블 구조를 바꾸기 전에 `build --clean=views`로 뷰를 지우라고 알려 줍니다.

report의 `EVIDENCE` 6줄도 `NOT PROVEN` 줄이 아닙니다. 차례로 다음을 보여 줍니다.

1. 근거의 종류별 검사 수
2. 변이 분류: 사람이 쓴 항목이 검출 9, 생성 계층끼리의 검사만 검출 3, 이 데이터에서 동등 2
3. facet(gold 질의가 비교할 수 있는 지표·계층의 한 부분): 17개 중 15개를 값이 있는 행으로 비교, 1개는 사람이 쓴 항목의 변이 검출, 1개는 근거 없음
4. 0행을 비교한 검사: `v2:q02_where_used:top`과, 이름이 `empty`인 층의 `v2:q01_explosion:empty`
5. 업무 명세에서 옮겨 쓴 기대 행이 있는 gold 질의 수. 데모는 0개입니다.
6. 독립 근거가 없는 규칙 5개의 이름

<a id="dirty-run"></a>
## 4. 오류 데이터(dirty)를 넣어 검출 확인

```bash
python skills/semantic-crosscheck/scripts/sxc.py demo --config demo/crosscheck.toml --variant dirty
python skills/semantic-crosscheck/scripts/sxc.py build --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py reason --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py cube --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py verify --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py report --config demo/crosscheck.toml
```

이 순서에서는 `demo`는 0, `build`는 1, `reason`은 1, `cube`는 0, `verify`는 1, `report`는 1로 종료합니다. 데이터를 넣는 명령은 성공하고, 뒤의 검사가 심어 둔 오류를 찾습니다. 실패한 검사의 화면은 [실패한 실행 읽기](reference/results.md#reading-a-failure)에 있습니다.

<a id="planted-errors"></a>
## 심어 둔 오류 9종과 실제 검사 결과

표의 `pass`와 `fail`은 검사의 상태입니다. severity가 `warning`인 규칙은 건수를 보고하면서 통과합니다.

| 심어 둔 상황 | 검사 | dirty 결과 |
|---|---|---|
| 두 노드가 서로를 포함하는 순환 | `closure:has_component` (build) | fail, `reason=cycle`; 폐포에 의존하는 verify 검사는 `not_run` |
| 존재하지 않는 하위 부품 참조 2건 | `shape:child_exists` (build) | fail, 위반 2건; `shacl:child_exists`도 일치 |
| 사용 수량이 0인 BOM 1건 | `shape:qty_positive` (build) | fail, 위반 1건; `shacl:qty_positive`도 일치 |
| 음수 재고 2건 | `shape:stock_nonnegative` (build) | pass, severity가 warning이며 위반 2건 보고 |
| 미결 수량이 총수량보다 큰 주문 3건 | `shape:open_le_total` (build) | fail, 위반 3건; SQL에서만 검사 |
| 하위 부품을 가진 원자재 | `owl:consistency` (reason) | fail; V5 검사는 `not_run` |
| 잘못된 CSV 행 2건 | `demo:copy_on_error` (demo) | pass, `skipped=2` |
| 위치 코드의 공백·대소문자 변형 | 없음 | q03이 Cube와 같이 정규화해 `v1:q03_stock` 통과; `v4:measure_normalization_drop:on_hand` 변이는 q03의 V2 항목이 검출(`detection`은 `authored`) |
| 날짜 범위를 벗어난 확정 주문 2건 | 없음 | q05가 양쪽에서 같은 범위를 적용하므로 `v1:q05_firm_window` 통과 |

정상 데모 뒤에는 이전 폐포 테이블(부모·자식 관계를 끝까지 펼친 표)이 남습니다. 순환 때문에 `build`가 새 폐포를 적용하지 않으므로, 이 순서에서 `cube`는 0으로 끝납니다. `verify`는 남아 있는 폐포를 신뢰하지 않습니다.

**이전 폐포가 없는 새 DB에서 dirty부터 시작하면 `cube`도 1로 끝납니다.** 폐포를 쓰는 세 gold 질의의 `cube:gold_members` 검사가 실패합니다.

`demo`는 같은 구조의 테이블에 데이터를 다시 넣으며, 테이블을 삭제하지 않습니다. 독립 Python 계산의 기준 수치와, 그 수치에 맞춰 볼 검사 이름은 `demo/.sxc/demo/expected.json`에 있습니다.

<a id="own-data"></a>
## 내 데이터로 시작하기

데모가 끝까지 실행되면 내 테이블로 바꿉니다. 내 데이터에는 `demo`를 실행하지 않습니다.

1. **검사 역할을 만듭니다.** 같은 [역할 템플릿](setup-roles.sql)을 씁니다. `loader_role`에는 테이블을 소유한 역할을, `source_schema`에는 테이블이 있는 스키마를 넣습니다. 이 역할과 스키마는 그대로 둡니다. 검사 역할과 출력 스키마를 새로 만들고, 검사 역할에 읽기 권한을 줍니다. 자세한 것은 파일 안의 `Existing data` 설명에 있습니다. `SXC_PG_DSN`은 이 데이터베이스와 검사 역할로 바꿉니다.
2. **설정을 작게 시작합니다.** [데모 설정](../demo/crosscheck.toml)을 본떠 테이블 세 개(품목, 부모·자식 관계, 지표의 원본), 계층 하나, 지표 하나만 적습니다. `[source]`의 `schemas`와 `output_schema`는 템플릿에 넣은 스키마 이름과 같아야 합니다. 지표에는 `closure_join = "descendant"`를 적습니다. 그러면 계층을 펼친 질의에서 하위 부품의 지표를 읽을 수 있습니다. 부모·자식 관계가 없는 데이터라면 계층과 `closure_join`을 빼고 지표와 gold SQL만 적어도 됩니다.
3. **gold SQL을 하나 씁니다.** [q01_explosion.sql](../demo/gold/q01_explosion.sql)처럼 계층을 아래로 펼치고, 하위 부품마다 지표도 함께 읽습니다. 설정의 `[[gold]]` 항목에서도 `measures`와 `map`에 그 지표를 더합니다. 예제에 있는 깊이(`min_depth`), 경로 수(`path_count`)와 하위 부품의 열 하나(`part_class`)도 빼지 않습니다. 빠지면 V4가 실패할 수 있습니다. 지표가 없는 부품을 SQL이 0으로 돌려주면 `zero_if_null`에 그 열을 적습니다. Cube는 그런 부품에 NULL을 돌려주기 때문입니다.
4. **차례로 실행합니다.** `doctor`, `build`, `cube`, `verify`, `report`입니다. `reason`은 `[[shapes]]`나 `[ontology]`를 적은 뒤에 `build` 다음에 넣습니다. 그 전에는 비교할 것이 없어 종료 코드 1로 끝납니다.

고치는 동안에는 `verify --only v1,v2,v3`가 빠릅니다. 오래 걸리는 V4를 건너뛰기 때문입니다. 건너뛴 부분이 있으면 결과가 `NOT_RUN`입니다. 그래서 마지막에는 옵션 없이 다시 실행합니다.

V4가 실패하면 일부러 망가뜨린 모델을 어떤 검사도 알아채지 못했다는 뜻입니다. gold SQL이 계층을 읽지 않거나 위로만 읽을 때가 그렇습니다. `next:` 줄이 설정의 어느 항목인지 알려 줍니다. 계층에서 gold SQL이 비교하지 않은 값이 있으면 그 이름도 알려 줍니다. 그 부분을 읽는 gold SQL을 더합니다. 통과한 다음에 테이블과 지표를 하나씩 늘립니다.

항목의 뜻은 [설정 레퍼런스](../skills/semantic-crosscheck/references/config.md)에, 자주 하는 실수는 [자주 틀리는 곳](../skills/semantic-crosscheck/references/pitfalls.md)에 있습니다.

## 다음에 할 일

- 이미 있는 Cube 모델 검사하기: [check-model](check-model.md)
- 데모 DB와 역할 지우기: [제거](install.md#uninstall)
