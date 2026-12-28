# 설치

플러그인 설치, 준비물, 새 버전으로 바꾸기, 환경 변수, 제거를 다룹니다. 설치한 뒤 처음 실행하는 순서는 [빠른 시작](quick-start.md)에 있습니다.

<a id="requirements"></a>
## 실행 환경

| 구성 요소 | 필요한 단계 | 요구 버전 | 최소 버전의 상류 지원 종료 |
|---|---|---|---|
| Python + pg8000 (`requirements/core.txt`) | 모든 단계 | **Python 3.11 이상** | 2027-10 무렵(보안 수정 종료) · [PEP 664](https://peps.python.org/pep-0664/) |
| PostgreSQL | DB를 사용하는 단계 | **PostgreSQL 17 이상** · `check-model`만 쓰면 13부터 | 2029-11-08(마지막 판) · [PostgreSQL 버전 정책](https://www.postgresql.org/support/versioning/) |
| psql 클라이언트 | `docs/setup-roles.sql` 실행 | 최근 버전 | — |
| OWL·SHACL 패키지(`requirements/reason.txt`): owlready2 · pySHACL · rdflib · owlrl · pyoxigraph · shacl, Python 3.13부터는 purrdf도 | `reason` | 파일에 고정된 버전 | — |
| Java | `reason`의 HermiT(OWL 추론 엔진) | **Java 11 이상** | 최소 2032-01까지(Eclipse Temurin 11) · [Adoptium 지원 일정](https://adoptium.net/support/) |
| Node.js + npm | `cube-install`과 Cube를 실행하는 단계(`cube`·`verify`·`check-model`·`expect` 등) | **Node.js 22 이상** | 2027-04-30 · [Node.js 릴리스 일정](https://github.com/nodejs/Release) |
| Cube 네이티브 모듈 지원 플랫폼 | Cube를 실행하는 단계 | Windows x64 · macOS arm64 · Linux x64/arm64 | — |

상류 지원 종료 날짜는 각 프로젝트가 공개한 일정을 2026-12-27에 확인한 값입니다. 일정은 바뀔 수 있고, 이 저장소가 날짜를 강제하지는 않습니다. 최소 버전 가운데 가장 먼저 끝나는 것은 Node.js 22(2027-04-30)입니다. Node.js 최소 버전은 고정한 Cube 1.8.47을 바꿀 때 함께 올립니다.

PostgreSQL 17이 필요한 까닭은 `build`와 `demo`가 `MERGE ... WHEN NOT MATCHED BY SOURCE`, `merge_action()`, `COPY ... ON_ERROR`를 쓰기 때문입니다.

**Cube**

- Cube 1.8.47만 씁니다. 파일 크기와 SHA-256은 [native-sha256.json](../skills/semantic-crosscheck/adapters/cube/native-sha256.json)에 고정되어 있습니다.
- Linux에는 glibc가 필요합니다. x64는 **glibc 2.34** 이상, arm64는 **glibc 2.30** 이상입니다. musl은 지원하지 않습니다.
- 항상 Tesseract SQL 플래너(`CUBEJS_TESSERACT_SQL_PLANNER=true`)로 실행합니다. `cube:meta` 검사가 Cube 버전과 플래너를 기록합니다. 기록이 없거나 다르면 `report`는 그 결과를 최신으로 인정하지 않습니다.

**시험한 범위는 지원 목록보다 좁습니다.**

- 단위 테스트는 Linux, Windows, macOS 15 Intel(x64, `macos-15-intel`), macOS 15 Apple Silicon(arm64, `macos-15`)에서 Python 3.11과 3.13으로 실행합니다.
- 통합 테스트와 데모는 Linux x64에서 PostgreSQL 17, Java 21, Node.js 22로 실행합니다.
- Java 11, 그리고 macOS와 Linux arm64에서 Cube를 끝까지 실행하는 것은 시험하지 않았습니다.
- 릴리스마다 실제로 통과했는지는 검증 JSON에 기록합니다([검증 근거](evidence.md)).

<a id="claude-code"></a>
## Claude Code

두 명령은 사용자가 직접 입력합니다. 에이전트가 `/plugin` 명령을 대신 실행할 수는 없습니다. 입력한 뒤 Claude Code를 다시 시작합니다.

```text
/plugin marketplace add Technoetic/semantic-crosscheck
/plugin install semantic-crosscheck@semantic-crosscheck
```

이 설치는 기본 브랜치를 따라갑니다. 릴리스 하나에 고정하려면 그 태그를 복제한 뒤 로컬 경로를 등록합니다.

```bash
git clone --branch v0.67.0 --depth 1 https://github.com/Technoetic/semantic-crosscheck.git
```

```text
/plugin marketplace add /path/to/semantic-crosscheck
/plugin install semantic-crosscheck@semantic-crosscheck
```

명령의 이름은 `/xc-<단계>`입니다. 두 가지만 다릅니다. `/xc-install`은 `cube-install` 단계를, `/xc-preflight`는 `semantic-preflight` 단계를 실행합니다. Claude Code에서는 앞에 플러그인 이름을 붙입니다(예: `/semantic-crosscheck:xc-doctor`). 문서에서는 줄여 씁니다. 단계의 역할과 옵션은 [단계·옵션·종료 코드](reference/cli.md)에 있습니다.

<details>
<summary>추가되는 37개 /xc-* 명령 목록 전체 보기</summary>

- **핵심 파이프라인:** [`/xc-doctor`](../skills/xc-doctor/SKILL.md) · [`/xc-demo`](../skills/xc-demo/SKILL.md) · [`/xc-build`](../skills/xc-build/SKILL.md) · [`/xc-reason`](../skills/xc-reason/SKILL.md) · [`/xc-cube`](../skills/xc-cube/SKILL.md) · [`/xc-verify`](../skills/xc-verify/SKILL.md) · [`/xc-report`](../skills/xc-report/SKILL.md) · [`/xc-install`](../skills/xc-install/SKILL.md)
- **이미 있는 Cube 모델 검사:** [`/xc-check-model`](../skills/xc-check-model/SKILL.md)
- **선택 단계·진단:** [`/xc-expect`](../skills/xc-expect/SKILL.md) · [`/xc-data-rules`](../skills/xc-data-rules/SKILL.md) · [`/xc-counterexample`](../skills/xc-counterexample/SKILL.md) · [`/xc-cube-replay`](../skills/xc-cube-replay/SKILL.md) · [`/xc-tlp`](../skills/xc-tlp/SKILL.md) · [`/xc-shacl-corpus`](../skills/xc-shacl-corpus/SKILL.md) · [`/xc-shacl-repair`](../skills/xc-shacl-repair/SKILL.md) · [`/xc-grain`](../skills/xc-grain/SKILL.md) · [`/xc-boundary-schema`](../skills/xc-boundary-schema/SKILL.md) · [`/xc-preflight`](../skills/xc-preflight/SKILL.md) · [`/xc-sql-structure`](../skills/xc-sql-structure/SKILL.md) · [`/xc-okf`](../skills/xc-okf/SKILL.md) · [`/xc-knowledge-evolution`](../skills/xc-knowledge-evolution/SKILL.md) · [`/xc-ontop`](../skills/xc-ontop/SKILL.md) · [`/xc-robot`](../skills/xc-robot/SKILL.md) · [`/xc-rdfunit`](../skills/xc-rdfunit/SKILL.md) · [`/xc-contracts`](../skills/xc-contracts/SKILL.md) · [`/xc-self-audit`](../skills/xc-self-audit/SKILL.md) · [`/xc-morph-kgc`](../skills/xc-morph-kgc/SKILL.md) · [`/xc-odcs`](../skills/xc-odcs/SKILL.md) · [`/xc-ossie`](../skills/xc-ossie/SKILL.md) · [`/xc-pgvector-defaults`](../skills/xc-pgvector-defaults/SKILL.md) · [`/xc-oracle-ledger`](../skills/xc-oracle-ledger/SKILL.md) · [`/xc-shacl12-profile`](../skills/xc-shacl12-profile/SKILL.md) · [`/xc-sssom`](../skills/xc-sssom/SKILL.md) · [`/xc-mapping-evidence`](../skills/xc-mapping-evidence/SKILL.md)
- **선택 독립 검산·계획 비교:** [`/xc-measure-oracle`](../skills/xc-measure-oracle/SKILL.md) · [`/xc-plan-compare`](../skills/xc-plan-compare/SKILL.md). 두 진단은 기본 `report` 판정에 포함되지 않습니다.

</details>

명령 없이 `sxc.py`로만 실행하는 단계는 `census`·`challenge`·`claims`·`constant-sensitivity`·`decisions`·`error-report`·`guardrail`·`impact`·`pairs`·`report-audit`·`signature`·`universes`입니다. 선택 진단의 옵션은 [단계·옵션·종료 코드 참조의 선택 진단 절](reference/cli.md#optional-diagnostic-contracts)에 있습니다.

<<COMMANDS: v0.68.0의 명령 14개 목록(위 목록과 '두 가지만 다릅니다' 문단을 바꿈), 나머지 단계를 실행하는 명령, 옛 명령을 쓰던 사람이 할 일>>

<a id="codex"></a>
## Codex

릴리스 태그를 고정해 등록합니다.

```text
codex plugin marketplace add Technoetic/semantic-crosscheck --ref v0.67.0
codex plugin add semantic-crosscheck@semantic-crosscheck-local
```

Windows PowerShell이 실행 정책 때문에 `codex.ps1`을 거부하면 두 명령의 `codex`를 `codex.cmd`로 바꿉니다. 설치한 뒤에는 `$semantic-crosscheck:semantic-crosscheck verify`처럼 부르거나 자연어로 단계를 요청합니다. 자세한 내용은 [Codex 사용 안내](../skills/semantic-crosscheck/references/codex.md)에 있습니다.

<a id="antigravity"></a>
## Antigravity CLI

릴리스 태그의 `antigravity` 하위 폴더를 지정해 설치합니다. 저장소 루트는 Claude Code 형식으로 변환되므로 반드시 `/antigravity` 경로를 씁니다.

```text
agy plugin install https://github.com/Technoetic/semantic-crosscheck/tree/v0.67.0/antigravity
```

공용 스킬 `semantic-crosscheck`와 37개 `/xc-*` 명령 스킬, Python 엔진, Cube 1.8.47 어댑터, 고정 `requirements/`, `demo/`, `examples/`가 함께 설치됩니다. 설치 확인, 한계, 갱신은 [Antigravity CLI 사용 안내](antigravity.md)에 있습니다.

<a id="plugin-setup"></a>
## 플러그인 설치 후 준비

플러그인은 명령과 스크립트를 제공합니다. Python 환경, 데이터베이스, Java, Node.js는 따로 준비합니다.

1. **Python 패키지.** Python 3.11 이상의 가상환경을 켠 상태로 Claude Code, Codex 또는 Antigravity CLI를 시작합니다. 플러그인 폴더의 requirements를 절대 경로로 설치합니다(`reason.txt`는 `core.txt`도 포함).

   ```bash
   python -m pip install -r "<plugin root>/requirements/reason.txt"
   ```

   `<plugin root>` 예: `~/.claude/plugins/cache/semantic-crosscheck/semantic-crosscheck/0.67.0`, `~/.codex/plugins/cache/semantic-crosscheck-local/semantic-crosscheck/0.67.0`, `~/.gemini/config/plugins/semantic-crosscheck`. 패키지가 없으면 `/xc-doctor`가 실제 경로에 맞는 설치 명령을 알려 줍니다.
2. **데이터베이스 역할.** superuser가 psql로 `docs/setup-roles.sql`을 실행해 loader 역할과 check 역할을 만듭니다. loader는 데모 데이터를 넣고, check는 검사를 합니다. `check-model`만 쓸 때는 테이블을 읽을 수 있는 역할 하나면 됩니다.
3. **Java와 Cube.** Java를 `PATH`에 넣거나 `SXC_JAVA`로 지정합니다. Node.js와 npm을 준비하고 `/xc-install`(또는 `sxc.py cube-install`)로 Cube 어댑터를 한 번 설치합니다.
4. **확인.** `/xc-doctor`를 실행합니다. 데모는 [빠른 시작](quick-start.md)의 순서를 따릅니다.
5. **검사.** 데이터가 바뀌지 않는 동안 필요한 단계를 순서대로 실행합니다. `report`의 판정과 `NOT PROVEN` 줄을 함께 읽습니다.

저장소를 복제하지 않고 데모를 실행하려면 세 가지를 바꿉니다.

- `<plugin root>/demo` 폴더를 작업 폴더에 `sxc-demo`라는 이름으로 복사합니다.
- 빠른 시작 명령의 `skills/semantic-crosscheck/scripts/sxc.py`와 `docs/setup-roles.sql` 앞에 `<plugin root>/`를 붙입니다.
- `demo/crosscheck.toml`을 `sxc-demo/crosscheck.toml`로 바꿉니다.

<a id="update"></a>
## 새 버전으로 바꾸기

**Claude Code.** 터미널에서 두 명령을 차례로 실행한 뒤 다시 시작합니다. 첫 명령을 빼면 새 버전이 있어도 이미 최신이라고 나옵니다.

```text
claude plugin marketplace update semantic-crosscheck
claude plugin update semantic-crosscheck@semantic-crosscheck
```

**Codex.** 등록할 때 태그를 고정하므로 `codex plugin marketplace upgrade`로는 바뀌지 않습니다. 마켓플레이스를 지우고 새 태그로 다시 등록합니다. 마지막 명령으로 버전을 확인합니다.

```text
codex plugin marketplace remove semantic-crosscheck-local
codex plugin marketplace add Technoetic/semantic-crosscheck --ref v0.67.0
codex plugin add semantic-crosscheck@semantic-crosscheck-local
codex plugin list
```

**Antigravity CLI.** 갱신 절차는 [Antigravity CLI 사용 안내](antigravity.md)에 있습니다.

**바꾼 다음.** 버전을 바꾸면 검증 엔진이 달라집니다. `cube-install`을 다시 실행한 뒤 `build`부터 다시 실행합니다.

v0.66.0 이하에서 올리면 첫 `build`가 종료 코드 2로 한 번 멈추고, 지울 옛 객체의 `DROP` 문장을 보여 줍니다. 그 문장을 psql에서 검사 역할로 실행한 다음 `build`를 다시 실행합니다([v0.67.0 릴리스 노트](https://github.com/Technoetic/semantic-crosscheck/blob/v0.67.0/docs/releases/v0.67.0.md#before-you-update)).

<a id="environment-variables"></a>
## 환경 변수

`crosscheck.toml`에는 접속 문자열(DSN) 대신 **환경 변수의 이름**을 적습니다. PowerShell에서는 `$env:SXC_PG_DSN = "..."`처럼 지정합니다.

| 변수 | 사용하는 단계 | 의미 |
|---|---|---|
| `SXC_PG_DSN` | DB를 읽는 단계(`report`·`check-model` 포함, `expect` 제외)와 Cube | 검사 역할 DSN: `postgresql://user@host:port/database[?sslmode=...]` · `source.dsn_env`로 이름 변경 가능 |
| `SXC_PG_OWNER_DSN` | `demo` | 가상 데이터를 넣는 loader 역할 DSN · `source.owner_dsn_env`로 이름 변경 가능 |
| `PGPASSWORD` | DB를 읽는 단계와 Cube | 암호가 없는 DSN의 암호 · pg8000은 `~/.pgpass`를 읽지 않음 |
| `SXC_JAVA` | `doctor`, `reason`, `shacl-corpus` | Java 실행 파일의 절대 경로 또는 `PATH`의 명령 이름 |
| `SXC_CUBE_HOME` | `cube-install`, `doctor`와 Cube를 실행하는 단계(`cube`·`verify`·`check-model`·`expect`·`cube-replay`·`measure-oracle`) | Cube 설치 위치 · 기본값은 사용자 캐시 |
| `SXC_CUBE_DEBUG` | Cube를 실행하는 단계 | `1`이면 Cube 오류 전문을 `server.log`에 기록 · 행 값이 포함될 수 있어 로컬 디버깅에만 사용 |
| `SXC_DEBUG` | `doctor`·`demo`·`build`·`reason`·`cube`·`verify`·`report`·`cube-install`·`counterexample`·`cube-replay`·`tlp`·`shacl-corpus`·`data-rules`·`expect`·`check-model` | `1`이면 예상 밖 예외의 traceback 출력 · 로컬 디버깅에만 사용. 그 밖의 모든 단계(선택 진단)와 `counterexample --constraint-audit`, 사례에 `spec_source`가 있는 `expect`는 이 변수를 읽지 않고 고정된 사유 코드만 출력 |
| `SXC_EXPECT_DSN` | `expect` | 사용자가 데이터를 넣어 둔 전용 fixture DB의 DSN · `--dsn-env`로 이름 변경 가능 · 운영 DSN 변수와 값이 같거나 같은 호스트·포트·DB를 가리키면 거부 · 같은 서버를 다른 이름으로 가리키면 알아내지 못하므로 전용 DB를 사용 |

선택 진단 하나에만 쓰는 변수는 그 진단의 문서에 있습니다.

<a id="uninstall"></a>
## 제거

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
