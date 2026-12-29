# 단계·옵션·종료 코드

모든 단계의 역할, 옵션, 산출물과 종료 코드입니다. 설치와 첫 실행은 [README의 빠른 시작](../../README.md#quick-start-with-the-demo)에 있습니다.

```text
python skills/semantic-crosscheck/scripts/sxc.py <stage> [--config PATH] [--universe ID] [--out DIR] [--quiet] [options]
```

단계는 `sxc.py --help`와 같은 세 묶음으로 나눕니다. 에이전트에서는 앞의 두 묶음을 `/xc-<단계>` 명령으로 실행하고(`cube-install`은 `/xc-install`), 나머지는 `/xc-dev <단계>`로 실행합니다. '사용법'은 그 단계의 문서로 이어집니다.

## 파이프라인

표의 순서대로 실행합니다. `cube-install`은 Cube 어댑터가 없을 때 먼저 한 번 실행하고, `demo`는 가상 데이터로 시험할 때만 씁니다.

| 단계 | 역할 | 단계별 옵션 | 주요 산출물 |
|---|---|---|---|
| `doctor` | Python·pg8000·DSN·PostgreSQL·검사 역할 권한·선택 구성 요소 확인. [사용법](../../skills/xc-doctor/SKILL.md) | `--require core,reason,cube`, `--coverage`, `--maturity` | `doctor/result.json` |
| `demo` | loader 역할로 가상 데이터 적재. [사용법](../../skills/xc-demo/SKILL.md) | `--variant clean\|dirty`, `--seed N`, `--scale N` | `demo/result.json`, `demo/expected.json` |
| `build` | 위반 뷰·계층 폐포 생성. `--clean`이면 만들지 않고 build가 만든 뷰·표만 삭제. [사용법](../../skills/xc-build/SKILL.md) | `--hierarchy NAME`, `--clean[=views]` | `build/result.json`, `build/build.sql`, `build/shapes.ttl`, `build/fk_review.sql` |
| `reason` | SHACL ↔ SQL, OWL 일관성·폐포·분류 대조. [사용법](../../skills/xc-reason/SKILL.md) | `--only shacl,owl`, `--synthetic-witnesses`, `--shacl-gold`, `--elk`, `--oops`, `--astrea`, `--jena`, `--jena-home DIR`, `--subset-acceptance`, `--owlrl`, `--explain-inconsistency`([모순의 원인 찾기](../owl-explanations.md)), `--explain-max-axioms 128`, `--explain-max-checks 64`, `--explain-timeout-ms 10000`, `--explain-max-explanations 1`, `--explain-max-search-nodes 256` | `reason/result.json` |
| `cube` | Cube 모델 생성·시작·검사. [사용법](../../skills/xc-cube/SKILL.md) | 별도 옵션 없음 | `cube/result.json`, `cube/model/*.yml`, `cube/model.json`, `cube/server.log` |
| `verify` | V1·V2·V3·V4 검증. [사용법](../../skills/xc-verify/SKILL.md) | `--only v1,v2,v3,v4`, `--gold ID`, `--require-gold-observation`, `--check-deployed`, `--challenge FILE` | `verify/result.json`, `verify/server.log`, `verify/mutants/*/` |
| `report` | 필수 단계의 실행·최신성·통과 여부 종합. 0.67.0부터 DSN 변수가 있으면 DB를 읽어, 검사한 뒤에 바뀐 것이 있는지도 확인. [사용법](../../skills/xc-report/SKILL.md) | `--require-doctor`, `--permitted-assumptions LIST`, `--epistemic-audit`, `--spec-lock FILE`, `--failure-attribution`, `--blast-radius OLD_TOML`, `--guardrail-check FILE`, `--pair-check`, `--challenge-check FILE` | `report/result.json`, `report.md`, `report.json` |
| `cube-install` | 사용자별 고정 Cube 어댑터 설치. [사용법](../../skills/xc-install/SKILL.md) | `--home DIR`, `--native-file PATH`, `--force` | `cube_install/result.json`, `cube_install/npm-ci.log`, `cube_install/smoke.log` |

## 따로 쓸 수 있는 단계

`check-model`은 이미 있는 Cube 모델을 파이프라인 없이 검사합니다. 나머지는 파이프라인을 보완하며, 기본 `report` 판정에는 들어가지 않습니다.

| 단계 | 역할 | 단계별 옵션 | 주요 산출물 |
|---|---|---|---|
| `check-model` | 이미 있는 Cube 모델 검사(0.68.0부터): 컴파일, 멤버 SQL, 기본 키, 조인 관계를 확인하고 정답 SQL과 지표 값을 비교. `crosscheck.toml`·`doctor`·`build` 불필요. [사용법과 한계](../check-model.md) | `--model FOLDER`, `--gold FOLDER`, `--init`(매핑 초안 작성), `--structure-only`; `--config FILE` 생략 시 `./cube-check.toml`이 있으면 사용 | `check-model/result.json`, `check-model/summary.md` |
| `expect` | 전용 fixture DB에서 gold SQL·Cube를 실행해 `[[gold.expect]]`의 문자 그대로 기대 행과 비교. [사용법](../../skills/xc-expect/SKILL.md) | `--allow-fixture-database`, `--dsn-env NAME` | `expect/result.json`, `expect/build/`, `expect/cube/`, `expect/server.log` |
| `measure-oracle` | 원시 행에서 SUM/COUNT를 계산하여 Cube와 비교. 전체 합계, 단일 키 그룹, 기간, 또는 [연결 행 존재 여부에 따른 전체 합계](../measure-oracle-joins.md) 지원. [명세와 한계](../measure-oracle.md). | `--spec FILE`; `--config PATH` 생략 시 `./crosscheck.toml` 필수 | `measure_oracle/result.json` |
| `data-rules` | 데이터 규칙을 PostgreSQL과 독립 Python으로 각각 평가해 같은지 확인하고, 규칙별 뷰와 문제 품번 뷰를 검증. [사용법](../../skills/xc-data-rules/SKILL.md) | `--rule ID` | `data_rules/result.json`, `data_rules/rules.sql` |
| `contracts` | `crosscheck.toml`·gold SQL 명세 SHA-256 잠금·드리프트 검사·경로 이동. [사용법](../../skills/xc-contracts/SKILL.md) | `--snapshot FILE`, `--force`, `--check FILE`, `--move FILE`, `--gold-id ID`, `--to-sql PATH` | `contracts/result.json` |

<a id="optional-diagnostic-contracts"></a>
## 개발자용·특수한 경우

필요할 때만 쓰는 선택 진단입니다. 기본 `report` 판정에 들어가지 않으며, 통과해도 V1~V5 검사를 대신하지 않습니다. 어떤 잘못을 찾을 수 있고 무엇이 필요한지는 [선택 단계 표](#optional-stages)에 있습니다. 단계의 성숙도(`stable`·`beta`·`experimental`)는 `doctor --maturity`가 보여 줍니다.

| 단계 | 역할 | 단계별 옵션 | 주요 산출물 |
|---|---|---|---|
| `boundary-schema` | SQL 비교 하나의 경계값과 NULL로 `counterexample`이 쓰는 시험 데이터 명세를 만듦. DB 없이 실행. [사용법](../boundary-schema.md) | `--spec FILE` | `boundary_schema/result.json`, `boundary_schema/witness-schema.json` |
| `census` | 저장소의 파일을 종류별로 세고, 설정이 쓰는 SQL과 이름이 같은 테스트·생성 파일이 있는지, gold SQL이 테스트 파일에만 정의된 테이블을 읽는지 확인. DB 없이 실행. [사용법](../stages/census.md) | `--root DIR`, `--include-fixtures` | `census/result.json`, `census/census.json` |
| `challenge` | 무엇이 성립해야 하는지를 결과와 따로 적은 명세를 만들고, 저장된 결과가 그 명세와 맞는지 확인. DB 없이 실행. [사용법](../challenge-contract.md) | `build`\|`verify`\|`manifest`(기본 verify), `--catalog SNAPSHOT.json` | `challenge/result.json`, `challenge/challenge.json`, `challenge/challenge.manifest.json` |
| `claims` | 설정에 적은 주장의 인용문이 원문 파일에 그대로 있는지, 근거 파일이 그대로인지 확인(`[[prior_insights]]`, `[[findings]]`). DB 없이 실행. [사용법](../stages/claims.md) | `--artifacts LABEL=PATH`, `--lock FILE`, `--write-lock FILE` | `claims/result.json` |
| `constant-sensitivity` | 설정의 상수(규칙 한도·지표 필터의 정수·기대값의 날짜)를 직접 적은 gold 쿼리를 알리고, 상수를 바꿔 볼 사례의 계획을 만듦. 계획은 실행하지 않음. DB 없이 실행. [사용법](../stages/constant-sensitivity.md) | `--cases N` | `constant_sensitivity/result.json`, `constant_sensitivity/plan.json` |
| `counterexample` | 합성 데이터에서 SQL의 차이·BOM 변환 관계를 검사하고 축소·재현. SQL은 생성한 표만 스키마 없이 읽어야 하며, 다른 관계나 매개변수가 있으면 exit 2. [사용법](../stages/counterexample.md) | `--reference-sql FILE`, `--candidate-sql FILE`, `--metamorphic-sql FILE`, `--mutation-operator NAME`, `--gold-sql FILE`, `--scenario nulls`, `--seed N`, `--max-examples N`, `--max-shrink-steps N`, `--shrink-strategy structured`, `--witness-schema FILE`, `--solver-timeout-ms N`, `--dsn-env NAME`, `--statement-timeout-ms N`, `--constraints FILE`, `--constraint-audit FILE`, `--replay FILE` | `counterexample/result.json`, `counterexample/fixture.json` |
| `cube-replay` | 고정 합성 데이터로 실제 Cube의 원형·변형 모델과 따로 쓴 gold SQL을 비교. [사용법](../cube-replay.md) | `--mutation-operator NAME`, `--allow-scratch-schema`, `--seed N`, `--dsn-env NAME`, `--statement-timeout-ms N`, `--replay FILE` | `cube_replay/result.json`, `cube_replay/fixture.json` |
| `decisions` | `[decisions.<id>]`에 적은 선택지, 고른 것, 배제한 이유가 서로 맞는지 확인. DB 없이 실행. [사용법](../stages/decisions.md) | `--decisions-md FILE` | `decisions/result.json`, 선택한 사람용 결정 로그 |
| `error-report` | 두 계산의 가장 큰 차이를, 같은 계산을 되풀이했을 때의 차이와 비교. DB 없이 실행. [사용법](../error-report.md) | `--spec FILE`(쌍마다 고유한 `key`가 필요, [예시](../../examples/error-report/errors.json)); `--config` 불가 | `error_report/result.json` |
| `grain` | 따로 적은 집계 단위 계약(원본·그룹·출력·키·필터·NULL 처리)을 설정의 집계·조인과 비교하고, 실제 키와 조인 조건을 읽기 전용 스냅샷 하나에서 확인. [사용법](../grain.md) | `--spec FILE`, `--max-rows N`(기본 100000) | `grain/result.json` |
| `guardrail` | 하겠다고 적어 둔 검사가 실제로 실행되었는지 확인: 실행 전에 `commit`, 실행 뒤에 `receipt`. [사용법](../guardrail.md) | `commit`·`receipt`(`--receipt FILE`, `--commit FILE`, `--only LIST`, `--gold ID`, `--operators LIST`, `--challenge FILE`) | `guardrail/result.json`, `guardrail/receipt.json` |
| `impact` | 설정 파일 두 개를 비교해, `report`가 결과를 더는 인정하지 않을 단계와 바뀐 항목에 걸리는 검사 ID·gold ID를 알려 줌. DB 없이 실행. [사용법](../stages/impact.md) | `--config-new FILE` | `impact/result.json`, `impact/blast_radius.json` |
| `knowledge-evolution` | 고정된 합성 이력으로 이 플러그인이 원문 변경과 오래된 결과를 알아보는지 시험. 실제 데이터와 엔진은 쓰지 않음. [사용법](../knowledge-evolution.md) | `--history`(명세의 철회·교체 이력도 시험); `--config` 불가 | `knowledge_evolution/result.json` |
| `mapping-evidence` | 서로 다른 출처의 항목이 같은 대상이라는 근거의 범위·모호함·출처와, 평가하기로 한 대상을 다 평가했는지 확인(실험). [사용법](../mapping-evidence.md) | `--spec FILE`; `--config` 불가 | `mapping_evidence/result.json` |
| `morph-kgc` | Morph-KGC 2.11.0이 고정 합성 사례에서 만든 RDF를 사람이 쓴 기대와 비교. `SXC_MORPH_KGC_PYTHON`이 없으면 `not_run`. [사용법](../stages/morph-kgc.md) | `--rdf-isomorphic`(빈 노드 사례를 더하고 RDFC-1.0으로 비교); `--config` 불가 | `morph_kgc/result.json` |
| `odcs` | 설정을 ODCS v3.2.0 데이터 계약 YAML로 내보내고 datacontract-cli 1.3.0으로 점검. 점검 도구(`SXC_DATACONTRACT` 또는 PATH)가 없으면 그 검사는 `not_run`. [사용법](../stages/odcs.md) | `--export FILE`, `--require-full-coverage` | `odcs/result.json`, 지정한 `--export` 파일 |
| `okf` | 고른 gold 계약을 메타데이터 묶음으로 내보내거나, 그런 묶음을 적용하지 않고 미리 보기. DB 없이 실행. [사용법](../okf.md) | `--export DIR`과 `--select GOLD_ID`(여러 번 가능), 또는 `--import-preview DIR`; `--config FILE` 필수 | `okf/result.json`, 지정한 `--export` 폴더 |
| `ontop` | Ontop이 SPARQL로 답한 엔터티의 키와 직접 SQL로 읽은 키를 비교. [사용법](../ontop.md) | `--entity NAME`, `--properties FILE` | `ontop/result.json` |
| `oracle-ledger` | 외부 검증 도구를 실행한 기록을 확인. 재시도와 품질 기준을 따라 결과를 다시 정하고, 도구가 고장 난 실행은 따로 셈. DB 없이 실행. [사용법](../stages/oracle-ledger.md) | `--ledger FILE`; `--config` 불가 | `oracle_ledger/result.json` |
| `ossie` | 설정을 Apache Ossie(OSI 0.1.1) 시맨틱 모델 YAML로 내보내고 다시 읽어 확인. 0.68.0부터 공식 스키마를 따르고, 필터가 있는 지표는 metric으로 옮기지 않고 이름을 알림. [사용법](../stages/ossie.md) | `--export FILE`, `--require-full-coverage` | `ossie/result.json`, 지정한 `--export` 파일 |
| `pairs` | 저장된 산출물들이 같은 설정에서 나왔고 그 뒤에 바뀌지 않았는지 확인. 설정에 `[pairs] bind = true`가 있어야 함. [사용법](../pair-source-binding.md) | 별도 옵션 없음 | `pairs/result.json` |
| `pgvector-defaults` | pgvector 1.0.0에서 바뀐 기본값의 영향을 저장해 둔 설정 값과 SQL 파일에서 찾고, 저장해 둔 검색 결과의 재현율을 계산. DB 없이 실행. [사용법](../pgvector-defaults.md) | `--show FILE`(필수), `--sql FILE`(여러 번 가능), `--recall FILE`, `--min-mean-recall N`(기본 0.9), `--min-tail-recall N`(기본 0.5), `--fail-on-warning`; `--config` 불가 | `pgvector_defaults/result.json` |
| `plan-compare` | 임시 합성 데이터에서 실제 다른 계획과 전체 행 비교. `--config` 불가. [명세와 한계](../plan-compare.md). | `--spec FILE`, `--dsn-env SXC_TEST_ADMIN_DSN`, `--statement-timeout-ms 1000`, `--prepared-cache`, `--raw-metadata` | `plan_compare/result.json` |
| `rdfunit` | 행 수가 최소 개수보다 적은 엔터티가 있으면 실패. [사용법](../rdfunit.md) | `--minimum N` | `rdfunit/result.json` |
| `report-audit` | 단계 결과에서 보고서를 따로 다시 만들어, 저장된 `report.json`·`report.md`와 비교. [사용법](../report-meta-audit.md) | 별도 옵션 없음 | `report_audit/result.json` |
| `robot` | ROBOT으로 두 설정 파일이 만드는 온톨로지를 대조하고 프로파일·SPARQL 규칙을 검사. [사용법](../robot.md) | `--other-config FILE`, `--profile auto\|EL\|QL\|RL\|DL`, `--verify-queries FILE\|DIR`, `--extract-method BOT\|TOP\|STAR`, `--verify-extract`, `--report-fail-on ERROR\|WARN\|INFO\|none` | `robot/result.json` |
| `self-audit` | 심어 둔 결함을 이 플러그인의 검사가 거부하는지 시험. SQL의 금지 구문, 두 보고서의 차이, 다른 도구의 근거 파일을 확인하는 옵션도 있음. DB 없이 실행. [사용법](../stages/self-audit.md) | `--falsify`, `--stratified-falsify`, `--forbid-optimize`, `--sql-anti-cheat`, `--allowlist FILE`, `--allowlist-sha256 HEX`, `--seam-check`, `--shacl-preflight`, `--revisit-before FILE`, `--revisit-after FILE`, `--fail-on-regression`, `--fail-on-coverage-loss`, `--control-balance FILE`, `--representation-audit FILE`, `--query-provenance FILE`, `--refutation-audit FILE`, `--ddl-equivalence FILE`, `--epistemic-contracts FILE` | `self_audit/result.json` |
| `semantic-preflight` | 사람이 쓴 지표 정의와 질의 계획이 설정의 지표와 맞는지 비교. DB 없이 실행. [사용법](../semantic-preflight.md) | `--contract FILE`, `--plan FILE`, `--reject-semi-additive`; `--config FILE` 필수 | `semantic_preflight/result.json` |
| `shacl-corpus` | 독립 기대 결과와 pySHACL·Apache Jena의 합성 보고서 비교. 0.9.0부터는 W3C SHACL 시험 모음 core의 프로필 안 사례도 W3C 기대 보고서와 비교. [사용법](../shacl-corpus.md) | `--jena-home DIR`, `--timeout-ms N`, `--w3c-suite [DIR]`, `--allow-unpinned-suite`, `--shacl12`, `--include-rudof`, `--include-eyeleng`, `--shacl12-suite [DIR]` | `shacl_corpus/result.json` |
| `shacl-repair` | 사람이 쓴 수정 전·후 합성 그래프를 pySHACL로 검사해 기대 보고서와 비교하고, 남아야 할 대상과 값이 남았는지 확인. DB 없이 실행. [사용법](../shacl-repair.md) | `--spec FILE`, `--timeout-ms N`(기본 30000); `--config` 불가 | `shacl_repair/result.json` |
| `shacl12-profile` | SHACL 1.2 Profiling/Inference Rules 선언 감사: profile import·정의/사용 shape·추론 provenance·node expression 커버리지(실험, Working Draft 규율이며 적합성 주장이 아님). [사용법](../stages/shacl12-profile.md) | `--declaration FILE`; `--config` 불가 | `shacl12_profile/result.json` |
| `signature` | gold SQL과 Cube가 내놓는 열의 이름·타입·NULL 허용·키·순서를 비교. DB 없이 실행. [사용법](../challenge-contract.md) | `--catalog SNAPSHOT.json`, `--gold ID`, `--write-lock FILE` | `signature/result.json` |
| `sql-structure` | 표 하나를 읽는 단순한 SELECT의 구조(PostgreSQL 17 구문 트리)를 사람이 쓴 기대와 비교. DB 없이 실행. [사용법](../sql-structure.md) | `--sql FILE`, `--expect FILE`; `--config` 불가 | `sql_structure/result.json` |
| `sssom` | SSSOM 매핑 근거·네임스페이스·부정 관계 감사 및 메타데이터 보존 내보내기(실험). [사용법](../stages/sssom.md) | `--mappings FILE`, `--export FILE`; `--config` 불가 | `sssom/result.json`, 감사 통과 시 지정한 `--export` 파일 |
| `tlp` | 참·거짓·NULL 분할 검사. 0.10.0부터 선택형 NoREC 조건 건수 비교, 0.52.0부터 3값 논리 보존 EET 식 등가 비교, 0.55.0부터 ValScope 값 의미론 비교. [사용법](../tlp.md) | `--spec FILE`, `--oracle tlp\|norec\|eet\|valscope`, `--dsn-env NAME`, `--seed N`, `--max-examples N`, `--statement-timeout-ms N`, `--replay FILE`, `--shrink`, `--max-shrink-steps N` | `tlp/result.json`, `tlp/fixture.json` |
| `universes` | 선택 묶음 `[universes.<id>]`의 상속을 확인하고, 예전 선택으로 만든 결과가 남아 있는지 찾음. DB 없이 실행. [사용법](../stages/universes.md) | `--out-root DIR` | `universes/result.json` |

## 공통 옵션과 종료 코드

**공통 옵션**

- `--config PATH`: 명시하면 반드시 존재해야 합니다. 없으면 exit 2이며 단계를 실행하지 않습니다. 생략하면 `./crosscheck.toml`을 찾습니다. `doctor`·`cube-install`·`self-audit`은 설정 없이도 실행합니다. `expect`는 운영 설정을 읽지만 fixture DB에만 접속합니다.
- 설정을 읽지 않는 16개 단계 `boundary-schema`·`counterexample`·`cube-replay`·`error-report`·`knowledge-evolution`·`mapping-evidence`·`morph-kgc`·`oracle-ledger`·`pgvector-defaults`·`plan-compare`·`shacl-corpus`·`shacl-repair`·`shacl12-profile`·`sql-structure`·`sssom`·`tlp`는 `--config`를 거부합니다. exit 2로 끝나고 `next:` 줄에 옵션 이름이 나옵니다.
- `--universe ID`: 설정의 `[universes.<id>]` 선택 하나로 단계를 실행합니다. 설정이 필요합니다. 설정을 읽지 않는 16개 단계와 `check-model`·`measure-oracle`·`okf`·`semantic-preflight`는 이 옵션을 거부합니다(v0.66.0까지는 대부분 조용히 무시했습니다).
- `--out DIR`: 기본 출력 위치는 설정 옆 `.sxc`입니다. 설정 없이 실행하면 `./.sxc`이며, 새 출력 디렉터리에는 내용 `*`의 `.gitignore`를 만듭니다. 상대 경로는 단계가 쓰기 전에 절대 경로로 바꾸므로 `--out ../x`는 모든 단계에서 같은 폴더입니다. `cube`·`verify`·`expect`·`report`는 심볼릭 링크나 정션을 지나는 경로를 거부합니다(exit 2). 직접 쓰는 폴더를 지정하면 단계는 위 표의 파일을 누가 썼든 새로 씁니다(예: `report.md`·`report.json`). 0.67.0부터 두 가지는 예외입니다. `cube/model/`에 도구가 쓰지 않았거나 그 뒤에 고친 `.yml`·`.yaml` 파일이 있으면 `cube`는 아무것도 바꾸지 않고 멈추고(exit 2), 사람이 쓰거나 고친 `build/fk_review.sql`은 `build`가 그대로 둡니다.
- `--quiet`: 요약 한 줄만 출력합니다. `verify`가 변이마다 stderr에 쓰는 진행 줄(`V4 12/47 measure_agg_to_max:on_hand`)과 `cube-install`의 진행 줄도 나오지 않습니다. `sxc.py --version`은 버전을 표시합니다.

요약 줄은 `result.json`을 쓴 단계라면 모두 그 경로로 끝납니다. 검사를 시작하기 전에 멈춘 단계는 `next:` 줄에 확인할 옵션·`crosscheck.toml` 항목·파일 인자·환경 변수의 이름을 적습니다. 선택 진단은 고정 사유 코드(`reason=`)와 이름만 표시하고, 입력한 값이나 파일 내용은 되풀이하지 않습니다. 화면에 나온 설치 명령은 cmd와 PowerShell에 그대로 붙여 넣을 수 있습니다. 다만 Python이나 플러그인의 경로에 `&`·`(`·`;` 같은 기호가 있으면 `&`로 시작하는 PowerShell용 명령이 나올 수 있고, 그때는 바로 아랫줄의 안내대로 cmd에서는 맨 앞의 `&`를 빼고 붙여 넣습니다. 경로에 `%PATH%`처럼 환경 변수 이름이 있으면 cmd에서, `$`가 있으면 PowerShell에서 경로가 다르게 읽히므로 명령을 직접 고쳐야 합니다. 파이프의 인코딩에 없는 글자는 코드(`\u0141`)로 나오며, 단계의 종료 코드는 바뀌지 않습니다.

| 종료 코드 | 뜻 |
|:---:|---|
| **0** | 통과 |
| **1** | 검사 실패·오류·미실행, 또는 `--only`·`--gold`·`--hierarchy`·`--rule`로 범위를 좁힌 실행, `build --clean` |
| **2** | 설정·사용법 오류 |
| **3** | DSN·DB 버전·Python 패키지·Java·Node.js·Cube 어댑터 등 환경 부족. 예외: `doctor`는 부족한 것을 검사 결과로 알리므로 1, DB에 연결할 수 없는 `plan-compare`·`tlp`와 외부 도구가 없는 `morph-kgc`·`odcs`·`ontop`·`robot`은 검사를 실행하지 못했으므로(`not_run`) 1, `measure-oracle`은 Cube나 원본 조회 환경이 없으면 2 |

<a id="optional-stages"></a>
## 선택 단계가 찾는 것과 필요한 것

선택 단계는 41개이고, `report`는 그 결과를 요구하지 않습니다(설정에 `[semantic_preflight]`가 있으면 `semantic-preflight`만 요구합니다). 표의 위쪽 17개는 사용자의 데이터·모델·온톨로지·SQL·매핑에서 잘못을 찾을 수 있습니다. '없음'으로 시작하는 24개는 그런 잘못을 찾지 못하며, 대신 무엇을 확인하는지 적었습니다. 통과해도 확인되지 않은 것은 `NOT PROVEN` 줄에 나옵니다.

PostgreSQL은 17부터 지원하고, `check-model`만 13부터 지원합니다. Cube 어댑터는 `cube-install`로 설치합니다. 성숙도는 `doctor --maturity`가 알려 주는 값입니다. `beta`는 시험을 거쳐 쓸 수 있지만 사용법이 바뀔 수 있고, `experimental`은 예고 없이 바뀔 수 있습니다.

| 단계 | 읽는 것 | 찾을 수 있는 잘못 | 필요한 것 | 성숙도 |
|---|---|---|---|---|
| `check-model` | 이미 있는 Cube 모델과 정답 SQL | 컴파일되지 않는 모델, 실행되지 않는 멤버 SQL, 중복되는 기본 키, 잘못 선언한 조인 관계, 정답 SQL과 다른 지표 값 | PostgreSQL(13부터), Node.js, Cube 어댑터 | `beta` |
| `expect` | 손으로 적은 기대 행(`[[gold.expect]]`), gold SQL, 설정 | gold SQL과 설정에 똑같이 들어간 잘못(예: 둘 다 부모와 자식을 바꿔 적음) | 검사 전용 PostgreSQL 데이터베이스, Node.js, Cube 어댑터 | `beta` |
| `measure-oracle` | 지표의 뜻을 따로 적은 파일(JSON)과 원본 행 | 합계·건수 지표의 틀린 필터, 조인으로 부풀어 오른 합계 | PostgreSQL, Node.js, Cube 어댑터, 먼저 실행한 `cube` | `beta` |
| `counterexample` | 답이 같아야 하는 SELECT 두 개 | 작은 합성 데이터에서 두 답이 달라지는 경우 | 버려도 되는 PostgreSQL 데이터베이스(`--witness-schema`에는 Z3도) | `beta` |
| `grain` | 합산 단위를 따로 적은 파일(JSON)과 원본 행 | 중복되거나 비어 있는 키, 짝이 없는 행, 적어 둔 것과 다른 합산 단위 | PostgreSQL | `beta` |
| `data-rules` | 규칙 파일과 원본 행 | 규칙을 어긴 행 | PostgreSQL, 먼저 실행한 `build` | `beta` |
| `rdfunit` | 엔터티마다 표의 행 수 | 비어 있는 표, 정한 수보다 행이 적은 표 | PostgreSQL | `beta` |
| `sql-structure` | 표 하나를 읽는 SELECT와 기대 구조(JSON) | 기대와 다른 조건·묶음·집계 | Python 패키지 `pglast` | `beta` |
| `semantic-preflight` | 지표 정의 파일과 계획 파일(JSON), 설정 | 적어 둔 정의와 다른 집계 방식·묶음 열·단위(필터 값은 보지 않음) | 없음 | `beta` |
| `signature` | gold 쿼리의 열 목록(JSON, 직접 작성)과 Cube 모델 | Cube 멤버와 맞지 않는 열 이름·타입·키 | 먼저 실행한 `cube` | `experimental` |
| `contracts` | 잠금 파일, 설정, gold SQL | 잠근 뒤에 바뀐 설정이나 gold SQL | 없음 | `beta` |
| `self-audit` | 플러그인 자체. 옵션에 따라 설정, gold SQL, 직접 적은 JSON | `--shacl-preflight`: 함께 지킬 수 없는 한도. `--sql-anti-cheat`: gold SQL에 쓰면 안 되는 함수(예: `random()`). `--ddl-equivalence`: `ALTER TABLE`로 고쳐 온 표와 새로 만드는 표의 차이. 옵션이 없으면 플러그인만 확인 | 없음 | `beta` |
| `robot` | 설정 파일 두 개로 만든 온톨로지, 직접 쓴 SPARQL 규칙 | 두 온톨로지의 차이, 규칙에 걸리는 항목, 고른 OWL 프로파일을 벗어난 표현 | PostgreSQL, Java, ROBOT | `beta` |
| `ontop` | 키가 한 열인 엔터티의 행 | 키가 비어 있는 행(표나 키 이름을 잘못 적은 것은 찾지 못함) | PostgreSQL, Java, Ontop과 JDBC 드라이버 | `beta` |
| `census` | gold 파일·ID의 이름과 저장소의 테스트·예제 파일 이름 | 테스트·예제 파일과 이름이 같은 gold 파일·ID | 없음 | `experimental` |
| `pgvector-defaults` | 저장해 둔 pgvector 설정값, SQL, 재현율 | 거리 조건을 `WHERE`에 쓴 쿼리, pgvector 1.0.0에서 바뀐 기본값을 쓰는 설정, 낮은 재현율(경고이며 `--fail-on-warning`을 붙여야 실패) | 없음(DB에 접속하지 않음) | `experimental` |
| `sssom` | SSSOM 매핑 파일 | 이름이 같다는 근거뿐인 `exactMatch`, 알 수 없는 근거, 되풀이한 기록 | 없음 | `experimental` |
| `cube-replay` | 내장된 합성 데이터와 모델 | 없음: 일부러 망가뜨린 내장 모델을 gold SQL과의 비교가 잡아내는지 확인 | 버려도 되는 PostgreSQL 데이터베이스, Node.js, Cube 어댑터 | `beta` |
| `tlp` | SELECT와 조건(JSON), 합성 데이터 | 없음: PostgreSQL이 조건의 참·거짓·NULL 행을 빠짐없이 나누는지 확인(뜻이 틀린 조건도 통과) | 버려도 되는 PostgreSQL 데이터베이스 | `beta` |
| `plan-compare` | 합성 행과 조건(JSON) | 없음: 실행 계획이 달라도 PostgreSQL이 같은 행을 돌려주는지 확인 | 버려도 되는 PostgreSQL 데이터베이스 | `beta` |
| `shacl-corpus` | 내장된 SHACL 사례 | 없음: pySHACL과 Jena가 사례마다 적어 둔 답을 내는지 확인 | Java 21, Apache Jena, Python 패키지 `pyshacl` | `beta` |
| `shacl-repair` | 고치기 전과 후의 그래프(JSON, 직접 작성) | 없음: 고친 그래프가 적어 둔 대로 통과하는지 확인 | Python 패키지 `pyshacl` | `beta` |
| `knowledge-evolution` | 내장된 사례 | 없음: 근거 문서가 바뀐 뒤 플러그인이 옛 결과를 인정하지 않는지 확인 | 없음 | `beta` |
| `boundary-schema` | 비교 조건 하나(JSON) | 없음: 조건의 경계값을 계산해 `counterexample --witness-schema`에 쓸 파일을 만듦 | 없음 | `beta` |
| `okf` | 설정과 gold SQL의 해시 | 없음: gold 쿼리의 설명을 파일로 내보내고, 그 파일이 지금 설정과 맞는지 확인 | 없음 | `beta` |
| `morph-kgc` | 내장된 사례 | 없음: Morph-KGC가 사례마다 적어 둔 RDF를 만드는지 확인 | Morph-KGC 2.11.0을 설치한 별도 Python | `beta` |
| `odcs` | 설정 | 없음: 설정을 ODCS 문서로 내보내고 빠진 것을 알림 | 없음(문서 검사까지 통과하려면 datacontract-cli 1.3.0) | `beta` |
| `ossie` | 설정 | 없음: 설정을 Ossie 문서로 내보내고 빠진 것을 알림 | 없음 | `experimental` |
| `decisions` | 설정의 `[decisions]` | 없음: 고른 선택지가 목록에 있고 제외되지 않았는지 확인 | 없음 | `experimental` |
| `claims` | 설정에 적은 주장과 인용한 파일 | 없음: 인용문이 그 파일에 그대로 있는지, 잠근 파일이 바뀌지 않았는지 확인 | 없음 | `experimental` |
| `universes` | 설정의 `[universes]`와 저장된 단계 결과 | 없음: 결과를 만들 때 고른 선택지가 지금 설정과 같은지 확인 | `--universe`로 먼저 실행한 단계 | `experimental` |
| `impact` | 바꾸기 전과 후의 설정과 거기 적힌 파일(gold SQL 등) | 없음: 다시 실행할 단계와 관련 검사를 알림 | 없음 | `experimental` |
| `constant-sensitivity` | 설정과 gold SQL | 없음: gold 쿼리가 직접 적은 상수를 알림 | 없음 | `experimental` |
| `error-report` | 수치 쌍과 되풀이한 계산의 차이(JSON, 직접 작성) | 없음: 적어 준 차이가 되풀이한 계산의 차이보다 큰지 계산 | 없음 | `experimental` |
| `guardrail` | 설정, gold SQL, 저장된 단계 결과 | 없음: 미리 정한 검사를 그 설정으로 실행했는지 확인 | 먼저 실행한 `build`·`reason`·`cube`·`verify` | `experimental` |
| `report-audit` | `report`가 쓴 파일과 저장된 단계 결과 | 없음: 보고서가 저장된 결과와 같은지 확인 | 먼저 실행한 `report` | `experimental` |
| `challenge` | 설정의 `[challenge]`와 저장된 단계 결과 | 없음: 설정에서 나와야 할 검사가 결과에 모두 있는지 확인 | 먼저 실행한 `build`·`reason`·`cube`·`verify`·`report` | `experimental` |
| `pairs` | 저장된 단계 결과와 산출물 | 없음: 같은 설정·gold SQL·플러그인에서 나왔고 그 뒤 바뀌지 않았는지 확인 | `[pairs] bind = true`로 먼저 실행한 단계 | `experimental` |
| `oracle-ledger` | 외부 검사 도구의 실행 기록(JSON, 직접 작성) | 없음: 기록된 재시도와 판정이 서로 맞는지 확인 | 없음 | `experimental` |
| `shacl12-profile` | SHACL 1.2 선언(JSON, 직접 작성) | 없음: 적어 준 선언에 빠진 정의나 돌고 도는 import가 없는지 확인 | 없음 | `experimental` |
| `mapping-evidence` | 매핑을 평가한 기록(JSON, 직접 작성) | 없음: 적어 준 기록에 빠진 대상이나 모호한 답이 없는지 확인 | 없음 | `experimental` |

<a id="optional-stages"></a>
## 선택 단계가 찾는 것과 필요한 것

선택 단계는 41개이고, `report`는 그 결과를 요구하지 않습니다(설정에 `[semantic_preflight]`가 있으면 `semantic-preflight`만 요구합니다). 표의 위쪽 17개는 사용자의 데이터·모델·온톨로지·SQL·매핑에서 잘못을 찾을 수 있습니다. '없음'으로 시작하는 24개는 그런 잘못을 찾지 못하며, 대신 무엇을 확인하는지 적었습니다. 통과해도 확인되지 않은 것은 `NOT PROVEN` 줄에 나옵니다.

PostgreSQL은 17부터 지원하고, `check-model`만 13부터 지원합니다. Cube 어댑터는 `cube-install`로 설치합니다. 성숙도는 `doctor --maturity`가 알려 주는 값입니다. `beta`는 시험을 거쳐 쓸 수 있지만 사용법이 바뀔 수 있고, `experimental`은 예고 없이 바뀔 수 있습니다.

| 단계 | 읽는 것 | 찾을 수 있는 잘못 | 필요한 것 | 성숙도 |
|---|---|---|---|---|
| `check-model` | 이미 있는 Cube 모델과 정답 SQL | 컴파일되지 않는 모델, 실행되지 않는 멤버 SQL, 중복되는 기본 키, 잘못 선언한 조인 관계, 정답 SQL과 다른 지표 값 | PostgreSQL(13부터), Node.js, Cube 어댑터 | `beta` |
| `expect` | 손으로 적은 기대 행(`[[gold.expect]]`), gold SQL, 설정 | gold SQL과 설정에 똑같이 들어간 잘못(예: 둘 다 부모와 자식을 바꿔 적음) | 검사 전용 PostgreSQL 데이터베이스, Node.js, Cube 어댑터 | `beta` |
| `measure-oracle` | 지표의 뜻을 따로 적은 파일(JSON)과 원본 행 | 합계·건수 지표의 틀린 필터, 조인으로 부풀어 오른 합계 | PostgreSQL, Node.js, Cube 어댑터, 먼저 실행한 `cube` | `beta` |
| `counterexample` | 답이 같아야 하는 SELECT 두 개 | 작은 합성 데이터에서 두 답이 달라지는 경우 | 버려도 되는 PostgreSQL 데이터베이스(`--witness-schema`에는 Z3도) | `beta` |
| `grain` | 합산 단위를 따로 적은 파일(JSON)과 원본 행 | 중복되거나 비어 있는 키, 짝이 없는 행, 적어 둔 것과 다른 합산 단위 | PostgreSQL | `beta` |
| `data-rules` | 규칙 파일과 원본 행 | 규칙을 어긴 행 | PostgreSQL, 먼저 실행한 `build` | `beta` |
| `rdfunit` | 엔터티마다 표의 행 수 | 비어 있는 표, 정한 수보다 행이 적은 표 | PostgreSQL | `beta` |
| `sql-structure` | 표 하나를 읽는 SELECT와 기대 구조(JSON) | 기대와 다른 조건·묶음·집계 | Python 패키지 `pglast` | `beta` |
| `semantic-preflight` | 지표 정의 파일과 계획 파일(JSON), 설정 | 적어 둔 정의와 다른 집계 방식·묶음 열·단위(필터 값은 보지 않음) | 없음 | `beta` |
| `signature` | gold 쿼리의 열 목록(JSON, 직접 작성)과 Cube 모델 | Cube 멤버와 맞지 않는 열 이름·타입·키 | 먼저 실행한 `cube` | `experimental` |
| `contracts` | 잠금 파일, 설정, gold SQL | 잠근 뒤에 바뀐 설정이나 gold SQL | 없음 | `beta` |
| `self-audit` | 플러그인 자체. 옵션에 따라 설정, gold SQL, 직접 적은 JSON | `--shacl-preflight`: 함께 지킬 수 없는 한도. `--sql-anti-cheat`: gold SQL에 쓰면 안 되는 함수(예: `random()`). `--ddl-equivalence`: `ALTER TABLE`로 고쳐 온 표와 새로 만드는 표의 차이. 옵션이 없으면 플러그인만 확인 | 없음 | `beta` |
| `robot` | 설정 파일 두 개로 만든 온톨로지, 직접 쓴 SPARQL 규칙 | 두 온톨로지의 차이, 규칙에 걸리는 항목, 고른 OWL 프로파일을 벗어난 표현 | PostgreSQL, Java, ROBOT | `beta` |
| `ontop` | 키가 한 열인 엔터티의 행 | 키가 비어 있는 행(표나 키 이름을 잘못 적은 것은 찾지 못함) | PostgreSQL, Java, Ontop과 JDBC 드라이버 | `beta` |
| `census` | gold 파일·ID의 이름과 저장소의 테스트·예제 파일 이름 | 테스트·예제 파일과 이름이 같은 gold 파일·ID | 없음 | `experimental` |
| `pgvector-defaults` | 저장해 둔 pgvector 설정값, SQL, 재현율 | 거리 조건을 `WHERE`에 쓴 쿼리, pgvector 1.0.0에서 바뀐 기본값을 쓰는 설정, 낮은 재현율(경고이며 `--fail-on-warning`을 붙여야 실패) | 없음(DB에 접속하지 않음) | `experimental` |
| `sssom` | SSSOM 매핑 파일 | 이름이 같다는 근거뿐인 `exactMatch`, 알 수 없는 근거, 되풀이한 기록 | 없음 | `experimental` |
| `cube-replay` | 내장된 합성 데이터와 모델 | 없음: 일부러 망가뜨린 내장 모델을 gold SQL과의 비교가 잡아내는지 확인 | 버려도 되는 PostgreSQL 데이터베이스, Node.js, Cube 어댑터 | `beta` |
| `tlp` | SELECT와 조건(JSON), 합성 데이터 | 없음: PostgreSQL이 조건의 참·거짓·NULL 행을 빠짐없이 나누는지 확인(뜻이 틀린 조건도 통과) | 버려도 되는 PostgreSQL 데이터베이스 | `beta` |
| `plan-compare` | 합성 행과 조건(JSON) | 없음: 실행 계획이 달라도 PostgreSQL이 같은 행을 돌려주는지 확인 | 버려도 되는 PostgreSQL 데이터베이스 | `beta` |
| `shacl-corpus` | 내장된 SHACL 사례 | 없음: pySHACL과 Jena가 사례마다 적어 둔 답을 내는지 확인 | Java 21, Apache Jena, Python 패키지 `pyshacl` | `beta` |
| `shacl-repair` | 고치기 전과 후의 그래프(JSON, 직접 작성) | 없음: 고친 그래프가 적어 둔 대로 통과하는지 확인 | Python 패키지 `pyshacl` | `beta` |
| `knowledge-evolution` | 내장된 사례 | 없음: 근거 문서가 바뀐 뒤 플러그인이 옛 결과를 인정하지 않는지 확인 | 없음 | `beta` |
| `boundary-schema` | 비교 조건 하나(JSON) | 없음: 조건의 경계값을 계산해 `counterexample --witness-schema`에 쓸 파일을 만듦 | 없음 | `beta` |
| `okf` | 설정과 gold SQL의 해시 | 없음: gold 쿼리의 설명을 파일로 내보내고, 그 파일이 지금 설정과 맞는지 확인 | 없음 | `beta` |
| `morph-kgc` | 내장된 사례 | 없음: Morph-KGC가 사례마다 적어 둔 RDF를 만드는지 확인 | Morph-KGC 2.11.0을 설치한 별도 Python | `beta` |
| `odcs` | 설정 | 없음: 설정을 ODCS 문서로 내보내고 빠진 것을 알림 | 없음(문서 검사까지 통과하려면 datacontract-cli 1.3.0) | `beta` |
| `ossie` | 설정 | 없음: 설정을 Ossie 문서로 내보내고 빠진 것을 알림 | 없음 | `experimental` |
| `decisions` | 설정의 `[decisions]` | 없음: 고른 선택지가 목록에 있고 제외되지 않았는지 확인 | 없음 | `experimental` |
| `claims` | 설정에 적은 주장과 인용한 파일 | 없음: 인용문이 그 파일에 그대로 있는지, 잠근 파일이 바뀌지 않았는지 확인 | 없음 | `experimental` |
| `universes` | 설정의 `[universes]`와 저장된 단계 결과 | 없음: 결과를 만들 때 고른 선택지가 지금 설정과 같은지 확인 | `--universe`로 먼저 실행한 단계 | `experimental` |
| `impact` | 바꾸기 전과 후의 설정과 거기 적힌 파일(gold SQL 등) | 없음: 다시 실행할 단계와 관련 검사를 알림 | 없음 | `experimental` |
| `constant-sensitivity` | 설정과 gold SQL | 없음: gold 쿼리가 직접 적은 상수를 알림 | 없음 | `experimental` |
| `error-report` | 수치 쌍과 되풀이한 계산의 차이(JSON, 직접 작성) | 없음: 적어 준 차이가 되풀이한 계산의 차이보다 큰지 계산 | 없음 | `experimental` |
| `guardrail` | 설정, gold SQL, 저장된 단계 결과 | 없음: 미리 정한 검사를 그 설정으로 실행했는지 확인 | 먼저 실행한 `build`·`reason`·`cube`·`verify` | `experimental` |
| `report-audit` | `report`가 쓴 파일과 저장된 단계 결과 | 없음: 보고서가 저장된 결과와 같은지 확인 | 먼저 실행한 `report` | `experimental` |
| `challenge` | 설정의 `[challenge]`와 저장된 단계 결과 | 없음: 설정에서 나와야 할 검사가 결과에 모두 있는지 확인 | 먼저 실행한 `build`·`reason`·`cube`·`verify`·`report` | `experimental` |
| `pairs` | 저장된 단계 결과와 산출물 | 없음: 같은 설정·gold SQL·플러그인에서 나왔고 그 뒤 바뀌지 않았는지 확인 | `[pairs] bind = true`로 먼저 실행한 단계 | `experimental` |
| `oracle-ledger` | 외부 검사 도구의 실행 기록(JSON, 직접 작성) | 없음: 기록된 재시도와 판정이 서로 맞는지 확인 | 없음 | `experimental` |
| `shacl12-profile` | SHACL 1.2 선언(JSON, 직접 작성) | 없음: 적어 준 선언에 빠진 정의나 돌고 도는 import가 없는지 확인 | 없음 | `experimental` |
| `mapping-evidence` | 매핑을 평가한 기록(JSON, 직접 작성) | 없음: 적어 준 기록에 빠진 대상이나 모호한 답이 없는지 확인 | 없음 | `experimental` |

[설정 레퍼런스](../../skills/semantic-crosscheck/references/config.md) · [전체 설계 계약](../design.md)

<a id="offline-business-definition-preflight"></a>
## Offline business-definition preflight

[`semantic-preflight`](../semantic-preflight.md) optionally compares authored
metric definitions and a structured plan with configured measure/Gold/Cube
metadata. It requires explicit `--config`, `--contract` and `--plan`; it reads no
Gold/revision SQL body and makes no DB, network or model call.

```text
python skills/semantic-crosscheck/scripts/sxc.py semantic-preflight --config examples/semantic-preflight/crosscheck.toml --contract examples/semantic-preflight/contract.json --plan examples/semantic-preflight/plan.json --out .sxc-semantic-preflight
```

**`reviewed` is an unauthenticated caller assertion. Matching unit, population,
denominator and time fields do not prove SQL meaning; a plan period does not
bind SQL parameters or prove date filtering.** Missing or ambiguous selections
remain `not_run`; complete conflicts fail. This adds no default stage or report
authority unless paired `[semantic_preflight]` sidecars are explicitly configured; see [report evidence](../contract-report.md).
See the [schema, synthetic example and reused NVIDIA references](../semantic-preflight.md).

## 릴리스 검증 도구

소스 저장소에서 `python tools/run_paired_example.py`를 실행하면 두 검사의 결과가 기록과 일치하고 `cases/` 디렉터리 구성원이 계획과 정확히 일치하는지 확인할 수 있다. `python tools/paired_release.py`는 같은 사례의 판정 변화를 집계하며, `--check-markdown`으로 릴리스 노트 수치를, `--fixtures-dir`·`--check-fixture-leakage`로 구조 중복과 미등록 픽스처 항목을 확인한다. `python -O -B tools/portability_check.py --json`은 외부 CWD·읽기 전용 소스 불변성·`-O` 최적화 모드 변조 거부 동작을 오프라인으로 자가 점검한다. [입력 형식과 실행 예](../paired-release.md).
