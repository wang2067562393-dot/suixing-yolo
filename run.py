"""后端服务启动脚本。

    python run.py            # 正常启动
    python run.py --reload   # 开发模式，改代码自动重载
    python run.py --port 8080
    python run.py --https    # 手机「自动定位」演示（自签证书）
"""

from __future__ import annotations

import argparse
import os

import uvicorn

from app.config import settings


def main() -> None:
    parser = argparse.ArgumentParser(description="随行上报后端服务")
    parser.add_argument("--host", default=settings.host)
    parser.add_argument("--port", type=int, default=settings.port)
    parser.add_argument("--reload", action="store_true", help="开发模式：代码变更自动重载")
    parser.add_argument(
        "--https",
        action="store_true",
        help="用自签证书起 HTTPS。手机浏览器只在安全上下文里给定位，"
        "演示「自动定位」必须开这个",
    )
    args = parser.parse_args()

    # 让启动横幅显示真实端口，而不是 .env 里的默认值
    settings.host, settings.port = args.host, args.port

    ssl_kwargs: dict[str, str] = {}
    if args.https:
        # 延迟导入：不开 https 时不需要 cryptography 依赖
        from tools.make_cert import uvicorn_ssl_kwargs

        ssl_kwargs = uvicorn_ssl_kwargs(settings.cert_file, settings.key_file)
        # 让启动横幅显示 https。--reload 下 uvicorn 会另起进程，
        # 所以走环境变量而不是直接改 settings
        os.environ["HTTPS_ENABLED"] = "1"
        settings.https_enabled = True
        print(f"HTTPS 已启用，手机访问 https://<本机IP>:{args.port}/debug")

    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level="info",
        **ssl_kwargs,
    )


if __name__ == "__main__":
    main()
