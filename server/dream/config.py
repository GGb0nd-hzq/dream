
from __future__ import annotations

from dataclasses import dataclass, field

from .endpoints import DEFAULT_REGION, host_for, ws_for

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36"
)

DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/115.0.0.0 Safari/537.36"
)

@dataclass(slots=True)
class DeviceFingerprint:

    user_agent: str = "Android"
    brand: str = "google Pixel 9 Pro"
    uuid: str = ""
    buildnumber: str = "1610"
    xtua: str = "client=app&tag=1.3.3&platform=Android"
    systemversion: str = "16"
    incremental: str = "14624737"
    isphysicaldevice: str = "true"

    def headers(self) -> dict[str, str]:
        return {
            "user-agent": self.user_agent,
            "brand": self.brand,
            "uuid": self.uuid,
            "buildnumber": self.buildnumber,
            "xtua": self.xtua,
            "systemversion": self.systemversion,
            "incremental": self.incremental,
            "isphysicaldevice": self.isphysicaldevice,
            "xtbz": "ykt",
            "x-client": "app",
        }

@dataclass(slots=True)
class ClientConfig:

    server: str = DEFAULT_REGION
    base_url: str | None = None
    ws_url: str | None = None

    user_agent: str = DEFAULT_USER_AGENT
    device: DeviceFingerprint = field(default_factory=DeviceFingerprint)

    request_timeout: float = 15.0
    long_poll_timeout: float = 38.0
    upload_timeout: float = 30.0
    max_retries: int = 2
    poll_interval: float = 1.0
    sniff_interval: float = 15.0

    max_connections: int = 32
    max_keepalive: int = 16
    keepalive_expiry: float = 300.0

    verify_ssl: bool = True

    @property
    def origin(self) -> str:
        return (self.base_url or host_for(self.server)).rstrip("/")

    @property
    def ws_gateway(self) -> str:
        return self.ws_url or ws_for(self.server)

    def default_headers(self) -> dict[str, str]:
        return {
            "User-Agent": self.user_agent,
            "Origin": self.origin,
            "Referer": f"{self.origin}/",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }

    def device_headers(self) -> dict[str, str]:
        return self.device.headers()
