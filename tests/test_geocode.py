"""逆地理编码测试。

重点不在"能不能查到地址"，而在**查不到的时候会不会把上报流程带崩**。
所以这里大量篇幅在测降级路径：非法坐标、空结果、网络超时、
高德返回半截字段——每一条都必须安静地退化成"没有地址"，而不是抛异常。
"""

from __future__ import annotations

import httpx
import pytest

from app import geocode
from app.config import settings
from app.geocode import (
    GeoResult,
    _parse_regeo,
    normalize_coords,
    reverse_geocode,
    wgs84_to_gcj02,
)
from app.models import GeoLocation


@pytest.fixture(autouse=True)
def _clear_geocode_cache():
    """每次测试前清缓存，否则上一个用例的结果会串味。"""
    geocode.reset_cache()
    yield
    geocode.reset_cache()


class TestSuiteIsHermetic:
    def test_no_real_amap_key_is_loaded(self):
        """测试绝不能用开发机 .env 里的真实 key。

        这条守的是"测试会不会偷偷联网"——一旦失效，
        整个测试套件就会变慢、变不稳定，并且每次跑都烧真实配额，
        而失败信息只会显示成某条无关用例的断言错误。
        """
        assert settings.amap_key == "", (
            "测试环境加载到了真实的 AMAP_KEY。"
            "检查 tests/conftest.py 是否在导入 app 之前把 AMAP_KEY 置空。"
        )
        assert settings.geocode_enabled is False


@pytest.fixture
def live_geocode(monkeypatch):
    """伪装成"配了 AMAP_KEY 的线上模式"，让代码走真实解析分支（但网络仍是假的）。"""
    monkeypatch.setattr(settings, "amap_key", "fake-amap-key-for-test")
    monkeypatch.setattr(settings, "_geocode_disabled", False)
    return settings


@pytest.fixture
def non_mock(monkeypatch):
    """真正脱离 mock：LLM 与地理编码都按线上模式走。

    注意 is_mock 的定义是「APP_MODE=mock **或** 没配 DASHSCOPE_API_KEY」，
    所以只改 mode 是不够的——没有 key 时仍然是 mock，
    地理编码会跟着返回样例数据（这是刻意的：离线演示要整体一致）。
    """
    monkeypatch.setattr(settings, "mode", "live")
    monkeypatch.setattr(settings, "api_key", "fake-dashscope-key-for-test")
    return settings


def _fake_response(payload: dict, status_code: int = 200):
    """构造一个 httpx.Response 的替身。"""

    def _get(url, params=None, **kwargs):
        return httpx.Response(
            status_code=status_code,
            json=payload,
            request=httpx.Request("GET", url, params=params),
        )

    return _get


# ==========================================================================
# 坐标系转换
# ==========================================================================
class TestCoordTransform:
    def test_gcj02_offset_is_in_expected_range(self):
        """长沙市区 WGS-84 → GCJ-02 的偏移应在 300~800 米量级。

        这个断言的作用不是"验证算法正确"（算法是公开的固定公式），
        而是**守住"转换确实发生了"**——如果哪天有人误把这个调用删掉，
        偏移会变成 0，测试立刻失败。
        """
        lng, lat = wgs84_to_gcj02(112.9388, 28.2282)
        assert lng != 112.9388 and lat != 28.2282

        # 粗略换算成米（长沙纬度上 1° 经度 ≈ 97.5km，1° 纬度 ≈ 110.9km）
        dx = (lng - 112.9388) * 97500
        dy = (lat - 28.2282) * 110900
        dist = (dx * dx + dy * dy) ** 0.5
        assert 100 < dist < 1000, f"偏移 {dist:.0f} 米，不像真实的 GCJ-02 偏移"

    def test_overseas_coords_untouched(self):
        """境外不做偏移——GCJ-02 只在中国大陆生效。"""
        assert wgs84_to_gcj02(139.6917, 35.6895) == (139.6917, 35.6895)

    def test_normalize_coords_respects_declared_system(self):
        wgs = normalize_coords(112.9388, 28.2282, "wgs84")
        assert wgs != (112.9388, 28.2282)

        # 小程序 wx.getLocation(type='gcj02') 给的本就是高德坐标，不该再转一次
        gcj = normalize_coords(112.9388, 28.2282, "gcj02")
        assert gcj == (112.9388, 28.2282)

        # 缺省与未知取值都按已是高德坐标处理
        assert normalize_coords(112.9388, 28.2282, "") == (112.9388, 28.2282)
        assert normalize_coords(112.9388, 28.2282, None) == (112.9388, 28.2282)


# ==========================================================================
# 高德返回解析
# ==========================================================================
class TestParseRegeo:
    def test_picks_nearest_valid_intersection(self):
        """最近路口要按距离取，且跳过无效条目。"""
        result = _parse_regeo(
            {
                "formatted_address": "湖南省长沙市岳麓区岳麓大道",
                "addressComponent": {
                    "province": "湖南省",
                    "city": "长沙市",
                    "district": "岳麓区",
                },
                "roads": [{"name": "岳麓大道", "distance": "12.3"}],
                "roadinters": [
                    {"distance": "210.5", "first_name": "岳麓大道", "second_name": "桐梓坡路"},
                    {"distance": "38.2", "first_name": "岳麓大道", "second_name": "麓谷大道"},
                ],
            }
        )
        assert result.nearest_intersection == "岳麓大道与麓谷大道交叉口"
        assert result.intersection_distance == 38.2
        assert result.nearest_road == "岳麓大道"
        assert result.road_distance == 12.3

    def test_skips_same_name_and_blank_intersections(self):
        """两条路同名 / 缺路名的条目不是有效路口。

        "岳麓大道与岳麓大道交叉口"这种读起来就是 bug，宁可显示"无路口"。
        """
        result = _parse_regeo(
            {
                "formatted_address": "某地",
                "roadinters": [
                    {"distance": "10", "first_name": "岳麓大道", "second_name": "岳麓大道"},
                    {"distance": "20", "first_name": "", "second_name": "麓谷大道"},
                    {"distance": "30", "first_name": "岳麓大道", "second_name": ""},
                ],
            }
        )
        assert result.nearest_intersection == ""

    def test_skips_intersection_beyond_max_distance(self):
        """太远的路口不算"最近路口"，否则会写出误导性的地点。"""
        result = _parse_regeo(
            {
                "formatted_address": "某地",
                "roadinters": [
                    {
                        "distance": str(geocode.MAX_INTERSECTION_DISTANCE + 100),
                        "first_name": "很远路",
                        "second_name": "更远路",
                    }
                ],
            }
        )
        assert result.nearest_intersection == ""

    def test_tolerates_empty_and_malformed_fields(self):
        """高德在无数据时可能给 []、"" 或直接缺字段，都不能崩。"""
        for payload in (
            {"formatted_address": "某地", "roadinters": [], "roads": ""},
            {"formatted_address": "某地", "roadinters": "", "roads": []},
            {"formatted_address": "某地"},
            {"formatted_address": "某地", "roadinters": "[]", "roads": None},
            {"formatted_address": "某地", "addressComponent": []},
        ):
            result = _parse_regeo(payload)
            assert isinstance(result, GeoResult)
            assert result.nearest_intersection == ""

    def test_falls_back_to_address_parts_without_formatted_address(self):
        result = _parse_regeo(
            {
                "addressComponent": {
                    "province": "湖南省",
                    "city": "长沙市",
                    "district": "岳麓区",
                    "township": "麓谷街道",
                    "streetNumber": {"street": "岳麓大道", "number": "123号"},
                }
            }
        )
        assert result.formatted_address == ""
        assert result.display_address == "湖南省长沙市岳麓区麓谷街道岳麓大道123号"


# ==========================================================================
# 降级路径 —— 这一组是重点
# ==========================================================================
# 真实抓包：2026-09 对高德 restapi 实际请求 112.887,28.226（长沙岳麓西大道）
# 返回的 roadinters[0] 原样照抄。
#
# 之所以单独立一条：上面那些 fixture 的字段名是我照着文档假想出来的，
# 而这条是**真的从高德返回里复制出来的**。字段名一旦对不上，
# 解析会静默返回空值而不是报错，必须有真实样本兜住。
REAL_AMAP_ROADINTER = {
    "second_name": "永信路",
    "first_id": "0731H49F0460394082",
    "second_id": "0731H49F046040682853",
    "location": "112.886739,28.225848",
    "distance": "30.5965",
    "first_name": "岳麓西大道辅路",
    "direction": "东北",
}

REAL_AMAP_REGEOCODE = {
    "formatted_address": "湖南省长沙市岳麓区天顶街道岳麓西大道辅路中国五矿长远",
    "addressComponent": {
        "province": "湖南省",
        "city": "长沙市",
        "district": "岳麓区",
        "township": "天顶街道",
        "streetNumber": {"street": "岳麓西大道辅路", "number": ""},
    },
    "roads": [
        {"id": "0731H49F0460394073", "name": "岳麓西大道辅路", "distance": "11.8", "direction": "东北"}
    ],
    "roadinters": [REAL_AMAP_ROADINTER],
}


class TestRealAmapPayload:
    """用真实抓包验证解析——挡住"字段名和文档对不上"这类静默失效。"""

    def test_parses_real_roadinter(self):
        result = _parse_regeo(REAL_AMAP_REGEOCODE)
        assert result.nearest_intersection == "岳麓西大道辅路与永信路交叉口"
        assert result.intersection_distance == pytest.approx(30.5965)
        assert result.nearest_road == "岳麓西大道辅路"
        assert result.road_distance == pytest.approx(11.8)
        assert result.display_address == "湖南省长沙市岳麓区天顶街道岳麓西大道辅路中国五矿长远"

    def test_real_payload_flows_into_report_text(self):
        loc = GeoLocation(latitude=28.226, longitude=112.887)
        loc.apply_geocode(_parse_regeo(REAL_AMAP_REGEOCODE))
        # 30.6 米 < 50 米，不写具体米数
        assert loc.display() == "长沙市岳麓区岳麓西大道辅路与永信路交叉口附近"

    def test_empty_roadinters_is_a_list_not_a_string(self):
        """实测：无路口时高德返回 `[]`（列表），不是 `""`。

        两种都做了兼容，但这条把"真实是哪种"钉住，
        免得改解析时只测了自己假想的那一种。
        """
        result = _parse_regeo(
            {"formatted_address": "某地", "roadinters": [], "roads": []}
        )
        assert result.nearest_intersection == ""
        assert result.raw_roadinters == []


class TestGracefulDegradation:
    def test_invalid_coords_return_none(self, live_geocode):
        assert reverse_geocode(999, 112.9) is None
        assert reverse_geocode(28.2, 999) is None

    def test_missing_coords_return_none(self, live_geocode):
        assert reverse_geocode(None, None) is None

    def test_network_error_returns_none(self, live_geocode, monkeypatch):
        """高德不可达时返回 None，不抛异常。"""

        def _boom(*args, **kwargs):
            raise httpx.ConnectError("connection refused")

        monkeypatch.setattr(geocode.httpx, "get", _boom)
        assert reverse_geocode(28.2282, 112.9388) is None

    def test_timeout_returns_none(self, live_geocode, monkeypatch):
        def _timeout(*args, **kwargs):
            raise httpx.ReadTimeout("timed out")

        monkeypatch.setattr(geocode.httpx, "get", _timeout)
        assert reverse_geocode(28.2282, 112.9388) is None

    def test_http_error_status_returns_none(self, live_geocode, monkeypatch):
        monkeypatch.setattr(
            geocode.httpx, "get", _fake_response({"status": "0"}, status_code=500)
        )
        assert reverse_geocode(28.2282, 112.9388) is None

    def test_non_json_body_returns_none(self, live_geocode, monkeypatch):
        def _not_json(url, params=None, **kwargs):
            return httpx.Response(
                status_code=200,
                text="<html>502 Bad Gateway</html>",
                request=httpx.Request("GET", url),
            )

        monkeypatch.setattr(geocode.httpx, "get", _not_json)
        assert reverse_geocode(28.2282, 112.9388) is None

    def test_amap_status_zero_returns_none(self, live_geocode, monkeypatch):
        """高德用 status=0 + infocode 表达业务失败（如配额用尽）。"""
        monkeypatch.setattr(
            geocode.httpx,
            "get",
            _fake_response({"status": "0", "info": "DAILY_QUERY_OVER_LIMIT", "infocode": "10003"}),
        )
        assert reverse_geocode(28.2282, 112.9388) is None

    def test_empty_regeocode_returns_none(self, live_geocode, monkeypatch):
        """无匹配结果时高德返回 regeocode: []，不是 dict。"""
        monkeypatch.setattr(
            geocode.httpx, "get", _fake_response({"status": "1", "info": "OK", "regeocode": []})
        )
        assert reverse_geocode(28.2282, 112.9388) is None

    def test_no_key_disables_when_not_mock(self, non_mock, monkeypatch):
        """线上模式但没配 AMAP_KEY → 返回 None，不发起请求。

        这是最常见的部署状态：接了真实大模型，但没申请地图 key。
        此时地点退化成经纬度，其它一切照常。
        """
        monkeypatch.setattr(settings, "amap_key", "")
        monkeypatch.setattr(settings, "_geocode_disabled", False)
        assert reverse_geocode(28.2282, 112.9388) is None

    def test_explicitly_disabled(self, live_geocode, non_mock, monkeypatch):
        monkeypatch.setattr(settings, "_geocode_disabled", True)
        assert reverse_geocode(28.2282, 112.9388) is None


# ==========================================================================
# 正常路径
# ==========================================================================
class TestReverseGeocode:
    PAYLOAD = {
        "status": "1",
        "info": "OK",
        "infocode": "10000",
        "regeocode": {
            "formatted_address": "湖南省长沙市岳麓区麓谷街道岳麓大道",
            "addressComponent": {
                "province": "湖南省",
                "city": "长沙市",
                "district": "岳麓区",
                "township": "麓谷街道",
            },
            "roads": [{"name": "岳麓大道", "distance": "12.3"}],
            "roadinters": [
                {"distance": "38.2", "first_name": "岳麓大道", "second_name": "麓谷大道"}
            ],
        },
    }

    def test_request_uses_extensions_all(self, live_geocode, monkeypatch):
        """回归防线：extensions 必须是 all。

        默认的 base 不返回 roads / roadinters，整个"识别最近路口"的功能
        会静默失效——结果里一个路口都没有，但代码不报任何错。
        这个断言就是用来挡住这种静默退化的。
        """
        captured = {}

        def _capture(url, params=None, **kwargs):
            captured.update(params or {})
            return httpx.Response(
                status_code=200, json=self.PAYLOAD, request=httpx.Request("GET", url)
            )

        monkeypatch.setattr(geocode.httpx, "get", _capture)
        reverse_geocode(28.2282, 112.9388)

        assert captured["extensions"] == "all"
        assert captured["roadlevel"] == 0
        assert captured["location"] == "112.938800,28.228200"
        assert captured["key"] == "fake-amap-key-for-test"

    def test_parses_full_result(self, live_geocode, monkeypatch):
        monkeypatch.setattr(geocode.httpx, "get", _fake_response(self.PAYLOAD))
        result = reverse_geocode(28.2282, 112.9388)

        assert result is not None
        assert result.nearest_intersection == "岳麓大道与麓谷大道交叉口"
        assert result.formatted_address == "湖南省长沙市岳麓区麓谷街道岳麓大道"
        assert result.source == "amap"

    def test_cache_avoids_second_request(self, live_geocode, monkeypatch):
        """同一位置第二次查询应命中缓存，不再打高德——省配额也省时延。"""
        calls = {"n": 0}

        def _counting(url, params=None, **kwargs):
            calls["n"] += 1
            return httpx.Response(
                status_code=200, json=self.PAYLOAD, request=httpx.Request("GET", url)
            )

        monkeypatch.setattr(geocode.httpx, "get", _counting)

        first = reverse_geocode(28.2282, 112.9388)
        second = reverse_geocode(28.2282, 112.9388)

        assert calls["n"] == 1
        assert first is second

    def test_nearby_coords_share_cache_entry(self, live_geocode, monkeypatch):
        """11 米内的坐标视为同一位置——沿路连续上报不必反复查询。"""
        calls = {"n": 0}

        def _counting(url, params=None, **kwargs):
            calls["n"] += 1
            return httpx.Response(
                status_code=200, json=self.PAYLOAD, request=httpx.Request("GET", url)
            )

        monkeypatch.setattr(geocode.httpx, "get", _counting)

        reverse_geocode(28.22820, 112.93880)
        reverse_geocode(28.22823, 112.93882)  # 差约 4 米

        assert calls["n"] == 1

    def test_wgs84_coords_are_converted_before_request(self, live_geocode, monkeypatch):
        """声明 wgs84 时，发给高德的必须是转换后的坐标。"""
        captured = {}

        def _capture(url, params=None, **kwargs):
            captured.update(params or {})
            return httpx.Response(
                status_code=200, json=self.PAYLOAD, request=httpx.Request("GET", url)
            )

        monkeypatch.setattr(geocode.httpx, "get", _capture)
        reverse_geocode(28.2282, 112.9388, coord="wgs84")

        assert captured["location"] != "112.938800,28.228200"

    def test_mock_mode_returns_clearly_labelled_sample(self, monkeypatch):
        """mock 模式的样例地址必须带【模拟】前缀。

        伪造的地点被写进上报文本，比"没有地点"严重得多——
        必须让人一眼看出来这不是真实定位。
        """
        monkeypatch.setattr(settings, "amap_key", "")
        monkeypatch.setattr(settings, "mode", "mock")

        result = reverse_geocode(28.2282, 112.9388)
        assert result is not None
        assert result.source == "mock"
        assert "【模拟】" in result.display_address


# ==========================================================================
# GeoLocation 集成
# ==========================================================================
class TestGeoLocationDisplay:
    def _loc_with(self, **kwargs) -> GeoLocation:
        loc = GeoLocation(latitude=28.2282, longitude=112.9388)
        loc.apply_geocode(_parse_regeo(kwargs))
        return loc

    def test_intersection_wins_over_geocoded_address(self):
        """地址是机器填的时，路口更精确，应该用它。"""
        loc = self._loc_with(
            formatted_address="湖南省长沙市岳麓区岳麓大道",
            addressComponent={"city": "长沙市", "district": "岳麓区"},
            roadinters=[{"distance": "38.2", "first_name": "岳麓大道", "second_name": "麓谷大道"}],
        )
        assert loc.display() == "长沙市岳麓区岳麓大道与麓谷大道交叉口附近"

    def test_user_address_is_preserved_and_intersection_appended(self):
        """人填的地址优先，路口退居补充——用户写"小区北门"是有原因的。"""
        loc = GeoLocation(
            latitude=28.2282,
            longitude=112.9388,
            address="岳麓小区北门",
            address_source="user",
        )
        loc.apply_geocode(
            _parse_regeo(
                {
                    "formatted_address": "湖南省长沙市岳麓区岳麓大道",
                    "addressComponent": {"city": "长沙市", "district": "岳麓区"},
                    "roadinters": [
                        {"distance": "38.2", "first_name": "岳麓大道", "second_name": "麓谷大道"}
                    ],
                }
            )
        )
        assert loc.address == "岳麓小区北门"
        assert loc.display() == "岳麓小区北门（岳麓大道与麓谷大道交叉口附近）"

    def test_far_intersection_includes_distance(self):
        loc = self._loc_with(
            formatted_address="长沙市岳麓区岳麓大道",
            addressComponent={"city": "长沙市", "district": "岳麓区"},
            roadinters=[{"distance": "320", "first_name": "岳麓大道", "second_name": "枫林路"}],
        )
        assert "约320米" in loc.display()

    def test_near_intersection_omits_distance(self):
        """50 米以内说"附近"就够了，写上具体米数反而啰嗦。"""
        loc = self._loc_with(
            formatted_address="长沙市岳麓区岳麓大道",
            addressComponent={"city": "长沙市", "district": "岳麓区"},
            roadinters=[{"distance": "38.2", "first_name": "岳麓大道", "second_name": "麓谷大道"}],
        )
        assert "米" not in loc.display()

    def test_directly_administered_city_does_not_duplicate(self):
        """直辖市的 province/city/district 组合不能出现"北京市北京市"这类重复。"""
        loc = GeoLocation(city="北京市", district="朝阳区")
        assert loc.admin_area == "北京市朝阳区"

    def test_falls_back_to_coords_without_any_address(self):
        loc = GeoLocation(latitude=28.2282, longitude=112.9388)
        assert "经度" in loc.display()
        assert "纬度" in loc.display()

    def test_no_location_at_all(self):
        assert GeoLocation().display() == "未获取到定位信息"

    def test_apply_geocode_none_is_noop(self):
        loc = GeoLocation(latitude=28.2282, longitude=112.9388, address="原有地址")
        loc.apply_geocode(None)
        assert loc.address == "原有地址"
        assert loc.nearest_intersection is None


# ==========================================================================
# 接入链路与接口
# ==========================================================================
INTERSECTION_PAYLOAD = {
    "status": "1",
    "info": "OK",
    "regeocode": {
        "formatted_address": "湖南省长沙市岳麓区麓谷街道岳麓大道",
        "addressComponent": {"province": "湖南省", "city": "长沙市", "district": "岳麓区"},
        "roads": [{"name": "岳麓大道", "distance": "12.3"}],
        "roadinters": [
            {"distance": "38.2", "first_name": "岳麓大道", "second_name": "麓谷大道"}
        ],
    },
}


class TestComposeUsesIntersection:
    def _report_with_intersection(self):
        """构造一条带路口定位的上报单（不调模型，只测文本组装）。"""
        from app.compose import check_elements, compose_report_text
        from app.models import LLMEvidence, LLMIssue, LLMOutput, Report
        from app.rag import get_kb

        loc = GeoLocation(latitude=28.2282, longitude=112.9388)
        # 注意 _parse_regeo 吃的是内层 regeocode 对象，不是整个高德响应体
        loc.apply_geocode(_parse_regeo(INTERSECTION_PAYLOAD["regeocode"]))

        report = Report(location=loc)
        report.llm = LLMOutput(
            is_issue=True,
            issues=[
                LLMIssue(
                    issue_id="C02",
                    issue_name="井盖缺失、破损或移位",
                    confidence=0.9,
                    reason="井口敞开且井盖翻倒在旁",
                )
            ],
            evidence=LLMEvidence(facility_type="井盖", facility_status="缺失"),
        )
        return report, compose_report_text(report), check_elements(report, get_kb())

    def test_intersection_appears_in_report_text(self):
        """用户要的就是这个：路口要真的写进上报文本，而不只是界面显示。"""
        _, text, _ = self._report_with_intersection()
        assert "岳麓大道与麓谷大道交叉口" in text

    def test_location_element_counts_intersection(self):
        _, _, elements = self._report_with_intersection()
        assert elements.location is True

    def test_only_intersection_no_address_still_counts(self):
        """极端情况：只有坐标反查出的路口、没有文字地址，地点要素仍应算齐全。"""
        from app.compose import check_elements
        from app.models import Report
        from app.rag import get_kb

        loc = GeoLocation(latitude=28.2282, longitude=112.9388)
        loc.nearest_intersection = "岳麓大道与麓谷大道交叉口"
        report = Report(location=loc)
        assert check_elements(report, get_kb()).location is True


class TestGeocodeAPI:
    @pytest.fixture
    def client(self):
        from fastapi.testclient import TestClient

        from app.main import app

        return TestClient(app)

    def test_reverse_endpoint_returns_intersection(self, client):
        """预览接口必须真的返回路口。

        回归防线：这个接口一度在开头就按 geocode_enabled 短路返回，
        导致 mock 模式下预览拿不到路口——而 analyze 里不判这个条件，
        两边行为不一致。只断言 display 非空是挡不住的，
        因为坐标兜底字符串同样非空。
        """
        resp = client.get(
            "/api/geocode/reverse", params={"latitude": 28.2282, "longitude": 112.9388}
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["location"]["nearest_intersection"], "预览接口应返回最近路口"
        assert "交叉口" in body["display"]

    def test_preview_and_analyze_report_the_same_intersection(self, client, sample_image):
        """预览接口与上报单必须给出一致的地点。

        两者走的是同一个 reverse_geocode，结果不一致就说明有分支漏判了。
        """
        params = {"latitude": 28.2282, "longitude": 112.9388}
        preview = client.get("/api/geocode/reverse", params=params).json()

        with sample_image.open("rb") as f:
            resp = client.post(
                "/api/report/analyze",
                files={"image": ("t.jpg", f, "image/jpeg")},
                data={k: str(v) for k, v in params.items()},
            )
        analyzed = resp.json()["report"]["location"]

        assert preview["location"]["nearest_intersection"] == analyzed["nearest_intersection"]
        # 预览时不带 address，analyze 时由服务端补上，两者的路口必须相同
        assert preview["location"]["nearest_intersection"]

    def test_reverse_endpoint_rejects_missing_params(self, client):
        assert client.get("/api/geocode/reverse").status_code == 422
        assert (
            client.get("/api/geocode/reverse", params={"latitude": 28.2}).status_code == 422
        )

    def test_analyze_autofills_address_from_coords(self, client, sample_image):
        """客户端只给经纬度时，服务端要自动把地址填进上报单。"""
        with sample_image.open("rb") as f:
            resp = client.post(
                "/api/report/analyze",
                files={"image": ("t.jpg", f, "image/jpeg")},
                data={"latitude": "28.2282", "longitude": "112.9388", "trigger": "manual"},
            )
        assert resp.status_code == 200
        loc = resp.json()["report"]["location"]
        assert loc["address"], "客户端没给地址，服务端应自动补上"
        assert loc["nearest_intersection"], "应识别出最近路口"
        assert loc["geocode_source"] == "mock"  # 测试跑在 mock 模式下

    def test_client_supplied_address_is_not_overwritten(self, client, sample_image):
        """客户端传了地址就当作人工确认过，不能被逆地理编码覆盖。"""
        with sample_image.open("rb") as f:
            resp = client.post(
                "/api/report/analyze",
                files={"image": ("t.jpg", f, "image/jpeg")},
                data={
                    "latitude": "28.2282",
                    "longitude": "112.9388",
                    "address": "岳麓小区北门",
                    "trigger": "manual",
                },
            )
        assert resp.status_code == 200
        loc = resp.json()["report"]["location"]
        assert loc["address"] == "岳麓小区北门"
        assert loc["address_source"] == "user"
        assert loc["nearest_intersection"], "地址是人填的，但路口信息仍要补上"

    def test_geocode_ms_present_in_latency_breakdown(self, client, sample_image):
        """地址解析的耗时要能被单独看到，否则没法证明它没拖垮时延预算。"""
        with sample_image.open("rb") as f:
            resp = client.post(
                "/api/report/analyze",
                files={"image": ("t.jpg", f, "image/jpeg")},
                data={"latitude": "28.2282", "longitude": "112.9388"},
            )
        breakdown = resp.json()["report"]["latency_breakdown"]
        assert "geocode_ms" in breakdown

    def test_analyze_without_coords_still_works(self, client, sample_image):
        """完全没有定位时不能报错——这是客户端拒绝定位授权的正常情况。"""
        with sample_image.open("rb") as f:
            resp = client.post(
                "/api/report/analyze",
                files={"image": ("t.jpg", f, "image/jpeg")},
                data={"trigger": "manual"},
            )
        assert resp.status_code == 200
        assert resp.json()["report"]["location"]["geocode_source"] == "none"
