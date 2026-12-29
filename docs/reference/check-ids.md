# 검사 ID 목록

화면과 `result.json`에 나오는 검사 이름(검사 ID)이 무엇을 확인하는지 적은 목록입니다. 정식 목록과 판정 규칙은 [설계 문서 6절](../design.md#6-check-catalogue)입니다.


<details>
<summary><b>단계별 검사 조건 펼치기</b></summary>

이 표에 없는 검사는 설계 문서 6절에만 있습니다: `cube-install`·`cube-replay`·`grain`·`morph-kgc`·`okf`·`shacl-repair`의 검사, `tlp`의 TLP·NoREC·ValScope 검사, `counterexample`의 변이·변환·제약 감사 검사.

| 단계 | 검사 ID | 통과 조건 |
|---|---|---|
| doctor | `python`, `pg8000`, `dsn`, `connect`, `pg_version`, `privileges:temporary` | 필수 환경·PostgreSQL 버전·임시 테이블 권한 충족 |
| doctor | `privileges:select:<entity>`, `privileges:no_write:<entity>`, `output_schema` | 원본 조회 가능, 원본 쓰기·소유·스키마 생성 불가, 출력 스키마 사용 가능. `no_write`는 0.67.0부터 `SET ROLE`이나 `ADMIN OPTION`으로 쓸 수 있는 역할, 파티션·상속 표, 뷰 아래의 표, 구체화된 뷰의 `MAINTAIN`(`REFRESH`), `SECURITY DEFINER` 함수, 슈퍼유저·`CREATEROLE`·데이터베이스 소유자까지 확인 |
| doctor | `privileges:no_write_gold:<gold>` | 0.67.0부터, 엔터티에 없는 표를 읽는 gold 질의에만 나옴: 그 표에도 같은 조건 |
| doctor | `privileges:no_write_shape:<shape>` | 0.67.0부터, `sql_violation`이 엔터티에 없는 표를 읽는 규칙에만 나옴: 그 표에도 같은 조건 |
| doctor | `reason:*`, `cube:*` | 필요한 구성 요소 준비; 선택 요소 누락은 not_proven으로 보고 |
| doctor | `maturity:*` | 0.64.0부터 `--maturity` 옵션: 단계 성숙도 레지스트리(stable/beta/experimental) 단계 목록 보고 |
| demo | `demo:rows:<table>`, `demo:copy_on_error` | 적재 건수가 생성 기준과 일치, 잘못된 행만 COPY에서 제외 |
| build | `source:rows` | 0.67.0부터: 모든 엔터티의 테이블(또는 뷰)에 행이 하나 이상 있음(`EXISTS`로 물으며 건수는 세지 않음). 비어 있으면 `not_run`(`empty_source`)이고 엔터티 이름을 보여 줌. `[entities.<name>]`에 `allow_empty = true`를 적으면 통과하고 NOT PROVEN 줄이 남음 |
| build | `shape:<id>` | 위반 없음; warning 규칙은 건수를 보고하고 통과. `class` 규칙에서 그 엔터티의 테이블에 행이 있는데도 짝을 찾은 행이 하나도 없으면 상세에 `no_key_found`가 남고, 다음 할 일이 `entities.<class>.key`도 말함 |
| build | `closure:<h>`, `closure_apply:<h>` | 순환 정책·최대 깊이 충족, 적용한 폐포가 재계산과 일치 |
| build | `node_key:<entity>` | 0.67.0부터: 계층이나 지표의 `node`로 쓰이는 엔터티마다, 키가 비어 있는 행(`null_keys`)과 두 행 이상이 함께 쓰는 키(`duplicate_keys`)가 없음. Cube는 이 키 하나에 행 하나라는 전제로 폐포와 지표를 조인하므로, 키가 겹치면 합계에 같은 행이 두 번 들어감 |
| build | `build:clean` | 0.67.0부터, `--clean`일 때만 나오며 통과하지 않음: build의 표식이 있는 뷰·표를 지웠으면 `not_run`(`cleaned`), 하나라도 지우지 못해 모두 되돌렸으면 `error`(`dependent_objects`, `not_owner`, `database_error`) |
| build | `rule_view:<id>`, `rule_subjects:view` | 0.22.0부터, `[data_rules]`의 `views = true`일 때만: 현재 규칙 파일로 규칙별 조회 뷰 `v_rule_<id>`와 문제 키 뷰 `v_rules_subjects`를 생성. 뷰의 행이 맞는지는 data-rules가 확인 |
| reason | `shacl:<id>` | pySHACL의 위반 대상과 SQL 위반 키 일치. 0.67.0부터 설정이 요구하는 검사가 결과에서 빠지면 그 ID가 `error`(`expected_check_missing`)로 추가됨(아래 OWL 검사와 `scope:shacl`·`scope:owl`도 같음) |
| reason | `shacl:meta:generated` | 0.10.0부터: 생성한 규칙을 shacl-shacl 구문 규칙의 부분집합으로 사전 검사 |
| reason | `shacl:pair:<id>` | 0.11.0부터, `verify.shacl_pairs = true`일 때만: `t.<a> <op> t.<b>` 꼴 `sql_violation`을 SHACL 속성 쌍으로 바꾼 pySHACL 위반 대상과 SQL 위반 키 일치 |
| reason | `shacl:gold:<id>` | 0.48.0부터, `reason --shacl-gold`일 때만: 추론 없는 pySHACL 실행과 OWL-RL 추론을 켠 gold 실행의 위반 대상 일치. 불일치는 추론 의존성을 뜻하며 `shacl:<id>` 판정은 바꾸지 않음 |
| reason | `owl:elk` | 0.48.0부터, `reason --elk`일 때만: OWL 2 EL 온톨로지를 ELK로 분류하고 주장한 subclass 공리 밖에 추론한 subsumption을 보고. DL 온톨로지는 검사 없이 not_proven만 남김. HermiT 판정은 바꾸지 않음 |
| reason | `oops:<code>`, `oops:scan` | 0.48.0부터, `reason --oops`일 때만: 생성한 온톨로지를 OOPS! 서비스에 올려 설계 함정(P02·P04·P05 등)을 검사. Critical 함정이 있으면 fail, 없으면 pass. 스캔이 안 되면 `oops:scan`만 not_run |
| reason | `shacl:astrea:<id>` | 0.50.0부터, `reason --astrea`일 때만: Astrea 유도 shape에 대한 pySHACL 위반 대상과 SQL 정의에서 계산한 기대 위반 집합 일치. 불일치는 `shacl:<id>` 판정을 바꾸지 않음 |
| reason | `shacl:jena:<group>` | 0.50.0부터, `reason --jena`일 때만: 값 그룹마다 Apache Jena와 pySHACL의 (focus, path, component, severity) 위반 튜플 집합 일치. Jena가 없으면 not_run |
| reason | `owl:owlrl` | 0.50.0부터, `reason --owlrl`일 때만: OWL 2 RL 온톨로지를 owlrl로 닫아 추론한 노드 클래스 타이핑과 단언한 서브클래스 타이핑 일치. DL·EL 온톨로지는 검사 없이 not_proven만 남김. HermiT 판정은 바꾸지 않음 |
| ontop | `ontop:<entity>` | 0.48.0부터: Ontop SPARQL 멤버십 답변과 직접 SQL 키 일치. Ontop이 없거나 JDBC properties 파일이 없으면 not_run, Ontop이 실패하면 error(종료 코드와 오류 첫 줄, 경로·주소·값 제외). 설정에 잘못 적은 테이블·키는 양쪽에 똑같이 들어가 찾지 못한다 |
| robot | `robot:diff` | 0.50.0부터: 두 설정 파일이 만드는 온톨로지를 `robot diff`로 대조해 공리가 같으면 pass, 다르면 fail. ROBOT이 없으면 not_run |
| robot | `robot:profile` | 0.50.0부터: 만든 온톨로지가 판정된 OWL 2 프로파일(기본값 `auto`, `--profile`으로 변경)에 맞으면 pass, 아니면 fail. ROBOT이 없으면 not_run |
| robot | `robot:verify` | 0.50.0부터, `--verify-queries`를 줄 때만: SPARQL 규칙이 모두 통과하면 pass, 하나라도 실패하면 fail. ROBOT이 없으면 not_run |
| robot | `robot:extract` | 0.54.0부터, `--extract-method BOT\|TOP\|STAR`를 줄 때만: 온톨로지 클래스를 seed로 SLME 모듈 추출이 비어 있지 않게 써지면 pass. ROBOT이 없으면 not_run |
| robot | `robot:report` | 0.54.0부터, `--report-fail-on ERROR\|WARN\|INFO\|none`을 줄 때만: OBO QC 보고서에 기준 레벨 이상 위반이 없으면 pass. ROBOT이 없으면 not_run |
| rdfunit | `rdfunit:<entity>` | 0.50.0부터: 엔터티 테이블 행 수가 최소 개수(`--minimum`, 기본 1)에 닿으면 pass, 못 미치면 fail. 빈 레이어는 fail이며 not_proven에 공허 통과 경고를 남김 |
| contracts | `contracts:snapshot`, `contracts:integrity`, `contracts:drift`, `contracts:move`, `contracts:graph_digest` | 0.52.0부터: `crosscheck.toml`과 gold SQL 선언의 SHA-256 명세 잠금 생성·무결성·드리프트 0건·동일 다이제스트 경로 이동 |
| shacl_corpus | `shacl12:<engine>:<case>` | 0.53.0부터: SHACL 1.2 Working Draft 기능(targetWhere, derived values, 추론 규칙, 명시적 shape 타깃)에 대한 엔진별(pySHACL/Jena/shacl-engine, 0.54.0부터 SemOps 양성 대조 포함) 지원 현황 기록. unsupported는 적합성 실패가 아님 |
| shacl_corpus | `shacl12_suite:semops:<case>` | 0.54.0부터, `--shacl12-suite`일 때만: 공식 SHACL 1.2 시험 모음 전 레인(core/sparql/node-expr/inference-rules/ui, 0.58.0부터) approved 사례마다 SemOps 엔진의 지원 현황 기록. EvalNodeExpr/Infer/EvalOrder 항목은 SemOps 줄에서 not_run. unsupported는 적합성 실패가 아님 |
| shacl_corpus | `shacl12_suite:purrdf:<case>` | 0.59.0부터, `--shacl12-suite`일 때만: approved EvalNodeExpr/Infer 항목마다 PurRDF 오라클의 지원 현황 기록. purrdf(Python 3.13+) 없으면 not_run |
| shacl-corpus | `pyshacl:<case>`, `jena:<case>`, `w3c:<engine>:<case>`, `w3c:suite` | 엔진마다 손으로 쓴 기대 보고서(`--w3c-suite`이면 W3C 기대 보고서)와 일치. 프로필 밖 사례와 고정하지 않은 시험 모음은 not_run |
| semantic-preflight | `input_validation`, `contract_<index>`, `selection_<index>` | 사람이 쓴 지표 정의·구조화한 선택이 설정의 선언과 일치. 빠지거나 모호하면 not_run이며 SQL의 뜻은 증명하지 않음. 구성 지표의 기준 열(`by`)이 서로 다른 `combine`·`ratio`는 not_run(`unsupported_measure_kind`) |
| knowledge-evolution | `knowledge_evolution:<checkpoint>:<contract>` | 0.15.0부터: 고정 합성 이력의 관측이 독립 기대값과 일치. 엔진·의미 범위는 다루지 않음 |
| odcs | `odcs:export`, `odcs:datacontract_lint`, `odcs:coverage`, `odcs:v320_delta` | 0.56.0부터: ODCS v3.2.0 YAML을 쓰고 외부 lint와 추가 필드 감사를 통과. lint 도구가 없으면 그 검사만 not_run |
| odcs | `odcs:measure:<measure>` | 0.68.0부터, `combine`·`ratio` 지표마다: 문서에 적을 열이 없어 늘 not_run(`unsupported_measure_kind`)이고 문서는 이 지표 없이 저장됨 |
| pgvector_defaults | `pgvector:hnsw_iterative_scan`, `pgvector:ivfflat_probes`, `pgvector:distance_filter`, `pgvector:tail_recall`, `pgvector:boundary_invariants` | 0.59.0부터(0.60.0 확장): 캡처 fixture로 pgvector 1.0.0 기본값 변화 감지 + SQL 거리 필터(연산자·함수형·비물질화 CTE) 스캔 + 선택 `--recall` 꼬리 recall@k·벡터 경계 불변식 감사. 경고는 `--fail-on-warning`일 때 fail, 절단·중복 ID·차원 불일치·비유한 벡터는 무조건 fail |
| self-audit | `self_audit:falsify`, `self_audit:ast_no_assert`, `self_audit:optimize_guard`, `self_audit:sql_anti_cheat`, `self_audit:seam_assembly`, `self_audit:shacl_preflight`, `self_audit:revisit_diff`, `self_audit:control_balance`, `self_audit:representation_provenance`, `self_audit:query_provenance` | 0.52.0부터(0.55.0·0.57.0·0.60.0 확장): 오프라인 음의 대조군 변조 거부, 런타임 패키지 bare `assert` 0건, 선택적 `python -O` 거부, 어휘 SQL 금지·제한 토큰 검사, 단계 간 심볼 경계 연속성, SHACL 정적 사전 점검, 세대별 재방문 diff, 공변량 대조군 균형·표현 출처·질의 프로비넌스 계약 감사 |
| tlp | `eet:consistency`, `eet:engine`, `eet:execution` | 0.52.0부터, `--oracle eet`: 3값 논리(TRUE/FALSE/UNKNOWN) 보존 식 등가 변환의 행 다중집합·정확 집계 일치 |
| reason | `owl:consistency`, `v5:closure:<h>`, `v5:defined:<name>` | OWL 일관성, OWL의 폐포·정의 클래스가 SQL과 일치. 0.67.0부터 HermiT이 온톨로지 파일을 읽었다는 추론 결과가 없으면 `owl:consistency`가 `error`(`ontology_not_read`)이고, 모순되는 항목 수(`no_children_with_children`, `items_with_two_classes`)를 SQL로도 세어 한쪽만 모순을 찾으면 `fail`(`sql_disagrees`), 온톨로지에 `ontology.no_children` 규칙이 빠졌으면 `error`(`expected_check_missing`) |
| reason | `v5:witness:<name>` | 선택한 합성 예제에서 HermiT·SQL이 독립 기대 결과와 일치; 실제 데이터의 공허성은 별도 유지 |
| cube | `cube:model`, `cube:meta`, `cube:gold_members:<gold>` | 모델 생성, 공개 멤버 목록 정확(Cube 버전·SQL 플래너 기록), gold 질의 멤버 존재·공개 |
| cube | `cube:filter_spelling:<measure>:<column>` | 0.68.0부터, 해당하는 행이 있을 때만 나오며 상태는 늘 pass(콘솔에는 WARN 줄): `filter`·`filter_not`의 값과 대소문자나 앞뒤 공백만 다른 행의 수(`violations`). 어느 지표에도 그런 행이 없으면 검사 대신 `not_proven` 한 줄이 남음 |
| verify | `v1:<gold>`, `v2:<gold>:<stratum>` | Cube 타입에 맞춘 기준 SQL·Cube 행 일치. 0.68.0부터 gold 질의의 `decimals`에 적은 열만 그 자릿수의 반 단위까지 같게 봄. 양쪽 모두 0행인 비교도 통과하며 `evidence`의 0행 목록에 남음. 0.23.0부터 `verify.gold_observation = "require"`에서는 모든 비교가 0행인 gold 질의의 통과한 `v1:<gold>`가 `not_run`(`no_rows_compared`) |
| verify | `v3:total:<member>`, `v3:additive:<member>:<member>`, `v3:pair:<member>+<member>` | 합계·그룹 합(NULL 그룹과 독립 SQL 비교 포함)·지표 조합 일치. 0.68.0부터 `avg`·`ratio`의 합계는 상대 차이 10⁻⁹까지 같게 보고, 그룹 합은 `avg`·`ratio`의 분자와 분모, `combine`의 값으로 확인함. 0.67.0부터 설정이 요구하는 합계·지표 조합 검사가 결과에서 빠지면 그 ID가 `error`(`expected_check_missing`)로 추가됨(`v1:<gold>`, `v2:<gold>:<stratum>`, `v3:closure_oracle:<h>`, `scope:*`도 같음) |
| verify | `v3:closure_oracle:<h>` | 원본 연결의 독립 계산과 저장 폐포의 정확한 수량·논리 경로 수·최단/최장 깊이 일치. 0.68.0부터 계산 한도는 `[verify]`의 `closure_max_*` 키로 정하며, 넘으면 `not_run`(`budget_exceeded`)이고 다음 단계 줄이 올릴 키와 충분한 값을 말함. 두 끝의 키 자료형이 다르거나 파이썬이 PostgreSQL과 같게 비교할 수 없는 자료형이면 `not_run`(`unsupported_key_type_or_collation`)이며, `char(n)`과 도메인은 0.68.0부터 계산함. 두 경우 모두 `doctor`와 `build`가 `WARN` 줄로 먼저 알림 |
| verify | `gold_lineage:deployed_relations` | `verify.gold_lineage.check_deployed = true`일 때 PG17 카탈로그의 직접 원천 관계를 선언과 대조한다. 서로 다르면 `fail`, 불일치가 발견되지 않았지만 확인할 수 없는 객체가 남으면 `not_run`이다. [설정과 판정 범위](../gold-lineage.md) |
| verify | `v3w:pair_witness:<member>+<member>` | 0.11.0부터, `verify.existence_witness = true`일 때만: 표본·조각 지표 쌍에서 단독 응답에 빠진 키가 설정의 필터로도 사실 행이 없고 결합 값이 비어 있음(NULL). 단독 응답에 있는 키는 확인하지 않음. 쌍 검사 자체의 판정은 증인이 실패해도 바뀌지 않음 |
| verify | `v4:<operator>:<target>` | 다시 실행한 suite 항목(gold 항목 또는 V3 항목) 하나가 변형 모델에서 실패(`killed_by`). gold 질의가 검출했다는 뜻은 `detection = authored`일 때뿐이며, `generated_only`는 생성 계층끼리의 검사만 실패했다는 뜻. 0.23.0부터 `verify.gold_observation = "require"`에서는 `generated_only`·`unattributed`가 실패(`verify.accepted_gaps`에 없을 때) |
| verify | `gold_values` | 0.67.0부터, 전체 범위 실행에서 gold 질의가 하나라도 실행되었을 때, 두 모드 모두: gold 질의가 비교하는 지표마다 어느 비교에서든 값이 있었음. Cube가 돌려준 0은 값이지만, `zero_if_null`이 0으로 바꾼 NULL은 값이 아니며 `count`·`count_distinct`·`ratio` 지표의 0도 값이 아님. 값이 하나도 없던 지표가 있으면 `not_run`(`no_values_compared`)이고 `empty`에 지표 이름이 나옴. 실행된 비교가 모두 0행이면 `not_run`(`no_rows_compared`)이고 `empty_gold`에 gold 질의가 나옴. `verify.accepted_gaps`에 적은 지표는 `not_proven` 줄을 남기고 통과 |
| verify | `gold_evidence:<element>` | 0.23.0부터, `verify.gold_observation = "require"`이고 전체 범위 실행일 때만: 지표·계층·`ontology.class_column`마다 모든 facet이 사람이 쓴 gold 질의와 값이 있는 행으로 비교되었거나, 사람이 쓴 항목의 변이 검출이 있거나, `verify.accepted_gaps`에 있음. 0.68.0부터 `avg`·`count_distinct`·`combine`·`ratio`의 구성 요소와 `filter_not`·`filter_range`·`timezone`도 facet이며, 이 facet은 사람이 쓴 항목의 변이 검출로만 채워짐(`not_detected`, 이 데이터에서 결과를 바꾸지 않는 설정이면 `no_effect_on_data`) |
| measure-oracle | `measure_oracle` | 명시한 한 테이블의 원시 행으로 독립 계산한 SUM/COUNT와 Cube 지표 일치. `avg`·`count_distinct`·`combine`·`ratio` 지표는 not_run(`unsupported_measure_kind`). 빈 범위와 서로 다른 스냅샷의 한계는 별도 공개하며, 기본 report 판정에는 포함하지 않음 |
| plan-compare | `plan_compare.consistency`, `plan_compare.cleanup` | 서로 다른 실제 스캔 계획에서 같은 합성 질의의 전체 타입 행 다중집합 비교; 정리 실패는 오류. 전역 동등성·정답 보장이 아닌 선택 진단 |
| report | `stage:<name>`, `assumptions:permitted`, `epistemic:wiring`, `contracts:lock`, `guardrail:receipt`, `impact:config` | 단계가 실행되었고 최신이며 통과(0.67.0부터 검사한 DB·원본 데이터·생성한 테이블·뷰·파일이 지금과 같아야 하며, 다르면 `reason=stale`과 `why`·`names`로 알림); `--permitted-assumptions` 선택 시 활성 가정 코드가 모두 허용목록 안에 있음; `--epistemic-audit` 선택 시 미연결 미지 단계와 미등록 검사 ID 없음; `--spec-lock` 선택 시 고정 명세 잠금과 드리프트 없음 |
| build·reason·cube·verify / report | `data_revision:stable`, `data_revision:current` | 구성된 데이터 버전이 안정적이며 현재 근거와 일치; 조회 오류는 실패로 닫음 |
| build·reason·cube·verify / report | `runtime_evidence:stable`, `runtime_evidence:current` | 선택한 실제 실행 환경 근거가 안정적이며 현재와 일치; 누락·변경·조회 실패 시 기존 PASS 재사용 차단 |
| counterexample | `counterexample:search`, `counterexample:query`, `counterexample:recheck`, `counterexample:inputs`, `counterexample:artifact` | 합성 SQL 차이와 축소·재현 범위; 오류·미발견은 동등성 증명 불가, 재생 파일 크기 상한 초과 시 저장 거부. 스키마가 붙은 이름이나 생성 표가 아닌 관계를 읽는 SQL은 0.68.0부터 실행 전에 거부합니다(exit 2) |
| expect | `expect:<gold>[<i>]`, `expect:build`, `expect:cube`, `expect:fixture`, `expect:cases` | fixture에서 gold SQL과 Cube가 모두 기대 행과 일치; 서로 같은데 기대 행과 다르면 `common_mode`(authored)·`regression`(captured) 실패, build 전과 사례 전후에 잰 fixture 테이블 해시가 다르면 통과 불가(그 시점들의 비교일 뿐 한 시점의 같은 데이터를 보장하지는 않음) |
| data-rules | `data_rules:snapshot`, `data_rules:key:<entity>` | 0.22.0부터: 하나의 READ ONLY REPEATABLE READ 스냅샷에서 행 예산·게이트·내보내기를 마침, 노드 키(와 `key`로 보고하는 엔터티의 키)에 NULL·중복 없음 |
| data-rules | `rule:<id>`, `rule_xcheck:<id>`, `rule_example:<id>` | 컴파일한 PostgreSQL과 독립 Python 평가의 결과가 같고 직접 쓴 예제 행과도 같음. `violation` 규칙이 행을 찾으면 실패, `warning` 규칙은 건수를 보고하고 통과. 두 평가가 다르면 `paths_disagree`, 서로 같은데 예제와 다르면 `common_mode`로 규칙은 `not_run` |
| data-rules | `rule_lookup:<id>`, `rule_subjects:lookup` | `v_rule_<id>`·`v_rules_subjects`가 합의된 행을 정해진 순서(`ord`)로 정확히 반환. build가 지금의 규칙 파일로 만들지 않은 뷰는 `view_stale` |
| decisions | `decisions:options`, `decisions:selected`, `decisions:covered`, `decisions:digest`, `decisions:log` | 0.61.0부터: ASTRA `[decisions.<id>]`의 선택 가능 옵션·비배제 선택·미참조 결정 공시·이유 해시(`reason_sha256`). 결과에 이유 원문은 없고 `--decisions-md` 별도 파일에만 기록 |
| claims | `claims:shape`, `claims:quote`, `claims:artifact`, `claims:lock` | 0.61.0부터: ASTRA `[[prior_insights]]`/`[[findings]]`의 DOI/URL/artifact 중 정확히 하나, 고정 로컬 소스의 원문 구절 바이트 일치(`ambiguous_quote`는 needs_confirmation), claims lock의 artifact SHA-256 일치. 네트워크 호출 없음 |
| universes | `universes:derivation`, `universes:stale` | 0.61.0부터: ASTRA `[universes]` `derived_from` 상속·순환·배제 옵션·누락 결정 검증, `--out-root` 결과의 `selection_sha256`/`delta_sha256` 불일치 시 `universe_base_changed` stale |
| census | `census:scan`, `census:name_collision`, `census:reference_scope`, `census:output` | 0.61.0부터: SpannerCG 스캔 경계 — 픽스처·생성물 기본 제외 버킷, 작성 이름과 픽스처 이름 충돌(fail), 픽스처 전용 관계 참조 공시. 결과 파일에는 경로를 기록하지 않음. 0.68.0부터 설정 파일 자신의 이름은 세지 않고, 겹친 gold 파일·gold ID와 상대 파일의 경로(`--root` 기준)를 화면에 보여 줌 |
| impact | `impact:config`, `impact:output` | 0.61.0부터: `--config` 대 `--config-new` 변경 엔트리 → 다시 돌릴 단계·검사 ID 접두·gold ID (`report --blast-radius`도 동일). 0.68.0부터 다시 돌릴 단계는 `report`가 오래된 결과로 보는 기준 그대로이므로, 설정 파일이 주석 한 줄만 달라져도 필요한 단계 전부, gold SQL만 달라지면 `verify`. `[semantic_preflight]`가 있으면 그 단계도 들어가며, 계약·계획 파일만 달라져도 다시 돌려야 함 |
| error-report | `error_report:worst_case`, `error_report:self_drift`, `error_report:verdict` | 0.61.0부터: FlashProve `L∞` 최악 오차·분위수와 자기 기준선(self-drift) 이중 보고; 기준선 초과 시 fail, 기준선 없으면 `undetermined_no_baseline`. 0.67.0부터 거부한 입력은 파일 안의 위치(`pairs[1].key` 등)와 어긴 규칙을 알려 주고 값은 출력하지 않으며, 숫자는 반올림하지 않고 파일에 적힌 그대로 비교 |
| oracle-ledger | `oracle_ledger:schema`, `oracle_ledger:verdict`, `oracle_ledger:engine_failures` | 0.64.0부터: 오라클 실행 기록(strict v1 JSON) 감사. 최종 상태는 선언이 아니라 마지막 시도에서 유도되며 품질 게이트 실패는 `accepted`를 `findings`로 강등, `engine_failure`는 findings·거부와 분리해 별도 검사로 실패. `doctor --maturity`는 `maturity:stable`/`maturity:beta`/`maturity:experimental` 단계 성숙도 레지스트리를 보고 |
| shacl12-profile | `shacl12_profile:schema`, `shacl12_profile:imports`, `shacl12_profile:shapes`, `shacl12_profile:inference_provenance`, `shacl12_profile:node_expression_coverage` | 0.65.0부터(실험): SHACL 1.2 Profiling/Inference Rules 선언(strict v1 JSON) 감사. 미선언 profile import·import 순환·정의 없는 사용 shape·이중 정의 shape·`sh:sourceRule` 없이 triple을 만든 규칙은 finding, node expression 커버리지는 오라클 원장 상태 어휘로 기록. Working Draft 규율이며 SHACL 1.2 적합성 주장이 아님 |
| sssom | `sssom:schema`, `sssom:justification`, `sssom:duplicates`, `sssom:assertions`, `sssom:export` | 0.65.0부터(실험), 0.66.0에서 지원하는 메타데이터·버전·부정 관계를 보존. 선언된 네임스페이스의 긍정 강한 술어 및 근거 레코드 중복 감사, 상충 관계는 보존하여 공시. 감사 실패 시 새 내보내기 없음. 정확성·전체 표준 적합성 증명 아님 |
| mapping-evidence | `mapping_evidence:schema`, `mapping_evidence:coverage:NNNN`, `mapping_evidence:agreement:NNNN`, `mapping_evidence:skos_direction` | 0.66.0부터(실험): 선언된 평가 대상과 출처별 일치를 분리하고 공유 근거·모호·미실행을 공시. 명시된 기준 불일치 또는 관측 불일치·SKOS 동일 방향 충돌은 fail; 미완료 또는 독립적으로 선언된 출처 대조 부족은 not_run |
| check-model | `model:compile`, `model:members`, `model:key:<cube>`, `model:join:<from>.<to>` | 0.68.0부터: 모델 사본이 컴파일되고, 공개 멤버의 SQL을 PostgreSQL이 받아들이며, 기본 키가 유일하고 NULL이 없고, 선언한 조인 관계가 데이터에서 성립 |
| check-model | `gold:<file>`, `model:values`, `model:coverage`, `model:unchanged` | 0.68.0부터: 모든 사례에서 정답 SQL과 Cube의 행이 일치하고, 비교한 지표마다 NULL·0이 아니고 `decimals` 허용 오차로도 0과 구분되는 정답 값이 있으며, 정답 파일을 하나 이상 비교했고, 실행 중 모델과 정답 파일이 바뀌지 않음. 비교하지 않은 것이 있으면 not_run |
| guardrail | `guardrail:commit`, `guardrail:receipt` | 0.61.0부터: FlashProve Proof of Safeguards. 실행 전에 설정·gold SQL·검증 엔진·규칙의 해시와 실행 범위를 적어 두고(`commit`), 실행 뒤에 결과가 그 실행의 것인지 확인(`receipt`). 0.67.0부터 실행된 검사가 없음(`no_check_executed`), 필수 단계 빠짐(`stage_not_executed`), 단계가 읽은 파일(설정·데이터 버전 질의, `verify`는 gold SQL, `build`는 뷰로 만든 데이터 규칙)이나 검증 엔진이 `commit`과 다른 결과(`stage_inputs_differ`), 다른 실행 범위(`scope_differs`)는 모두 fail. 통과한 기록은 검사가 실행되었다는 것만 보이고, 검사가 통과했다는 것, 규칙의 효과, `commit`을 언제 적었는지는 증명하지 않음 |
| constant-sensitivity | `constant_sensitivity:plan`, `constant_sensitivity:output` | 0.61.0부터: PFE altered-constant 변조 사례 계획(닫힌 5종)과 상수 다이제스트만 기록. 0.68.0부터 설정의 상수를 직접 적은 gold 쿼리가 하나도 없으면 살펴본 것이 없으므로 `not_run`(`no_constant_in_gold`) |
| constant-sensitivity | `alter:<kind>:<target>` | 0.68.0부터 `<kind>`는 항상 `in_gold`: gold 쿼리가 같은 열을 설정과 같은 값과 비교함(또는 같은 날짜를 적거나, 그 지표를 읽는 쿼리가 `terms`의 계수나 `scale`과 같은 수를 적음). 독립적으로 쓴 쿼리라면 당연한 일이므로 실패가 아니라 설정 항목과 gold ID를 `NOT PROVEN` 줄에 적음. 이 단계에서 fail이 되는 검사는 없음. 0.67.0까지는 이런 쿼리가 `hardcoded_constant`로 실패했음 |
| reason | `reason:subset:jena:<group>` | 0.61.0부터, `reason --jena --subset-acceptance`: 빠른 엔진(pySHACL) 수락 집합 ⊆ 참조 오라클(Jena) 수락 집합. 참조만 수락하는 차이는 공시하며 실패가 아님 |
| claims | `claims:status`, `claims:revisions`, `claims:withdrawn_ref` | 0.62.0부터(확장 필드가 있을 때만): `active|withdrawn|superseded` 상태·gap 사유·retraction 링크, 연속 판본과 이전 source 보존(`previous_edition_missing`), namespace 불일치(`namespace_mismatch`, `needs_confirmation`), 철회·대체 claim 참조 실패. 산문·URL은 해시만 기록 |
| pairs | `pair:source_binding`, `pair:artifact_digest`, `pair:legacy` | 0.62.0부터, `[pairs] bind = true`: 짝 아티팩트 `source.json`의 `source_id` 일치, 산출물 바이트 해시 일치, `source.json` 없는 산출물은 `not_run`·`not_proven`(`source_id_absent`)으로 공시 |
| challenge | `challenge:sources`, `challenge:statement`, `challenge:assumptions`, `challenge:dependencies`, `challenge:manifest`, `challenge:output`, `challenge:summary` | 0.62.0부터: 고정 challenge 해시·입력 지문, 설정에서 독립 계산한 검사 문장과 서명, 허용 가정·의존성 화이트리스트, 의존성 매니페스트 diff. `sql_violation` 규칙은 SHACL 형식이 없으므로 `shacl:<id>` 대신 `build`의 `shape:<id>`를 요구함(0.68.0). 검사가 있는지만 보고, 통과했는지는 `report`가 봄. `report --challenge-check`가 다섯 검사 요약을 붙임 |
| signature | `signature:elaborated`, `signature:mismatch`, `signature:lock` | 0.62.0부터: 완전 전개 명세 서명 비교. `diff_kind` 닫힌 7종(`implicit_cast`, `alias`, `default`, `type`, `nullability`, `key`, `column_order`). 스냅샷 누락은 `not_run`·`not_proven`(`catalog_snapshot_missing`) |
| report-audit | `meta_audit:T1_names`, `meta_audit:T2_dependencies`, `meta_audit:T3_source`, `meta_audit:T4_numbers` | 0.62.0부터: 신뢰한 단계 결과에서 report 뷰를 독립 재유도해 대조. 닫힌 finding 19계열(예: `ext_project`, `drop_edge`, `rename`, `source_text`, `range`, `cone`, `dominator`)의 건수·논리 id만 기록 |
| ossie | `ossie:schema`, `ossie:export`, `ossie:coverage` | 0.63.0부터: `crosscheck.toml`을 Apache Ossie(OSI 0.1.1) YAML로 결정적 내보내기 후 독립 재독·`loss_disclosure` 대조. 0.68.0부터 공식 스키마의 규칙에 맞는지도 보고(`ossie:schema`) 어긋나면 파일을 쓰지 않으며, 필터가 있는 지표와 `combine`·`ratio` 지표는 metric으로 내보내지 않고 이름을 알린다(`--require-full-coverage`는 부분 지표·미표현 선언 시 실패). 필터 값·신뢰 SQL은 내보내지 않음 |
| self-audit | `self_audit:stratified_falsify`, `self_audit:sql_refutation`, `self_audit:ddl_equivalence`, `self_audit:epistemic_contracts` | 0.63.0부터: 4×3 계층화 변조 행렬·청정 입력 FPR(`--stratified-falsify`), SQLWitness 포화·ParSEval 비공백 분기 커버리지·SQLution 정렬/집합 분류(`--refutation-audit`), DDLCheck 진화 vs 신규 CREATE 등가·`attnum` 드리프트(`--ddl-equivalence`), BioQ/AstroQ 오프라인 인식론 계약 묶음(`--epistemic-contracts`) |

조기 중단의 `stage`, doctor의 `database`, demo의 `demo:load`, verify의 `v4:suite`, 범위를 나타내는 `scope:*`, 설치의 `cube_install:*`까지 포함한 전체 목록은 [설계 문서의 카탈로그](../../docs/design.md#6-check-catalogue)를 참고합니다.

</details>
