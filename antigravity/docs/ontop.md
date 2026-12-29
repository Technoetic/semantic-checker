# Ontop 진단 (v0.48.0, 실도구 검증 v0.53.0)

Ontop(https://github.com/ontop/ontop, Apache-2.0)은 SPARQL 질의를 관계형
데이터베이스 위의 SQL로 번역하는 Virtual Knowledge Graph(OBDA) 시스템이다.
SXC는 Ontop을 번들로 제공하지 않는다. 이 문서는 `sxc.py ontop` 진단 단계가
Ontop을 어떻게 쓰는지, 무엇을 보장하고 무엇을 보장하지 않는지를 적는다.

## 실행하기 (Running it)

```text
python skills/semantic-crosscheck/scripts/sxc.py ontop --config crosscheck.toml --properties ontop.properties
```

- `--properties FILE`: Ontop이 데이터베이스에 연결할 때 쓰는 JDBC 설정 파일이다. 아래 '필요한 것'을 따른다.
- `--entity NAME`: 비교할 엔터티를 고른다. 여러 번 쓸 수 있고, 생략하면 단일 컬럼 키를 가진 엔터티를 모두 비교한다.
- `--out DIR`: 출력 폴더다. 기본값은 설정 파일 옆의 `.sxc`이고, 결과는 `<out>/ontop/result.json`이다.
- `--universe ID`: 설정의 `[universes.<id>]` 선택 하나로 실행한다.
- `--quiet`: 요약 한 줄만 출력한다.

Ontop이 오류로 끝나면 해당 엔터티는 `error`가 된다(아래 '매핑').

## 무엇을 비교하는가

각 엔터티마다 멤버십 질의를 던진다.

```sparql
SELECT ?x WHERE { ?x a <https://example.org/sxc#part> . }
```

Ontop은 매핑(`ontop.build_obda_mapping`이 설정에서 생성하는 `.obda`)을 따라
이 질의를 SQL로 번역하고 데이터베이스에서 실행해 행 IRI를 돌려준다. 답변
IRI는 매핑 템플릿 형태(`<iri><entity>/{key}`)라서, SXC는 접미사를
퍼센트 디코딩한 키 텍스트를 직접 SQL로 읽은 키 텍스트와 비교한다
(`naming.rdf_node`의 JSON 배열 IRI는 IRI 템플릿으로 만들 수 없다). 문자열 키는 글자
그대로 비교하고, 숫자와 시각은 같은 값이면 표기가 달라도 같다고 본다(`1.50`과
`1.5`). `ontop:<entity>` 검사는 두 집합이 같으면 pass, 다르면 fail이다.
다르면 어느 쪽이 어느 행을 더 가졌는지(`ontop_only`, `sxc_only`)를 건수로
보고한다. 행 값은 보고서에 남지 않는다.

## 필요한 것

- Ontop 실행 파일: `SXC_ONTOP` 환경 변수나 PATH의 `ontop` 명령. Windows에서는
  `SXC_ONTOP`에 `ontop.bat`의 전체 경로를 적는다. 없으면 모든 엔터티가
  `not_run`(`ontop_unavailable`)이다.
- JDBC properties 파일(`--properties FILE`): Ontop은 데이터베이스에 직접
  연결하므로, 같은 데이터베이스에 대한 Ontop용 JDBC 설정 파일을 사용자가
  직접 준다. SXC는 DSN 비밀번호를 Ontop에 넘기지 않는다. 파일이 없으면
  모든 엔터티가 `not_run`(`ontop_properties_missing`)이다.
- Java 11 이상(Ontop 요구 사항). Ontop CLI 배포판에는 JDBC 드라이버가
  들어 있지 않으므로 PostgreSQL JDBC 드라이버 jar를 Ontop의 `jdbc/`
  디렉터리에 직접 둔다. 42.7.15 이상을 써라(그 이전 버전에는 2026년
  12월 pgjdbc CVE가 있다). CI integration 잡은 Ontop 5.5.0과
  pgjdbc 42.7.15를 SHA-256 검증 후 설치하고, 실제 PostgreSQL JDBC
  연결로 데모 데이터베이스에 질의하는 테스트를 skip 없이 돌린다(Ubuntu).
  Windows에서는 v0.68.0에 같은 Ontop으로 손으로 확인했다. 그 전에는 드라이브
  문자로 시작하는 Windows 경로를 그대로 넘겨 모든 엔터티가 `error`였다.
  Ontop은 매핑과 properties 파일의 경로를 URI로 읽으므로 이제 `file:///`로
  시작하는 URI로 바꾸어 넘긴다.

## 매핑

`ontop.build_obda_mapping`은 엔터티마다 하나의 매핑을 만든다. 행의 키가
주제 IRI 템플릿(`ex:<entity>/{key}`)이 되고, 행은 엔터티의 RDF 클래스
인스턴스가 된다. 계층마다 하나의 매핑이 부모·자식 행을 OWL edge
프로퍼티의 트리플로 만든다. 다중 컬럼 키인 엔터티는 하나의 IRI 템플릿
변수로 주소를 정할 수 없어 매핑에서 빠지고, 검사는 `not_run`
(`multi_column_key`)이 된다. 실제 Ontop 5.5.0 파서는 `.obda` 안의
`#` 주석 줄을 거부하고 접두사 선언의 꺾쇠괄호를 리터럴로 읽으므로,
생성 매핑에는 주석이 없고 접두사는 `ex:\t<iri>`가 아니라
`ex:\tiri` 형태다. `ontop query`는 실패해도 종료 코드 0으로 끝나므로
어댑터는 `-o` 출력 파일의 존재와 stderr의 예외 표시를 함께 확인해
fail-closed로 판정한다. 실패한 검사는 `error`이고 종료 코드와 오류 글의
첫 줄을 적는다. 따옴표·괄호 안의 글과 숫자·빗금이 든 낱말은 경로·주소·이름·값일
수 있어 `...`으로 바꾼다(`PSQLException: FATAL: database ... does not exist`).
R2RML 표준 매핑이 필요하면
`ontop mapping to-r2rml`로 `.obda`를 변환한다.

온톨로지 파일은 최소 Turtle이다(`ontop.ontology_text`): 엔터티 클래스와
계층 edge 프로퍼티의 선언만 들어 있다. SXC가 추론하는 공리(서로소,
정의 클래스)는 OBDA 온톨로지의 일부가 아니라서 들어 있지 않다.

## 보장하지 않는 것

- 찾을 수 있는 자료의 오류는 키 열이 빈 행(NULL)뿐이다(`sxc_only`로 센다).
- 설정에 잘못 적은 테이블이나 키를 찾지 못한다. Ontop의 매핑과 직접 SQL이 모두
  `entities.<이름>`의 `table`과 `key`에서 나오므로, 다른 테이블을 적어도 두 답이
  같아 통과한다. 통과했을 때도 이 말을 `NOT PROVEN` 줄로 출력한다.
- Ontop의 답변과 직접 SQL 읽기는 서로 다른 스냅샷이다. 바뀌는 테이블에서
  생긴 불일치는 보고되고, 조용히 넘어가지 않는다.
- 멤버십 질의만 비교한다. 임의의 SPARQL 질의나 gold SQL 전체를 Ontop으로
  번역해 비교하는 기능은 아직 없다. gold SQL의 번역 비교는
  `ontop.compare_sql`이 텍스트 수준에서만 돕는다.
- 이 단계는 진단이다. `ontop:<entity>` 검사는 기본 `report` 판정에
  포함되지 않는다.
