"""NRC PetUsage v2 加密接口客户端。"""

from __future__ import annotations

import base64
import json
import time
from typing import Any

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


class PetUsageClient:
    """通过一次性 ticket 读取 NRC 培养统计。"""

    def __init__(
        self,
        *,
        api_url: str,
        session: requests.Session | None = None,
        timeout: float = 30,
        max_retries: int = 3,
    ):
        self.api_url = api_url.rstrip("/")
        self.session = session or requests.Session()
        self.timeout = timeout
        self.max_retries = max(0, max_retries)

    def fetch(self, *, page: str, referer: str) -> dict[str, Any]:
        private_key = ec.generate_private_key(ec.SECP256R1())
        public_key = private_key.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
        headers = {
            "Origin": "https://wiki.biligame.com",
            "Referer": referer,
            "Content-Type": "application/json",
        }
        response = self._post_with_retry(
            f"{self.api_url}/session",
            json={"page": page, "key": _b64url(public_key)},
            headers=headers,
        )
        response.raise_for_status()
        session_payload = response.json()
        ticket = str(session_payload.get("ticket") or "")
        if not ticket:
            raise ValueError("培养接口未返回 ticket")

        packet_response = self._post_with_retry(
            f"{self.api_url}/read", json={"ticket": ticket}, headers=headers
        )
        packet_response.raise_for_status()
        packet = packet_response.content
        if len(packet) < 95 or packet[0] != 1:
            raise ValueError(f"培养接口响应包无效，长度={len(packet)}")
        peer_public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), packet[1:66])
        shared = private_key.exchange(ec.ECDH(), peer_public)
        key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=packet[66:82],
            info=b"nrc-pet-usage/v2/read",
        ).derive(shared)
        plaintext = AESGCM(key).decrypt(packet[82:94], packet[94:], ticket.encode("utf-8"))
        payload = json.loads(plaintext.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("培养接口明文不是对象")
        if payload.get("status") not in (None, "ok"):
            raise ValueError(f"培养接口返回状态异常：{payload.get('status')}")
        return payload

    def _post_with_retry(
        self, url: str, *, json: dict[str, str], headers: dict[str, str]
    ) -> requests.Response:
        """尊重接口 Retry-After，并对限流/临时服务错误做有限重试。"""
        for attempt in range(self.max_retries + 1):
            response = self.session.post(
                url, json=json, headers=headers, timeout=self.timeout
            )
            if response.status_code not in {429, 500, 502, 503, 504} or attempt == self.max_retries:
                return response
            retry_after = response.headers.get("Retry-After")
            try:
                delay_seconds = float(retry_after) if retry_after else min(30, 2**attempt * 2)
            except ValueError:
                delay_seconds = min(30, 2**attempt * 2)
            time.sleep(max(1, min(delay_seconds, 90)))
        raise RuntimeError("PetUsage API 重试次数耗尽")
