"""核心链路编排： 拍照取证 → 多模态识别 → 规范文本生成。

每一步都计时，写进 latency_breakdown。这是「端到端时延 ≤5s」这条指标
能被拆解、能被定位瓶颈的前提——只有一个总数的话，超时了也不知道该优化谁。
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app import compose
from app.accept_client import submit_remote
from app.config import settings
from app.geocode import reverse_geocode
from app.llm import LLMError, get_client
from app.models import ClientMeta, GeoLocation, LLMOutput, Report
from app.prompt import build_system_prompt, build_user_prompt
from app.rag import IssueKB, get_kb
from app.store import get_store

logger = logging.getLogger(__name__)

# 知识库规模超过这个阈值就切换到「检索后注入」，避免 prompt 无限膨胀。
# 当前 10 条问题全量注入约 1.5k token，比一次额外检索往返更划算；
# 知识库扩到几十上百条时，全量注入会压垮上下文预算，届时自动走检索。
FULL_CATALOG_THRESHOLD = 30

ALLOWED_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10MB，手机直出照片通常 2~5MB


class PipelineError(RuntimeError):
    """链路处理失败。"""


def _timer() -> tuple:
    start = time.perf_counter()
    return start, lambda: int((time.perf_counter() - start) * 1000)


# --------------------------------------------------------------------------
# 图片落盘
# --------------------------------------------------------------------------
def save_image(data: bytes, original_name: str | None = None) -> Path:
    """保存取证图片，返回落盘路径。"""
    if not data:
        raise PipelineError("上传的图片为空")
    if len(data) > MAX_IMAGE_BYTES:
        raise PipelineError(f"图片过大（{len(data) / 1024 / 1024:.1f}MB），上限 10MB")

    ext = Path(original_name).suffix.lower() if original_name else ".jpg"
    if ext not in ALLOWED_IMAGE_EXT:
        ext = ".jpg"

    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = settings.upload_dir / f"{stamp}_{uuid.uuid4().hex[:8]}{ext}"
    path.write_bytes(data)
    return path


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def analyze_and_compose(
    image_path: str | Path,
    location: GeoLocation | None = None,
    client_meta: ClientMeta | None = None,
    user_note: str | None = None,
    kb: IssueKB | None = None,
) -> Report:
    """跑完整条链路，返回一条待提交的上报单。"""
    kb = kb or get_kb()
    location = location or GeoLocation()
    client_meta = client_meta or ClientMeta()

    report = Report(
        image_path=str(image_path),
        image_url=f"/uploads/{Path(image_path).name}",
        location=location,
        client=client_meta,
        model_name=settings.model,
        mode="mock" if settings.is_mock else "live",
    )
    breakdown: dict[str, int] = {}

    # ---- 0) 逆地理编码：经纬度 → 地址 + 最近路口 ----
    # 放在提示词之前，是为了让地址真正进入模型的输入，
    # 这样模型写的上报文本里就带着精确地点，而不是事后由后端打补丁。
    t_geo, elapsed_geo = _timer()
    if location.has_coords:
        result = reverse_geocode(
            location.latitude,
            location.longitude,
            coord=location.coord_system,
        )
        location.apply_geocode(result)
    breakdown["geocode_ms"] = elapsed_geo()

    # ---- 1) 本地 YOLO 检测（混合架构快路径前端）----
    from app.detector import build_fast_path_output, get_detector

    det = get_detector().detect(image_path)
    breakdown["yolo_ms"] = det.elapsed_ms
    report.detections = [d.as_dict() for d in det.detections]
    fast_output = build_fast_path_output(det, kb) if det.enabled else None

    # ---- 2) 组装提示词（含 RAG 召回）----
    t0, elapsed = _timer()
    if len(kb.issues) > FULL_CATALOG_THRESHOLD:
        # 大规模知识库：先检索再注入
        query = user_note or ""
        candidates = kb.retrieve(query, top_k=12) if query else kb.issues[:12]
    else:
        candidates = kb.issues

    captured_at_text = compose.fmt_time(client_meta.captured_at or report.created_at)
    system_prompt = build_system_prompt(kb, candidates)
    # 快路径已确定则不必再给提示；否则把低置信度检测作为线索交给 VLM
    hint = det.hint_text() if det.enabled and fast_output is None else None
    user_prompt = build_user_prompt(
        location, client_meta, captured_at_text, user_note, detector_hint=hint
    )
    breakdown["prompt_build_ms"] = elapsed()

    # ---- 3) 识别 + 文本生成：高置信度走快路径跳过 VLM，否则调用 ----
    t1, elapsed_llm = _timer()
    if fast_output is not None:
        report.llm = fast_output
        report.route = "yolo_fast"
        breakdown["llm_ms"] = 0
    else:
        report.route = "vlm_hint" if hint else "vlm"
        try:
            raw = get_client().analyze(image_path, system_prompt, user_prompt)
        except LLMError as exc:
            raise PipelineError(f"多模态识别失败：{exc}") from exc
        report.llm = _parse_llm_output(raw)
        breakdown["llm_ms"] = elapsed_llm()

    # ---- 4) 后处理 ----
    t2, elapsed_post = _timer()
    report.llm = compose.normalize_issues(report.llm, kb)
    report.llm = compose.backfill_basis(report.llm, kb)
    # 必须在 finalize_text 之前：结构化兜底文本要用到补上的对象名，
    # 否则会渲染成「发现一处（未见设施编号…）存在…」这种缺主干的句子
    report.llm = compose.backfill_subject(report.llm, kb)
    # 受理端按 overall_confidence 判「证据置信度不足」，而它的默认值 0.0
    # 会把"模型漏填"误判成"模型毫不确信"，这里从各问题置信度补回来
    report.llm = compose.backfill_confidence(report.llm)

    report.report_text, used_model_text = compose.finalize_text(report, kb)
    report.text_source = "model" if used_model_text else "template"
    report.element_check = compose.check_elements(report, kb)
    breakdown["postprocess_ms"] = elapsed_post()

    report.latency_breakdown = breakdown
    report.latency_ms = sum(breakdown.values())

    if not used_model_text:
        logger.info(
            "上报单 %s 使用结构化兜底文本（模型文本缺失或未通过验收）", report.report_id
        )

    return get_store().save(report)


def _parse_llm_output(raw: dict) -> LLMOutput:
    """把模型原始 dict 转成 LLMOutput。

    用 pydantic 校验，但**不因单个字段类型不符而整单失败**——
    现场演示时宁可丢掉一个不确定字段，也不能整条上报挂掉。
    """
    if not isinstance(raw, dict):
        raise PipelineError(f"模型输出不是 JSON 对象：{type(raw).__name__}")

    try:
        return LLMOutput.model_validate(raw)
    except Exception as exc:  # noqa: BLE001
        logger.warning("LLM 输出字段校验失败，尝试逐字段降级：%s", exc)

    # 逐字段降级重建
    safe = LLMOutput()
    if isinstance(raw.get("report_text"), str):
        safe.report_text = raw["report_text"]

    for b in raw.get("issues") or []:
        try:
            from app.models import LLMIssue

            safe.issues.append(LLMIssue.model_validate(b))
        except Exception:  # noqa: BLE001
            continue

    for b in raw.get("basis") or []:
        try:
            from app.models import LLMBasis

            safe.basis.append(LLMBasis.model_validate(b))
        except Exception:  # noqa: BLE001
            continue

    if isinstance(raw.get("evidence"), dict):
        try:
            from app.models import LLMEvidence

            safe.evidence = LLMEvidence.model_validate(raw["evidence"])
        except Exception:  # noqa: BLE001
            pass

    if isinstance(raw.get("uncertainty"), list):
        safe.uncertainty = [str(x) for x in raw["uncertainty"]]

    try:
        safe.is_issue = bool(raw.get("is_issue", bool(safe.issues)))
    except Exception:  # noqa: BLE001
        pass

    safe.report_text = str(raw.get("report_text") or "")
    return safe


# --------------------------------------------------------------------------
# 提交至模拟市政维修受理平台
# --------------------------------------------------------------------------
def submit_to_accept_platform(report: Report) -> Report:
    """把上报单提交到受理端，并写入反馈。

    优先走独立受理服务（真实 HTTP 调用）；服务不可达时降级为本地受理规则，
    保证现场演示不会因为"有个进程忘了启动"而中断。
    """
    t0, elapsed = _timer()

    feedback = submit_remote(report) or _local_review(report)

    report.accept_feedback = feedback
    report.status = "accepted" if feedback.accepted else "rejected"

    breakdown = dict(report.latency_breakdown)
    breakdown["submit_ms"] = elapsed()
    report.latency_breakdown = breakdown
    report.latency_ms = sum(breakdown.values())

    return get_store().save(report)


def _local_review(report: Report) -> "AcceptFeedback":
    """本地受理规则（受理服务不可达时的降级路径，也用于单元测试）。

    规则：
      - 未识别到问题 或 要素不齐全 → 退回，并给出具体退回理由
      - 置信度过低（<0.5）             → 退回，转人工线索
      - 否则按 ACCEPT_AUTO_RATE 分流为「已受理」或「已派单」
    """
    from app.models import AcceptFeedback

    ev = report.element_check
    llm = report.llm

    order_no = f"SZ{datetime.now().strftime('%Y%m%d')}{report.report_id[:6].upper()}"

    if not llm.is_issue or not llm.issues:
        feedback = AcceptFeedback(
            order_no=order_no,
            accepted=False,
            status="已退回",
            message="未识别到可上报的市政设施/道路问题，本次上报不予受理。",
            reject_reason="未识别到问题",
        )
    elif not ev.is_complete:
        missing = [
            label
            for label, ok in [
                ("时间", ev.time),
                ("地点", ev.location),
                ("问题描述", ev.issue),
                ("问题对象", ev.subject),
                ("处置依据", ev.basis),
            ]
            if not ok
        ]
        feedback = AcceptFeedback(
            order_no=order_no,
            accepted=False,
            status="已退回",
            message=f"上报要素不完整，缺少：{'、'.join(missing)}。请补充取证后重新提交。",
            reject_reason="要素不完整：" + "、".join(missing),
        )
    elif llm.overall_confidence < 0.5:
        feedback = AcceptFeedback(
            order_no=order_no,
            accepted=False,
            status="已退回",
            message="证据置信度不足，已转为线索移交属地管理部门核实，不作为正式上报受理。",
            reject_reason="证据置信度不足（<0.5）",
        )
    else:
        import random

        accepted_now = random.random() < settings.accept_auto_rate
        if accepted_now:
            feedback = AcceptFeedback(
                order_no=order_no,
                accepted=True,
                status="已受理",
                message=(
                    f"上报已受理，工单号 {order_no}。"
                    f"问题为{llm.issues[0].issue_name}，已转属地管理部门核查处置。"
                ),
            )
        else:
            feedback = AcceptFeedback(
                order_no=order_no,
                accepted=True,
                status="已派单",
                message=f"上报已接收，工单号 {order_no}，正在派单至处置单位，请留意后续反馈。",
            )

    feedback.reviewer = "模拟市政维修受理平台(本地降级)"
    return feedback
