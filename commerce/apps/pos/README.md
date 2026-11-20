# POS 화면 · A

식당 직원이 쓰는 매장 POS(`/pos/{seller_id}/...`, `routes_pos.py`)의 Jinja2 템플릿이다. 사장님 웹과 같은 직원 로그인 세션을 쓰고, JSON 호출(`/pos/{s}/api/...`)은 그 세션의 CSRF 토큰을 `X-CSRF-Token` 헤더로 보낸다. 주문·결제·마감 로직은 `pos_service.py`·`pos_db.py`에 있고, 결제가 끝난 주문서는 A 주문 1건이 되어 기존 outbox로 B에 간다.

- `layout.html`: 15형 터치 일체형 POS 기기 그림(`../static/device.css`·`device.js`: 측면 카드 리더기, 뒷면 손님 화면, 영수증 프린터, 현금 서랍, 전원·부팅·소리·"화면만 보기") 안에 1280×800 화면을 그린다. 전부 연출이고 실제 단말·결제와 연결되지 않는다.
- `floor.html` (`/`, `/takeout`): 테이블 현황판. 사장님이 저장한 배치도(`_plan.html`, `floorplan.css`)를 그대로 그리고, 선불 매장은 카운터 주문(호출 번호) 버튼이 있다.
- `ticket.html` (`/tables/{table_no}`, `/tickets/{ticket_id}`): 주문서. 메뉴·옵션 담기, 요청사항, 추천 띠(담은 메뉴에 맞춘 'AI 같이 주문'·같이 주문·인기), 주방 전송, 결제(카드·현금·간편결제·계좌이체, 나눠 내기, 할인), 테이블 이동, 취소. 손님 정보는 받지 않는다: 적립 번호·회원·포인트·학습 동의가 없다(D0036, 2026-11-17 회의).
- `kitchen.html` (`/kitchen`): 주방 화면. 메뉴를 누르면 나간 것으로 표시하고 20초마다 새로 고친다.
- `receipt.html` (`/receipts/{ticket_id}`): 영수증(일련번호)과 결제 취소(환불).
- `close.html` (`/close`, POST): 일일 마감. 하루 합계를 남기고 이 PC에서 맞춤 학습(`personalization.start`)을 돌린 결과를 보여 준다.

화면 안쪽 모양은 `../static/pos.css`, 공통 토큰은 `tokens.css`(가게 설정의 화면 색이 브랜드 색을 바꾼다). 글꼴 Pretendard는 jsDelivr CDN에서 불러오고 실패하면 시스템 글꼴로 대체된다. 테스트는 `commerce/services/merchant_api/tests/test_pos.py`.
