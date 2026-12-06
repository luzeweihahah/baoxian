"""Lightweight deterministic BM25 index for published insurance communication scripts."""

from collections import Counter
import math
import re
from typing import Any, Iterable
import unicodedata


TOKENIZER_VERSION = "unicode-bigram-v1"
DEFAULT_MIN_SCORE = 1.5
_ALNUM_RE = re.compile(r"[a-z0-9]+")
_ZH_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_PURE_CALC_HINTS = (
    "怎么看", "区别", "权衡", "靠谱", "特点", "适合", "对比", "划算", "怎么办",
    "担心", "顾虑", "不赔", "免责", "等待期", "犹豫期", "领取", "理赔", "风险",
    "回本", "分红", "红利", "偿付", "评级", "倒闭", "安全", "银行", "存款",
    "理财", "波动", "演示", "中档", "高档", "保证", "说明", "解释", "建议",
    "主险", "附加险", "在售", "停售", "定位", "条件", "缺数据",
)
_CALC_VALUE_RE = re.compile(
    r"(多少|几多|算下|算一下|计算|查一下|查询).*(现价|现金价值|保额|保费|退保金|数字)"
    r"|(现价|现金价值|保额|保费|退保金|数字).*(多少|几多)"
)
_ZH_STOPWORDS = frozenset({
    "的", "了", "吗", "呢", "啊", "吧", "呀", "和", "与", "或", "是", "在", "有",
    "这", "那", "我", "你", "他", "她", "它", "们", "一", "个", "种", "款", "很",
    "也", "都", "就", "把", "被", "给", "对", "于", "中", "上", "下", "来", "去",
    "请问", "一下", "什么", "怎么", "如何", "可以", "能否", "是否", "这个", "这款", "比较",
})


def normalize_text(text: str) -> str:
    return unicodedata.normalize("NFKC", str(text or "")).lower().strip()


def tokenize_zh_en(text: str) -> list[str]:
    """Tokenize Chinese/English text using NFKC normalization, alnum chunks, and ZH bigrams."""
    norm = normalize_text(text)
    if not norm:
        return []
    tokens: list[str] = []
    tokens.extend(_ALNUM_RE.findall(norm))
    for run in _ZH_RUN_RE.findall(norm):
        if len(run) == 1:
            if run not in _ZH_STOPWORDS:
                tokens.append(run)
            continue
        for i in range(len(run) - 1):
            bg = run[i : i + 2]
            if bg not in _ZH_STOPWORDS:
                tokens.append(bg)
    return tokens


def is_pure_calculation_query(query: str) -> bool:
    """Return True when query only asks for a raw numeric calculation without expression intent."""
    norm = normalize_text(query)
    if not norm:
        return True
    if any(hint in norm for hint in _PURE_CALC_HINTS):
        return False
    return bool(_CALC_VALUE_RE.search(norm))


class ScriptBM25Index:
    """In-memory deterministic BM25 index over published scripts."""

    def __init__(
        self,
        records: Iterable[dict[str, Any]],
        *,
        k1: float = 1.5,
        b: float = 0.75,
        min_score: float = DEFAULT_MIN_SCORE,
    ):
        self.k1 = k1
        self.b = b
        self.min_score = min_score
        self._docs: list[dict[str, Any]] = []
        self._doc_tfs: list[Counter[str]] = []
        self._doc_lens: list[int] = []
        self._df: Counter[str] = Counter()

        for rec in records:
            text_parts = [
                str(rec.get("title") or ""),
                " ".join(str(k) for k in (rec.get("keywords") or [])),
                str(rec.get("summary") or ""),
                " ".join(str(s) for s in (rec.get("response_structure") or [])),
            ]
            # Weight title + keywords cleanly via deterministic repetition before TF counting
            weighted_tokens = (
                tokenize_zh_en(text_parts[0]) * 2
                + tokenize_zh_en(text_parts[1]) * 2
                + tokenize_zh_en(text_parts[2])
                + tokenize_zh_en(text_parts[3])
            )
            tf = Counter(weighted_tokens)
            self._docs.append(dict(rec))
            self._doc_tfs.append(tf)
            self._doc_lens.append(sum(tf.values()) or 1)
            for term in tf:
                self._df[term] += 1

        self._n_docs = len(self._docs)
        self._avgdl = (sum(self._doc_lens) / self._n_docs) if self._n_docs else 1.0

    def _idf(self, term: str) -> float:
        df = self._df.get(term, 0)
        if df == 0:
            return 0.0
        return math.log(1.0 + (self._n_docs - df + 0.5) / (df + 0.5))

    def search(
        self,
        query: str,
        *,
        scenario: str | None = None,
        product_category: str | None = None,
        top_k: int = 3,
    ) -> list[dict[str, Any]]:
        if not self._docs or not query or is_pure_calculation_query(query):
            return []
        q_tokens = list(dict.fromkeys(tokenize_zh_en(query)))
        if not q_tokens:
            return []
        limit = max(1, min(int(top_k), 5))
        scenario_filter = scenario.strip() if isinstance(scenario, str) and scenario.strip() else None
        cat_filter = (
            product_category.strip()
            if isinstance(product_category, str) and product_category.strip()
            else None
        )

        scored: list[tuple[float, str, dict[str, Any], list[str]]] = []
        for idx, doc in enumerate(self._docs):
            if scenario_filter and doc.get("scenario") != scenario_filter:
                continue
            doc_cat = doc.get("product_category") or "general"
            if cat_filter and cat_filter != "general" and doc_cat not in (cat_filter, "general"):
                continue

            tf = self._doc_tfs[idx]
            dl = self._doc_lens[idx]
            score = 0.0
            matched: list[str] = []
            for term in q_tokens:
                freq = tf.get(term, 0)
                if freq <= 0:
                    continue
                matched.append(term)
                idf = self._idf(term)
                denom = freq + self.k1 * (1.0 - self.b + self.b * (dl / self._avgdl))
                score += idf * (freq * (self.k1 + 1.0) / denom)

            if not matched:
                continue
            if cat_filter and cat_filter != "general" and doc_cat == cat_filter:
                score *= 1.15
            if score < self.min_score:
                continue
            scored.append((score, str(doc.get("script_code") or ""), doc, matched))

        scored.sort(key=lambda row: (-row[0], row[1]))
        results: list[dict[str, Any]] = []
        for score, _code, doc, matched in scored[:limit]:
            results.append({
                "script_code": doc["script_code"],
                "version": int(doc.get("version") or 1),
                "scenario": doc["scenario"],
                "product_category": doc.get("product_category") or "general",
                "title": doc["title"],
                "summary": doc["summary"],
                "response_structure": list(doc.get("response_structure") or []),
                "script_template": doc["script_template"],
                "slots": list(doc.get("slots") or []),
                "compliance_warnings": list(doc.get("compliance_warnings") or []),
                "score": round(score, 4),
                "matched_terms": matched,
            })
        return results
