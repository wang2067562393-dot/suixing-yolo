"""问题类型知识库与检索测试。"""

from __future__ import annotations

from app.rag import IssueKB, _bigrams


class TestKnowledgeBase:
    def test_loads_all_issues(self, kb: IssueKB):
        assert len(kb.issues) >= 10
        ids = [b.id for b in kb.issues]
        assert len(ids) == len(set(ids)), "问题编号不能重复"

    def test_every_issue_has_basis(self, kb: IssueKB):
        """没有处置依据的问题无法生成合规上报文本，必须在数据层就拦住。"""
        for b in kb.issues:
            assert b.basis, f"{b.id} {b.name} 缺少处置依据"
            for basis in b.basis:
                assert basis.get("source"), f"{b.id} 依据缺少来源名称"
                assert basis.get("clause"), f"{b.id} 依据缺少条款/编码"

    def test_get_by_id(self, kb: IssueKB):
        assert kb.get("C01") is not None
        assert kb.get("C01").name == "路灯故障"
        assert kb.get("NOPE") is None


class TestRetrieval:
    def test_retrieve_by_alias(self, kb: IssueKB):
        hits = kb.retrieve("路灯不亮")
        assert hits
        assert hits[0].id == "C01"

    def test_retrieve_multi_intent(self, kb: IssueKB):
        """一句话里含多个问题意图时，两者都应被召回。"""
        hits = kb.retrieve("路边有盏灯不亮而且井盖缺失", top_k=5)
        ids = {h.id for h in hits}
        assert "C01" in ids and "C02" in ids

    def test_retrieve_empty_query_returns_candidates(self, kb: IssueKB):
        """空查询不能返回空结果——提示词会因此失去问题清单。"""
        assert kb.retrieve("", top_k=3)

    def test_retrieve_irrelevant_query(self, kb: IssueKB):
        """无关查询不应崩，返回兜底候选即可。"""
        assert kb.retrieve("今天天气不错适合吃火锅", top_k=3)


class TestResolveIssue:
    def test_exact_name(self, kb: IssueKB):
        assert kb.resolve_issue("路灯故障").id == "C01"

    def test_id_passthrough(self, kb: IssueKB):
        assert kb.resolve_issue("C03").id == "C03"

    def test_fuzzy_variant(self, kb: IssueKB):
        """模型可能返回措辞不同的问题名，需要能归一。"""
        entry = kb.resolve_issue("灯不亮")
        assert entry is not None
        assert entry.id == "C01"

    def test_unknown_returns_none_or_fallback(self, kb: IssueKB):
        """完全无关的输入不应硬套到某个条目上。"""
        assert kb.resolve_issue("往车外扔垃圾") is None


class TestBasisLookup:
    def test_build_basis_dedupes(self, kb: IssueKB):
        """多个问题共用同一条依据时，不应重复引用。"""
        basis = kb.build_basis_for(["C03", "C05", "C06"])
        keys = [(b["source"], b["clause"]) for b in basis]
        assert len(keys) == len(set(keys))

    def test_build_basis_ignores_unknown(self, kb: IssueKB):
        basis = kb.build_basis_for(["C01", "NOT_EXIST"])
        assert basis
        assert all(b.get("clause") for b in basis)


class TestBigrams:
    def test_handles_short_input(self):
        assert _bigrams("") == set()
        assert _bigrams("逆") == {"逆"}

    def test_strips_whitespace(self):
        assert _bigrams("逆 行") == _bigrams("逆行")
