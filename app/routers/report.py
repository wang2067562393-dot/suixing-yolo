"""取证上报端接口（供微信小程序调用）。"""

from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from app import pipeline
from app.config import settings
from app.geocode import reverse_geocode
from app.models import (
    ClientMeta,
    GeocodeResponse,
    GeoLocation,
    Report,
    ReportResponse,
)
from app.rag import get_kb
from app.store import get_store

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["上报端"])


def _parse_captured_at(value: str | None) -> datetime | None:
    """客户端时间格式容错：ISO8601 / '2026-09-20 10:30:00' / 毫秒时间戳。"""
    if not value:
        return None
    value = value.strip()
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    try:
        ts = float(value)
        if ts > 1e11:  # 毫秒
            ts /= 1000.0
        return datetime.fromtimestamp(ts)
    except (ValueError, OSError, OverflowError):
        return None


@router.post("/report/analyze", response_model=ReportResponse, summary="上传取证图片并生成上报单")
async def analyze(
    image: UploadFile = File(..., description="取证照片"),
    latitude: float | None = Form(default=None),
    longitude: float | None = Form(default=None),
    address: str | None = Form(default=None, description="地址。客户端传了即视为人工确认过的地址"),
    accuracy: float | None = Form(default=None, description="定位精度（米）"),
    coord: str = Form(default="gcj02", description="坐标系：gcj02（小程序）/ wgs84（浏览器 GPS）"),
    trigger: str = Form(default="manual", description="触发方式：manual"),
    device: str | None = Form(default=None),
    captured_at: str | None = Form(default=None, description="客户端拍照时间"),
    note: str | None = Form(default=None, description="用户补充说明"),
) -> ReportResponse:
    """完整链路：取证图片 → 多模态识别 → 规范上报文本。

    这是整个系统的核心接口。
    """
    data = await image.read()
    try:
        image_path = pipeline.save_image(data, image.filename)
    except pipeline.PipelineError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    address = (address or "").strip()
    location = GeoLocation(
        latitude=latitude,
        longitude=longitude,
        address=address or None,
        accuracy=accuracy,
        coord_system=coord,
        # 客户端明确传了地址，就当作人确认过的信息，不会被逆地理编码覆盖
        address_source="user" if address else "none",
    )
    client_meta = ClientMeta(
        trigger=trigger, device=device, captured_at=_parse_captured_at(captured_at)
    )

    try:
        report = pipeline.analyze_and_compose(
            image_path, location=location, client_meta=client_meta, user_note=note
        )
    except pipeline.PipelineError as exc:
        logger.exception("上报链路处理失败")
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return ReportResponse(
        ok=True,
        message="识别完成" if report.llm.is_issue else "未识别到可上报的市政设施/道路问题",
        report=report,
    )


@router.post("/report/{report_id}/submit", response_model=ReportResponse, summary="提交至市政维修受理平台")
async def submit(report_id: str) -> ReportResponse:
    """把生成的上报单提交到（模拟）市政维修受理平台，返回受理反馈。"""
    store = get_store()
    report = store.get(report_id)
    if report is None:
        raise HTTPException(status_code=404, detail=f"上报单不存在：{report_id}")

    if report.status in ("accepted", "rejected") and report.accept_feedback:
        return ReportResponse(
            ok=True,
            message="该上报单已提交过，返回上次受理结果",
            report=report,
        )

    report = pipeline.submit_to_accept_platform(report)
    feedback = report.accept_feedback
    return ReportResponse(
        ok=bool(feedback and feedback.accepted),
        message=feedback.message if feedback else "受理平台未返回结果",
        report=report,
    )


@router.get("/report/list", summary="上报记录列表")
async def list_reports(limit: int = 50) -> dict:
    reports = get_store().list_recent(limit=limit)
    return {"ok": True, "count": len(reports), "items": [r.summary() for r in reports]}


@router.get("/report/{report_id}", response_model=ReportResponse, summary="上报单详情")
async def get_report(report_id: str) -> ReportResponse:
    report = get_store().get(report_id)
    if report is None:
        raise HTTPException(status_code=404, detail=f"上报单不存在：{report_id}")
    return ReportResponse(ok=True, report=report)


# --------------------------------------------------------------------------
# 逆地理编码（经纬度 → 地址 + 最近路口）
# --------------------------------------------------------------------------
@router.get("/geocode/reverse", response_model=GeocodeResponse, summary="经纬度反查地址与最近路口")
async def geocode_reverse(
    latitude: float,
    longitude: float,
    coord: str = "gcj02",
) -> GeocodeResponse:
    """把经纬度换成「XX路与YY路交叉口」。

    小程序在**拍照前**就能先调这个接口，把地点显示在取景页上让人确认；
    拍照后再把确认过的地址随图片一起提交。

    注意：这里的地址是服务端代为查询的，所以**高德 key 不需要下发到客户端**，
    也不受小程序服务器域名白名单的限制。
    """
    # 一律交给 reverse_geocode 判断：它自己会处理"没配 key 就返回 None"
    # 和"mock 模式返回样例"这两件事。在这里再判一次 geocode_enabled
    # 会让 mock 模式的预览功能失效——而 analyze 里不判，两边行为就不一致了。
    result = reverse_geocode(latitude, longitude, coord=coord)

    location = GeoLocation(latitude=latitude, longitude=longitude, coord_system=coord)
    location.apply_geocode(result)

    if result is None:
        # 不算错误：前端静默隐藏地点提示条即可，取证的坐标仍然可用
        return GeocodeResponse(
            ok=False,
            message=(
                "未查询到该位置的地址信息"
                if settings.geocode_enabled
                else settings.geocode_label
            ),
            location=location,
            display=location.display(),
        )

    return GeocodeResponse(
        ok=True,
        message="已定位到最近路口" if location.has_intersection else "已解析地址",
        location=location,
        display=location.display(),
    )


# --------------------------------------------------------------------------
# 问题类型知识库查询（演示 RAG 检索效果 / 供答辩现场直接展示）
# --------------------------------------------------------------------------
@router.get("/issues", summary="问题类型知识库全量")
async def list_issues() -> dict:
    kb = get_kb()
    return {
        "ok": True,
        "region": kb.region,
        "disclaimer": kb.disclaimer,
        "count": len(kb.issues),
        "items": [
            {
                "id": b.id,
                "name": b.name,
                "aliases": b.aliases,
                "severity": b.severity,
                "handling_hint": b.handling_hint,
                "basis": b.basis,
                "gb_code": b.gb_code,
                "gb_category": b.gb_category,
                "responsible_dept": b.responsible_dept,
                "evidence_hint": b.evidence_hint,
            }
            for b in kb.issues
        ],
    }


@router.get("/issues/search", summary="问题检索（RAG 召回）")
async def search_issues(q: str, top_k: int = 5) -> dict:
    """按自然语言查询召回候选问题。

    现场演示话术：输入"路边有盏灯不亮了"，
    可以直接看到 C01 路灯故障 被召回。
    """
    kb = get_kb()
    hits = kb.retrieve(q, top_k=top_k)
    return {
        "ok": True,
        "query": q,
        "count": len(hits),
        "items": [
            {"id": b.id, "name": b.name, "severity": b.severity, "basis": b.basis}
            for b in hits
        ],
    }


@router.get("/stats", summary="运行统计（用于演示与测评）")
async def stats() -> dict:
    reports = get_store().list_recent(limit=1000)
    total = len(reports)
    if total == 0:
        return {
            "ok": True,
            "total": 0,
            "issue_rate": 0.0,
            "avg_latency_ms": 0,
            "element_complete_rate": 0.0,
            "accept_rate": 0.0,
        }

    issues = [r for r in reports if r.llm.is_issue]
    submitted = [r for r in reports if r.accept_feedback]
    accepted = [r for r in submitted if r.accept_feedback and r.accept_feedback.accepted]

    return {
        "ok": True,
        "total": total,
        "issue_count": len(issues),
        "issue_rate": round(len(issues) / total, 4),
        "avg_latency_ms": int(sum(r.latency_ms for r in reports) / total),
        "max_latency_ms": max(r.latency_ms for r in reports),
        "element_complete_rate": round(
            sum(1 for r in reports if r.element_check.is_complete) / total, 4
        ),
        "submitted_count": len(submitted),
        "accept_rate": round(len(accepted) / len(submitted), 4) if submitted else 0.0,
    }


@router.post("/admin/clear", summary="清空上报数据（演示前重置）")
async def clear_data() -> dict:
    get_store().clear()
    return {"ok": True, "message": "上报数据已清空"}
