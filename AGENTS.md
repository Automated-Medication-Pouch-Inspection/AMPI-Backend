# AMPI Backend Git 작업 규칙

이 저장소에서 브랜치, 커밋, PR을 만들 때 아래 규칙을 적용한다. 브랜치와 PR 표기는 Bryki에서 사용한 흐름을 따르고, 커밋 범위는 AMPI의 첫 커밋과 동일하게 `backend`를 사용한다.

## 브랜치 전략

| 브랜치 | 역할 | 병합 대상 |
| --- | --- | --- |
| `main` | 배포 및 릴리스 기준 | — |
| `develop` | 다음 배포에 포함할 변경사항 통합 | 릴리스할 때 `main` |
| `<type>/#<이슈번호>-<작업명>` | 이슈 단위로 `develop`에서 분기하는 작업 브랜치 | `develop` |

1. GitHub 이슈를 만들거나 기존 이슈 번호를 확인한다.
2. 최신 `develop`에서 작업 브랜치를 만든다. 작업명은 영문 소문자와 하이픈으로 작성한다.
3. 관련 변경을 작업 단위로 커밋하고 `develop`을 대상으로 PR을 연다.
4. 릴리스할 변경이 준비되면 `develop`에서 `main`으로 PR을 연다.

브랜치명 예시

```text
feat/#12-add-pharmacy-login
fix/#18-prevent-duplicate-pouch-events
refactor/#21-separate-inspection-service
```

## 커밋 컨벤션

제목은 `<type>(backend): <한글 변경 내용>`으로 작성한다. 제목에는 변경 대상과 내용을 명확히 적고, 하나의 커밋에는 함께 검토할 수 있는 변경을 담는다.

| 타입 | 용도 |
| --- | --- |
| `feat` | 기능 추가 또는 동작 추가 |
| `fix` | 오류 수정 |
| `refactor` | 동작을 유지하면서 코드 구조 개선 |
| `docs` | 문서 작성 또는 수정 |
| `test` | 테스트 추가 또는 수정 |
| `chore` | 설정, 의존성, 개발 도구 등 유지보수 |
| `style` | 동작에 영향이 없는 코드 서식 변경 |

```text
feat(backend): 약사 이메일 로그인 API 추가
fix(backend): 약포지 재전송 시 중복 기록 방지
docs(backend): 브랜치 전략과 커밋 컨벤션 정리
```

AMPI 초기 커밋 `7e387df`의 `feat(backend): initialize fastapi server`에서 타입과 범위 표기를 유지한다. 신규 커밋의 설명은 Bryki에서 주로 사용한 한글 형식을 따른다.

## PR 제목과 이슈 연결

작업 PR 제목은 Bryki의 `[TYPE] 한글 작업 내용 (#이슈번호)` 형식을 사용한다. 이슈 번호는 작업 브랜치와 PR 제목에서 확인할 수 있게 한다.

```text
[FEAT] 약사 이메일 로그인 구현 (#12)
[FIX] 약포지 중복 기록 방지 (#18)
```

긴급 수정 브랜치 형식과 PR 병합 방식은 이 문서에서 고정하지 않는다. 배포 장애나 릴리스 작업은 해당 작업에서 합의한 기준을 따른다.
