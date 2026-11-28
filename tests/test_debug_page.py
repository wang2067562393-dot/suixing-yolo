"""调试页内联 JS 的执行测试。

**为什么需要这个文件**：调试页的 JS 是拼在 Python 字符串里的，pytest 看不见它。
一个拼错的变量名（`report.location` 而不是 `r.location`）会抛 ReferenceError，
而它抛在 `render()` 里——不是少显示一行，是**整个结果面板都不渲染**，
页面上只剩一句英文报错。实测就这么翻过车。

这类 bug 有两条防线都没用：
  - Python 测试：根本不执行 JS
  - `node --check`：`report.location` 是**合法语法**，只是运行时未定义，
    语法检查抓不到

所以这里真的把 JS 跑起来：抽出一段 `<script>`，配上最小 DOM 桩，
喂一份真实形状的响应，调用 `render()`。ReferenceError、字段名打错、
对 undefined 做算术（`undefined * 100` → "NaN%"）都会当场暴露。

需要 node；没有就跳过——不能让整个测试套件因为缺 node 而跑不起来。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from app.debug_page import DEBUG_HTML

NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(
    NODE is None, reason="需要 node 才能执行调试页的内联 JS"
)


def _inline_script() -> str:
    m = re.search(r"<script>(.*?)</script>", DEBUG_HTML, re.S)
    assert m, "调试页里找不到 <script> 块"
    return m.group(1)


# 最小 DOM 桩。注意两点：
#   1. getElementById 必须对任意 id 都返回对象——脚本在加载时会注册
#      btnLoc / btnGo / btnSubmit 的 onclick，返回 null 会立刻 TypeError。
#   2. 元素要按 id 缓存，这样测试才能把 render() 写进去的内容读回来。
_HARNESS = r"""
const fs = require('fs');
const els = {};
function mkEl(id) {
  return { id, innerHTML: '', textContent: '', value: '', src: '',
           style: {}, files: [], disabled: false,
           classList: { add() {}, remove() {}, contains() { return false; } } };
}
global.document = { getElementById: id => (els[id] = els[id] || mkEl(id)) };
global.performance = { now: () => 1000 };
global.URL = { createObjectURL: () => 'blob:stub' };
// 健康检查的 fetch 永不 resolve：测试不该依赖网络，也不该有异步竞态
global.fetch = () => new Promise(() => {});
global.navigator = {};
// 安全上下文提示要读 location/window。用环境变量控制协议，
// 好让同一个桩既能测 http（手机浏览器禁用定位）也能测 https（放行）。
const PROTO = process.env.SEC_PROTOCOL || 'http:';
global.location = { protocol: PROTO, hostname: process.env.SEC_HOST || '192.168.3.71' };
global.window = { isSecureContext: PROTO === 'https:' };

__SCRIPT__

render(JSON.parse(fs.readFileSync(process.argv[2], 'utf8')), 1234);
process.stdout.write(JSON.stringify({
  identify: els['identify'] ? els['identify'].innerHTML : '',
  meta: els['meta'] ? els['meta'].innerHTML : '',
  reportText: els['reportText'] ? els['reportText'].textContent : '',
  secTag: els['secTag'] ? els['secTag'].textContent : '',
  secClass: els['secTag'] ? els['secTag'].className : ''
}));
"""


def _payload(**overrides) -> dict:
    """一份形状与 /api/report/analyze 真实响应一致的载荷。"""
    base = {
        "report_id": "abc123def456",
        "created_at": "2026-09-20T09:00:00Z",
        "location": {
            "latitude": 28.225848,
            "longitude": 112.886739,
            "nearest_intersection": "岳麓西大道辅路与永信路交叉口",
            "geocode_source": "amap",
            "address_source": "geocode",
        },
        "client": {"trigger": "manual"},
        "llm": {
            "is_issue": True,
            "issues": [
                {
                    "issue_id": "C02",
                    "issue_name": "井盖缺失、破损或移位",
                    "confidence": 0.85,
                    "severity": "high",
                    "reason": "井口敞开且井盖翻倒在旁",
                }
            ],
            "basis": [
                {
                    "source": "《城市道路管理条例》",
                    "clause": "第二十四条",
                    "text": "城市道路范围内的各类管线检查井、箱盖等设施的维护管理，由其产权单位或者管理维护单位负责。",
                    "relation": "责任依据",
                }
            ],
            "evidence": {
                "facility_type": "井盖",
                "facility_id": None,
                "facility_id_visible": False,
                "facility_status": "缺失",
                "scene": "城市主干道",
                "location_hint": "岳麓西大道",
            },
            "uncertainty": [],
            "overall_confidence": 0.85,
        },
        "report_text": "2026年09月20日，在长沙市岳麓区，发现一处井盖存在井盖缺失的问题。",
        "text_source": "model",
        # 注意：这里**故意只给 5 个布尔**，和真实响应一致。
        # ElementCheck.score / is_complete 是 @property，pydantic v2 不序列化它们。
        "element_check": {
            "time": True,
            "location": True,
            "issue": True,
            "subject": True,
            "basis": True,
        },
        "latency_breakdown": {"geocode_ms": 351, "llm_ms": 6523},
        "latency_ms": 6910,
        "mode": "live",
        "model_name": "qwen3-vl-flash",
        "status": "draft",
        "accept_feedback": None,
    }
    base.update(overrides)
    return base


def _render(payload: dict, **env_overrides: str) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "harness.js").write_text(
            _HARNESS.replace("__SCRIPT__", _inline_script()), encoding="utf-8"
        )
        (d / "payload.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
        env = {**os.environ, **env_overrides}
        return subprocess.run(
            [NODE, str(d / "harness.js"), str(d / "payload.json")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            env=env,
        )


class TestDebugPageJS:
    def test_render_runs_without_throwing(self):
        """回归：render() 里任何未定义变量都会让整个结果面板消失。

        实测踩过——`const gl = report.location` 写成了 `report` 而不是参数 `r`，
        抛 ReferenceError，页面上只剩一句 "report is not defined"，
        识别结果、处置依据、上报文本、时延全部不渲染。
        """
        proc = _render(_payload())
        assert proc.returncode == 0, (
            f"调试页 JS 执行失败：\n{proc.stderr}\n{proc.stdout}"
        )

    def test_element_rate_shows_100_when_all_present(self):
        """回归：五个要素全通过时，完整率必须是 100% 齐全，不能是 NaN。

        `ec.score` 是 @property，pydantic v2 不序列化 → 前端拿到 undefined
        → `(undefined * 100).toFixed(0)` 得到字符串 "NaN"
        → `ec.is_complete` 也是 undefined，恒为假
        → 于是五个标签全打 ✓，旁边却写着"NaN% 有缺项"。
        """
        proc = _render(_payload())
        assert proc.returncode == 0, proc.stderr
        meta = json.loads(proc.stdout)["meta"]
        assert "NaN" not in meta, f"完整率算出了 NaN：{meta}"
        assert "100%" in meta
        assert "齐全" in meta

    def test_element_rate_reflects_missing_item(self):
        """缺一项时完整率应为 80%，而不是恒定的通过/不通过。"""
        checks = {
            "time": True, "location": True, "issue": True,
            "subject": True, "basis": False,
        }
        proc = _render(_payload(element_check=checks))
        assert proc.returncode == 0, proc.stderr
        meta = json.loads(proc.stdout)["meta"]
        assert "80%" in meta
        assert "有缺项" in meta

    def test_report_text_and_issues_are_rendered(self):
        """核心内容真的进了 DOM——只断言"没抛异常"挡不住"什么都渲染不出来"。"""
        proc = _render(_payload())
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout)
        assert "井盖缺失、破损或移位" in out["identify"]
        assert "岳麓西大道辅路与永信路交叉口" in out["identify"]
        assert "井盖缺失" in out["reportText"]
        assert "6910" in out["meta"]

    def test_mock_geocode_is_flagged(self):
        """模拟地点必须在前端标出来——伪造的地点被当成真实定位是最坏情况。"""
        loc = _payload()["location"] | {"geocode_source": "mock"}
        proc = _render(_payload(location=loc))
        assert proc.returncode == 0, proc.stderr
        assert "模拟" in json.loads(proc.stdout)["identify"]


class TestSecureContextBadge:
    """调试页要如实显示定位到底能不能用。

    手机浏览器只在安全上下文里给 navigator.geolocation，用 http://局域网IP
    打开时浏览器直接拒绝、连权限框都不弹。这个徽标是现场唯一的判断依据，
    显示错了会让人白白排查半天。
    """

    def test_http_lan_is_flagged_as_blocked(self):
        proc = _render(_payload(), SEC_PROTOCOL="http:", SEC_HOST="192.168.3.71")
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout)
        assert "非安全上下文" in out["secTag"]
        assert out["secClass"] == "sec bad"

    def test_https_is_flagged_as_available(self):
        proc = _render(_payload(), SEC_PROTOCOL="https:", SEC_HOST="192.168.3.71")
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout)
        assert "安全上下文" in out["secTag"]
        assert out["secClass"] == "sec ok"

    def test_localhost_http_still_counts_as_secure(self):
        """localhost 是浏览器特批的安全上下文，虽然是 http 也该放行。"""
        proc = _render(_payload(), SEC_PROTOCOL="http:", SEC_HOST="localhost")
        assert proc.returncode == 0, proc.stderr
        assert "安全上下文" in json.loads(proc.stdout)["secTag"]
