# AMPI V1 프론트·백엔드 연동 순서

프론트 기준은 `develop` 커밋 `2cd18a5`다. 릴리스 PR #10에는 로그인·약국 선택, 실시간 검수, 포지 판정·재판정, 검수 이력, 장비 상태, 계정 관리가 들어 있다. 각 화면은 가상 API와 저장소를 사용한다. 아래 경로와 변경 내용은 연동 제안이다. 실제로 호출할 수 있는 경로와 스키마는 실행 환경의 OpenAPI에 표시된다. [프론트 릴리스 PR #10](https://github.com/Automated-Medication-Pouch-Inspection/AMPI-Frontend/pull/10)

| 순서 | 대상 | 백엔드와 프론트 연동 작업 | 완료 조건 |
| --- | --- | --- | --- |
| 1 | Swagger와 공통 계약 | 기존 `/docs`와 `/openapi.json`을 사용한다. `/api/v1` 기준 URL, 인증 방식, 공통 오류 응답과 필드 변환 위치를 정한다. 기능별 API에 요청·응답 예시와 실제로 반환하는 오류를 함께 등록한다. | 양쪽에서 같은 OpenAPI로 요청을 만들고, Preview에서 로그인부터 인증이 필요한 조회까지 직접 실행할 수 있다. |
| 2 | 로그인·약국 선택(S-01·S-02) | 백엔드는 `/auth/session`에 프론트 `Session` 구조와 쿠키 로그인을 추가했다. 프론트 API의 가상 호출을 교체하고 약국 변경 시 기존 약국의 화면 데이터와 실시간 연결을 비운다. | 소속이 한 곳이면 바로 진입하고 여러 곳이면 선택 화면이 열린다. 새로고침, 로그아웃, 세션 만료, 접근 권한 없음이 합의한 동작을 따른다. |
| 3 | 실시간 검수·장비 상태(S-03·S-06) | 테스트 포지 등록 API로 결과를 넣고 장비, 최신 포지, 미확인 수가 들어 있는 초기 스냅샷을 연결한다. 이후 이벤트는 `seq`와 함께 받는다. 장비 상세의 버전·마지막 촬영 정보도 조회한다. | 테스트 포지 한 건이 화면에 나타나고, 중간에 연결을 끊었다 돌아와도 알림이 누락되거나 중복되지 않는다. |
| 4 | 상세·판정·이력(S-04·S-05) | 포지 상세, 판정 저장·재판정, 이전 판정, 기간·장비·판정 필터와 페이지를 맞춘다. 판정에는 `version`과 중복 방지 키를 적용하고, 버전 충돌 시 `409`에 최신 포지를 반환한다. | 두 약사가 동시에 저장하면 뒤 요청이 최신 판정을 보고 재확인한다. 이미 처리된 요청을 재시도해도 동일한 판정이 중복 기록되지 않는다. 이력에서 상세를 보고 돌아오면 조건과 페이지가 유지된다. |
| 5 | Roboflow·상하 카메라 | 비식별 사진 한 장으로 모델의 검출 수량과 위치를 기존 검수 흐름에 연결한다. 실제 Edge에서는 같은 포지의 상하 사진을 `session_id + sequence_number`로 묶고, 장비 인증과 재전송을 붙인다. | 단일 사진 추론부터 저장·화면 표시까지 된다. 같은 포지의 상하 수량이 다르면 미확인에 표시되고, 재전송해도 포지는 한 건이다. |
| 6 | 비밀번호 재설정·계정 관리(S-01R·S-09) | 관리약사 권한, 초대·재발송·취소·수락, 역할·활성 상태, 비밀번호 재설정과 메일 발송을 연결한다. | 만료 링크가 거부되고, 마지막 관리약사를 비활성화하거나 강등할 수 없다. |
| 7 | GPT·Claude 패턴 보조 | 기존 규칙으로 확정하기 어려운 세션에 한해 수량과 물리적 순번을 보내 후보를 구한다. 서버에서 후보를 다시 검증한다. | 보조 호출 지연·실패와 관계없이 다음 포지 처리가 진행된다. |

1~4의 화면 연동은 카메라 없이 진행할 수 있다. 5의 사진 기반 모델 실험도 비식별 샘플이 있으면 병행할 수 있다. Preview는 PostgreSQL 마이그레이션과 테스트용 약국·장비·계정을 준비한 뒤 검증한다.

## 먼저 맞출 API 계약

- **인증과 약국 범위.** 브라우저의 로그인 호출은 `POST /auth/session`, 세션 복원은 `GET /auth/session`, 약국 선택은 `PUT /auth/session/pharmacy`와 `{ "pharmacyId": "…" }`를 사용한다. 응답은 `{ user, pharmacies, pharmacy }`다. `pharmacy`가 비어 있는 동안 `user.role`에는 화면 타입에 맞는 기본값 `pharmacist`를 제공하며, 실제 업무 권한은 서버가 소속과 선택을 확인한다. 업무 경로에 선택된 `pharmacy.id`를 넣는다. 소속이 아닌 약국을 선택하면 `403`, 업무 자원을 조회하면 `404`다. 소속돼 있어도 브라우저 세션에서 선택하지 않은 약국의 업무 API는 `403`이다. 기존 `POST /auth/login`, `/auth/me`, `/pharmacies`는 Bearer 방식으로 계속 사용할 수 있다. [프론트 인증 API](https://github.com/Automated-Medication-Pouch-Inspection/AMPI-Frontend/blob/2cd18a5cfb4eb5b4ed22f71c8d1582657be37348/src/features/auth/api.ts)
- **포지 결과와 표시.** 서버의 포지 UUID를 프론트 상세 ID로 사용하고, 실제 순번은 화면에서 `#0142`처럼 표시한다. 서버 `anomaly`는 화면 `suspected`에 대응한다. `learning`과 `pattern_unconfirmed`는 UI에 필요한 별도 상태를 합의하고, `expectedCount`의 `null`을 프론트 타입에 반영한다. 검출 결과는 `0정`과 `판독 불가`를 구별한다. 상하 불일치는 `판독 불가`에 사유를 붙이는 방식으로 시작하고, 요약 카드에는 대표 이미지 한 장, 상세에는 확보된 양쪽 이미지를 표시한다. 비식별 처리가 완료된 이미지에만 주소를 제공한다. [프론트 검수 타입](https://github.com/Automated-Medication-Pouch-Inspection/AMPI-Frontend/blob/2cd18a5cfb4eb5b4ed22f71c8d1582657be37348/src/features/inspections/types.ts)
- **스냅샷과 재연결.** 첫 조회에서 스냅샷에 반영된 마지막 `seq`를 받아 그 이후부터 변경 내역을 읽는다. 첫 Preview에서 커서 기반 폴링으로 연결하고, 알림 지연을 측정한 뒤 같은 계약으로 SSE를 검토한다. 기존 이벤트 종류는 `inspection.created`, `inspection.judged`, `device.status`, `session.status`, `masking.status`다. 패턴 확정 후 초기 포지 결과가 바뀌면 변경된 포지를 갱신하는 이벤트도 필요하다. [프론트 실시간 이벤트](https://github.com/Automated-Medication-Pouch-Inspection/AMPI-Frontend/blob/2cd18a5cfb4eb5b4ed22f71c8d1582657be37348/src/features/inspections/realtimeEvents.ts)
- **판정과 이력.** 서버 `confirmed_error`·`false_alarm`을 프론트 `error`·`false-positive`에 대응시킨다. 결과에는 최신 포지와 미확인 건수를 반환한다. 판정자는 서버가 로그인 정보로 기록하고, 오류 유형과 판정 시각을 보존한다. 이력 응답은 `items`, `total`, `page`, `pageSize`, `range`를 제공하고 날짜 범위는 한국 시간 기준으로 계산한다. [프론트 판정 API](https://github.com/Automated-Medication-Pouch-Inspection/AMPI-Frontend/blob/2cd18a5cfb4eb5b4ed22f71c8d1582657be37348/src/features/inspections/api.ts)
- **오류 응답과 빈 응답.** 세션 복원 중 `401`은 비로그인 상태로 변환하고, 로그인 중 `401`은 자격 증명 오류로 표시한다. 로그인 상태에서 업무 요청이 `401`을 받으면 만료 안내를 표시한다. 프론트의 현재 `request()`는 오류 JSON 전체를 읽으며 판정 충돌은 본문의 `current`를 찾는다. FastAPI에서 `HTTPException(detail={...})`을 쓰면 `detail` 내부로 들어가므로, 공통 클라이언트에서 한 번만 변환하거나 서버에서 합의한 본문을 직접 제공한다. 로그아웃의 `204` 응답도 프론트가 빈 본문을 JSON으로 읽지 않도록 처리한다. [프론트 공통 API 클라이언트](https://github.com/Automated-Medication-Pouch-Inspection/AMPI-Frontend/blob/2cd18a5cfb4eb5b4ed22f71c8d1582657be37348/src/lib/api/client.ts)

로컬은 Vite 프록시로, Vercel Preview는 프론트 프로젝트의 rewrite로 `/api/v1`을 백엔드에 전달하는 구성을 사용한다. 브라우저에서는 상대 주소 `/api/v1`로 요청하고, 백엔드의 `MEDILUX_CORS_ORIGINS`에는 프론트 출처를 정확히 등록한다. 별도 포트로 직접 호출하는 로컬 환경이라면 양쪽을 같은 호스트명으로 맞추고 `credentials: 'include'`를 설정한다. 쿠키로 로그인하거나 데이터를 바꾸는 요청은 서버가 `Origin`을 검사한다. [Vite 프록시](https://vite.dev/config/server-options#server-proxy) · [Vercel rewrites](https://vercel.com/docs/routing/rewrites)

## Swagger 검증 순서

1. 로컬 `/docs`를 열고 `POST /api/v1/auth/login`에서 테스트 계정으로 호출한다.
2. 응답의 `access_token`을 **Authorize**에 입력한다. `/api/v1/auth/me`와 `/api/v1/pharmacies`를 호출하고 약국과 장비 ID를 확인한다.
3. 새 검수 세션을 만든 뒤 포지 등록 API에 정상·이상·판독 불가 예시를 보내고, 세션 결과와 미확인 목록을 확인한다.
4. 구현한 기능마다 인증·권한 오류, 포지 재전송, 판정 충돌을 OpenAPI 응답에 추가하고 실제 응답과 일치하는지 검사한다. Preview의 `/docs`와 `/openapi.json`에서도 같은 절차로 확인한다.
