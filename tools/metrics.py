"""指标计算。

把「怎么算的」和「算出来是多少」分开：本模块只负责算，
eval.py / ablation.py 负责取数。这样两组实验能共用同一套口径——
消融实验最容易出错的地方就是两组用了不同的统计方法，
那样得出的"大模型带来 X% 提升"是不可信的。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Sample:
    """一条评测样本的结果。"""

    image: str
    gt_issue_id: str = ""
    gt_is_issue: bool | None = None

    pred_issue_id: str = ""
    pred_issue_name: str = ""
    pred_is_issue: bool = False
    pred_confidence: float = 0.0

    cited_basis: list[str] = field(default_factory=list)
    correct_basis: list[str] = field(default_factory=list)

    element_complete: bool = False
    element_score: float = 0.0
    latency_ms: int = 0
    report_text: str = ""
    used_model_text: bool = False
    error: str = ""


@dataclass
class Metrics:
    """一组指标。"""

    total: int = 0
    errors: int = 0

    # 问题识别
    top1_correct: int = 0
    top1_denom: int = 0
    false_positive: int = 0
    false_positive_denom: int = 0

    # 文本生成
    citation_correct: int = 0
    citation_denom: int = 0
    element_complete: int = 0
    text_pass: int = 0
    model_text_used: int = 0

    # 时延
    latencies: list[int] = field(default_factory=list)

    # --------------------------------------------------------------- 比率
    @property
    def top1_accuracy(self) -> float:
        return self.top1_correct / self.top1_denom if self.top1_denom else 0.0

    @property
    def false_positive_rate(self) -> float:
        return self.false_positive / self.false_positive_denom if self.false_positive_denom else 0.0

    @property
    def citation_accuracy(self) -> float:
        return self.citation_correct / self.citation_denom if self.citation_denom else 0.0

    @property
    def element_complete_rate(self) -> float:
        return self.element_complete / self.total if self.total else 0.0

    @property
    def text_pass_rate(self) -> float:
        return self.text_pass / self.total if self.total else 0.0

    @property
    def avg_latency(self) -> int:
        return int(sum(self.latencies) / len(self.latencies)) if self.latencies else 0

    @property
    def p95_latency(self) -> int:
        if not self.latencies:
            return 0
        ordered = sorted(self.latencies)
        idx = min(len(ordered) - 1, int(len(ordered) * 0.95))
        return ordered[idx]

    def to_dict(self) -> dict[str, Any]:
        return {
            "样本总数": self.total,
            "失败数": self.errors,
            "问题类别识别准确率(Top-1)": round(self.top1_accuracy, 4),
            "误报率(无问题判为问题)": round(self.false_positive_rate, 4),
            "处置依据引用正确率": round(self.citation_accuracy, 4),
            "上报要素完整率": round(self.element_complete_rate, 4),
            "文本规范性通过率(自动口径)": round(self.text_pass_rate, 4),
            "平均时延(ms)": self.avg_latency,
            "P95时延(ms)": self.p95_latency,
            "使用大模型原文比例": round(
                self.model_text_used / self.total if self.total else 0.0, 4
            ),
        }

    def counts(self) -> dict[str, str]:
        """分子/分母明细，答辩被追问时能当场说清口径。"""
        return {
            "类别识别": f"{self.top1_correct}/{self.top1_denom}",
            "依据引用": f"{self.citation_correct}/{self.citation_denom}",
            "要素完整": f"{self.element_complete}/{self.total}",
            "文本通过": f"{self.text_pass}/{self.total}",
            "误报": f"{self.false_positive}/{self.false_positive_denom}",
        }


def correct_basis_for(issue) -> set[str]:
    """某问题类型对应的「正确处置依据」集合。

    只取「责任依据」这类**定性依据**，排除「处置依据」，
    并且优先只取 `责任依据`：

    通用依据（如「城市市政设施管理相关规定」这类兜底条款）出现在多个类别里，
    如果把它算作命中，那么模型只要引这一条就能在任何类别上"引对"，
    依据引用正确率会虚高到没有区分度。指标必须能区分"引对了责任依据"
    和"引了一条哪儿都能套的通用依据"。
    """
    basis = issue.basis or []

    direct = {
        f"{b['source']}{b['clause']}"
        for b in basis
        if b.get("clause") and b.get("relation") == "责任依据"
    }
    if direct:
        return direct

    # 没有标注「责任依据」的类别，退回到全部定性依据（仍排除处置依据）
    return {
        f"{b['source']}{b['clause']}"
        for b in basis
        if b.get("clause") and b.get("relation") != "处置依据"
    }


# --------------------------------------------------------------------------
# 自动规范性判分（人评的代理指标）
# --------------------------------------------------------------------------
# 人工双人盲评是最终口径，但无法在每次迭代时都做一遍。
# 这里给出一个客观、可复现的代理分数，用于开发期快速回归；
# 正式指标仍以人评结果为准，两者在报告中要并列呈现，不能混为一谈。
SUBJECTIVE_WORDS = [
    "不作为", "推诿扯皮", "敷衍了事", "气愤", "愤怒", "忍无可忍",
    "投诉无门", "踢皮球", "官僚", "废物",
]
REQUIRED_MARKERS = ["请", "核查", "上报"]


def auto_text_quality(text: str) -> float:
    """0~1 的规范性代理分。

    三个维度各占权重：
      - 结构完整（有依据引用、有请求语）
      - 长度合适（150~400 字，过短要素不全，过长说明模型在注水）
      - 无主观定性词（上报文本要客观陈述，情绪化措辞会被退件）
    """
    if not text or not text.strip():
        return 0.0

    score = 0.0

    marker_hits = sum(1 for m in REQUIRED_MARKERS if m in text)
    score += 0.4 * (marker_hits / len(REQUIRED_MARKERS))

    length = len(text)
    if 150 <= length <= 400:
        score += 0.3
    elif 100 <= length < 150 or 400 < length <= 600:
        score += 0.15

    if not any(w in text for w in SUBJECTIVE_WORDS):
        score += 0.3

    return round(score, 4)


def auto_text_pass(text: str, threshold: float = 0.6) -> bool:
    """代理口径下是否"通过"。阈值 0.6 对应上面三个维度至少满足两项。"""
    return auto_text_quality(text) >= threshold
