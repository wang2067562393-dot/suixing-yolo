"""全局配置。

所有可调参数集中在此，通过环境变量 / .env 覆盖，避免散落在业务代码里。
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# 项目根目录（app/ 的上一级）
ROOT = Path(__file__).resolve().parent.parent

load_dotenv(ROOT / ".env")


def _env(key: str, default: str) -> str:
    value = os.getenv(key)
    return default if value is None or value == "" else value


def _env_float(key: str, default: float) -> float:
    try:
        return float(_env(key, str(default)))
    except ValueError:
        return default


def _env_int(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except ValueError:
        return default


def _env_bool(key: str, default: bool) -> bool:
    value = _env(key, "").strip().lower()
    if not value:
        return default
    return value in ("1", "true", "yes", "on")


class Settings:
    """运行期配置。"""

    # --- 大模型 ---
    api_key: str = _env("DASHSCOPE_API_KEY", "")
    base_url: str = _env(
        "LLM_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"
    )
    model: str = _env("LLM_MODEL", "qwen3.7-flash")
    timeout: float = _env_float("LLM_TIMEOUT", 60.0)
    # 混合推理模型（qwen3.6/3.7 系列）默认先吐一大段思维链再给答案。
    # 实测 qwen3.6-flash 开着 thinking：中位 11.9s、最差 14.2s，输出 ~2000 token，
    # 远超端到端 ≤5s 的硬指标；关掉后输出降到 ~200 token，回到 2s 量级。
    # 本任务是"看图填结构化 JSON"，不需要推理链，故默认关闭。
    # 置 1 时不传该参数，交回模型自己的默认行为（换非 Qwen 后端时也走这条）。
    enable_thinking: bool = _env_bool("LLM_ENABLE_THINKING", False)

    # --- 运行模式 ---
    # mock: 不调真实 API，返回内置样例；live: 真实调用
    mode: str = _env("APP_MODE", "mock").lower()

    # --- 服务 ---
    host: str = _env("HOST", "0.0.0.0")
    port: int = int(_env("PORT", "8000"))

    # --- 逆地理编码（高德）---
    # 配了 key 才启用；没配则上报地点退化为经纬度，不影响其它功能
    amap_key: str = _env("AMAP_KEY", "")
    # 实测（长沙市区多个点位）：radius 会真的过滤 roadinters——
    # 200m 下常常返回空数组，500m 才给出最近路口（实测最近的一条在 331m 处）。
    # 所以默认取 500，与 MAX_INTERSECTION_DISTANCE 对齐：搜索范围多大，
    # 就允许多远的距离，不会出现"搜到了却被距离上限丢掉"的矛盾。
    geocode_radius: int = _env_int("GEOCODE_RADIUS", 500)
    # 超时刻意压得比 LLM_TIMEOUT 短得多：地理编码是锦上添花，不能拖垮
    # 端到端 ≤5s 的指标。高德 regeo 通常 100~300ms 返回，1.5s 已经很宽松，
    # 而最坏情况（服务不可达）也只吃掉 1.5s，加上 LLM 仍在预算内。
    geocode_timeout: float = _env_float("GEOCODE_TIMEOUT", 1.5)
    _geocode_disabled: bool = _env_bool("GEOCODE_DISABLED", False)

    # --- 本地 YOLO 检测器（混合架构快路径）---
    # 有训练好的道路权重才启用；权重缺失时自动回退纯 VLM，不报错。
    yolo_enabled: bool = _env_bool("YOLO_ENABLED", True)
    yolo_weights: Path = ROOT / _env("YOLO_WEIGHTS", "./models/road_best.pt").lstrip("./")
    # 检出阈值：低于此值的框直接丢弃（NMS 后处理）
    yolo_conf: float = _env_float("YOLO_CONF", 0.25)
    # 快路径阈值：最佳问题检测 ≥ 此值才跳过 VLM。与受理端「置信度<0.5退回」对齐，
    # 保证快路径产出的上报单不会因置信度不足被退回。
    yolo_fast_conf: float = _env_float("YOLO_FAST_CONF", 0.5)
    yolo_imgsz: int = _env_int("YOLO_IMGSZ", 640)
    yolo_device: str = _env("YOLO_DEVICE", "cpu")

    # --- 市政维修受理端 ---
    accept_auto_rate: float = _env_float("ACCEPT_AUTO_RATE", 0.8)
    # 独立受理服务地址；不可达时自动降级为本地受理规则
    accept_platform_url: str = _env("ACCEPT_PLATFORM_URL", "http://127.0.0.1:9000")
    # 对接真实市政维修/数字城管网关的鉴权 Token（标准形态：请求头 Authorization）。
    # 留空则不带该头，仅用于演示与本地模拟受理端。
    municipal_token: str = _env("MUNICIPAL_TOKEN", "")

    # --- 数据 ---
    data_dir: Path = ROOT / _env("DATA_DIR", "./data").lstrip("./")
    upload_dir: Path = ROOT / _env("UPLOAD_DIR", "./data/uploads").lstrip("./")
    db_path: Path = ROOT / _env("DB_PATH", "./data/reports.json").lstrip("./")
    issues_path: Path = ROOT / "data" / "issues.json"

    # --- HTTPS（手机「自动定位」演示用）---
    # 手机浏览器只在安全上下文（https 或 localhost）里给定位，
    # 所以走 http://局域网IP 时 navigator.geolocation 会被直接拒绝。
    # 用 python start_all.py --https 起服务，证书由 tools/make_cert.py 生成。
    cert_file: Path = ROOT / "certs" / "dev.crt"
    key_file: Path = ROOT / "certs" / "dev.key"
    # 由 run.py / start_all.py 的 --https 通过环境变量置位。
    # 走环境变量而不是直接改 settings：Windows 下 multiprocessing 用 spawn
    # 起全新解释器，父进程里的对象改动传不到子进程，只有环境变量会继承。
    https_enabled: bool = _env_bool("HTTPS_ENABLED", False)

    @property
    def scheme(self) -> str:
        """对外访问协议。手机「自动定位」要求 https，见上面 cert_file 的说明。"""
        return "https" if self.https_enabled else "http"

    @property
    def is_mock(self) -> bool:
        """是否需要使用离线样例数据。"""
        return self.mode == "mock" or not self.api_key

    @property
    def mode_label(self) -> str:
        if self.mode == "mock":
            return "mock(已配置为离线样例模式)"
        if not self.api_key:
            return "mock(未配置 DASHSCOPE_API_KEY，自动降级)"
        return f"live({self.model})"

    @property
    def geocode_enabled(self) -> bool:
        """逆地理编码是否可用。没有 key 就自动关闭，不报错。"""
        return bool(self.amap_key) and not self._geocode_disabled

    @property
    def geocode_label(self) -> str:
        if self._geocode_disabled:
            return "关闭(已显式禁用)"
        if not self.amap_key:
            if self.is_mock:
                return "mock(内置模拟路口，仅演示用)"
            return "关闭(未配置 AMAP_KEY，地点退化为经纬度)"
        return f"高德(搜索半径 {self.geocode_radius}m)"


settings = Settings()


def ensure_dirs() -> None:
    """确保运行期需要的目录存在。"""
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
