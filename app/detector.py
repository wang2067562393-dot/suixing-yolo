"""本地 YOLO 检测器：混合架构的「快路径」前端。

设计意图（对应项目「关键技术点：YOLO + 多模态大模型混合」）：
- 多模态大模型（VLM）擅长开放类别与规范文本，但一次网络往返 2~6s，
  是端到端 ≤5s 指标的主要瓶颈。
- 对**有公开真实数据、可本地训练**的高频道路问题（坑洼/裂缝→C03，
  井盖缺失→C02），用一个轻量 YOLO 在本地毫秒级检出。置信度足够高时
  直接走「快路径」：跳过 VLM，由后端模板渲染上报文本，端到端降到 1s 量级。
- 置信度不足、或属于 YOLO 没学过的类别（树木倒伏/垃圾堆放/标牌损毁等）时，
  回退到 VLM，并把检测提示注入提示词辅助判定。**长尾类别永远有兜底**。

这条「能本地确定的就本地确定，确定不了的才花钱问大模型」的分流，
正是混合架构相对纯 VLM 方案在时延与成本上的增益来源。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.config import settings
from app.models import LLMEvidence, LLMIssue, LLMOutput
from app.rag import IssueKB

logger = logging.getLogger(__name__)

# 模型类别 → 知识库问题编号 / 设施类型 / 设施状态。
# good_road 是负样本（正常路面），不映射问题，仅用于记录与抑制误报。
CLASS_MAP: dict[str, dict] = {
    "pothole": {"issue_id": "C03", "facility_type": "道路路面", "facility_status": "破损"},
    "crack": {"issue_id": "C03", "facility_type": "道路路面", "facility_status": "破损"},
    "open_manhole": {"issue_id": "C02", "facility_type": "井盖", "facility_status": "缺失"},
    "good_road": {"issue_id": "", "facility_type": "道路路面", "facility_status": "完好"},
}


@dataclass
class Detection:
    cls_name: str
    conf: float
    bbox: tuple[float, float, float, float]  # xyxy，像素坐标
    issue_id: str = ""
    facility_type: str = ""
    facility_status: str = ""

    def as_dict(self) -> dict:
        return {
            "class": self.cls_name,
            "confidence": round(self.conf, 4),
            "bbox_xyxy": [round(v, 1) for v in self.bbox],
            "issue_id": self.issue_id,
            "facility_type": self.facility_type,
            "facility_status": self.facility_status,
        }


@dataclass
class DetectionResult:
    detections: list[Detection] = field(default_factory=list)
    elapsed_ms: int = 0
    enabled: bool = False
    error: str = ""

    def issue_detections(self) -> list[Detection]:
        return [d for d in self.detections if d.issue_id]

    def best(self) -> Detection | None:
        issues = self.issue_detections()
        return max(issues, key=lambda d: d.conf) if issues else None

    def hint_text(self) -> str:
        """给 VLM 的检测提示（仅低置信度回退时注入）。"""
        if not self.detections:
            return ""
        parts = [
            f"{d.facility_type}（{d.cls_name}，置信度 {d.conf:.2f}）"
            for d in sorted(self.detections, key=lambda x: x.conf, reverse=True)[:4]
        ]
        return "、".join(parts)


class RoadDetector:
    """惰性加载 YOLO 权重的本地检测器。进程内单例。"""

    def __init__(self) -> None:
        self._model = None
        self._load_failed = False

    @property
    def available(self) -> bool:
        return settings.yolo_enabled and not self._load_failed and self._weights_exist()

    def _weights_exist(self) -> bool:
        return Path(settings.yolo_weights).exists()

    @property
    def model(self):
        if self._model is None and not self._load_failed:
            try:
                from ultralytics import YOLO

                self._model = YOLO(str(settings.yolo_weights))
                logger.info("YOLO 道路检测器已加载：%s", settings.yolo_weights)
            except Exception as exc:  # noqa: BLE001
                self._load_failed = True
                logger.warning("YOLO 检测器加载失败，回退纯 VLM：%s", exc)
        return self._model

    def detect(self, image_path: str | Path) -> DetectionResult:
        if not self.available:
            return DetectionResult(enabled=False)

        t0 = time.perf_counter()
        try:
            results = self.model.predict(
                source=str(image_path),
                conf=settings.yolo_conf,
                imgsz=settings.yolo_imgsz,
                device=settings.yolo_device,
                verbose=False,
            )
        except Exception as exc:  # noqa: BLE001
            return DetectionResult(enabled=True, error=str(exc),
                                   elapsed_ms=int((time.perf_counter() - t0) * 1000))

        detections: list[Detection] = []
        names = results[0].names if results else {}
        for r in results:
            for box in r.boxes:
                cls_id = int(box.cls[0])
                cls_name = names.get(cls_id, str(cls_id))
                conf = float(box.conf[0])
                xyxy = tuple(float(v) for v in box.xyxy[0].tolist())
                meta = CLASS_MAP.get(cls_name, {})
                detections.append(
                    Detection(
                        cls_name=cls_name,
                        conf=conf,
                        bbox=xyxy,
                        issue_id=meta.get("issue_id", ""),
                        facility_type=meta.get("facility_type", ""),
                        facility_status=meta.get("facility_status", ""),
                    )
                )
        detections.sort(key=lambda d: d.conf, reverse=True)
        return DetectionResult(
            detections=detections,
            enabled=True,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
        )


def build_fast_path_output(det: DetectionResult, kb: IssueKB) -> LLMOutput | None:
    """把高置信度检测转成 LLMOutput，供后端后处理链直接复用。

    只有当最佳问题检测置信度 ≥ yolo_fast_conf 时才返回（否则交给 VLM）。
    同一 issue_id 去重，保留置信度最高的一条；最多取两条问题。
    """
    best = det.best()
    if best is None or best.conf < settings.yolo_fast_conf:
        return None

    seen: set[str] = set()
    issues: list[LLMIssue] = []
    for d in det.issue_detections():
        if d.conf < settings.yolo_fast_conf or d.issue_id in seen:
            continue
        seen.add(d.issue_id)
        entry = kb.get(d.issue_id)
        name = entry.name if entry else d.facility_type
        severity = entry.severity if entry else "medium"
        issues.append(
            LLMIssue(
                issue_id=d.issue_id,
                issue_name=name,
                confidence=d.conf,
                severity=severity,
                reason=f"本地检测器检出{d.facility_type}（{d.facility_status}），置信度 {d.conf:.2f}。",
            )
        )
        if len(issues) >= 2:
            break

    if not issues:
        return None

    top = issues[0]
    meta = CLASS_MAP.get(best.cls_name, {})
    evidence = LLMEvidence(
        facility_type=meta.get("facility_type", top.issue_name),
        facility_id=None,
        facility_id_visible=False,
        facility_status=meta.get("facility_status", "破损"),
        scene="道路现场",
        location_hint="",
    )
    return LLMOutput(
        is_issue=True,
        issues=issues,
        basis=[],  # 由 backfill_basis 从知识库反查权威依据
        evidence=evidence,
        report_text="",  # 由 compose.finalize_text 走模板渲染
        uncertainty=["本单由本地 YOLO 快路径生成，未调用多模态大模型。"],
        overall_confidence=min(i.confidence for i in issues),
    )


_detector: RoadDetector | None = None


def get_detector() -> RoadDetector:
    global _detector
    if _detector is None:
        _detector = RoadDetector()
    return _detector