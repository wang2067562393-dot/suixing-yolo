"""逆地理编码：经纬度 → 结构化地址 + 最近路口。

为什么放在后端而不是小程序里：
1. **key 不能进小程序包**。小程序代码可被反编译，地图 key 泄露后配额会被刷光，
   而高德 Web 服务 key 无法在小程序端做安全校验。
2. **不受小程序域名白名单约束**。restapi.amap.com 未备案时，小程序真机
   直接请求会被拦截，必须配服务器域名；走后端则完全没有这个问题。
3. **能缓存**。骑行中连续取证常在同一位置，缓存能省下配额和一次网络往返。

坐标系：高德用 GCJ-02。wx.getLocation(type='gcj02') 正好一致，不需要转换；
但浏览器 navigator.geolocation 返回 WGS-84，直接送进高德会有几百米偏移，
所以这里提供 wgs84_to_gcj02 做转换。

降级原则：**地理编码失败绝不能中断上报流程**。所有异常都吞掉返回 None，
地址退化为纯经纬度——上报照样能提交，只是地点描述不够精确。
"""

from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass, field

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

AMAP_REGEO_URL = "https://restapi.amap.com/v3/geocode/regeo"

# 超过这个距离就不认为算"在路口附近"，直接丢弃、不写进上报文本。
# 说"在XX路口附近"却实际隔着一公里，比不写地点更糟——
# 那是在给受理方提供一个错误的位置锚点。
# 取值与 GEOCODE_RADIUS 的默认值一致（见 config.py 里的实测说明）。
MAX_INTERSECTION_DISTANCE = 500.0


# ==========================================================================
# 坐标系转换：WGS-84 → GCJ-02
# ==========================================================================
# 这是公开的偏移算法，各家实现一致，精度约 1~2 米——对"最近是哪个路口"
# 这个用途足够了。注意它是**近似算法**，不能用于测绘级场景。
_GCJ_A = 6378245.0
_GCJ_EE = 0.00669342162296594323


def _out_of_china(lng: float, lat: float) -> bool:
    """境外坐标不做偏移（GCJ-02 只在中国大陆生效）。"""
    return not (73.66 < lng < 135.05 and 3.86 < lat < 53.55)


def _transform_lat(lng: float, lat: float) -> float:
    ret = (
        -100.0
        + 2.0 * lng
        + 3.0 * lat
        + 0.2 * lat * lat
        + 0.1 * lng * lat
        + 0.2 * math.sqrt(abs(lng))
    )
    ret += (20.0 * math.sin(6.0 * lng * math.pi) + 20.0 * math.sin(2.0 * lng * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(lat * math.pi) + 40.0 * math.sin(lat / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(lat / 12.0 * math.pi) + 320.0 * math.sin(lat * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _transform_lng(lng: float, lat: float) -> float:
    ret = (
        300.0
        + lng
        + 2.0 * lat
        + 0.1 * lng * lng
        + 0.1 * lng * lat
        + 0.1 * math.sqrt(abs(lng))
    )
    ret += (20.0 * math.sin(6.0 * lng * math.pi) + 20.0 * math.sin(2.0 * lng * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(lng * math.pi) + 40.0 * math.sin(lng / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(lng / 12.0 * math.pi) + 300.0 * math.sin(lng / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def wgs84_to_gcj02(lng: float, lat: float) -> tuple[float, float]:
    """WGS-84 → GCJ-02（火星坐标）。返回 (lng, lat)。"""
    if _out_of_china(lng, lat):
        return lng, lat

    dlat = _transform_lat(lng - 105.0, lat - 35.0)
    dlng = _transform_lng(lng - 105.0, lat - 35.0)

    radlat = lat / 180.0 * math.pi
    magic = math.sin(radlat)
    magic = 1 - _GCJ_EE * magic * magic
    sqrtmagic = math.sqrt(magic)

    dlat = (dlat * 180.0) / ((_GCJ_A * (1 - _GCJ_EE)) / (magic * sqrtmagic) * math.pi)
    dlng = (dlng * 180.0) / (_GCJ_A / sqrtmagic * math.cos(radlat) * math.pi)

    return lng + dlng, lat + dlat


def normalize_coords(lng: float, lat: float, coord: str) -> tuple[float, float]:
    """按客户端声明的坐标系归一化到 GCJ-02。"""
    if (coord or "").strip().lower() in ("wgs84", "wgs-84", "gps"):
        return wgs84_to_gcj02(lng, lat)
    # gcj02 / amap / 未知：按已经是高德坐标处理
    return lng, lat


# ==========================================================================
# 结果模型
# ==========================================================================
@dataclass
class GeoResult:
    """逆地理编码结果。"""

    formatted_address: str = ""
    province: str = ""
    city: str = ""
    district: str = ""
    township: str = ""
    street: str = ""
    street_number: str = ""

    nearest_road: str = ""
    road_distance: float | None = None

    nearest_intersection: str = ""
    intersection_distance: float | None = None
    intersection_names: tuple[str, str] = ("", "")

    raw_roadinters: list[dict] = field(default_factory=list)
    source: str = "amap"

    @property
    def display_address(self) -> str:
        """尽量完整的地址：formatted_address 通常已含省市区街道。"""
        if self.formatted_address:
            return self.formatted_address

        parts = [self.province, self.city, self.district, self.township, self.street]
        parts = [p for p in parts if p and p != "[]"]
        # 省直辖县级市会出现 province==city 的重复，去掉一个
        if len(parts) >= 2 and parts[0] == parts[1]:
            parts.pop(1)
        base = "".join(parts)
        if base and self.street_number:
            base += self.street_number
        return base


# ==========================================================================
# 缓存
# ==========================================================================
class _TTLCache:
    """带过期的极简缓存。

    坐标按 4 位小数（约 11 米）取整后再做 key——11 米内的位置对
    "最近是哪个路口"没有影响，但能把骑行中连续取证的命中率提得很高。
    """

    def __init__(self, ttl: float = 300.0, maxsize: int = 256) -> None:
        self.ttl = ttl
        self.maxsize = maxsize
        self._data: dict[str, tuple[float, GeoResult | None]] = {}
        self._lock = threading.RLock()

    def get(self, key: str) -> tuple[bool, GeoResult | None]:
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return False, None
            ts, value = item
            if time.time() - ts > self.ttl:
                self._data.pop(key, None)
                return False, None
            return True, value

    def put(self, key: str, value: GeoResult | None) -> None:
        with self._lock:
            if len(self._data) >= self.maxsize:
                oldest = min(self._data.items(), key=lambda kv: kv[1][0])[0]
                self._data.pop(oldest, None)
            self._data[key] = (time.time(), value)


_cache = _TTLCache()
_warned_no_key = False


# ==========================================================================
# 高德客户端
# ==========================================================================
def _as_list(value) -> list:
    """高德的数组字段在无结果时可能是 []、"" 或缺失，统一成 list。"""
    if isinstance(value, list):
        return [v for v in value if isinstance(v, dict)]
    return []


def _to_float(value) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    # 高德无数据时会给 "[]" 这类占位
    return f if f >= 0 else None


def _parse_regeo(regeocode: dict) -> GeoResult:
    """解析高德 regeocode 对象。"""
    addr = regeocode.get("addressComponent") or {}
    if not isinstance(addr, dict):
        addr = {}

    street_number = addr.get("streetNumber") or {}
    if not isinstance(street_number, dict):
        street_number = {}

    result = GeoResult(
        formatted_address=str(regeocode.get("formatted_address") or "").strip(),
        province=str(addr.get("province") or "").strip(),
        city=str(addr.get("city") or "").strip(),
        district=str(addr.get("district") or "").strip(),
        township=str(addr.get("township") or "").strip(),
        street=str(street_number.get("street") or "").strip(),
        street_number=str(street_number.get("number") or "").strip(),
    )

    # ---- 最近道路 ----
    roads = _as_list(regeocode.get("roads"))
    if roads:
        def road_key(r: dict) -> float:
            return _to_float(r.get("distance")) or float("inf")

        nearest = min(roads, key=road_key)
        result.nearest_road = str(nearest.get("name") or "").strip()
        result.road_distance = _to_float(nearest.get("distance"))

    # ---- 最近路口 ----
    inters = _as_list(regeocode.get("roadinters"))
    candidates: list[tuple[float, dict]] = []
    for item in inters:
        dist = _to_float(item.get("distance"))
        first = str(item.get("first_name") or "").strip()
        second = str(item.get("second_name") or "").strip()
        # 缺一条路名 / 两条路同名（高德偶尔返回"岳麓大道与岳麓大道"）都不是有效路口
        if dist is None or not first or not second or first == second:
            continue
        if dist > MAX_INTERSECTION_DISTANCE:
            continue
        candidates.append((dist, item))

    if candidates:
        candidates.sort(key=lambda x: x[0])
        dist, best = candidates[0]
        first = str(best.get("first_name") or "").strip()
        second = str(best.get("second_name") or "").strip()
        result.intersection_names = (first, second)
        result.nearest_intersection = f"{first}与{second}交叉口"
        result.intersection_distance = dist
        result.raw_roadinters = [
            {
                "name": f"{str(i.get('first_name') or '').strip()}与{str(i.get('second_name') or '').strip()}交叉口",
                "distance": d,
            }
            for d, i in candidates[:5]
        ]

    return result


def _mock_result(lng: float, lat: float) -> GeoResult:
    """离线样例：让没有 key 时也能看到"自动识别路口"这个功能在跑。

    地址一律带【模拟】前缀——伪造的地点写进上报文本比没有地点更糟糕，
    必须让人一眼看出这不是真实定位结果。
    """
    return GeoResult(
        formatted_address=f"【模拟】长沙市岳麓区岳麓大道（{lng:.4f},{lat:.4f}）",
        province="湖南省",
        city="长沙市",
        district="岳麓区",
        township="麓谷街道",
        street="岳麓大道",
        nearest_road="岳麓大道",
        road_distance=12.0,
        nearest_intersection="岳麓大道与麓谷大道交叉口",
        intersection_distance=38.0,
        intersection_names=("岳麓大道", "麓谷大道"),
        raw_roadinters=[
            {"name": "岳麓大道与麓谷大道交叉口", "distance": 38.0},
            {"name": "岳麓大道与桐梓坡路交叉口", "distance": 210.0},
        ],
        source="mock",
    )


def reverse_geocode(
    latitude: float,
    longitude: float,
    *,
    coord: str = "gcj02",
    radius: int | None = None,
) -> GeoResult | None:
    """经纬度 → 地址 + 最近路口。

    任何失败都返回 None，绝不抛异常——调用方不需要写 try/except。

    :param coord: 客户端坐标系，"gcj02"（微信小程序）或 "wgs84"（浏览器 GPS）
    :param radius: 路口搜索半径（米），默认取配置值
    """
    global _warned_no_key

    if latitude is None or longitude is None:
        return None
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        logger.warning("坐标超出合法范围，跳过逆地理编码：(%s, %s)", latitude, longitude)
        return None

    lng, lat = normalize_coords(longitude, latitude, coord)

    if not settings.geocode_enabled:
        if settings.is_mock:
            return _mock_result(lng, lat)
        if not _warned_no_key:
            logger.info(
                "未配置 AMAP_KEY，逆地理编码已禁用，上报地点将退化为经纬度。"
                "如需自动识别路口，请在 .env 中设置 AMAP_KEY"
            )
            _warned_no_key = True
        return None

    cache_key = f"{lng:.4f},{lat:.4f}"
    hit, cached = _cache.get(cache_key)
    if hit:
        return cached

    params = {
        "key": settings.amap_key,
        "location": f"{lng:.6f},{lat:.6f}",
        "extensions": "all",  # 只有 all 才返回 roads / roadinters
        "roadlevel": 0,  # 0 = 返回全部等级道路，1 只返回主干道
        "radius": radius or settings.geocode_radius,
        "output": "JSON",
    }

    try:
        # trust_env=False：本地/内网请求不该走系统代理
        resp = httpx.get(
            AMAP_REGEO_URL,
            params=params,
            timeout=settings.geocode_timeout,
            trust_env=False,
        )
        resp.raise_for_status()
        data = resp.json()
    except httpx.HTTPError as exc:
        logger.warning("逆地理编码请求失败（不影响上报流程）：%s", exc)
        _cache.put(cache_key, None)
        return None
    except ValueError as exc:
        logger.warning("逆地理编码返回非 JSON（不影响上报流程）：%s", exc)
        _cache.put(cache_key, None)
        return None

    if str(data.get("status")) != "1":
        logger.warning(
            "逆地理编码返回失败：info=%s infocode=%s",
            data.get("info"),
            data.get("infocode"),
        )
        _cache.put(cache_key, None)
        return None

    regeocode = data.get("regeocode")
    # 无匹配结果时高德返回 []，不是 dict
    if not isinstance(regeocode, dict):
        _cache.put(cache_key, None)
        return None

    result = _parse_regeo(regeocode)
    _cache.put(cache_key, result)
    return result


def reset_cache() -> None:
    """清空缓存（测试用）。"""
    global _warned_no_key
    _cache._data.clear()
    _warned_no_key = False
