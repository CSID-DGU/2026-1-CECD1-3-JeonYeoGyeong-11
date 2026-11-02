"""Menu option groups, the way a real kiosk asks them: per menu, a few groups such as 맵기 (pick one,
a default is preselected), 추가 토핑 (pick any, each with its own price) or 사이즈 (pick one, the
larger one costs more). The choices a guest makes become the line's memo text and move its unit
price; the kitchen and the receipt see the same words.

A group: {"name": "맵기", "kind": "single" | "multi", "required": bool,
          "choices": [{"label": "보통", "delta": 0, "default": true}, {"label": "곱빼기", "delta": 1000}]}
Groups are stored per menu in pos_item_options (restaurant_dataset fills them from the rules below,
by store and section; an owner can later edit them per menu). `resolve` turns a guest's picks into
(price delta, memo words, normalized picks) and rejects choices the menu does not have.
"""
from __future__ import annotations

from typing import Any, Optional

from commerce.packages.contracts.errors import ContractError


def _single(name: str, labels: list, required: bool = True, default: int = 0) -> dict[str, Any]:
    choices = []
    for i, c in enumerate(labels):
        label, delta = (c, 0) if isinstance(c, str) else c
        choices.append({"label": label, "delta": int(delta), "default": i == default})
    return {"name": name, "kind": "single", "required": required, "choices": choices}


def _multi(name: str, items: list) -> dict[str, Any]:
    return {"name": name, "kind": "multi", "required": False,
            "choices": [{"label": label, "delta": int(delta), "default": False} for label, delta in items]}


SPICY = _single("맵기", ["순한맛", "보통", "매운맛"], default=1)
SIZE_RL = _single("사이즈", ["R", ("L", 700)])
ICE = _single("얼음", ["보통", "적게", "없이"])
PORTION = _single("양", ["보통", ("곱빼기", 1000)])
RICE_ADD = _multi("추가", [("공기밥", 1000), ("계란후라이", 1000)])
REQUEST = _single("요청", ["없음", "덜 맵게", "따로 포장", "빨리 부탁"], required=False)

# (store key, section) -> groups; a menu-title keyword can override the section rule
RULES: dict[tuple[str, str], list[dict[str, Any]]] = {
    ("bunsik", "떡볶이"): [SPICY, _multi("추가", [("치즈", 1000), ("계란", 500), ("라면사리", 1000), ("모짜렐라", 1500)]), PORTION],
    ("bunsik", "김밥"): [_multi("추가", [("참치", 500), ("치즈", 500)]), _single("빼기", ["없음", "단무지 빼기", "당근 빼기", "오이 빼기"], required=False)],
    ("bunsik", "면"): [SPICY, _multi("추가", [("계란", 500), ("치즈", 500), ("떡", 500)]), PORTION],
    ("bunsik", "식사"): [PORTION, _single("소스", ["기본", "매운 소스", "데미글라스"], required=False)],
    ("bunsik", "사이드"): [_single("소스", ["없음", "떡볶이 국물", "간장"], required=False)],
    ("bunsik", "음료"): [ICE, _single("사이즈", ["R", ("L", 500)])],
    ("cafe", "커피"): [_single("온도", ["ICE", "HOT"]), SIZE_RL, _multi("추가", [("샷 추가", 500), ("휘핑", 500)]),
                      _single("시럽", ["없음", ("바닐라", 500), ("헤이즐넛", 500)], required=False),
                      _single("우유", ["일반", ("오트", 700), ("두유", 500)], required=False)],
    ("cafe", "음료"): [_single("온도", ["ICE", "HOT"]), SIZE_RL, _single("당도", ["보통", "덜 달게", "더 달게"], required=False)],
    ("cafe", "디저트"): [_single("데우기", ["그대로", "데워서"], required=False), _multi("추가", [("아이스크림", 1500)])],
    ("cafe", "베이커리"): [_single("데우기", ["그대로", "데워서"], required=False), _multi("추가", [("크림치즈", 1000), ("버터", 500)])],
    ("cafe", "브런치"): [_single("계란", ["스크램블", "서니사이드", "반숙"], required=False),
                        _single("빵", ["식빵", ("치아바타", 500), ("크루아상", 1000)], required=False),
                        _multi("추가", [("베이컨", 2000), ("아보카도", 1500), ("소시지", 1500)])],
    ("salad", "샐러드"): [_single("드레싱", ["발사믹", "시저", "오리엔탈", "요거트"]),
                         _multi("토핑 추가", [("닭가슴살", 2000), ("아보카도", 1500), ("계란", 1000), ("리코타", 1500), ("견과", 500)]),
                         _single("양", ["보통", ("라지", 2500)])],
    ("salad", "포케"): [_single("베이스", ["현미밥", "샐러드", ("반반", 0)]), _single("소스", ["간장 참깨", "스파이시 마요", "유자"]),
                       _multi("토핑 추가", [("연어", 3000), ("아보카도", 1500), ("계란", 1000)])],
    ("salad", "랩"): [_single("소스", ["허머스", "요거트", "스파이시"]), _multi("추가", [("닭가슴살", 2000), ("아보카도", 1500)])],
    ("salad", "사이드"): [_single("사이즈", ["S", ("M", 1500)])],
    ("salad", "음료"): [ICE, _single("사이즈", ["R", ("L", 500)])],
    ("hansik", "찌개"): [SPICY, RICE_ADD, REQUEST],
    ("hansik", "정식"): [_single("밥", ["흰쌀밥", "잡곡밥"]), REQUEST],
    ("hansik", "식사"): [SPICY, RICE_ADD, PORTION],
    ("hansik", "일품"): [REQUEST],
    ("hansik", "사이드"): [], ("hansik", "음료"): [], ("hansik", "주류"): [],
    ("bbq", "고기"): [_single("굽기", ["직접 구움", "구워 드림"]), _multi("추가", [("쌈 추가", 2000), ("된장찌개", 3000)])],
    ("bbq", "식사"): [SPICY, PORTION, REQUEST],
    ("bbq", "사이드"): [], ("bbq", "주류"): [_single("온도", ["차갑게", "실온"], required=False)], ("bbq", "음료"): [],
    ("chinese", "면"): [SPICY, _single("양", ["보통", ("곱빼기", 1500)]), _multi("추가", [("계란후라이", 1000), ("군만두 3개", 2500)])],
    ("chinese", "밥"): [SPICY, _single("양", ["보통", ("곱빼기", 1500)]), _single("짜장 소스", ["기본", "따로"], required=False)],
    ("chinese", "요리"): [_single("소스", ["부어서", "찍먹 (따로)"]), REQUEST],
    ("chinese", "주류"): [], ("chinese", "음료"): [],
}
TITLE_RULES: list[tuple[str, list[dict[str, Any]]]] = [
    ("공기밥", []), ("콜라", [ICE]), ("사이다", [ICE]), ("식혜", []), ("쿨피스", []), ("탄산수", []),
    ("마라 떡볶이", [_single("맵기", ["1단계", "2단계", "3단계"], default=1), _multi("추가", [("치즈", 1000), ("분모자", 1000), ("소고기", 2500)]), PORTION]),
    ("로제 떡볶이", [_multi("추가", [("치즈", 1000), ("베이컨", 1000), ("소시지", 1000)]), PORTION]),
    ("아메리카노", [_single("온도", ["ICE", "HOT"]), SIZE_RL, _multi("추가", [("샷 추가", 500)]), _single("시럽", ["없음", ("바닐라", 500), ("헤이즐넛", 500)], required=False)]),
    ("콜드브루", [_single("온도", ["ICE"]), SIZE_RL, _single("우유", ["없음", ("우유 추가", 500), ("오트", 700)], required=False)]),
    ("한라봉 티", [_single("온도", ["ICE", "HOT"]), SIZE_RL]),
    ("그릭요거트 볼", [_multi("토핑 추가", [("그래놀라", 1000), ("블루베리", 1500), ("꿀", 500)]), _single("양", ["보통", ("라지", 2000)])]),
    ("콜드 파스타", [_single("소스", ["바질 페스토", "토마토", "크림"]), _multi("토핑 추가", [("닭가슴살", 2000), ("새우", 2500)])]),
    ("비빔냉면", [SPICY, _multi("추가", [("사리 추가", 2000), ("계란", 500)])]),
    ("물냉면", [_multi("추가", [("사리 추가", 2000), ("계란", 500)]), _single("육수", ["보통", "식초·겨자 빼기"], required=False)]),
]


def groups_for(store_key: str, section: str, title: str) -> list[dict[str, Any]]:
    """The option groups a menu gets in the demo: a title rule first, else the store+section rule."""
    for key, groups in TITLE_RULES:
        if key in title:
            return [dict(g) for g in groups]
    return [dict(g) for g in RULES.get((store_key, section), [])]


def normalize(groups: list[dict[str, Any]], picks: Any) -> dict[str, list[str]]:
    """Accept {"맵기": "매운맛"} / {"추가": ["치즈", "계란"]} / [{"group": ..., "choice": ...}] and return {group: [labels]}."""
    out: dict[str, list[str]] = {}
    if not picks:
        return out
    if isinstance(picks, list):
        for p in picks:
            if isinstance(p, dict) and p.get("group") is not None and p.get("choice") is not None:
                out.setdefault(str(p["group"]), []).append(str(p["choice"]))
        return out
    if isinstance(picks, dict):
        for k, v in picks.items():
            vals = v if isinstance(v, list) else [v]
            out[str(k)] = [str(x) for x in vals if x is not None and str(x) != ""]
        return out
    raise ContractError("INVALID_TYPE", "/options")


def resolve(groups: list[dict[str, Any]], picks: Any) -> tuple[int, list[str], dict[str, list[str]]]:
    """Validate a guest's picks against the menu's groups. Returns (price delta, memo words, picks).
    A single-choice group with nothing picked takes its default; a required one without a default
    is an error, as is any label the group does not offer."""
    chosen = normalize(groups, picks)
    names = {g["name"] for g in groups}
    for name in chosen:
        if name not in names:
            raise ContractError("INVALID_TYPE", "/options/" + name)
    delta, words, final = 0, [], {}
    for g in groups:
        by_label = {c["label"]: c for c in g["choices"]}
        sel = chosen.get(g["name"], [])
        if g["kind"] == "single":
            if len(sel) > 1:
                raise ContractError("INVALID_TYPE", "/options/" + g["name"])
            if not sel:
                default = next((c for c in g["choices"] if c.get("default")), None)
                if default is None:
                    if g.get("required"):
                        raise ContractError("MISSING_FIELD", "/options/" + g["name"])
                    continue
                sel = [default["label"]]
        for label in sel:
            c = by_label.get(label)
            if c is None:
                raise ContractError("INVALID_TYPE", "/options/" + g["name"])
            delta += c["delta"]
            if not c.get("default"):  # defaults go without saying; the kitchen reads only what differs
                words.append(label + (" +%s" % format(c["delta"], ",") if c["delta"] else ""))
        final[g["name"]] = list(sel)
    return delta, words, final
