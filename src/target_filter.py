"""v1 대상 공고(AI·데이터·SW 용역) 판정. 설정은 data/guidelines/sectors/sw_filter.yaml."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from src.normalize import clean_text

ItemGroup = Literal["ai", "data", "sw"]
Basis = Literal["ict_class", "info_flag", "title"]


@dataclass(frozen=True)
class Match:
    item_group: ItemGroup
    basis: Basis


class TargetFilter:
    def __init__(self, cfg: Mapping[str, Any]) -> None:
        self.ict = clean_text(cfg["ict_large_class"])
        self.mixed = frozenset(cfg["ict_mixed_classes"])
        self.topics = [(g, re.compile(cfg["topics"][g])) for g in ("ai", "data", "sw")]
        self.always_out = re.compile(cfg["exclude_title_always"])
        self.action = re.compile(cfg["non_ict_action"])
        self.exclude = re.compile(cfg["non_ict_exclude"])

    def match(self, rec: Mapping[str, Any]) -> Match | None:
        title = clean_text(rec.get("bidNtceNm")).lower()
        if self.always_out.search(title):
            return None
        topic = next((g for g, rx in self.topics if rx.search(title)), None)
        cls = clean_text(rec.get("pubPrcrmntClsfcNm"))
        is_ict = clean_text(rec.get("pubPrcrmntLrgClsfcNm")) == self.ict
        if is_ict and (cls not in self.mixed or topic):
            return Match(topic or "sw", "ict_class")
        if topic is None:
            return None
        if rec.get("infoBizYn") == "Y":
            return Match(topic, "info_flag")
        if self.action.search(title) and not self.exclude.search(title):
            return Match(topic, "title")
        return None
