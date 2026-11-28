"""pytest 夹具。

关键：**测试必须跑在临时数据目录上**。
否则跑一次测试就会往演示用的 data/reports.json 里塞一堆垃圾上报单，
答辩前忘了清就是当场社死。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 必须在导入 app 之前改环境变量：settings 是导入时构造的单例
_TMP = tempfile.mkdtemp(prefix="ssws_test_")
os.environ["DB_PATH"] = str(Path(_TMP) / "reports.json")
os.environ["UPLOAD_DIR"] = str(Path(_TMP) / "uploads")
os.environ["DATA_DIR"] = _TMP
os.environ["APP_MODE"] = "mock"

# 关掉远程受理平台。
#
# 不关的话，测试结果取决于"本机 9000 端口上恰好有没有跑受理服务"：
# 跑着 → 走 HTTP 提交，受理规则由那个进程的版本决定；
# 没跑 → 降级本地规则。同一份代码在两种环境下给出不同结果，
# 而且失败信息看起来像是业务逻辑坏了。这里钉死为本地规则。
os.environ["ACCEPT_PLATFORM_URL"] = ""

# 关键：把 AMAP_KEY 显式清空。
#
# 开发机上 .env 里通常躺着真实的高德 key，而 load_dotenv 不会覆盖已存在的
# 环境变量——所以这里先设成空串，.env 的值就进不来了。
# 不清的后果有三条，每条都够呛：
#   1. 每次跑测试都真的去打高德，烧配额，还得联外网才能跑；
#   2. 测试变慢且不稳定（网络抖动 = 随机失败）；
#   3. 断言 geocode_source == "mock" 的用例会失败——线上 key 返回的是 "amap"。
os.environ["AMAP_KEY"] = ""
# 顺带把地理编码的几个可调项也钉死，免得 .env 改了半径导致用例结果漂移
os.environ["GEOCODE_RADIUS"] = "500"
os.environ["GEOCODE_TIMEOUT"] = "1.5"
os.environ["GEOCODE_DISABLED"] = "0"

import pytest  # noqa: E402
from PIL import Image  # noqa: E402


@pytest.fixture(scope="session")
def tmp_root() -> Path:
    return Path(_TMP)


@pytest.fixture
def sample_image(tmp_path: Path) -> Path:
    """一张最小的可用测试图。"""
    path = tmp_path / "sample.jpg"
    Image.new("RGB", (640, 480), (120, 130, 140)).save(path, quality=80)
    return path


@pytest.fixture
def kb():
    from app.rag import get_kb

    return get_kb()
