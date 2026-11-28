"""多模态大模型客户端（阿里云百炼 DashScope / OpenAI 兼容协议）。

三个必须处理的现实问题：
1. **模型会在 JSON 外面包 ```json 代码块** —— 即使要求了 json_object 模式，
   不同模型/版本仍可能违反。_extract_json 做多级兜底解析。
2. **网络抖动** —— 现场演示时一次超时就是一次事故，带指数退避重试。
3. **没有 API key 时不能开天窗** —— 降级到 mock，全流程照样跑通。
"""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import random
import re
import time
from pathlib import Path

from app.config import settings

logger = logging.getLogger(__name__)

# 现场演示重试策略：总耗时上限约 3s + 6s，加上首次调用仍在 5s 指标的可解释范围内
MAX_RETRIES = 3
RETRY_BACKOFF_BASE = 1.5


class LLMError(RuntimeError):
    """大模型调用失败。"""


# --------------------------------------------------------------------------
# 图片编码
# --------------------------------------------------------------------------
def encode_image(path: str | Path) -> str:
    """把本地图片编码成 data URL，供 OpenAI 兼容接口的 image_url 字段使用。"""
    p = Path(path)
    mime, _ = mimetypes.guess_type(p.name)
    if mime not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
        mime = "image/jpeg"
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


# --------------------------------------------------------------------------
# JSON 解析兜底
# --------------------------------------------------------------------------
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)


def _extract_json(text: str) -> dict:
    """从模型返回中提取 JSON 对象。

    依次尝试：直接解析 → 剥离代码块 → 截取首个平衡花括号片段。
    """
    if not text or not text.strip():
        raise LLMError("模型返回空内容")

    candidates: list[str] = [text.strip()]

    fenced = _FENCE_RE.search(text)
    if fenced:
        candidates.append(fenced.group(1).strip())

    # 首个 { 到最后一个 } 之间的内容
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1].strip())

    last_err: Exception | None = None
    for cand in candidates:
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError as exc:
            last_err = exc
            continue

    raise LLMError(f"无法从模型输出中解析 JSON：{last_err}｜原文前 300 字：{text[:300]}")


# --------------------------------------------------------------------------
# 客户端
# --------------------------------------------------------------------------
class QwenVLClient:
    """Qwen-VL 多模态调用封装。"""

    def __init__(self) -> None:
        self._client = None

    # ------------------------------------------------------------ 惰性初始化
    @property
    def client(self):
        if self._client is None:
            try:
                from openai import OpenAI
            except ImportError as exc:  # pragma: no cover
                raise LLMError("未安装 openai 库，请执行：pip install -r requirements.txt") from exc

            self._client = OpenAI(
                api_key=settings.api_key,
                base_url=settings.base_url,
                timeout=settings.timeout,
                max_retries=0,  # 重试逻辑自己控制，便于统计时延
            )
        return self._client

    # ------------------------------------------------------------ 主调用
    def analyze(
        self,
        image_path: str | Path,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.1,
    ) -> dict:
        """调用多模态模型，返回解析后的 dict。

        temperature 压到 0.1：上报文本要的是稳定复现，不是发挥。
        """
        if settings.is_mock:
            return self._mock_response(image_path)

        data_url = encode_image(image_path)
        messages = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": data_url}},
                    {"type": "text", "text": user_prompt},
                ],
            },
        ]

        last_err: Exception | None = None
        for attempt in range(MAX_RETRIES):
            try:
                # 混合推理模型默认开着思考：先吐上千 token 思维链再给 JSON，
                # 时延直接翻数倍、且全部计入输出费用。本任务不需要推理链，关掉。
                # enable_thinking 是 DashScope 私有参数，OpenAI 兼容协议下
                # 只能走 extra_body 透传；不开则连这个键都不传，模型用默认行为。
                extra: dict = {}
                if not settings.enable_thinking:
                    extra["extra_body"] = {"enable_thinking": False}

                resp = self.client.chat.completions.create(
                    model=settings.model,
                    messages=messages,
                    temperature=temperature,
                    response_format={"type": "json_object"},
                    **extra,
                )
                content = resp.choices[0].message.content or ""
                return _extract_json(content)

            except Exception as exc:  # noqa: BLE001 —— 需要兜住所有 SDK 异常做重试
                last_err = exc
                is_last = attempt == MAX_RETRIES - 1
                logger.warning(
                    "大模型调用失败（第 %d/%d 次）：%s", attempt + 1, MAX_RETRIES, exc
                )
                if is_last:
                    break
                # 指数退避 + 抖动，避免多客户端同时重试造成尖峰
                delay = RETRY_BACKOFF_BASE**attempt + random.uniform(0, 0.3)
                time.sleep(delay)

        raise LLMError(f"大模型调用失败（已重试 {MAX_RETRIES} 次）：{last_err}")

    # ------------------------------------------------------------ 离线样例
    def _mock_response(self, image_path: str | Path) -> dict:
        """无 API key 时的离线样例，用于流程联调与演示彩排。

        刻意保留轻微随机性：让"多次上报结果不完全一致"这件事在演示中被看到，
        避免临场换到真实 API 时行为突变。
        """
        time.sleep(0.6)  # 模拟网络往返，让前端 loading 态可见

        samples = [
            {
                "is_issue": True,
                "issues": [
                    {
                        "issue_id": "C02",
                        "issue_name": "井盖缺失、破损或移位",
                        "confidence": 0.93,
                        "severity": "high",
                        "reason": "路面可见窨井洞口外露、井盖缺失，洞口轮廓清晰，存在坠落风险。",
                    }
                ],
                "evidence": {
                    "facility_type": "井盖",
                    "facility_id": None,
                    "facility_id_visible": False,
                    "facility_status": "缺失",
                    "scene": "城市主干道人行道",
                    "location_hint": "岳麓大道",
                },
                "uncertainty": ["画面边缘略有遮挡，无法完全确认井盖是缺失还是被临时移开"],
                "overall_confidence": 0.91,
            },
            {
                "is_issue": True,
                "issues": [
                    {
                        "issue_id": "C01",
                        "issue_name": "路灯故障",
                        "confidence": 0.88,
                        "severity": "medium",
                        "reason": "路灯灯头可见，但光源未点亮且灯杆无明显外力损坏痕迹，疑为故障。",
                    }
                ],
                "evidence": {
                    "facility_type": "路灯",
                    "facility_id": "灯杆 0731-1024",
                    "facility_id_visible": True,
                    "facility_status": "失灵",
                    "scene": "城市道路人行道",
                    "location_hint": "",
                },
                "uncertainty": ["白天拍摄，无法完全排除该路段尚未到亮灯时间"],
                "overall_confidence": 0.82,
            },
            {
                "is_issue": True,
                "issues": [
                    {
                        "issue_id": "C04",
                        "issue_name": "道路障碍物占道",
                        "confidence": 0.85,
                        "severity": "high",
                        "reason": "车行道内有大型障碍物占据一条车道，阻碍车辆正常通行。",
                    }
                ],
                "evidence": {
                    "facility_type": "道路障碍物",
                    "facility_id": None,
                    "facility_id_visible": False,
                    "facility_status": "破损",
                    "scene": "城市主干道车行道",
                    "location_hint": "桐梓坡路",
                },
                "uncertainty": ["无法判断障碍物来源及是否属临时施工堆放"],
                "overall_confidence": 0.83,
            },
        ]

        sample = random.choice(samples)
        return {
            "is_issue": sample["is_issue"],
            "issues": sample["issues"],
            "basis": [],  # 由后端用知识库权威依据填充，见 pipeline
            "evidence": sample["evidence"],
            "report_text": "",  # 由后端模板渲染，见 pipeline
            "uncertainty": sample["uncertainty"] + ["【离线样例模式】当前未调用真实大模型 API"],
            "overall_confidence": sample["overall_confidence"],
            "_mock": True,
        }


_client: QwenVLClient | None = None


def get_client() -> QwenVLClient:
    global _client
    if _client is None:
        _client = QwenVLClient()
    return _client
