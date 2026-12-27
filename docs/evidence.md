# 검증 근거와 개발

| v0.67.0의 확인 근거 | 범위 |
|---|---|
| [릴리스 검증 JSON](https://github.com/Technoetic/semantic-crosscheck/releases/download/v0.67.0/verification.json) | 공개 커밋과 CI 실행 기록을 대조하고 실행·건너뜀·실패 건수를 확인합니다. |
| [GitHub Actions](https://github.com/Technoetic/semantic-crosscheck/actions/workflows/tests.yml) | 운영체제·Python 버전별 단위 검사, PostgreSQL·HermiT·Cube 통합, 정적 검사와 배포 파일 검사를 실행합니다. |
| 통합 검사 | 정상 데모와 오류 데모가 예상한 종료 코드를 반환하는지 확인합니다. 통합 테스트가 비어 있거나 건너뛴 검사·실패·오류가 있으면 작업이 실패합니다. |
| 데이터 규칙 | PostgreSQL에서 실행한 SQL 결과를 독립 Python 평가 및 직접 작성한 기대 결과와 대조합니다. SQL을 의도적으로 바꿔 `rule_xcheck:<id>`가 차이를 잡는지도 확인합니다. |
| 배포 파일 | [소스 ZIP](https://github.com/Technoetic/semantic-crosscheck/releases/download/v0.67.0/semantic-crosscheck-0.67.0.zip) · [SHA256SUMS](https://github.com/Technoetic/semantic-crosscheck/releases/download/v0.67.0/SHA256SUMS) |
| 릴리스 안내 | [GitHub 릴리스](https://github.com/Technoetic/semantic-crosscheck/releases/tag/v0.67.0) · [v0.67.0 릴리스 노트](releases/v0.67.0.md) |

검증할 때는 위 ZIP과 같은 버전의 `SHA256SUMS`를 받아 ZIP의 SHA-256을 대조합니다. GitHub가 자동 생성하는 **Source code** 압축 파일에는 이 체크섬을 적용할 수 없습니다. [GitHub CLI](https://cli.github.com/)가 있으면 `gh release verify v0.67.0 --repo Technoetic/semantic-crosscheck`로 GitHub가 서명한 릴리스 기록을, `gh release verify-asset v0.67.0 <받은 파일> --repo Technoetic/semantic-crosscheck`로 받은 파일이 그 기록에 있는지를 확인합니다. 릴리스의 실행 기록은 태그와 커밋을 확인하고 읽으세요. 이전 버전의 검증 결과는 해당 버전에만 적용됩니다.

v0.31.1부터 릴리스 ZIP은 커밋 시각(`SOURCE_DATE_EPOCH`)의 UTC 시각, 정렬된 POSIX 경로, 고정 Unix 메타데이터(`create_system = 3`), deflate `-9`를 쓰는 `tools/build_release_zip.py`로 만듭니다. 명령에 적힌 태그가 있는 clone에서 아래 명령을 실행하면 `TZ=KST-9`, `TZ=UTC0`, `TZ=EST5` 등 시간대와 무관하게 같은 SHA-256의 ZIP이 생성됩니다. 다른 Python·zlib 버전에서의 바이트 동일성은 주장하지 않습니다(v0.31.0 이하 과거 릴리스는 `TZ=KST-9 git archive --format=zip -9`로 생성).

```bash
python tools/build_release_zip.py --ref v0.67.0 -o semantic-crosscheck-0.67.0.zip
```

확인 기록(2026-11-11, v0.22.0 자산): git 2.55.0(Windows), 시간대 UTC+9에서 버전이 0.22.0인 당시 `git archive` 명령의 결과는 게시된 `semantic-crosscheck-0.22.0.zip`과 바이트 단위로 같았고, SHA-256이 같은 릴리스의 SHA256SUMS 값과 일치했습니다. 이 기록은 그 자산 하나에 대한 것이며, 위 명령의 버전을 바꿀 때 함께 바꾸지 않습니다.

단위 테스트는 DB 없이 실행할 수 있습니다(`requirements/core.txt`만으로 핵심 단위 테스트 실행; 선택 패키지 `witness.txt`의 `z3-solver`·`sql-structure.txt`의 `pglast`·`reason.txt`가 없으면 건너뛰고 `SXC_TEST_FULLSTACK=1`에서는 실패, [CONTRIBUTING.md](../CONTRIBUTING.md)).

```bash
python -m unittest discover -s tests -v
```

통합 테스트는 전용 PostgreSQL 17 서버의 superuser 연결을 `SXC_TEST_ADMIN_DSN`(필요 시 `SXC_TEST_ROLE_PASSWORD`)으로 지정할 때 실행합니다. OWL에는 Java와 reason 패키지, Cube에는 이 checkout에서 설치한 어댑터(`SXC_CUBE_HOME` 또는 기본 캐시; 어댑터 변경 시 `sxc.py cube-install`로 갱신)가 필요합니다. 문서 테스트는 README·명령 안내·CI와 실제 CLI, 버전, 데모 출력의 일치를 확인합니다.
