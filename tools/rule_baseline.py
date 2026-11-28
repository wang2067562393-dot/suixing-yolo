"""消融实验 · 对照组 A：规则模板方案（不使用大模型）。

代表"现有随手拍小程序 + 关键词匹配 + 固定模板"的技术上限：
  - 问题类别：拿标注文本做关键词匹配，命中知识库别名即判定
  - 引用依据：直接取命中问题的依据（**规则方案只可能引对或引空**）
  - 上报文本：模板填空拼接，无个性化描述、无证据说明

它的意义是提供一个**下界**。只有当方案 B（多模态大模型）明显高于这个下界，
"大模型带来了增益"这个结论才成立——否则说明模板就够用了，
那引入大模型就是一种昂贵的自我感动。
"""

from __future__ import annotations

from app.models import GeoLocation
from app.prompt import build_rule_baseline_text
from app.rag import IssueKB


def rule_identify(query: str, kb: IssueKB) -> tuple[str, str]:
    """关键词/别名匹配识别问题类别。

    query 模拟"用户自己填写的问题描述"——这是规则方案唯一的信息来源，
    因为它看不了图片。
    """
    if not query:
        return "", ""

    hits = kb.retrieve(query, top_k=1)
    if not hits:
        return "", ""

    # 规则方案没有置信度概念，用匹配是否命中别名来给一个粗判
    top = hits[0]
    for term in top.search_terms:
        if term and term in query:
            return top.id, top.name
    return "", ""


def rule_baseline_report(
    gt_issue_id: str,
    issue_name: str,
    location: GeoLocation,
    captured_at_text: str,
    facility_id: str | None,
    kb: IssueKB,
) -> tuple[str, list[str]]:
    """生成规则模板上报文本，返回 (文本, 引用依据列表)。

    注意参数里给了 gt_issue_id：这是**有意的乐观假设**——
    让对照组用"正确答案"去生成文本，即规则方案在类别完全判对的前提下，
    文本质量能到哪。这样得出的差距归因于"文本生成能力"，
    而不是被识别错误带偏。这是消融实验该有的严谨性。
    """
    entry = kb.get(gt_issue_id)
    basis = entry.basis if entry else []

    text = build_rule_baseline_text(
        issue_name=issue_name or (entry.name if entry else "市政设施问题"),
        location=location,
        captured_at_text=captured_at_text,
        facility_id=facility_id,
        basis=basis,
    )

    articles = [
        f"{b['source']}{b['clause']}" for b in basis if b.get("clause")
    ]
    return text, articles
