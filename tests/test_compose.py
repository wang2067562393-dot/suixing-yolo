"""后处理测试：要素校验、依据回填、文本组装。

这些是「处置依据引用正确率」和「上报要素完整率」两条指标的实现所在，
单测必须覆盖到边界——指标算错了，实验结论就全错。
"""

from __future__ import annotations

from app.compose import (
    backfill_basis,
    backfill_confidence,
    backfill_subject,
    check_elements,
    compose_report_text,
    finalize_text,
    normalize_issues,
    text_passes_basic_check,
)
from app.models import (
    ClientMeta,
    GeoLocation,
    LLMBasis,
    LLMEvidence,
    LLMIssue,
    LLMOutput,
    Report,
)


def _report(**kwargs) -> Report:
    defaults = dict(
        location=GeoLocation(latitude=28.2, longitude=112.9, address="长沙市岳麓区"),
        client=ClientMeta(trigger="manual"),
    )
    defaults.update(kwargs)
    return Report(**defaults)


class TestElementCheck:
    def test_complete_report(self, kb):
        report = _report()
        report.llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_id="C02", issue_name="井盖缺失、破损或移位")],
            basis=[LLMBasis(source="《城市道路管理条例》", clause="第二十四条")],
            evidence=LLMEvidence(facility_type="井盖", facility_id="JG-0102"),
        )
        check = check_elements(report, kb)
        assert check.is_complete
        assert check.score == 1.0

    def test_missing_location(self, kb):
        report = _report(location=GeoLocation())
        report.llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_name="井盖缺失、破损或移位")],
            basis=[LLMBasis(source="《城市道路管理条例》", clause="第二十四条")],
            evidence=LLMEvidence(facility_type="井盖"),
        )
        check = check_elements(report, kb)
        assert not check.location
        assert not check.is_complete

    def test_location_from_image_hint_counts(self, kb):
        """位置可以由画面里的路名补足——这是"地点"要素的合法来源。"""
        report = _report(location=GeoLocation())
        report.llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_name="井盖缺失、破损或移位")],
            basis=[LLMBasis(source="《城市道路管理条例》", clause="第二十四条")],
            evidence=LLMEvidence(facility_type="井盖", location_hint="岳麓大道"),
        )
        assert check_elements(report, kb).location

    def test_no_issue_is_incomplete(self, kb):
        report = _report()
        report.llm = LLMOutput(is_issue=False)
        assert not check_elements(report, kb).issue


class TestBackfillBasis:
    def test_replaces_with_authoritative_text(self, kb):
        """模型引用的依据文本一律以知识库为准，防止模型改写条文。"""
        llm = LLMOutput(
            issues=[LLMIssue(issue_id="C02", issue_name="井盖缺失、破损或移位")],
            basis=[
                LLMBasis(
                    source="《城市道路管理条例》",
                    clause="第二十四条",
                    text="模型编的错文本",
                )
            ],
        )
        result = backfill_basis(llm, kb)
        entry = next(b for b in result.basis if b.clause == "第二十四条")
        assert "产权单位或者管理维护单位负责" in entry.text
        assert "模型编的错文本" not in entry.text

    def test_drops_basis_not_in_kb(self, kb):
        """知识库外的依据必须剔除并留痕，否则无法核验的引用会进入上报。"""
        llm = LLMOutput(
            issues=[LLMIssue(issue_id="C02", issue_name="井盖缺失、破损或移位")],
            basis=[LLMBasis(source="《某不存在的条例》", clause="第九十九条")],
        )
        result = backfill_basis(llm, kb)
        assert all("某不存在的条例" not in b.source for b in result.basis)
        assert any("已剔除" in u for u in result.uncertainty)

    def test_falls_back_to_issue_basis(self, kb):
        """模型一条都没引时，用识别出的问题反查依据。"""
        llm = LLMOutput(
            issues=[LLMIssue(issue_id="C01", issue_name="路灯故障")],
            basis=[],
        )
        result = backfill_basis(llm, kb)
        assert result.basis
        assert any("第二十三条" in b.clause for b in result.basis)

    def test_deduplicates(self, kb):
        llm = LLMOutput(
            issues=[LLMIssue(issue_id="C02", issue_name="井盖缺失、破损或移位")],
            basis=[
                LLMBasis(source="《城市道路管理条例》", clause="第二十四条"),
                LLMBasis(source="《城市道路管理条例》", clause="第二十四条"),
            ],
        )
        result = backfill_basis(llm, kb)
        keys = [(b.source, b.clause) for b in result.basis]
        assert len(keys) == len(set(keys))

    def test_matches_source_written_without_brackets(self, kb):
        """回归：模型不写书名号时必须仍能匹配上知识库。

        实测踩过——模型返回「城市照明管理规定」，知识库存
        「《城市照明管理规定》」，全等比较失配，该条被误判为"库外"剔除，
        再经兜底反查从库里取回来。**结果看着对，纯属侥幸**：
        模型真正选的那条被丢掉了，而且 uncertainty 会谎报"不在知识库中"，
        让人以为知识库缺这条依据。
        """
        llm = LLMOutput(
            issues=[LLMIssue(issue_id="C01", issue_name="路灯故障")],
            basis=[LLMBasis(source="城市照明管理规定", clause="第二十三条")],
        )
        result = backfill_basis(llm, kb)
        assert any("第二十三条" in b.clause for b in result.basis)
        # 命中知识库了，就不该再说它"不在知识库中"
        assert not any("已剔除" in u for u in result.uncertainty)

    def test_dropped_message_lists_only_truly_missing(self, kb):
        """剔除提示只能列真正没进最终引用的依据。

        否则会出现"同一条既说被剔除、又出现在最终引用里"的自相矛盾，
        评委看到会以为知识库缺依据。
        """
        llm = LLMOutput(
            issues=[LLMIssue(issue_id="C01", issue_name="路灯故障")],
            basis=[
                LLMBasis(source="城市照明管理规定", clause="第二十三条"),
                LLMBasis(source="《某不存在的条例》", clause="第九十九条"),
            ],
        )
        result = backfill_basis(llm, kb)
        msg = next(u for u in result.uncertainty if "已剔除" in u)
        assert "某不存在的条例" in msg
        assert "第二十三条" not in msg
        assert any("第二十三条" in b.clause for b in result.basis)


class TestBackfillSubject:
    """「问题对象」要素的回填。

    起因是一次真实误退：上报单 bf81c4aa34d8 拍到「粗大树干横卧于路面，
    完全阻断通行」，模型判对了（C08、0.95、high），却因为树上没有编号牌、
    facility_type 留空，被判「没有对象」→ 要素完整度 80% → 受理端退回。
    """

    def test_fills_subject_for_object_without_id_plate(self, kb):
        """没有编号牌的部件（行道树）也要能补出对象名。"""
        llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_id="C08", issue_name="树木倒伏、绿化损坏")],
            evidence=LLMEvidence(facility_type="", facility_id=None),
        )
        result = backfill_subject(llm, kb)
        assert result.evidence.facility_type == "行道树"

    def test_rejected_case_now_passes_element_check(self, kb):
        """回归：这条上报修完之后应当五要素齐全，而不是停在 80%。"""
        report = _report()
        report.llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_id="C08", issue_name="树木倒伏、绿化损坏")],
            basis=[LLMBasis(source="《城市绿化条例》", clause="第二十条")],
            evidence=LLMEvidence(facility_type="", facility_id=None),
        )
        assert not check_elements(report, kb).subject  # 回填前：缺对象

        report.llm = backfill_subject(report.llm, kb)
        check = check_elements(report, kb)
        assert check.subject
        assert check.is_complete
        assert check.score == 1.0

    def test_does_not_override_model_reading(self, kb):
        """模型自己读到的类型更具体，知识库不覆盖它。"""
        llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_id="C08", issue_name="树木倒伏、绿化损坏")],
            evidence=LLMEvidence(facility_type="香樟"),
        )
        assert backfill_subject(llm, kb).evidence.facility_type == "香樟"

    def test_unknown_issue_stays_empty(self, kb):
        """问题不在知识库里就不猜，宁可留空也不编一个对象名。"""
        llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_name="某个知识库没有的问题")],
            evidence=LLMEvidence(facility_type=""),
        )
        assert backfill_subject(llm, kb).evidence.facility_type == ""

    def test_all_kb_entries_yield_a_subject(self, kb):
        """每一类问题都要能补出对象名，不能再出现"没有对象"的误退。"""
        for entry in kb.issues:
            llm = LLMOutput(
                is_issue=True,
                issues=[LLMIssue(issue_id=entry.id, issue_name=entry.name)],
                evidence=LLMEvidence(facility_type=""),
            )
            got = backfill_subject(llm, kb).evidence.facility_type
            assert got, f"{entry.id} {entry.name} 补不出对象名"


class TestBackfillConfidence:
    """总体置信度的回填。

    起因是第二次真实误退：上报单 00267431daa6 判对了「树木倒伏、完全阻断
    通行」，issues[0].confidence 写着 0.95，overall_confidence 却是 0.0
    （模型漏填该字段时 pydantic 的默认值），受理端据此判「证据置信度不足」退回。
    """

    def test_derives_from_issue_confidence(self):
        llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_name="树木倒伏、绿化损坏", confidence=0.95)],
            overall_confidence=0.0,
        )
        assert backfill_confidence(llm).overall_confidence == 0.95

    def test_rejected_case_now_passes_the_confidence_gate(self):
        """回归：这条上报的置信度应当过 0.5 的受理门槛。"""
        llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_id="C08", issue_name="树木倒伏、绿化损坏", confidence=0.95)],
            overall_confidence=0.0,
        )
        assert backfill_confidence(llm).overall_confidence >= 0.5

    def test_does_not_override_model_value(self):
        llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_name="路灯故障", confidence=0.95)],
            overall_confidence=0.82,
        )
        assert backfill_confidence(llm).overall_confidence == 0.82

    def test_takes_the_minimum_not_the_maximum(self):
        """一条判断没把握，整单可信度就受它拖累——取最大值会掩盖风险。"""
        llm = LLMOutput(
            is_issue=True,
            issues=[
                LLMIssue(issue_name="井盖缺失、破损或移位", confidence=0.95),
                LLMIssue(issue_name="道路积水", confidence=0.40),
            ],
            overall_confidence=0.0,
        )
        assert backfill_confidence(llm).overall_confidence == 0.40

    def test_no_issues_stays_zero(self):
        """没识别出问题就是 0，不能凭空抬高——否则会把无效上报推过门槛。"""
        llm = LLMOutput(is_issue=False, issues=[], overall_confidence=0.0)
        assert backfill_confidence(llm).overall_confidence == 0.0

    def test_issues_without_confidence_stay_zero(self):
        llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_name="路灯故障", confidence=0.0)],
            overall_confidence=0.0,
        )
        assert backfill_confidence(llm).overall_confidence == 0.0

    def test_records_that_the_value_was_derived(self):
        """推导出来的值要留痕，否则事后无法判断可信度从何而来。"""
        llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_name="树木倒伏、绿化损坏", confidence=0.95)],
            overall_confidence=0.0,
        )
        result = backfill_confidence(llm)
        assert any("总体置信度" in u for u in result.uncertainty)


class TestNormalizeIssues:
    def test_normalizes_name_and_id(self, kb):
        llm = LLMOutput(issues=[LLMIssue(issue_name="灯不亮")])
        result = normalize_issues(llm, kb)
        assert result.issues[0].issue_id == "C01"
        assert result.issues[0].issue_name == "路灯故障"


class TestComposeText:
    def test_contains_all_elements(self, kb):
        report = _report()
        report.llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_name="井盖缺失、破损或移位", reason="洞口外露且无盖")],
            basis=[
                LLMBasis(
                    source="《城市道路管理条例》",
                    clause="第二十四条",
                    relation="责任依据",
                )
            ],
            evidence=LLMEvidence(facility_type="井盖", facility_id="JG-0102"),
        )
        text = compose_report_text(report)
        assert "长沙市岳麓区" in text
        assert "JG-0102" in text
        assert "井盖缺失" in text
        assert "第二十四条" in text
        assert "依据" in text

    def test_missing_facility_id_phrased_correctly(self, kb):
        """看不到设施编号不能省略，要明确写出来——这是要素之一。"""
        report = _report()
        report.llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_name="井盖缺失、破损或移位")],
            basis=[LLMBasis(source="《城市道路管理条例》", clause="第二十四条")],
            evidence=LLMEvidence(facility_type="井盖", facility_id=None),
        )
        assert "未见设施编号或编号无法辨认" in compose_report_text(report)

    def test_never_emits_dangling_noun(self, kb):
        """对象名缺失时不能渲染成「发现一处（未见设施编号…）存在…」。

        这是一次真实事故的回归：知识库外的问题走到模板兜底，
        「一处」后面直接跟括号，整句话的主干没了。
        """
        report = _report()
        report.llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_name="某个知识库没有的问题")],
            basis=[],
            evidence=LLMEvidence(facility_type="", facility_id=None),
        )
        text = compose_report_text(report)
        assert "一处（" not in text

    def test_subject_backfill_repairs_the_sentence(self, kb):
        """回填对象名之后，正文应当是通顺的「一处行道树存在…」。"""
        report = _report()
        report.llm = LLMOutput(
            is_issue=True,
            issues=[
                LLMIssue(
                    issue_id="C08",
                    issue_name="树木倒伏、绿化损坏",
                    reason="粗大树干横卧于路面，完全阻断通行",
                )
            ],
            basis=[LLMBasis(source="《城市绿化条例》", clause="第二十条")],
            evidence=LLMEvidence(facility_type="", facility_id=None),
        )
        report.llm = backfill_subject(report.llm, kb)
        text = compose_report_text(report)
        assert "一处行道树（未见设施编号或编号无法辨认）存在树木倒伏" in text
        assert "一处（" not in text
        # 现场观察与依据之间必须有句号，否则会粘成「…阻断通行依据《…》」
        assert "完全阻断通行。依据《城市绿化条例》" in text

    def test_missing_location_does_not_crash(self, kb):
        report = _report(location=GeoLocation())
        report.llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_name="井盖缺失、破损或移位")],
            basis=[],
            evidence=LLMEvidence(),
        )
        text = compose_report_text(report)
        assert text
        assert "地点未上报" in text


class TestFinalizeText:
    def test_uses_model_text_when_valid(self, kb):
        report = _report()
        good = (
            "2026年9月20日，在长沙市岳麓区岳麓大道，发现一处井盖存在井盖缺失的问题，"
            "依据《城市道路管理条例》第二十四条之规定。"
            "上述情况由上报人现场拍摄取证，现予上报，请核查处置。"
        )
        report.llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_id="C02", issue_name="井盖缺失、破损或移位")],
            basis=[LLMBasis(source="《城市道路管理条例》", clause="第二十四条")],
            report_text=good,
        )
        text, used_model = finalize_text(report, kb)
        assert used_model
        assert text == good

    def test_falls_back_when_too_short(self, kb):
        report = _report()
        report.llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_name="井盖缺失、破损或移位")],
            basis=[],
            report_text="有问题。",
        )
        text, used_model = finalize_text(report)
        assert not used_model
        assert len(text) > 40

    def test_falls_back_when_issue_missing(self, kb):
        """模型文本里没提到它自己判定的问题，说明文本与结论脱节。"""
        report = _report()
        report.llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_id="C02", issue_name="井盖缺失、破损或移位")],
            basis=[LLMBasis(source="《城市道路管理条例》", clause="第二十四条")],
            report_text=(
                "2026年9月20日，在长沙市岳麓区，发现一处道路附属设施存在异常情况，"
                "依据《城市道路管理条例》第二十四条之规定。"
                "上述情况由上报人现场拍摄取证，现予上报，请核查处置。"
            ),
        )
        # 用 kb 判定：即使放宽到别名表，正文里也没有任何一条 C02 的说法
        assert not text_passes_basic_check(report.llm.report_text, report, kb)

    def test_accepts_natural_wording_via_alias(self, kb):
        """回归：模型用自然语言描述问题时，不该因为没写字面类别名被拒收。

        实测踩过——模型写的是「灯不亮」「照明缺失」，
        准确且自然，但正文里没有「路灯故障」这四个字，验收失败，
        整篇退回后端模板拼接（text_source=template）。
        验收条件本意是挡废话，结果挡掉了写得好的自然语言，
        恰好否掉了项目要展示的能力。别名表本来就在知识库里。
        """
        report = _report()
        natural = (
            "2026年9月20日20时10分，在长沙市岳麓区麓谷大道与桐梓坡路交叉口附近，"
            "发现一处路灯灯不亮，夜间该路段照明缺失。"
            "依据《城市照明管理规定》第二十三条之规定。"
            "上述情况由上报人现场拍摄取证，现予上报，请核查处置。"
        )
        report.llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_id="C01", issue_name="路灯故障")],
            basis=[LLMBasis(source="《城市照明管理规定》", clause="第二十三条")],
            report_text=natural,
        )
        text, used_model = finalize_text(report, kb)
        assert used_model, "别名命中就该采用模型原文，不该退回模板"
        assert text == natural

    def test_still_rejects_text_unrelated_to_issue(self, kb):
        """放宽到别名不等于不检查——正文与判定问题完全脱节时仍要拒收。"""
        report = _report()
        report.llm = LLMOutput(
            is_issue=True,
            issues=[LLMIssue(issue_id="C01", issue_name="路灯故障")],
            basis=[LLMBasis(source="《城市照明管理规定》", clause="第二十三条")],
            report_text=(
                "2026年9月20日，在长沙市岳麓区，发现一处道路附属设施，"
                "依据《城市照明管理规定》第二十三条之规定，"
                "上述情况由上报人现场拍摄取证，现予上报，请核查处置。"
            ),
        )
        _, used_model = finalize_text(report, kb)
        assert not used_model
