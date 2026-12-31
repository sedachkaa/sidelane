"""Автоматическое прямое подключение: локальные адреса и UPnP-проброс UDP-порта.

Никаких сторонних библиотек: SSDP + SOAP через стандартный urllib.
"""

from __future__ import annotations

import ipaddress
import socket
import time
import urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import urljoin

SSDP_ADDR = ("239.255.255.250", 1900)
SSDP_ST = "urn:schemas-upnp-org:device:InternetGatewayDevice:1"


def primary_local_ip() -> str:
    """Основной IPv4-адрес машины в локальной сети."""
    for probe in (("8.8.8.8", 80), ("192.0.2.1", 80), ("10.255.255.255", 1)):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(probe)
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            pass
        finally:
            s.close()
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return ""


def local_ipv4_addresses() -> list[str]:
    """Все не-loopback IPv4-адреса, основной — первым."""
    result: list[str] = []
    primary = primary_local_ip()
    if primary and _usable_lan_ip(primary):
        result.append(primary)
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        infos = []
    for info in infos:
        try:
            ip = info[4][0]
        except (IndexError, TypeError):
            continue
        if _usable_lan_ip(ip) and ip not in result:
            result.append(ip)
    return result[:4]


def _usable_lan_ip(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return bool(addr.version == 4 and not addr.is_loopback and not addr.is_link_local
                and not addr.is_multicast and not addr.is_unspecified)


def _xml_text(node, name: str) -> str:
    for child in node.iter():
        if child.tag.rsplit("}", 1)[-1] == name and child.text:
            return child.text.strip()
    return ""


def _discover_igd(timeout: float = 1.5) -> dict | None:
    """Найти UPnP InternetGatewayDevice и его WANIP/WANPPP-сервис."""
    message = (
        "M-SEARCH * HTTP/1.1\r\n"
        "HOST: 239.255.255.250:1900\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 2\r\n"
        f"ST: {SSDP_ST}\r\n"
        "\r\n"
    ).encode("ascii")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(0.25)
    locations: list[str] = []
    try:
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        except OSError:
            pass
        sock.sendto(message, SSDP_ADDR)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, _addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            text = data.decode("utf-8", "replace")
            for line in text.splitlines():
                if line.lower().startswith("location:"):
                    loc = line.split(":", 1)[1].strip()
                    if loc and loc not in locations:
                        locations.append(loc)
    finally:
        sock.close()

    for location in locations[:4]:
        try:
            with urllib.request.urlopen(location, timeout=1.2) as resp:
                xml = resp.read(256 * 1024)
            root = ET.fromstring(xml)
        except Exception:  # noqa: BLE001
            continue
        base = _xml_text(root, "URLBase") or location
        for node in root.iter():
            if node.tag.rsplit("}", 1)[-1] != "service":
                continue
            service_type = _xml_text(node, "serviceType")
            control_url = _xml_text(node, "controlURL")
            if not service_type or not control_url:
                continue
            if "WANIPConnection" not in service_type and "WANPPPConnection" not in service_type:
                continue
            return {
                "service_type": service_type,
                "control_url": urljoin(base, control_url),
                "location": location,
            }
    return None


def _soap_call(igd: dict, action: str, args: dict[str, str], timeout: float = 1.5) -> str:
    service = igd["service_type"]
    body_args = "".join(
        f"<{key}>{_escape(value)}</{key}>" for key, value in args.items()
    )
    envelope = (
        '<?xml version="1.0"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        f"<s:Body><u:{action} xmlns:u=\"{service}\">{body_args}</u:{action}></s:Body>"
        "</s:Envelope>"
    ).encode("utf-8")
    request = urllib.request.Request(
        igd["control_url"],
        data=envelope,
        headers={
            "Content-Type": 'text/xml; charset="utf-8"',
            "SOAPAction": f'"{service}#{action}"',
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        return resp.read(128 * 1024).decode("utf-8", "replace")


def _escape(value: str) -> str:
    return (str(value).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def map_udp(local_port: int, internal_ip: str | None = None,
            timeout: float = 1.5) -> tuple[str, int] | None:
    """Попросить роутер открыть UDP-порт. Возвращает (внешний IP, порт) или None."""
    igd = _discover_igd(timeout)
    if igd is None:
        return None
    internal = internal_ip or primary_local_ip()
    if not internal:
        return None
    try:
        ip_xml = _soap_call(igd, "GetExternalIPAddress", {})
        root = ET.fromstring(ip_xml)
        external_ip = _xml_text(root, "NewExternalIPAddress")
    except Exception:  # noqa: BLE001
        return None
    try:
        addr = ipaddress.ip_address(external_ip)
        if addr.version != 4 or not addr.is_global:
            return None
    except ValueError:
        return None

    base_args = {
        "NewRemoteHost": "",
        "NewExternalPort": str(int(local_port)),
        "NewProtocol": "UDP",
        "NewInternalPort": str(int(local_port)),
        "NewInternalClient": internal,
        "NewEnabled": "1",
        "NewPortMappingDescription": "Sidelane",
    }
    for lease in ("3600", "0"):
        try:
            _soap_call(igd, "AddPortMapping", dict(base_args, NewLeaseDuration=lease))
            return external_ip, int(local_port)
        except Exception:  # noqa: BLE001
            continue
    return None


def unmap_udp(local_port: int, timeout: float = 0.8) -> None:
    """Убрать созданный нами проброс (необязательно, маппинг и так с lease)."""
    igd = _discover_igd(timeout)
    if igd is None:
        return
    try:
        _soap_call(igd, "DeletePortMapping", {
            "NewRemoteHost": "",
            "NewExternalPort": str(int(local_port)),
            "NewProtocol": "UDP",
        }, timeout=1.2)
    except Exception:  # noqa: BLE001
        pass
