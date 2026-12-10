"""Lightweight deterministic BM25 index for published insurance communication scripts."""

from collections import Counter
import math
import re
from typing import Any, Iterable
import unicodedata


TOKENIZER_VERSION = "unicode-bigram-v3"
DEFAULT_MIN_SCORE = 1.5
_ALNUM_RE = re.compile(r"[a-z0-9]+")
_ZH_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_PURE_CALC_HINTS = (
    "怎么看", "区别", "权衡", "靠谱", "特点", "适合", "对比", "划算", "怎么办",
    "担心", "顾虑", "不赔", "免责", "等待期", "犹豫期", "领取", "理赔", "风险",
    "回本", "分红", "红利", "偿付", "评级", "倒闭", "安全", "银行", "存款",
    "理财", "波动", "演示", "中档", "高档", "保证", "说明", "解释", "建议",
    "主险", "附加险", "在售", "停售", "定位", "条件", "缺数据",
    "反悔", "下架", "暴雷", "跑路", "血亏", "拒赔", "领出来", "放一起比",
    "能贷", "贷款", "借钱", "借点", "减保", "豁免", "受益人", "续保", "报销",
    "结节", "核保", "外购药", "买药", "宽限", "复效", "意外", "定寿", "保额怎么",
    "攒多少钱", "够不够本",
)
# Explicit non-mainland-personal-life/health insurance lines outside script library scope
_OOD_INSURANCE_MARKERS = (
    "车险", "三者险", "第三者责任险", "车损险", "交强险", "涉水险", "划痕险",
    "宠物险", "宠物医疗",
    "香港保险", "港险", "赴港", "去香港签", "香港签", "香港买", "境外保单", "跨境汇款",
    "家财险", "家庭财产险", "房屋保险", "企财险", "工程险",
    "雇主责任险", "雇主险", "公众责任险", "产品责任险", "货运险", "货物运输险", "企业团体",
    "航延险", "航班延误", "延误险", "申根", "旅游险", "旅游保险", "境外旅游",
    "运费险", "退货运费", "碎屏险", "账户安全险",
)
_MAINLAND_IN_SCOPE_ANCHORS = (
    "重疾险", "百万医疗", "防癌医疗", "防癌险", "增额终身寿", "增额寿",
    "养老年金", "定期寿险", "惠民保",
)
# General insurance domain colloquial -> canonical synonym expansion (query-side only)
_QUERY_SYNONYMS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("反悔", "退全款", "半个月", "15天", "十五天"), "犹豫期 退保"),
    (("刚买", "没几天", "观察期"), "等待期 出险"),
    (("暴雷", "跑路", "破产"), "倒闭 安全"),
    (("血亏", "亏本", "急用钱"), "退保 流动性 损失"),
    (("存定期", "定存", "定期利息", "余额宝", "存银行"), "银行 存款 理财 收益 对比"),
    (("拒赔", "一分钱不给", "不给赔", "不保"), "免责 不赔"),
    (("人没了", "去世", "走了", "领出来", "领钱"), "身故 满期金 领取 材料"),
    (("下架", "停卖", "还能买"), "在售 停售"),
    (("主合同", "附带"), "主险 附加险 搭配"),
    (("保底", "写死", "固定收益"), "传统 固定 增额 对比"),
    (("放一起比", "哪份更合适", "比一下"), "两款 产品 客观 对比 划算"),
    (("铁定", "一定能到手", "宣传页", "宣传册"), "演示 非保证 保证 波动"),
    (("拉长", "压力小", "交几年"), "缴费期 权衡"),
    (("滚进保额", "现金拿手里"), "增额红利 现金红利 区别"),
    (("超过交进去", "拿回的钱", "拿回来的钱", "够不够本", "退出来够", "哪年回本", "几年回本"), "回本 现金价值 已交保费 节点"),
    (("查不到", "缺现价"), "缺数据 对比"),
    (("年纪", "交费年限"), "年龄 交费期 条件 对比"),
    (("外边买药", "外面买药", "院外药", "院外买药", "医院买不到", "特药"), "外购药 特定药品 报销"),
    (("能贷", "借钱", "借点", "保单借"), "保单贷款 现金价值 比例"),
    (("出院", "住院报销", "报销材料", "窗口要", "单证"), "理赔 材料 报案 医保 结算 单证"),
    (("房贷", "家庭顶梁柱", "定寿"), "定期寿险 保额 负债 收入替代"),
    (("摔伤", "摔了", "骨折", "电瓶车"), "意外险 意外伤害 责任 免责"),
    (("前夫", "前妻", "离婚", "改受益人", "换受益人"), "受益人 变更 指定 同意"),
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
    "哪里", "快速",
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


def is_out_of_scope_insurance_query(query: str) -> bool:
    """Return True when query explicitly targets non-supported insurance lines (auto/pet/property/HK/etc.)."""
    norm = normalize_text(query)
    if not norm:
        return False
    if any(anchor in norm for anchor in _MAINLAND_IN_SCOPE_ANCHORS):
        return False
    return any(marker in norm for marker in _OOD_INSURANCE_MARKERS)


def expand_query_tokens(query: str) -> list[str]:
    """Tokenize query and append canonical insurance domain synonyms for colloquial phrases."""
    norm = normalize_text(query)
    tokens = tokenize_zh_en(norm)
    if not norm:
        return tokens
    for triggers, canonical in _QUERY_SYNONYMS:
        if any(t in norm for t in triggers):
            tokens.extend(tokenize_zh_en(canonical))
    return list(dict.fromkeys(tokens))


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
                tokenize_zh_en(text_parts[0]) * 3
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
        if not self._docs or not query or is_pure_calculation_query(query) or is_out_of_scope_insurance_query(query):
            return []
        norm_query = normalize_text(query)
        zh_len = sum(len(run) for run in _ZH_RUN_RE.findall(norm_query))
        q_tokens = expand_query_tokens(query)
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
            if zh_len <= 8:
                if len(matched) < 2 and max(self._idf(t) for t in matched) < 1.8:
                    continue
            elif len(q_tokens) >= 4 and len(matched) < 2:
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
