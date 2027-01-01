# Semantic Checker

한국어 | [English](README.en.md)

같은 지표를 정의한 SQL 보고서와 Cube 모델이 실제 데이터에서 같은 답을 내는지 검사합니다.

[![Release](https://img.shields.io/badge/Release-v0.69.0-0D9488?style=flat)](docs/releases/v0.69.0.md)
[![CI](https://img.shields.io/github/actions/workflow/status/Technoetic/semantic-checker/tests.yml?branch=main&style=flat&label=CI&logo=github)](https://github.com/Technoetic/semantic-checker/actions/workflows/tests.yml)
[![MIT](https://img.shields.io/badge/License-MIT-8B5CF6?style=flat)](LICENSE)

<!-- md-viz:start:hero -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/semantic-crosscheck-hero-dark.svg">
  <img src="docs/images/semantic-crosscheck-hero.svg" width="640" alt="Semantic Checker가 dirty BOM 데모 4건의 오류와 변형을 4계층으로 교차 검증해 report로 판정하는 예시. sxc_demo dirty 입력 4건을 네 계층으로 교차 검증한 실제 결과. 없는 부품 2건과 순환 1건은 SQL shape와 폐포 검사가 FAIL이고 pySHACL은 위반 2건으로 일치(PASS), 음수 재고 2건은 warning 2건을 보고하고 SQL·SHACL 모두 PASS, 원자재 하위 부품 1건은 OWL HermiT 일관성 실패로 FAIL과 V5 not_run, 위치 공백과 대소문자 변형 3건은 Cube와 gold SQL이 정규화 일치로 PASS하고 V4 변이를 검출한다. 최종 report는 FAIL exit 1이다">
</picture>
<!-- md-viz:end:hero -->

<sub>가상 데이터에 일부러 오류를 넣고 검사한 결과입니다.</sub>

Cube는 지표·조인·필터를 한곳에 정의해 두고 업무 질문에 같은 기준으로 답하게 하는 조회 모델(시맨틱 레이어)입니다. 비교 기준은 사람이 따로 쓴 SQL입니다. 이 문서에서는 그 SQL을 **gold SQL**이라고 부릅니다.

<a id="semantic-crosscheck"></a>
## 맞는 곳과 맞지 않는 곳

**맞는 곳**

- 이미 쓰는 Cube 모델의 숫자가 보고서 SQL과 같은지 확인할 때
- 지표와 데이터 규칙을 설정 파일 하나에 적고 여러 엔진의 답을 견줄 때. 자재 명세서(BOM)처럼 부모·자식 관계가 있는 데이터도 됩니다.
- 사람, 코딩 에이전트, CI가 결과를 검사 이름·건수·종료 코드로 받아야 할 때

**맞지 않는 곳**

- 데이터가 PostgreSQL이 아닌 데이터베이스에 있을 때
- dbt 모델, Cube가 아닌 시맨틱 레이어, 직접 쓴 온톨로지(OWL·SHACL 파일)를 검사하려 할 때. 이런 파일은 읽지 않습니다.
- 계산이 업무 규칙에 맞는다는 증명이 필요할 때. SQL과 모델에 같은 실수가 있으면 둘은 일치합니다.

dbt 테스트나 Soda 같은 도구와 다른 점, 더 간단한 방법으로 충분한 때는 [데이터 검사 도구와 다른 점](docs/concepts.md#data-tests)에 있습니다.

<a id="install"></a>
<a id="claude-code"></a>
<a id="codex"></a>
<a id="antigravity"></a>
## 설치하고 첫 명령

저장소 이름은 **Semantic Checker**로 바뀌었습니다. 기존 플러그인 ID `semantic-crosscheck`와 `/xc-*` 명령은 그대로 사용합니다.

Claude Code에 두 줄을 차례로 입력하고 Claude Code를 다시 시작합니다.

```text
/plugin marketplace add Technoetic/semantic-checker
/plugin install semantic-crosscheck@semantic-crosscheck
```

그다음 `/semantic-crosscheck:xc-doctor`를 입력합니다. 무엇이 준비되지 않았는지 검사하는 명령입니다. 설정 파일이 없어도 실행됩니다. `FAIL`이면 Python, 데이터베이스 연결, PostgreSQL 가운데 준비되지 않은 것이 있습니다. 마지막 `next:` 줄이 할 일을 알려 줍니다. 일부 단계만 쓰는 Java와 Cube는 없어도 `PASS`이고, `NOT PROVEN … is not ready` 줄에 준비하는 방법이 나옵니다. `--require core,reason,cube`를 붙이면 이것도 `FAIL`이 됩니다.

- Codex는 `codex plugin` 명령 두 개로 설치합니다. → [Codex](docs/install.md#codex)
- Antigravity CLI는 `agy plugin install` 명령 하나로 설치합니다. → [Antigravity CLI](docs/install.md#antigravity)

버전을 고정하는 방법은 [Claude Code](docs/install.md#claude-code)에, Python 패키지와 나머지 준비는 [설치](docs/install.md)에 있습니다.

## 두 가지 시작

아래 명령은 `git clone https://github.com/Technoetic/semantic-checker`로 복제한 폴더에서 실행합니다. 플러그인에서는 `python …/sxc.py check-model` 대신 `/semantic-crosscheck:xc-check-model`에 같은 옵션을 붙입니다. `cube-install`은 `/semantic-crosscheck:xc-install`입니다.

### Cube 모델이 이미 있을 때

`check-model`은 모델과 gold SQL을 같은 데이터베이스에서 실행해 값을 비교합니다. 데이터베이스와 모델은 바꾸지 않습니다. 모델의 JavaScript가 이 컴퓨터에서 실행되므로 믿는 모델만 검사합니다.

Python과 Node.js가 먼저 있어야 합니다. 버전은 [필요한 것](#requirements)에 있습니다. 그다음 세 가지를 준비합니다.

1. 모델 폴더와 gold SQL 폴더. gold SQL은 파일 하나에 `SELECT` 하나를 쓰고, 바뀌는 조건 값은 `:year`처럼 이름으로 적습니다.
2. 데이터를 읽기만 할 수 있는 데이터베이스 역할. 접속 문자열은 환경 변수 `SXC_PG_DSN`에, 암호는 `PGPASSWORD`에 넣습니다.
3. Cube 실행 프로그램. `cube-install`을 한 번 실행하면 설치되고, 약 355 MB를 씁니다.

```bash
python -m pip install -r requirements/core.txt
python skills/semantic-crosscheck/scripts/sxc.py cube-install
export SXC_PG_DSN=postgresql://reader@localhost:5432/mydb      # PowerShell: $env:SXC_PG_DSN = "..."
python skills/semantic-crosscheck/scripts/sxc.py check-model --model model --gold reports --init
python skills/semantic-crosscheck/scripts/sxc.py check-model
```

`model`과 `reports`는 내 폴더로 바꿉니다. `--init`은 `cube-check.toml`의 초안을 만듭니다. 아직 비교한 것이 없으므로 `NOT_RUN`으로 끝납니다. 초안은 이름만 보고 만든 것이니 한 줄씩 확인합니다. `skip`이 적힌 항목은 비교하지 않습니다. 적힌 이유를 보고 채운 뒤 그 줄을 지웁니다. 마지막 명령이 비교합니다.

`cube-check.toml`은 SQL의 열과 모델의 지표·차원을 잇는 파일입니다. 저장소에 든 [예제](examples/check-model/README.md)의 파일은 이렇습니다.

```toml
version = 1

[model]
path = "model"
gold = "reports"
null_is_zero = true         # a part without stock: the SQL says 0, Cube says NULL

# :part_class is the whole value of a filter: its values come from the model and from the gold SQL
[gold.01_on_hand_by_part]
map = { part_id = "part_overview.part_id", on_hand = "part_overview.on_hand" }
filter = { "part_overview.part_class" = ":part_class" }

[gold.02_firm_open_by_month]
map = { month = "orders.due_date.month", firm_open = "orders.firm_open", parts = "orders.ordered_parts" }
dates = { "orders.due_date" = [":year-01-01", ":year-12-31"] }
cases = [{ year = 2026 }]
```

이 예제의 모델에서 재고 지표의 필터 `IN ('MAIN', 'SUB')`를 `IN ('MAIN')`으로 잘못 고치면 결과는 이렇습니다. 확인하지 못한 것을 알려 주는 `NOT PROVEN` 줄은 뺐습니다.

```text
[sxc check-model] FAIL  checks: 11 pass, 1 fail, 0 error, 0 not_run  -> .../examples/check-model/.sxc/check-model/result.json
FAIL gold:01_on_hand_by_part  cases=4 failed=4 rows=2000
  on_hand <- part_overview.on_hand -> stock.on_hand (parts.yml:45): 425 of 2000 rows differ, Cube is lower in all of them
  looks like: the measure leaves rows out (compare its filter and the joins of the query with the gold SQL)
  joins in this query: parts.stock
  also used in this query: filter part_overview.part_class (parts.yml:20)
next: gold:01_on_hand_by_part: compare the definition of part_overview.on_hand with 01_on_hand_by_part.sql, then the other members that this query uses; one of the two is wrong
```

| 보이는 것 | 뜻 |
|---|---|
| 첫 줄 | 검사 12개 가운데 1개가 실패했습니다. 종료 코드는 1입니다. |
| `on_hand <- … (parts.yml:45)` | 값이 다른 열, 그 열과 이어진 지표, 지표를 정의한 파일과 줄입니다. |
| `looks like` | 차이의 모양으로 짐작한 원인입니다. 확인된 사실이 아닙니다. |
| `next` | 다음에 볼 곳입니다. SQL과 모델 가운데 어느 쪽이 틀렸는지는 사람이 정합니다. |

파일에 쓸 수 있는 나머지 항목과 검사 목록은 [check-model](docs/check-model.md)에 있습니다. 예제를 직접 실행하려면 [빠른 시작](docs/quick-start.md)의 1단계와 2단계, 그리고 아래의 `demo` 명령까지 마친 뒤 `check-model --config examples/check-model/cube-check.toml`을 실행합니다.

<a id="quick-start-with-the-demo"></a>
### 처음부터 만들 때

설정 파일 `crosscheck.toml` 하나에 테이블, 지표, 데이터 규칙을 적습니다. 부모·자식 관계는 있을 때만 적습니다. gold SQL은 따로 씁니다. 이 도구는 설정 파일로 Cube 모델과 나머지 비교 대상을 만들고 서로 비교합니다. 만든 Cube 모델은 비교용이라 조인과 설명이 적습니다. 업무에서 쓰는 모델을 대신하지 않습니다.

저장소에 든 가상 BOM 데이터로 먼저 해 봅니다. [빠른 시작](docs/quick-start.md)의 1단계와 2단계에서 Python 패키지, 버려도 되는 데이터베이스, 역할 두 개, Cube를 준비합니다. 역할은 PostgreSQL의 superuser로 만드는 것이 가장 간단합니다. superuser가 아니면 [docs/setup-roles.sql](docs/setup-roles.sql)의 첫머리에 적힌 권한이 필요합니다. 그다음 일곱 명령을 차례로 실행합니다. 일곱 명령이 끝나기까지 1분쯤 걸립니다(가상 코어 4개인 GitHub 리눅스 실행기에서 56초).

```bash
python skills/semantic-crosscheck/scripts/sxc.py demo --config demo/crosscheck.toml --variant clean
python skills/semantic-crosscheck/scripts/sxc.py doctor --config demo/crosscheck.toml --require core,reason,cube
python skills/semantic-crosscheck/scripts/sxc.py build --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py reason --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py cube --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py verify --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py report --config demo/crosscheck.toml
```

일곱 명령의 종료 코드는 모두 0입니다. 마지막 `report`가 최종 판정입니다. 필요한 검사가 실행되지 않았거나 결과가 오래되었으면 `report`는 통과하지 않습니다.

<!-- md-viz:start:stages -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/demo-stage-checks-dark.svg">
  <img src="docs/images/demo-stage-checks.svg" width="640" alt="정상 데모 7단계: 검사 105건 중 verify에 48건 집중. 단계별 통과 검사 수 · 괄호는 함께 공시되는 NOT PROVEN (총 23줄). demo: 5건; doctor: 21건 (미증명 1); build: 8건 (미증명 2); reason: 10건 (미증명 6); cube: 7건 (미증명 3); verify: 48건 (미증명 10); report: 6건 (미증명 1)">
</picture>
<!-- md-viz:end:stages -->

<sub>괄호 안의 숫자는 `NOT PROVEN` 줄의 수입니다.</sub>

기대 출력, 걸리는 시간, 오류를 넣은 데이터로 하는 실행, 내 데이터로 바꾸는 방법은 [빠른 시작](docs/quick-start.md)에 있습니다.

<a id="overview"></a>
<a id="why-cross-layer-verification"></a>
<a id="layers"></a>
## 만들어지는 네 계층

처음부터 만들 때는 설정 파일 하나에서 네 계층이 나옵니다.

- **PostgreSQL**: 부모·자식 관계를 끝까지 펼친 표(폐포)와, 규칙을 어긴 행을 보여 주는 뷰
- **SHACL**: 데이터 규칙을 적는 표준 언어. 같은 규칙을 다른 엔진으로 한 번 더 검사합니다.
- **OWL**: 개념과 분류를 적는 온톨로지 언어. 적힌 관계에서 새 관계를 추론합니다.
- **Cube**: 지표와 조인을 적은 조회 모델

<!-- md-viz:start:layers -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/crosscheck-layers-dark.svg">
  <img src="docs/images/crosscheck-layers.svg" width="640" alt="설정 하나로 네 계층을 만들고 gold SQL과 교차 검증. 원본 DB, crosscheck.toml, gold SQL → 생성·대조하는 네 계층: PG 17+, SHACL, OWL, Cube → report">
</picture>
<!-- md-viz:end:layers -->

**만들어진 계층끼리 일치해도 설정이 옳다는 근거는 아닙니다.** 네 계층이 모두 같은 설정에서 나오기 때문입니다. 설정의 실수는 사람이 따로 쓴 것과 비교할 때만 드러납니다. 하나는 gold SQL이고, 다른 하나는 업무 명세에서 옮겨 적은 기대 행입니다.

더 읽기: [한눈에 보기](docs/concepts.md#overview) · [왜 교차 검증인가](docs/concepts.md#why-cross-layer-verification) · [네 계층의 역할](docs/concepts.md#layers)

<a id="verification"></a>
## 무엇을 비교하나

| 검사 | 하는 일 |
|---|---|
| **V1** | gold SQL과 Cube가 같은 행과 같은 값을 돌려주는지 봅니다. |
| **V2** | 조건 값을 종류별로 바꿔 가며 V1의 비교를 되풀이합니다. |
| **V3** | 합계, 그룹 합, 지표 두 개를 함께 묻는 질의에서도 값이 맞는지 봅니다. 부모·자식 관계의 폐포는 Python으로 다시 계산해 비교합니다. |
| **V4** | 일부러 망가뜨린 모델(변이)로 앞의 검사를 다시 실행합니다. 답이 달라지는 변이를 아무 검사도 알아채지 못하면 V4가 실패합니다. |
| **V5** | 온톨로지에서 추론한 관계와 분류가 SQL의 결과와 같은지 봅니다. |

V1부터 V4까지는 `verify`가, V5는 `reason`이 실행합니다. 데이터 규칙, 키의 중복, 권한도 함께 검사합니다. 비교 방식은 [V1–V5가 비교하는 것](docs/concepts.md#verification)에 있습니다.

<a id="limitations-and-not-proven"></a>
<a id="evidence-kinds"></a>
## 알아 둘 한계

1. **통과는 업무 규칙이 옳다는 증명이 아닙니다.** 비교한 것에서 차이를 찾지 못했다는 뜻입니다. 확인하지 못한 것은 `NOT PROVEN` 줄에 나오므로 함께 읽습니다.
2. **통과는 검사한 때의 데이터에만 해당합니다.** 그 뒤에 원본 행이 바뀌면 `report`는 통과로 세지 않습니다. 이때는 `build`부터 다시 실행합니다.
3. **크기에 한도가 있습니다.** 부모·자식 관계의 폐포를 다시 계산하는 검사는 관계 1,000,000줄, 항목 200,000개, 펼친 쌍 2,000,000개까지입니다. 이 한도는 설정 파일에서 바꿉니다. 한도를 넘을 관계가 있으면 `doctor`(줄·항목)와 `build`(전부)가 먼저 알려 줍니다. Cube의 답은 질의마다 50,000행까지입니다. 한도를 넘으면 통과가 아니라 미실행(`not_run`)이나 오류가 됩니다. 관계 105,000줄인 가상 BOM으로 세 번 재 보니 전체 검사에 5~8분이 걸렸습니다.
4. **만들 수 있는 지표의 종류가 정해져 있습니다.** `crosscheck.toml`로 만드는 지표는 합계, 개수, 최솟값, 최댓값, 평균, 서로 다른 값의 개수입니다. 이런 지표끼리 더하고 뺀 값과 비율도 만들고, 날짜별·월별로도 비교합니다. 두 열을 곱하거나 나눈 값과, 키로 찾은 다른 표의 열도 씁니다. 그 밖의 계산, 최근 30일처럼 움직이는 기간, 앞 달과 견준 값은 뷰에 담아 씁니다. 중앙값과 백분위수는 만들 수 없습니다. `check-model`은 모델에 정의된 지표를 그대로 조회합니다.
5. **아무도 쓰지 않는 데이터베이스 하나에서 검사합니다.** 검사는 데이터를 여러 번에 나누어 읽습니다. 그사이 데이터가 바뀌면 맞는 모델도 다르게 나올 수 있습니다.

전체 목록은 [검증 한계](docs/limits.md)에 있습니다.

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

<sub>정상 데모의 검사가 무엇과 비교해 통과했는지(근거)를 나눈 그림입니다. 사람이 쓴 gold SQL과 비교한 것은 17건입니다. 읽는 법은 [근거의 종류](docs/reference/results.md#evidence-kinds)에 있습니다.</sub>

## 효과를 재 본 결과

AI 어시스턴트가 이 플러그인으로 어긋난 곳을 더 많이 찾는지 쟀습니다. **더 많이 찾는다는 결과는 나오지 않았습니다.** 가상 회사의 저장소(큐브 28개, 뷰 11개, 보고서 44개)에 정의와 어긋나는 곳 30개를 심고, 세션마다 새 사본에서 같은 부탁을 했습니다.

| 모델 | 플러그인 없이 3회 | 이름을 대고 3회 | 틀린 지적 |
|---|---|---|---|
| Opus 5.6 | 30개 중 30, 30, 30 | 30, 30, 30 | 0건 |
| Haiku 5.5 | 30개 중 25, 26, 28 | 26, 27, 29 | 0건 |

시간과 비용에도 뚜렷한 차이가 없었습니다. 설치만 하고 이름을 대지 않은 2회에서는 검사를 한 번도 돌리지 않았으니, 쓰려면 부탁에 이름을 적습니다.

이 도구의 쓸모는 한 번 찾는 데보다 같은 검사를 되풀이하는 데 있습니다. `check-model`은 모델이나 보고서가 바뀔 때마다 AI 없이 같은 방법으로 비교하고, 결과를 종료 코드로 알립니다. 가상 모델에 잘못 14개를 하나씩 심으면 모두 FAIL이었고, 뜻이 같은 변경 7개는 모두 PASS였습니다. 방법과 세션별 기록은 [플러그인이 있을 때와 없을 때의 비교](docs/comparison-2026-12.md)에 있습니다.

<a id="requirements"></a>
## 필요한 것

아래는 이 문서에 나온 명령에 필요한 것입니다.

- **Python 3.11 이상**: 모든 명령
- **PostgreSQL 17 이상**: 검사할 데이터베이스. `check-model`만 쓰면 13 이상
- **Java 11 이상**: OWL을 추론하는 `reason`만
- **Node.js 22 이상**: Cube를 설치하고 실행하는 명령만(`cube-install`·`check-model`·`cube`·`verify`)

Cube는 Windows x64, macOS arm64, Linux x64·arm64에서 실행됩니다. 패키지와 버전은 [실행 환경](docs/install.md#requirements)에 있습니다.

<a id="security-model"></a>
### 무엇을 읽고 쓰나

- 원본 테이블은 읽기만 합니다. 만드는 표와 뷰는 따로 정한 출력 스키마에 둡니다. 원본에 쓰는 명령은 가상 데이터를 넣는 `demo`뿐입니다.
- 화면과 결과 파일에는 검사 이름과 건수를 남기고 행의 값은 남기지 않습니다.
- 접속 문자열은 환경 변수로만 받습니다. Cube는 이 컴퓨터(`127.0.0.1`)에서만 접속을 받습니다.

나머지는 [보안 모델](docs/security-model.md)에 있습니다.

<a id="update"></a>
<a id="plugin-setup"></a>
<a id="environment-variables"></a>
<a id="uninstall"></a>
<a id="stages"></a>
<a id="standalone-checks"></a>
<a id="optional-diagnostic-contracts"></a>
<a id="offline-business-definition-preflight"></a>
<a id="reading-results"></a>
<a id="reading-a-failure"></a>
<a id="check-catalogue"></a>
<a id="counterexamples-and-freshness"></a>
<a id="troubleshooting"></a>
<a id="development"></a>
## 문서

| 무엇을 하려는가 | 어디 |
|---|---|
| 설치한 뒤 준비하기 | [설치 후 준비](docs/install.md#plugin-setup) · [환경 변수](docs/install.md#environment-variables) |
| 새 버전으로 바꾸기, 제거하기 | [새 버전으로 바꾸기](docs/install.md#update) · [제거](docs/install.md#uninstall) |
| 가상 데이터로 끝까지 실행해 보기 | [빠른 시작](docs/quick-start.md) |
| 이미 있는 Cube 모델 검사하기 | [check-model](docs/check-model.md) |
| 내 데이터로 `crosscheck.toml` 쓰기 | [내 데이터로 시작하기](docs/quick-start.md#own-data) · [설정 레퍼런스](skills/semantic-crosscheck/references/config.md) · [자주 틀리는 곳](skills/semantic-crosscheck/references/pitfalls.md) |
| 용어와 계층, V1–V5를 자세히 알기 | [무엇을 왜 비교하나](docs/concepts.md) |
| 결과 읽기 | [결과 읽기](docs/reference/results.md) · [실패한 실행](docs/reference/results.md#reading-a-failure) · [검사 ID 목록](docs/reference/check-ids.md) |
| 통과가 증명하지 못하는 것 알기 | [검증 한계](docs/limits.md) |
| 단계, 옵션, 종료 코드 찾기 | [단계·옵션·종료 코드](docs/reference/cli.md) |
| 필요할 때만 쓰는 진단 고르기 | [선택 단계가 찾는 것과 필요한 것](docs/reference/cli.md#optional-stages) · [선택 진단](docs/reference/cli.md#optional-diagnostic-contracts) · [업무 정의 사전 점검](docs/reference/cli.md#offline-business-definition-preflight) |
| 결과를 데이터 버전에 묶기 | [데이터 버전 추적](docs/data-versions.md) |
| 두 SQL의 차이를 합성 데이터로 찾기 | [합성 반례](docs/data-versions.md#counterexamples) |
| 오류 해결하기 | [문제 해결](docs/troubleshooting.md) |
| 보안 경계 확인하기, 취약점 알리기 | [보안 모델](docs/security-model.md) · [보안 정책](SECURITY.md) |
| 릴리스 파일 확인하기, 개발에 참여하기 | [검증 근거](docs/evidence.md) · [CONTRIBUTING.md](CONTRIBUTING.md) |
| 설계 읽기 | [설계 문서](docs/design.md) |

<a id="license"></a>
## 라이선스

MIT · [LICENSE](LICENSE). 실행에 필요한 패키지는 저장소에 들어 있지 않으며, 그 라이선스는 [THIRD_PARTY.md](THIRD_PARTY.md)에 있습니다.

<a id="recent-changes"></a>
## 최근 변경

[v0.69.0](docs/releases/v0.69.0.md)은 오프라인 정적 SQL 의도·3VL 감사, 조건수 인식 부동소수점 오라클, 배분 스왑·스키마 모호성 진단, 다중 도구 식별 무결성·수치 근거 검사를 더했습니다.

- `sql-structure --audit`와 `check-model --sql-audit`이 조인 팬아웃·외부 조인 붕괴·시간대 경계·3VL 재작성 위험을 오프라인으로 점검하고 `--sarif`로 SARIF 2.1.0 결과를 저장합니다.
- `check-model`은 `[gold.<name>] float_precision` 조건수 인식 부동소수점 오라클, 총합이 같아도 키 간 값이 뒤바뀐 배분 스왑 탐지, `--init` 스키마 모호성 주석과 3분류 열 불일치 귀인을 지원합니다.
- `mapping-evidence`에 식별 무결성(`mapping_evidence:identity_integrity`)과 비독립 수렴 공시를, `report-audit --grounding`에 `report.md` 수치 근거 검사(`meta_audit:T5_numeric_grounding`)를, `self-audit --integrity-audit`에 오프라인 결함·대조군 묶음을 추가했습니다.
- 새 런타임 의존성이나 기본 파이프라인 동작 변경은 없으며, 기존 v0.68.0 파이프라인 결과는 그대로 유지됩니다.

이전 변경은 [CHANGELOG.md](CHANGELOG.md)에 있습니다.
