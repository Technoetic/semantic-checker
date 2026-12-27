# 무엇을 왜 비교하나

<a id="overview"></a>
## 한눈에 보기

부품·BOM·주문·재고를 SQL, 데이터 규칙, 온톨로지, 시맨틱 레이어로 표현하면 같은 업무를 여러 언어로 설명하게 됩니다. **각 계층이 따로 통과해도, 서로 같은 답을 낸다는 보장은 없습니다.** 설정 하나에서 네 계층을 만들고 원본 DB와 독립 `gold SQL`을 대조해 `report`로 판정합니다.

| 한눈에 보는 구성 | 내용 |
|---|---|
| **입력** | `crosscheck.toml` + 원본 테이블 + 독립적으로 작성한 gold SQL |
| **생성** | PostgreSQL 계층 폐포·SQL 뷰, SHACL shapes, OWL 온톨로지, Cube 모델 |
| **실행** | CLI `sxc.py` · Claude Code `/xc-*` · Codex · Antigravity CLI 플러그인 |
| **출력** | 검사 ID·건수·상태·수정할 설정 항목·검증하지 못한 범위 |
| **수정 지점** | 생성된 SQL·YAML 대신 `crosscheck.toml`을 수정하고 다시 실행 |

**계층이 일치하면 무엇을 알 수 있는가.** 네 계층은 모두 `crosscheck.toml` 하나에서 생성합니다. 그래서 계층끼리의 일치(SQL 위반 뷰와 SHACL, SQL 폐포·분류와 OWL 추론)는 같은 설정을 서로 다른 생성기와 엔진이 이 데이터에서 같게 해석했다는 것을 보여 줄 뿐, 설정이 옳다는 근거는 아닙니다. 독립 근거는 사람이 독립적으로 작성한 gold SQL, 업무 명세에서 옮겨 쓴 기대 행(`expect` 단계가 읽는 `[[gold.expect]]`의 `authored` 사례), 그리고 생성한 폐포 SQL을 쓰지 않고 원본 연결에서 다시 계산하는 Python 폐포 검산(`v3:closure_oracle:<h>`)입니다. 이미 가지고 있는 Cube 모델·OWL 온톨로지·SHACL shapes 파일은 검증 파이프라인의 입력이 아니며, `build`·`reason`·`cube`·`verify`가 검사하는 모델은 이 설정에서 생성한 것입니다. 생성한 Cube 모델은 비교하려고 만드는 것이라 조인과 설명이 적고, 업무에서 쓰는 Cube 모델을 대신하지 않습니다.

0.23.0부터 `report`는 모든 검사를 근거의 종류(사람이 쓴 gold SQL인 `authored`, 독립 재계산인 `recomputed`, 생성 계층끼리의 `generated`, 한쪽뿐인 `structural`, 변이 검사인 `mutation`)별로 세어 `report.md`의 `## Evidence` 절과 콘솔의 `EVIDENCE` 줄에 보여 주므로, 통과한 검사 중 생성 계층끼리의 일치가 얼마인지 따로 읽을 수 있습니다. 읽는 법은 [근거의 종류 읽기](reference/results.md#evidence-kinds)에, 통과가 증명하지 못하는 범위는 [검증 한계](limits.md)에 있습니다.

<a id="why-cross-layer-verification"></a>
## 왜 교차 검증인가

대시보드의 필터, SQL 보고서의 조인, SHACL의 데이터 규칙, OWL의 관계 정의가 조금씩 어긋날 수 있습니다. 조인 때문에 건수가 늘거나, NULL 처리 방식이 다르거나, 계층을 특정 깊이에서 잘라 버려도 각 계층의 자체 테스트는 통과할 수 있습니다.

semantic-crosscheck는 같은 질문의 **서로 다른 표현을 비교**합니다. 불일치가 나오면 데이터·모델·기준 질의를 점검하고, 검사에 표시된 `config_ref`를 따라 설정을 고칩니다. 공통 설정이나 gold SQL 자체의 오류까지 자동으로 증명하는 것은 아니므로, 기준 질의를 별도로 작성하는 일이 중요합니다. `expect`는 업무 명세에서 쓴 기대 행과 gold SQL·Cube를 작은 fixture에서 함께 비교해, 두 쪽이 공유하는 실수의 일부를 잡습니다.

<a id="layers"></a>
## 네 계층의 역할

| 계층 | 역할 | 구현 · 검사 단계 |
|---|---|---|
| **PostgreSQL** | 부품 대장과 조립 관계를 보관하고, 어떤 하위 부품이 얼마나 필요한지 계산 | PostgreSQL 17, `WITH RECURSIVE`, `CYCLE`, `MERGE ... RETURNING merge_action()` · `build` |
| **SHACL** | 대장에 적힌 값이 정한 형식과 규칙을 지켰는지 점검 | SQL 위반 뷰 ↔ pySHACL의 위반 대상 키 · `build`, `reason` |
| **OWL · HermiT** | 부품의 종류·관계·분류와 양립할 수 없는 조건을 정의하고 추론 | OWL 2 클래스·공리, owlready2를 통한 HermiT · `reason` |
| **Cube Core** | 같은 지표·조인·필터 기준으로 업무 질문에 답하도록 조회 모델을 제공 | Cube 데이터 모델, 127.0.0.1의 로컬 어댑터 · `cube`, `verify` |

**온톨로지**는 개념·관계·분류의 의미를 설명하고, **시맨틱 레이어**는 조회할 지표와 계산 기준을 설명합니다. 이 도구는 지원하는 모델을 생성하고 둘 사이의 일치를 검사합니다. 온톨로지 설계, 원본 데이터 자동 정정, BI 화면 제공은 별도의 작업입니다.

<a id="terms"></a>
## 처음 보는 약어와 용어

| 용어 | 풀네임 · 뜻 | 여기서 쓰는 방식 |
|---|---|---|
| CTE | Common Table Expression · 공통 테이블 표현식 | 재귀 CTE로 계층 관계를 조회하고 순환을 검출 |
| RDF | Resource Description Framework · 자원 기술 프레임워크 | 주어·관계·목적어 형태로 검증용 데이터를 표현 |
| OWL | Web Ontology Language · 웹 온톨로지 언어 | 개념·관계·공리를 표현하고 HermiT로 추론 |
| SHACL | Shapes Constraint Language · RDF 데이터 제약 언어 | 생성한 shapes로 데이터를 검증하고 SQL과 비교 |
| BOM | Bill of Materials · 자재 명세서 | 가상 데모의 제품·하위 부품 구성 관계 |
| gold SQL | 직접 작성한 기준 SQL | 생성 모델과 별개로 계산한 비교 기준 |
| 계층 폐포 | 직접·간접 관계를 모두 펼친 결과 | 조상·자손 관계, 경로 수, 경로별 소요 수량의 합 |

<a id="verification"></a>
## V1–V5가 비교하는 것

| 검사 | 질문 | 비교 방식 |
|---|---|---|
| **V1 · 엄격 비교** | Cube와 기준 SQL이 같은 행을 반환하는가? | Cube 멤버 타입에 맞춰 모든 비교 열과 행을 대조 |
| **V2 · 층별 비교** | 특정 종류·범위에서만 어긋나지는 않는가? | 재현 가능한 층별 파라미터 순회 |
| **V3 · 질의 모양** | 합계·그룹 합·지표 조합과 원본 계층의 폐포가 맞는가? | 합계·가산성·지표 쌍 검사와 독립 Python 폐포 검산 |
| **V4 · 변이 검사** | 모델을 일부러 망가뜨리면 다시 실행한 검사 항목 하나라도 실패하는가? | 변형한 모델에 gold 항목(V1·V2)과 V3 항목을 다시 실행하고, 처음 실패한 항목의 종류를 `detection`으로 기록. 통과는 그 항목이 실패했다는 뜻이며, gold 질의가 변화를 검출한 것은 `detection = authored`일 때뿐 |
| **V5 · OWL 대조** | 추론한 관계·분류가 SQL과 같은가? | HermiT의 전이 폐포·정의 클래스 ↔ SQL · `reason` 단계 |

SHACL과 SQL의 위반 대상 비교, OWL 일관성, 생성 모델·권한 검사도 함께 수행합니다. V1–V5만으로 검사가 모두 끝나는 것은 아닙니다.

<a id="bom-quantity"></a>
## BOM 소요 수량을 계산하는 원리

같은 부품에 도달하는 경로가 여러 개면, 각 경로에서 사용 수량을 곱한 뒤 모두 더합니다. 공유 하위 부품이 있는 DAG에서도 경로를 빠뜨리지 않아야 합니다.

$$
Q(a,d)=\sum_{p\in\mathrm{Paths}(a,d)}\prod_{e\in p}q_e
$$

`a`는 상위 부품, `d`는 하위 부품, `q_e`는 관계에 적힌 사용 수량입니다. 구현은 모든 경로를 나열하지 않고 레벨별로 경로 수와 수량을 누적합니다. 자세한 계약은 [설계 문서](design.md)에서 확인합니다.

<a id="more-documents"></a>
## 주제별 문서

| 확인하려는 내용 | 관련 문서 |
|---|---|
| 계층 간 불일치와 출처 | [불일치 판별](disagreement-triage.md) · [인식론 감사·모집단 범위](epistemic-audit.md) · [출처 범위 예제](provenance-fixtures.md) |
| 온톨로지와 데이터 제약 | [SHACL 엔진](shacl-engines.md) · [Ontop](ontop.md) · [ELK 라우팅](elk.md) · [OOPS! 검사](oops.md) · [owlrl RL 오라클](owlrl.md) · [RDFUnit 최소 개수](rdfunit.md) |
| 지식의 변경 이력 | [`spec_source` 묶기](knowledge-sources.md) · [OKF 메타데이터](okf.md) · [지식 변화 평가](knowledge-evolution.md) |
| 변이와 집계 검산 | [변이 관측표](mutation-matrix.md) · [변이 재생 범위](mutation-coverage.md) · [조인·집계 정답 사례](join-aggregate-fixtures.md) · [TLP 축소](tlp.md) |
| 업무 규칙과 계약 | [데이터 규칙](data-rules.md) · [계약 보고 근거](contract-report.md) · [SQL 구조 진단](sql-structure.md) · [경계 스키마](boundary-schema.md) · [업무 정의 사전 점검](semantic-preflight.md) |
