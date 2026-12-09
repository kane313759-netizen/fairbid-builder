#!/usr/bin/env python3
"""주릅AI 초안을 한글(HWPX) 파일로 만드는 단독 스크립트 (표준 라이브러리만 사용).
주릅AI MCP 서버(src/hwpx_writer.py, src/draft_file.py)와 같은 코드로, 같은 입력이면 서버와 같은 바이트가 나온다.
사용: python3 jureup_hwpx.py 입력.json [출력폴더=out]
입력 JSON: {"kind": "rfp_section|prespec_notice|checklist|proposal_outline|prespec_opinion|other",
            "title": "...", "notice_no": "...(선택)", "sections": [{"heading": "...", "body": "..."}], "sources": ["..."]}
출력: 출력폴더/<파일 이름>.hwpx, 표준 출력에 {"file": 경로, "bytes": n, "sha256": ...} 한 줄.
"""
from __future__ import annotations
import hashlib
import json
import os
import sys
from typing import Any

# ---- hwpx_writer.py ----
"""한글(HWPX) 문서를 직접 쓴다 (12/6 KIM: 보고서는 한글 파일로). 외부 라이브러리 없이 OWPML XML 을 zip 으로 묶는다.

쓸 수 있는 것: 제목·소제목·본문 문단, 표(머리행 회색), PNG 그림. 같은 내용이면 같은 바이트가 나온다
(zip 시각 고정, 파일 순서 고정, id 는 순번).
"""


import io
import re
import struct
import zipfile
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

NS = ('xmlns:ha="http://www.hancom.co.kr/hwpml/2011/app" xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" '
      'xmlns:hp10="http://www.hancom.co.kr/hwpml/2016/paragraph" xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
      'xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core" xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head" '
      'xmlns:hhs="http://www.hancom.co.kr/hwpml/2011/history" xmlns:hm="http://www.hancom.co.kr/hwpml/2011/master-page" '
      'xmlns:hpf="http://www.hancom.co.kr/schema/2011/hpf" xmlns:dc="http://purl.org/dc/elements/1.1/" '
      'xmlns:opf="http://www.idpf.org/2007/opf/" xmlns:ooxmlchart="http://www.hancom.co.kr/hwpml/2016/ooxmlchart" '
      'xmlns:hwpunitchar="http://www.hancom.co.kr/hwpml/2016/HwpUnitChar" xmlns:epub="http://www.idpf.org/2007/ops" '
      'xmlns:config="urn:oasis:names:tc:opendocument:xmlns:config:1.0"')
XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>'
DATE = (2026, 11, 30, 0, 0, 0)  # zip 안 파일 시각(동결 기준일로 고정)
PAGE_W, PAGE_H, MARGIN_LR, MARGIN_TB = 59528, 84186, 5669, 4251  # A4, HWPUNIT(1/7200인치)
TEXT_W = PAGE_W - 2 * MARGIN_LR
FONTS = (("함초롬돋움", None), ("HY헤드라인M", "함초롬돋움"))  # 본문, 제목(없으면 함초롬돋움으로)
FONT = FONTS[0][0]
LANGS = ("HANGUL", "LATIN", "HANJA", "JAPANESE", "OTHER", "SYMBOL", "USER")

# 색(보고서 전체에서 같은 색만 쓴다): 남색 계열 하나 + 회색 + 경고 하나
NAVY, ACCENT, LIGHT, ZEBRA, LINE, GRAY, INK = "#1F3864", "#2E5F98", "#EEF3F9", "#F7F9FC", "#C9D3E0", "#6B7280", "#222222"
WARN_C, WARN_BG, PAPER = "#B4442C", "#FDF3E7", "#FAFBFC"

# 글자 모양: (id, 크기 1/100pt, 굵게, 색)
# 글자 모양: (id, 크기 1/100pt, 굵게, 색, 글꼴 번호(FONTS))
CHARS = [(0, 1050, False, INK, 0), (1, 950, True, "#AFC3E3", 0), (2, 2100, False, "#FFFFFF", 1), (3, 900, False, "#D5DFEE", 0),
         (4, 1450, False, NAVY, 1), (5, 1100, True, "#1F2937", 0), (6, 880, False, GRAY, 0), (7, 950, True, "#FFFFFF", 0),
         (8, 950, False, INK, 0), (9, 950, True, NAVY, 0), (10, 1800, False, NAVY, 1), (11, 880, False, GRAY, 0),
         (12, 1050, True, NAVY, 0), (13, 880, True, NAVY, 0), (14, 1050, True, WARN_C, 0), (15, 1450, False, ACCENT, 1),
         (16, 1150, False, NAVY, 1), (17, 1150, False, WARN_C, 1),
         (18, 950, True, "#2E7D4F", 0), (19, 950, True, "#B7791F", 0), (20, 950, True, WARN_C, 0), (21, 1050, True, WARN_C, 0)]
(BODY, COVER_KIND, COVER_TITLE, COVER_META, HEAD, SUB, NOTE, TH, TD, TD_B, KPI_NUM, KPI_LABEL,
 LEAD, CAPTION, WARN, HEAD_NUM, BOX_TITLE, WARN_TITLE, OK_C, CHECK_C, BAD_C, BODY_WARN_B) = range(22)
HEAD_NUM_W = 22  # 색 칸 안의 흰 절 번호
CHARS.append((22, 1450, False, "#FFFFFF", 1))
_COLOR_CHARS = ("#2563EB", "#0D9488", "#7C3AED", "#EA580C", "#E11D48", "#16A34A", "#D97706")
for _i, _c in enumerate(_COLOR_CHARS):
    CHARS.append((23 + _i, 1800, False, _c, 1))  # 카드 큰 숫자(색)
for _i, _c in enumerate(_COLOR_CHARS):
    CHARS.append((30 + _i, 1050, True, _c, 0))   # 본문 강조(색)


def value_char(color: int) -> int:
    return 23 + color


def strong_char(color: int) -> int:
    return 30 + color
# 표 칸 글자가 이 낱말로 시작하면 색으로 판정을 구분한다
STATUS_CHAR = {"걸린 조건 안 보임": OK_C, "확인 필요": CHECK_C, "유찰과 연관": BAD_C, "수용": OK_C, "불수용": BAD_C}
# 강조: **굵게**, 따옴표 등급('매우 높음'), 숫자+단위
_EMPH = re.compile(r"\*\*(.+?)\*\*|('[^'\n]{1,14}')|([-+]?\d[\d,.]*\s*(?:%p|%|곳|건|억\s?원|억원|만\s?원|원|일|점|배))")


def emph(text: str, base: int = BODY, strong: int = LEAD) -> list[tuple[str, int]]:
    """핵심 숫자·등급을 굵게. '**…**' 는 표시만 지우고 굵게."""
    out, pos = [], 0
    for m in _EMPH.finditer(text):
        out.append((text[pos:m.start()], base))
        out.append((m.group(1) or m.group(2) or m.group(3), strong))
        pos = m.end()
    out.append((text[pos:], base))
    return [(t, c) for t, c in out if t]
TITLE = COVER_TITLE  # 예전 이름

# 문단 모양: (id, 정렬, 줄 간격 %, 위 간격, 아래 간격, 문단 테두리, 왼쪽 여백, 들여쓰기)
PARAS = [(0, "JUSTIFY", 170, 0, 500, 2, 0, 0), (1, "CENTER", 150, 0, 300, 2, 0, 0),
         (2, "LEFT", 140, 2000, 500, 2, 0, 0), (3, "LEFT", 150, 0, 300, 2, 0, 0),
         (4, "CENTER", 130, 0, 0, 2, 0, 0), (5, "LEFT", 140, 0, 0, 2, 0, 0), (6, "RIGHT", 130, 0, 0, 2, 0, 0),
         (7, "LEFT", 150, 0, 120, 2, 0, 0), (8, "CENTER", 140, 250, 800, 2, 0, 0), (9, "LEFT", 100, 0, 0, 2, 0, 0),
         (10, "JUSTIFY", 165, 0, 350, 2, 0, -1300), (11, "LEFT", 140, 900, 300, 2, 0, 0),
         (12, "CENTER", 130, 0, 80, 2, 0, 0), (13, "LEFT", 140, 350, 200, 2, 0, 0), (14, "LEFT", 135, 0, 0, 2, 0, 0)]
(P_BODY, P_CENTER, P_HEAD, P_NOTE, P_CELL, P_CELL_L, P_CELL_R, P_COVER, P_CAPTION, P_GAP, P_ITEM, P_SUB, P_KPI,
 P_CAPTION_T, P_COVER_TITLE) = range(15)

# 테두리·배경: id → (위·아래·왼쪽·오른쪽 선 {면: (종류, 굵기, 색)}, 배경색)
_N = ("NONE", "0.1 mm", "#000000")
FILLS = {
    1: ({}, None), 2: ({}, "none"),
    3: ({"top": ("SOLID", "0.12 mm", LINE), "bottom": ("SOLID", "0.12 mm", LINE)}, None),          # 표 칸
    4: ({k: ("SOLID", "0.12 mm", NAVY) for k in ("top", "bottom", "left", "right")}, NAVY),      # 표 머리
    5: ({"bottom": ("SOLID", "0.4 mm", NAVY)}, None),                                           # 소제목 밑줄
    6: ({"top": ("SOLID", "0.12 mm", LINE), "bottom": ("SOLID", "0.12 mm", LINE)}, ZEBRA),       # 표 줄무늬
    7: ({}, NAVY),                                                                               # 표지 띠
    8: ({k: ("SOLID", "2.0 mm", "#FFFFFF") for k in ("top", "bottom", "left", "right")}, LIGHT),  # 숫자 카드
    9: ({"left": ("SOLID", "2.0 mm", ACCENT)}, LIGHT),                                           # 핵심 상자
    10: ({k: ("SOLID", "0.12 mm", LINE) for k in ("top", "bottom", "left", "right")}, PAPER),    # 한계 상자
    11: ({"left": ("SOLID", "2.0 mm", WARN_C)}, WARN_BG),                                        # 주의 상자
    12: ({"top": ("SOLID", "0.12 mm", LINE), "bottom": ("SOLID", "0.12 mm", LINE)}, LIGHT),     # 표 첫 열 강조
}
F_CELL, F_TH, F_ZEBRA, F_COVER, F_KPI, F_BOX, F_PLAIN_BOX, F_WARN = 3, 4, 6, 7, 8, 9, 10, 11

# 12/6 KIM: 더 알록달록하게. 절마다 색을 바꾸고(번호 칸·밑줄·표 머리), 카드마다 색을 준다. (진한 색, 옅은 바탕)
PALETTE = [("#2563EB", "#EAF1FE"), ("#0D9488", "#E6F6F4"), ("#7C3AED", "#F1EBFE"), ("#EA580C", "#FDEEE5"),
           ("#E11D48", "#FDE8EE"), ("#16A34A", "#E8F6EE"), ("#D97706", "#FDF3E2")]
BLUE, TEAL, VIOLET, ORANGE, ROSE, GREEN, AMBER = range(len(PALETTE))
_WHITE2 = ("SOLID", "2.0 mm", "#FFFFFF")
for _i, (_strong, _tint) in enumerate(PALETTE):
    _b = 13 + _i * 5  # 테두리 id 는 1부터 빈틈없이 이어져야 한다(뷰어가 순서로 찾음)
    FILLS[_b] = ({k: ("SOLID", "0.12 mm", _strong) for k in ("top", "bottom", "left", "right")}, _strong)  # 표 머리
    FILLS[_b + 1] = ({}, _strong)                                                                         # 번호 칸·띠
    FILLS[_b + 2] = ({"bottom": ("SOLID", "0.5 mm", _strong)}, None)                                      # 제목 밑줄
    FILLS[_b + 3] = ({"top": ("SOLID", "2.0 mm", _strong), "left": _WHITE2, "right": _WHITE2, "bottom": _WHITE2}, _tint)  # 카드
    FILLS[_b + 4] = ({"left": ("SOLID", "2.0 mm", _strong)}, _tint)                                       # 상자


def fill_of(color: int, part: str) -> int:
    return 13 + color * 5 + {"th": 0, "solid": 1, "rule": 2, "card": 3, "box": 4}[part]


def _font_faces() -> str:
    def font(i: int, face: str, subst: str | None) -> str:
        sub = f'<hh:substFont face="{subst}" type="TTF" isEmbedded="0" binaryItemIDRef=""/>' if subst else ""
        return (f'<hh:font id="{i}" face="{face}" type="TTF" isEmbedded="0">{sub}'
                '<hh:typeInfo familyType="FCAT_GOTHIC" weight="5" proportion="3" contrast="2" strokeVariation="0" armStyle="0" '
                'letterform="2" midline="0" xHeight="4"/></hh:font>')
    faces = "".join(f'<hh:fontface lang="{lang}" fontCnt="{len(FONTS)}">'
                    + "".join(font(i, f, sub) for i, (f, sub) in enumerate(FONTS)) + '</hh:fontface>' for lang in LANGS)
    return f'<hh:fontfaces itemCnt="{len(LANGS)}">{faces}</hh:fontfaces>'


def _border_fill(id_: int, lines: dict[str, tuple[str, str, str]], fill: str | None) -> str:
    sides = "".join(f'<hh:{s}Border type="{t}" width="{w}" color="{c}"/>'
                    for s in ("left", "right", "top", "bottom") for t, w, c in [lines.get(s, _N)])
    brush = f'<hc:fillBrush><hc:winBrush faceColor="{fill}" hatchColor="#999999" alpha="0"/></hc:fillBrush>' if fill else ""
    return (f'<hh:borderFill id="{id_}" threeD="0" shadow="0" centerLine="NONE" breakCellSeparateLine="0">'
            '<hh:slash type="NONE" Crooked="0" isCounter="0"/><hh:backSlash type="NONE" Crooked="0" isCounter="0"/>'
            f'{sides}<hh:diagonal type="SOLID" width="0.1 mm" color="#000000"/>{brush}</hh:borderFill>')


def _char_pr(id_: int, size: int, bold: bool, color: str, font: int = 0) -> str:
    seven = lambda v: " ".join(f'{k}="{v}"' for k in ("hangul", "latin", "hanja", "japanese", "other", "symbol", "user"))  # noqa: E731
    return (f'<hh:charPr id="{id_}" height="{size}" textColor="{color}" shadeColor="none" useFontSpace="0" useKerning="0" '
            f'symMark="NONE" borderFillIDRef="2"><hh:fontRef {seven(font)}/><hh:ratio {seven(100)}/><hh:spacing {seven(0)}/>'
            f'<hh:relSz {seven(100)}/><hh:offset {seven(0)}/>{"<hh:bold/>" if bold else ""}'
            '<hh:underline type="NONE" shape="SOLID" color="#000000"/><hh:strikeout shape="NONE" color="#000000"/>'
            '<hh:outline type="NONE"/><hh:shadow type="NONE" color="#B2B2B2" offsetX="10" offsetY="10"/></hh:charPr>')


def _para_pr(id_: int, align: str, spacing: int, prev: int, nxt: int, border: int, left: int, indent: int) -> str:
    margin = (f'<hh:margin><hc:intent value="{indent}" unit="HWPUNIT"/><hc:left value="{left}" unit="HWPUNIT"/><hc:right value="0" unit="HWPUNIT"/>'
              f'<hc:prev value="{prev}" unit="HWPUNIT"/><hc:next value="{nxt}" unit="HWPUNIT"/></hh:margin>'
              f'<hh:lineSpacing type="PERCENT" value="{spacing}" unit="HWPUNIT"/>')
    pad = 280 if border != 2 else 0
    return (f'<hh:paraPr id="{id_}" tabPrIDRef="0" condense="0" fontLineHeight="0" snapToGrid="1" suppressLineNumbers="0" checked="0" textDir="LTR">'
            f'<hh:align horizontal="{align}" vertical="BASELINE"/><hh:heading type="NONE" idRef="0" level="0"/>'
            '<hh:breakSetting breakLatinWord="KEEP_WORD" breakNonLatinWord="KEEP_WORD" widowOrphan="1" '
            f'keepWithNext="{int(id_ in (2, 11, 13))}" keepLines="0" '
            'pageBreakBefore="0" lineWrap="BREAK"/><hh:autoSpacing eAsianEng="0" eAsianNum="0"/>'
            f'<hp:switch><hp:case hp:required-namespace="http://www.hancom.co.kr/hwpml/2016/HwpUnitChar">{margin}</hp:case>'
            f'<hp:default>{margin}</hp:default></hp:switch>'
            f'<hh:border borderFillIDRef="{border}" offsetLeft="0" offsetRight="0" offsetTop="0" offsetBottom="{pad}" connect="0" ignoreMargin="0"/></hh:paraPr>')


def header_xml() -> str:
    fills = "".join(_border_fill(i, *FILLS[i]) for i in sorted(FILLS))
    chars = "".join(_char_pr(*c) for c in CHARS)
    paras = "".join(_para_pr(*p) for p in PARAS)
    return (f'{XML}<hh:head {NS} version="1.4" secCnt="1"><hh:beginNum page="1" footnote="1" endnote="1" pic="1" tbl="1" equation="1"/>'
            f'<hh:refList>{_font_faces()}<hh:borderFills itemCnt="{len(FILLS)}">{fills}</hh:borderFills>'
            f'<hh:charProperties itemCnt="{len(CHARS)}">{chars}</hh:charProperties>'
            '<hh:tabProperties itemCnt="1"><hh:tabPr id="0" autoTabLeft="0" autoTabRight="0"/></hh:tabProperties>'
            '<hh:numberings itemCnt="0"/>'
            f'<hh:paraProperties itemCnt="{len(PARAS)}">{paras}</hh:paraProperties>'
            '<hh:styles itemCnt="1"><hh:style id="0" type="PARA" name="바탕글" engName="Normal" paraPrIDRef="0" charPrIDRef="0" '
            'nextStyleIDRef="0" langID="1042" lockForm="0"/></hh:styles></hh:refList>'
            '<hh:compatibleDocument targetProgram="HWP201X"><hh:layoutCompatibility/></hh:compatibleDocument>'
            '<hh:docOption><hh:linkinfo path="" pageInherit="0" footnoteInherit="0"/></hh:docOption>'
            '<hh:trackchageConfig flags="56"/></hh:head>')


SEC_PR = (f'<hp:secPr id="" textDirection="HORIZONTAL" spaceColumns="1134" tabStop="8000" tabStopVal="4000" tabStopUnit="HWPUNIT" '
          'outlineShapeIDRef="0" memoShapeIDRef="0" textVerticalWidthHead="0" masterPageCnt="0">'
          '<hp:grid lineGrid="0" charGrid="0" wonggojiFormat="0"/><hp:startNum pageStartsOn="BOTH" page="0" pic="0" tbl="0" equation="0"/>'
          '<hp:visibility hideFirstHeader="0" hideFirstFooter="0" hideFirstMasterPage="0" border="SHOW_ALL" fill="SHOW_ALL" '
          'hideFirstPageNum="0" hideFirstEmptyLine="0" showLineNumber="0"/>'
          '<hp:lineNumberShape restartType="0" countBy="0" distance="0" startNumber="0"/>'
          f'<hp:pagePr landscape="WIDELY" width="{PAGE_W}" height="{PAGE_H}" gutterType="LEFT_ONLY">'
          f'<hp:margin header="2834" footer="2834" gutter="0" left="{MARGIN_LR}" right="{MARGIN_LR}" top="{MARGIN_TB}" bottom="{MARGIN_TB}"/></hp:pagePr>'
          '<hp:footNotePr><hp:autoNumFormat type="DIGIT" userChar="" prefixChar="" suffixChar=")" supscript="0"/>'
          '<hp:noteLine length="-1" type="SOLID" width="0.12 mm" color="#000000"/><hp:noteSpacing betweenNotes="283" belowLine="567" aboveLine="850"/>'
          '<hp:numbering type="CONTINUOUS" newNum="1"/><hp:placement place="EACH_COLUMN" beneathText="0"/></hp:footNotePr>'
          '<hp:endNotePr><hp:autoNumFormat type="DIGIT" userChar="" prefixChar="" suffixChar=")" supscript="0"/>'
          '<hp:noteLine length="14692344" type="SOLID" width="0.12 mm" color="#000000"/><hp:noteSpacing betweenNotes="0" belowLine="567" aboveLine="850"/>'
          '<hp:numbering type="CONTINUOUS" newNum="1"/><hp:placement place="END_OF_DOCUMENT" beneathText="0"/></hp:endNotePr>'
          '<hp:pageBorderFill type="BOTH" borderFillIDRef="1" textBorder="PAPER" headerInside="0" footerInside="0" fillArea="PAPER">'
          '<hp:offset left="1417" right="1417" top="1417" bottom="1417"/></hp:pageBorderFill></hp:secPr>'
          '<hp:ctrl><hp:colPr id="" type="NEWSPAPER" layout="LEFT" colCount="1" sameSz="1" sameGap="0"/></hp:ctrl>'
          '<hp:ctrl><hp:pageNum pos="BOTTOM_CENTER" formatType="DIGIT" sideChar="-"/></hp:ctrl>')


def png_size(data: bytes) -> tuple[int, int]:
    return struct.unpack(">II", data[16:24])


_NUMERIC = re.compile(r"^[-+]?[\d,.]+\s*(?:%p?|원|억 원|억|곳|건|일|점)?(?:\s*\(.*\))?$|^-$")


def _lines(text: str, width: int, char_w: int = 900) -> int:
    """칸 너비(HWPUNIT)에 9pt 글자가 몇 줄로 들어가는지 대강 센다(한글 1자 ≈ 900, 영문·숫자 ≈ 500)."""
    units = sum(char_w if ord(ch) > 0x2E80 else char_w * 11 // 20 for ch in text)
    return max(1, -(-units // max(width, 1)))


@dataclass
class Document:
    """보고서 한 편. 표지 → 숫자 카드 → 핵심 상자 → 번호 붙은 절(본문·표·그림) 순서로 쌓는다."""

    title: str
    parts: list[str] = field(default_factory=list)
    images: list[bytes] = field(default_factory=list)
    _ids: int = 0
    _tables: int = 0
    _figures: int = 0
    _cover: str = ""
    _color: int = 0  # 지금 절의 색(PALETTE 번호)

    def _id(self) -> int:
        self._ids += 1
        return self._ids

    def _p(self, inner: str, para: int = P_BODY) -> str:
        return f'<hp:p id="{self._id()}" paraPrIDRef="{para}" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">{inner}</hp:p>'

    wording: tuple[tuple[str, str], ...] = ()  # 보고서 용어로 바꿀 말(예: 유사 공고 → 유사 공고)

    def _run(self, text: str, char: int = BODY) -> str:
        for old, new in self.wording:
            text = text.replace(old, new)
        return f'<hp:run charPrIDRef="{char}"><hp:t>{escape(text)}</hp:t></hp:run>'

    def _runs(self, runs: list[tuple[str, int]], para: int) -> str:
        return self._p("".join(self._run(t, c) for t, c in runs if t), para)

    # ---- 표(모든 상자·카드도 표로 그린다) ----
    def _tbl(self, cells: list[list[tuple[str, int]]], col_w: list[int], heights: list[int], spacing: int = 0,
             margin: tuple[int, int, int, int] = (500, 500, 260, 260)) -> str:
        """cells[r][c] = (칸 안 문단 XML, 테두리 id)."""
        ml, mr, mt, mb = margin
        trs = []
        for r, row in enumerate(cells):
            tcs = []
            for c, (inner, fill) in enumerate(row):
                tcs.append(f'<hp:tc name="" header="0" hasMargin="1" protect="0" editable="0" dirty="0" borderFillIDRef="{fill}">'
                           '<hp:subList id="" textDirection="HORIZONTAL" lineWrap="BREAK" vertAlign="CENTER" linkListIDRef="0" '
                           f'linkListNextIDRef="0" textWidth="0" textHeight="0" hasTextRef="0" hasNumRef="0">{inner}</hp:subList>'
                           f'<hp:cellAddr colAddr="{c}" rowAddr="{r}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
                           f'<hp:cellSz width="{col_w[c]}" height="{heights[r]}"/><hp:cellMargin left="{ml}" right="{mr}" top="{mt}" bottom="{mb}"/></hp:tc>')
            trs.append(f'<hp:tr>{"".join(tcs)}</hp:tr>')
        return (f'<hp:tbl id="{self._id()}" zOrder="0" numberingType="TABLE" textWrap="TOP_AND_BOTTOM" textFlow="BOTH_SIDES" lock="0" '
                f'dropcapstyle="None" pageBreak="CELL" repeatHeader="1" rowCnt="{len(cells)}" colCnt="{len(col_w)}" cellSpacing="{spacing}" '
                f'borderFillIDRef="1" noAdjust="0"><hp:sz width="{sum(col_w)}" widthRelTo="ABSOLUTE" height="{sum(heights)}" '
                'heightRelTo="ABSOLUTE" protect="0"/><hp:pos treatAsChar="1" affectLSpacing="0" flowWithText="1" allowOverlap="0" '
                'holdAnchorAndSO="0" vertRelTo="PARA" horzRelTo="PARA" vertAlign="TOP" horzAlign="LEFT" vertOffset="0" horzOffset="0"/>'
                f'<hp:outMargin left="0" right="0" top="0" bottom="0"/><hp:inMargin left="{ml}" right="{mr}" top="{mt}" bottom="{mb}"/>'
                f'{"".join(trs)}</hp:tbl>')

    def _place(self, tbl: str, para: int = P_CENTER) -> str:
        return self._p(f'<hp:run charPrIDRef="{BODY}">{tbl}</hp:run>', para)

    # ---- 꾸밈 요소 ----
    def cover(self, kind: str, meta: str) -> None:
        """맨 위 남색 띠: 보고 종류(작게) · 제목(크게) · 공고번호·기준일(작게)."""
        inner = (self._runs([(kind, COVER_KIND)], P_COVER) + self._runs([(self.title, COVER_TITLE)], P_COVER_TITLE)
                 + self._runs([(" ", NOTE)], P_GAP) + self._runs([(meta, COVER_META)], P_COVER))
        lines = _lines(self.title, TEXT_W - 2800, 2100)
        self._cover = self._tbl([[(inner, F_COVER)]], [TEXT_W], [4600 + 3000 * lines], margin=(1400, 1400, 1200, 1100))
        self.parts.insert(0, self._runs([(" ", NOTE)], P_GAP))

    def kpis(self, cards: list[tuple]) -> None:
        """숫자 카드 한 줄: (이름, 큰 값, 작은 설명[, 색 번호]). 색이 없으면 차례대로."""
        if not cards:
            return
        w = TEXT_W // len(cards)
        row = []
        for i, card in enumerate(cards):
            label, value, sub = card[:3]
            color = card[3] if len(card) > 3 else (BLUE, TEAL, VIOLET, ORANGE)[i % 4]
            row.append((self._runs([(label, KPI_LABEL)], P_KPI) + self._runs([(value, value_char(color))], P_KPI)
                        + self._runs([(sub, KPI_LABEL)], P_KPI), fill_of(color, "card")))
        self.parts.append(self._place(self._tbl([row], [w] * len(cards), [5000], margin=(300, 300, 550, 550))))
        self.gap()

    def box(self, title: str, lines: list[str], tone: str = "key") -> None:
        """왼쪽에 색 띠가 있는 상자. tone: key(핵심, 남색) · warn(주의, 주황) · plain(한계, 회색 테두리)."""
        fill = {"key": fill_of(BLUE, "box"), "warn": fill_of(ORANGE, "box"), "plain": F_PLAIN_BOX}[tone]
        head_char = {"key": BOX_TITLE, "warn": WARN_TITLE, "plain": SUB}[tone]
        num_char = {"key": LEAD, "warn": WARN, "plain": SUB}[tone]
        inner = (self._runs([(title, head_char)], P_COVER) + self._runs([(" ", NOTE)], P_GAP)) if title else ""
        strong = BODY_WARN_B if tone == "warn" else LEAD
        if tone == "plain":
            inner += "".join(self._runs([(line, NOTE)], P_BODY) for line in lines)
        else:
            inner += "".join(self._runs([("▪  ", num_char), *emph(line, BODY, strong)], P_ITEM) for line in lines)
        height = 2400 + sum(1900 * _lines(line, TEXT_W - 2400, 1050) for line in lines)
        self.parts.append(self._place(self._tbl([[(inner, fill)]], [TEXT_W], [height], margin=(1000, 800, 700, 650))))
        self.gap()

    def gap(self) -> None:
        self.parts.append(self._runs([(" ", NOTE)], P_GAP))

    # ---- 글 ----
    def paragraph(self, text: str, char: int = BODY, para: int = P_BODY) -> None:
        self.parts.append(self._p(self._run(text, char), para))

    def rich(self, runs: list[tuple[str, int]], para: int = P_BODY) -> None:
        """여러 글자 모양을 한 문단에(예: 굵은 머리말 + 본문)."""
        self.parts.append(self._runs(runs, para))

    def lead(self, head: str, text: str) -> None:
        """굵은 한 마디로 시작하는 문단('판단: …')."""
        self.rich([(head + "  ", LEAD), *emph(text)])

    def items(self, lines: list[str]) -> None:
        """번호 목록(둘째 줄부터 들여 씀)."""
        for line in lines:
            self.rich([("▪  ", LEAD), *emph(line)], P_ITEM)

    def heading(self, text: str) -> None:
        """'3. 경쟁 전망' → 번호는 밝은 남색, 제목은 남색, 밑줄."""
        num, _, rest = text.partition(". ")
        # 밑줄은 문단 테두리 대신 표의 아래 선으로 그린다(문단 테두리는 뷰어에 따라 다음 줄을 가로지름)
        if rest and num.isdigit():
            self._color = (int(num) - 1) % len(PALETTE)
            num_cell = (self._runs([(num, HEAD_NUM_W)], P_CELL), fill_of(self._color, "solid"))
            title_cell = (self._runs([(rest, HEAD)], P_CELL_L), fill_of(self._color, "rule"))
            tbl = self._tbl([[num_cell, title_cell]], [1900, TEXT_W - 1900], [2000], margin=(400, 400, 150, 150))
        else:
            tbl = self._tbl([[(self._runs([(text, HEAD)], P_CELL_L), fill_of(self._color, "rule"))]], [TEXT_W], [2000], margin=(0, 0, 0, 220))
        self.parts.append(self._place(tbl, P_HEAD))

    def subheading(self, text: str) -> None:
        self.paragraph(text, SUB, P_SUB)

    def note(self, text: str) -> None:
        self.paragraph(text, NOTE, P_NOTE)

    def caption(self, kind: str, text: str) -> None:
        """표 제목은 표 위 왼쪽, 그림 설명은 그림 아래 가운데(공문서 관례)."""
        if kind == "표":
            self._tables += 1
            self.rich([(f"〈표 {self._tables}〉 ", CAPTION), (text, CAPTION)], P_CAPTION_T)
        else:
            self._figures += 1
            self.rich([(f"〈그림 {self._figures}〉 ", CAPTION), (text, NOTE)], P_CAPTION)

    # ---- 표·그림 ----
    def table(self, head: list[str], rows: list[list[str]], widths: list[float] | None = None, caption: str | None = None) -> None:
        cols = len(head)
        weights = widths or [1.0] * cols
        total = sum(weights)
        col_w = [int(TEXT_W * w / total) for w in weights]
        body = [[str(row[c]) if c < len(row) else "" for c in range(cols)] for row in rows]
        numeric = [c > 0 and bool(body) and all(_NUMERIC.match(r[c].strip()) for r in body if r[c].strip()) for c in range(cols)]
        cells = [[(self._runs([(h, TH)], P_CELL), fill_of(self._color, "th")) for h in head]]
        for i, row in enumerate(body):
            fill = F_ZEBRA if i % 2 else F_CELL
            cells.append([(self._runs([(text, TD_B if c == 0 and cols > 1 else
                                         next((v for k, v in STATUS_CHAR.items() if text.startswith(k)), TD))],
                                      P_CELL_R if numeric[c] else P_CELL_L), fill) for c, text in enumerate(row)])
        heights = [1700] + [max(1500, 600 + 1400 * max(_lines(t, col_w[c] - 1000, 950) for c, t in enumerate(row))) for row in body]
        if caption:
            self.caption("표", caption)
        self.parts.append(self._place(self._tbl(cells, col_w, heights)))
        self.gap()

    def image(self, png: bytes, width: int = TEXT_W, caption: str | None = None) -> None:
        self.images.append(png)
        ref = f"image{len(self.images)}"
        pw, ph = png_size(png)
        w, h = width, int(width * ph / pw)
        pic = (f'<hp:pic id="{self._id()}" zOrder="0" numberingType="PICTURE" textWrap="TOP_AND_BOTTOM" textFlow="BOTH_SIDES" lock="0" '
               f'dropcapstyle="None" href="" groupLevel="0" instid="{self._ids}" reverse="0">'
               f'<hp:offset x="0" y="0"/><hp:orgSz width="{w}" height="{h}"/><hp:curSz width="{w}" height="{h}"/>'
               f'<hp:flip horizontal="0" vertical="0"/><hp:rotationInfo angle="0" centerX="{w // 2}" centerY="{h // 2}" rotateimage="1"/>'
               '<hp:renderingInfo><hc:transMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/>'
               '<hc:scaMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/><hc:rotMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/></hp:renderingInfo>'
               f'<hc:img binaryItemIDRef="{ref}" bright="0" contrast="0" effect="REAL_PIC" alpha="0"/>'
               f'<hp:imgRect><hc:pt0 x="0" y="0"/><hc:pt1 x="{w}" y="0"/><hc:pt2 x="{w}" y="{h}"/><hc:pt3 x="0" y="{h}"/></hp:imgRect>'
               f'<hp:imgClip left="0" right="{pw * 75}" top="0" bottom="{ph * 75}"/><hp:inMargin left="0" right="0" top="0" bottom="0"/>'
               f'<hp:imgDim dimwidth="{pw * 75}" dimheight="{ph * 75}"/><hp:effects/>'
               f'<hp:sz width="{w}" widthRelTo="ABSOLUTE" height="{h}" heightRelTo="ABSOLUTE" protect="0"/>'
               '<hp:pos treatAsChar="1" affectLSpacing="0" flowWithText="1" allowOverlap="0" holdAnchorAndSO="0" vertRelTo="PARA" '
               'horzRelTo="PARA" vertAlign="TOP" horzAlign="LEFT" vertOffset="0" horzOffset="0"/>'
               '<hp:outMargin left="0" right="0" top="0" bottom="0"/></hp:pic>')
        self.parts.append(self._p(f'<hp:run charPrIDRef="{BODY}">{pic}</hp:run>', P_CENTER))
        if caption:
            self.caption("그림", caption)

    def section_xml(self) -> str:
        """첫 문단에 쪽 설정과 표지(없으면 제목)를 둔다."""
        top = (f'<hp:run charPrIDRef="{BODY}">{self._cover}</hp:run>' if self._cover else self._run(self.title, COVER_TITLE))
        first = (f'<hp:p id="0" paraPrIDRef="{P_CENTER if self._cover else P_COVER}" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
                 f'<hp:run charPrIDRef="{BODY}">{SEC_PR}</hp:run>{top}</hp:p>')
        return f'{XML}<hs:sec {NS}>{first}{"".join(self.parts)}</hs:sec>'

    def content_hpf(self) -> str:
        images = "".join(f'<opf:item id="image{i}" href="BinData/image{i}.png" media-type="image/png" isEmbeded="1"/>'
                         for i in range(1, len(self.images) + 1))
        return (f'{XML}<opf:package {NS} version="" unique-identifier="" id=""><opf:metadata><opf:title>{escape(self.title)}</opf:title>'
                '<opf:language>ko</opf:language><opf:meta name="creator" content="text">주릅AI</opf:meta></opf:metadata>'
                '<opf:manifest><opf:item id="header" href="Contents/header.xml" media-type="application/xml"/>'
                f'<opf:item id="section0" href="Contents/section0.xml" media-type="application/xml"/>{images}'
                '<opf:item id="settings" href="settings.xml" media-type="application/xml"/></opf:manifest>'
                '<opf:spine><opf:itemref idref="header" linear="yes"/><opf:itemref idref="section0" linear="yes"/></opf:spine></opf:package>')

    def to_bytes(self, preview_text: str = "") -> bytes:
        files: list[tuple[str, bytes, int]] = [
            ("mimetype", b"application/hwp+zip", zipfile.ZIP_STORED),
            ("version.xml", (f'{XML}<hv:HCFVersion xmlns:hv="http://www.hancom.co.kr/hwpml/2011/version" tagetApplication="WORDPROCESSOR" '
                             'major="5" minor="1" micro="0" buildNumber="1" os="1" xmlVersion="1.4" application="Hancom Office Hangul" '
                             'appVersion="10, 0, 0, 0 WIN32LEWindows_10"/>').encode(), zipfile.ZIP_STORED),
            ("Contents/header.xml", header_xml().encode(), zipfile.ZIP_DEFLATED),
            ("Contents/section0.xml", self.section_xml().encode(), zipfile.ZIP_DEFLATED),
            ("Preview/PrvText.txt", (preview_text or self.title).encode("utf-8"), zipfile.ZIP_DEFLATED),
            ("settings.xml", (f'{XML}<ha:HWPApplicationSetting xmlns:ha="http://www.hancom.co.kr/hwpml/2011/app" '
                              'xmlns:config="urn:oasis:names:tc:opendocument:xmlns:config:1.0"><ha:CaretPosition listIDRef="0" paraIDRef="0" pos="0"/>'
                              '</ha:HWPApplicationSetting>').encode(), zipfile.ZIP_DEFLATED),
            ("META-INF/container.rdf", (f'{XML}<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
                                        '<rdf:Description rdf:about=""><ns0:hasPart xmlns:ns0="http://www.hancom.co.kr/hwpml/2016/meta/pkg#" rdf:resource="Contents/header.xml"/></rdf:Description>'
                                        '<rdf:Description rdf:about="Contents/header.xml"><rdf:type rdf:resource="http://www.hancom.co.kr/hwpml/2016/meta/pkg#HeaderFile"/></rdf:Description>'
                                        '<rdf:Description rdf:about=""><ns0:hasPart xmlns:ns0="http://www.hancom.co.kr/hwpml/2016/meta/pkg#" rdf:resource="Contents/section0.xml"/></rdf:Description>'
                                        '<rdf:Description rdf:about="Contents/section0.xml"><rdf:type rdf:resource="http://www.hancom.co.kr/hwpml/2016/meta/pkg#SectionFile"/></rdf:Description>'
                                        '<rdf:Description rdf:about=""><rdf:type rdf:resource="http://www.hancom.co.kr/hwpml/2016/meta/pkg#Document"/></rdf:Description></rdf:RDF>').encode(),
             zipfile.ZIP_DEFLATED),
            ("Contents/content.hpf", self.content_hpf().encode(), zipfile.ZIP_DEFLATED),
            ("META-INF/container.xml", (f'{XML}<ocf:container xmlns:ocf="urn:oasis:names:tc:opendocument:xmlns:container" '
                                        'xmlns:hpf="http://www.hancom.co.kr/schema/2011/hpf"><ocf:rootfiles>'
                                        '<ocf:rootfile full-path="Contents/content.hpf" media-type="application/hwpml-package+xml"/>'
                                        '<ocf:rootfile full-path="Preview/PrvText.txt" media-type="text/plain"/>'
                                        '<ocf:rootfile full-path="META-INF/container.rdf" media-type="application/rdf+xml"/>'
                                        '</ocf:rootfiles></ocf:container>').encode(), zipfile.ZIP_DEFLATED),
            ("META-INF/manifest.xml", f'{XML}<odf:manifest xmlns:odf="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"/>'.encode(),
             zipfile.ZIP_DEFLATED),
        ]
        files += [(f"BinData/image{i}.png", data, zipfile.ZIP_STORED) for i, data in enumerate(self.images, 1)]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, data, method in files:
                info = zipfile.ZipInfo(name, DATE)
                info.compress_type = method
                info.external_attr = 0o644 << 16
                z.writestr(info, data)
        return buf.getvalue()


# ---- draft_file.py ----
DRAFT_KINDS = {"rfp_section": "제안요청서 초안", "prespec_notice": "사전규격 공개 준비", "checklist": "제출 서류 체크리스트",
               "proposal_outline": "제안서 목차·초안", "prespec_opinion": "사전규격 의견서 초안", "other": "행정 서류 초안"}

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


def payload(p):
    hidden = 0

    def clean(text):
        nonlocal hidden
        out, n = mask(text)
        hidden += n
        return out

    data = {"kind": p.get("kind") if p.get("kind") in DRAFT_KINDS else "other", "title": clean(p["title"]), "notice_no": p.get("notice_no"),
            "sections": [{"heading": clean(x["heading"]), "body": clean(x["body"])} for x in p["sections"]],
            "sources": [clean(x) for x in p.get("sources", [])]}
    return data, hidden


def file_name(data: dict[str, Any]) -> str:
    title = re.sub(r"[\\/:*?\"<>|\s]+", "_", data["title"]).strip("_")
    # 12/7 꼬리물기 5차: 40자에서 잘라 '…구성원_'처럼 끝 낱말(초안 종류)이 빠져 여러 초안을 구분하기 어려웠다. 앞 낱말부터 줄인다
    while len(title) > 50 and "_" in title:
        title = title.partition("_")[2]
    title = title[-50:]
    return f"주릅AI_초안_{title or DRAFT_KINDS[data['kind']]}.hwpx"


def _body(doc: Any, text: str) -> None:
    """본문 글을 문단·목록·소제목·표로 옮긴다."""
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




def main(argv):
    if len(argv) < 2:
        print(__doc__); return 2
    p = json.load(open(argv[1], encoding="utf-8"))
    out_dir = argv[2] if len(argv) > 2 else "out"
    data, hidden = payload(p)
    data["checks"] = checks(data)
    b = render(data)
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, file_name(data))
    with open(path, "wb") as f:
        f.write(b)
    print(json.dumps({"file": path, "bytes": len(b), "sha256": hashlib.sha256(b).hexdigest(), "masked": hidden,
                      "checks": data["checks"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
