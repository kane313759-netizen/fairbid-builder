"""행정 서류 초안을 한글(HWPX) 파일로 (12/6 KIM: 발주자·기업의 행정 소요를 줄이는 초안을 내려받게).

초안 글은 Claude가 쓴다. 서버는 글을 바꾸지 않고(연락처 모양만 가림) 보고서와 같은 디자인의 한글 파일로 담기만 한다.
맨 위에 'Claude가 쓴 초안이며 검증된 자료가 아님' 상자를 서버가 항상 넣는다(입력으로 끌 수 없다).
파일은 내용의 sha256 으로 저장하고 서명된 링크로 7일 동안 준다. 같은 내용이면 같은 링크, 같은 바이트다.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
import time
from pathlib import Path
from typing import Any

from src import schemas as _s  # noqa: F401  schemas 를 먼저(linear_models 와 순환 import)
from src.linear_models import DRAFT_KINDS, DraftFile, DraftFileInput

KEEP_SECONDS = 7 * 24 * 3600
MAX_FILES = 500
WARNING_LINES = [
    "**Claude가 쓴 초안**이며 검증된 자료가 아닙니다.",
    "숫자·공고번호·사례는 맨 끝 '근거' 절의 주릅AI 응답과 대조한 뒤 쓰세요.",
    "〔 〕 칸을 채우고 기관 서식(HWP·HWPX)에 붙여 넣어 쓰세요.",
    "법령·지침 요건은 소관 지침과 계약 부서에서 확인하세요.",
]
_MASKS = (
    (re.compile(r"\d{6}\s*-\s*[1-4]\d{6}"), "〔번호〕"),  # 주민등록번호 모양
    (re.compile(r"\d{3}\s*-\s*\d{2}\s*-\s*\d{5}"), "〔번호〕"),  # 사업자등록번호 모양
    (re.compile(r"\+\s*82[\d\s-]{7,}"), "〔연락처〕"),
    (re.compile(r"(?<!\d)0\d{1,2}[-) .]\d{3,4}[- .]\d{4}(?!\d)"), "〔연락처〕"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "〔연락처〕"),
)
_BLANK = re.compile(r"〔(?!연락처〕|번호〕)[^〕]{0,40}〕")  # 가린 자리는 채울 칸으로 세지 않는다


def mask(text: str) -> tuple[str, int]:
    """연락처·번호 모양을 〔연락처〕·〔번호〕로 바꾼다. (바꾼 글, 가린 글자 수)."""
    hidden = 0
    for rx, repl in _MASKS:
        def sub(m: re.Match[str], repl: str = repl) -> str:
            nonlocal hidden
            hidden += len(m.group(0))
            return repl
        text = rx.sub(sub, text)
    return text, hidden


def payload(p: DraftFileInput) -> tuple[dict[str, Any], int]:
    """파일에 담을 값(가린 뒤)과 가린 글자 수."""
    hidden = 0

    def clean(text: str) -> str:
        nonlocal hidden
        out, n = mask(text)
        hidden += n
        return out

    data = {"kind": p.kind, "title": clean(p.title), "notice_no": p.notice_no,
            "sections": [{"heading": clean(x.heading), "body": clean(x.body)} for x in p.sections],
            "sources": [clean(x) for x in p.sources]}
    return data, hidden


def key_of(data: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:32]


class DraftStore:
    """초안 값을 파일로 둔다(내용 sha256 이름). 7일이 지나거나 500개를 넘으면 오래된 것부터 지운다."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or Path(tempfile.gettempdir()) / "fairbid-drafts"

    def put(self, data: dict[str, Any]) -> str:
        self.root.mkdir(parents=True, exist_ok=True)
        key = key_of(data)
        path = self.root / f"{key}.json"
        path.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        files = sorted(self.root.glob("*.json"), key=lambda f: f.stat().st_mtime)
        now = time.time()
        for f in files[: max(0, len(files) - MAX_FILES)] + [f for f in files if now - f.stat().st_mtime > KEEP_SECONDS]:
            f.unlink(missing_ok=True)
        return key

    def get(self, key: str) -> dict[str, Any] | None:
        if not re.fullmatch(r"[0-9a-f]{32}", key or ""):
            return None
        path = self.root / f"{key}.json"
        if not path.exists() or time.time() - path.stat().st_mtime > KEEP_SECONDS:
            return None
        return json.loads(path.read_text(encoding="utf-8"))


def file_name(data: dict[str, Any]) -> str:
    title = re.sub(r"[\\/:*?\"<>|\s]+", "_", data["title"]).strip("_")
    # 12/7 꼬리물기 5차: 40자에서 잘라 '…구성원_'처럼 끝 낱말(초안 종류)이 빠져 여러 초안을 구분하기 어려웠다. 앞 낱말부터 줄인다
    while len(title) > 50 and "_" in title:
        title = title.partition("_")[2]
    title = title[-50:]
    return f"주릅AI_초안_{title or DRAFT_KINDS[data['kind']]}.hwpx"


def _body(doc: Any, text: str) -> None:
    """본문 글을 문단·목록·소제목·표로 옮긴다."""
    from src.hwpx_writer import emph

    bullets: list[str] = []
    table: list[list[str]] = []

    def flush() -> None:
        if bullets:
            doc.items(list(bullets))
            bullets.clear()
        if table:
            head, rows = table[0], [r + [""] * (len(table[0]) - len(r)) for r in table[1:]]
            doc.table(head, [r[: len(head)] for r in rows] or [[""] * len(head)])
            table.clear()

    for raw in text.split("\n"):
        line = raw.strip()
        if line.startswith("|") and line.endswith("|") and len(line) > 2:
            if bullets:
                doc.items(list(bullets))
                bullets.clear()
            cells = [c.strip() for c in line.strip("|").split("|")]
            if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                table.append(cells)
            continue
        if table:
            flush()
        m = re.match(r"^[-•*·▪]\s+(.*)", line)  # 번호 목록('1. …')은 번호가 내용이라 문단으로 둔다
        if m:
            bullets.append(m.group(1))
            continue
        flush()
        if not line:
            continue
        if line.startswith("#"):
            doc.subheading(line.lstrip("# ").strip())
        else:
            doc.rich(emph(line))
    flush()


def render(data: dict[str, Any]) -> bytes:
    """보고서와 같은 디자인: 표지 → 숫자 카드 → 주의 상자 → 절 → 근거."""
    from src.hwpx_writer import Document

    label = DRAFT_KINDS.get(data["kind"], DRAFT_KINDS["other"])
    doc = Document(data["title"])
    meta = "    ·    ".join(x for x in (f"공고번호 {data['notice_no']}" if data.get("notice_no") else "",
                                        "근거 자료 기준일 2026-11-30", "Claude 초안(검증 전)") if x)
    doc.cover(f"{label}   ·   주릅AI 근거 초안", meta)
    blanks = sum(len(_BLANK.findall(x["body"])) for x in data["sections"])
    doc.kpis([("절", f"{len(data['sections'])}개", "초안에 담은 절"), ("채울 칸", f"{blanks}곳", "〔 〕 표시"),
              ("근거", f"{len(data['sources'])}건", "주릅AI 응답·공고번호")])
    doc.box("쓰기 전에 확인", WARNING_LINES + list(data.get("checks") or []), tone="warn")
    n = 0  # 제목에 번호가 있으면('8. 보안 요구사항') 그 번호를 잇는다
    for sec in data["sections"]:
        head = sec["heading"]
        m = re.match(r"^(\d+)\.\s", head)
        n = int(m.group(1)) if m else n + 1
        doc.heading(head if m else f"{n}. {head}")
        _body(doc, sec["body"])
    doc.heading(f"{n + 1}. 근거(주릅AI 응답)")
    if data["sources"]:
        doc.items(data["sources"])
    else:
        doc.box("", ["근거로 적은 주릅AI 응답이 없습니다. 초안의 숫자·사례는 모두 따로 확인해야 합니다."], tone="plain")
    return doc.to_bytes(preview_text=f"{label}: {data['title']}")


_NOTICE_NO = re.compile(r"R\d{2}[A-Z]{2}\d{8}(?:-\d{3})?|(?<!\d)20\d{9}(?:-\d{2,3})?(?!\d)")
_FIGURE = re.compile(r"(?<![\d.])[-+−]?\d+(?:\.\d+)?\s*%p?")


def checks(data: dict[str, Any], known: Any = None) -> list[str]:
    """12/8 16차: 지어낸 '유찰 12.3%'와 없는 공고번호를 넣어도 경고 없이 '주릅AI_초안' 파일을 만들었다.
    자료에 없는 공고번호와, 근거 절에 없는 비율 숫자를 찾아 파일 맨 위 주의 상자와 응답에 적는다."""
    body = " ".join([data["title"]] + [x["heading"] + " " + x["body"] for x in data["sections"]])
    sources = " ".join(data["sources"])
    out = []
    if known is not None:
        # 3차 점검: 표지의 공고번호 칸(notice_no)은 보지 않았고, 2자리 차수(-00)는 조회에서 떨어졌다. 차수를 떼고 찾는다
        nos = _NOTICE_NO.findall(" ".join([str(data.get("notice_no") or ""), body, sources]))
        bad = [no for no in dict.fromkeys(nos) if not (known(no) or known(no.rsplit("-", 1)[0]))]
        if bad:
            out.append("주릅AI 자료(2026-11-30 기준)에 없는 공고번호: " + ", ".join(bad[:5]) + ". 번호를 다시 확인하세요.")
    # 3차 점검: 평가 비중(기술 90%·가격 10%)·지분율·부가세처럼 초안이 원래 정하는 숫자까지 경고했고, 부분 문자열로 대조해
    # '2.3%'가 근거의 '12.3%'에 들어 있으면 통과시켰다. 통계 문맥 숫자만, 근거의 숫자와 통째로 대조한다
    have = {m.group(0).replace(" ", "") for m in _FIGURE.finditer(sources)}
    own = re.compile(r"(?:기술|가격|정량|정성|배점|평가|비중|지분|분담|부가\s*(?:가치)?세|이내|이상|이하|선급|지체|보증|하도급|낙찰\s*하한|투입|참여율|비율)[^\n.%]{0,12}$")
    loose = []
    for m in _FIGURE.finditer(body):
        f = m.group(0).replace(" ", "")
        if f in have or f in loose or own.search(body[max(0, m.start() - 16):m.start()]) or re.match(r"\s*(?:이내|이상|이하|를\s*초과)", body[m.end():]):
            continue
        loose.append(f)
    if loose:
        out.append("근거 절에 함께 적지 않은 숫자: " + ", ".join(loose[:6]) + ". 주릅AI 응답 값이면 근거 절에 그 값과 도구를 적고, 응답에 없는 값이면 빼세요.")
    return out


def inline(name: str, blob: bytes) -> Any:
    """파일 자체를 결과에 넣는 모양(12/9 빌더 1.5.0)."""
    import base64

    from src.linear_models import InlineFile

    return InlineFile(file_name=name, bytes=len(blob), sha256=hashlib.sha256(blob).hexdigest(),
                      data_base64=base64.b64encode(blob).decode("ascii"))


def make(p: DraftFileInput, store: DraftStore, url: Any, known: Any = None) -> DraftFile:
    """초안 한글 파일 자체(base64)를 돌려준다. 공개 주소가 있는 서버면 7일 링크도 준다(url(key) 가 None 이면 링크 없음)."""
    data, hidden = payload(p)
    data["checks"] = checks(data, known)
    link = None
    if url:
        try:
            key = store.put(data)
            link = url(key)
        except OSError:  # 쓸 수 있는 임시 폴더가 없는 서버: 링크 없이 돌려준다
            link = None
    name = file_name(data)
    blanks = sum(len(_BLANK.findall(x["body"])) for x in data["sections"])
    chars = sum(len(x["body"]) for x in data["sections"])
    lines = [f"초안 한글 파일: {data['title']}",
             f"종류 {DRAFT_KINDS[data['kind']]} · 절 {len(data['sections'])}개 · 채울 칸 {blanks}곳 · 근거 {len(data['sources'])}건",
             "맨 위에 'Claude가 쓴 초안이며 검증된 자료가 아님' 상자가 들어 있습니다."]
    if hidden:
        lines.append(f"연락처·번호 모양 {hidden}자를 〔연락처〕·〔번호〕로 가렸습니다.")
    lines += [f"확인 필요: {c}" for c in data["checks"]]
    blob = render(data)
    lines.append(f"파일: data.draft_file.file ({name}, {len(blob):,}바이트, base64)")
    if link:
        lines.append(f"내려받기(7일): {link}")
    return DraftFile(kind=data["kind"], title=data["title"], download_url=link, file=inline(name, blob), file_name=name,
                     sections=len(data["sections"]), chars=chars, masked=hidden, display_text="\n".join(lines))
