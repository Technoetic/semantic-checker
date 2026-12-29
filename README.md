# semantic-crosscheck

[![Release](https://img.shields.io/badge/Release-v0.67.0-0D9488?style=flat)](docs/releases/v0.67.0.md)
[![CI](https://img.shields.io/github/actions/workflow/status/Technoetic/semantic-crosscheck/tests.yml?branch=main&style=flat&label=CI&logo=github)](https://github.com/Technoetic/semantic-crosscheck/actions/workflows/tests.yml)
[![MIT](https://img.shields.io/badge/License-MIT-8B5CF6?style=flat)](LICENSE)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-17%2B-4169E1?style=flat&logo=postgresql&logoColor=white)](#requirements)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat&logo=python&logoColor=white)](#requirements)
[![Cube](https://img.shields.io/badge/Cube-1.8.47-FF6492?style=flat)](#requirements)

PostgreSQL 17 이상의 부모·자식 계층 데이터(예: BOM)에 대한 SQL 위반 뷰·계층 폐포, SHACL 데이터 규칙, OWL·HermiT 분류, Cube 시맨틱 레이어를 설정 하나(`crosscheck.toml`)에서 생성하고 서로의 결과와 독립 기준 `gold SQL`을 교차 검증합니다.
각 계층이 따로 통과해도 같은 질문에 같은 답을 내는지 검사 ID·건수·종료 코드로 확인하려는 팀과 코딩 에이전트(Claude Code · Codex · Antigravity CLI)를 위한 검증 도구입니다.

<!-- md-viz:start:hero -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/semantic-crosscheck-hero-dark.svg">
  <img src="docs/images/semantic-crosscheck-hero.svg" width="640" alt="semantic-crosscheck가 dirty BOM 데모 4건의 오류와 변형을 4계층으로 교차 검증해 report로 판정하는 예시. sxc_demo dirty 입력 4건을 네 계층으로 교차 검증한 실제 결과. 없는 부품 2건과 순환 1건은 SQL shape와 폐포 검사가 FAIL이고 pySHACL은 위반 2건으로 일치(PASS), 음수 재고 2건은 warning 2건을 보고하고 SQL·SHACL 모두 PASS, 원자재 하위 부품 1건은 OWL HermiT 일관성 실패로 FAIL과 V5 not_run, 위치 공백과 대소문자 변형 3건은 Cube와 gold SQL이 정규화 일치로 PASS하고 V4 변이를 검출한다. 최종 report는 FAIL exit 1이다">
</picture>
<!-- md-viz:end:hero -->

<sub>가상 BOM 데모(`dirty`)의 실제 검출 예시입니다. 검증의 실제 범위와 결과는 [릴리스 근거](#development)에서 확인합니다.</sub>

[빠른 시작](#quick-start-with-the-demo) · [구조와 근거](#overview) · [설치](#install) · [단계·옵션](#stages) · [결과 읽기](#reading-results) · [검증 한계](#limitations-and-not-proven) · [최근 변경](#recent-changes) · [검증 자료](#development)

| 원하는 작업 | 사용할 명령 · 안내 |
|---|---|
| 가상 BOM 데모로 끝까지 실행해 보기 | `sxc.py demo` → `report` · [빠른 시작](#quick-start-with-the-demo) |
| Claude Code · Codex · Antigravity CLI에 설치 | [Claude Code](#claude-code) · [Codex](#codex) · [Antigravity CLI](#antigravity) |
| 네 계층 역할과 V1–V5 비교 방식 확인 | [왜 교차 검증인가](#why-cross-layer-verification) · [네 계층](#layers) · [V1–V5 비교](#verification) · [검사 ID 목록](#check-catalogue) |
| 내 PostgreSQL 테이블로 시작하기 | [두 역할 만들기](docs/setup-roles.sql)(기존 테이블은 파일 안의 `Existing data` 설명) · [설정 파일 참조](skills/semantic-crosscheck/references/config.md) · [데모 설정](demo/crosscheck.toml)을 본떠 엔터티 둘, 계층 하나, 지표 하나, gold SQL 하나로 시작 → `doctor --config` → `build`부터 차례로, 고치는 동안은 `verify --only v1,v2,v3` |
| `report` 판정·근거 종류·`not_proven` 읽기 | [결과 읽기](#reading-results) · [근거의 종류](#evidence-kinds) · [검증 한계](#limitations-and-not-proven) |
| 합성 반례·기대 행·데이터 규칙·선택 진단 | [합성 반례와 데이터 버전](#counterexamples-and-freshness) · [선택형 독립 검사](#standalone-checks) · [선택 진단](#optional-diagnostic-contracts) |
| 실행 환경·권한 경계·문제 해결·제거·라이선스 | [실행 환경](#requirements) · [보안 모델](#security-model) · [문제 해결](#troubleshooting) · [제거](#uninstall) · [라이선스](#license) |

> [!IMPORTANT]
> **`report`가 최종 판정입니다.** 필요한 검사가 실행되지 않았거나 오래된 결과이면 통과하지 않습니다. `PASS`와 함께 표시되는 `not_proven`도 읽어야 검증 범위를 알 수 있습니다.

---

<a id="quick-start-with-the-demo"></a>
## 🚀 빠른 시작

**가상 부품·BOM·주문·재고 데이터**를 전용 PostgreSQL 17 DB에 적재하고 정상(`clean`)·오류(`dirty`) 데이터를 끝까지 검증합니다. 저장소를 clone한 루트에서 실행합니다.

> [!CAUTION]
> `demo`는 loader 역할로 데모 테이블을 적재·재적재합니다. 이 예제는 버려도 되는 전용 DB에서 실행합니다.

### 1. Python 패키지 · 전용 DB · 두 역할 준비

`requirements/core.txt`로 `doctor`, `demo`, `build`, `cube`, `verify`, `report`를 실행할 수 있고, `reason`에는 [OWL·SHACL 패키지](#requirements)를 추가하는 `requirements/reason.txt`가 필요합니다. DB 역할 생성에는 psql과 superuser 권한이 필요하며, 접속할 서버에 맞게 `-h`·`-p`를 추가합니다.

```bash
python -m venv .venv
. .venv/bin/activate              # Windows: .venv\Scripts\activate
python -m pip install -r requirements/reason.txt

createdb -U postgres sxc_demo_db
psql -U postgres -d sxc_demo_db -v loader_role=sxc_loader -v check_role=sxc_check -v source_schema=sxc_demo -v output_schema=sxc_out -f docs/setup-roles.sql
```

암호 인증을 사용하면 psql 안에서 `\password sxc_loader`, `\password sxc_check`로 암호를 입력하고 파일이나 셸 이력에 남기지 않습니다([역할 템플릿](docs/setup-roles.sql)).

### 2. 접속 환경 지정 · Cube 어댑터 설치

loader는 `demo`에서만, check는 나머지 DB 단계에서 사용합니다. 암호 없는 DSN은 `PGPASSWORD`를 사용하며([두 역할의 암호 설정](#troubleshooting)), Java 11 이상을 `PATH`에 추가하거나 `SXC_JAVA`를 지정합니다. Cube 어댑터는 Node.js 22 이상과 npm으로 고정된 패키지와 SHA-256 검증 대상 네이티브 모듈을 내려받으며 설치 후 디스크 사용량은 약 355 MB입니다.

```bash
export SXC_PG_OWNER_DSN=postgresql://sxc_loader@localhost:5432/sxc_demo_db
export SXC_PG_DSN=postgresql://sxc_check@localhost:5432/sxc_demo_db
python skills/semantic-crosscheck/scripts/sxc.py cube-install
```

적재 전에 `python skills/semantic-crosscheck/scripts/sxc.py doctor --require core,reason,cube`로 환경을 미리 확인할 수 있으며, 이때 `./.sxc/doctor`가 생성됩니다. 원본 테이블의 검사 역할 권한은 데모 테이블을 만든 뒤 확인합니다.

### 3. 정상 데이터(clean) 7단계 검증

아래는 데모를 순서대로 실행하는 절차이며, 실제 의존성·최신성 계약은 [결과 읽기](#reading-results)에서 설명합니다.

<!-- md-viz:start:stages -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/demo-stage-checks-dark.svg">
  <img src="docs/images/demo-stage-checks.svg" width="640" alt="정상 데모 7단계: 검사 105건 중 verify에 48건 집중. 단계별 통과 검사 수 · 괄호는 함께 공시되는 NOT PROVEN (총 20줄). demo: 5건; doctor: 21건 (미증명 1); build: 8건 (미증명 2); reason: 10건 (미증명 6); cube: 7건 (미증명 2); verify: 48건 (미증명 8); report: 6건 (미증명 1)">
</picture>
<!-- md-viz:end:stages -->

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

<details>
<summary>정상 데모의 실제 기대 출력과 NOT PROVEN 20줄 펼치기</summary>

CLI 출력 원문을 유지했고 `next:` 줄만 생략했습니다. 아래 검사 수, `NOT PROVEN` 문장과 report의 `EVIDENCE` 줄은 문서 통합 테스트에서도 대조합니다. `reason` 출력은 0.10.0부터 구문 사전 검사를 포함합니다.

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

</details>

### 4. 오류 데이터(dirty)를 넣어 검출 확인

```bash
python skills/semantic-crosscheck/scripts/sxc.py demo --config demo/crosscheck.toml --variant dirty
python skills/semantic-crosscheck/scripts/sxc.py build --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py reason --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py cube --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py verify --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py report --config demo/crosscheck.toml
```

이 순서에서는 `demo`는 0, `build`는 1, `reason`은 1, `cube`는 0, `verify`는 1, `report`는 1로 종료합니다. 오류 데이터를 적재하는 명령 자체는 성공하지만, 뒤의 검사가 심어 둔 결함을 찾아냅니다. 실패한 검사의 화면 예시는 [실패한 실행 읽기](docs/reference/results.md#reading-a-failure)에 있습니다.

<details>
<summary>심어 둔 오류 9종과 실제 검사 결과 펼치기</summary>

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

</details>

---

<a id="overview"></a>
## 30초 안에 이해하기

부품·BOM·주문·재고를 SQL, 데이터 규칙, 온톨로지, 시맨틱 레이어로 표현하면 같은 업무를 여러 언어로 설명하게 됩니다. **각 계층이 따로 통과해도, 서로 같은 답을 낸다는 보장은 없습니다.** 설정 하나에서 네 계층을 만들고 원본 DB와 독립 `gold SQL`을 대조해 `report`로 판정합니다.

<!-- md-viz:start:layers -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/crosscheck-layers-dark.svg">
  <img src="docs/images/crosscheck-layers.svg" width="640" alt="설정 하나로 네 계층을 만들고 gold SQL과 교차 검증. 원본 DB, crosscheck.toml, gold SQL → 생성·대조하는 네 계층: PG 17+, SHACL, OWL, Cube → report">
</picture>
<!-- md-viz:end:layers -->

| 한눈에 보는 구성 | 내용 |
|---|---|
| **입력** | `crosscheck.toml` + 원본 테이블 + 독립적으로 작성한 gold SQL |
| **생성** | PostgreSQL 계층 폐포·SQL 뷰, SHACL shapes, OWL 온톨로지, Cube 모델 |
| **실행** | CLI `sxc.py` · Claude Code `/xc-*` · Codex · Antigravity CLI 플러그인 |
| **출력** | 검사 ID·건수·상태·수정할 설정 항목·검증하지 못한 범위 |
| **수정 지점** | 생성된 SQL·YAML 대신 `crosscheck.toml`을 수정하고 다시 실행 |

**계층이 일치하면 무엇을 알 수 있는가.** 네 계층은 모두 `crosscheck.toml` 하나에서 생성합니다. 그래서 계층끼리의 일치(SQL 위반 뷰와 SHACL, SQL 폐포·분류와 OWL 추론)는 같은 설정을 서로 다른 생성기와 엔진이 이 데이터에서 같게 해석했다는 것을 보여 줄 뿐, 설정이 옳다는 근거는 아닙니다. 독립 근거는 사람이 독립적으로 작성한 gold SQL, 업무 명세에서 옮겨 쓴 기대 행(`expect` 단계가 읽는 `[[gold.expect]]`의 `authored` 사례), 그리고 생성한 폐포 SQL을 쓰지 않고 원본 연결에서 다시 계산하는 Python 폐포 검산(`v3:closure_oracle:<h>`)입니다. 이미 가지고 있는 Cube 모델·OWL 온톨로지·SHACL shapes 파일은 검증 파이프라인의 입력이 아니며, `build`·`reason`·`cube`·`verify`가 검사하는 모델은 이 설정에서 생성한 것입니다. 생성한 Cube 모델은 비교하려고 만드는 것이라 조인과 설명이 적고, 업무에서 쓰는 Cube 모델을 대신하지 않습니다.

0.23.0부터 `report`는 모든 검사를 근거의 종류(사람이 쓴 gold SQL인 `authored`, 독립 재계산인 `recomputed`, 생성 계층끼리의 `generated`, 한쪽뿐인 `structural`, 변이 검사인 `mutation`)별로 세어 `report.md`의 `## Evidence` 절과 콘솔의 `EVIDENCE` 줄에 보여 주므로, 통과한 검사 중 생성 계층끼리의 일치가 얼마인지 따로 읽을 수 있습니다. 읽는 법은 [근거의 종류 읽기](docs/reference/results.md#evidence-kinds)에, 통과가 증명하지 못하는 범위는 [검증 한계](#limitations-and-not-proven)에 있습니다.

<!-- md-viz:start:evidence -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/clean-demo-evidence-dark.svg">
  <img src="docs/images/clean-demo-evidence.svg" width="640" alt="정상 데모 99건: 생성 계층 26건, 직접 작성 17건. 근거 종류별 통과 99건 (파랑: 독립 근거), structural (환경·형식): 43건; 근거 종류별 통과 99건 (파랑: 독립 근거), generated (생성 계층 간): 26건; 근거 종류별 통과 99건 (파랑: 독립 근거), authored (gold SQL): 17건; 근거 종류별 통과 99건 (파랑: 독립 근거), mutation (V4 변이): 12건; 근거 종류별 통과 99건 (파랑: 독립 근거), recomputed (폐포 검산): 1건; …">
</picture>

<details><summary>정상 데모 근거 수치 전체</summary>

| 항목 | 정상 데모 99건: 생성 계층 26건, 직접 작성 17건 |
|:--|--:|
| 근거 종류별 통과 99건 (파랑: 독립 근거), structural (환경·형식) | 43건 |
| 근거 종류별 통과 99건 (파랑: 독립 근거), generated (생성 계층 간) | 26건 |
| 근거 종류별 통과 99건 (파랑: 독립 근거), authored (gold SQL) | 17건 |
| 근거 종류별 통과 99건 (파랑: 독립 근거), mutation (V4 변이) | 12건 |
| 근거 종류별 통과 99건 (파랑: 독립 근거), recomputed (폐포 검산) | 1건 |
| V4 변이 14건 검출 출처 (9개 연산자 · 파랑: gold 검출), authored 검출 | 9건 |
| V4 변이 14건 검출 출처 (9개 연산자 · 파랑: gold 검출), generated\_only | 3건 |
| V4 변이 14건 검출 출처 (9개 연산자 · 파랑: gold 검출), 동등 변이 (미구분) | 2건 |

</details>
<!-- md-viz:end:evidence -->

---

<a id="why-cross-layer-verification"></a>
## 왜 교차 검증인가

대시보드의 필터, SQL 보고서의 조인, SHACL의 데이터 규칙, OWL의 관계 정의가 조금씩 어긋날 수 있습니다. 조인 때문에 건수가 늘거나, NULL 처리 방식이 다르거나, 계층을 특정 깊이에서 잘라 버려도 각 계층의 자체 테스트는 통과할 수 있습니다.

semantic-crosscheck는 같은 질문의 **서로 다른 표현을 비교**합니다. 불일치가 나오면 `next:` 줄이 말하는 곳부터 데이터·모델·기준 질의를 점검해 틀린 쪽을 고칩니다. 검사에 표시된 `config_ref`는 그 검사가 속한 항목이며, 그 항목이 옳을 수도 있습니다. 공통 설정이나 gold SQL 자체의 오류까지 자동으로 증명하는 것은 아니므로, 기준 질의를 별도로 작성하는 일이 중요합니다. `expect`는 업무 명세에서 쓴 기대 행과 gold SQL·Cube를 작은 fixture에서 함께 비교해, 두 쪽이 공유하는 실수의 일부를 잡습니다.

<a id="layers"></a>
### 네 계층의 역할

| 계층 | 역할 | 구현 · 검사 단계 |
|---|---|---|
| **PostgreSQL** | 부품 대장과 조립 관계를 보관하고, 어떤 하위 부품이 얼마나 필요한지 계산 | PostgreSQL 17, `WITH RECURSIVE`, `CYCLE`, `MERGE ... RETURNING merge_action()` · `build` |
| **SHACL** | 대장에 적힌 값이 정한 형식과 규칙을 지켰는지 점검 | SQL 위반 뷰 ↔ pySHACL의 위반 대상 키 · `build`, `reason` |
| **OWL · HermiT** | 부품의 종류·관계·분류와 양립할 수 없는 조건을 정의하고 추론 | OWL 2 클래스·공리, owlready2를 통한 HermiT · `reason` |
| **Cube Core** | 같은 지표·조인·필터 기준으로 업무 질문에 답하도록 조회 모델을 제공 | Cube 데이터 모델, 127.0.0.1의 로컬 어댑터 · `cube`, `verify` |

**온톨로지**는 개념·관계·분류의 의미를 설명하고, **시맨틱 레이어**는 조회할 지표와 계산 기준을 설명합니다. 이 도구는 지원하는 모델을 생성하고 둘 사이의 일치를 검사합니다. 온톨로지 설계, 원본 데이터 자동 정정, BI 화면 제공은 별도의 작업입니다.

<details>
<summary>처음 보는 약어와 용어 펼치기</summary>

| 용어 | 풀네임 · 뜻 | 여기서 쓰는 방식 |
|---|---|---|
| CTE | Common Table Expression · 공통 테이블 표현식 | 재귀 CTE로 계층 관계를 조회하고 순환을 검출 |
| RDF | Resource Description Framework · 자원 기술 프레임워크 | 주어·관계·목적어 형태로 검증용 데이터를 표현 |
| OWL | Web Ontology Language · 웹 온톨로지 언어 | 개념·관계·공리를 표현하고 HermiT로 추론 |
| SHACL | Shapes Constraint Language · RDF 데이터 제약 언어 | 생성한 shapes로 데이터를 검증하고 SQL과 비교 |
| BOM | Bill of Materials · 자재 명세서 | 가상 데모의 제품·하위 부품 구성 관계 |
| gold SQL | 직접 작성한 기준 SQL | 생성 모델과 별개로 계산한 비교 기준 |
| 계층 폐포 | 직접·간접 관계를 모두 펼친 결과 | 조상·자손 관계, 경로 수, 경로별 소요 수량의 합 |

</details>

<a id="verification"></a>
### V1–V5가 비교하는 것

| 검사 | 질문 | 비교 방식 |
|---|---|---|
| **V1 · 엄격 비교** | Cube와 기준 SQL이 같은 행을 반환하는가? | Cube 멤버 타입에 맞춰 모든 비교 열과 행을 대조 |
| **V2 · 층별 비교** | 특정 종류·범위에서만 어긋나지는 않는가? | 재현 가능한 층별 파라미터 순회 |
| **V3 · 질의 모양** | 합계·그룹 합·지표 조합과 원본 계층의 폐포가 맞는가? | 합계·가산성·지표 쌍 검사와 독립 Python 폐포 검산 |
| **V4 · 변이 검사** | 모델을 일부러 망가뜨리면 다시 실행한 검사 항목 하나라도 실패하는가? | 변형한 모델에 gold 항목(V1·V2)과 V3 항목을 다시 실행하고, 처음 실패한 항목의 종류를 `detection`으로 기록. 통과는 그 항목이 실패했다는 뜻이며, gold 질의가 변화를 검출한 것은 `detection = authored`일 때뿐 |
| **V5 · OWL 대조** | 추론한 관계·분류가 SQL과 같은가? | HermiT의 전이 폐포·정의 클래스 ↔ SQL · `reason` 단계 |

SHACL과 SQL의 위반 대상 비교, OWL 일관성, 생성 모델·권한 검사도 함께 수행합니다. V1–V5만으로 검사가 모두 끝나는 것은 아닙니다.

<details>
<summary>BOM 소요 수량을 계산하는 원리 펼치기</summary>

같은 부품에 도달하는 경로가 여러 개면, 각 경로에서 사용 수량을 곱한 뒤 모두 더합니다. 공유 하위 부품이 있는 DAG에서도 경로를 빠뜨리지 않아야 합니다.

$$
Q(a,d)=\sum_{p\in\mathrm{Paths}(a,d)}\prod_{e\in p}q_e
$$

`a`는 상위 부품, `d`는 하위 부품, `q_e`는 관계에 적힌 사용 수량입니다. 구현은 모든 경로를 나열하지 않고 레벨별로 경로 수와 수량을 누적합니다. 자세한 계약은 [설계 문서](docs/design.md)에서 확인합니다.

</details>

---

<a id="requirements"></a>
## 실행 환경

| 구성 요소 | 필요한 단계 | 요구 버전 | 최소 버전의 상류 지원 종료 |
|---|---|---|---|
| Python + pg8000 (`requirements/core.txt`) | 모든 단계 | **Python 3.11 이상** | 2027-10 무렵(보안 수정 종료) · [PEP 664](https://peps.python.org/pep-0664/) |
| PostgreSQL | DB를 사용하는 단계 | **PostgreSQL 17 이상** · `MERGE ... WHEN NOT MATCHED BY SOURCE`, `merge_action()`, `COPY ... ON_ERROR` 사용 | 2029-11-08(마지막 판) · [PostgreSQL 버전 정책](https://www.postgresql.org/support/versioning/) |
| psql 클라이언트 | `docs/setup-roles.sql` 실행 | 최근 버전 | — |
| OWL·SHACL 패키지(`requirements/reason.txt`): owlready2 · pySHACL · rdflib · owlrl · pyoxigraph · shacl, Python 3.13부터는 purrdf도 | `reason` | 파일에 고정된 버전 | — |
| Java | `reason`의 HermiT | **Java 11 이상** | 최소 2032-01까지(Eclipse Temurin 11) · [Adoptium 지원 일정](https://adoptium.net/support/) |
| Node.js + npm | `cube-install`, `cube`, `verify` | **Node.js 22 이상** | 2027-04-30 · [Node.js 릴리스 일정](https://github.com/nodejs/Release) |
| Cube 네이티브 모듈 지원 플랫폼 | `cube`, `verify` | Windows x64 · macOS arm64 · Linux x64/arm64 | — |

상류 지원 종료 날짜는 각 프로젝트가 공개한 일정을 2026-12-27에 확인한 값이며, 일정은 바뀔 수 있습니다. 이 저장소가 날짜를 강제하지는 않습니다. 최소 버전 가운데 상류 지원이 가장 먼저 끝나는 것은 Node.js 22(2027-04-30)이며, Node.js 최소 버전을 올리는 일은 Cube 1.8.47 고정을 옮기는 결정과 함께 합니다.

Cube는 항상 Tesseract SQL 플래너(`CUBEJS_TESSERACT_SQL_PLANNER=true`)로 실행하고 `cube:meta`에 Cube 버전과 플래너를 기록합니다. 기록이 없거나 다르면 report가 이전 결과를 최신으로 인정하지 않으므로, 0.3.0에서 만든 cube·verify 결과는 다시 실행합니다. Cube 1.8.47의 파일 크기와 SHA-256은 [native-sha256.json](skills/semantic-crosscheck/adapters/cube/native-sha256.json)에 고정되어 있습니다. Linux는 x64에서 **glibc 2.34** 이상, arm64에서 **glibc 2.30** 이상이 필요하며 musl은 지원하지 않습니다.

**지원 목록과 실제 통합 시험 범위는 다릅니다.** CI 단위 테스트는 Linux·Windows·macOS 15 Intel(x64, `macos-15-intel`)·macOS 15 Apple Silicon(arm64, `macos-15`) × Python 3.11/3.13으로 구성하고, Linux x64에서 PostgreSQL 17·Java 21·Node.js 22 통합과 데모를 실행합니다. 각 단위·통합 CI의 실제 성공 여부는 실행 후 검증 JSON에 기록합니다. Java 11 자체, macOS 및 Linux arm64의 Cube 전체 실행은 통합 시험하지 않았습니다.

---

<a id="install"></a>
## 설치

<a id="claude-code"></a>
### Claude Code

아래 명령은 사용자가 직접 입력하고 Claude Code를 재시작합니다. 에이전트가 `/plugin` 명령을 대신 실행할 수는 없습니다.

```text
/plugin marketplace add Technoetic/semantic-crosscheck
/plugin install semantic-crosscheck@semantic-crosscheck
```

기본 브랜치를 따라가는 설치입니다. 특정 릴리스 태그로 고정하려면 해당 태그를 복제한 뒤 로컬 경로를 등록합니다.

```bash
git clone --branch v0.67.0 --depth 1 https://github.com/Technoetic/semantic-crosscheck.git
```

```text
/plugin marketplace add /path/to/semantic-crosscheck
/plugin install semantic-crosscheck@semantic-crosscheck
```

이름은 `/xc-<단계>`이며, `/xc-install`은 `cube-install` 단계를, `/xc-preflight`는 `semantic-preflight` 단계를 실행합니다. Claude Code에 등록되는 전체 이름에는 플러그인 이름이 붙습니다(예: `/semantic-crosscheck:xc-doctor`). 이 문서에서는 줄여 씁니다. 각 단계의 역할과 옵션은 [단계·옵션·종료 코드](#stages)에 있습니다.

<details>
<summary>추가되는 36개 /xc-* 명령 목록 전체 보기</summary>

- **핵심 파이프라인:** [`/xc-doctor`](commands/xc-doctor.md) · [`/xc-demo`](commands/xc-demo.md) · [`/xc-build`](commands/xc-build.md) · [`/xc-reason`](commands/xc-reason.md) · [`/xc-cube`](commands/xc-cube.md) · [`/xc-verify`](commands/xc-verify.md) · [`/xc-report`](commands/xc-report.md) · [`/xc-install`](commands/xc-install.md)
- **선택 단계·진단:** [`/xc-expect`](commands/xc-expect.md) · [`/xc-data-rules`](commands/xc-data-rules.md) · [`/xc-counterexample`](commands/xc-counterexample.md) · [`/xc-cube-replay`](commands/xc-cube-replay.md) · [`/xc-tlp`](commands/xc-tlp.md) · [`/xc-shacl-corpus`](commands/xc-shacl-corpus.md) · [`/xc-shacl-repair`](commands/xc-shacl-repair.md) · [`/xc-grain`](commands/xc-grain.md) · [`/xc-boundary-schema`](commands/xc-boundary-schema.md) · [`/xc-preflight`](commands/xc-preflight.md) · [`/xc-sql-structure`](commands/xc-sql-structure.md) · [`/xc-okf`](commands/xc-okf.md) · [`/xc-knowledge-evolution`](commands/xc-knowledge-evolution.md) · [`/xc-ontop`](commands/xc-ontop.md) · [`/xc-robot`](commands/xc-robot.md) · [`/xc-rdfunit`](commands/xc-rdfunit.md) · [`/xc-contracts`](commands/xc-contracts.md) · [`/xc-self-audit`](commands/xc-self-audit.md) · [`/xc-morph-kgc`](commands/xc-morph-kgc.md) · [`/xc-odcs`](commands/xc-odcs.md) · [`/xc-ossie`](commands/xc-ossie.md) · [`/xc-pgvector-defaults`](commands/xc-pgvector-defaults.md) · [`/xc-oracle-ledger`](commands/xc-oracle-ledger.md) · [`/xc-shacl12-profile`](commands/xc-shacl12-profile.md) · [`/xc-sssom`](commands/xc-sssom.md) · [`/xc-mapping-evidence`](commands/xc-mapping-evidence.md)
- **선택 독립 검산·계획 비교:** [`/xc-measure-oracle`](commands/xc-measure-oracle.md) · [`/xc-plan-compare`](commands/xc-plan-compare.md). 두 진단은 기본 `report` 판정에 포함되지 않습니다.

</details>

<a id="codex"></a>
### Codex

릴리스 태그를 고정해 등록합니다.

```text
codex plugin marketplace add Technoetic/semantic-crosscheck --ref v0.67.0
codex plugin add semantic-crosscheck@semantic-crosscheck-local
```

Windows PowerShell에서 실행 정책 때문에 `codex.ps1`이 거부되면 두 명령의 `codex`를 `codex.cmd`로 바꿉니다. 설치 후 `$semantic-crosscheck:semantic-crosscheck verify` 또는 자연어로 단계를 요청할 수 있습니다. [Codex 사용 안내](skills/semantic-crosscheck/references/codex.md)를 참고합니다.

<a id="update"></a>
### 새 버전으로 바꾸기

Claude Code는 터미널에서 두 명령을 차례로 실행한 뒤 다시 시작합니다. 첫 명령을 빼면 새 버전이 있어도 이미 최신이라고 나옵니다.

```text
claude plugin marketplace update semantic-crosscheck
claude plugin update semantic-crosscheck@semantic-crosscheck
```

Codex는 등록할 때 태그를 고정하므로 `codex plugin marketplace upgrade`로는 바뀌지 않습니다. 마켓플레이스를 지우고 새 태그로 다시 등록합니다. 마지막 명령으로 버전을 확인합니다.

```text
codex plugin marketplace remove semantic-crosscheck-local
codex plugin marketplace add Technoetic/semantic-crosscheck --ref v0.67.0
codex plugin add semantic-crosscheck@semantic-crosscheck-local
codex plugin list
```

Antigravity CLI의 갱신 절차는 [Antigravity CLI 사용 안내](docs/antigravity.md)에 있습니다. 버전을 바꾸면 검증 엔진이 달라지므로 `cube-install`을 다시 실행한 뒤 `build`부터 다시 실행합니다. v0.66.0 이하에서 올리면 첫 `build`가 한 번 멈추고 지울 옛 객체의 `DROP` 문장을 보여 줍니다. 그 문장을 검사 역할로 실행한 다음 `build`를 다시 실행합니다([릴리스 노트](docs/releases/v0.67.0.md#before-you-update)).

<a id="antigravity"></a>
### Antigravity CLI

릴리스 태그의 `antigravity` 하위 폴더를 지정해 설치합니다. 저장소 루트는 Claude Code 형식으로 변환되므로 반드시 `/antigravity` 경로를 사용합니다.

```text
agy plugin install https://github.com/Technoetic/semantic-crosscheck/tree/v0.67.0/antigravity
```

공용 스킬 `semantic-crosscheck`와 36개 `/xc-*` 명령 스킬, Python 엔진, Cube 1.8.47 어댑터, 고정 `requirements/`, `demo/`, `examples/`가 함께 설치됩니다. 설치 확인·한계·갱신 절차는 [Antigravity CLI 사용 안내](docs/antigravity.md)를 참고합니다.

<a id="plugin-setup"></a>
### 플러그인 설치 후 준비

플러그인은 명령과 스크립트를 제공합니다. Python 환경·데이터베이스·Java·Node.js는 별도로 준비합니다.

1. **Python 3.11 이상 가상환경**을 활성화한 상태로 Claude Code, Codex 또는 Antigravity CLI를 시작하고 플러그인 디렉터리의 requirements를 절대 경로로 설치합니다(`reason.txt`는 `core.txt`도 포함).

   ```bash
   python -m pip install -r "<plugin root>/requirements/reason.txt"
   ```

   `<plugin root>` 예: `~/.claude/plugins/cache/semantic-crosscheck/semantic-crosscheck/0.67.0`, `~/.codex/plugins/cache/semantic-crosscheck-local/semantic-crosscheck/0.67.0`, `~/.gemini/config/plugins/semantic-crosscheck`. 패키지가 없으면 `/xc-doctor`가 실제 경로에 맞는 설치 명령을 안내합니다.
2. psql을 사용하는 superuser가 `docs/setup-roles.sql`로 **loader·check 역할**을 만듭니다.
3. Java를 `PATH`에 추가하거나 `SXC_JAVA`를 지정하고, Node.js와 npm을 준비해 `/xc-install` 또는 `sxc.py cube-install`로 **Cube 어댑터**를 한 번 설치합니다.
4. `/xc-doctor`를 실행하고, 데모에서는 [빠른 시작](#quick-start-with-the-demo) 순서를 따릅니다. 저장소를 clone하지 않았다면 `<plugin root>/demo` 폴더를 작업 폴더에 `sxc-demo`라는 이름으로 복사하고, 빠른 시작 명령의 `skills/semantic-crosscheck/scripts/sxc.py`와 `docs/setup-roles.sql` 앞에 `<plugin root>/`를 붙이고 `demo/crosscheck.toml`을 `sxc-demo/crosscheck.toml`로 바꿉니다.

<a id="environment-variables"></a>
<details>
<summary>환경 변수 전체 보기</summary>

`crosscheck.toml`에는 DSN 자체 대신 **환경 변수 이름**을 적습니다.

| 변수 | 사용하는 단계 | 의미 |
|---|---|---|
| `SXC_PG_DSN` | DB 단계(`expect` 제외)·Cube | 검사 역할 DSN: `postgresql://user@host:port/database[?sslmode=...]` · `source.dsn_env`로 이름 변경 가능 |
| `SXC_PG_OWNER_DSN` | `demo` | 가상 데이터를 적재하는 loader 역할 DSN · `source.owner_dsn_env`로 이름 변경 가능 |
| `PGPASSWORD` | DB 단계·Cube | 암호가 없는 DSN의 암호 · pg8000은 `~/.pgpass`를 읽지 않음 |
| `SXC_JAVA` | `doctor`, `reason` | Java 실행 파일의 절대 경로 또는 `PATH`의 명령 이름 |
| `SXC_CUBE_HOME` | `cube-install`, `doctor`, `cube`, `verify`, `expect` | Cube 설치 위치 · 기본값은 사용자 캐시 |
| `SXC_CUBE_DEBUG` | `cube`, `verify`, `expect` | `1`이면 Cube 오류 전문을 `server.log`에 기록 · 행 값이 포함될 수 있어 로컬 디버깅에만 사용 |
| `SXC_DEBUG` | `doctor`·`demo`·`build`·`reason`·`cube`·`verify`·`report`·`cube-install`·`counterexample`·`cube-replay`·`tlp`·`shacl-corpus`·`data-rules`·`expect` | `1`이면 예상 밖 예외의 traceback 출력 · 로컬 디버깅에만 사용. 그 밖의 모든 단계(선택 진단)와 `counterexample --constraint-audit`, 사례에 `spec_source`가 있는 `expect`는 이 변수를 읽지 않고 고정된 사유 코드만 출력 |
| `SXC_EXPECT_DSN` | `expect` | 사용자가 적재한 전용 fixture DB의 DSN · `--dsn-env`로 이름 변경 가능 · 이 환경에 설정된 운영 DSN 변수와 값이 같거나 같은 호스트·포트·DB를 가리키면 거부. 같은 서버를 다른 이름으로 가리키면 알아내지 못하므로 전용 DB를 사용 |

PowerShell에서는 `$env:SXC_PG_DSN = "..."` 형식으로 지정합니다.

</details>

---

<a id="stages"></a>
## 단계·옵션·종료 코드

모든 단계는 `python skills/semantic-crosscheck/scripts/sxc.py <stage> [--config PATH] [--out DIR] [--quiet]` 꼴로 실행합니다. `--config`는 설정 파일, `--out`은 결과 폴더를 정하고, `--quiet`는 요약 한 줄만 출력하게 합니다. `--out`으로 지정한 폴더의 `cube/model/`에 도구가 쓰지 않았거나 그 뒤에 고친 `.yml`·`.yaml` 파일이 있으면 `cube`는 모델 파일을 하나도 바꾸지 않고 exit 2로 멈춥니다. 합성 시험이나 파일 감사처럼 설정을 읽지 않는 단계는 `--config`를 거부하며, 그 목록은 참조 문서의 공통 옵션에 있습니다. `sxc.py --version`은 버전을 표시합니다. 단계 표, 단계별 옵션, 종료 코드, 선택 진단의 옵션은 [단계·옵션·종료 코드 참조](docs/reference/cli.md)에 있습니다.

---

<a id="counterexamples-and-freshness"></a>
## 합성 반례와 데이터 버전 추적

`counterexample`은 전용 시험 DB에서 두 SQL 파일을 같은 합성 CTE 데이터(NULL·중복 조인·BOM 다중 경로·날짜 경계)로 실행해 차이를 드러내고, 결과 차이가 유지되는 행만 남겨 재현용 `fixture.json`을 만듭니다. `[source]`의 `data_revision_sql_file`과 `runtime_evidence = true`를 선택 설정하면 데이터 버전과 실제 실행 환경 해시를 검증 시작·종료와 보고서에 묶을 수 있습니다.

| 기능 | 핵심 옵션 · 설정 | 안내 문서 |
|---|---|---|
| SQL 쌍 반례·구조 축소·유한 도메인 | `--shrink-strategy structured`, `--witness-schema FILE`, `--constraints FILE`, `--constraint-audit FILE` | [반례 생성 안내](skills/semantic-crosscheck/references/counterexamples.md) · [제약 감사](docs/constraint-audit.md) |
| BOM 변환 검사 · 전수(3,486건) | `--metamorphic-sql FILE`, `--scenario bom_exhaustive` | [반례 생성 안내](skills/semantic-crosscheck/references/counterexamples.md) |
| 독립 검산 · 변이·OWL 합성 예제 | V3 `v3:closure_oracle:<h>`, `--mutation-operator`, `reason --synthetic-witnesses` | [검증 계약](docs/design.md#7-verification-semantics) |
| 데이터 버전 · 실행 환경 바인딩 | `[source]` `data_revision_sql_file`, `runtime_evidence = true` | [설정 안내](skills/semantic-crosscheck/references/config.md#actual-runtime-binding-opt-in) |

<details>
<summary>합성 반례 · 독립 검산 · 버전 바인딩 상세 규약과 실행 예 펼치기</summary>

- **반례 탐색과 축소:** 차이가 발견되면 비교 실패(exit 1), 예산 안에서 발견하지 못하면 `not_run`입니다. 쿼리 오류는 반례로 세지 않고, 행 삭제에 대한 최소성과 전체 최소를 구분합니다. 두 SQL 파일 비교에서는 `--shrink-strategy structured`로 FK 의존 행 묶음 삭제와 비키 값 단순화를 선택할 수 있으며(기본 `rows`), 실제 불일치와 무결성을 유지한 변환만 수용합니다.
- **제약 감사와 유한 도메인:** 선택 기능 [`--constraint-audit FILE`](docs/constraint-audit.md)은 같은 SQL 쌍을 선언된 제약과 명시적으로 완화한 제약 밖에서 각각 유한 탐색합니다(제약 밖 불일치는 `not_run` 진단; [합성 COUNT 예제](examples/constraint-audit/)). `--witness-schema FILE`은 사용자가 선언한 타입·유한 값 목록·행 수 범위에서 시험 데이터를 생성하며 `python -m pip install -r requirements/witness.txt`와 `--solver-timeout-ms 3000`을 사용합니다. 실제 PostgreSQL 비교로 반례를 확인하며, 미발견·UNSAT·시간 초과·Z3 미설치는 동등성 증명이나 PASS가 아닙니다. 축소·재생도 선언 범위를 유지하며, 이 두 기능은 mutation/metamorphic 모드와 조합할 수 없고 스키마 모드는 `--scenario`를 대체합니다([입력 형식과 상한](skills/semantic-crosscheck/references/counterexamples.md#structured-reduction-and-typed-finite-domain-inputs)). `--constraints examples/counterexamples/constraints.json`을 추가하면 선언한 PK·UNIQUE·NOT NULL·FK·CHECK를 지키는 데이터만 실행·축소하며 재현할 때도 같은 프로필 파일이 필요합니다(실제 운영 DB 제약을 자동 증명하는 기능은 아님).
- **BOM 메타모픽 · 전수 검사:** `--metamorphic-sql examples/counterexamples/bom_diamond-reference.sql`은 정답 SQL 없이 다이아몬드 펼침·간선 수량 배수·분리 성분 추가·단위 중간 노드 삽입 네 가지 변환에서 경로 곱 합 관계를 정확한 십진수로 비교합니다(위반 시 exit 1과 `fixture.json`, 미적용 시 `not_run`; 변환에 불변인 간선 방향·수량 열 오류는 잡지 못하며 gold 비교를 대신하지 않음). v0.6.0부터 `--scenario bom_exhaustive`를 함께 주면 부품 2~4개·BOM 줄 1~5개·쌍마다 최대 2줄·`qty_per` 1 또는 2인 연결된 비순환 BOM 1,743종(동형 대표)을 두 가지 부품 이름 배치로 모두 실행하고(3,486건), 각 결과를 독립 폐포 검산의 정확한 수량과 비교합니다(`counterexample:metamorphic:oracle`). 허용 사례를 모두 비교해야 통과하며(`--constraints` 제외 사례는 `not_proven`), 첫 실패 중단이나 단건 재현 시 나머지는 `not_run`입니다. `--max-examples`는 생략하거나 3,486 이상이어야 합니다.
- **BOM 독립 검산 (v0.5.0~):** V3가 원본 연결과 저장된 폐포를 같은 읽기 전용 스냅샷에서 읽고, 별도의 Python 계산으로 소요 수량·논리 경로 수·최단/최장 깊이를 대조합니다. 같은 두 부품의 여러 BOM 줄은 수량을 합친 하나의 연결로 계산하며 논리 경로 수는 중복 BOM 줄 수를 세지 않습니다. 미지원 자료형·계산 상한은 `not_run`, 오류 모드의 순환과 최대 깊이 초과는 실패입니다. v0.6.0부터 순환 보고 모드(`on_cycle = "report"`)도 Tarjan 강연결요소로 순환 안의 연결을 지운 뒤 비교하고 지운 연결 수를 `not_proven`에 밝힙니다.
- **변이·OWL 합성 예제 (v0.5.0~):** `--mutation-operator`는 V4의 9개 연산자 이름을 지원하며, `--gold-sql`을 함께 주면 원본과 기준 SQL이 일치할 때만 기준 SQL이 변이를 검출했다고 기록합니다(실제 Cube 모델 대응은 별도 확인, 실제 데이터의 V4 판정을 바꾸지 않음). `reason --synthetic-witnesses`는 정의된 분류의 양성·대조 예제를 HermiT·SQL·독립 기대 결과로 검사하며, 실제 데이터에서 비어 있는 분류의 `not_proven`은 유지합니다(미분류를 명시적 부정 사실로 해석하지 않고 실제 열 자료형 전체를 검증하지 않음).

```text
python skills/semantic-crosscheck/scripts/sxc.py reason --config crosscheck.toml --synthetic-witnesses
python skills/semantic-crosscheck/scripts/sxc.py counterexample --mutation-operator measure_agg_to_max --reference-sql examples/counterexamples/mutation_agg-original.sql --candidate-sql examples/counterexamples/mutation_agg-mutant.sql --gold-sql examples/counterexamples/mutation_agg-gold.sql --constraints examples/counterexamples/constraints.json --out .sxc
```

두 번째 명령의 차이 검출은 정상적인 `fail`/exit 1입니다. 같은 입력에 `--replay .sxc/counterexample/fixture.json`을 추가하면 재현합니다. 일반 검증 파이프라인의 최종 판정과 구분해서 읽습니다.

- **데이터 버전과 실행 환경 바인딩:** `[source]`의 `data_revision_sql_file`을 지정하면 검증 시작·종료와 보고서에서 실제 DB 버전을 조회해 해시로 연결합니다(데이터 소유자가 관련 변경과 같은 트랜잭션에서 갱신하고 과거 값을 재사용하지 않아야 함). 버전·엔진·조회 파일이 달라지면 기존 PASS를 재사용하지 않으며, 미설정 시 데이터 버전은 미확인으로 표시되고 원본 행은 이 설정 없이도 견줍니다(SQL과 Cube의 여러 세션에 공통 스냅샷을 제공하지는 않음). `[source]`에 `runtime_evidence = true`를 지정하면 실제 PostgreSQL 버전·의미 설정, Node·Java 버전, 사용한 HermiT와 Cube 설치 파일의 해시도 연결합니다(기본값 꺼짐, 전체 실행 환경이 설치돼 있어야 함).

</details>

<a id="reading-results"></a>
## 결과 읽기

단계 결과(`result.json`)와 `report`의 줄을 읽는 법은 [결과 읽기 참조](docs/reference/results.md)에 있습니다.

<a id="evidence-kinds"></a>
### 근거의 종류 읽기

검사마다 붙는 근거의 종류는 [결과 읽기 참조의 같은 절](docs/reference/results.md#evidence-kinds)에 있습니다.

<a id="reading-a-failure"></a>
### 실패한 실행 읽기

실패한 실행의 예와 읽는 법은 [결과 읽기 참조의 같은 절](docs/reference/results.md#reading-a-failure)에 있습니다.

<a id="check-catalogue"></a>
## 검사 ID 목록

검사 ID 목록은 [검사 ID 참조](docs/reference/check-ids.md)에 있습니다. 정식 목록과 판정 규칙은 [설계 문서 6절](docs/design.md#6-check-catalogue)입니다.

---

<a id="security-model"></a>
## 보안 모델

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

Cube의 기본 오류 로그에는 오류 클래스·코드·대략적인 범주를 남기고 메시지 전문은 제외합니다(모델 컴파일 오류는 텍스트 보존). **주의:** `SXC_CUBE_DEBUG=1`은 DB 행 값이 포함될 수 있는 Cube 오류 전문을 저장하고, `SXC_DEBUG=1`은 traceback을 출력하므로 디버그 결과는 로컬에서만 확인합니다. [보안 정책·TLS·취약점 제보](SECURITY.md)

<a id="troubleshooting"></a>
## 🧰 문제 해결

<details>
<summary>설치·버전·어댑터 문제</summary>

- **Java**: `reason:java` 실패 또는 reason exit 3이면 Java 11 이상을 설치하고 `PATH`나 `SXC_JAVA`의 절대 경로를 확인합니다. 상대 경로는 doctor가 거부합니다.
- **Node.js**: `cube:node` 실패 또는 cube-install exit 3이면 Node.js 22 이상과 npm, CPU 아키텍처, `PATH`를 확인합니다. 실행 파일은 현재 디렉터리에서 찾지 않습니다.
- **glibc**: Linux x64는 2.34, arm64는 2.30 이상이 필요합니다. `ldd --version`으로 확인합니다. 설치 smoke test 로그는 `.sxc/cube_install/smoke.log`입니다.
- **어댑터 변경**: `reason=adapter_files_changed` 또는 설치가 다른 checkout 파일로 만들어졌다는 오류면 `sxc.py cube-install`을 다시 실행합니다. `--force`는 필요하지 않습니다.
- **별도 설치 위치**: `cube-install --home DIR`을 사용했다면 다른 단계에서 `SXC_CUBE_HOME=DIR`을 지정합니다.
- **프록시·오프라인 설치**: 로컬 Cube 질의는 `HTTP_PROXY`·`HTTPS_PROXY`·시스템 프록시를 무시하므로 `NO_PROXY` 설정이 필요 없습니다. cube-install은 npm 프록시 설정과 네이티브 다운로드의 `HTTPS_PROXY`를 사용합니다. 오프라인이면 `native-sha256.json`의 tarball을 별도로 받은 뒤 `--native-file`로 넘깁니다. 무결성 검증은 동일합니다.

</details>

<details>
<summary>DB 역할·암호·TLS 문제</summary>

- **두 역할의 암호**: pg8000은 `~/.pgpass`를 읽지 않습니다. demo에서는 loader의 `PGPASSWORD`, 나머지에서는 check의 `PGPASSWORD`를 지정하거나 각 DSN에 URL percent-encoding한 암호를 사용합니다. bash에서는 `read -rs PGPASSWORD && export PGPASSWORD`로 화면에 보이지 않게 읽을 수 있습니다.
- **TLS**: `sslmode=verify-ca`·`verify-full`(또는 `PGSSLMODE`·`PGSSLROOTCERT`)만 서버 인증서를 검증합니다. `require`는 인증서 검증 없는 암호화, `allow`·`prefer`는 Python(pg8000)에서만 기회적 TLS이며 Cube에서는 평문 강등 대신 exit 3으로 거부합니다. 대소문자 무관 정규화와 중복 `sslmode`/`sslrootcert`·`sslcert`/`sslkey`/`channel_binding`/`sslnegotiation`/`target_session_attrs` 등 미지원 libpq 매개변수 및 대응 `PG*` 환경변수 거부가 적용됩니다. [TLS 계약](SECURITY.md#tls)을 참고합니다.
- **권한**: `privileges:no_write`는 원본을 바꿀 권한·소유권을 제거하거나 다른 검사 역할을 사용하라는 뜻입니다. 구체화된 뷰의 `MAINTAIN`도 `REFRESH`로 행을 바꿀 수 있어 실패로 봅니다. `privileges:temporary`는 임시 테이블을 위한 `GRANT TEMPORARY`가 필요합니다.
- **데모 테이블**: 기존 `sxc_demo` 테이블의 열 구조가 다르면 demo는 exit 2이며 테이블을 삭제하지 않습니다. 새 전용 DB를 사용합니다. `demo:load` 오류의 next 행동은 권한·FK·제약·다른 세션 등의 SQLSTATE를 설명합니다.

</details>

<details>
<summary>결과가 오래되었거나 실행이 실패할 때</summary>

- **오래된 결과**: 의존 단계가 나중에 실행되었으면 next가 지시한 순서로 다시 실행하고 report를 만듭니다. 설정·gold SQL 변경도 fingerprint로 검출합니다. 파일을 바이트 단위로 비교하므로 주석이나 줄 끝만 바꿔도 다시 실행해야 하고, 원래 내용으로 되돌리면 이전 결과가 다시 유효합니다. 통과한 뒤에 원본 행(`why=data_changed`), 생성한 테이블·뷰(`generated_tables_changed`), 생성한 파일(`generated_files_changed`), DB(`database_changed`)가 달라져도 통과로 세지 않습니다([이유와 할 일](docs/reference/results.md#changed-after-the-check)). 두 번 읽는 사이에 되돌린 변경은 보지 못합니다. `source.data_fingerprint`가 `"disclose"`이면 원본 변경을 알리기만 하고 `"off"`이면 견주지 않으며, DSN 변수가 없으면 DB를 읽지 않습니다. SQL과 Cube는 같은 스냅샷을 읽지 않습니다.
- **설정 경로 오타**: `--config <name>: no such file`과 exit 2는 아무 단계도 실행하지 않았다는 뜻입니다.
- **자원 제한**: SHACL·OWL 제한을 초과하면 not_run입니다. `verify.shacl_max_rows`·`verify.owl_max_individuals`와 입력 크기를 검토하고 reason을 다시 실행합니다.
- **Cube 시작 실패**: exit 3과 정리된 오류가 나오면 `cube/server.log`를 확인합니다. 오류 전문이 필요하면 `SXC_CUBE_DEBUG=1`로 로컬에서 재실행합니다.
- **예상 밖 예외**: exit 1과 예외 종류·위치가 출력됩니다. 로컬에서 `SXC_DEBUG=1`로 traceback을 확인합니다. 진단 단계처럼 `SXC_DEBUG`를 읽지 않는 단계는 예외 종류 대신 고정된 사유 코드(`reason=diagnostic_error` 등)만 출력합니다([환경 변수 표](#environment-variables)).

</details>

---

<a id="standalone-checks"></a>
## 선택형 독립 실행 검사

아래 검사는 기본 `report` 판정에 포함되지 않으며, 성공해도 운영 V1–V5의 실데이터 검증 범위를 넓히지 않습니다. 기본 환경에는 새 Python 의존성을 추가하지 않으며 엔진 부재·시간 초과·잘못된 보고서·불안정한 입력을 통과로 처리하지 않습니다.

| 명령 | 검사 대상과 핵심 동작 | 문서 · 예제 |
|---|---|---|
| `cube-replay` | 9개 변이 템플릿의 고정 합성 데이터를 실제 Cube 원형·변형 모델과 gold SQL로 비교 (`SXC_CUBE_REPLAY_DSN`, `--allow-scratch-schema`) | [실제 Cube 재생](docs/cube-replay.md) |
| `tlp` | 비재귀 SQL의 참·거짓·NULL 분할 비교와 NoREC(`--oracle norec`) 건수 비교 (`SXC_TLP_DSN`) | [SQL TLP 검사](docs/tlp.md) |
| `shacl-corpus` | 고정 예제 및 W3C SHACL core 프로필 사례를 pySHACL·Apache Jena(`SXC_JENA_HOME`)로 대조 | [독립 SHACL 코퍼스](docs/shacl-corpus.md) |
| `expect` | 전용 fixture DB(`SXC_EXPECT_DSN`)에서 `[[gold.expect]]` 기대 행과 gold SQL·Cube를 비교해 `common_mode`·`regression` 검출 | [명령 안내](commands/xc-expect.md) · [경계 예제](examples/expect-boundaries/fixture-spec.md) |
| `data-rules` | 6종 데이터 규칙을 한 READ ONLY REPEATABLE READ 스냅샷에서 PostgreSQL SQL과 독립 Python으로 이중 평가하고 조회 뷰 검증 | [데이터 규칙](docs/data-rules.md) · [예제](examples/data-rules/) |

<details>
<summary>선택형 독립 검사 5종의 상세 계약과 범위 펼치기</summary>

- **[실제 Cube 재생](docs/cube-replay.md):** 운영 설정을 읽지 않으며 `--config`를 거부합니다. 기존 9개 변이 템플릿의 고정 합성 데이터를 별도 시험 DB의 전용 스키마에 넣고, 실제 생성·변형 모델을 Cube로 실행해 독립 gold SQL과 원형은 일치하고 변형은 달라야 통과합니다. `SXC_CUBE_REPLAY_DSN`과 명시적 `--allow-scratch-schema`가 필요하며 이 실행이 만든 스키마만 정리합니다.
- **[SQL TLP 검사](docs/tlp.md) · NoREC (0.10.0~):** 검토한 비재귀 SQL을 참·거짓·NULL로 나누고 `UNION ALL`로 합쳐 행의 중복과 COUNT/SUM을 비교합니다(`SXC_TLP_DSN`, 빈 집합·NULL·정확한 소수·입력 변경·재생 검사; 업무적 정답이나 범용 동등성 증명은 아님). `tlp --oracle norec --spec examples/tlp/norec-count.json`으로 WHERE에서 센 건수와 CASE/SUM으로 센 건수를 비교하며(`count(*)` 전용), 관계를 먼저 고정하므로 최적화·인덱스 검사 범위는 제한됩니다.
- **[독립 SHACL 코퍼스](docs/shacl-corpus.md):** 기존 class/bounds 범위의 고정 예제와 독립 기대 보고서를 pySHACL·Apache Jena에 각각 대조합니다(실제 확인한 Jena 6.3.0은 Java 21 사용, 기본 HermiT 요구 환경은 유지). 0.9.0부터 `--w3c-suite [DIR]`(생략 시 `SXC_W3C_SHACL_SUITE`)은 W3C SHACL 시험 모음 core 사례 중 sxc 프로필(`sh:class`·세 숫자 범위·Violation/Warning 심각도, 0.11.0부터 속성 shape의 IRI 값 `sh:lessThan`·`sh:lessThanOrEquals`) 안의 사례만 실행하고, `sh:datatype`·개수·복합/재귀 경로·SPARQL·`sh:closed` 같은 프로필 밖 사례는 이유와 함께 `not_run`입니다. 고정 커밋(w3c/data-shapes `4198021`)은 SHA-256 해시로 확인하며(`--allow-unpinned-suite`는 `w3c:suite`가 `not_run`), 98개 중 9개 사례가 프로필 안이고 두 엔진(2026-12-27, pySHACL 0.40.2·Apache Jena 6.3.0) 모두 통과했습니다(나머지 89개는 `not_run`, `sh:minInclusive`는 고정 예제로 확인). 시험 모음은 W3C Software and Document License로 시험 때만 읽고 저장소에 넣지 않으며, sxc exporter는 시험하지 않으므로 고정 예제와 `--out`을 따로 주어 둘 다 실행합니다.
- **[문자 그대로 기대 행](commands/xc-expect.md):** `[[gold]]` 항목에 선택 `[[gold.expect]]` 사례(파라미터, 기대 행, 출처 `authored`/`captured`, 명세 위치 `spec`, 선택 `fixture_sha256` 고정값)를 두면, `expect`가 미리 적재한 전용 fixture DB(`SXC_EXPECT_DSN`, `--allow-fixture-database`)에서 build·cube를 돌리고 gold SQL과 Cube를 각각 실행해 기대 행과 비교합니다. 둘이 서로 같은데 기대 행과 다르면 `common_mode`(authored)·`regression`(captured), 한쪽만 다르면 `gold_mismatch`·`cube_mismatch`, 서로 다르게 틀리면 `both_mismatch`로 실패합니다. 고정값은 `expect:fixture`의 `fixture_sha256`으로 비교하며 원본 테이블의 이름·행·열 순서와 자료형(비ASCII 텍스트는 DB 인코딩 포함)으로 정해집니다. 운영 설정을 읽지만 운영 DSN과 같거나 같은 호스트·포트·DB를 가리키면 거부하며(다른 별칭 서버는 감지 불가하므로 전용 DB 사용), fixture SQL은 실행하지 않고 모든 사례가 하나의 fixture DB를 공유합니다. 명세에서 쓴 `authored` 행만 독립 근거이고 `captured` 행은 회귀 감지용입니다. 사례를 고치면 `crosscheck.toml`이 바뀌므로 `report` 전에 운영 단계를 다시 실행합니다. 예제는 `examples/expect/`에 있고, 독립 작성 경계 예제([examples/expect-boundaries/fixture-spec.md](examples/expect-boundaries/fixture-spec.md))는 원시 NULL·필터 제외 0·복합 키 세 개의 SHA 고정 `authored` 사례를 PostgreSQL 17+·Cube 1.8.47에서 확인합니다.
- **[데이터 규칙](docs/data-rules.md) (0.22.0~, [명령](commands/xc-data-rules.md)):** `[data_rules]` 표가 가리키는 별도 규칙 파일에 여섯 종류(`row`·`duplicate`·`mode_outlier`·`same_signature`·`stored_metric`·`text_quantity`)의 타입이 있는 규칙과 업무 규칙 예제 행(`[[rule.example]]`)을 둡니다. `data-rules`는 하나의 READ ONLY REPEATABLE READ 스냅샷에서 바인딩한 PostgreSQL SQL과 SQL을 보지 않는 표준 라이브러리 Python으로 두 번 평가하고 정규화한 결과 다중집합을 비교합니다. 두 결과가 같고 예제도 맞을 때만 `rule:<id>`가 판정을 받으며, 다르면 `not_run`(`paths_disagree`), 같은데 예제와 다르면 `rule_example:<id>`가 `common_mode`로 실패합니다. `views = true`(기본값)이면 `build`가 `v_rule_<id>`와 `v_rules_subjects`를 만들고 `data-rules`가 정해진 순서(`ord`)의 일치를 확인합니다(찾은 키는 `SELECT * FROM sxc_out.v_rules_subjects ORDER BY ord`로 DB에서 직접 조회). 미지원 열 형식·비결정적 정렬 규칙(collation)·NaN·NULL/중복 키·순환·행 예산은 `not_run`입니다. DB에 쓰지 않으며 `report`는 `[data_rules]`가 있을 때 `not_proven` 한 줄만 더합니다. `[data_rules]`가 없는 설정은 엔진 fingerprint 외에 바뀌지 않으며, `[[shapes]]`는 한 열의 class·범위 규칙과 SHACL 대조에 계속 씁니다([예제](examples/data-rules/)).

</details>

<a id="limitations-and-not-proven"></a>
## 검증 한계와 not_proven

**PASS는 이 데이터에서 수행한 검사들이 불일치를 찾지 못했다는 뜻입니다.** 모든 업무 규칙의 정확성이나 일반적인 모델의 무결성을 보증하지 않습니다.

<details>
<summary>증명하지 못한 범위 상세 보기</summary>

| 증명하지 못한 범위 | 이유 |
|---|---|
| 빈 층 | 해당 종류의 데이터가 없어 V2 비교 대상 없음 |
| 0행 비교 | 양쪽 모두 0행인 V1·V2 비교는 통과함. 0.23.0부터 그런 검사를 모두 verify와 report의 `evidence`에, 그중 authored 검사를 report의 `EVIDENCE` 0행 줄에 나열하고, 실행한 모든 비교가 0행인 gold 질의에는 `not_proven` 줄을 남김. 0.25.0부터는 생성 계층끼리의 빈 비교도 알림: pySHACL과 SQL 뷰가 모두 위반 키를 찾지 않은 `shacl:<id>`·`shacl:pair:<id>`(내보낸 행이 하나도 없던 검사는 따로 적음), OWL과 SQL 모두 폐포 쌍이 없는 `v5:closure:<h>`, 키를 하나도 비교하지 않은 `v3:pair:<member>+<member>`는 그대로 통과하되 `detail`에 `empty: true`를 남기고 `not_proven` 줄에 나열함. `verify.gold_observation = "require"`에서도 판정은 같음. 0.26.0부터는 기대 행·gold·Cube가 모두 0행인 `expect` 통과 사례도 `empty: true`와 `not_proven` 줄을 남김. 그래도 비교한 행이 있는 바인딩·층·파라미터를 더하는 일은 사용자 몫임 |
| 동등 변이 | 현재 데이터에서 모델을 바꿔도 결과가 같아 V4로 구분 불가. 증인 0은 모델의 공개 멤버에 대한 어떤 Cube 질의도 답이 같을 때만 나와야 하므로 `closure_join_swap` 증인은 폐포 쌍의 두 끝이 서로 다른 지표 행에 붙는 쌍을 셈(두 값이 같아도 셈). 0.13.0까지는 두 끝의 값만 비교해(`sum`·`count`는 행이 없으면 0) 부품마다 값이 같은 갈래·다이아몬드나 한 끝 0·다른 끝 행 없음을 동등으로 보고 실행하지 않았음. Cube는 폐포의 `many_to_one` 조인으로 닿은 지표를 그룹마다 지표 cube의 서로 다른 기본키로 집계하므로 갈래·다이아몬드는 값이 같아도 그룹별 합계가 달라짐. 한 끝 0·다른 끝 행 없음은 `zero_if_null`이 아니면 V1이 NULL과 0을 구분해 드러나고, 끝을 공유하는 다른 쌍이 없고 두 끝 값이 같은 쌍은 공개 차원인 지표 `key`로만 드러남. 이제는 실행해 살아남으면 V4 실패로 보고함 |
| SQL에서만 비교한 규칙 | `sql_violation` 제약. 한 shape에 class와 범위가 함께 있는 제약은 `sh:class` 속성 shape와, 같은 열 값을 리터럴로 담은 값 술어(`<entity>.<column>/value`)의 범위 속성 shape 두 개로 SHACL과 비교함(0.5.0까지는 SQL에서만 비교). 같은 열에 서로 다른 RDF 값 유형이 필요한 shapes(class와 범위, 서로 다른 class)는 값 그룹별 데이터 그래프로 나눠 SHACL과 비교함. 0.11.0부터 `verify.shacl_pairs = true`를 켜면 다른 제약 없이 전체가 정확히 `t.<a> <op> t.<b>`(`>`·`>=`·`<`·`<=`)인 `sql_violation`만 `sh:lessThan`·`sh:lessThanOrEquals`로 바꿔 `shacl:pair:<id>`로 따로 비교함. 두 열이 NaN·무한대 없는 기본형 `smallint`·`integer`·`bigint`·`numeric`이고(이 형식 위의 도메인은 `column_type`) 대상 키가 중복되지 않을 때만 비교하며, 아니면 `not_run`. `not_run`인 쌍 검사가 있으면 reason과 report는 통과할 수 없으니 열 형식이나 데이터를 고치거나 `verify.shacl_pairs = false`로 꺼야 함. 주석·형 변환·식·`=`·`<>`는 계속 SQL에서만 비교함. 통과는 이 스냅샷에서 pySHACL과 SQL 뷰가 같은 행을 가리킨다는 뜻이며 규칙의 옳음은 증명하지 않음. 0.67.0부터 `[ontology]` 없이 모든 shape이 SHACL로 나타낼 수 없는 `sql_violation`이면 `report`가 `reason`을 요구하지 않고, SQL로만 검사했다는 줄을 `not_proven`에 남김 |
| `real`·`double precision` 지표 | 합계·최솟값·최댓값의 마지막 자릿수가 Cube와 PostgreSQL에서 다를 수 있고, 합은 더하는 순서에 따라 달라짐. 허용 오차가 없으므로 맞는 데이터에서도 V1·V2·`v3:total`·`v3:additive`가 실패할 수 있음. 0.67.0부터 `next:`가 그 열과 자료형을 먼저 말함. 열을 `numeric`으로 바꾼 뷰를 엔터티의 `table`로 쓰고 gold SQL도 그 뷰를 읽게 할 것 |
| 비어 있는 정의 클래스 | OWL과 SQL 양쪽 모두 멤버가 없어 비교가 공허하게 성립(0.25.0부터 `detail`에 `empty: true`) |
| V3 지표 쌍의 표본 | 2,000키를 넘으면 재현 가능한 표본으로 비교하며, 표본 밖의 불일치와 NULL 키 그룹은 놓칠 수 있음. 0.10.0부터는 표본 V3·V4 재생과 조각 비교 모두 요청한 키가 결합 조회와 각 단독 조회에 있는지 확인함. 불일치·중복이 확인되면 실패, 그렇지 않고 응답이 빠지면 `not_run`(`keys_not_answered`). 불완전한 표본은 D95 확률이나 비교 완료를 주장하지 않음. 완전한 표본에는 기존 가정에 따른 95% 탐지 한계를 공시함. 0.9.0부터 V3는 `verify.pair_key_budget`(기본 2000) 안의 모든 키를 최대 2,000키씩 나눠 비교하고 NULL 그룹도 비교함. 0.16.0부터 V4도 통과한 조각과 NULL 그룹을 재생 대상으로 삼으며, 실행한 항목은 변이별로 기록함. 예산을 넘는 실행은 표본 범위에 한정됨. 키 집합은 시작 시 REPEATABLE READ로 읽지만 각 Cube 질의는 서로·SQL과 스냅샷을 공유하지 않음. 예산 안의 키는 메모리에 담으며 조회 시간 제한을 넘으면 오류가 됨. 0.11.0부터 선택 항목 `verify.existence_witness`(기본 `false`)를 켜면 결합 응답에는 있고 단독 응답에 빠진 키를 PostgreSQL에서 그 지표의 `where_sql`로 다시 읽어(키 읽기 스냅샷 안에서 한 번, Cube 질의 뒤 새 스냅샷에서 한 번) 별도 검사 `v3w:pair_witness:<member>+<member>`로 판정함. 사실 행이 없고 결합 값이 NULL이면 통과, 두 판독 모두 사실 행이 있거나(폐포 `qty`는 폐포 행) 결합 값이 비어 있지 않으면 실패, 실패 표지가 없을 때 결합 응답 누락·형 변환 실패·그 밖의 문장 실패(`witness_error`)·두 판독의 불일치·설정 지표가 뒷받침하지 않는 멤버(`not_witnessed`)는 `not_run`(`witness_incomplete`)이며, 실패 표지가 하나라도 있으면 실패가 우선함. 개수는 `asked_keys`·`incomplete_keys`·`undecided_keys`·`together_absent`가 키 단위, 나머지 표지는 단독 응답이 키를 뺀 (키, 지표) 단위. 쌍 검사 자체의 상태·D95·V4 재생은 증인이 실패해도 그대로이고, 2,000키 이하 쌍 검사는 모든 키를 비교하므로 증인 검사가 없음. 같은 설정 필터를 쓰고 단독 응답에 빠진 키만 읽으므로 데이터 완전성이 아니라 그 키들에 같은 필터로 사실 행이 없다는 것만 보이며(단독 응답에 있는 키는 확인하지 않음), NULL 키 그룹은 다루지 않음 |
| 독립 폐포 검산의 범위 | 자료형·원본 50,000줄·폐포 100,000쌍·10,000노드·계산 예산의 상한. 순환 보고 모드는 강연결요소 안의 연결을 지운 뒤 비교함(0.5.0까지는 `not_run`). 지원하지 않는 범위는 `not_run`이며 표본 통과로 대체하지 않음 |
| 합성 SQL·OWL 예제 | 지정한 SQL의 차이와 합성 그래프의 논리만 검사. 실제 Cube 변이와의 대응·실제 열 자료형·업무 규칙 전체의 정확성은 별도 확인 필요 |
| 데이터 규칙의 공통 오류(common mode) | 0.22.0부터. PostgreSQL과 Python 두 평가는 같은 규칙 파일을 읽으므로, 일치해도 규칙이나 그 상수가 올바른 업무 규칙이라는 증명은 아님. 업무 규칙에서 쓴 예제(`[[rule.example]]`)는 담은 사례만 고정하며, 예제가 그 오해를 다루지 않으면 `common_mode`로도 드러나지 않음. 조회 뷰는 검사 시점의 행과만 같고, 규칙 상수는 뷰 정의와 `build.sql`에 보임. 두 정규식 엔진은 지원하는 패턴 부분집합 안에서도 같은 시작 위치에서 서로 다른 일치를 고를 수 있어(PostgreSQL은 가장 긴 일치, Python은 역추적이 먼저 찾은 일치) 캡처뿐 아니라 전체 일치도 다를 수 있음. 그 차이가 규칙의 출력(표시하는 행, 그 행의 분자·분모)을 바꾸면 통과가 아니라 불일치(`paths_disagree`)로 남고, 출력을 바꾸지 않으면 어느 엔진의 읽기로도 판정이 같음. 계층의 노드 키는 한 열이어야 함 |
| 생성 계층끼리의 일치 | generated 검사(V3 대부분, `shacl:<id>`, `v5:closure:<h>`, `closure_apply:<h>`)는 같은 `crosscheck.toml`에서 만든 두 계층이 이 데이터에서 같다는 것만 보임. 설정 항목 자체의 오류(예: 지표 필터를 잘못 적음)는 두 쪽에 똑같이 들어가므로 잡지 못함. 사람이 쓴 gold SQL과 [기대 행](examples/expect-boundaries/fixture-spec.md), [원시 행 독립 검산](docs/measure-oracle.md)으로 같은 설정 오류를 점검할 수 있음. 기본 보고서 첫 표와 `report.json.metric_evidence`가 지표별 근거를 표시함. 선택형 검산은 별도로 실행해야 함 |
| gold SQL에 옮긴 생성 텍스트 | 0.23.0부터 출력 스키마 이름, 생성한 관계의 이름, 지표 필터 조건절을 그대로 옮긴 gold SQL은 generated로 셈. 기본 텍스트 검사에서는 중간 뷰나 바꿔 쓴 식의 의존성을 놓칠 수 있음. [뷰 정의를 선언](docs/gold-lineage.md)하면 확인된 간접 참조는 generated로, 해석하지 못한 경로는 독립 근거에서 제외함. authored는 누가 썼는지만 말하며, gold SQL과 설정이 같은 명세를 똑같이 잘못 읽었으면 일치함 |
| V4 검출의 귀속 | suite가 처음 실패한 항목에서 멈추므로 `detection`은 그 항목의 종류만 말함. 다시 실행하는 바인딩(V1 첫 바인딩, 층마다 처음 `verify.mutant_bindings`개)에 대해서만 정확함. facet은 지표·계층·모델의 조인·분류 열의 부분만 다루고, 그 밖의 엔터티 차원은 이름을 대지 않음. 연산자가 없는 facet(`max_depth`, `pairs`, 조상 cube, 노드 조인, 분류 열)은 값이 있는 행의 비교로만 근거를 얻음 |
| 값이 있는 행의 비교 | facet을 값이 있는 행으로 비교했다는 것은 틀린 값이 드러난다는 뜻이 아님. 표본 행에서 틀린 값이 맞는 값과 같을 수 있음 |
| 선택 구성 요소·단계 | 설치되지 않았거나 선택 단계가 실행되지 않음 |

</details>

<details>
<summary>지원 모델·질의·실행의 나머지 제한</summary>

- 기준 gold SQL과 설정에 같은 오류가 있으면 일치할 수 있습니다. 생성 객체와 별도로 기준 질의를 작성합니다. `expect`는 업무 명세에서 쓴 기대 행(`[[gold.expect]]`, `source = "authored"`)과 gold SQL·Cube를 fixture에서 함께 비교해 공유된 실수를 `common_mode`로 실패시킵니다. 다만 사례가 쓰는 fixture DB의 행과 사례의 파라미터가 다루는 범위만 확인하며, 기대 행이 명세를 잘못 옮기면 그 오류는 남습니다.
- OWL은 열린 세계 의미론입니다. SQL과 의미가 맞는 지원 정의만 비교하며 범용 RDF/OWL 가져오기·동기화 서비스는 제공하지 않습니다.
- gold 질의당 순회 파라미터는 하나입니다. 여러 파라미터는 `param_sets`를 사용합니다. [조합 범위](docs/parameter-pair-coverage.md)를 선언하면 실제 V2 비교에서 확인된 쌍과 남은 쌍을 볼 수 있습니다. `timeDimensions`는 `granularity` 대신 `dateRange`, `closure_join`은 정확히 하나의 계층이 필요합니다.
- Cube 응답의 상한은 **50,000행**입니다. 상한에 도달하면 부분 비교로 통과시키지 않고 오류로 처리합니다.
- Cube 응답이 load 형식(`data`가 행 객체의 목록인 JSON 객체)이 아니거나 gold 질의(V1·V2) 또는 V3의 각 반환 행에 요청한 차원·지표 멤버가 빠져 있으면 빈 결과·NULL·0으로 읽지 않고 `error`로 처리합니다. 정상 크기의 `error` 멤버 응답·HTTP 오류는 원시 본문 오류와 구분하며, 상한을 넘은 HTTP 오류 본문은 `CubeResponseError`로 처리합니다. 필드가 존재하며 값이 NULL인 경우는 계속 허용합니다. V1·V3 검사는 `cube=invalid_response`를 담고 다음 조치가 어댑터 점검을 가리키며, V2 층 검사는 그런 바인딩을 오류 유형별(`CubeResponseError`·`MissingMember`)로 셉니다. V3의 합계·가산·지표 쌍·조각·NULL 그룹과 V4 재생에도 같은 멤버 검사를 적용합니다. V4는 그런 응답을 받은 시험 항목을 한 번 재시도하고, 재시도에서도 그런 응답이면 변형을 `suite_error`(판정 보류)로 남기며 검출(kill)로 세지 않습니다.
- 식별자는 소문자 SQL 이름만 지원합니다. 인용한 혼합 대소문자 이름은 지원하지 않습니다.
- Cube 1.8.47 고정, PostgreSQL 17 이전 버전·클라이언트 인증서 미지원입니다.
- V4는 변이마다 Cube 프로세스를 시작합니다. SHACL·OWL 입력은 `verify.shacl_max_rows`·`verify.owl_max_individuals`로 제한하며 초과 시 not_run입니다.
- 설정·gold SQL의 변경 감지는 원본 데이터 snapshot/version의 단계 전체 연결을 대신하지 않습니다.

</details>

---

<a id="development"></a>
## 검증 근거와 개발

| v0.67.0의 확인 근거 | 범위 |
|---|---|
| [릴리스 검증 JSON](https://github.com/Technoetic/semantic-crosscheck/releases/download/v0.67.0/verification.json) | 공개 커밋과 CI 실행 기록을 대조하고 실행·건너뜀·실패 건수를 확인합니다. |
| [GitHub Actions](https://github.com/Technoetic/semantic-crosscheck/actions/workflows/tests.yml) | 운영체제·Python 버전별 단위 검사, PostgreSQL·HermiT·Cube 통합, 정적 검사와 배포 파일 검사를 실행합니다. |
| 통합 검사 | 정상 데모와 오류 데모가 예상한 종료 코드를 반환하는지 확인합니다. 통합 테스트가 비어 있거나 건너뛴 검사·실패·오류가 있으면 작업이 실패합니다. |
| 데이터 규칙 | PostgreSQL에서 실행한 SQL 결과를 독립 Python 평가 및 직접 작성한 기대 결과와 대조합니다. SQL을 의도적으로 바꿔 `rule_xcheck:<id>`가 차이를 잡는지도 확인합니다. |
| 배포 파일 | [소스 ZIP](https://github.com/Technoetic/semantic-crosscheck/releases/download/v0.67.0/semantic-crosscheck-0.67.0.zip) · [SHA256SUMS](https://github.com/Technoetic/semantic-crosscheck/releases/download/v0.67.0/SHA256SUMS) |

검증할 때는 위 ZIP과 같은 버전의 `SHA256SUMS`를 받아 ZIP의 SHA-256을 대조합니다. GitHub가 자동 생성하는 **Source code** 압축 파일에는 이 체크섬을 적용할 수 없습니다. [GitHub CLI](https://cli.github.com/)가 있으면 `gh release verify v0.67.0 --repo Technoetic/semantic-crosscheck`로 GitHub가 서명한 릴리스 기록을, `gh release verify-asset v0.67.0 <받은 파일> --repo Technoetic/semantic-crosscheck`로 받은 파일이 그 기록에 있는지를 확인합니다. 릴리스의 실행 기록은 태그와 커밋을 확인하고 읽으세요. 이전 버전의 검증 결과는 해당 버전에만 적용됩니다.

v0.31.1부터 릴리스 ZIP은 커밋 시각(`SOURCE_DATE_EPOCH`)의 UTC 시각, 정렬된 POSIX 경로, 고정 Unix 메타데이터(`create_system = 3`), deflate `-9`를 쓰는 `tools/build_release_zip.py`로 만듭니다. 명령에 적힌 태그가 있는 clone에서 아래 명령을 실행하면 `TZ=KST-9`, `TZ=UTC0`, `TZ=EST5` 등 시간대와 무관하게 같은 SHA-256의 ZIP이 생성됩니다. 다른 Python·zlib 버전에서의 바이트 동일성은 주장하지 않습니다(v0.31.0 이하 과거 릴리스는 `TZ=KST-9 git archive --format=zip -9`로 생성).

```bash
python tools/build_release_zip.py --ref v0.67.0 -o semantic-crosscheck-0.67.0.zip
```

확인 기록(2026-11-11, v0.22.0 자산): git 2.55.0(Windows), 시간대 UTC+9에서 버전이 0.22.0인 당시 `git archive` 명령의 결과는 게시된 `semantic-crosscheck-0.22.0.zip`과 바이트 단위로 같았고, SHA-256이 같은 릴리스의 SHA256SUMS 값과 일치했습니다. 이 기록은 그 자산 하나에 대한 것이며, 위 명령의 버전을 바꿀 때 함께 바꾸지 않습니다.

단위 테스트는 DB 없이 실행할 수 있습니다(`requirements/core.txt`만으로 핵심 단위 테스트 실행; 선택 패키지 `witness.txt`의 `z3-solver`·`sql-structure.txt`의 `pglast`·`reason.txt`가 없으면 건너뛰고 `SXC_TEST_FULLSTACK=1`에서는 실패, [CONTRIBUTING.md](CONTRIBUTING.md)).

```bash
python -m unittest discover -s tests -v
```

통합 테스트는 전용 PostgreSQL 17 서버의 superuser 연결을 `SXC_TEST_ADMIN_DSN`(필요 시 `SXC_TEST_ROLE_PASSWORD`)으로 지정할 때 실행합니다. OWL에는 Java와 reason 패키지, Cube에는 이 checkout에서 설치한 어댑터(`SXC_CUBE_HOME` 또는 기본 캐시; 어댑터 변경 시 `sxc.py cube-install`로 갱신)가 필요합니다. 문서 테스트는 README·명령 안내·CI와 실제 CLI, 버전, 데모 출력의 일치를 확인합니다.

### 저장소 구조

<!-- md-viz:start:files -->
```text
semantic-crosscheck/
├── .agents/
├── .claude-plugin/
├── .codex-plugin/
├── .githooks/
├── .github/
├── antigravity/   ← Antigravity CLI(agy)용 결정적 빌드 패키지
├── commands/      ← Claude Code용 /xc-* 슬래시 명령 36개
├── demo/          ← 가상 BOM 데모 설정(crosscheck.toml)과 gold SQL 5개
├── docs/          ← 설계 계약, 참조 문서(cli·results·check-ids), 릴리스 노트
├── examples/      ← 반례·기대 행·데이터 규칙·선택 진단 예제
├── requirements/  ← 고정 Python 의존성(core·reason·witness·sql-structure)
├── skills/        ← 공용 스킬, Python 엔진(sxc.py), Cube·shacl-engine 어댑터
├── tests/         ← 단위·문서 정합성·PostgreSQL 17 통합 테스트
├── tools/         ← 릴리스 ZIP, Antigravity 빌드, 문서 대조, 유출 검사 도구
├── .gitattributes
├── .gitignore
├── .sqruff
├── CHANGELOG.md
├── CONTRIBUTING.md
├── LICENSE
├── README.md
├── SECURITY.md
└── THIRD_PARTY.md
```
<!-- md-viz:end:files -->

<details>
<summary>커밋·push 유출 검사와 실행 전 체크리스트</summary>

`tools/leak_scan.py`는 비밀 패턴, [공개 이메일 allowlist](tools/leak-allow.txt) 밖의 주소, 선택적으로 저장소 밖에 둔 사설 deny-list의 용어를 검사합니다. deny-list 파일은 `SXC_DENYLIST`로 지정하고, 의도적으로 없으면 `SXC_DENYLIST=none`을 지정합니다.

```bash
git config core.hooksPath .githooks
```

CI는 전체 이력을 가진 clone의 작업 트리·이력을 일반 패턴과 공개 allowlist로 검사합니다. 공개할 커밋 이메일은 allowlist에 등록하거나 GitHub noreply 주소를 사용합니다.

**실행 전 체크리스트**

- [ ] Python·PostgreSQL·Java·Node.js 요구 버전 확인
- [ ] 전용 DB와 loader·check 역할 준비
- [ ] 환경 변수·Cube 어댑터 설정
- [ ] `doctor`로 환경·권한 검사
- [ ] 데이터가 안정적인 동안 필요한 단계를 순서대로 실행
- [ ] `report`의 판정과 `not_proven`을 함께 확인

</details>

<a id="uninstall"></a>
## 🧹 제거

<details>
<summary>플러그인·캐시·DB·가상환경 정리 방법</summary>

| 대상 | 제거 방법 |
|---|---|
| Claude Code | `/plugin uninstall semantic-crosscheck@semantic-crosscheck` 후 `/plugin marketplace remove semantic-crosscheck` |
| Codex | `codex plugin remove semantic-crosscheck@semantic-crosscheck-local` 후 `codex plugin marketplace remove semantic-crosscheck-local` |
| Antigravity CLI | `agy plugin uninstall semantic-crosscheck` |
| Cube 어댑터 | `SXC_CUBE_HOME`에 지정한 디렉터리 삭제. 기본값은 Windows `%LOCALAPPDATA%\semantic-crosscheck\cube-1.8.47`, 그 외 `$XDG_CACHE_HOME/semantic-crosscheck/cube-1.8.47` 또는 `~/.cache/semantic-crosscheck/cube-1.8.47` |
| 결과 | 설정 옆 `.sxc`, 설정 없이 doctor·cube-install을 실행한 위치의 `./.sxc` 삭제 |
| DB 객체 | `sxc.py build --clean --config <설정>`이 `build`가 만든 테이블과 뷰만 지움. 전용 DB라면 DB를 삭제하거나 `DROP SCHEMA sxc_out CASCADE` |
| DB 역할 | 소유 객체가 남아 있지 않을 때 `DROP ROLE sxc_loader, sxc_check`; 필요하면 각 DB의 `DROP OWNED BY`로 정리. DB 삭제만으로 역할은 없어지지 않음 |
| Python 패키지 | 사용한 가상환경 삭제 |

</details>

<a id="license"></a>
## 라이선스와 문서

**MIT** · [LICENSE](LICENSE). 런타임 의존성을 저장소에 포함하지 않으며 의존성 라이선스는 [THIRD_PARTY.md](THIRD_PARTY.md)에 정리했습니다.

[설계 문서](docs/design.md) · [설정 레퍼런스](skills/semantic-crosscheck/references/config.md) · [데이터 규칙](docs/data-rules.md) · [인식론 감사](docs/epistemic-audit.md) · [신뢰 게이트](docs/trust-gates.md) · [Antigravity CLI 안내](docs/antigravity.md) · [문제와 함정](skills/semantic-crosscheck/references/pitfalls.md) · [변경 이력](CHANGELOG.md) · [v0.67.0 릴리스 노트](docs/releases/v0.67.0.md) · [GitHub 릴리스](https://github.com/Technoetic/semantic-crosscheck/releases/tag/v0.67.0)

---

<a id="recent-changes"></a>
## 최근 변경

**[v0.67.0 릴리스 노트](docs/releases/v0.67.0.md)** · [전체 변경 이력](CHANGELOG.md)

v0.67.0은 외부 검토에서 찾은 거짓 통과를 막은 릴리스입니다. 통과는 검사한 데이터베이스·원본 행·생성물에 묶이고, 그 뒤에 달라진 것은 `report`가 이유와 함께 통과로 세지 않습니다([통과한 뒤에 바뀐 것](docs/reference/results.md#changed-after-the-check)). 빈 테이블이나 값이 없는 지표처럼 아무것도 비교하지 않은 실행도 통과가 아닙니다. `build`는 자기가 만든 테이블·뷰만, `cube`는 자기가 쓴 모델 파일만 바꾸고, gold 비교가 어긋나면 먼저 볼 `crosscheck.toml` 항목을 알려 줍니다. **v0.66.0 이하에서 올리면** 첫 `build`가 한 번 멈추고 지울 옛 객체의 `DROP` 문장을 보여 주며, `cube-install`을 다시 실행해야 합니다. 바뀐 판정과 대응은 릴리스 노트의 표에 있습니다.

<details>
<summary>v0.63.0~v0.66.0 주요 변경 사항 펼치기</summary>

v0.66.0에서는 [SSSOM 매핑 감사](commands/xc-sssom.md)가 메타데이터·출처 버전·긍정/부정 관계를 보존하고 판정 불가 입력의 내보내기를 거부합니다. [매핑 근거 감사](commands/xc-mapping-evidence.md)는 네임스페이스와 버전 범위에서 동일성을 검토하고, 모호·부재·미실행·공통 출처를 구분하며 선언된 대상의 검증 커버리지와 실제 관측 일치를 별도로 집계합니다. 두 진단 모두 기본 판정에는 포함되지 않으며, 실제 온톨로지의 정확성은 증명하지 않습니다.

같은 재고 열을 쓰는 보유분과 위탁분 지표를 각각 내보냅니다. 데모에서 [ODCS](commands/xc-odcs.md)는 지표 4개와 숫자 규칙 2개를 보존하며, v0.63.0부터 [Apache Ossie (OSI)](commands/xc-ossie.md)도 데이터셋·관계·지표와 명시적 손실 공시(`loss_disclosure`)를 표준 라이브러리만으로 내보냅니다. 필터 값과 사용자 SQL을 생략했다는 사실은 검사 결과에서 확인할 수 있습니다. 모든 선언을 온전히 표현할 수 있어야 하는 경우 `--require-full-coverage`를 사용합니다. v0.64.0부터 [오라클 실행 기록](commands/xc-oracle-ledger.md)은 재시도 체인과 품질 게이트 판정을 기록하고 엔진 실패를 findings·거부와 분리하며, `doctor --maturity`는 단계 성숙도(stable/beta/experimental) 레지스트리를 보고합니다. v0.65.0부터 [SHACL 1.2 선언 감사](commands/xc-shacl12-profile.md)(실험, Working Draft 규율이며 적합성 주장이 아님)와 [SSSOM provenance 감사](commands/xc-sssom.md)(실험)가 추가되고, Cube 핀은 1.8.47로 올라가며 macOS Intel native 모듈은 더 이상 고정되지 않습니다(Cube가 1.8.42에서 Intel 빌드를 제거).

[자체 감사](commands/xc-self-audit.md)는 전후 비교(`--fail-on-coverage-loss`)와 함께 4×3 계층화 변조·청정 입력 FPR(`--stratified-falsify`), SQL 반증 포화·비공백 분기 커버리지·정렬/집합 분류(`--refutation-audit`), DDL 진화 등가(`--ddl-equivalence`), BioQ/AstroQ 오프라인 인식론 계약(`--epistemic-contracts`)을 지원합니다. [RDF 그래프 비교](commands/xc-morph-kgc.md)의 `--rdf-isomorphic` 옵션은 익명 노드의 이름이 달라도 같은 그래프인지 확인합니다. [검증 자료](#development)에서 실행 기록과 체크섬을 확인할 수 있습니다.

</details>

| 확인하려는 내용 | 관련 문서 |
|---|---|
| 계층 간 불일치와 출처 | [불일치 판별](docs/disagreement-triage.md) · [인식론 감사·모집단 범위](docs/epistemic-audit.md) · [출처 범위 예제](docs/provenance-fixtures.md) |
| 온톨로지와 데이터 제약 | [SHACL 엔진](docs/shacl-engines.md) · [Ontop](docs/ontop.md) · [ELK 라우팅](docs/elk.md) · [OOPS! 검사](docs/oops.md) · [owlrl RL 오라클](docs/owlrl.md) · [RDFUnit 최소 개수](docs/rdfunit.md) |
| 지식의 변경 이력 | [`spec_source` 묶기](docs/knowledge-sources.md) · [OKF 메타데이터](docs/okf.md) · [지식 변화 평가](docs/knowledge-evolution.md) |
| 변이와 집계 검산 | [변이 관측표](docs/mutation-matrix.md) · [변이 재생 범위](docs/mutation-coverage.md) · [조인·집계 정답 사례](docs/join-aggregate-fixtures.md) · [TLP 축소](docs/tlp.md) |
| 업무 규칙과 계약 | [데이터 규칙](docs/data-rules.md) · [계약 보고 근거](docs/contract-report.md) · [SQL 구조 진단](docs/sql-structure.md) · [경계 스키마](docs/boundary-schema.md) · [업무 정의 사전 점검](docs/semantic-preflight.md) |

<a id="optional-diagnostic-contracts"></a>
## 선택 진단

기본 파이프라인 밖의 선택 진단은 기본 `report` 판정에 들어가지 않습니다. `/xc-` 명령이 있는 것은 [설치 절의 목록](#claude-code)에 있고, 명령 없이 `sxc.py`로만 실행하는 단계는 `census`·`challenge`·`claims`·`constant-sensitivity`·`decisions`·`error-report`·`guardrail`·`impact`·`pairs`·`report-audit`·`signature`·`universes`입니다. 옵션과 `reason --explain-inconsistency`, V4의 조각 재생은 [단계·옵션·종료 코드 참조의 선택 진단 절](docs/reference/cli.md#optional-diagnostic-contracts)에 있습니다.

<a id="offline-business-definition-preflight"></a>
### 업무 정의 사전 점검

업무 정의 사전 점검(`semantic-preflight`)의 실행 예는 [단계·옵션·종료 코드 참조의 같은 절](docs/reference/cli.md#offline-business-definition-preflight)에 있습니다.

## 한국어 요약

설정 하나로 PostgreSQL의 계층·규칙, SHACL, OWL·HermiT, Cube 모델을 만들고 서로와 gold SQL을 비교합니다. `not_run`은 통과가 아니며, 전체 판정은 `report`와 `not_proven`을 함께 읽습니다. 원본 조회와 생성 스키마 기록을 분리하고, 데모 적재는 별도의 loader 역할을 사용합니다. 0.22.0부터 선택 단계 `data-rules`가 별도 규칙 파일의 데이터 규칙을 PostgreSQL과 독립 Python으로 두 번 평가해 둘이 같을 때만 판정하며, 찾은 키는 출력 스키마의 뷰에서 사용자와 함께 조회합니다.

요구 환경은 **Python 3.11 이상 · PostgreSQL 17 이상 · Java 11 이상 · Node.js 22 이상**입니다. Linux Cube에는 **glibc 2.34** 이상(x64), 2.30 이상(arm64)이 필요합니다. 최소 버전 가운데 상류 지원이 가장 먼저 끝나는 것은 Node.js 22(2027-04-30)입니다. Claude Code · Codex · Antigravity CLI 설치 태그는 **v0.67.0**, 라이선스는 MIT입니다.
