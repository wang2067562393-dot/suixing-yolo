"""市政维修受理平台客户端。

后端通过 HTTP 把上报单提交到独立的模拟市政维修受理平台。
受理平台未启动时**自动降级为本地受理规则**——现场演示最怕的就是
"有个服务忘了开"，降级后链路照样跑通，只是反馈里会注明来源。

对接真实市政维修/数字城管网关时的边界（见 README「接入市政维修」一节）：
政务网关没有公开开放 API，需政府授权（Token/IP 白名单）。本模块已按
「RESTful + JSON + HTTPS + Token 认证」的标准形态预留好挂接点：
    - ACCEPT_PLATFORM_URL 换成真实网关地址
    - MUNICIPAL_TOKEN 换成签发的令牌（走 Authorization 请求头）
    - payload 里已带 GB/T 30428 部件编码（gb_code/gb_category）与责任部门字段
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import httpx

from app.config import settings
from app.models import AcceptFeedback, Report
from app.rag import get_kb

logger = logging.getLogger(__name__)

SUBMIT_TIMEOUT = 5.0


def _build_payload(report: Report) -> dict:
    """把系统内部的 Report 压成受理端需要的字段。"""
    llm = report.llm
    primary = llm.issues[0] if llm.issues else None

    # 从知识库补齐 GB/T 30428 编码与责任部门，供数字城管平台对齐字段
    gb_code, gb_category, responsible_dept = "", "", ""
    if primary and primary.issue_id:
        entry = get_kb().get(primary.issue_id)
        if entry is not None:
            gb_code = entry.gb_code
            gb_category = entry.gb_category
            responsible_dept = entry.responsible_dept

    return {
        "report_id": report.report_id,
        "created_at": report.created_at.isoformat(),
        "issue": primary.issue_name if primary else "",
        "issue_id": primary.issue_id if primary else "",
        "confidence": llm.overall_confidence,
        "report_text": report.report_text,
        "location": report.location.display(),
        "facility_type": llm.evidence.facility_type,
        "facility_id": llm.evidence.facility_id,
        "gb_code": gb_code,
        "gb_category": gb_category,
        "responsible_dept": responsible_dept,
        "basis": [b.model_dump() for b in llm.basis],
        "element_complete": report.element_check.is_complete,
        "element_score": report.element_check.score,
        "image_url": report.image_url,
        "mode": report.mode,
        "latency_ms": report.latency_ms,
    }


def submit_remote(report: Report) -> AcceptFeedback | None:
    """提交到远程受理平台。失败返回 None，由调用方降级。"""
    # 显式关掉远程提交时直接走本地规则。测试就是这么跑的——
    # 否则本机上恰好起了个受理服务，测试结果就取决于"有没有开那个进程"。
    if not settings.accept_platform_url:
        return None

    url = f"{settings.accept_platform_url.rstrip('/')}/api/submissions"

    headers: dict[str, str] = {}
    # 对接真实政务网关时的鉴权头；留空则不带，不影响本地模拟受理端
    if settings.municipal_token:
        headers["Authorization"] = f"Bearer {settings.municipal_token}"

    try:
        # trust_env=False：绕过系统代理。受理平台是本地服务，走代理会被拦成 502，
        # 白白吃掉几秒超时——这几秒在「端到端时延 ≤5s」的指标下是致命的。
        resp = httpx.post(
            url,
            json=_build_payload(report),
            headers=headers,
            timeout=SUBMIT_TIMEOUT,
            trust_env=False,
        )
        resp.raise_for_status()
        data = resp.json()
    except httpx.HTTPError as exc:
        logger.warning("受理平台不可达（%s），降级为本地受理规则：%s", url, exc)
        return None
    except ValueError as exc:
        logger.warning("受理平台返回非 JSON，降级为本地受理规则：%s", exc)
        return None

    return AcceptFeedback(
        order_no=data.get("order_no", ""),
        accepted=bool(data.get("ok")),
        status=data.get("status", "未知"),
        message=data.get("message", ""),
        reject_reason=data.get("reject_reason"),
        handled_at=datetime.now(timezone.utc),
        reviewer="模拟市政维修受理平台(远程服务)",
    )
