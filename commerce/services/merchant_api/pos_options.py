"""Menu option groups, the way a real kiosk asks them: per menu, a few groups such as 온도 (pick one,
a default is preselected), 추가 (pick any, each with its own price: 샷 추가, 휘핑) or 사이즈 (pick
one, the larger one costs more). The choices a guest makes become the line's memo text and move
its unit price; the bar and the receipt see the same words.

A group: {"name": "사이즈", "kind": "single" | "multi", "required": bool,
          "choices": [{"label": "R", "delta": 0, "default": true}, {"label": "L", "delta": 700}]}
Groups are stored per menu in pos_item_options (restaurant_dataset fills them from the cafe rules
below, by section and menu title; an owner can later edit them per menu). `resolve` turns a
guest's picks into (price delta, memo words, normalized picks) and rejects choices the menu does
not have.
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


TEMP = _single("온도", ["ICE", "HOT"])
ICED = _single("온도", ["ICE"])
SIZE = _single("사이즈", ["R", ("L", 700)])
STRENGTH = _single("농도", ["보통", "연하게", "진하게"], required=False)
SHOT = _multi("추가", [("샷 추가", 500), ("휘핑", 500)])
SYRUP = _single("시럽", ["없음", ("바닐라", 500), ("헤이즐넛", 500)], required=False)
MILK = _single("우유", ["일반", ("오트", 700), ("두유", 500)], required=False)
SWEET = _single("당도", ["보통", "덜 달게", "더 달게"], required=False)
ICE = _single("얼음", ["보통", "적게", "없이"])
WARM = _single("데우기", ["그대로", "데워서"], required=False)
GIFT = _single("포장", ["기본", ("선물 포장", 1000)], required=False)

# section -> groups (every cafe names its sections its own way); a title rule, for one store or
# all, comes first
RULES: dict[str, list[dict[str, Any]]] = {
    "커피": [TEMP, SIZE, SHOT, SYRUP, MILK],
    "시그니처": [TEMP, MILK, SWEET],
    "밀립라떼": [TEMP, SIZE, SWEET],
    "필터커피": [TEMP],
    "음료": [TEMP, SIZE, SWEET],
    "말차·티": [TEMP, SIZE, SWEET],
    "말차": [TEMP, SWEET],
    "에이드": [ICE, SIZE, SWEET],
    "클렌즈 주스": [ICE],
    "베이커리": [WARM, _multi("추가", [("크림치즈", 1000), ("버터", 500)])],
    "디저트": [WARM],
    "케이크": [_single("초", ["없음", "긴 초 1개", ("숫자 초", 1000)], required=False), GIFT],
    "샌드위치": [WARM, _single("자르기", ["그대로", "반으로"], required=False)],
    "브런치": [_multi("토핑 추가", [("그래놀라", 1000), ("생과일", 2000), ("꿀", 500)])],
    "맥주": [_single("잔", ["330ml", ("500ml", 2000)])],
    "원두": [_single("분쇄", ["홀빈", "핸드드립용", "에스프레소용", "모카포트용"]), GIFT],
}
TITLE_RULES: list[tuple[Optional[str], str, list[dict[str, Any]]]] = [  # (store key or None for all, title word, groups)
    ("milip", "아메리카노", [TEMP, SIZE, _single("원두", ["브라질", "과테말라", ("케냐AA TOP", 500), ("에티오피아 구지", 500)]),
                          STRENGTH, _multi("추가", [("샷 추가", 500)])]),
    ("pair", "아메리카노", [TEMP, _single("원두", ["오페라 블렌드", "썸머 블렌드"]), STRENGTH]),
    (None, "아메리카노", [TEMP, SIZE, STRENGTH, _multi("추가", [("샷 추가", 500)]), SYRUP]),
    (None, "에스프레소", [_single("샷", ["싱글", ("더블", 500)])]),
    (None, "롱블랙", [TEMP, STRENGTH]),
    (None, "콜드브루", [ICED, SIZE, _single("우유", ["없음", ("우유 추가", 500), ("오트", 700)], required=False)]),
    (None, "드립백", []),
    (None, "드립", [TEMP, STRENGTH]),
    (None, "필터", [TEMP, STRENGTH]),
    (None, "에이드", [ICE, SIZE, SWEET]),
    (None, "스퀴시", [ICE, SWEET]),
    (None, "레몬커피", [ICED, _single("레몬", ["보통", "덜 시게", "더 시게"], required=False)]),
    (None, "LIKE SOMEONE", [ICED]),
    (None, "샐러드", [_single("드레싱", ["오리엔탈", "발사믹", "요거트"])]),
    (None, "슈톨렌", [GIFT]),
]


def groups_for(store_key: str, section: str, title: str) -> list[dict[str, Any]]:
    """The option groups a menu gets in the demo: a title rule first, else the section rule."""
    for key, word, groups in TITLE_RULES:
        if key in (None, store_key) and word in title:
            return [dict(g) for g in groups]
    return [dict(g) for g in RULES.get(section, [])]


def normalize(groups: list[dict[str, Any]], picks: Any) -> dict[str, list[str]]:
    """Accept {"온도": "HOT"} / {"추가": ["샷 추가", "휘핑"]} / [{"group": ..., "choice": ...}] and return {group: [labels]}."""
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
