"""自签证书工具测试。

这张证书是手机「自动定位」能不能用的前提：手机浏览器只在安全上下文里
给 navigator.geolocation，而安全上下文只有 https 和 localhost 两种。
证书缺了 SAN、少了 serverAuth、或者没覆盖当前 IP，表现都是"定位没反应"，
现场很难排查——所以这里把这些约束都钉住。
"""

from __future__ import annotations

import datetime
import ipaddress

import pytest
from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID

from tools.make_cert import (
    build_self_signed,
    ensure_cert,
    local_ipv4_addresses,
    needs_renewal,
)


def _load(cert_path):
    return x509.load_pem_x509_certificate(cert_path.read_bytes())


def _san_ips(cert) -> set[str]:
    ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
    return {str(ip) for ip in ext.value.get_values_for_type(x509.IPAddress)}


class TestLocalAddresses:
    def test_always_includes_loopback(self):
        assert "127.0.0.1" in local_ipv4_addresses()

    def test_excludes_unusable_addresses(self):
        """0.0.0.0 和 169.254.x.x（没拿到 DHCP）写进证书毫无意义。"""
        ips = local_ipv4_addresses()
        assert "0.0.0.0" not in ips
        assert not any(ip.startswith("169.254.") for ip in ips)


class TestEnsureCert:
    def test_generates_cert_covering_all_local_ips(self, tmp_path):
        cert_path = tmp_path / "dev.crt"
        key_path = tmp_path / "dev.key"
        ensure_cert(cert_path, key_path, quiet=True)

        assert cert_path.exists() and key_path.exists()
        # 每台机器自己签，私钥不能是空文件
        assert key_path.stat().st_size > 0

        covered = _san_ips(_load(cert_path))
        for ip in local_ipv4_addresses():
            assert ip in covered, f"{ip} 没写进 SAN，手机用这个地址访问会报证书错误"

    def test_second_run_does_not_resign(self, tmp_path):
        """证书还有效时不能重签——每次启动都换证书会让浏览器反复报警告。"""
        cert_path = tmp_path / "dev.crt"
        key_path = tmp_path / "dev.key"

        ensure_cert(cert_path, key_path, quiet=True)
        before = cert_path.read_bytes()
        ensure_cert(cert_path, key_path, quiet=True)
        assert cert_path.read_bytes() == before

    def test_force_resigns(self, tmp_path):
        cert_path = tmp_path / "dev.crt"
        key_path = tmp_path / "dev.key"
        ensure_cert(cert_path, key_path, quiet=True)
        before = cert_path.read_bytes()
        ensure_cert(cert_path, key_path, force=True, quiet=True)
        assert cert_path.read_bytes() != before

    def test_is_a_leaf_with_server_auth(self, tmp_path):
        """少 serverAuth 的话部分浏览器会拒绝把它当服务端证书用。"""
        cert_path = tmp_path / "dev.crt"
        ensure_cert(cert_path, tmp_path / "dev.key", quiet=True)
        cert = _load(cert_path)

        eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage)
        assert ExtendedKeyUsageOID.SERVER_AUTH in eku.value

        bc = cert.extensions.get_extension_for_class(x509.BasicConstraints)
        assert bc.value.ca is False

    def test_valid_long_enough_for_a_demo(self, tmp_path):
        cert_path = tmp_path / "dev.crt"
        ensure_cert(cert_path, tmp_path / "dev.key", quiet=True)
        expiry = _load(cert_path).not_valid_after_utc
        now = datetime.datetime.now(datetime.timezone.utc)
        assert expiry - now > datetime.timedelta(days=30)


class TestNeedsRenewal:
    def test_missing_cert(self, tmp_path):
        reason = needs_renewal(tmp_path / "no.crt", tmp_path / "no.key", ["127.0.0.1"])
        assert reason

    def test_fresh_cert_is_fine(self, tmp_path):
        cert_path, key_path = tmp_path / "dev.crt", tmp_path / "dev.key"
        ensure_cert(cert_path, key_path, quiet=True)
        assert needs_renewal(cert_path, key_path, local_ipv4_addresses()) == ""

    def test_renews_when_new_ip_appears(self, tmp_path):
        """换了网络、多了一张网卡都会走到这里——不重签手机就连不上。"""
        cert_path, key_path = tmp_path / "dev.crt", tmp_path / "dev.key"
        ensure_cert(cert_path, key_path, quiet=True)

        new_ip = "10.99.99.99"
        assert new_ip not in local_ipv4_addresses()
        reason = needs_renewal(cert_path, key_path, [*local_ipv4_addresses(), new_ip])
        assert "10.99.99.99" in reason

    def test_corrupt_cert_is_replaced(self, tmp_path):
        cert_path, key_path = tmp_path / "dev.crt", tmp_path / "dev.key"
        cert_path.write_bytes(b"this is not a certificate")
        key_path.write_bytes(b"neither is this")
        assert needs_renewal(cert_path, key_path, ["127.0.0.1"])


class TestBuildSelfSigned:
    def test_san_entries_are_typed_correctly(self):
        """IP 必须写成 IPAddress 而不是 DNSName，否则浏览器不认。"""
        _, cert = build_self_signed(["127.0.0.1", "192.168.1.50"])
        ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)

        assert ipaddress.ip_address("192.168.1.50") in ext.value.get_values_for_type(
            x509.IPAddress
        )
        assert "localhost" in ext.value.get_values_for_type(x509.DNSName)

    def test_not_before_is_backdated(self):
        """回拨一天，免得手机和电脑时钟差几小时就报「证书尚未生效」。"""
        _, cert = build_self_signed(["127.0.0.1"])
        now = datetime.datetime.now(datetime.timezone.utc)
        assert cert.not_valid_before_utc < now
