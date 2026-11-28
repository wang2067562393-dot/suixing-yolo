"""一键启动：后端服务 + 模拟受理平台。

现场演示时不用开两个终端。

    python start_all.py            # http，电脑上用
    python start_all.py --https    # https，手机「自动定位」用（自签证书）

按 Ctrl+C 一起退出。
"""

from __future__ import annotations

import argparse
import multiprocessing
import os
import sys
import time
import webbrowser

import uvicorn

from app.config import settings

ACCEPT_PORT = 9000


def run_backend(ssl_kwargs: dict[str, str] | None = None) -> None:
    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        log_level="info",
        **(ssl_kwargs or {}),
    )


def run_accept_platform() -> None:
    uvicorn.run(
        "mock_platform.server:app", host="0.0.0.0", port=ACCEPT_PORT, log_level="info"
    )


def _lan_ip() -> str:
    """本机局域网 IP，用于打印手机可访问的地址。

    取不到就返回空串——横幅里少一行，不影响启动。
    这里不 import tools.make_cert：那条路会把 cryptography 也拉进来，
    而纯 http 启动本来不该依赖它。
    """
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("223.5.5.5", 80))  # 不发包，只让内核选一次出口
        return sock.getsockname()[0]
    except OSError:
        return ""
    finally:
        sock.close()


def main() -> None:
    # 输出重定向到文件时有两个坑，交互终端下都不存在，所以只在非终端时处理：
    #   1. stdout 变成块缓冲，而进程会一直运行到 Ctrl+C，缓冲区永不落盘——
    #      横幅（含 --https 提示、证书警告怎么点）就全看不到了；
    #   2. 编码退化成控制台本地编码（中文 Windows 是 GBK），日志在编辑器里是乱码。
    if not sys.stdout.isatty():
        try:
            sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
        except (AttributeError, ValueError):
            pass  # 极老版本或非标准流，不影响启动

    parser = argparse.ArgumentParser(description="一键启动后端与模拟受理平台")
    parser.add_argument(
        "--https",
        action="store_true",
        help="用自签证书起 HTTPS。手机浏览器只在安全上下文里给定位，"
        "演示「自动定位」必须开这个",
    )
    args = parser.parse_args()

    scheme = "https" if args.https else "http"
    lan = _lan_ip()

    ssl_kwargs: dict[str, str] = {}
    if args.https:
        # 延迟导入：证书只在需要时才生成
        from tools.make_cert import uvicorn_ssl_kwargs

        ssl_kwargs = uvicorn_ssl_kwargs(settings.cert_file, settings.key_file)
        # 让子进程里的启动横幅也显示 https。Windows 下 multiprocessing 用 spawn
        # 重开解释器，父进程的 settings 改动传不过去，只有环境变量会继承。
        os.environ["HTTPS_ENABLED"] = "1"

    print("=" * 64)
    print("  随行上报 · 一键启动")
    print("=" * 64)
    print(f"  后端服务   : {scheme}://127.0.0.1:{settings.port}")
    print(f"  接口文档   : {scheme}://127.0.0.1:{settings.port}/docs")
    print(f"  调试上报页 : {scheme}://127.0.0.1:{settings.port}/debug")
    if lan:
        print(f"  手机访问   : {scheme}://{lan}:{settings.port}/debug")
    print(f"  受理端大屏 : http://127.0.0.1:{ACCEPT_PORT}")
    print(f"  运行模式   : {settings.mode_label}")
    print("=" * 64)
    if args.https:
        print("  手机首次打开会提示「证书不受信任」，点「高级」→「继续前往」")
        print("  通过后即可使用自动定位（这就是 HTTPS 的意义）")
    else:
        print("  提示：手机要演示「自动定位」需要 HTTPS，改用")
        print("        python start_all.py --https")
    print("=" * 64)
    print("  按 Ctrl+C 退出")
    print()

    # daemon=True：主进程退出时子进程一起走，避免端口被残留进程占着
    backend = multiprocessing.Process(
        target=run_backend, args=(ssl_kwargs,), daemon=True
    )
    accept = multiprocessing.Process(target=run_accept_platform, daemon=True)

    backend.start()
    accept.start()

    time.sleep(2.0)
    try:
        webbrowser.open(f"{scheme}://127.0.0.1:{settings.port}/debug")
    except Exception:  # noqa: BLE001 —— 无图形环境时打不开浏览器不算错误
        pass

    try:
        while backend.is_alive() and accept.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n正在停止服务…")
    finally:
        for p in (backend, accept):
            if p.is_alive():
                p.terminate()
                p.join(timeout=3)
        print("已停止。")


if __name__ == "__main__":
    # Windows 下 multiprocessing 用 spawn，必须放在 __main__ 守卫内
    multiprocessing.freeze_support()
    sys.exit(main())
