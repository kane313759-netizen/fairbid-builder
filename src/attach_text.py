"""공고 첨부 본문에서 질문에 맞는 구절을 찾는다 (12/5 KIM: "이것도 원문이 없어?").

본문은 연락처·담당자 이름을 가린 뒤(src/privacy.py) SQLite 한 파일에 문서별로 압축해 둔다.
이 파일은 VM 에만 두고 공개 저장소·빌더 묶음에는 넣지 않는다. 파일이 없으면 구절 찾기를 하지 않는다.
LLM·임베딩 없이 질문 낱말이 많이 겹치는 구절을 고른다.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import zlib
from pathlib import Path
from typing import Any

from src import lexicon
from src.privacy import mask_text

MAX_PASSAGES = 5
PASSAGE_CHARS = 450  # 한 구절 목표 길이
MAX_CHARS = 750  # 한 구절 최대 길이(응답 크기 한도). 12/6 꼬리물기 3차: 평가표·별표가 제목에서 끊겨 600 → 750
# 같은 뜻으로 함께 찾는 말(질문에 자주 나오는 주제만)
SYNONYMS = {
    "보안": ("보안", "비밀", "누출", "정보보호", "보안서약", "보안점검", "보안관리", "개인정보", "취약점", "망분리"),
    "과업": ("과업", "과업내용", "과업범위", "요구사항", "수행내용", "사업내용", "추진내용"),
    "api": ("api", "연계", "인터페이스", "오픈api", "openapi"),
    "인력": ("인력", "투입인력", "상주", "기술자", "pm", "사업관리자"),
    "평가": ("평가", "배점", "평가항목", "기술평가", "정량", "정성"),
    "기간": ("기간", "수행기간", "착수", "완료"),
    "하자": ("하자", "하자보수", "유지관리"),
    "산출물": ("산출물", "제출물", "납품"),
    "자격": ("자격", "참가자격", "입찰참가"),
    "공동수급": ("공동수급", "공동이행", "분담이행", "하도급"),
    "학습": ("학습", "opt-out", "옵트아웃"),
    "리전": ("리전", "region", "국내 데이터센터", "국내에 저장", "국내 소재"),
    "인증": ("인증", "csap", "cc인증", "gs인증", "isms"),
    # 12/7 꼬리물기 5차: 'CSAP 등급'·'제품명·모델명'·'신원조회'를 낱말 하나로만 찾아 관계없는 구절이 앞섰다
    "csap": ("csap", "클라우드보안인증", "클라우드 보안인증", "클라우드서비스 보안인증", "하등급", "중등급", "상등급"),
    "제품": ("제품명", "모델명", "상표", "특정 제품", "특정제품", "동등 이상", "동등이상", "특정 규격"),
    # 12/8 16차: '모델 반입'(AI 모델)을 제품명 묶음으로 찾아 '제품명이 한 번도 안 나옴'이라 했다. '모델'은 묶지 않는다
    "상표": ("제품명", "모델명", "상표", "특정 제품", "특정제품", "동등 이상", "동등이상", "특정 규격"),
    "신원": ("신원조회", "신원조사", "신원 조사", "보안서약", "비밀취급인가", "보안측정"),
    "소스": ("소스코드", "소스 코드", "원시코드", "원시 코드", "source"),
    "지식재산": ("지식재산권", "저작권", "지재권", "소유권", "귀속"),
    "저작권": ("지식재산권", "저작권", "지재권", "소유권", "귀속"),
    "하도급": ("하도급", "재하도급", "하청", "하도급계획"),
}
_PARTICLE = re.compile(r"(?:은|는|이|가|을|를|의|에|에서|으로|로|와|과|도|만|이나|나|요|은요|는요|이야|야|좀|들)$")
_STOP = frozenset({"어떤", "어떻게", "무엇", "뭐야", "뭐", "있어", "있나", "있는지", "알려줘", "알려", "주세요", "내용",
                   "공고", "이거", "이것", "그거", "관련", "대해", "대한", "조건", "사항", "정리", "해줘", "보여줘",
                   "원문", "첨부", "어디", "얼마", "있음", "없음", "해당", "사업", "주요", "여부", "방식"})  # fmt: skip
_BOILER_NAME = re.compile(r"예규|일반\s*조건|서식|양식|보안\s*서약|청렴|행정\s*정보\s*공동\s*이용|동의서|확약서|각서|위임장")
_FORM_MARK = re.compile(r"\(\s*인\s*\)|\(\s*서명\s*\)|년\s{2,}월\s{2,}일|_{4,}|성\s*명\s*[:：]\s*$|대표자\s*[:：]\s*$", re.M)
_KIND_ORDER = {"rfp": 0, "sow": 1, "notice": 2, "special_terms": 3, "eval_criteria": 4, "other": 5, "spec_reply": 6}
# 12/7 KIM: 사전규격 의견 답변서도 색인한다. 업체 의견을 되풀이한 글이 섞여 있어 공고 요약·점검표에는 쓰지 않고,
# 질문이 의견·답변·수용 여부를 물을 때만 구절 후보에 넣는다
REPLY_KIND = "spec_reply"
_ASKS_REPLY = re.compile(r"의견|답변|이의|사전\s*규격|수용|반영|완화\s*요청|요청.*(답|받아)|질의")
# 초안 검토 때 다른 공고의 조항 사례를 보여 줄 주제(블라인드 시험 Q31·Q57, 12/6).
# trigger 는 초안에서, clause 는 첨부 본문에서 찾는다. 사례는 scripts/build_clause_examples.py 가 미리 골라 둔다
CLAUSE_TOPICS = (
    {"key": "genai", "label": "생성형 AI 활용 조항",
     "trigger": r"생성형|ChatGPT|챗GPT|외부\s*(?:AI|인공지능)|LLM",
     "clause": r"생성형\s*(?:AI|인공지능)[^.\n]{0,40}(?:입력|전송|업로드|사용\s*(?:을\s*)?(?:금지|제한)|사전\s*승인|활용\s*시)"},
    {"key": "leak", "label": "누출금지 대상정보 조항",
     "trigger": r"(?:자료|정보)[^.\n]{0,10}(?:입력|제공|반출|유출)|보안",
     "clause": r"누출\s*금지\s*대상\s*정보[^.\n]{0,40}(?:다음|아래|각\s*호|목록|은|는)"},
    {"key": "scope_change", "label": "과업 변경 심의 조항(SW진흥법 제50조)",
     "trigger": r"과업[^.\n]{0,15}(?:변경|추가)",
     "clause": r"(?:과업심의위원회|사업심의위원회|소프트웨어\s*진흥법\s*제\s*50\s*조)"},
)
_DATE_TIME = r"\d{4}\s*[.\-]\s*\d{1,2}\s*[.\-]\s*\d{1,2}.{0,12}\d{1,2}\s*:\s*\d{2}"
KEY_SENTENCES = [  # (항목, 찾는 문장들: 앞의 것부터 시도)
    ("제출·현장", [re.compile(r"(?:제안서|입찰서|서류|현장\s*설명).{0,40}" + _DATE_TIME + "|" + _DATE_TIME + r".{0,60}(?:제출|접수|방문|현장\s*설명)"),
                   re.compile(r"현장\s*설명|(?:제안서|입찰서).{0,30}(?:방문|직접)\s*제출")]),
    ("기업 규모", [re.compile(r"중소기업\s*(?:\(소상공인\)\s*)?확인서|중소기업자\s*간\s*경쟁|대기업.{0,40}(?:참여|참가).{0,10}제한"
                              r"|중견기업.{0,20}(?:참여|참가)")]),
    # 12/7 꼬리물기 8차: 관련 법령 목록 한 줄('정보통신공사업법 …'), 사업자 간 역할 문장이 업종 등록 근거로 나왔다. 자격·등록 낱말이 함께 있는 문장만
    ("업종 등록", [re.compile(r"^(?=.*(?:등록|자격|입찰\s*참가|업종|갖춘|면허|신고))(?!.*(?:역할|시행령\s*」?\s*$|법\s*」\s*$))"
                          r".*(?:(?<!중소\s)(?<!중소)소프트웨어\s*사업자(?!\s*의\s*사업\s*참여)|업종\s*코드|\(\s*1468\s*\)|\(\s*1426\s*\)|정보통신공사업(?!법)|엔지니어링사업자)")]),
    ("재공고 표기", [re.compile(r"입찰\s*재\s*공고|재\s*공고\s*(?:문|입찰\s*공고)|[(\[]\s*재\s*공고\s*[)\]]")]),
    ("공동수급·하도급", [re.compile(r"공동\s*수급.{0,30}(?:허용|불허|가능|불가|구성)|하도급.{0,30}(?:불가|금지|승인|제한)")]),
]
_SENT_MAX = 180
_TOC = re.compile(r"[·.…ㆍ‥]{4,}\s*\d+\s*$|^\s*(?:목\s*차|차\s*례)\s*$")


def _sentences(body: str) -> list[str]:
    """줄·문장 단위로 자른 짧은 문장(너무 짧거나 긴 것은 다듬는다)."""
    out = []
    for line in re.split(r"[\r\n]+|(?<=[다요])\.\s+", body or ""):
        t = re.sub(r"\s+", " ", line).strip(" -·○●□■▶※")
        if len(t) >= 8:
            out.append(t if len(t) <= _SENT_MAX else t[:_SENT_MAX] + "…")
    return out


KIND_LABEL = {"rfp": "제안요청서", "sow": "과업지시서", "notice": "공고문", "special_terms": "특수조건",
              "eval_criteria": "평가기준", "other": "기타 첨부", "spec_reply": "사전규격 의견 답변서"}  # fmt: skip


def terms(question: str) -> list[tuple[str, ...]]:
    """질문 낱말마다 함께 찾을 말 묶음. 조사와 뜻 없는 말은 뺀다."""
    return [g for _, g in labeled_terms(question)]


# 12/8 16차: '갖춰'(갖추+어 줄임)가 첨부의 '갖춘·갖추어'와 안 맞아 '한 번도 안 나옴'이라 했다. 줄인 꼴은 본디 꼴도 찾는다
_CONTRACT = {"ㅝ": "ㅜ", "ㅘ": "ㅗ", "ㅕ": "ㅣ", "ㅙ": "ㅚ"}
_V = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"


def _stems(word: str) -> tuple[str, ...]:
    if not word or not re.fullmatch("[가-힣]+", word):
        return ()
    code = ord(word[-1]) - 0xAC00
    lead, vowel, tail = code // 588, (code % 588) // 28, code % 28
    base = _CONTRACT.get(_V[vowel])
    if tail or not base:
        return ()
    syl = 0xAC00 + lead * 588 + _V.index(base) * 28
    return tuple(word[:-1] + chr(syl + t) for t in (0, 4, 8))  # 받침 없음, ㄴ, ㄹ


def labeled_terms(question: str) -> list[tuple[str, tuple[str, ...]]]:
    """(사용자가 쓴 낱말, 함께 찾을 말 묶음). '한 번도 안 나옴' 안내에는 사용자 낱말을 쓴다."""
    out: list[tuple[str, ...]] = []
    labels: list[str] = []
    for raw in re.findall(r"[가-힣]+|[A-Za-z][A-Za-z0-9]*|\d+", question.lower()):
        word = raw
        while len(word) > 2 and _PARTICLE.search(word):
            word = _PARTICLE.sub("", word)
        if len(word) < 2 or word in _STOP:
            continue
        # 12/7 15차: 'APIM'(제품명)이 'api'로 잘려 찾혔다. 앞부분 맞추기는 한글 낱말(조사가 붙는 말)에만 쓴다
        group = next((v for k, v in SYNONYMS.items() if word == k or (word.startswith(k) and re.match("[가-힣]", word))), None)
        # 그 밖의 낱말은 공고 찾기·주제 흐름과 같은 낱말 사전으로 같은 뜻 표기를 함께 찾는다(12/7 KIM)
        group = group or lexicon.forms(word)
        # 3차 점검: 줄임꼴 어간(_stems)을 찾는 말 묶음에 넣어 '급여→급인'처럼 다른 낱말이 점수를 받았다. 어간은 '안 나옴' 확인에만 쓴다.
        # 묶음에 사용자 낱말 자체가 없는 경우(제품·신원·소스)가 있어 함께 넣는다
        group = tuple(dict.fromkeys(group + ((word,) if re.match("[가-힣]", word) else ())))
        if group not in out:
            out.append(group)
            labels.append(word)
    # 12/7 꼬리물기 5차: '외부 AI 사용'을 외부·AI·사용 낱말로만 찾아 요구사항 목록이 1순위가 됐다. 생성형·외부 AI 표기를 한 묶음으로 찾는다
    if re.search(r"외부\s*(?:ai|인공지능|llm)|생성형|chat\s*gpt|챗\s*gpt|llm", question.lower()):
        genai = ("생성형", "외부 ai", "외부 인공지능", "chatgpt", "챗gpt", "llm", "상용 ai", "생성 ai")
        if not any(g[0] == "생성형" or set(g) & {"생성형", "llm"} for g in out):
            out.append(genai)
            labels.append("생성형·외부 AI")
    # '과업 범위'처럼 두 낱말이 붙어 제목이 되는 말은 붙은 꼴을 따로 찾는다(드문 말이라 무겁게 셈)
    low = re.sub(r"\s", "", question)
    if re.search(r"과업|사업", low) and re.search(r"범위|내용", low):
        out.append(("과업범위", "과업 범위", "사업범위", "사업 범위", "과업 요구사항", "과업요구사항", "주요 과업", "주요과업", "주요 구성"))
        labels.append("과업범위")
    return list(zip(labels, out))


def passages(text: str, size: int = PASSAGE_CHARS) -> list[str]:
    """줄을 이어 붙여 size 안팎의 조각으로 나눈다. 너무 긴 줄은 자른다."""
    out, cur = [], ""
    for line in text.split("\n"):
        line = " ".join(line.split())
        if not line:
            continue
        while len(line) > size + size // 3:
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:size])
            line = line[size:]
        if cur and len(cur) + len(line) + 1 > size:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n{line}" if cur else line
    if cur:
        out.append(cur)
    return out


def hits(text: str, groups: list[tuple[str, ...]]) -> list[tuple[int, bool]]:
    """낱말 묶음마다 (나온 횟수, 짧은 줄(제목)에 나왔는지)."""
    low = text.lower()
    short = [line for line in low.split("\n") if len(line) <= 25]
    return [(sum(low.count(w) for w in g), any(w in line for w in g for line in short)) for g in groups]


def rank(windows: list[str], groups: list[tuple[str, ...]]) -> list[float]:
    """구절 점수. 이 공고 안에서 드문 낱말일수록 무겁게(흔한 '데이터'보다 '망분리'), 제목 줄에 나오면 더한다."""
    found = [hits(w, groups) for w in windows]
    n = len(windows)
    weight = [max(0.1, math.log((n + 1) / (sum(1 for f in found if f[g][0]) + 0.5))) for g in range(len(groups))]
    return [sum(weight[g] * (1 + 0.15 * min(c, 3) + (0.5 if head else 0)) for g, (c, head) in enumerate(f) if c)
            for f in found]


class AttachText:
    def __init__(self, path: Path) -> None:
        self.path = path
        # 읽기 전용으로 연다(컨테이너는 읽기 전용 파일 시스템)
        self.db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro&immutable=1", uri=True, check_same_thread=False)
        self.version = self.db.execute("select value from meta where key='version'").fetchone()[0]
        examples = path.with_name("clause_examples.json")
        self.examples: dict[str, list[dict[str, str]]] = {}
        if examples.is_file():
            data = json.loads(examples.read_text(encoding="utf-8"))
            if data.get("attach_version") == self.version:
                self.examples = data.get("topics") or {}

    def clause_examples(self, draft: str, per_topic: int = 2) -> list[dict[str, str]]:
        """초안 주제에 맞는 다른 공고의 실제 조항(공고번호·파일·가린 구절)."""
        out = []
        for topic in CLAUSE_TOPICS:
            if re.search(topic["trigger"], draft or "", re.I):
                for ex in self.examples.get(topic["key"], [])[:per_topic]:
                    out.append({"topic": topic["label"], **ex})
        return out

    @classmethod
    def load(cls, path: str | Path | None) -> AttachText | None:
        if not path or not Path(path).is_file():
            return None
        return cls(Path(path))

    def docs(self, notice_no: str, replies: bool = False) -> list[tuple[str, str, str]]:
        """(문서 종류, 파일 이름, 가린 본문). 사전규격 의견 답변서는 replies=True 일 때만."""
        row = self.db.execute("select docs from notice where notice_no=?", (notice_no,)).fetchone()
        if not row:
            return []
        out = []
        for doc_id in json.loads(row[0]):
            got = self.db.execute("select kind, name, body from doc where doc_id=?", (doc_id,)).fetchone()
            if got and (replies or got[0] != REPLY_KIND):
                out.append((got[0], got[1], zlib.decompress(got[2]).decode("utf-8")))
        return out

    def key_sentences(self, notice_no: str) -> list[tuple[str, str, str]]:
        """공고 찾기에서 질문 없이도 보여 줄 첨부 문장(12/6 블라인드 6차: 답하는 쪽이 첨부를 따로 묻지 않아
        제출 일시·중소기업 확인서·재공고 표기를 놓쳤다). (항목, 문서 이름, 문장) — 항목마다 처음 찾은 한 문장."""
        docs = sorted(self.docs(notice_no), key=lambda d: _KIND_ORDER.get(d[0], 9))
        out: list[tuple[str, str, str]] = []
        texts = [(kind, _sentences(body)) for kind, _, body in docs]
        for label, rules in KEY_SENTENCES:
            # '용 역 입 찰 재 공 고'처럼 글자마다 띄운 제목도 잡도록 띄어쓰기를 지운 글에서도 찾는다
            # 12/6 꼬리물기 2차: 목차 줄('제안서 작성 요령 ····· 12')이 핵심 문장으로 뽑혔다
            found = next(((kind, ln) for rx in rules for kind, lines in texts for ln in lines
                          if not _TOC.search(ln) and (rx.search(ln) or rx.search(re.sub(r"\s", "", ln)))), None)
            if found:
                out.append((label, KIND_LABEL.get(found[0], found[0]), found[1]))
        return out

    def find(self, notice_no: str, question: str, limit: int = MAX_PASSAGES) -> dict[str, Any]:
        """질문 낱말이 가장 많이 겹치는 구절. 같은 구절(재공고·중복 첨부)은 한 번만."""
        asks_reply = bool(_ASKS_REPLY.search(question or ""))
        docs = self.docs(notice_no, replies=asks_reply)
        labeled = labeled_terms(question)
        groups = [g for _, g in labeled]
        names = {g: lab for lab, g in labeled}
        # 반 구절 조각 두 개씩 겹쳐 본다(제목이 구절 끝에 걸려 내용이 잘리지 않게)
        windows: list[tuple[int, int, str, str]] = []  # (문서 번호, 조각 번호, 첫 조각, 이은 글)
        for d, (_, _, body) in enumerate(docs):
            pieces = passages(body, PASSAGE_CHARS // 2)
            for i, piece in enumerate(pieces):
                text = "\n".join(pieces[i:i + 2])
                # 12/6 꼬리물기 3차: '[별표 3] 누출금지 대상 정보', '기술 및 기능(30)'처럼 구절이 제목에서 끝나 내용을 못 봤다.
                # 끝 줄이 짧은 제목이면 다음 조각까지 잇는다
                if i + 2 < len(pieces) and len(text.rsplit("\n", 1)[-1]) <= 30:
                    text += "\n" + pieces[i + 2]
                windows.append((d, i, piece, text))
        scores = rank([w[3] for w in windows], groups) if groups else [0.0] * len(windows)
        if asks_reply:  # 의견·답변을 물으면 답변서 구절을 앞에 둔다
            scores = [sc * 1.5 if docs[w[0]][0] == REPLY_KIND else sc for sc, w in zip(scores, windows)]
        # 17차: 첨부된 표준 예규·계약일반조건·빈 서식(보안서약서, 실적증명 서식)이 '승인'·'근무' 같은 낱말만 겹쳐
        # 공고문·제안요청서의 해당 조항을 밀어냈다. 일반 문서·빈 서식 구절은 점수를 낮춘다
        scores = [sc * (0.5 if (docs[w[0]][0] in ("other", "special_terms") and _BOILER_NAME.search(docs[w[0]][1] or ""))
                         or len(_FORM_MARK.findall(w[3])) >= 2 else 1.0)
                  for sc, w in zip(scores, windows)]
        order = sorted(range(len(windows)), key=lambda k: (-scores[k], _KIND_ORDER.get(docs[windows[k][0]][0], 9), k))
        # 17차: '인력·보안', '하도급과 인력'처럼 여러 항목을 한 질문에 넣으면 구절 다섯 개가 모두 한 항목으로 쏠렸다.
        # 항목(낱말 묶음)마다 그 낱말이 든 가장 좋은 구절을 먼저 하나씩 앞에 둔다
        if len(groups) > 1:
            first: list[int] = []
            for g in groups:
                best = next((k for k in order if scores[k] > 0 and any(w in windows[k][3].lower() for w in g)), None)
                if best is not None and best not in first:
                    first.append(best)
            order = first + [k for k in order if k not in first]
        picked: list[dict[str, Any]] = []
        used: set[tuple[int, int]] = set()
        shown: set[str] = set()  # 재공고·중복 첨부의 같은 글은 한 번만
        for k in order:
            d, i, piece, text = windows[k]
            if scores[k] <= 0 or len(picked) >= limit:
                break
            keys = {re.sub(r"\s", "", p) for p in passages(text, PASSAGE_CHARS // 2)}
            if (d, i) in used or (d, i + 1) in used or keys & shown:
                continue
            used |= {(d, i), (d, i + 1)}
            shown |= keys
            kind, name, _ = docs[d]
            picked.append({"doc_kind": kind, "doc_label": KIND_LABEL.get(kind, kind), "file_name": name,
                           "text": text if len(text) <= MAX_CHARS else text[:MAX_CHARS] + "…(구절이 길어 여기서 잘림)"})
        # 12/6 꼬리물기: 답이 없는데 낱말 하나만 겹친 구절 5개를 돌려주고 '없음' 표시가 없었다.
        # 첨부 전체에서 한 번도 안 나온 질문 낱말과, 구절마다 겹친 낱말 수를 함께 준다
        # 12/6 꼬리물기 2차: '예외 인정'처럼 띄어 쓴 말, 일부러 붙여 만든 '과업범위' 묶음이 '한 번도 안 나옴'으로 잘못 경고됐다.
        # 띄어쓰기를 지운 글에서도 찾고, 붙여 만든 묶음은 경고에서 뺀다
        whole = "\n".join(body for _, _, body in docs)
        # 12/8 18차 재확인: '학술연구용역'이 첨부의 '학술·연구용역'과 안 맞아 '한 번도 안 나옴'이라 했다. 가운뎃점·마침표도 지운다
        flat = re.sub(r"[\s·ㆍ.∙・]", "", whole.lower())
        missing_groups = [g for g in groups if g[0] != "과업범위" and not any(re.sub(r"\s", "", w) in flat for w in g + _stems(names.get(g, "")))]
        missing = list(dict.fromkeys(names[g] for g in missing_groups))
        for row in picked:
            row["matched"] = sum(1 for c, _ in hits(row["text"], groups) if c)
            row["text"] = mask_text(row["text"])  # 12/7: 만들 때 놓친 연락처(띄어 쓴 번호)를 내보내기 전에 한 번 더 가린다
        # 12/7 15차: 질문 낱말이 첨부에 한 번도 없는데도 무관한 구절 5개(시스템 목록·청렴 문구)를 답처럼 돌려줬다.
        # 질문 낱말이 하나도 없으면 구절을 내지 않고, 찾은 낱말이 셋 이상이면 그중 둘 이상 겹친 구절만 낸다
        found = [g for g in groups if g not in missing_groups]
        if groups and not found:
            picked = []
        elif len(found) >= 3:
            picked = [r for r in picked if r["matched"] >= 2] or picked[:1]
        return {"docs": len(docs), "terms": [names[g] for g in groups], "passages": picked, "missing": missing}
