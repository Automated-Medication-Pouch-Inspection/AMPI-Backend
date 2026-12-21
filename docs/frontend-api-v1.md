# AMPI V1 Swagger

API 명세는 백엔드 코드에서 생성하는 OpenAPI를 기준으로 한다. [Swagger UI](http://127.0.0.1:8000/docs)에서 인증, 실시간 검수, 약사 판정, 이력, 장비 API의 요청·응답과 상태 코드를 확인한다. [OpenAPI JSON](http://127.0.0.1:8000/openapi.json)을 내려받으면 동일한 명세를 공유할 수 있다.

Swagger에서 직접 호출할 때는 `POST /api/v1/auth/login`으로 테스트 계정의 토큰을 받아 **Authorize → HTTPBearer**에 등록한다. `GET /api/v1/pharmacies`에서 약국 ID를 확인하고 업무 요청을 실행한다. 프론트 브라우저는 `POST /api/v1/auth/session`으로 쿠키 세션을 시작한다.

화면별 우선순위와 남은 연동은 [프론트·백엔드 연동 순서](frontend-integration-v1.md)를 참고한다.
