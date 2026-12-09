"""도구 결과를 정해진 글자 수 안으로 줄여 보내기 (12/9 빌더 1.6.0).

빌더 플랫폼은 도구 결과를 6,000자에서 자른다(설정으로 풀 수 없음). 잘리면 뒤쪽 값(근거 조문, 계약 안내 등)을 통째로 잃는다.
그래서 서버가 먼저 줄인다. 값은 바꾸지 않고 덜 중요한 칸을 빼거나 목록을 줄인다.

순서: ok → meta(결과 해시·경고·기준일) → error → data(display_text → 근거 조문 → 계약 안내 → 첨부 구절 → 나머지 작은 칸).
display_text 는 남는 자리만큼 줄 단위로 줄이고, 다 넣지 못한 칸은 data.more_sections({칸 이름: 쪽 수})에 적는다.
그 칸은 같은 입력에 section·page 를 더해 부르면 쪽마다 6,000자 안으로 받는다(section()). 쪽을 이으면 원래 값이다.
meta.result_hash 는 줄이기 전 전체 결과의 해시다(같은 질문이면 같은 해시).
"""

from __future__ import annotations

import json
import os
from typing import Any

DEFAULT_LIMIT = 6000
# 먼저 넣는 칸(이 순서로)
FIRST = ("display_text", "citations", "contract_guide", "no_evidence", "attachment_passages", "draft_file",
         "notice_no", "user_role", "summary", "sample_size")
# 맨 마지막에, 자리가 남을 때만 넣는 긴 칸
LAST = ("agency_record", "chart_data", "charts", "quoted_source", "report_file")
META_KEYS = ("tool", "result_hash", "warnings", "as_of", "snapshot_id", "report_url", "assertion_policy")
CUT_NOTE = "…(글자 수 한도로 아래 줄 생략)"


def limit() -> int:
    """MAX_RESULT_CHARS(기본 6000). 0 이면 줄이지 않는다."""
    try:
        return max(0, int(os.environ.get("MAX_RESULT_CHARS", DEFAULT_LIMIT)))
    except ValueError:
        return DEFAULT_LIMIT


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _short_meta(meta: dict[str, Any]) -> dict[str, Any]:
    out = {k: meta[k] for k in META_KEYS if meta.get(k) not in (None, [], "")}
    if "warnings" in out:
        out["warnings"] = [{"code": w.get("code"), "message": str(w.get("message", ""))[:160]} for w in out["warnings"][:6]]
    return out


# 줄이더라도 꼭 남기는 줄: 공고의 결과·마감·금액·계약 방법·사전규격·대기업 하한·원문 링크(첨부 구절이 먼저 오는 응답에서도)
PIN = ("결과:", "공고 정보:", "공고 핵심:", "사전규격:", "대기업 참여 하한", "공고 원문:", "낙찰:", "낙찰 업체", "개찰 결과")


def _cut_text(text: str, room: int) -> str:
    """줄 단위로 room 글자(JSON 따옴표·이스케이프 포함) 안에 들어오게. PIN 줄을 먼저 남기고, 나머지는 앞에서부터.
    뺀 자리에는 생략 표시를 한 번 둔다(원래 순서 유지)."""
    if len(dumps(text)) <= room:
        return text
    lines = text.split(chr(10))
    keep = [i for i, line in enumerate(lines) if line.lstrip().startswith(PIN)]

    def render(idx: list[int]) -> str:
        out, prev = [], -1
        for i in sorted(idx):
            if i != prev + 1 and out:
                out.append(CUT_NOTE)
            out.append(lines[i])
            prev = i
        if prev != len(lines) - 1:
            out.append(CUT_NOTE)
        return chr(10).join(out)

    while keep and len(dumps(render(keep))) > room:  # PIN 줄만으로도 넘치면 뒤에서부터 뺀다
        keep.pop()
    chosen = list(keep)
    for i in range(len(lines)):
        if i in chosen:
            continue
        if len(dumps(render(chosen + [i]))) > room:
            break
        chosen.append(i)
    if not chosen:  # 첫 줄도 길면 글자로 자른다
        head = lines[0]
        while head and len(dumps(head + CUT_NOTE)) > room:
            head = head[: max(0, len(head) - max(1, len(head) // 8))]
        return head + CUT_NOTE if head else ""
    return render(chosen)


def _cut_list(items: list[Any], room: int) -> tuple[list[Any], int]:
    """앞에서부터 들어가는 만큼. (남긴 목록, 뺀 개수)."""
    kept: list[Any] = []
    for item in items:
        if len(dumps(kept + [item])) > room:
            break
        kept.append(item)
    return kept, len(items) - len(kept)


def fit(body: dict[str, Any], max_chars: int) -> str:
    """보낼 글. 전체가 한도 안이면 순서만 바꾼 전체, 넘으면 줄인 글."""
    data = body.get("data")
    head: dict[str, Any] = {"ok": body.get("ok")}
    if isinstance(body.get("meta"), dict):
        head["meta"] = body["meta"]
    if body.get("error") is not None or "error" in body:
        head["error"] = body.get("error")
    ordered_data = None
    if isinstance(data, dict):
        keys = [k for k in FIRST if k in data] + sorted(k for k in data if k not in FIRST and k not in LAST) + [k for k in LAST if k in data]
        ordered_data = {k: data[k] for k in keys}
    full = head | ({"data": ordered_data} if "data" in body else {})
    text = dumps(full)
    if not max_chars or len(text) <= max_chars:
        return text

    head = dict(head)
    if "meta" in head:
        head["meta"] = _short_meta(head["meta"])
    if not isinstance(data, dict):
        return dumps(head | {"data": data})[:max_chars]

    reserve = 120
    out: dict[str, Any] = {}
    partial: list[str] = []  # 기본 응답에 다 넣지 못한 칸(section 으로 받음)

    def more() -> dict[str, int]:
        return {k: 99 for k in partial}  # 크기 계산용(쪽 수 자리 2칸)

    def size(extra: dict[str, Any]) -> int:
        return len(dumps(head | {"data": out | extra | ({"more_sections": more()} if partial or extra else {})}))

    def remember(k: str) -> None:
        if k not in partial:
            partial.append(k)

    # 1) display_text(표·등급·계약 안내·첨부 핵심이 다 들어 있는 글)를 먼저, 넘치면 줄 단위로 줄이고
    #    근거 조문·계약 안내를 넣을 자리(최대 1,500자)는 남긴다
    must = [k for k in ("citations", "contract_guide", "no_evidence", "attachment_passages") if k in data]
    spare = 400  # 뺀 칸 목록(more_sections) 자리
    # 빈 칸(None·[]·{}·"")은 작으니 먼저 그대로 둔다(기본 응답 + section 을 합치면 결과 해시가 맞게)
    empties = {k: data[k] for k in keys if k != "display_text" and data[k] in (None, [], {}, "")}
    if "display_text" in data and isinstance(data["display_text"], str):
        out["display_text"] = ""
    out |= empties
    if "display_text" in data and isinstance(data["display_text"], str):
        # 계약 안내·첨부 구절은 display_text 안에도 같은 내용이 글로 들어 있다. display_text 를 먼저 다 넣고,
        # 따로 된 칸은 자리가 남으면 넣는다(겹친 내용 때문에 display_text 가 잘리지 않게, 12/9 검증)
        keep_for_must = 0 if any(m in data["display_text"] for m in ("계약 방법 안내", "첨부에서 찾은 구절"))             else min(1500, sum(len(dumps(data[k])) for k in must))
        room = max_chars - reserve - spare - size({}) - keep_for_must
        cut = _cut_text(data["display_text"], room + 2)
        out["display_text"] = cut
        if cut != data["display_text"]:
            remember("display_text")
    # 2) 근거 조문·계약 안내·첨부 구절: 들어가는 만큼(목록은 앞에서부터)
    for k in must:
        v = data[k]
        if k in empties:
            continue
        room = max_chars - reserve - spare - size({}) - len(dumps(k)) - 2
        if len(dumps(v)) <= room:
            out[k] = v
        elif isinstance(v, list) and room > 50:
            kept, dropped = _cut_list(v, room)
            out[k] = kept
            if dropped:
                remember(k)
        else:
            remember(k)
    # 3) 나머지: 작은 칸부터(긴 칸 LAST 는 맨 뒤)
    rest = sorted((k for k in keys if k not in out and k not in must and k not in empties and k != "display_text" and k not in LAST),
                  key=lambda k: len(dumps(data[k]))) + [k for k in LAST if k in data]
    for k in rest:
        v = data[k]
        if size({k: v}) <= max_chars - reserve - spare:
            out[k] = v
            continue
        room = max_chars - reserve - spare - size({}) - len(dumps(k)) - 2
        if isinstance(v, list) and room > 200 and k not in LAST:  # 차트·외부 원문 목록은 일부만 주면 오해를 사므로 통째로
            kept, _ = _cut_list(v, room)
            if kept:
                out[k] = kept
        remember(k)

    def build() -> str:
        sections = {k: len(_pages(data[k], page_room(head, max_chars))[1]) for k in partial}
        return dumps(head | {"data": out | ({"more_sections": sections} if sections else {})})

    text = build()
    # 마지막 안전장치: 그래도 넘으면 display_text 를 더 줄인다
    while len(text) > max_chars and isinstance(out.get("display_text"), str) and out["display_text"]:
        out["display_text"] = _cut_text(out["display_text"], max(0, len(dumps(out["display_text"])) - (len(text) - max_chars) - 40))
        remember("display_text")
        text = build()
    return text


def page_room(head: dict[str, Any], max_chars: int) -> int:
    """section 응답 한 쪽에 값이 쓸 수 있는 글자 수."""
    return max(500, max_chars - len(dumps(head)) - 160)


def _pages(value: Any, room: int) -> tuple[str, list[Any]]:
    """(형식, 쪽 목록). lines: 글을 줄 단위로 · items: 목록을 항목 단위로 · keys: 사전을 키 단위로 ·
    json: 그 밖(항목 하나가 한 쪽보다 큼)은 JSON 글을 글자 단위로. 쪽을 이으면 원래 값이 된다."""
    if isinstance(value, str):
        pages: list[Any] = []
        cur: str | None = None
        for line in value.split(chr(10)):
            if cur is None:
                cur = line
            elif len(dumps(cur + chr(10) + line)) > room:
                pages.append(cur)
                cur = line
            else:
                cur = cur + chr(10) + line
            if len(dumps(cur)) > room:  # 한 줄이 한 쪽보다 길다
                return "json", _chunks(dumps(value), room)
        pages.append(cur or "")
        return "lines", pages
    if isinstance(value, list) and all(len(dumps(v)) <= room - 4 for v in value):
        pages, cur = [], []
        for v in value:
            if cur and len(dumps(cur + [v])) > room:
                pages.append(cur)
                cur = []
            cur.append(v)
        pages.append(cur)
        return "items", pages
    if isinstance(value, dict) and all(len(dumps({k: v})) <= room for k, v in value.items()):
        pages, cur = [], {}
        for k, v in value.items():
            if cur and len(dumps(cur | {k: v})) > room:
                pages.append(cur)
                cur = {}
            cur[k] = v
        pages.append(cur)
        return "keys", pages
    return "json", _chunks(dumps(value), room)


def _chunks(text: str, room: int) -> list[str]:
    out, cur = [], ""
    for ch in text:
        if len(dumps(cur + ch)) > room:
            out.append(cur)
            cur = ""
        cur += ch
    out.append(cur)
    return out


def section(body: dict[str, Any], name: str, page: int, max_chars: int) -> str:
    """같은 결과의 한 칸 한 쪽. 쪽을 이으면(format 에 따라) 원래 값이 된다."""
    head: dict[str, Any] = {"ok": body.get("ok")}
    if isinstance(body.get("meta"), dict):
        head["meta"] = _short_meta(body["meta"])
    data = body.get("data")
    if not body.get("ok") or not isinstance(data, dict):
        return fit(body, max_chars)
    if name not in data:
        names = sorted(k for k, v in data.items() if v not in (None, [], {}, ""))
        return dumps(head | {"data": {"section": name, "error": "이 결과에 없는 칸입니다", "sections": names}})[:max_chars]
    fmt, pages = _pages(data[name], page_room(head, max_chars))
    if page > len(pages):
        return dumps(head | {"data": {"section": name, "error": f"쪽 번호는 1~{len(pages)}입니다", "pages": len(pages)}})
    return dumps(head | {"data": {"section": name, "page": page, "pages": len(pages), "format": fmt, "value": pages[page - 1]}})
