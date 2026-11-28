"""数据模型。

分三层：
1. LLM*  —— 约束多模态大模型的 JSON 输出，保证可解析；
2. Report* —— 系统内部/对外暴露的上报单结构；
3. 请求/响应体。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

Severity = Literal["low", "medium", "high"]

# 设施状态。模型只能在给定集合内取值，避免自由发挥出不可归类的状态。
FacilityStatus = Literal["完好", "破损", "缺失", "失灵", "倾倒", "积水", "不明"]


# --------------------------------------------------------------------------
# 地理定位
# --------------------------------------------------------------------------
class GeoLocation(BaseModel):
    """客户端上报的位置，以及服务端逆地理编码补全的信息。

    字段分两组：`latitude/longitude/accuracy` 由客户端上报；
    其余为服务端调用高德逆地理编码后回填（失败则留空，不影响上报）。
    """

    latitude: float | None = None
    longitude: float | None = None
    address: str | None = Field(default=None, description="逆地理编码后的文字地址")
    accuracy: float | None = Field(default=None, description="定位精度（米）")

    # --- 以下由服务端逆地理编码回填 ---
    province: str | None = None
    city: str | None = None
    district: str | None = None
    nearest_road: str | None = Field(default=None, description="最近的道路名")
    nearest_intersection: str | None = Field(
        default=None, description="最近的路口，如「岳麓大道与麓谷大道交叉口」"
    )
    intersection_distance: float | None = Field(
        default=None, description="到该路口的距离（米）"
    )
    nearby_intersections: list[dict] = Field(
        default_factory=list,
        description="路口候选（实测高德最多只返回最近的一条，故通常只有 1 项）",
    )
    geocode_source: Literal["amap", "mock", "none"] = Field(
        default="none", description="地址来源。mock 表示离线演示数据，非真实定位"
    )
    coord_system: str = Field(default="gcj02", description="客户端上报的坐标系")
    address_source: Literal["user", "geocode", "none"] = Field(
        default="none",
        description="address 字段是人填的还是逆地理编码填的，决定路口信息是主还是辅",
    )

    @property
    def has_coords(self) -> bool:
        return self.latitude is not None and self.longitude is not None

    @property
    def admin_area(self) -> str:
        """行政区划部分，如「长沙市岳麓区」。

        省市同名（直辖市）会出现 city 与 province 重复，去重一次。
        """
        city = (self.city or "").strip()
        district = (self.district or "").strip()
        # 高德对直辖市会给出 city="北京市"，与 district 不重复，无需额外处理
        if city and district and city.endswith(district):
            return city
        return f"{city}{district}".strip()

    @property
    def has_intersection(self) -> bool:
        return bool(self.nearest_intersection)

    def _intersection_text(self) -> str:
        """「XX区XX路与YY路交叉口附近」，带距离时补距离。"""
        base = self.admin_area or (self.address or "").strip()
        text = f"{base}{self.nearest_intersection}附近"
        # 超过 50 米时"附近"就不够准了，补上实际距离
        if self.intersection_distance and self.intersection_distance >= 50:
            text += f"（距该路口约{self.intersection_distance:.0f}米）"
        return text

    def display(self) -> str:
        """给上报文本用的人类可读地点。

        路口与地址谁优先，取决于地址是谁填的：

        - **地址是人填的** → 尊重人的表述，路口作为补充。
          用户特意写了"XX小区门口"，改成路口会让人困惑。
        - **地址是逆地理编码填的** → 路口优先。路口比路名精确，
          同一条路可能几公里长，路口才是处置方可以核对的定位单位。
        """
        if self.nearest_intersection:
            if self.address and self.address_source == "user":
                if self.nearest_intersection in self.address:
                    return self.address
                return f"{self.address}（{self.nearest_intersection}附近）"
            return self._intersection_text()

        if self.address:
            return self.address
        if self.has_coords:
            return f"经度{self.longitude:.6f}，纬度{self.latitude:.6f}"
        return "未获取到定位信息"

    def short(self) -> str:
        """界面展示用的短地点描述（列表页一行放得下）。"""
        if self.nearest_intersection:
            return self.nearest_intersection
        if self.address:
            return self.address
        if self.has_coords:
            return f"{self.latitude:.4f}, {self.longitude:.4f}"
        return "未获取到定位信息"

    def coord_text(self) -> str:
        if not self.has_coords:
            return ""
        return f"经度{self.longitude:.6f}，纬度{self.latitude:.6f}"

    def apply_geocode(self, result) -> None:
        """把 GeoResult（app.geocode）回填到本对象。

        用鸭子类型而不是 import，避免 models 反向依赖 geocode 造成循环引用。
        """
        if result is None:
            return
        # 用户填过的地址不覆盖——那是人主动提供的信息
        if not self.address or self.address_source != "user":
            self.address = result.display_address or self.address
            self.address_source = "geocode" if result.display_address else self.address_source
        self.province = result.province or None
        self.city = result.city or None
        self.district = result.district or None
        self.nearest_road = result.nearest_road or None
        self.nearest_intersection = result.nearest_intersection or None
        self.intersection_distance = result.intersection_distance
        self.nearby_intersections = result.raw_roadinters or []
        self.geocode_source = result.source  # type: ignore[assignment]


class ClientMeta(BaseModel):
    """上报端上报的设备与交互信息，用于上报方式的追溯。"""

    trigger: str = Field(default="manual", description="触发方式：manual")
    device: str | None = None
    captured_at: datetime | None = Field(default=None, description="客户端拍照时刻")

    @field_validator("trigger")
    @classmethod
    def _normalize_trigger(cls, v: str) -> str:
        # 简化为普通拍照上报后，触发方式恒为 manual；字段保留以便追溯。
        allowed = {"manual", "hardware_button", "voice"}
        v = (v or "manual").strip().lower()
        return v if v in allowed else "manual"


# --------------------------------------------------------------------------
# LLM 结构化输出（第 2 步：模型直出）
# --------------------------------------------------------------------------
class LLMIssue(BaseModel):
    """模型判定的单个设施/道路问题。"""

    issue_id: str = Field(default="", description="知识库问题编号，如 C01")
    issue_name: str
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    severity: Severity = "medium"
    reason: str = Field(default="", description="判定依据，描述画面中的哪些视觉线索支持该结论")

    @field_validator("confidence", mode="before")
    @classmethod
    def _clamp(cls, v: Any) -> float:
        try:
            f = float(v)
        except (TypeError, ValueError):
            return 0.0
        # 容忍模型返回 92 而非 0.92
        if f > 1.0:
            f = f / 100.0
        return max(0.0, min(1.0, f))


class LLMBasis(BaseModel):
    """模型引用的处置依据（管理标准/条例/编码）。"""

    source: str
    clause: str
    text: str = ""
    relation: str = ""


class LLMEvidence(BaseModel):
    """模型从画面中提取的要素。"""

    facility_type: str = Field(default="", description="设施类型：井盖/路灯/护栏/标牌/路面/树木等")
    facility_id: str | None = Field(default=None, description="设施编号（灯杆编号/井盖编号等），未见则 null")
    facility_id_visible: bool = False
    facility_status: FacilityStatus = "不明"
    scene: str = Field(default="", description="场景描述：路口/人行道/车行道等")
    location_hint: str = Field(default="", description="画面中可读的路名、招牌、地标")


class LLMOutput(BaseModel):
    """多模态大模型的完整结构化输出。"""

    is_issue: bool = Field(default=False, description="画面中是否存在需上报的设施/道路问题")
    issues: list[LLMIssue] = Field(default_factory=list)
    basis: list[LLMBasis] = Field(default_factory=list)
    evidence: LLMEvidence = Field(default_factory=LLMEvidence)
    report_text: str = Field(default="", description="生成的规范上报文本")
    uncertainty: list[str] = Field(default_factory=list, description="模型自陈的不确定点")
    overall_confidence: float = Field(default=0.0, ge=0.0, le=1.0)

    @field_validator("overall_confidence", mode="before")
    @classmethod
    def _clamp(cls, v: Any) -> float:
        try:
            f = float(v)
        except (TypeError, ValueError):
            return 0.0
        if f > 1.0:
            f = f / 100.0
        return max(0.0, min(1.0, f))


# --------------------------------------------------------------------------
# 上报单（系统内部主结构）
# --------------------------------------------------------------------------
class ElementCheck(BaseModel):
    """上报要素完整性校验结果（对应指标：上报要素完整率）。"""

    time: bool = False
    location: bool = False
    issue: bool = False
    subject: bool = Field(default=False, description="问题对象（设施类型/设施编号/外观特征）")
    basis: bool = False

    @property
    def present(self) -> int:
        return sum([self.time, self.location, self.issue, self.subject, self.basis])

    @property
    def total(self) -> int:
        return 5

    @property
    def is_complete(self) -> bool:
        return self.present == self.total

    @property
    def score(self) -> float:
        return self.present / self.total


class Report(BaseModel):
    """一条完整的上报单。"""

    report_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    # 取证信息
    image_path: str | None = None
    image_url: str | None = None
    location: GeoLocation = Field(default_factory=GeoLocation)
    client: ClientMeta = Field(default_factory=ClientMeta)

    # 识别与生成结果
    llm: LLMOutput = Field(default_factory=LLMOutput)
    report_text: str = ""
    # 文本来源：model=采用大模型原文，template=结构化兜底组装。
    # 消融实验据此归因，区分"大模型写的"和"后端拼的"。
    text_source: Literal["model", "template"] = "template"
    element_check: ElementCheck = Field(default_factory=ElementCheck)

    # 链路与受理状态
    status: Literal["draft", "submitted", "accepted", "rejected", "processing"] = "draft"
    latency_ms: int = 0
    latency_breakdown: dict[str, int] = Field(default_factory=dict)
    model_name: str = ""
    mode: str = "mock"

    # 混合架构：本地 YOLO 检测结果与本次走的路由。
    # route: yolo_fast=本地检测快路径(跳过VLM) / vlm_hint=VLM+检测提示 / vlm=纯VLM
    route: Literal["yolo_fast", "vlm_hint", "vlm"] = "vlm"
    detections: list[dict] = Field(default_factory=list)

    # 模拟受理端反馈
    accept_feedback: "AcceptFeedback | None" = None

    def summary(self) -> dict[str, Any]:
        """列表页用的精简视图。"""
        primary = self.llm.issues[0].issue_name if self.llm.issues else "未识别到问题"
        return {
            "report_id": self.report_id,
            "created_at": self.created_at.isoformat(),
            "issue": primary,
            "is_issue": self.llm.is_issue,
            "confidence": self.llm.overall_confidence,
            "status": self.status,
            "latency_ms": self.latency_ms,
            "element_complete": self.element_check.is_complete,
            "location": self.location.short(),
            "intersection": self.location.nearest_intersection,
            "geocode_source": self.location.geocode_source,
            "image_url": self.image_url,
        }


class AcceptFeedback(BaseModel):
    """模拟市政维修受理平台返回的反馈。"""

    order_no: str = Field(default="", description="工单号")
    accepted: bool = False
    status: str = Field(default="", description="已受理 / 已派单 / 已退回")
    message: str = ""
    reject_reason: str | None = None
    handled_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    reviewer: str = "模拟市政维修受理平台"


# --------------------------------------------------------------------------
# 请求 / 响应
# --------------------------------------------------------------------------
class SubmitRequest(BaseModel):
    report_id: str


class ReportResponse(BaseModel):
    ok: bool = True
    message: str = ""
    report: Report | None = None


class HealthResponse(BaseModel):
    ok: bool = True
    mode: str
    model: str
    issues_loaded: int
    reports_stored: int


class GeocodeResponse(BaseModel):
    """逆地理编码预览响应（小程序在拍照前就能先看到"定位到哪个路口"）。"""

    ok: bool = True
    message: str = ""
    location: GeoLocation = Field(default_factory=GeoLocation)
    # 直接可用的地点文本，前端不必再拼
    display: str = ""


Report.model_rebuild()
