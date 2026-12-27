"""钉钉群机器人降价通知，支持关键词和可选加签。"""

import base64
import hmac
import re
import time
from urllib.parse import urlencode

import httpx

from .wecom import DeliveryError, _pack, _post

_WEBHOOK = re.compile(r"https://oapi\.dingtalk\.com/robot/send\?access_token=[A-Za-z0-9_-]+")


def validate_webhook(url: str) -> None:
    if not isinstance(url, str) or not _WEBHOOK.fullmatch(url):
        raise ValueError("钉钉群机器人地址格式无效")


def build_batch(rows: list[dict]) -> tuple[dict, int]:
    def envelope(text: str) -> dict:
        return {
            "msgtype": "markdown",
            "markdown": {"title": "二手房降价", "text": text.replace("\n", "  \n")},
        }

    return _pack(rows, envelope)


def send(client: httpx.Client, url: str, payload: dict, secret: str = "") -> None:
    try:
        validate_webhook(url)
        if secret:
            # 每次发送重新计算，重试时不复用旧时间戳。
            stamp = str(int(time.time() * 1000))
            digest = hmac.digest(secret.encode(), f"{stamp}\n{secret}".encode(), "sha256")
            url += "&" + urlencode({"timestamp": stamp, "sign": base64.b64encode(digest)})
    except (ValueError, TypeError, AttributeError):
        raise DeliveryError("钉钉群机器人地址或加签设置无效") from None
    _post(client, url, payload, "钉钉")
