"""Synthetic cafes for the POS version: six stores, their menus, point-card members, walk-in
guests and months of counter orders, all written through pos_service (open an order, take the
lines, pay at the counter or the kiosk, hand it over), so every paid order is an ordinary
completed A order whose purchase_event reaches B through the outbox, exactly as a live sale would.

The industry is fixed to cafes (team decision 2026-10-27, after the professor's midterm comment).
Each store is modelled on a real cafe near the school, renamed, with its menu taken from that
cafe's public menu (names, prices, signature drinks) and its concept (a five-floor roastery with
a city view, a takeout coffee chain at the station exit, a bakery with a terrace, a dim dessert
cafe that pours beer at night, a hotel lobby filter-coffee bar, a small new drip-coffee shop).
Descriptions are ours; nothing is copied from reviews.

What makes the history learnable: members come back on a rhythm (daily commuters, weekly,
monthly), each has a favourite drink section, two or three favourite drinks and often a
favourite bake; a party orders a drink per guest plus a dessert or two; every store has things
ordered together (아인슈페너 + 브루키, 아메리카노 + 소금빵, 레몬커피 + 티그레, ...); one menu is
added late in the period (a seasonal drink with little history: the case where the shared text
model helps most); whole cakes, bean bags and other gifts sell rarely. Walk-ins have no member
id; each walk-in order is its own customer for B.

Every store takes orders at the counter and pays first (call numbers), with a kiosk next to the
counter (STYLE), and has its own floor plan (PLANS: floors, a roastery, a terrace, a room, bar
seats along the window). The owner can change all of it later in the floor editor and settings.

Everything is invented (data.md §6). The end time is fixed (DEFAULT_NOW) so two machines make
the same data; `--now today` ends the history at the current minute for a live demo (orders
still at the counter if the store is open). Phone numbers are generated, and stored only as
salted hashes.

    python -m commerce.services.merchant_api.restaurant_dataset --stores 6 [--now today] [--export DIR]
"""
from __future__ import annotations

import argparse
import datetime as dt
import hmac
import json
import os
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from commerce.services.merchant_api import pos_options
from commerce.services.merchant_api import (accounts_db, accounts_service, fulfillment, orders_db, orders_service, pos_db,
                                            pos_layout, pos_service as pos, shop_db, social_db)
from commerce.services.merchant_api.platform_dataset import export_seller_input

KST = pos.KST
DEFAULT_NOW = dt.datetime(2026, 10, 10, 6, 30, tzinfo=dt.timezone.utc)  # 15:30 KST on a Saturday, a busy afternoon
PASSWORD = "demo-pass-1234"
OWNER = "owner-{n}"  # one login per store: owner-1 for merchant-1, owner-2 for merchant-2, ...
VAR = Path(__file__).resolve().parents[2] / "deploy" / "var"
RARE_PRICE = 15000  # whole cakes, bean bags: bought now and then, not with every coffee


@dataclass
class Cafe:
    key: str
    name: str
    reg_no: str
    intro: str
    hours: str
    menu: list[tuple[str, str, int, str, str]]                 # id, title, price, section, description
    mains: tuple[str, ...]                                      # sections a guest picks one of (the drinks)
    pairs: list[tuple[str, str]] = field(default_factory=list)  # ordered together
    new_item: Optional[str] = None
    photo_of: dict[str, str] = field(default_factory=dict)      # menu id -> photo file in PHOTOS (without .jpg)
    late: tuple[str, ...] = ()                                  # sold only from LATE_FROM (beer in the evening)
    members: int = 70
    per_day: tuple[int, int] = (18, 26)                         # orders per weekday (min, max)
    lunch_share: float = 0.5                                    # share of guests in the first slot
    takeout_share: float = 0.3
    kiosk_share: float = 0.7                                    # orders taken at the kiosk rather than the counter
    history_days: int = 90
    slots: tuple[tuple[float, float], ...] = ((9.5, 13.5), (13.5, 19.5))  # KST hours: morning to lunch, afternoon


LATE_FROM = 18.0


def _cafe(key: str, name: str, reg_no: str, intro: str, hours: str, rows: list[tuple], **kw: Any) -> Cafe:
    """rows: (id, title, price, section, description, photo)."""
    return Cafe(key, name, reg_no, intro, hours, [r[:5] for r in rows], photo_of={r[0]: r[5] for r in rows}, **kw)


STORES: list[Cafe] = [
    _cafe("corners", "코너스 DDP점", "123-45-67890",
          "1층 로스팅실에서 직접 볶은 원두로 내려요. 주문은 2층, 5층까지 통창으로 DDP와 도시가 내려다보이는 대형 카페.",
          "10:00~23:00",
          [("kn-americano", "아메리카노", 5500, "커피", "1층 로스팅실에서 직접 볶은 하우스 블렌드로 내린 진하고 고소한 아메리카노", "americano"),
           ("kn-latte", "카페라떼", 6000, "커피", "하우스 블렌드 에스프레소에 우유를 부드럽게 더한 라떼", "latte"),
           ("kn-vanilla", "바닐라빈 라떼", 6500, "커피", "바닐라빈을 직접 우려 만든 시럽의 달콤한 라떼", "iced-latte"),
           ("kn-flatwhite", "플랫화이트", 6000, "커피", "리스트레토 두 샷에 얇은 우유 거품, 커피 맛이 진한 라떼", "flat-white"),
           ("kn-einspanner", "아인슈페너", 6800, "커피", "진한 에스프레소 위에 손으로 휘핑한 크림을 두껍게 올린 시그니처", "einspanner"),
           ("kn-coldbrew", "콜드브루", 6000, "커피", "직접 로스팅한 원두를 16시간 찬물로 내린 콜드브루", "coldbrew"),
           ("kn-handdrip", "오늘의 핸드드립", 7500, "커피", "매일 바꾸는 싱글오리진 원두를 한 잔씩 핸드드립으로", "pour-over"),
           ("kn-decaf", "디카페인 아메리카노", 6000, "커피", "카페인을 뺀 콜롬비아 원두로 내린 아메리카노", "long-black"),
           ("kn-lemonade", "레몬에이드", 6500, "음료", "생레몬을 짜 넣은 상큼한 탄산 레몬에이드", "lemonade"),
           ("kn-grapefruit", "자몽에이드", 6500, "음료", "자몽 과육을 듬뿍 넣은 쌉싸름한 에이드", "grapefruit-ade"),
           ("kn-lemontea", "레몬티", 6000, "음료", "직접 담근 레몬청으로 만든 따뜻한 차", "citrus-tea"),
           ("kn-milktea", "얼그레이 밀크티", 6500, "음료", "얼그레이 찻잎을 우유에 진하게 우린 밀크티", "milk-tea"),
           ("kn-matcha", "말차라떼", 6500, "음료", "제주 말차를 곱게 풀어 우유와 섞은 라떼", "matcha-latte"),
           ("kn-choco", "초콜릿 라떼", 6500, "음료", "다크 초콜릿을 녹여 만든 진한 초콜릿 음료", "hot-chocolate"),
           ("kn-brookie", "브루키", 5500, "디저트", "브라우니 반죽 위에 쿠키 반죽을 얹어 구운 꾸덕한 디저트", "brownie"),
           ("kn-basque", "바스크 치즈케이크", 7500, "디저트", "겉은 진하게 그을리고 속은 크리미한 치즈케이크 한 조각", "basque-cheesecake"),
           ("kn-tiramisu", "티라미수", 7000, "디저트", "하우스 에스프레소를 적신 마스카포네 티라미수", "tiramisu"),
           ("kn-carrot", "당근케이크", 7000, "디저트", "크림치즈 프로스팅과 호두를 넣은 당근케이크", "carrot-cake"),
           ("kn-croissant", "버터 크루아상", 4500, "베이커리", "프랑스 버터로 겹겹이 구운 크루아상", "croissant"),
           ("kn-saltbread", "소금빵", 3800, "베이커리", "버터를 품고 구운 겉은 바삭, 속은 촉촉한 소금빵", "salt-bread"),
           ("kn-scone", "플레인 스콘", 4500, "베이커리", "버터 향 가득한 스콘과 딸기잼", "scone"),
           ("kn-financier", "휘낭시에", 3000, "베이커리", "태운 버터와 아몬드 가루로 구운 휘낭시에", "financier-2"),
           ("kn-chestnut", "밤 크림 라떼", 7000, "커피", "군밤을 갈아 만든 크림을 올린 라떼, 가을 한정 신메뉴", "chestnut-latte")],
          mains=("커피", "음료"),
          pairs=[("kn-einspanner", "kn-brookie"), ("kn-americano", "kn-basque"), ("kn-latte", "kn-croissant"),
                 ("kn-handdrip", "kn-financier"), ("kn-milktea", "kn-tiramisu"), ("kn-lemonade", "kn-scone")],
          new_item="kn-chestnut", members=90, per_day=(34, 48), lunch_share=0.35, takeout_share=0.25, kiosk_share=0.6,
          slots=((10.3, 14.0), (14.0, 22.3))),
    _cafe("milip", "밀립커피", "234-56-78901",
          "동대문역사문화공원역 7번 출구 바로 앞. 바깥 키오스크로 주문하고 바로 받아 가는 테이크아웃 커피.",
          "07:30~22:00",
          [("ml-americano", "아메리카노", 2500, "커피", "원두를 골라 내리는 아메리카노 (브라질·과테말라·케냐AA·에티오피아 구지)", "americano"),
           ("ml-latte", "카페라떼", 3500, "커피", "고소한 블렌드 원두와 우유의 기본 라떼", "latte"),
           ("ml-drawlatte", "드로우라떼", 4200, "커피", "우유 위에 에스프레소를 천천히 부어 층이 보이는 라떼", "layered-latte"),
           ("ml-condensed", "연유라떼", 4500, "커피", "연유의 달콤함이 진한 베트남식 라떼", "almond-latte"),
           ("ml-onyx", "오닉스라떼", 4500, "커피", "흑당 시럽과 진한 에스프레소로 만든 검은 라떼", "caramel-latte"),
           ("ml-einspanner", "아인슈페너", 4500, "커피", "에스프레소 위에 달콤한 크림을 올린 아인슈페너", "einspanner-2"),
           ("ml-sesame", "흑임자크림라떼", 4500, "커피", "고소한 흑임자 크림을 올린 아이스 라떼", "iced-latte-2"),
           ("ml-sesame-oat", "흑임자오트라떼", 5300, "커피", "오트 밀크와 흑임자로 만든 고소한 라떼", "flat-white-2"),
           ("ml-milip", "밀립라떼", 4200, "밀립라떼", "가게 이름을 건 시그니처, 우유와 크림을 반씩 넣은 달콤한 커피 라떼", "iced-latte"),
           ("ml-choco", "초코 밀립라떼", 4200, "밀립라떼", "진한 초코 소스로 만든 밀립라떼", "chocolate-drink"),
           ("ml-matcha", "말차 밀립라떼", 4200, "밀립라떼", "말차를 넣어 쌉싸름하게 만든 밀립라떼", "matcha-latte"),
           ("ml-milktea", "밀크티 밀립라떼", 4200, "밀립라떼", "홍차를 진하게 우린 밀크티 밀립라떼", "milk-tea-2"),
           ("ml-matcha-spanner", "말차슈페너", 4500, "말차·티", "말차 라떼 위에 크림을 두껍게 올린 말차 아인슈페너", "matcha-latte"),
           ("ml-uji", "교토 우지말차", 4800, "말차·티", "교토 우지 말차로 진하게 만든 말차 라떼", "matcha-latte"),
           ("ml-citrus-matcha", "청귤말차", 4200, "말차·티", "청귤청과 말차를 섞은 상큼한 차", "citrus-tea"),
           ("ml-earlgrey", "얼그레이 하이피치", 4500, "말차·티", "얼그레이 찻잎과 복숭아를 우린 아이스티", "iced-tea"),
           ("ml-hibiscus", "히비스커스 유자티", 3900, "말차·티", "히비스커스와 유자청의 새콤한 차", "hibiscus-tea"),
           ("ml-applemint", "청송사과민트티", 4200, "말차·티", "청송 사과와 민트를 우린 상쾌한 차", "black-tea-2"),
           ("ml-citrus-ade", "청귤에이드", 4500, "에이드", "제주 청귤청에 탄산을 더한 에이드", "citrus-ade"),
           ("ml-grapefruit", "자몽 에이드", 4300, "에이드", "자몽청에 탄산을 더한 에이드", "grapefruit-ade"),
           ("ml-lemon", "레몬 에이드", 4300, "에이드", "레몬청에 탄산을 더한 에이드", "lemonade"),
           ("ml-grape", "청포도 에이드", 4300, "에이드", "청포도청에 탄산을 더한 에이드", "sparkling-lemon"),
           ("ml-kale", "케일 포레스트 클렌즈", 4900, "클렌즈 주스", "케일·사과·바나나를 갈아 만든 그린 주스", "kale-juice"),
           ("ml-beet", "비트 루비 클렌즈", 4900, "클렌즈 주스", "비트·사과·레몬을 갈아 만든 붉은 주스", "beet-juice"),
           ("ml-carrot", "캐럿 선라이즈 클렌즈", 4900, "클렌즈 주스", "당근·오렌지·생강을 갈아 만든 주스", "orange-juice"),
           ("ml-pineapple", "파인애플 선샤인 클렌즈", 4900, "클렌즈 주스", "파인애플·망고·코코넛워터 주스", "pineapple-juice"),
           ("ml-whitecookie", "화이트 쿠키", 1500, "베이커리", "화이트초콜릿과 마카다미아를 넣은 쿠키", "cookie"),
           ("ml-chococookie", "초코쿠키", 1500, "베이커리", "초코칩을 듬뿍 넣은 쫀득한 쿠키", "choco-cookie"),
           ("ml-saltbread", "소금빵", 2900, "베이커리", "버터 풍미 가득한 소금빵", "salt-bread-2"),
           ("ml-bagel", "플레인 베이글", 2800, "베이커리", "쫄깃하게 구운 기본 베이글", "plain-bagel"),
           ("ml-tomato-bagel", "토마토 바질 베이글", 3200, "베이커리", "선드라이 토마토와 바질을 넣은 베이글", "plain-bagel-2"),
           ("ml-mentaiko-bagel", "명란 베이글", 3600, "베이커리", "명란 크림을 발라 구운 짭짤한 베이글", "cheese-bagel"),
           ("ml-jalapeno-bagel", "치즈 할라피뇨 베이글", 3600, "베이커리", "치즈와 할라피뇨를 넣은 매콤한 베이글", "bagel-cream-cheese"),
           ("ml-ciabatta", "마르게리따 치킨 치아바타", 5800, "샌드위치", "토마토·모차렐라·바질과 닭가슴살을 넣은 치아바타", "ciabatta-sandwich"),
           ("ml-baguette", "불고기 크림 바게트", 5800, "샌드위치", "불고기와 크림치즈를 넣은 바게트 샌드위치", "baguette-sandwich"),
           ("ml-croque", "크로크무슈", 4200, "샌드위치", "햄과 치즈, 베샤멜 소스를 올려 구운 토스트", "croque-monsieur"),
           ("ml-applecinnamon", "청송사과시나몬티", 4200, "말차·티", "청송 사과와 시나몬을 우린 따뜻한 차, 가을 신메뉴", "black-tea-3")],
          mains=("커피", "밀립라떼", "말차·티", "에이드", "클렌즈 주스"),
          pairs=[("ml-americano", "ml-saltbread"), ("ml-milip", "ml-chococookie"), ("ml-americano", "ml-croque"),
                 ("ml-condensed", "ml-whitecookie"), ("ml-kale", "ml-bagel"), ("ml-latte", "ml-ciabatta")],
          new_item="ml-applecinnamon", members=110, per_day=(42, 58), lunch_share=0.45, takeout_share=0.8, kiosk_share=0.85,
          slots=((7.6, 11.2), (11.5, 21.6))),
    _cafe("susanna", "수잔나커피", "345-67-89012",
          "아침 8시에 문 여는 충무로 베이커리 카페. 매일 굽는 소금빵과 브런치, 볕 좋은 테라스 자리가 있어요.",
          "08:00~21:00",
          [("sz-espresso", "에스프레소", 4500, "커피", "진하고 묵직한 에스프레소 한 잔", "espresso"),
           ("sz-americano", "아메리카노", 4900, "커피", "고소한 블렌드 원두의 아메리카노", "americano"),
           ("sz-longblack", "롱블랙", 4900, "커피", "물 위에 에스프레소를 부어 크레마를 살린 롱블랙", "long-black-2"),
           ("sz-latte", "카페라떼", 5500, "커피", "블렌드 에스프레소와 우유의 라떼", "latte"),
           ("sz-piccolo", "피콜로라떼 크림쇼콜라", 7400, "커피", "진한 에스프레소에 마스카포네 크림과 초콜릿을 올린 시그니처", "mocha-2"),
           ("sz-milktea", "로얄밀크티", 6500, "음료", "홍차를 우유에 끓여 낸 진한 로얄 밀크티", "milk-tea"),
           ("sz-matcha", "말차라떼", 6500, "음료", "슈퍼 말차로 만든 진한 말차라떼", "matcha-latte"),
           ("sz-strawberry", "딸기 라떼", 7900, "음료", "직접 담근 딸기청과 우유", "strawberry-latte"),
           ("sz-orangemango", "오렌지망고에이드", 7900, "음료", "직접 담근 오렌지·망고청으로 만든 에이드", "mango-ade"),
           ("sz-blueberry", "블루베리레몬에이드", 7900, "음료", "직접 담근 블루베리·레몬청 에이드", "blueberry-ade"),
           ("sz-saltbread", "소금빵", 4200, "베이커리", "크루아상처럼 결이 살아 있는 버터 소금빵", "salt-bread"),
           ("sz-nurungji", "누룽지 소금빵", 4500, "베이커리", "바닥을 누룽지처럼 바삭하게 구운 소금빵", "salt-bread-2"),
           ("sz-bagel", "수잔나 베이글", 8000, "베이커리", "크림치즈와 제철 과일을 듬뿍 넣은 시그니처 베이글", "bagel-cream-cheese"),
           ("sz-garlic", "통마늘바게트", 7400, "베이커리", "통마늘과 버터 소스를 듬뿍 바른 바게트", "garlic-baguette"),
           ("sz-canele", "까눌레", 3900, "베이커리", "겉은 캐러멜처럼 바삭하고 속은 촉촉한 까눌레", "canele"),
           ("sz-castella", "하트 카스테라", 9000, "베이커리", "하트 모양 틀에 구운 촉촉한 카스테라", "castella"),
           ("sz-basque", "바스크 치즈케이크 (홀)", 25000, "케이크", "진하게 구운 바스크 치즈케이크 한 판", "basque-cheesecake"),
           ("sz-strawberry-cake", "딸기 생크림 케이크 (홀)", 47700, "케이크", "생딸기와 생크림을 층층이 올린 홀케이크", "strawberry-cake"),
           ("sz-acai", "아사이볼", 17800, "브런치", "아사이베리에 딸기·바나나·망고·블루베리와 그래놀라를 올린 볼", "acai-bowl"),
           ("sz-salad", "닭가슴살 샐러드", 8900, "브런치", "닭가슴살과 제철 채소의 샐러드", "chicken-salad"),
           ("sz-stollen", "슈톨렌 (소)", 19900, "케이크", "크리스마스를 기다리며 한 조각씩 먹는 독일 빵, 시즌 신메뉴", "stollen")],
          mains=("커피", "음료", "브런치"),
          pairs=[("sz-piccolo", "sz-saltbread"), ("sz-americano", "sz-nurungji"), ("sz-latte", "sz-canele"),
                 ("sz-acai", "sz-blueberry"), ("sz-milktea", "sz-garlic"), ("sz-americano", "sz-bagel")],
          new_item="sz-stollen", members=100, per_day=(36, 50), lunch_share=0.5, takeout_share=0.45, kiosk_share=0.6,
          slots=((8.2, 12.5), (12.5, 20.5))),
    _cafe("beghall", "베그홀", "456-78-90123",
          "장충동 골목 안, 영화관처럼 불을 낮춘 디저트 카페. 혼자 작업하기 좋고 저녁 6시부터는 수제 맥주도 있어요.",
          "09:00~22:00",
          [("bg-americano", "아메리카노", 4500, "커피", "고소한 블렌드의 아메리카노", "americano"),
           ("bg-latte", "카페라떼", 5000, "커피", "블렌드 에스프레소와 우유의 라떼", "latte"),
           ("bg-lemoncoffee", "레몬커피", 6000, "커피", "레몬청과 탄산수 위에 에스프레소를 띄운 시그니처, 아샷추보다 상큼해요", "espresso-tonic-2"),
           ("bg-decaf", "디카페인 아메리카노", 5000, "커피", "카페인을 뺀 원두로 내린 아메리카노", "long-black"),
           ("bg-drip", "오늘의 드립커피", 6000, "커피", "그날 고른 원두를 핸드드립으로", "pour-over-2"),
           ("bg-matcha", "교토 말차라떼", 6800, "음료", "교토산 말차의 쌉싸름한 맛을 살린 라떼", "matcha-latte"),
           ("bg-milktea", "밀크티", 6000, "음료", "홍차를 진하게 우린 밀크티", "milk-tea"),
           ("bg-squash", "레몬스퀴시", 6000, "음료", "레몬을 통째로 갈아 넣은 새콤한 레몬 음료", "lemon-squash"),
           ("bg-tigre", "티그레", 4000, "디저트", "가운데에 초콜릿 가나슈를 채운 아몬드 피낭시에, 겉은 바삭 속은 쫀득", "tigre"),
           ("bg-financier", "휘낭시에", 3500, "디저트", "태운 버터 향이 진한 휘낭시에", "financier"),
           ("bg-fig-financier", "무화과 휘낭시에", 4000, "디저트", "무화과 조각을 넣어 구운 휘낭시에", "financier-2"),
           ("bg-levain", "르뱅쿠키", 4000, "디저트", "두툼하게 구운 뉴욕식 초코칩 쿠키", "levain-cookie"),
           ("bg-pudding", "커스터드 푸딩", 5000, "디저트", "캐러멜 소스를 얹은 단단한 옛날 푸딩", "pudding"),
           ("bg-scone", "스콘", 4000, "디저트", "버터 향 가득한 플레인 스콘", "scone-2"),
           ("bg-butterstick", "소금버터스틱", 3500, "디저트", "버터를 넣고 길게 구운 소금빵 스틱", "butter-stick"),
           ("bg-jambon", "잠봉버터스틱", 6500, "디저트", "잠봉 햄과 버터를 넣은 바게트 스틱", "jambon-beurre"),
           ("bg-focaccia", "포카치아 크림치즈 샌드위치", 8500, "샌드위치", "직접 구운 포카치아에 크림치즈와 채소를 넣은 샌드위치", "focaccia-sandwich"),
           ("bg-paleale", "페일에일", 7000, "맥주", "저녁 6시부터, 시트러스 향의 수제 페일에일", "pale-ale"),
           ("bg-ipa", "IPA", 7500, "맥주", "저녁 6시부터, 홉의 쌉쌀함이 진한 수제 IPA", "ipa"),
           ("bg-weizen", "바이젠", 7000, "맥주", "저녁 6시부터, 바나나 향이 부드러운 밀맥주", "weizen"),
           ("bg-pumpkin", "펌킨파이", 5500, "디저트", "단호박 필링을 채워 구운 파이, 가을 한정 신메뉴", "pumpkin-pie")],
          mains=("커피", "음료", "맥주"),
          pairs=[("bg-lemoncoffee", "bg-tigre"), ("bg-americano", "bg-financier"), ("bg-latte", "bg-levain"),
                 ("bg-milktea", "bg-scone"), ("bg-americano", "bg-focaccia"), ("bg-ipa", "bg-jambon")],
          new_item="bg-pumpkin", late=("bg-paleale", "bg-ipa", "bg-weizen"), members=60, per_day=(18, 28),
          lunch_share=0.45, takeout_share=0.2, kiosk_share=0.6, slots=((9.3, 13.5), (13.5, 21.6))),
    _cafe("chet", "커피chet", "567-89-01234",
          "호텔 1층의 스페셜티 필터커피 바. 시그니처 음료마다 쳇 베이커가 부른 노래 이름을 붙였어요.",
          "08:00~20:00",
          [("ct-almostblue", "ALMOST BLUE", 6500, "시그니처", "블루베리 콤포트 위에 우유와 에스프레소를 층층이 올린 라떼", "iced-latte-2"),
           ("ct-getlost", "LET'S GET LOST", 6500, "시그니처", "흑당 시럽과 시나몬 크림을 얹은 아이스 라떼", "cinnamon-latte-2"),
           ("ct-valentine", "MY FUNNY VALENTINE", 6500, "시그니처", "딸기청 우유 위에 바닐라 크림과 에스프레소를 올린 라떼", "strawberry-latte-2"),
           ("ct-timeafter", "TIME AFTER TIME", 6500, "시그니처", "솔티 캐러멜 크림을 올린 더블샷 라떼", "caramel-latte"),
           ("ct-chorok", "초록 (CHOROK)", 6500, "시그니처", "제주 말차에 쑥 크림을 올린 커피 없는 라떼", "matcha-latte"),
           ("ct-someone", "LIKE SOMEONE IN LOVE", 6000, "시그니처", "오렌지 껍질 향을 입힌 에스프레소 토닉", "espresso-tonic"),
           ("ct-notforme", "BUT NOT FOR ME", 6000, "시그니처", "다크 초콜릿과 에스프레소를 섞은 진한 모카", "mocha"),
           ("ct-anotheryou", "ANOTHER YOU", 6000, "시그니처", "연유 크림과 구운 견과를 얹은 아인슈페너", "einspanner-3"),
           ("ct-fallinlove", "FALL IN LOVE", 6000, "시그니처", "얼그레이 밀크 크림을 띄운 콜드브루", "coldbrew"),
           ("ct-strawberry-matcha", "딸기 말차", 6500, "말차", "딸기청 우유 위에 말차를 부은 라떼", "strawberry-matcha"),
           ("ct-blueberry-matcha", "블루베리 말차", 6500, "말차", "블루베리 콤포트와 말차 라떼", "blueberry-ade"),
           ("ct-filter", "오늘의 싱글오리진 필터", 7000, "필터커피", "매일 바뀌는 싱글오리진을 한 잔씩 내리는 필터커피", "pour-over"),
           ("ct-americano", "아메리카노", 5000, "커피", "달콤한 산미가 도는 하우스 블렌드 아메리카노", "americano"),
           ("ct-latte", "카페라떼", 5500, "커피", "하우스 블렌드 에스프레소와 우유의 라떼", "latte"),
           ("ct-blend-rest", "쉼표 블렌드 원두 200g", 12000, "원두", "고소함 뒤에 스톤프루트의 산미가 오는 블렌드 원두", "coffee-beans"),
           ("ct-blend-night", "푸른밤 블렌드 원두 200g", 14000, "원두", "깊고 풍부한 과일 향의 프루티 블렌드 원두", "coffee-beans"),
           ("ct-blend-dream", "꿈결 블렌드 원두 200g", 13000, "원두", "고소하게 시작해 과일 여운으로 끝나는 밸런스 블렌드 원두", "coffee-beans"),
           ("ct-dripbag", "드립백", 1900, "원두", "집에서 내려 마시는 하우스 블렌드 드립백 한 개", "drip-bag"),
           ("ct-canele", "바닐라 까눌레", 3800, "디저트", "바닐라빈을 넣어 구운 까눌레", "canele-2"),
           ("ct-pound", "레몬 파운드", 4500, "디저트", "레몬 글레이즈를 바른 촉촉한 파운드케이크", "pound-cake"),
           ("ct-cookie", "다크 초콜릿 쿠키", 3500, "디저트", "다크 초콜릿을 큼직하게 넣은 쿠키", "choco-cookie-2"),
           ("ct-autumn", "AUTUMN LEAVES", 6500, "시그니처", "군밤 크림과 메이플 시럽을 올린 라떼, 가을 한정 신메뉴", "chestnut-latte-2")],
          mains=("시그니처", "커피", "필터커피", "말차"),
          pairs=[("ct-almostblue", "ct-canele"), ("ct-filter", "ct-pound"), ("ct-americano", "ct-cookie"),
                 ("ct-filter", "ct-dripbag"), ("ct-timeafter", "ct-canele"), ("ct-notforme", "ct-cookie")],
          new_item="ct-autumn", members=70, per_day=(22, 32), lunch_share=0.5, takeout_share=0.35, kiosk_share=0.4,
          slots=((8.2, 12.0), (12.0, 19.6))),
    _cafe("pair", "cafe페어", "678-90-12345",
          "장충동의 작은 드립커피 집. 시나몬라떼와 스콘이 대표 메뉴고 반려견과 함께 와도 돼요. 이번 달에 문 열었어요.",
          "10:00~21:00",
          [("pr-americano", "아메리카노", 4500, "커피", "오페라·썸머 블렌드 중에서 골라 내리는 아메리카노", "americano"),
           ("pr-small-latte", "스몰라떼", 4800, "커피", "우유를 적게 넣어 커피 맛이 진한 작은 라떼", "flat-white-2"),
           ("pr-latte", "라떼", 5000, "커피", "블렌드 에스프레소와 우유의 라떼", "latte"),
           ("pr-vanilla", "바닐라라떼", 5500, "커피", "바닐라 시럽을 넣은 달콤한 라떼", "iced-latte"),
           ("pr-cinnamon", "시나몬라떼", 6000, "커피", "시나몬 향이 은은한 시그니처 라떼, 오트 밀크로 바꿀 수 있어요", "cinnamon-latte"),
           ("pr-almond", "아몬드라떼", 5500, "커피", "아몬드 밀크로 만든 고소한 라떼", "almond-latte"),
           ("pr-einspanner", "아인슈페너", 5500, "커피", "에스프레소 위에 크림을 올린 아인슈페너", "einspanner-3"),
           ("pr-coldbrew", "콜드브루", 5000, "커피", "찬물로 오래 내린 콜드브루", "coldbrew"),
           ("pr-filter", "필터 커피", 6500, "커피", "원두 향을 맡아 보고 골라 내리는 핸드드립", "pour-over-3"),
           ("pr-jujube", "대추라떼", 7000, "음료", "대추를 오래 고아 만든 페이스트에 우유를 섞은 라떼", "jujube-latte"),
           ("pr-raspberry", "라즈베리 페어", 5500, "음료", "라즈베리 퓨레와 우유 위에 크림을 올린 시그니처 음료", "strawberry-latte-2"),
           ("pr-chocolate", "초콜릿", 6000, "음료", "진한 초콜릿을 녹인 음료", "hot-chocolate-2"),
           ("pr-matcha", "말차라떼", 5500, "음료", "말차를 곱게 풀어 우유와 섞은 라떼", "matcha-latte"),
           ("pr-lemontea", "레몬차", 6000, "음료", "직접 담근 레몬청으로 만든 차", "citrus-tea"),
           ("pr-lemonade", "레몬에이드", 6000, "음료", "직접 담근 레몬청에 탄산을 더한 에이드", "lemonade"),
           ("pr-organic", "유기농차", 5500, "음료", "유기농 허브차 (캐모마일·페퍼민트·루이보스)", "black-tea"),
           ("pr-scone", "스콘 with 잼", 4500, "디저트", "이즈니 버터로 구운 플레인 스콘과 잼", "scone"),
           ("pr-earlgrey-scone", "얼그레이 스콘 with 오렌지잼", 5000, "디저트", "얼그레이 찻잎을 넣은 스콘과 오렌지잼", "scone-3"),
           ("pr-applecookie", "애플잼 쿠키", 3500, "디저트", "사과잼을 올려 구운 쿠키", "cookie-2"),
           ("pr-milktea", "[시즈널] 밀크티", 6500, "음료", "직접 끓인 로얄 밀크티, 가을 한정", "milk-tea-3")],
          mains=("커피", "음료"),
          pairs=[("pr-cinnamon", "pr-earlgrey-scone"), ("pr-americano", "pr-scone"), ("pr-filter", "pr-applecookie"),
                 ("pr-latte", "pr-scone")],
          new_item="pr-milktea", members=35, per_day=(12, 20), lunch_share=0.4, takeout_share=0.3, history_days=30,
          slots=((10.3, 14.0), (14.0, 20.6))),
]


# --- how each store works and what its floor looks like (24 x 14 grid cells) -----------------

STYLE = {  # service mode, table time limit (minutes, 0 none), takeout, colour theme, kiosk
    "corners": ("prepay", 0, True, "charcoal", True), "milip": ("prepay", 0, True, "teal", True),
    "susanna": ("prepay", 0, True, "terracotta", True), "beghall": ("prepay", 0, True, "plum", True),
    "chet": ("prepay", 0, True, "navy", True), "pair": ("prepay", 0, True, "olive", True),
}
PHOTOS = Path(__file__).resolve().parents[2] / "apps" / "static" / "menu"  # one JPEG per photo name, credits in credits.md
LOGOS = Path(__file__).resolve().parents[2] / "apps" / "static" / "logos"  # one SVG mark per store key
# Photos a team member supplies for a menu without a CC photo (named by menu id). They are not
# cleared for the public mirror, so they live in the gitignored var folder of each machine.
TEAM_PHOTOS = VAR / "menu_photos"


def install_logo(store: Cafe, media_folder: Optional[Path]) -> bool:
    """Put the store's logo mark into its media folder as logo.svg (the screens inline it), once."""
    src = LOGOS / (store.key + ".svg")
    if media_folder is None or not src.is_file() or (media_folder / "logo.svg").is_file():
        return False
    media_folder.mkdir(parents=True, exist_ok=True)
    (media_folder / "logo.svg").write_bytes(src.read_bytes())
    return True


def install_menu_photos(conn, seller_id: str, store: Cafe, media_folder: Optional[Path]) -> int:
    """Copy the demo photo of each menu into the store's media folder (next to its DB, like an
    upload) and register it as the menu's picture, once. Menus without a photo keep the
    placeholder. Returns how many were added."""
    if media_folder is None or not PHOTOS.is_dir():
        return 0
    have = shop_db.photos(conn, seller_id)
    added = 0
    now = _iso(dt.datetime.now(dt.timezone.utc))
    for item_id, *_ in store.menu:
        src = TEAM_PHOTOS / (item_id + ".jpg")
        if not src.is_file():
            src = PHOTOS / (store.photo_of.get(item_id, item_id) + ".jpg")
        if have.get(item_id) or not src.is_file():
            continue
        media_folder.mkdir(parents=True, exist_ok=True)
        name = "menu-%s.jpg" % item_id.replace("_", "-")
        (media_folder / name).write_bytes(src.read_bytes())
        with conn:
            shop_db.add_photo(conn, seller_id, item_id, name, now)
        added += 1
    return added


def _t(zone, name, seats, shape, x, y, w, h):
    return {"kind": "table", "zone": zone, "name": str(name), "seats": seats, "shape": shape, "x": x, "y": y, "w": w, "h": h}


def _f(zone, shape, x, y, w, h, name=None):
    return {"kind": "fixture", "zone": zone, "shape": shape, "name": name or pos_layout.FIXTURES[shape], "seats": 0,
            "x": x, "y": y, "w": w, "h": h}


def _corners():
    """Five floors: roastery and pickup below, the order counter and floor seats on 2, the view above."""
    one = [_f("1층", "kitchen", 0, 0, 7, 4, "로스팅실"), _f("1층", "counter", 9, 0, 6, 2, "픽업대"),
           _f("1층", "stairs", 21, 0, 3, 4), _f("1층", "window", 0, 13, 18, 1, "통창 (사거리)"), _f("1층", "entrance", 20, 12, 4, 2)]
    one += [_t("1층", "1바%d" % (k + 1), 1, "bar", 1 + k, 11, 1, 1) for k in range(8)]
    one += [_t("1층", 101 + k, 2, "round", 10 + 3 * k, 5, 2, 2) for k in range(3)]
    two = [_f("2층", "counter", 0, 0, 7, 2, "주문 카운터"), _f("2층", "kitchen", 0, 2, 7, 3, "커피 바"),
           _f("2층", "stairs", 21, 0, 3, 4), _f("2층", "window", 0, 13, 24, 1, "통창")]
    two += [_t("2층", "마루%d" % (k + 1), 4, "floor", 1 + 6 * k, 9, 5, 3) for k in range(3)]
    two += [_t("2층", 201 + k, 2, "round", 10 + 3 * k, 1, 2, 2) for k in range(3)]
    three = [_f("3층", "stairs", 21, 0, 3, 4), _f("3층", "restroom", 21, 5, 3, 2), _f("3층", "window", 0, 13, 24, 1, "통창 (DDP 뷰)")]
    three += [_t("3층", 301 + k, 4, "square", 1 + 5 * k, 2, 3, 2) for k in range(4)]
    three += [_t("3층", 305 + k, 2, "round", 1 + 4 * k, 7, 2, 2) for k in range(5)]
    three += [_t("3층", "3바%d" % (k + 1), 1, "bar", 2 + k, 11, 1, 1) for k in range(10)]
    four = [_f("4층", "stairs", 21, 0, 3, 4), _f("4층", "window", 0, 13, 24, 1, "통창 (DDP 뷰)")]
    four += [_t("4층", 401 + k, 6, "rect", 1 + 7 * k, 2, 5, 2) for k in range(3)]
    four += [_t("4층", 404 + k, 4, "booth", 1 + 6 * k, 8, 4, 2) for k in range(3)]
    five = [_f("5층", "stairs", 21, 0, 3, 4), _f("5층", "restroom", 21, 5, 3, 2), _f("5층", "window", 0, 0, 20, 1, "루프 통창")]
    five += [_t("5층", 501, 10, "rect", 2, 3, 8, 2), _t("5층", 502, 8, "rect", 12, 3, 7, 2)]
    five += [_t("5층", 503 + k, 2, "round", 2 + 4 * k, 8, 2, 2) for k in range(4)]
    return {"zones": ["1층", "2층", "3층", "4층", "5층"], "items": one + two + three + four + five}


def _milip():
    """A narrow takeout shop at the station exit: a kiosk outside, a long counter, a few bar seats."""
    shop = [_f("매장", "counter", 0, 0, 10, 2, "주문·픽업"), _f("매장", "kitchen", 0, 2, 10, 3, "커피 바"),
            _f("매장", "selfbar", 12, 0, 4, 1, "빨대·컵홀더"), _f("매장", "selfbar", 19, 12, 5, 2, "바깥 키오스크"),
            _f("매장", "entrance", 15, 12, 4, 2, "출입문 (7번 출구)"), _f("매장", "window", 0, 13, 14, 1, "통유리")]
    shop += [_t("매장", "바%d" % (k + 1), 1, "bar", 1 + k, 11, 1, 1) for k in range(8)]
    shop += [_t("매장", k + 1, 2, "square", 12 + 3 * k, 5, 2, 2) for k in range(3)]
    return {"zones": ["매장"], "items": shop}


def _susanna():
    """A bakery hall with the bread shelves by the counter, and a terrace."""
    hall = [_f("홀", "kitchen", 0, 0, 6, 4, "베이킹실"), _f("홀", "counter", 7, 0, 8, 2, "빵 진열대·주문"),
            _f("홀", "selfbar", 16, 0, 4, 1, "트레이·집게"), _f("홀", "restroom", 0, 11, 2, 2), _f("홀", "entrance", 20, 12, 4, 2),
            _f("홀", "window", 4, 13, 14, 1, "창가")]
    hall += [_t("홀", k + 1, 2, "square", 8 + 3 * k, 4, 2, 2) for k in range(5)]
    hall += [_t("홀", 6 + k, 4, "square", 8 + 4 * k, 8, 3, 2) for k in range(3)]
    hall += [_t("홀", 9, 6, "rect", 1, 6, 5, 2)]
    terrace = [_f("테라스", "entrance", 10, 0, 4, 1, "홀 출입문"), _f("테라스", "wall", 0, 13, 24, 1, "화단")]
    terrace += [_t("테라스", "T%d" % (k + 1), 2, "round", 2 + 4 * k, 3, 2, 2) for k in range(5)]
    terrace += [_t("테라스", "T%d" % (k + 6), 4, "round", 3 + 6 * k, 8, 3, 3) for k in range(3)]
    return {"zones": ["홀", "테라스"], "items": hall + terrace}


def _beghall():
    """A dim hall with lecture-room desks facing one way like cinema rows, and one private room."""
    hall = [_f("홀", "counter", 0, 0, 6, 2, "주문 카운터"), _f("홀", "kitchen", 0, 2, 6, 3, "바"),
            _f("홀", "wall", 8, 0, 14, 1, "스크린 벽"), _f("홀", "restroom", 0, 11, 2, 2), _f("홀", "entrance", 20, 12, 4, 2)]
    n = 1
    for y in (3, 6, 9):  # cinema rows of two-seat desks
        for x in (8, 12, 16):
            hall.append(_t("홀", n, 2, "rect", x, y, 3, 1)); n += 1
    hall += [_t("홀", "바%d" % (k + 1), 1, "bar", 21, 2 + k, 1, 1) for k in range(6)]
    room = [_t("룸", "룸", 4, "square", 9, 4, 4, 3), _f("룸", "wall", 6, 2, 1, 8), _f("룸", "entrance", 9, 12, 3, 1, "룸 문")]
    return {"zones": ["홀", "룸"], "items": hall + room}


def _chet():
    """A hotel lobby bar: seats along the filter-coffee bar, lounge tables, a door to the lobby."""
    lobby = [_f("라운지", "kitchen", 0, 0, 10, 2, "필터커피 바"), _f("라운지", "counter", 11, 0, 4, 2, "주문"),
             _f("라운지", "selfbar", 16, 0, 4, 1, "원두·드립백"), _f("라운지", "entrance", 20, 6, 4, 2, "호텔 로비"),
             _f("라운지", "entrance", 10, 13, 4, 1, "길 쪽 문"), _f("라운지", "window", 0, 13, 9, 1, "창가")]
    lobby += [_t("라운지", "바%d" % (k + 1), 1, "bar", 1 + k, 3, 1, 1) for k in range(8)]
    lobby += [_t("라운지", k + 1, 2, "round", 1 + 4 * k, 6, 2, 2) for k in range(4)]
    lobby += [_t("라운지", 5 + k, 4, "booth", 1 + 6 * k, 10, 4, 2) for k in range(3)]
    return {"zones": ["라운지"], "items": lobby}


def _pair():
    """A small room: the drip bar, a handful of two-seat tables, a window ledge."""
    hall = [_f("홀", "counter", 0, 0, 6, 2, "주문"), _f("홀", "kitchen", 0, 2, 6, 3, "드립 바"),
            _f("홀", "selfbar", 0, 9, 3, 1, "강아지 물그릇"), _f("홀", "entrance", 20, 12, 4, 2), _f("홀", "window", 8, 13, 10, 1, "창가")]
    hall += [_t("홀", k + 1, 2, "square", 8 + 4 * k, 2, 2, 2) for k in range(4)]
    hall += [_t("홀", 5, 4, "square", 9, 7, 3, 2), _t("홀", 6, 2, "square", 14, 7, 2, 2)]
    hall += [_t("홀", "창%d" % (k + 1), 1, "bar", 9 + k, 12, 1, 1) for k in range(6)]
    return {"zones": ["홀"], "items": hall}


PLANS = {"corners": _corners, "milip": _milip, "susanna": _susanna, "beghall": _beghall, "chet": _chet, "pair": _pair}


def store_index(i: int) -> Cafe:
    return STORES[(i - 1) % len(STORES)]


def _iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass
class Member:
    phone: str
    gap: float
    next_visit: float           # days ago
    section: str
    favourites: list[str]
    party: int
    dinner: bool                # comes in the second slot (afternoon/evening)
    bake: Optional[str] = None  # the dessert or bread they usually add
    consent: bool = True        # agreed that their purchases may train the model (most do, not all)


def _pick_options(groups: list, rng: random.Random) -> dict:
    """What a guest at the kiosk might pick: mostly the defaults, sometimes one upgrade or an extra."""
    picks = {}
    for g in groups:
        if g["kind"] == "single" and rng.random() < 0.3:
            picks[g["name"]] = rng.choice(g["choices"])["label"]
        elif g["kind"] == "multi" and rng.random() < 0.25:
            picks[g["name"]] = [rng.choice(g["choices"])["label"]]
    return picks


def _members(store: Cafe, rng: random.Random) -> list[Member]:
    by_section: dict[str, list[str]] = {}
    for item_id, _t, price, section, _d in store.menu:
        if item_id != store.new_item and item_id not in store.late:
            by_section.setdefault(section, []).append(item_id)
    mains = [s for s in store.mains if s in by_section]
    bakes = [i for s, ids in by_section.items() if s not in store.mains for i in ids
             if next(r[2] for r in store.menu if r[0] == i) < RARE_PRICE]
    out = []
    for n in range(store.members):
        gap = rng.choice([1, 2, 3, 4, 5, 7, 7, 10, 14])
        section = rng.choice(mains)
        favs = rng.sample(by_section[section], k=min(2, len(by_section[section])))
        other = rng.choice(mains)
        favs += rng.sample(by_section[other], k=1)
        out.append(Member(phone="010%04d%04d" % (rng.randint(1000, 9999), rng.randint(1000, 9999)), gap=gap,
                          next_visit=rng.uniform(1, store.history_days), section=section, favourites=favs,
                          party=rng.choice([1, 1, 1, 2, 2, 2, 3, 4]), dinner=rng.random() > store.lunch_share,
                          bake=rng.choice(bakes) if bakes and rng.random() < 0.6 else None, consent=rng.random() < 0.85))
    return out


def _basket(store: Cafe, rng: random.Random, guests: int, member: Optional[Member], available: set[str],
            popularity: dict[str, float]) -> list[tuple[str, int]]:
    menu = {i[0]: i for i in store.menu if i[0] in available}
    mains = [i for i, row in menu.items() if row[3] in store.mains]
    sides = [i for i, row in menu.items() if row[3] not in store.mains]
    lines: dict[str, int] = {}
    for g in range(guests):  # a drink each
        if member and g == 0 and rng.random() < 0.8:
            pick = rng.choice([f for f in member.favourites if f in menu] or mains)
        elif member and rng.random() < 0.35:
            pick = rng.choice([f for f in member.favourites if f in menu] or mains)
        else:
            pick = rng.choices(mains, weights=[popularity.get(i, 1.0) for i in mains])[0]
        lines[pick] = lines.get(pick, 0) + 1
    if member and member.bake in menu and rng.random() < 0.55:
        lines[member.bake] = lines.get(member.bake, 0) + 1
    for a, b in store.pairs:
        if a in lines and b in menu and rng.random() < 0.6:
            lines[b] = lines.get(b, 0) + 1
    if sides and rng.random() < 0.4:
        extra = rng.choices(sides, weights=[popularity.get(i, 1.0) for i in sides])[0]
        lines[extra] = lines.get(extra, 0) + 1
    if store.new_item in menu and rng.random() < 0.1:
        lines[store.new_item] = lines.get(store.new_item, 0) + 1
    return sorted(lines.items())


def seed_store(conn, seller_id: str, store: Cafe, now: Optional[dt.datetime] = None,
               media_folder: Optional[Path] = None, salt_secret: Optional[str] = None) -> dict[str, int]:
    """Fill one store. The member salt is random unless `salt_secret` (the operator's own value,
    never in code) is given: then it is HMAC(secret, store key), so two runs repeat the same
    member ids -- for a reproducible export -- without anyone being able to derive it from the repo."""
    now = (now or DEFAULT_NOW).replace(microsecond=0)
    for ensure in (orders_db.ensure_schema, social_db.ensure_schema, accounts_db.ensure_schema, fulfillment.ensure_schema,
                   pos_db.ensure_schema, shop_db.ensure_schema):
        ensure(conn)
    added = {"tickets": 0, "open": 0}
    owner = OWNER.format(n=seller_id.rsplit("-", 1)[-1])
    if accounts_db.fetch_seller_account(conn, seller_id, owner) is None:
        accounts_service.signup_seller(conn, seller_id=seller_id, username=owner, display_name=store.name, password=PASSWORD,
                                       business_reg_no=store.reg_no, business_open_date="20190301", business_rep_name="데모")
    pos.settings(conn, seller_id)
    mode, time_limit, takeout_ok, theme, kiosk = STYLE.get(store.key, ("prepay", 0, True, "olive", True))
    with conn:
        if salt_secret:
            conn.execute("UPDATE pos_settings SET member_salt = ? WHERE seller_id = ?",
                         (hmac.new(salt_secret.encode("utf-8"), store.key.encode("utf-8"), "sha256").hexdigest()[:32], seller_id))
        social_db.save_store_settings(conn, seller_id, 10, 3, store.intro)
    pos.save_settings(conn, seller_id, point_rate=5, open_hours=store.hours, service_mode=mode, takeout_enabled=takeout_ok,
                      time_limit=time_limit, theme=theme, kiosk_enabled=kiosk)
    if store.key in PLANS:
        pos_layout.install(conn, seller_id, PLANS[store.key]())
    tables = pos_layout.tables(conn, seller_id)
    prepay = mode == "prepay"
    start = now - dt.timedelta(days=store.history_days)
    new_from = now - dt.timedelta(days=store.history_days * 0.3)
    for item_id, title, price, section, desc in store.menu:
        if orders_service.get_catalog_item_for_display(conn, seller_id=seller_id, item_id_local=item_id) is None:
            orders_service.register_catalog_item(conn, seller_id=seller_id, item_id_local=item_id, title_text=title,
                                                 description_text=desc, category_path=["카페", section], display_price_minor=price)
        listed = _iso(new_from if item_id == store.new_item else start - dt.timedelta(days=1))
        _backdate_listing(conn, seller_id, item_id, listed)
    added["photos"] = install_menu_photos(conn, seller_id, store, media_folder)
    install_logo(store, media_folder)
    option_groups = {item_id: pos_options.groups_for(store.key, section, title) for item_id, title, _p, section, _d in store.menu}
    for item_id, groups in option_groups.items():
        pos.set_item_options(conn, seller_id, item_id, groups)

    rng = random.Random("cafe-" + store.key)
    members = _members(store, rng)
    popularity = {i[0]: rng.uniform(0.4, 2.0) * (0.12 if i[2] >= RARE_PRICE and i[3] not in store.mains else 1.0)
                  for i in store.menu}
    for a, _b in store.pairs:
        popularity[a] = popularity.get(a, 1.0) * 1.6
    existing = {r[0] for r in conn.execute("SELECT ticket_id FROM pos_tickets WHERE seller_id = ?", (seller_id,))}

    today_kst = now.astimezone(KST).date()
    for day_ago in range(store.history_days, -1, -1):
        day = today_kst - dt.timedelta(days=day_ago)
        drng = random.Random("%s/%s" % (store.key, day.isoformat()))
        weekend = day.weekday() >= 5
        n = drng.randint(*store.per_day) + (drng.randint(3, 8) if weekend else 0)
        visits: list[Optional[Member]] = [None] * n
        for m in members:  # members whose turn has come take a slot
            due = (now - dt.datetime.combine(day, dt.time(12), KST)).total_seconds() / 86400
            if m.next_visit >= due > m.next_visit - 1:
                visits[drng.randrange(n)] = m
                m.next_visit -= max(1.0, drng.gauss(m.gap, m.gap * 0.3))
        plan = []
        for k, member in enumerate(visits):
            dinner = member.dinner if member else drng.random() > store.lunch_share
            lo, hi = store.slots[1 if dinner else 0]
            plan.append((dt.datetime.combine(day, dt.time(0), KST) + dt.timedelta(hours=drng.uniform(lo, hi)), k, member))
        plan.sort(key=lambda p: (p[0], p[1]))  # the counter sees them in time order
        for opened, k, member in plan:
            ticket_id = pos._id(seller_id, "ticket", day.isoformat(), str(k))
            takeout = takeout_ok and drng.random() < store.takeout_share
            guests = 1 if takeout and drng.random() < 0.6 else (member.party if member else drng.choice([1, 1, 2, 2, 2, 3, 4]))
            if prepay:  # paid at the counter a minute or two after ordering
                stay = dt.timedelta(minutes=drng.uniform(1, 3))
            else:
                stay = dt.timedelta(minutes=drng.uniform(8, 15) if takeout else drng.uniform(30, 75))
                if time_limit:
                    stay = min(stay + dt.timedelta(minutes=drng.uniform(20, 50)), dt.timedelta(minutes=time_limit + 10))
            if opened >= now:
                continue  # later today
            open_now = opened + stay > now
            if ticket_id in existing:
                continue
            hour = opened.astimezone(KST).hour + opened.astimezone(KST).minute / 60
            available = {i[0] for i in store.menu if not (i[0] == store.new_item and opened < new_from)
                         and not (i[0] in store.late and hour < LATE_FROM)}
            lines = _basket(store, drng, guests, member, available, popularity)
            table = None
            if not takeout and not prepay:  # a free table that seats the party (the smallest such, like a host would)
                busy = {r[0] for r in conn.execute("SELECT table_no FROM pos_tickets WHERE seller_id = ? AND status = 'open' "
                                                   "AND table_no IS NOT NULL", (seller_id,))}
                free = [t for t in tables if t["no"] not in busy and t["seats"] >= guests]
                if free:
                    fit = min(t["seats"] for t in free)
                    snug = [t for t in free if t["seats"] <= max(fit, 4)]
                    table = snug[k % len(snug)]["no"]
            # a kiosk store takes many counter orders at the kiosk (the history shows both devices)
            channel = "kiosk" if kiosk and table is None and drng.random() < store.kiosk_share else "pos"
            pos.open_ticket(conn, seller_id, table_no=table, guests=guests, at=_iso(opened), ticket_id=ticket_id,
                            kind="takeout" if takeout else "dine_in", channel=channel)
            for j, (item, qty) in enumerate(lines):
                memo = drng.choice(pos.MEMOS) if drng.random() < 0.04 else None
                pos.add_line(conn, seller_id, ticket_id, item, qty, memo, at=_iso(opened + dt.timedelta(minutes=1)),
                             line_id=pos._id(ticket_id, "line", str(j)), options=_pick_options(option_groups.get(item, []), drng))
            if member:
                pos.attach_member(conn, seller_id, ticket_id, member.phone, at=_iso(opened))
                pos.set_consent(conn, seller_id, ticket_id, member.consent, at=_iso(opened))
            sent = opened + dt.timedelta(minutes=2)
            if sent < now and not prepay:  # a prepaid order goes to the bar with its payment
                pos.send_to_kitchen(conn, seller_id, ticket_id, at=_iso(sent))
            served = opened + dt.timedelta(minutes=drng.uniform(8, 18))
            if prepay and open_now:
                added["open"] += 1  # still at the counter
                continue
            if open_now:
                if served < now:
                    with conn:
                        conn.execute("UPDATE pos_lines SET served_at = ? WHERE seller_id = ? AND ticket_id = ? AND sent_at IS NOT NULL",
                                     (_iso(served), seller_id, ticket_id))
                added["open"] += 1
                continue
            if not prepay:
                with conn:
                    conn.execute("UPDATE pos_lines SET served_at = ? WHERE seller_id = ? AND ticket_id = ? AND sent_at IS NOT NULL",
                                 (_iso(served), seller_id, ticket_id))
            paid_at = opened + stay
            v = pos.view(conn, seller_id, ticket_id)
            if drng.random() < 0.03:
                pos.set_discount(conn, seller_id, ticket_id, percent=10)
                v = pos.view(conn, seller_id, ticket_id)
            pay_n = 0
            if v["member"] and v["member"]["points"] >= 3000 and drng.random() < 0.25:
                use = min(v["member"]["points"] // 1000 * 1000, v["due"])
                if use:
                    pos.pay(conn, seller_id, ticket_id, method="points", amount=use, at=_iso(paid_at),
                            payment_id=pos._id(ticket_id, "pay", str(pay_n)))
                    pay_n += 1
            v = pos.view(conn, seller_id, ticket_id)
            if v["due"]:
                if guests >= 3 and drng.random() < 0.15:  # each pays their own
                    part = (v["due"] // guests // 10) * 10
                    for g in range(guests - 1):
                        pos.pay(conn, seller_id, ticket_id, method="card", amount=part, at=_iso(paid_at),
                                payment_id=pos._id(ticket_id, "pay", str(pay_n)))
                        pay_n += 1
                    v = pos.view(conn, seller_id, ticket_id)
                method = drng.choices(["card", "easy", "cash", "transfer"], weights=[66, 27, 6, 1])[0]
                received = None
                if method == "cash":
                    received = -(-v["due"] // 10000) * 10000
                pos.pay(conn, seller_id, ticket_id, method=method, received=received, at=_iso(paid_at),
                        payment_id=pos._id(ticket_id, "pay", str(pay_n)))
            if prepay:  # the bar hands it over a few minutes later; one still being made stays on the bar screen
                done = paid_at + dt.timedelta(minutes=drng.uniform(3, 9))
                if done < now:
                    with conn:
                        conn.execute("UPDATE pos_lines SET served_at = ? WHERE seller_id = ? AND ticket_id = ? AND sent_at IS NOT NULL",
                                     (_iso(done), seller_id, ticket_id))
            if drng.random() < 0.006:
                pos.refund(conn, seller_id, ticket_id, at=_iso(paid_at + dt.timedelta(minutes=10)))
            added["tickets"] += 1
    return added


def _backdate_listing(conn, seller_id: str, item_id: str, listed_at: str) -> None:
    row = conn.execute("SELECT payload_json FROM catalog_items WHERE seller_id = ? AND item_id_local = ?", (seller_id, item_id)).fetchone()
    pending = conn.execute("SELECT 1 FROM outbox WHERE seller_id = ? AND kind = 'catalog_item' AND ref_id = ? AND status = 'pending'",
                           (seller_id, item_id)).fetchone()
    payload = json.loads(row["payload_json"])
    if payload["first_listed_at"] <= listed_at or pending is None:
        return
    payload["first_listed_at"] = listed_at
    body = json.dumps(payload, ensure_ascii=False)
    with conn:
        conn.execute("UPDATE catalog_items SET payload_json = ? WHERE seller_id = ? AND item_id_local = ?", (body, seller_id, item_id))
        conn.execute("UPDATE outbox SET payload_json = ? WHERE seller_id = ? AND kind = 'catalog_item' AND ref_id = ? AND status = 'pending'",
                     (body, seller_id, item_id))


def summary(conn, seller_id: str) -> dict[str, Any]:
    q = lambda sql: conn.execute(sql, (seller_id,)).fetchone()[0]  # noqa: E731
    events = export_seller_input(conn, seller_id)["events"]
    member_events = sum(1 for e in events if e["customer_id_local"].startswith("m-"))
    return {
        "menu": q("SELECT COUNT(*) FROM catalog_items WHERE seller_id = ?"),
        "members": q("SELECT COUNT(*) FROM pos_members WHERE seller_id = ?"),
        "tickets_paid": q("SELECT COUNT(*) FROM pos_tickets WHERE seller_id = ? AND status = 'paid'"),
        "tickets_open": q("SELECT COUNT(*) FROM pos_tickets WHERE seller_id = ? AND status = 'open'"),
        "refunds": q("SELECT COUNT(*) FROM pos_tickets WHERE seller_id = ? AND status = 'refunded'"),
        "revenue": q("SELECT COALESCE(SUM(amount), 0) FROM pos_payments WHERE seller_id = ? AND refunded_at IS NULL"),
        "purchase_events": len(events), "member_events": member_events,
        "avg_lines": round(sum(len(e["items"]) for e in events) / len(events), 2) if events else 0,
    }


def _resolve_now(text: Optional[str]) -> dt.datetime:
    if not text:
        return DEFAULT_NOW
    if text in ("today", "now"):  # up to this minute: nothing in the future, orders still at the counter if open
        return dt.datetime.now(dt.timezone.utc).replace(second=0, microsecond=0)
    t = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="Generate the synthetic cafe POS dataset.")
    parser.add_argument("--stores", type=int, default=6, help="how many launcher sellers to fill (merchant-1..N)")
    parser.add_argument("--var", default=str(VAR), help="launcher var folder (default commerce/deploy/var)")
    parser.add_argument("--export", help="write each store's SellerInput JSON and a summary here")
    parser.add_argument("--now", help="end of the history: 'today' (now) or an ISO time (default %s)" % DEFAULT_NOW.isoformat())
    parser.add_argument("--salt-secret", default=os.environ.get("RESTAURANT_SALT_SECRET") or None,
                        help="repeat member ids across runs with this secret (default: a random salt per store)")
    parser.add_argument("--photos-only", action="store_true",
                        help="only add menu photos that are missing in existing stores (keeps all data; servers may run)")
    args = parser.parse_args(argv)
    if args.photos_only:
        for i in range(1, args.stores + 1):
            seller_id, store = "merchant-%d" % i, store_index(i)
            folder = Path(args.var) / ("merchant_%d" % i)
            if not (folder / "orders.sqlite").exists():
                continue
            conn = orders_db.connect(folder / "orders.sqlite", schemas=(shop_db.ensure_schema,))
            try:
                print("%s %s: 사진 +%d" % (seller_id, store.name, install_menu_photos(conn, seller_id, store, folder / "media")))
            finally:
                conn.close()
        return
    now = _resolve_now(args.now)
    totals = []
    for i in range(1, args.stores + 1):
        seller_id, store = "merchant-%d" % i, store_index(i)
        folder = Path(args.var) / ("merchant_%d" % i)
        db_path, feature_db = folder / "orders.sqlite", folder / "features.sqlite"
        if not db_path.exists() and feature_db.exists():
            print("%s exists without orders.sqlite; delete the pair together." % feature_db, file=sys.stderr)
            raise SystemExit(1)
        conn = orders_db.connect(db_path)
        try:
            added = seed_store(conn, seller_id, store, now, media_folder=folder / "media", salt_secret=args.salt_secret)
            stats = summary(conn, seller_id)
            if args.export:
                out = Path(args.export)
                out.mkdir(parents=True, exist_ok=True)
                (out / ("%s.json" % seller_id)).write_text(json.dumps(export_seller_input(conn, seller_id), ensure_ascii=False), encoding="utf-8")
        finally:
            conn.close()
        totals.append({"seller_id": seller_id, "store": store.name, "key": store.key, **stats})
        print("%s %s: +%d orders (open %d) · menu %d (사진 +%d) · members %d · paid %d · revenue %s원"
              % (seller_id, store.name, added["tickets"], added["open"], stats["menu"], added.get("photos", 0), stats["members"],
                 stats["tickets_paid"], format(stats["revenue"], ",")))
    if args.export:
        Path(args.export, "summary.json").write_text(json.dumps(totals, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
