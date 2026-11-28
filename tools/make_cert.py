"""生成本地开发用自签证书（手机定位演示用）。

为什么需要它
------------
手机浏览器只在**安全上下文**里提供 navigator.geolocation。安全上下文只有
两种：https:// 或 localhost。用 http://局域网IP 打开调试页时，浏览器在弹出
「是否允许定位」之前就直接拒绝调用——连权限框都不会出现，所以现场看起来就
是"定位没反应"。

这个脚本生成一张自签证书，把本机所有 IPv4 地址都写进 SAN（Subject
Alternative Name），换 Wi-Fi、换网段都不用重签。

    python tools/make_cert.py            # 没有或已失效才生成
    python tools/make_cert.py --force    # 强制重签

生成的 certs/dev.key 是私钥，已在 .gitignore 里排除，绝不能提交。
"""

from __future__ import annotations

import argparse
import datetime
import ipaddress
import socket
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

ROOT = Path(__file__).resolve().parents[1]
CERT_DIR = ROOT / "certs"
CERT_FILE = CERT_DIR / "dev.crt"
KEY_FILE = CERT_DIR / "dev.key"

# 自签证书的有效期。Apple 对受信任证书要求 ≤ 398 天，
# 自签虽不受此限，但取同一个量级可以避免个别浏览器额外报警告。
VALID_DAYS = 397

# 剩余不足这么多天就重签，免得演示当天刚好过期
RENEW_MARGIN = 7


def local_ipv4_addresses() -> list[str]:
    """列出本机可用的 IPv4 地址，用于写进证书 SAN。

    两种来源都要：UDP connect 拿到的是默认出口网卡的地址（最常用），
    getaddrinfo 补上其余网卡（有线/无线同时开、虚拟网卡等）。
    UDP connect 不会真的发包，只是让内核选一次路由。
    """
    ips: set[str] = {"127.0.0.1"}

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("223.5.5.5", 80))
        ips.add(sock.getsockname()[0])
    except OSError:
        pass  # 完全离线时拿不到，靠下面的 getaddrinfo 兜底
    finally:
        sock.close()

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass

    # 0.0.0.0 / 169.254.x.x（未获取到 DHCP）写进 SAN 没有意义
    return sorted(
        ip
        for ip in ips
        if not ip.startswith("169.254.") and ip != "0.0.0.0"
    )


def _existing_sans(cert_path: Path) -> tuple[set[str], datetime.datetime] | None:
    """读出已有证书的 IP SAN 与到期时间；读不了就返回 None。"""
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    except (OSError, ValueError):
        return None

    try:
        ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        ips = {str(ip) for ip in ext.value.get_values_for_type(x509.IPAddress)}
    except x509.ExtensionNotFound:
        ips = set()

    # not_valid_after 在新版 cryptography 里已弃用，优先用带时区的属性
    expiry = getattr(cert, "not_valid_after_utc", None)
    if expiry is None:
        expiry = cert.not_valid_after.replace(tzinfo=datetime.timezone.utc)
    return ips, expiry


def needs_renewal(cert_path: Path, key_path: Path, ips: list[str]) -> str:
    """返回需要重签的原因；不需要重签则返回空串。"""
    if not cert_path.exists() or not key_path.exists():
        return "证书不存在"

    existing = _existing_sans(cert_path)
    if existing is None:
        return "证书无法解析"

    have, expiry = existing
    missing = set(ips) - have
    if missing:
        # 换了网络或换了网段就会走到这里
        return f"证书未覆盖当前 IP：{'、'.join(sorted(missing))}"

    now = datetime.datetime.now(datetime.timezone.utc)
    if expiry - now < datetime.timedelta(days=RENEW_MARGIN):
        return f"证书将于 {expiry.date()} 过期"
    return ""


def build_self_signed(ips: list[str]):
    """生成 (私钥, 证书)。"""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    # 自签：颁发者与主体同名，没有中间 CA
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "CN"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Suixing Shangbao Dev"),
            x509.NameAttribute(NameOID.COMMON_NAME, "suixingweishi.local"),
        ]
    )

    dns_names = ["localhost", socket.gethostname()]
    san_entries: list[x509.GeneralName] = [
        x509.DNSName(name) for name in dns_names if name
    ]
    san_entries += [x509.IPAddress(ipaddress.ip_address(ip)) for ip in ips]

    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        # 回拨一天，避免手机与电脑时钟有几小时偏差时报「尚未生效」
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=VALID_DAYS))
        .add_extension(
            x509.SubjectAlternativeName(san_entries),
            critical=False,
        )
        .add_extension(
            x509.BasicConstraints(ca=False, path_length=None),
            critical=True,
        )
        # 没有 serverAuth 的话，部分浏览器会拒绝把它当作服务端证书
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    return key, cert


def ensure_cert(
    cert_path: Path = CERT_FILE,
    key_path: Path = KEY_FILE,
    *,
    force: bool = False,
    quiet: bool = False,
) -> tuple[Path, Path]:
    """确保存在一张覆盖本机全部 IP 的有效证书，返回 (证书, 私钥) 路径。"""
    ips = local_ipv4_addresses()
    reason = "强制重签" if force else needs_renewal(cert_path, key_path, ips)

    if not reason:
        if not quiet:
            print(f"证书可用，无需重签：{cert_path}")
        return cert_path, key_path

    key, cert = build_self_signed(ips)
    cert_path.parent.mkdir(parents=True, exist_ok=True)

    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))

    try:
        key_path.chmod(0o600)  # Windows 上是空操作，Linux/macOS 上收紧权限
    except OSError:
        pass

    if not quiet:
        print(f"已生成证书（{reason}）")
        print(f"  证书：{cert_path}")
        print(f"  私钥：{key_path}")
        print(f"  覆盖 IP：{'、'.join(ips)}")
        print(f"  有效期至：{cert.not_valid_after_utc.date()}")
    return cert_path, key_path


def uvicorn_ssl_kwargs(
    cert_path: Path | None = None, key_path: Path | None = None
) -> dict[str, str]:
    """给 uvicorn.run 用的 ssl 参数。证书缺失或失效时自动重签。"""
    cert_path, key_path = ensure_cert(
        cert_path or CERT_FILE, key_path or KEY_FILE, quiet=True
    )
    return {"ssl_certfile": str(cert_path), "ssl_keyfile": str(key_path)}


def main() -> int:
    parser = argparse.ArgumentParser(description="生成手机定位演示用的自签证书")
    parser.add_argument("--force", action="store_true", help="无论是否有效都重签")
    args = parser.parse_args()

    cert_path, key_path = ensure_cert(force=args.force)
    print()
    print("下一步：python start_all.py --https")
    print("手机打开：https://%s:8000/debug" % (local_ipv4_addresses() or ["<本机IP>"])[-1])
    print("首次会提示「证书不受信任」，点「高级」→「继续前往」即可。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
