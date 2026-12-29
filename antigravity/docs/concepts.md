# 무엇을 왜 비교하나

설정 파일 `crosscheck.toml`에서 시작하는 검사가 무엇을 만들고, 무엇과 비교하는지 설명합니다. 이미 쓰는 Cube 모델을 검사하는 방법은 [check-model](check-model.md)에 있습니다.

<a id="overview"></a>
## 한눈에 보기

부품, 자재 명세서(BOM), 주문, 재고를 SQL, 데이터 규칙, 온톨로지, 시맨틱 레이어로 표현하면 같은 업무를 여러 언어로 설명하게 됩니다. **각 계층이 따로 통과해도, 서로 같은 답을 낸다는 보장은 없습니다.**

semantic-crosscheck는 설정 파일 하나에서 네 계층을 만듭니다. 이 계층들을 원본 데이터베이스와, 그리고 사람이 따로 쓴 기준 SQL(**gold SQL**)과 대조합니다. 최종 판정은 `report`가 합니다.

| 구성 | 내용 |
|---|---|
| **입력** | `crosscheck.toml`, 원본 테이블, 사람이 따로 쓴 gold SQL |
| **생성** | PostgreSQL의 계층 폐포(부모·자식 관계를 끝까지 펼친 표)와 SQL 뷰, SHACL 규칙(shapes), OWL 온톨로지, Cube 모델 |
| **실행** | CLI `sxc.py`, Claude Code의 `/xc-*`, Codex, Antigravity CLI 플러그인 |
| **출력** | 검사 ID, 건수, 상태, 수정할 설정 항목, 검증하지 못한 범위 |
| **수정 지점** | `crosscheck.toml`을 고치고 다시 실행합니다. 생성된 SQL과 YAML은 고치지 않습니다. |

계층(`[hierarchies.<name>]`)과 규칙(`[[shapes]]`)은 선택 항목입니다. 0.68.0부터 지표와 gold SQL만 적어도 `report`까지 통과할 수 있고, 이때 `build`는 DB에 아무것도 만들지 않습니다. gold SQL까지 없으면 `verify`가 통과하지 않습니다(`gold_values`가 `not_run`). 비교할 두 쪽이 모두 같은 설정에서 나와, 열이나 필터를 잘못 적어도 드러나지 않기 때문입니다.

### 계층이 일치하면 무엇을 알 수 있나

네 계층은 모두 `crosscheck.toml` 하나에서 생성합니다. 그래서 계층끼리의 일치는 서로 다른 생성기와 엔진이 같은 설정을 이 데이터에서 같게 해석했다는 것만 보여 줍니다. SQL 위반 뷰와 SHACL의 일치, SQL 폐포·분류와 OWL 추론의 일치가 여기에 듭니다. **설정이 옳다는 근거는 아닙니다.**

독립 근거는 세 가지입니다.

- 사람이 따로 쓴 gold SQL
- 업무 명세에서 옮겨 쓴 기대 행. `[[gold.expect]]`에 `authored` 사례로 적고 `expect` 단계가 읽습니다.
- 계층 폐포의 검산(`v3:closure_oracle:<h>`). 생성한 폐포 SQL을 쓰지 않고, 원본 연결 행에서 Python으로 다시 계산합니다.

`build`·`reason`·`cube`·`verify`가 검사하는 모델은 이 설정에서 생성한 것입니다. 이미 가지고 있는 OWL 온톨로지와 SHACL shapes 파일은 읽지 않습니다. 이미 가지고 있는 Cube 모델은 따로 있는 단계 [`check-model`](check-model.md)이 검사합니다.

생성한 Cube 모델은 비교하려고 만드는 것이라 조인과 설명이 적습니다. 업무에서 쓰는 Cube 모델을 대신하지 않습니다.

### 근거의 종류

`report`는 모든 검사를 근거의 종류별로 셉니다. 근거의 종류는 검사가 무엇과 무엇을 비교했는지를 말합니다.

- `authored`: 사람이 쓴 gold SQL과 비교
- `recomputed`: 독립으로 다시 계산한 값과 비교
- `generated`: 생성 계층끼리 비교
- `structural`: 비교할 상대 없이 한쪽만 점검
- `mutation`: 변이 검사. 일부러 망가뜨린 모델을 검사가 알아채는지 점검

그래서 통과한 검사 가운데 생성 계층끼리의 일치가 얼마인지 따로 볼 수 있습니다. 건수는 `report.md`의 `## Evidence` 절과 콘솔의 `EVIDENCE` 줄에 나옵니다. 읽는 법은 [근거의 종류 읽기](reference/results.md#evidence-kinds)에, 통과가 증명하지 못하는 범위는 [검증 한계](limits.md)에 있습니다.

<a id="why-cross-layer-verification"></a>
## 왜 교차 검증인가

대시보드의 필터, SQL 보고서의 조인, SHACL의 데이터 규칙, OWL의 관계 정의가 조금씩 어긋날 수 있습니다.

- 조인 때문에 건수가 늘어납니다.
- NULL 처리 방식이 다릅니다.
- 계층을 특정 깊이에서 잘라 버립니다.

이런 때에도 각 계층의 자체 테스트는 통과할 수 있습니다.

semantic-crosscheck는 같은 질문의 **서로 다른 표현을 비교**합니다. 불일치가 나오면 `next:` 줄이 말하는 곳부터 데이터, 모델, 기준 질의를 점검해 틀린 쪽을 고칩니다. 검사에 표시된 `config_ref`는 그 검사가 속한 항목이며, 그 항목이 옳을 수도 있습니다.

공통 설정이나 gold SQL 자체의 오류까지 자동으로 증명하지는 않습니다. 그래서 기준 질의를 따로 작성하는 일이 중요합니다. `expect` 단계는 업무 명세에서 쓴 기대 행을 gold SQL과 Cube에 함께 비교합니다. 작은 시험용 데이터(fixture)에서 비교하며, 두 쪽이 공유하는 실수의 일부를 잡습니다.

<a id="data-tests"></a>
## 데이터 검사 도구와 다른 점

비슷해 보이는 도구가 여럿 있습니다. 아래 표는 각 도구의 문서에서 연결한 페이지만 2026-12-29에 읽고 적었습니다. 도구의 기능을 모두 확인한 것은 아닙니다.

| 도구 | 그 페이지가 말하는 일 |
|---|---|
| [dbt 데이터 테스트](https://docs.getdbt.com/docs/build/data-tests) | dbt 모델과 다른 자원이 지켜야 할 것을 적어 두면, 어긋난 행을 돌려줍니다. |
| [dbt 단위 테스트](https://docs.getdbt.com/docs/build/unit-tests) | 운영에 전체 모델을 만들기 전에, SQL 모델의 논리를 적은 수의 고정된 입력으로 확인합니다. |
| [Great Expectations](https://docs.greatexpectations.io/docs/core/introduction/) | 데이터를 검증하는 작업 흐름을 만드는 Python 라이브러리입니다. |
| [Soda](https://docs.soda.io/) | 데이터 품질 문제를 찾습니다. 대상 데이터를 원본 하나 이상과 비교할 수 있습니다. |
| [pgTAP](https://pgtap.org/) | SQL 스크립트로 단위 테스트를 쓰는 데 필요한 데이터베이스 함수 모음입니다. |
| [Cube evals](https://docs.cube.dev/admin/ai/evals)(미리 보기) | 정답을 아는 질문으로 AI 에이전트를 시험합니다. 에이전트의 질의와 정답 질의를 실행해 결과를 비교합니다. |

이 도구들은 데이터의 행, SQL 모델, AI 에이전트의 답을 봅니다. semantic-crosscheck는 사람이 쓴 SQL과 같은 질문을 Cube 모델에 합니다. 조건 값, 묶는 기준, 함께 묻는 지표를 바꾸어 가며 비교하고, 일부러 망가뜨린 모델로 검사 자체도 시험합니다.

더 적은 것으로 충분할 때도 있습니다.

- 데이터가 규칙을 지키는지만 알고 싶으면 위와 같은 데이터 검사 도구를 씁니다.
- 숫자가 몇 개뿐이고 아무도 조건이나 묶는 기준을 바꾸어 보지 않으면, SQL과 Cube 질의를 한 번씩 실행해 비교하는 짧은 스크립트로 충분합니다.

<a id="layers"></a>
## 네 계층의 역할

| 계층 | 역할 | 구현 | 단계 |
|---|---|---|---|
| **PostgreSQL** | 부품 대장과 조립 관계를 보관하고, 어떤 하위 부품이 얼마나 필요한지 계산합니다. | PostgreSQL 17, `WITH RECURSIVE`, `CYCLE`, `MERGE ... RETURNING merge_action()` | `build` |
| **SHACL** | 대장에 적힌 값이 정한 형식과 규칙을 지켰는지 점검합니다. | SQL 위반 뷰와 pySHACL이 찾은 위반 대상의 키를 비교 | `build`, `reason` |
| **OWL · HermiT** | 부품의 종류, 관계, 분류와 양립할 수 없는 조건을 정의하고 추론합니다. | OWL 2 클래스와 공리. 추론기 HermiT를 owlready2로 실행 | `reason` |
| **Cube Core** | 같은 지표·조인·필터 기준으로 업무 질문에 답하도록 조회 모델을 제공합니다. | Cube 데이터 모델, 이 컴퓨터(127.0.0.1)의 로컬 어댑터 | `cube`, `verify` |

**온톨로지**는 개념, 관계, 분류의 의미를 설명합니다. **시맨틱 레이어**는 조회할 지표와 계산 기준을 설명합니다. 이 도구는 지원하는 모델을 생성하고 둘 사이의 일치를 검사합니다. 온톨로지 설계, 원본 데이터 자동 정정, BI 화면 제공은 별도의 작업입니다.

<a id="terms"></a>
## 처음 보는 약어와 용어

| 용어 | 뜻 | 여기서 쓰는 방식 |
|---|---|---|
| gold SQL | 직접 작성한 기준 SQL | 생성 모델과 별개로 계산한 비교 기준 |
| BOM | Bill of Materials · 자재 명세서 | 가상 데모의 제품·하위 부품 구성 관계 |
| 계층 폐포 | 직접·간접 관계를 모두 펼친 결과 | 조상·자손 관계, 경로 수, 경로별 소요 수량의 합 |
| 근거 | 통과를 뒷받침하는 비교 상대 | 사람이 쓴 것, 다시 계산한 것, 생성한 것 등으로 나누어 셈 |
| 변이 | 일부러 한 곳을 망가뜨린 모델 | 검사가 그 변화를 알아채는지 확인(V4) |
| 층 | 조건 값을 종류나 범위로 나눈 묶음. 설정에서는 `strata` | 층마다 값을 골라 비교를 되풀이(V2) |
| CTE | Common Table Expression · 공통 테이블 표현식 | 재귀 CTE로 계층 관계를 조회하고 순환을 검출 |
| RDF | Resource Description Framework · 자원 기술 프레임워크 | 주어·관계·목적어 형태로 검증용 데이터를 표현 |
| OWL | Web Ontology Language · 웹 온톨로지 언어 | 개념·관계·공리를 표현하고 HermiT로 추론 |
| SHACL | Shapes Constraint Language · RDF 데이터 제약 언어 | 생성한 shapes로 데이터를 검증하고 SQL과 비교 |

<a id="verification"></a>
## V1–V5가 비교하는 것

| 검사 | 질문 | 비교 방식 |
|---|---|---|
| **V1 · 엄격 비교** | Cube와 기준 SQL이 같은 행을 반환하는가? | Cube 멤버 타입에 맞춰 모든 비교 열과 행을 대조합니다. |
| **V2 · 층별 비교** | 특정 종류나 범위에서만 어긋나지는 않는가? | 조건 값을 층으로 나누고 층마다 값을 골라 비교합니다. 다시 실행하면 같은 값을 고릅니다. |
| **V3 · 질의 모양** | 합계, 그룹 합, 지표 조합과 원본 계층의 폐포가 맞는가? | 지표의 합계는 SQL로 계산한 값과 비교합니다. 분류별 합을 더한 값은 전체 합과 비교합니다(가산성). 두 지표를 함께 조회한 값은 따로 조회한 값과 비교합니다(지표 쌍). 폐포는 독립 Python 계산으로 검산합니다. |
| **V4 · 변이 검사** | 모델을 일부러 망가뜨리면 다시 실행한 검사 항목 하나라도 실패하는가? | 망가뜨린 모델에 gold 항목(V1·V2)과 V3 항목을 다시 실행합니다. 처음 실패한 항목의 종류를 `detection`으로 기록합니다. 통과는 그 항목이 실패했다는 뜻입니다. gold 질의가 변화를 검출한 것은 `detection = authored`일 때뿐입니다. 이 데이터에서 답이 달라지지 않는 변이는 검사하지 않고 `NOT PROVEN` 줄에 적습니다. |
| **V5 · OWL 대조** | 추론한 관계와 분류가 SQL과 같은가? | HermiT가 추론한 전이 폐포와 정의 클래스를 SQL과 비교합니다. `reason` 단계가 실행합니다. |

V1–V5만으로 검사가 모두 끝나는 것은 아닙니다. SHACL과 SQL의 위반 대상 비교, OWL 일관성, 생성 모델과 권한 검사도 함께 수행합니다.

<a id="bom-quantity"></a>
## BOM 소요 수량을 계산하는 원리

같은 부품에 도달하는 경로가 여러 개면, 각 경로에서 사용 수량을 곱한 뒤 모두 더합니다. 하위 부품 하나를 여러 상위 부품이 함께 쓰는 구조에서도 경로를 빠뜨리지 않아야 합니다.

$$
Q(a,d)=\sum_{p\in\mathrm{Paths}(a,d)}\prod_{e\in p}q_e
$$

`a`는 상위 부품, `d`는 하위 부품, `q_e`는 관계에 적힌 사용 수량입니다. 구현은 모든 경로를 나열하지 않고 레벨별로 경로 수와 수량을 누적합니다. 자세한 계약은 [설계 문서](design.md)에 있습니다.

V3의 검산 `v3:closure_oracle:<h>`는 이 값을 다른 코드로 다시 계산합니다. 원본 연결과 저장된 폐포를 같은 읽기 전용 스냅샷에서 읽습니다. 그리고 소요 수량, 경로 수, 최단·최장 깊이를 대조합니다.

- 같은 두 부품 사이에 BOM 줄이 여러 개면 수량을 합친 연결 하나로 봅니다. 그래서 경로 수는 중복된 줄을 세지 않습니다.
- 순환이 있거나 설정한 최대 깊이를 넘으면 실패입니다.
- 순환을 보고만 하는 설정(`on_cycle = "report"`)에서는 순환 안의 연결을 지운 뒤 비교합니다. 지운 연결 수는 `not_proven`에 밝힙니다.
- 지원하지 않는 자료형이나 [크기의 한도](limits.md#size-limits)를 넘은 데이터는 `not_run`입니다.

<a id="more-documents"></a>
## 주제별 문서

| 확인하려는 내용 | 관련 문서 |
|---|---|
| 계층 간 불일치와 출처 | [불일치 판별](disagreement-triage.md)(어떤 단계도 쓰지 않는 Python 라이브러리) · [인식론 감사·모집단 범위](epistemic-audit.md) · [출처 범위 예제](provenance-fixtures.md) |
| 온톨로지와 데이터 제약 | [SHACL 엔진](shacl-engines.md) · [Ontop](ontop.md) · [ELK 라우팅](elk.md) · [OOPS! 검사](oops.md) · [owlrl RL 오라클](owlrl.md) · [RDFUnit 최소 개수](rdfunit.md) |
| 지식의 변경 이력 | [`spec_source` 묶기](knowledge-sources.md) · [OKF 메타데이터](okf.md) · [지식 변화 평가](knowledge-evolution.md) |
| 변이와 집계 검산 | [변이 관측표](mutation-matrix.md) · [변이 재생 범위](mutation-coverage.md) · [조인·집계 정답 사례](join-aggregate-fixtures.md) · [TLP 축소](tlp.md) |
| 업무 규칙과 계약 | [데이터 규칙](data-rules.md) · [명세 잠금과 신뢰 게이트](trust-gates.md) · [계약 보고 근거](contract-report.md) · [SQL 구조 진단](sql-structure.md) · [경계 스키마](boundary-schema.md) · [업무 정의 사전 점검](semantic-preflight.md) |
