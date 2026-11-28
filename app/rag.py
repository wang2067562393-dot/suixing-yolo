"""问题类型知识库检索（RAG 的 R）。

设计取舍：
- 知识库只有十几条问题类型，规模极小，**不需要向量库**——引入 embedding 只会增加
  一次网络往返和一类失败模式。用「别名倒排 + 字符二元组相似度」即可稳定召回，
  且完全离线、零依赖、结果可解释（能说清为什么召回这条）。
- 检索在提示词之前执行，把候选问题连同**权威处置依据原文**一起塞进 prompt，
  让模型做「选择 + 引用」而不是「凭记忆编造依据」，这是处置依据引用正确率的来源。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from app.config import settings


@dataclass
class Issue:
    """知识库中的一条设施/道路问题类型。"""

    id: str
    name: str
    aliases: list[str] = field(default_factory=list)
    severity: str = "medium"
    verified: bool = True
    basis: list[dict] = field(default_factory=list)
    responsible_dept: str = ""
    gb_code: str = ""
    gb_category: str = ""
    handling_hint: str = ""
    evidence_hint: str = ""

    @property
    def search_terms(self) -> list[str]:
        return [self.name, *self.aliases]


def _bigrams(text: str) -> set[str]:
    """中文没有空格，用字符二元组近似词形，避免引入分词依赖。"""
    t = "".join(ch for ch in text if not ch.isspace())
    if len(t) < 2:
        return {t} if t else set()
    return {t[i : i + 2] for i in range(len(t) - 1)}


class IssueKB:
    """问题类型知识库。进程内单例，启动时加载一次。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or settings.issues_path
        self.issues: list[Issue] = []
        self._by_id: dict[str, Issue] = {}
        self._alias_index: dict[str, str] = {}
        self._bigram_index: dict[str, set[str]] = {}
        self.disclaimer: str = ""
        self.region: str = ""
        self.load()

    # ---------------------------------------------------------------- 加载
    def load(self) -> None:
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.disclaimer = raw.get("disclaimer", "")
        self.region = raw.get("region", "")

        self.issues = [Issue(**item) for item in raw.get("issues", [])]
        self._by_id = {b.id: b for b in self.issues}

        # 别名倒排：精确子串命中权重最高
        self._alias_index = {}
        for b in self.issues:
            for term in b.search_terms:
                self._alias_index.setdefault(term, b.id)

        # 字符二元组索引：兜底模糊召回
        self._bigram_index = {b.id: _bigrams("".join(b.search_terms)) for b in self.issues}

    # ---------------------------------------------------------------- 查询
    def get(self, issue_id: str) -> Issue | None:
        return self._by_id.get(issue_id)

    def all_names(self) -> list[str]:
        return [b.name for b in self.issues]

    # 词形覆盖率低于此值视为噪声，不给分。
    #
    # 取 1/3 而不是更高：中文的动补结构变体（"灯不亮"/"路灯坏了"）
    # 往往只有部分语素相同，要求覆盖过半会把大量真实说法挡在门外。
    # 再低则噪声明显——"灯"只有 {灯} 一个二元组，降到 1/2 以下
    # 就会让任何含"灯"字的句子都召回它。1/3 是这两者之间的位置。
    MIN_ALIAS_COVERAGE = 0.33

    def retrieve_scored(self, query: str, top_k: int = 5) -> list[tuple[Issue, float]]:
        """按文本召回候选问题，附带分数。

        打分分三档，从强到弱：
          1. 别名精确命中（子串）        → 3.0 起，别名越长越可信
          2. 别名词形覆盖率 ≥ 阈值       → 最多 2.5，用于兜住"灯不亮/路灯坏了"这类变体
          3. 全局二元组 Jaccard          → 最多 0.5，仅作微弱区分度

        分档的意义在于：候选之间可比较，且能设一个**可解释的阈值**来区分
        "匹配上了"和"没匹配上"。只有分数才让 resolve_issue 敢于说"我不认识这个词"。
        """
        if not query or not query.strip():
            return []

        q_grams = _bigrams(query)
        scored: dict[str, float] = {}

        for b in self.issues:
            best = 0.0

            for term in b.search_terms:
                if not term:
                    continue

                if term in query:
                    best = max(best, 3.0 + 0.1 * len(term))
                    continue

                term_grams = _bigrams(term)
                if not term_grams:
                    continue
                coverage = len(term_grams & q_grams) / len(term_grams)
                if coverage >= self.MIN_ALIAS_COVERAGE:
                    best = max(best, 2.5 * coverage)

            # 全局相似度：量级很小，只在上面打平时起作用
            b_grams = self._bigram_index.get(b.id) or set()
            if q_grams and b_grams:
                union = len(q_grams | b_grams)
                if union:
                    best += 0.5 * (len(q_grams & b_grams) / union)

            if best > 0:
                scored[b.id] = best

        ranked = sorted(scored.items(), key=lambda kv: kv[1], reverse=True)
        return [(self._by_id[bid], score) for bid, score in ranked[:top_k] if bid in self._by_id]

    def retrieve(self, query: str, top_k: int = 5) -> list[Issue]:
        """召回候选问题。无信号时返回默认候选，用于提示词的问题清单。"""
        hits = self.retrieve_scored(query, top_k=top_k)
        if hits:
            return [b for b, _ in hits]
        return self.issues[:top_k]

    def build_basis_for(self, issue_ids: list[str]) -> list[dict]:
        """按问题编号取权威处置依据原文（用于兜底与校验）。"""
        seen: set[tuple[str, str]] = set()
        out: list[dict] = []
        for bid in issue_ids:
            b = self._by_id.get(bid)
            if not b:
                continue
            for basis in b.basis:
                key = (basis.get("source", ""), basis.get("clause", ""))
                if key in seen:
                    continue
                seen.add(key)
                out.append(dict(basis))
        return out

    # resolve_issue 兜底检索的最低分。
    # 定得比"字面有重合"高得多：把"路面破损"错归到"护栏损坏"，
    # 会生成一条引用了错误责任部门的上报，比识别不出严重得多。
    RESOLVE_MIN_SCORE = 1.5

    def resolve_issue(self, text: str) -> Issue | None:
        """把模型返回的问题名（可能与知识库措辞不同）归一到知识库条目。

        识别不出就返回 None——由调用方决定如何降级，而不是硬套一个近似的条目。
        """
        if not text:
            return None
        text = text.strip()
        if text in self._by_id:
            return self._by_id[text]

        # 名称精确匹配
        for b in self.issues:
            if b.name == text:
                return b

        # 别名包含关系（双向，处理"路灯坏了"↔"路灯故障"这类）
        for term, bid in self._alias_index.items():
            if term and (term in text or text in term):
                return self._by_id[bid]

        # 检索兜底：必须超过最低分才采纳，否则承认"不认识"
        hits = self.retrieve_scored(text, top_k=1)
        if hits and hits[0][1] >= self.RESOLVE_MIN_SCORE:
            return hits[0][0]
        return None

    def as_prompt_catalog(self, issues: list[Issue] | None = None) -> str:
        """把候选问题渲染成提示词里的问题清单。"""
        items = issues if issues is not None else self.issues
        lines: list[str] = []
        for b in items:
            clauses = "；".join(
                f"{x['source']}{x['clause']}" for x in b.basis if x.get("clause")
            )
            gb = f"｜GB/T 30428 编码：{b.gb_code}" if b.gb_code else ""
            dept = f"｜责任部门：{b.responsible_dept}" if b.responsible_dept else ""
            hint = f"；取证要点：{b.evidence_hint}" if b.evidence_hint else ""
            lines.append(
                f"- [{b.id}] {b.name}｜同义说法：{'、'.join(b.aliases[:6])}"
                f"｜处置依据：{clauses or '无'}{gb}{dept}{hint}"
            )
        return "\n".join(lines)


@lru_cache(maxsize=1)
def get_kb() -> IssueKB:
    """进程内单例。"""
    return IssueKB()
