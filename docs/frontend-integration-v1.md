# AMPI V1 프론트·백엔드 연동 순서

프론트 기준은 `develop` 커밋 `2cd18a5`다. 릴리스 PR #10에는 로그인·약국 선택, 실시간 검수, 포지 판정·재판정, 검수 이력, 장비 상태, 계정 관리가 들어 있다. 각 화면은 가상 API와 저장소를 사용한다. 아래에는 백엔드에서 호출 가능한 API와 남은 연동 작업을 함께 정리했다. 요청과 응답 스키마는 실행 환경의 Swagger에서 확인할 수 있다. [프론트 릴리스 PR #10](https://github.com/Automated-Medication-Pouch-Inspection/AMPI-Frontend/pull/10) · [Figma PC 화면](https://www.figma.com/design/PyjWm2nb4DMxKHL1V12sYx/MEDILUX?node-id=5-47)

프론트 구현에 필요한 요청·응답 예시와 오류 처리는 백엔드가 생성하는 [Swagger UI](http://127.0.0.1:8000/docs)와 [OpenAPI JSON](http://127.0.0.1:8000/openapi.json)을 기준으로 한다.

| 순서 | 대상 | 백엔드와 프론트 연동 작업 | 완료 조건 |
| --- | --- | --- | --- |
| 1 | Swagger와 공통 계약 | 기존 `/docs`와 `/openapi.json`을 사용한다. `/api/v1` 기준 URL, 인증 방식, 공통 오류 응답과 필드 변환 위치를 정한다. 기능별 API에 요청·응답 예시와 실제로 반환하는 오류를 함께 등록한다. | 양쪽에서 같은 OpenAPI로 요청을 만들고, Preview에서 로그인부터 인증이 필요한 조회까지 직접 실행할 수 있다. |
| 2 | 로그인·약국 선택(S-01·S-02) | 백엔드는 `/auth/session`에 프론트 `Session` 구조와 쿠키 로그인을 추가했다. 프론트 API의 가상 호출을 교체하고 약국 변경 시 기존 약국의 화면 데이터와 실시간 연결을 비운다. | 소속이 한 곳이면 바로 진입하고 여러 곳이면 선택 화면이 열린다. 새로고침, 로그아웃, 세션 만료, 접근 권한 없음이 합의한 동작을 따른다. |
| 3 | 실시간 검수·장비 상태(S-03·S-06) | 서버가 제공하는 초기 스냅샷과 `seq` 기반 변경 조회를 프론트에 연결한다. 장비 구성 요소의 연결 상태는 장비 연동 단계에서 연결한다. | 테스트 포지 한 건이 화면에 나타나고, 중간에 연결을 끊었다 돌아와도 알림이 누락되거나 중복되지 않는다. |
| 4 | 상세·판정·이력(S-04·S-05) | 백엔드에 상세, 판정 저장·재판정, 이전 판정, 이력 필터와 페이지를 추가했다. 프론트의 상세·판정·이력 조회와 저장을 실제 API에 연결한다. | 두 약사가 같은 버전으로 저장하면 뒤 요청이 최신 판정을 보고 재확인한다. 동일 요청을 재시도해도 판정 기록은 한 건이다. 이력에서 상세를 보고 돌아오면 조건과 페이지가 유지된다. |
| 5 | Roboflow·상하 카메라 | 비식별 사진 한 장으로 모델의 검출 수량과 위치를 기존 검수 흐름에 연결한다. 실제 Edge에서는 같은 포지의 상하 사진을 `session_id + sequence_number`로 묶고, 장비 인증과 재전송을 붙인다. | 단일 사진 추론부터 저장·화면 표시까지 된다. 같은 포지의 상하 수량이 다르면 미확인에 표시되고, 재전송해도 포지는 한 건이다. |
| 6 | 비밀번호 재설정·계정 관리(S-01R·S-09) | 관리약사 권한, 초대·재발송·취소·수락, 역할·활성 상태, 비밀번호 재설정과 메일 발송을 연결한다. | 만료 링크가 거부되고, 마지막 관리약사를 비활성화하거나 강등할 수 없다. |
| 7 | GPT·Claude 패턴 보조 | 기존 규칙으로 확정하기 어려운 세션에 한해 수량과 물리적 순번을 보내 후보를 구한다. 서버에서 후보를 다시 검증한다. | 보조 호출 지연·실패와 관계없이 다음 포지 처리가 진행된다. |

1~4의 화면 연동은 카메라 없이 진행할 수 있다. 5의 사진 기반 모델 실험도 비식별 샘플이 있으면 병행할 수 있다. Preview는 PostgreSQL 마이그레이션과 테스트용 약국·장비·계정을 준비한 뒤 검증한다.

## Figma 화면별 구현 범위

| 화면 | 현재 상태와 남은 작업 | 근거 |
| --- | --- | --- |
| S-01 · S-02 로그인·약국 선택 | 프론트 로그인과 선택 화면은 가상 인증을 사용한다. 서버 쿠키 세션은 준비돼 있다. 실제 로그인·복원·선택·로그아웃을 연결하고 선택 약국에 따라 데이터와 커서를 다시 불러온다. | [로그인](https://www.figma.com/design/PyjWm2nb4DMxKHL1V12sYx/MEDILUX?node-id=8-631) · [약국 선택](https://www.figma.com/design/PyjWm2nb4DMxKHL1V12sYx/MEDILUX?node-id=8-733) |
| S-03 실시간 검수 | 서버는 실시간 피드와 세션 시작 API를 제공한다. 프론트의 가상 피드를 교체하고 새 검수 시작, 초기 미확인 목록, 오늘 약국·장비별 집계, 마스킹된 최신 촬영본을 연결한다. 미확인 건은 최신 포지 제한에 포함되지 않아도 목록에서 조회할 수 있어야 한다. 판독 일시정지는 앞서 합의한 V1 범위에서 보류한다. | [실시간 검수](https://www.figma.com/design/PyjWm2nb4DMxKHL1V12sYx/MEDILUX?node-id=6-190) · [상태 정책](https://www.figma.com/design/PyjWm2nb4DMxKHL1V12sYx/MEDILUX?node-id=0-1) |
| S-04 약사 판정 | 상세·직전/직후 ID·판정 저장·오류 유형·조치 기록·재판정·충돌 응답을 추가했다. 프론트 호출 교체, 마스킹이 끝난 이미지의 조회와 검출 위치 표시, 실시간 목록에서 저장 결과 반영을 이어서 진행한다. | [판정 상세](https://www.figma.com/design/PyjWm2nb4DMxKHL1V12sYx/MEDILUX?node-id=6-327) |
| S-05 검수 이력 | 필터·페이지 서버 API를 추가했다. 가상 조회를 교체한다. CSV·PDF 내보내기는 피그마에 있고 프론트 구현에서는 범위와 이미지 포함 정책 확정 이후로 두었다. | [검수 이력](https://www.figma.com/design/PyjWm2nb4DMxKHL1V12sYx/MEDILUX?node-id=6-471) · [프론트 구현 계획](https://github.com/Automated-Medication-Pouch-Inspection/AMPI-Frontend/blob/2cd18a5cfb4eb5b4ed22f71c8d1582657be37348/docs/plan-s03-s05.md) |
| S-06 장비·카메라 관리 | 서버는 등록된 장비 목록을 제공한다. 프론트 장비 화면의 가상 정보를 교체하려면 장비 등록·상세, 카메라 선택·적용, 카메라·Edge PC·서버 연결 상태, 장애·복구 이벤트, 마지막 촬영과 소프트웨어·모델 버전이 필요하다. | [장비 관리](https://www.figma.com/design/PyjWm2nb4DMxKHL1V12sYx/MEDILUX?node-id=7-313) · [외부 카메라 선택](https://www.figma.com/design/PyjWm2nb4DMxKHL1V12sYx/MEDILUX?node-id=75-1061) |
| S-01R · S-09 비밀번호 재설정·계정 | 프론트는 가상 재설정·초대·계정 화면을 제공한다. 메일 발송, 만료되는 토큰, 초대 수락, 약국별 역할과 활성 상태, 마지막 관리약사 보호가 필요하다. 비활성화 이후에도 기존 판정자를 보존한다. | [비밀번호 재설정](https://www.figma.com/design/PyjWm2nb4DMxKHL1V12sYx/MEDILUX?node-id=8-676) · [계정 관리](https://www.figma.com/design/PyjWm2nb4DMxKHL1V12sYx/MEDILUX?node-id=7-444) |
| S-10 · S-11 알림·개인정보와 통계 | 독립 화면 API가 필요하다. 이미지 보관 기간, 자동 로그아웃 기준, 통계의 오검출률 분모·집계 범위를 정한 뒤 설정 저장과 통계 조회·내보내기를 연결한다. | [알림과 개인정보](https://www.figma.com/design/PyjWm2nb4DMxKHL1V12sYx/MEDILUX?node-id=7-528) · [통계](https://www.figma.com/design/PyjWm2nb4DMxKHL1V12sYx/MEDILUX?node-id=7-617) |
| S-12 · S-13 구독·운영 | 피그마에 화면이 있다. 운영 권한·약국 격리와 요금제·장비 한도가 정해지면 구독 조회와 운영자 장비 관리 API를 진행한다. | [구독·라이선스](https://www.figma.com/design/PyjWm2nb4DMxKHL1V12sYx/MEDILUX?node-id=7-725) · [운영자 콘솔](https://www.figma.com/design/PyjWm2nb4DMxKHL1V12sYx/MEDILUX?node-id=7-780) |

## 먼저 맞출 API 계약

- **인증과 약국 범위.** 브라우저의 로그인 호출은 `POST /auth/session`, 세션 복원은 `GET /auth/session`, 약국 선택은 `PUT /auth/session/pharmacy`와 `{ "pharmacyId": "…" }`를 사용한다. 응답은 `{ user, pharmacies, pharmacy }`다. `pharmacy`가 비어 있는 동안 `user.role`에는 화면 타입에 맞는 기본값 `pharmacist`를 제공하며, 실제 업무 권한은 서버가 소속과 선택을 확인한다. 업무 경로에 선택된 `pharmacy.id`를 넣는다. 소속이 아닌 약국을 선택하면 `403`, 업무 자원을 조회하면 `404`다. 소속돼 있어도 브라우저 세션에서 선택하지 않은 약국의 업무 API는 `403`이다. 기존 `POST /auth/login`, `/auth/me`, `/pharmacies`는 Bearer 방식으로 계속 사용할 수 있다. [프론트 인증 API](https://github.com/Automated-Medication-Pouch-Inspection/AMPI-Frontend/blob/2cd18a5cfb4eb5b4ed22f71c8d1582657be37348/src/features/auth/api.ts)
- **포지 결과와 표시.** 서버의 포지 UUID를 프론트 상세 ID로 사용하고, 실제 순번은 화면에서 `#0142`처럼 표시한다. 서버 `anomaly`는 화면 `suspected`에 대응한다. `learning`과 `pattern_unconfirmed`는 UI에 필요한 별도 상태를 합의하고, `expectedCount`의 `null`을 프론트 타입에 반영한다. 검출 결과는 `0정`과 `판독 불가`를 구별한다. 상하 불일치는 `판독 불가`에 사유를 붙이는 방식으로 시작하고, 요약 카드에는 대표 이미지 한 장, 상세에는 확보된 양쪽 이미지를 표시한다. 비식별 처리가 완료된 이미지에만 주소를 제공한다. [프론트 검수 타입](https://github.com/Automated-Medication-Pouch-Inspection/AMPI-Frontend/blob/2cd18a5cfb4eb5b4ed22f71c8d1582657be37348/src/features/inspections/types.ts)
- **스냅샷과 재연결.** 첫 조회에서 스냅샷에 반영된 마지막 `seq`를 받아 그 이후부터 변경 내역을 읽는다. 첫 Preview에서 커서 기반 폴링으로 연결하고, 알림 지연을 측정한 뒤 같은 계약으로 SSE를 검토한다. 기존 이벤트 종류는 `inspection.created`, `inspection.judged`, `device.status`, `session.status`, `masking.status`다. 패턴 확정 후 초기 포지 결과가 바뀌면 변경된 포지를 갱신하는 이벤트도 필요하다. [프론트 실시간 이벤트](https://github.com/Automated-Medication-Pouch-Inspection/AMPI-Frontend/blob/2cd18a5cfb4eb5b4ed22f71c8d1582657be37348/src/features/inspections/realtimeEvents.ts)
- **판정과 이력.** 서버 `confirmed_error`·`false_alarm`을 프론트 `error`·`false-positive`에 대응시킨다. 결과에는 최신 포지와 미확인 건수를 반환한다. 판정자는 서버가 로그인 정보로 기록하고, 오류 유형과 판정 시각을 보존한다. 이력 응답은 `items`, `total`, `page`, `pageSize`, `range`를 제공하고 날짜 범위는 한국 시간 기준으로 계산한다. [프론트 판정 API](https://github.com/Automated-Medication-Pouch-Inspection/AMPI-Frontend/blob/2cd18a5cfb4eb5b4ed22f71c8d1582657be37348/src/features/inspections/api.ts)
- **오류 응답과 빈 응답.** 세션 복원 중 `401`은 비로그인 상태로 변환하고, 로그인 중 `401`은 자격 증명 오류로 표시한다. 로그인 상태에서 업무 요청이 `401`을 받으면 만료 안내를 표시한다. 프론트의 현재 `request()`는 오류 JSON 전체를 읽으며 판정 충돌은 본문의 `current`를 찾는다. FastAPI에서 `HTTPException(detail={...})`을 쓰면 `detail` 내부로 들어가므로, 공통 클라이언트에서 한 번만 변환하거나 서버에서 합의한 본문을 직접 제공한다. 로그아웃의 `204` 응답도 프론트가 빈 본문을 JSON으로 읽지 않도록 처리한다. [프론트 공통 API 클라이언트](https://github.com/Automated-Medication-Pouch-Inspection/AMPI-Frontend/blob/2cd18a5cfb4eb5b4ed22f71c8d1582657be37348/src/lib/api/client.ts)

로컬은 Vite 프록시로, Vercel Preview는 프론트 프로젝트의 rewrite로 `/api/v1`을 백엔드에 전달하는 구성을 사용한다. 브라우저에서는 상대 주소 `/api/v1`로 요청하고, 백엔드의 `MEDILUX_CORS_ORIGINS`에는 프론트 출처를 정확히 등록한다. 별도 포트로 직접 호출하는 로컬 환경이라면 양쪽을 같은 호스트명으로 맞추고 `credentials: 'include'`를 설정한다. 쿠키로 로그인하거나 데이터를 바꾸는 요청은 서버가 `Origin`을 검사한다. [Vite 프록시](https://vite.dev/config/server-options#server-proxy) · [Vercel rewrites](https://vercel.com/docs/routing/rewrites)

## 실시간 검수 API

두 경로 모두 로그인과 약국 접근 권한이 필요하다. 경로에 들어가는 약국 ID와 커서는 약국 전환 시 함께 갱신한다.

| 경로 | 주요 응답 |
| --- | --- |
| `GET /api/v1/pharmacies/{pharmacy_id}/inspection-feed/snapshot?limit=50` | `lastSeq`, 장비 ID와 이름 및 현재 검수 세션을 담은 `devices`, 최신순 `inspections`, 약국 전체 `unconfirmedCount` |
| `GET /api/v1/pharmacies/{pharmacy_id}/inspection-feed/events?afterSeq=0&limit=50` | 오름차순 `events`, 마지막 이벤트의 `nextSeq`, 이어서 받을 이벤트가 있는지 나타내는 `hasMore` |

먼저 스냅샷을 적용한 뒤 `lastSeq`를 `afterSeq`로 보내 변경을 읽는다. 프론트는 이벤트를 반영한 다음 커서를 `nextSeq`로 이동한다. `hasMore`가 참이면 바로 다음 페이지를 읽는다. 연결이 끊기면 마지막으로 반영한 커서부터 재개한다. 커서가 약국의 현재 순번보다 커서 `409`가 오면 스냅샷을 다시 받는다.

| 이벤트 | 반영 방법 |
| --- | --- |
| `inspection.created` | 새 약포지의 `inspection`을 ID로 추가한다. |
| `inspection.updated` | 패턴 확정이나 세션 종료로 바뀐 포지를 같은 ID로 갱신한다. 약사 판정 `version`은 그대로일 수 있으므로 이벤트의 `seq`를 기준으로 반영한다. |
| `inspection.judged` | 판정 저장 후의 `inspection`으로 갱신한다. `version`은 누적 약사 판정 횟수다. |
| `session.status` | `deviceId`에 해당하는 장비의 세션을 갱신한다. 대기 시 `waiting-capture`, 패턴 학습 중 `pattern-missing`, 확정 후 `inspecting`을 보낸다. |

모든 이벤트에는 `seq`, `occurredAt`, `unconfirmedCount`가 있다. 한 변경 요청에서 여러 이벤트가 생기면 같은 트랜잭션에서 저장하며, 그 요청이 반영된 뒤의 미확인 수를 보낸다. 장비 상태와 마스킹의 실시간 신호는 추후 장비 연동에서 제공한다.

현재 프론트의 가상 이벤트 처리기에 `inspection.updated` 분기를 추가해야 한다. 포지가 판독 준비 중이거나 패턴이 미확정이면 `aiResult`는 `null`이고 `status`에는 `learning` 또는 `pattern_unconfirmed`가 들어간다. `expectedCount`도 `null`일 수 있다. `capturedAt`은 현재 서버가 포지 결과를 받은 시각을 사용한다. 재판정까지 연결할 때는 판정 타입에 `unverifiable`도 반영한다. [프론트 이벤트 타입](https://github.com/Automated-Medication-Pouch-Inspection/AMPI-Frontend/blob/develop/src/features/inspections/realtimeEvents.ts)

DB에는 `alembic upgrade head`로 실시간 피드와 판정 메타데이터 마이그레이션을 적용한다. 마이그레이션 전에 저장된 포지와 판정은 조회에 포함된다. 저장된 기존 이벤트도 새 선택 필드가 비어 있는 응답으로 읽힌다.

## 상세·판정·이력 API

아래 경로는 모두 `/api/v1/pharmacies/{pharmacy_id}/inspections`를 기준으로 한다. 쿠키 세션은 해당 약국을 먼저 선택해야 한다. 판정과 재판정은 현재 서버의 약국 소속 권한을 적용한다. 재판정의 별도 역할·시간 제한은 프론트 계획에서 팀 확인 대상으로 남아 있다.

| 경로 | 계약 |
| --- | --- |
| `GET /{pouch_id}` | 포지·판정 이력과 `prevId`, `nextId`를 반환한다. 직전·직후는 같은 장비의 같은 한국 날짜에서 시간순으로 조회한다. 현재 `capturedAt`은 서버 수신 시각이다. |
| `POST /{pouch_id}/judgment` | `decision`, `errorType`, `memo`, `actionDone`, `version`, `idempotencyKey`를 받는다. 실제 오류에는 프론트 폼과 같이 오류 유형이 필수다. 성공 시 `{ inspection, unconfirmedCount }`를 반환한다. 버전이 다르면 `409`와 최상위 `current`를 반환한다. |
| `GET /` | 실제 URL 끝의 슬래시는 생략한다. `period`, `deviceId`, `aiResult`, `decision`, `errorType`, `unconfirmedOnly`, `page`, `pageSize`로 조회한다. 응답은 `{ items, total, page, pageSize, range: { from, to } }`다. 최신순으로 정렬하고 마지막을 넘은 페이지는 마지막 페이지로 맞춘다. |

응답이 유실된 판정은 같은 키와 내용으로 다시 보내면 된다. 서버는 포지·판정자별로 요청 키를 보관하고 기존 기록과 이벤트를 중복 생성하지 않으며, 그 시점의 최신 포지와 미확인 건수를 돌려준다. 같은 키로 내용을 바꾸면 `409 judgment_idempotency_key_reused`다. 조치 완료로 기록된 판정에는 해당 판정 시각인 `actionDoneAt`을 제공한다. 오류 유형이 저장되기 전에 작성된 판정에는 `errorType: null`을 반환한다.

프론트에서 `features/inspections/api.ts`와 상세·인접 포지 조회를 실제 API에 연결한다. 공통 클라이언트의 기본 경로를 `/api/v1`에 맞추고 이력에서 값이 없는 필터는 쿼리에서 생략한다. 화면에서 미확인 여부를 계산할 때는 `learning`을 제외하고 `anomaly`, `unreadable`, `pattern_unconfirmed` 중 약사 판정이 없는 건만 포함한다. 집계에는 서버의 `unconfirmedCount`를 사용한다. [프론트 검수 API](https://github.com/Automated-Medication-Pouch-Inspection/AMPI-Frontend/blob/2cd18a5cfb4eb5b4ed22f71c8d1582657be37348/src/features/inspections/api.ts)

## Swagger 검증 순서

1. 로컬 `/docs`를 열고 `POST /api/v1/auth/login`에서 테스트 계정으로 호출한다.
2. 응답의 `access_token`을 **Authorize**에 입력한다. `/api/v1/auth/me`와 `/api/v1/pharmacies`를 호출하고 약국과 장비 ID를 확인한다.
3. 새 검수 세션을 만든 뒤 포지 등록 API에 정상·이상·판독 불가 예시를 보내고, 세션 결과와 미확인 목록을 확인한다.
4. 구현한 기능마다 인증·권한 오류, 포지 재전송, 판정 충돌을 OpenAPI 응답에 추가하고 실제 응답과 일치하는지 검사한다. Preview의 `/docs`와 `/openapi.json`에서도 같은 절차로 확인한다.
