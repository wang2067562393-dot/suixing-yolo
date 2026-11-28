"""链路、存储与接口测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.models import ClientMeta, GeoLocation
from app.pipeline import PipelineError, analyze_and_compose, save_image, submit_to_accept_platform


@pytest.fixture
def location() -> GeoLocation:
    return GeoLocation(
        latitude=28.2282, longitude=112.9388, address="长沙市岳麓区岳麓大道", accuracy=8.0
    )


class TestSaveImage:
    def test_saves_and_names_uniquely(self):
        p1 = save_image(b"\xff\xd8\xff\xe0fake-jpeg-bytes", "a.jpg")
        p2 = save_image(b"\xff\xd8\xff\xe0fake-jpeg-bytes", "a.jpg")
        assert p1 != p2, "同名上传不能互相覆盖"
        assert p1.exists() and p2.exists()

    def test_rejects_empty(self):
        with pytest.raises(PipelineError, match="为空"):
            save_image(b"", "a.jpg")

    def test_rejects_oversized(self):
        with pytest.raises(PipelineError, match="过大"):
            save_image(b"x" * (11 * 1024 * 1024), "big.jpg")

    def test_unknown_extension_normalized(self):
        """扩展名离谱时不能直接信任，否则会落盘成奇怪的文件。"""
        p = save_image(b"data", "weird.exe")
        assert p.suffix == ".jpg"


class TestAnalyzeAndCompose:
    def test_full_flow_produces_complete_report(self, sample_image: Path, location):
        report = analyze_and_compose(
            sample_image,
            location=location,
            client_meta=ClientMeta(trigger="manual", device="test"),
        )
        assert report.report_id
        assert report.report_text
        assert report.llm.issues or not report.llm.is_issue
        assert report.latency_ms >= 0
        assert report.text_source in ("model", "template")
        assert report.image_url and report.image_url.startswith("/uploads/")

    def test_latency_breakdown_sums_to_total(self, sample_image: Path, location):
        """时延拆解必须能对上总数，否则用它定位瓶颈就是错的。"""
        report = analyze_and_compose(sample_image, location=location)
        assert sum(report.latency_breakdown.values()) == report.latency_ms

    def test_basis_always_from_kb(self, sample_image: Path, location, kb):
        """任何情况下引用的依据都必须能在知识库里查到。"""
        report = analyze_and_compose(sample_image, location=location)
        known = {
            (b["source"], b["clause"])
            for issue in kb.issues
            for b in issue.basis
        }
        for cited in report.llm.basis:
            assert (cited.source, cited.clause) in known

    def test_issue_id_is_normalized(self, sample_image: Path, location, kb):
        """识别出的问题必须归一到知识库编号，否则统计与派单都会落空。"""
        report = analyze_and_compose(sample_image, location=location)
        for issue in report.llm.issues:
            assert kb.get(issue.issue_id) is not None


class TestSubmit:
    def test_submit_returns_feedback(self, sample_image: Path, location):
        report = analyze_and_compose(sample_image, location=location)
        report = submit_to_accept_platform(report)
        assert report.accept_feedback is not None
        assert report.accept_feedback.order_no
        assert report.status in ("accepted", "rejected")

    def test_submit_is_recorded_in_latency(self, sample_image: Path, location):
        report = analyze_and_compose(sample_image, location=location)
        before = len(report.latency_breakdown)
        report = submit_to_accept_platform(report)
        assert len(report.latency_breakdown) == before + 1
        assert "submit_ms" in report.latency_breakdown

    def test_no_issue_is_rejected(self, location):
        """未识别到问题的上报单必须被退回——不能什么都受理。"""
        from app.models import LLMOutput, Report
        from app.store import get_store

        report = Report(
            location=location, llm=LLMOutput(is_issue=False), report_text="无"
        )
        get_store().save(report)
        result = submit_to_accept_platform(report)
        assert not result.accept_feedback.accepted
        assert "未识别到" in result.accept_feedback.reject_reason


class TestStore:
    def test_persists_to_disk(self, tmp_path: Path, location):
        """模拟重启：新开一个 store 实例应能读回已保存的数据。"""
        from app.models import Report
        from app.store import ReportStore

        path = tmp_path / "reports.json"
        store = ReportStore(path=path)
        report = Report(location=location, report_text="测试")
        store.save(report)

        reloaded = ReportStore(path=path)
        assert reloaded.get(report.report_id) is not None
        assert reloaded.get(report.report_id).report_text == "测试"

    def test_survives_corrupt_file(self, tmp_path: Path):
        """文件损坏不能让服务起不来。"""
        from app.store import ReportStore

        path = tmp_path / "reports.json"
        path.write_text("{ this is not json", encoding="utf-8")

        store = ReportStore(path=path)
        assert store.count() == 0
        assert path.with_suffix(".broken.json").exists(), "损坏文件应改名留证"

    def test_list_is_newest_first(self, tmp_path: Path):
        from app.models import Report
        from app.store import ReportStore

        store = ReportStore(path=tmp_path / "r.json")
        for i in range(3):
            store.save(Report(report_text=f"报告{i}"))
        items = store.list_recent(limit=10)
        assert len(items) == 3
        assert items[0].created_at >= items[-1].created_at


class TestAPI:
    @pytest.fixture
    def client(self):
        from fastapi.testclient import TestClient

        from app.main import app

        return TestClient(app)

    def test_health(self, client):
        resp = client.get("/api/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["issues_loaded"] >= 10

    def test_issues(self, client):
        resp = client.get("/api/issues")
        assert resp.status_code == 200
        assert resp.json()["count"] >= 10

    def test_issues_search(self, client):
        resp = client.get("/api/issues/search", params={"q": "路灯不亮"})
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert items and items[0]["id"] == "C01"

    def test_analyze_endpoint(self, client, sample_image: Path):
        with sample_image.open("rb") as f:
            resp = client.post(
                "/api/report/analyze",
                files={"image": ("t.jpg", f, "image/jpeg")},
                data={
                    "latitude": "28.2282",
                    "longitude": "112.9388",
                    "address": "长沙市岳麓区",
                    "trigger": "manual",
                },
            )
        assert resp.status_code == 200
        report = resp.json()["report"]
        assert report["report_id"]
        assert report["client"]["trigger"] == "manual"

    def test_analyze_rejects_empty_image(self, client):
        resp = client.post(
            "/api/report/analyze",
            files={"image": ("t.jpg", b"", "image/jpeg")},
        )
        assert resp.status_code == 400

    def test_submit_unknown_report_404(self, client):
        resp = client.post("/api/report/does-not-exist/submit")
        assert resp.status_code == 404

    def test_analyze_then_submit_roundtrip(self, client, sample_image: Path):
        with sample_image.open("rb") as f:
            resp = client.post(
                "/api/report/analyze",
                files={"image": ("t.jpg", f, "image/jpeg")},
                data={"address": "长沙市岳麓区岳麓大道"},
            )
        report_id = resp.json()["report"]["report_id"]

        resp = client.post(f"/api/report/{report_id}/submit")
        assert resp.status_code == 200
        feedback = resp.json()["report"]["accept_feedback"]
        assert feedback["order_no"]
        assert feedback["status"] in ("已受理", "已派单", "已退回")

    def test_invalid_captured_at_does_not_break(self, client, sample_image: Path):
        """客户端时间格式千奇百怪，解析失败应忽略而不是 500。"""
        with sample_image.open("rb") as f:
            resp = client.post(
                "/api/report/analyze",
                files={"image": ("t.jpg", f, "image/jpeg")},
                data={"captured_at": "not-a-date"},
            )
        assert resp.status_code == 200


class TestAcceptPlatform:
    """模拟市政维修受理平台的受理规则测试。"""

    def test_rejects_incomplete_elements(self):
        from mock_platform.server import Submission, _review

        sub = Submission(
            report_id="abc123",
            issue="井盖缺失、破损或移位",
            element_complete=False,
            element_score=0.6,
            confidence=0.9,
        )
        accepted, status, msg, reason = _review(sub)
        assert not accepted
        assert status == "已退回"
        assert "要素" in reason or "要素" in msg

    def test_rejects_low_confidence(self):
        from mock_platform.server import Submission, _review

        sub = Submission(
            report_id="abc124",
            issue="井盖缺失、破损或移位",
            element_complete=True,
            element_score=1.0,
            confidence=0.3,
        )
        accepted, status, _, reason = _review(sub)
        assert not accepted
        assert "置信度" in reason

    def test_rejects_no_issue(self):
        from mock_platform.server import Submission, _review

        accepted, status, _, reason = _review(Submission(report_id="x"))
        assert not accepted
        assert "未识别到" in reason

    def test_accepts_valid_submission(self):
        from mock_platform.server import Submission, _review

        sub = Submission(
            report_id="abc125",
            issue="井盖缺失、破损或移位",
            element_complete=True,
            element_score=1.0,
            confidence=0.9,
        )
        accepted, status, msg, reason = _review(sub)
        assert accepted
        assert status in ("已受理", "已派单")
        assert reason is None
