# 빠른 시작

**가상 부품·BOM·주문·재고 데이터**를 전용 PostgreSQL 17 DB에 적재하고 정상(`clean`)·오류(`dirty`) 데이터를 끝까지 검증합니다. 저장소를 clone한 루트에서 실행합니다.

> [!CAUTION]
> `demo`는 loader 역할로 데모 테이블을 적재·재적재합니다. 이 예제는 버려도 되는 전용 DB에서 실행합니다.

## 1. Python 패키지 · 전용 DB · 두 역할 준비

`requirements/core.txt`로 `doctor`, `demo`, `build`, `cube`, `verify`, `report`를 실행할 수 있고, `reason`에는 [OWL·SHACL 패키지](install.md#requirements)를 추가하는 `requirements/reason.txt`가 필요합니다. DB 역할 생성에는 psql과 superuser 권한이 필요하며, 접속할 서버에 맞게 `-h`·`-p`를 추가합니다.

```bash
python -m venv .venv
. .venv/bin/activate              # Windows: .venv\Scripts\activate
python -m pip install -r requirements/reason.txt

createdb -U postgres sxc_demo_db
psql -U postgres -d sxc_demo_db -v loader_role=sxc_loader -v check_role=sxc_check -v source_schema=sxc_demo -v output_schema=sxc_out -f docs/setup-roles.sql
```

암호 인증을 사용하면 psql 안에서 `\password sxc_loader`, `\password sxc_check`로 암호를 입력하고 파일이나 셸 이력에 남기지 않습니다([역할 템플릿](setup-roles.sql)).

## 2. 접속 환경 지정 · Cube 어댑터 설치

loader는 `demo`에서만, check는 나머지 DB 단계에서 사용합니다. 암호 없는 DSN은 `PGPASSWORD`를 사용하며([두 역할의 암호 설정](troubleshooting.md)), Java 11 이상을 `PATH`에 추가하거나 `SXC_JAVA`를 지정합니다. Cube 어댑터는 Node.js 22 이상과 npm으로 고정된 패키지와 SHA-256 검증 대상 네이티브 모듈을 내려받으며 설치 후 디스크 사용량은 약 355 MB입니다.

```bash
export SXC_PG_OWNER_DSN=postgresql://sxc_loader@localhost:5432/sxc_demo_db
export SXC_PG_DSN=postgresql://sxc_check@localhost:5432/sxc_demo_db
python skills/semantic-crosscheck/scripts/sxc.py cube-install
```

적재 전에 `python skills/semantic-crosscheck/scripts/sxc.py doctor --require core,reason,cube`로 환경을 미리 확인할 수 있으며, 이때 `./.sxc/doctor`가 생성됩니다. 원본 테이블의 검사 역할 권한은 데모 테이블을 만든 뒤 확인합니다.

## 3. 정상 데이터(clean) 7단계 검증

아래는 데모를 순서대로 실행하는 절차이며, 실제 의존성·최신성 계약은 [결과 읽기](reference/results.md)에서 설명합니다.

```bash
python skills/semantic-crosscheck/scripts/sxc.py demo --config demo/crosscheck.toml --variant clean
python skills/semantic-crosscheck/scripts/sxc.py doctor --config demo/crosscheck.toml --require core,reason,cube
python skills/semantic-crosscheck/scripts/sxc.py build --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py reason --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py cube --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py verify --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py report --config demo/crosscheck.toml
```

모든 명령의 기대 종료 코드는 **0**입니다. 결과는 `demo/.sxc/`에 단계별 `result.json`으로 남고, 마지막에 `report.md`·`report.json`이 만들어집니다.

<a id="expected-output"></a>
## 정상 데모의 기대 출력과 NOT PROVEN 20줄

CLI 출력 원문을 유지했고 `next:` 줄만 생략했습니다. 아래 검사 수, `NOT PROVEN` 문장과 report의 `EVIDENCE` 줄은 문서 통합 테스트에서도 대조합니다. `reason` 출력은 0.10.0부터 구문 사전 검사를 포함합니다.

```text
[sxc demo] PASS  checks: 5 pass, 0 fail, 0 error, 0 not_run  -> .../demo/.sxc/demo/result.json
[sxc doctor] PASS  checks: 21 pass, 0 fail, 0 error, 0 not_run  -> .../demo/.sxc/doctor/result.json
  NOT PROVEN  privileges:no_write: not checked are other views, rules, triggers and foreign servers through which the check role could write to a source table, what functions do inside, and the privileges MAINTAIN and REFERENCES (they change no rows)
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
  NOT PROVEN  runtime evidence is unbound: actual PostgreSQL, Node, Java, HermiT and selected Cube installation were not bound; local engine/package metadata alone does not establish the executing runtime
  NOT PROVEN  data revision is unbound: no owner-maintained revision was checked; separate database sessions and cached gold answers are not proven to observe one data version
[sxc verify] PASS  checks: 48 pass, 0 fail, 0 error, 0 not_run  -> .../demo/.sxc/verify/result.json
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

`NOT PROVEN` 20줄은 정상 데모에서도 나옵니다. 기본 데모에는 revision 조회가 없어 build·reason·cube·verify·report 각각에 데이터 버전 미확인 안내가 나옵니다(5줄). 실제 실행 환경을 결과에 묶는 `runtime_evidence` 설정도 기본값대로 꺼져 있어 build·reason·cube·verify 각각에 실행 환경 미확인 안내가 나옵니다(4줄). 나머지 11줄은 doctor의 1줄, reason의 4줄, verify의 6줄입니다. doctor의 1줄은 검사 역할이 원본 테이블에 쓸 수 있는 길 가운데 어디까지는 따라가 보지 않았는지 적은 것입니다. reason에서는 생성한 SHACL의 사전 검사가 구문 규칙의 일부만 확인한다는 안내가 나오고, `open_le_total`은 SQL 전용 규칙입니다. 정상 데이터라 나머지 세 규칙(`child_exists`·`qty_positive`·`stock_nonnegative`)은 pySHACL도 SQL 뷰도 위반 키를 찾지 않은 채 통과하므로, 두 엔진이 같은 위반 행을 찾는다는 것까지는 보이지 않습니다(`empty: true`). 부품으로 쓰인 제품의 정의 클래스는 양쪽 모두 비어 있습니다. verify에서는 위치 코드의 공백·대소문자 변형이 없는 데이터라서 정규화를 제거한 두 변이가 원래 결과와 같습니다(2줄). 집계를 `max`로 바꾼 세 변이(`v4:measure_agg_to_max:firm_open`, `v4:measure_agg_to_max:on_hand`, `v4:measure_agg_to_max:consigned`)는 생성 계층끼리의 검사 `v3:total:*`만 검출했습니다(3줄). 지표 cube가 키마다 미리 집계한 한 행을 두므로, 키마다 한 행을 돌려주는 gold 질의로는 이 변화를 볼 수 없습니다. 마지막 1줄은 부품 cube와 `firm_open` 지표의 조인 `part+m_firm_open`을 비교하는 gold 질의가 없어 사람이 쓴 근거가 없다는 안내입니다. 세 검사는 기본 모드에서 통과하며, 이 줄들은 판정을 바꾸지 않습니다. build의 `NOTE` 줄은 판정과 상관없는 안내입니다. build가 만든 뷰가 원본 테이블을 읽고 있어서, 테이블 구조를 바꾸려면 먼저 `build --clean=views`로 뷰를 걷어야 한다고 알려 줍니다. report의 `EVIDENCE` 6줄도 `NOT PROVEN` 줄이 아닙니다. 종류별 검사 수, 변이 분류(사람이 쓴 항목이 검출 9, 생성 계층끼리의 검사만 검출 3, 이 데이터에서 동등 2), facet(17개 중 15개를 값이 있는 행으로 비교, 1개는 사람이 쓴 항목의 변이 검출, 1개는 근거 없음), 0행 비교(`v2:q02_where_used:top`, 이름이 `empty`인 층의 `v2:q01_explosion:empty`), 업무 명세에서 옮겨 쓴 기대 행이 있는 gold 질의 수(데모는 0개), 독립 근거가 없는 규칙 5개의 이름을 보여 줍니다. `verify`는 변이마다 Cube를 시작하므로 느립니다. 기존 문서화된 측정 환경에서는 약 43초였으며 실행 환경에 따라 달라집니다.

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

이 순서에서는 `demo`는 0, `build`는 1, `reason`은 1, `cube`는 0, `verify`는 1, `report`는 1로 종료합니다. 오류 데이터를 적재하는 명령 자체는 성공하지만, 뒤의 검사가 심어 둔 결함을 찾아냅니다. 실패한 검사의 화면 예시는 [실패한 실행 읽기](reference/results.md#reading-a-failure)에 있습니다.

<a id="planted-errors"></a>
## 심어 둔 오류 9종과 실제 검사 결과

표의 `pass`·`fail`은 CLI 상태 값입니다. `warning`은 건수를 보고하면서 통과한다는 점도 확인합니다.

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

정상 데모 뒤에는 이전 폐포 테이블이 남습니다. 순환 때문에 `build`가 새 폐포를 적용하지 않아 이 순서의 `cube`는 0으로 종료하지만, `verify`는 그 폐포를 신뢰하지 않습니다. **이전 정상 폐포가 없는 새 DB에서 dirty부터 시작하면 `cube`도 1로 종료**하며, 폐포 관련 세 gold 질의의 `cube:gold_members` 검사에서 실패합니다.

`demo`는 같은 구조의 테이블을 재적재하며 테이블을 삭제하지 않습니다. 독립 Python 계산의 기준 수치와 대조할 검사 이름은 `demo/.sxc/demo/expected.json`에 기록됩니다.
