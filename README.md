# semantic-crosscheck

[![Release](https://img.shields.io/badge/Release-v0.67.0-0D9488?style=flat)](docs/releases/v0.67.0.md)
[![CI](https://img.shields.io/github/actions/workflow/status/Technoetic/semantic-crosscheck/tests.yml?branch=main&style=flat&label=CI&logo=github)](https://github.com/Technoetic/semantic-crosscheck/actions/workflows/tests.yml)
[![MIT](https://img.shields.io/badge/License-MIT-8B5CF6?style=flat)](LICENSE)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-17%2B-4169E1?style=flat&logo=postgresql&logoColor=white)](docs/install.md#requirements)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat&logo=python&logoColor=white)](docs/install.md#requirements)
[![Cube](https://img.shields.io/badge/Cube-1.8.47-FF6492?style=flat)](docs/install.md#requirements)

PostgreSQL 17 이상의 부모·자식 계층 데이터(예: BOM)에 대한 SQL 위반 뷰·계층 폐포, SHACL 데이터 규칙, OWL·HermiT 분류, Cube 시맨틱 레이어를 설정 하나(`crosscheck.toml`)에서 생성하고 서로의 결과와 독립 기준 `gold SQL`을 교차 검증합니다.
각 계층이 따로 통과해도 같은 질문에 같은 답을 내는지 검사 ID·건수·종료 코드로 확인하려는 팀과 코딩 에이전트(Claude Code · Codex · Antigravity CLI)를 위한 검증 도구입니다.

<!-- md-viz:start:hero -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/semantic-crosscheck-hero-dark.svg">
  <img src="docs/images/semantic-crosscheck-hero.svg" width="640" alt="semantic-crosscheck가 dirty BOM 데모 4건의 오류와 변형을 4계층으로 교차 검증해 report로 판정하는 예시. sxc_demo dirty 입력 4건을 네 계층으로 교차 검증한 실제 결과. 없는 부품 2건과 순환 1건은 SQL shape와 폐포 검사가 FAIL이고 pySHACL은 위반 2건으로 일치(PASS), 음수 재고 2건은 warning 2건을 보고하고 SQL·SHACL 모두 PASS, 원자재 하위 부품 1건은 OWL HermiT 일관성 실패로 FAIL과 V5 not_run, 위치 공백과 대소문자 변형 3건은 Cube와 gold SQL이 정규화 일치로 PASS하고 V4 변이를 검출한다. 최종 report는 FAIL exit 1이다">
</picture>
<!-- md-viz:end:hero -->

<sub>가상 BOM 데모(`dirty`)의 실제 검출 예시입니다. 검증의 실제 범위와 결과는 [릴리스 근거](docs/evidence.md)에서 확인합니다.</sub>

> [!IMPORTANT]
> **`report`가 최종 판정입니다.** 필요한 검사가 실행되지 않았거나 오래된 결과이면 통과하지 않습니다. `PASS`와 함께 표시되는 `not_proven`도 읽어야 검증 범위를 알 수 있습니다.

<a id="quick-start-with-the-demo"></a>
## 빠른 시작

명령과 기대 출력은 [빠른 시작](docs/quick-start.md)에 있습니다.

<!-- md-viz:start:stages -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/demo-stage-checks-dark.svg">
  <img src="docs/images/demo-stage-checks.svg" width="640" alt="정상 데모 7단계: 검사 105건 중 verify에 48건 집중. 단계별 통과 검사 수 · 괄호는 함께 공시되는 NOT PROVEN (총 20줄). demo: 5건; doctor: 21건 (미증명 1); build: 8건 (미증명 2); reason: 10건 (미증명 6); cube: 7건 (미증명 2); verify: 48건 (미증명 8); report: 6건 (미증명 1)">
</picture>
<!-- md-viz:end:stages -->

<a id="overview"></a>
## 30초 안에 이해하기

부품·BOM·주문·재고를 SQL, 데이터 규칙, 온톨로지, 시맨틱 레이어로 표현하면 같은 업무를 여러 언어로 설명하게 됩니다. **각 계층이 따로 통과해도, 서로 같은 답을 낸다는 보장은 없습니다.** 설정 하나에서 네 계층을 만들고 원본 DB와 독립 `gold SQL`을 대조해 `report`로 판정합니다.

<!-- md-viz:start:layers -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/crosscheck-layers-dark.svg">
  <img src="docs/images/crosscheck-layers.svg" width="640" alt="설정 하나로 네 계층을 만들고 gold SQL과 교차 검증. 원본 DB, crosscheck.toml, gold SQL → 생성·대조하는 네 계층: PG 17+, SHACL, OWL, Cube → report">
</picture>
<!-- md-viz:end:layers -->

계층의 역할, V1–V5와 용어는 [무엇을 왜 비교하나](docs/concepts.md#overview)에 있습니다.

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

<a id="why-cross-layer-verification"></a>
<a id="layers"></a>
<a id="verification"></a>
<a id="requirements"></a>
<a id="install"></a>
<a id="claude-code"></a>
<a id="codex"></a>
<a id="update"></a>
<a id="antigravity"></a>
<a id="plugin-setup"></a>
<a id="environment-variables"></a>
<a id="stages"></a>
<a id="counterexamples-and-freshness"></a>
<a id="reading-results"></a>
<a id="evidence-kinds"></a>
<a id="reading-a-failure"></a>
<a id="check-catalogue"></a>
<a id="security-model"></a>
<a id="troubleshooting"></a>
<a id="standalone-checks"></a>
<a id="limitations-and-not-proven"></a>
<a id="development"></a>
<a id="uninstall"></a>
<a id="optional-diagnostic-contracts"></a>
<a id="offline-business-definition-preflight"></a>
## 문서

| 무엇을 하려는가 | 어디 |
|---|---|
| 설치하기 | [설치](docs/install.md) · [실행 환경](docs/install.md#requirements) · [Claude Code](docs/install.md#claude-code) · [Codex](docs/install.md#codex) · [Antigravity CLI](docs/install.md#antigravity) |
| 설치한 뒤 준비하기 | [설치 후 준비](docs/install.md#plugin-setup) · [환경 변수](docs/install.md#environment-variables) |
| 새 버전으로 바꾸기, 제거하기 | [새 버전으로 바꾸기](docs/install.md#update) · [제거](docs/install.md#uninstall) |
| 이미 있는 Cube 모델 검사하기 | [check-model](docs/check-model.md) |
| 가상 데이터로 끝까지 실행해 보기 | [빠른 시작](docs/quick-start.md) |
| 무엇을 왜 비교하는지 알기 | [왜 교차 검증인가](docs/concepts.md#why-cross-layer-verification) · [네 계층](docs/concepts.md#layers) · [V1–V5](docs/concepts.md#verification) |
| 결과 읽기 | [결과 읽기](docs/reference/results.md) · [근거의 종류](docs/reference/results.md#evidence-kinds) · [실패한 실행](docs/reference/results.md#reading-a-failure) · [검사 ID 목록](docs/reference/check-ids.md) |
| 통과가 증명하지 못하는 것 알기 | [검증 한계](docs/limits.md) |
| 단계와 옵션, 종료 코드 찾기 | [단계·옵션·종료 코드](docs/reference/cli.md) · [선택 진단](docs/reference/cli.md#optional-diagnostic-contracts) · [업무 정의 사전 점검](docs/reference/cli.md#offline-business-definition-preflight) |
| 합성 반례로 두 SQL 비교하기, 데이터 버전 묶기 | [합성 반례와 데이터 버전 추적](docs/data-versions.md) |
| 오류 해결하기 | [문제 해결](docs/troubleshooting.md) |
| 보안 경계 확인하기 | [보안 모델](docs/security-model.md) · [보안 정책](SECURITY.md) |
| 릴리스 파일 검증하기, 개발하기 | [검증 근거와 개발](docs/evidence.md) · [CONTRIBUTING.md](CONTRIBUTING.md) |
| 설계 확인하기 | [설계 문서](docs/design.md) |

<a id="license"></a>
## 라이선스

**MIT** · [LICENSE](LICENSE). 런타임 의존성을 저장소에 포함하지 않으며 의존성 라이선스는 [THIRD_PARTY.md](THIRD_PARTY.md)에 정리했습니다.

<a id="recent-changes"></a>
## 최근 변경

**[v0.67.0 릴리스 노트](docs/releases/v0.67.0.md)** · [전체 변경 이력](CHANGELOG.md)

v0.67.0은 외부 검토에서 찾은 거짓 통과를 막은 릴리스입니다. 통과는 검사한 데이터베이스·원본 행·생성물에 묶이고, 그 뒤에 달라진 것은 `report`가 이유와 함께 통과로 세지 않습니다([통과한 뒤에 바뀐 것](docs/reference/results.md#changed-after-the-check)). 빈 테이블이나 값이 없는 지표처럼 아무것도 비교하지 않은 실행도 통과가 아닙니다. `build`는 자기가 만든 테이블·뷰만 바꾸고, gold 비교가 어긋나면 먼저 볼 `crosscheck.toml` 항목을 알려 줍니다. **v0.66.0 이하에서 올리면** 첫 `build`가 한 번 멈추고 지울 옛 객체의 `DROP` 문장을 보여 주며, `cube-install`을 다시 실행해야 합니다. 바뀐 판정과 대응은 릴리스 노트의 표에 있습니다.

<details>
<summary>v0.63.0~v0.66.0 주요 변경 사항 펼치기</summary>

v0.66.0에서는 [SSSOM 매핑 감사](commands/xc-sssom.md)가 메타데이터·출처 버전·긍정/부정 관계를 보존하고 판정 불가 입력의 내보내기를 거부합니다. [매핑 근거 감사](commands/xc-mapping-evidence.md)는 네임스페이스와 버전 범위에서 동일성을 검토하고, 모호·부재·미실행·공통 출처를 구분하며 선언된 대상의 검증 커버리지와 실제 관측 일치를 별도로 집계합니다. 두 진단 모두 기본 판정에는 포함되지 않으며, 실제 온톨로지의 정확성은 증명하지 않습니다.

같은 재고 열을 쓰는 보유분과 위탁분 지표를 각각 내보냅니다. 데모에서 [ODCS](commands/xc-odcs.md)는 지표 4개와 숫자 규칙 2개를 보존하며, v0.63.0부터 [Apache Ossie (OSI)](commands/xc-ossie.md)도 데이터셋·관계·지표와 명시적 손실 공시(`loss_disclosure`)를 표준 라이브러리만으로 내보냅니다. 필터 값과 사용자 SQL을 생략했다는 사실은 검사 결과에서 확인할 수 있습니다. 모든 선언을 온전히 표현할 수 있어야 하는 경우 `--require-full-coverage`를 사용합니다. v0.64.0부터 [오라클 실행 기록](commands/xc-oracle-ledger.md)은 재시도 체인과 품질 게이트 판정을 기록하고 엔진 실패를 findings·거부와 분리하며, `doctor --maturity`는 단계 성숙도(stable/beta/experimental) 레지스트리를 보고합니다. v0.65.0부터 [SHACL 1.2 선언 감사](commands/xc-shacl12-profile.md)(실험, Working Draft 규율이며 적합성 주장이 아님)와 [SSSOM provenance 감사](commands/xc-sssom.md)(실험)가 추가되고, Cube 핀은 1.8.47로 올라가며 macOS Intel native 모듈은 더 이상 고정되지 않습니다(Cube가 1.8.42에서 Intel 빌드를 제거).

[자체 감사](commands/xc-self-audit.md)는 전후 비교(`--fail-on-coverage-loss`)와 함께 4×3 계층화 변조·청정 입력 FPR(`--stratified-falsify`), SQL 반증 포화·비공백 분기 커버리지·정렬/집합 분류(`--refutation-audit`), DDL 진화 등가(`--ddl-equivalence`), BioQ/AstroQ 오프라인 인식론 계약(`--epistemic-contracts`)을 지원합니다. [RDF 그래프 비교](commands/xc-morph-kgc.md)의 `--rdf-isomorphic` 옵션은 익명 노드의 이름이 달라도 같은 그래프인지 확인합니다. [검증 자료](docs/evidence.md)에서 실행 기록과 체크섬을 확인할 수 있습니다.

</details>
