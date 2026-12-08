"""같은 기관(본부와 소속 기관)이 기관 유형을 서로 다르게 받지 않게 맞춘다(12/7 KIM: 같은 것을 다르게 부르는 걸 합치기).

꼬리물기 5차: 같은 '법무부 서울출입국·외국인청'이 사전규격 검색에서는 '기타', 입찰공고에서는 '중앙'이었고(사전규격에는
기관 코드가 없다), 국방부 합동참모본부는 '중앙'인데 해군군수사령부는 '기타'였다. 기관 목록 3,734곳 중 142곳이
상위 기관(이름 앞부분이 같은 기관)과 유형이 달랐다(한국농어촌공사 지역본부 '기타' vs 본사 '공기업·준정부' 등).

규칙(앞의 것이 이긴다):
1. 군 기관(육군·해군·공군·해병대·국군·합동참모·방위사업·병무)은 중앙.
2. 이름 앞부분이 다른 기관 이름과 같으면(공백 단위) 가장 위 기관 중 유형이 '기타'가 아닌 것을 따른다.
3. '기타'로 남은 위 기관은 소속 기관의 유형이 하나로 모이면 그것을 따른다(전라북도 → 소속 시·군이 모두 지자체).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable

_MILITARY = re.compile(r"^(?:국방부\s)?(?:국군조직\s)?(?:육군|해군|공군|해병대|국군|합동참모|방위사업|병무)")


def family_types(rows: Iterable[tuple[str, str, str | None]]) -> dict[str, str]:
    """(기관 코드, 이름, 유형) 목록 → 바로잡은 유형(코드 → 유형). 바뀌지 않는 기관도 모두 담는다."""
    rows = [(c, " ".join((n or "").split()), t or "other") for c, n, t in rows if c]
    by_name: dict[str, str] = {}
    for _, n, t in rows:
        if n and (n not in by_name or by_name[n] == "other"):
            by_name[n] = t
    # 3. '기타' 위 기관: 바로 아래 소속 기관 유형이 하나로 모이면 그것
    kids: dict[str, Counter[str]] = {}
    for _, n, t in rows:
        words = n.split()
        for k in range(1, len(words)):
            head = " ".join(words[:k])
            if head in by_name:
                kids.setdefault(head, Counter())[t] += 1
                break
    fixed_head = dict(by_name)
    for head, count in kids.items():
        typed = {t: c for t, c in count.items() if t != "other"}
        if by_name[head] == "other" and len(typed) == 1 and sum(typed.values()) >= 2:
            fixed_head[head] = next(iter(typed))
    out: dict[str, str] = {}
    for code, n, t in rows:
        if _MILITARY.search(n):
            out[code] = "central"
            continue
        words = n.split()
        new = t
        for k in range(1, len(words)):  # 가장 위 기관부터
            head = " ".join(words[:k])
            if head in fixed_head and fixed_head[head] != "other":
                new = fixed_head[head]
                break
        else:
            if n in fixed_head and t == "other":
                new = fixed_head[n]
        out[code] = new
    return out
