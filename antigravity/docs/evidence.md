# 검증 근거와 개발

릴리스를 무엇으로 확인했는지, 받은 파일을 어떻게 확인하는지, 테스트를 어떻게 실행하는지 설명합니다. 개발에 참여하는 방법은 [CONTRIBUTING.md](https://github.com/Technoetic/semantic-crosscheck/blob/v0.69.0/CONTRIBUTING.md)에 있습니다.

## 릴리스를 확인한 근거

| v0.69.0의 확인 근거 | 범위 |
|---|---|
| [릴리스 검증 JSON](https://github.com/Technoetic/semantic-crosscheck/releases/download/v0.69.0/verification.json) | 공개 커밋과 CI 실행 기록을 대조하고 실행·건너뜀·실패 건수를 확인합니다. |
| [GitHub Actions](https://github.com/Technoetic/semantic-crosscheck/actions/workflows/tests.yml) | 운영체제·Python 버전별 단위 검사, PostgreSQL·HermiT·Cube 통합, 정적 검사와 배포 파일 검사를 실행합니다. |
| 기존 Cube 모델 검사 | PostgreSQL 13~16에서 판마다 `test_check_model_pg`와 `test_model_values_pg`를 건너뛰는 시험 없이 실행합니다. 17에서는 전체 통합 검사와 읽기 전용 CI 예제를 실행합니다. |
| 통합 검사 | 정상 데모와 오류 데모가 예상한 종료 코드를 반환하는지 확인합니다. 통합 테스트가 비어 있거나, 건너뛴 검사·실패·오류가 있으면 작업이 실패합니다. |
| 데이터 규칙 | PostgreSQL에서 실행한 SQL 결과를 독립 Python 평가, 직접 작성한 기대 결과와 대조합니다. SQL을 의도적으로 바꿔 `rule_xcheck:<id>`가 차이를 잡는지도 확인합니다. |
| 배포 파일 | [소스 ZIP](https://github.com/Technoetic/semantic-crosscheck/releases/download/v0.69.0/semantic-crosscheck-0.69.0.zip) · [SHA256SUMS](https://github.com/Technoetic/semantic-crosscheck/releases/download/v0.69.0/SHA256SUMS) |
| 릴리스 안내 | [GitHub 릴리스](https://github.com/Technoetic/semantic-crosscheck/releases/tag/v0.69.0) · [v0.69.0 릴리스 노트](https://github.com/Technoetic/semantic-crosscheck/blob/v0.69.0/docs/releases/v0.69.0.md) |

실행 기록은 태그와 커밋을 확인하고 읽습니다. 이전 버전의 검증 결과는 해당 버전에만 적용됩니다.

## 받은 파일 확인하기

위 ZIP과 같은 버전의 `SHA256SUMS`를 받아 ZIP의 SHA-256을 대조합니다. GitHub가 자동 생성하는 **Source code** 압축 파일에는 이 체크섬을 적용할 수 없습니다.

[GitHub CLI](https://cli.github.com/)가 있으면 두 가지를 더 확인할 수 있습니다. 첫 명령은 GitHub가 서명한 릴리스 기록을 확인합니다. 둘째 명령은 받은 파일이 그 기록에 있는지 확인합니다.

```text
gh release verify v0.69.0 --repo Technoetic/semantic-crosscheck
gh release verify-asset v0.69.0 <받은 파일> --repo Technoetic/semantic-crosscheck
```

## 릴리스 ZIP을 직접 만들어 비교하기

명령에 적힌 태그가 있는 clone에서 실행합니다.

```bash
python tools/build_release_zip.py --ref v0.69.0 -o semantic-crosscheck-0.69.0.zip
```

- 시간대가 달라도 같은 SHA-256의 ZIP이 나옵니다. 시각은 커밋 시각(`SOURCE_DATE_EPOCH`)의 UTC 시각입니다. 경로의 순서, Unix 메타데이터(`create_system = 3`), 압축 수준(deflate `-9`)도 고정되어 있습니다.
- Python이나 zlib의 버전이 다르면 바이트까지 같다고 주장하지 않습니다.
- 이 도구는 v0.31.1부터 씁니다. v0.31.0 이하의 릴리스는 `TZ=KST-9 git archive --format=zip -9`로 만들었습니다.

확인 기록(2026-11-11, v0.22.0 자산): git 2.55.0(Windows), 시간대 UTC+9에서 버전이 0.22.0인 당시 `git archive` 명령을 실행했습니다. 결과는 게시된 `semantic-crosscheck-0.22.0.zip`과 바이트 단위로 같았습니다. SHA-256은 같은 릴리스의 SHA256SUMS 값과 일치했습니다. 이 기록은 그 자산 하나에 대한 것이며, 위 명령의 버전을 바꿀 때 함께 바꾸지 않습니다.

## 테스트 실행하기

```bash
python -m unittest discover -s tests -v
```

- **단위 테스트**는 DB 없이 실행할 수 있습니다. `requirements/core.txt`만 설치하면 핵심 단위 테스트가 실행됩니다. 선택 패키지가 없으면 그 테스트는 건너뜁니다. 선택 패키지는 `witness.txt`의 `z3-solver`, `sql-structure.txt`의 `pglast`, 그리고 `reason.txt`입니다. `SXC_TEST_FULLSTACK=1`에서는 건너뛰는 대신 실패합니다.
- **통합 테스트**는 전용 PostgreSQL 17 서버의 superuser 연결을 `SXC_TEST_ADMIN_DSN`으로 지정할 때 실행합니다. 필요하면 `SXC_TEST_ROLE_PASSWORD`도 지정합니다. OWL 검사에는 Java와 reason 패키지가 필요합니다. Cube 검사에는 이 checkout에서 설치한 어댑터(`SXC_CUBE_HOME` 또는 기본 캐시)가 필요합니다. 어댑터를 바꿨으면 `sxc.py cube-install`로 갱신합니다.
- **문서 테스트**는 README와 사용자 문서, 명령 안내, CI가 실제 CLI, 버전, 데모 출력과 일치하는지 확인합니다.
