"""企业微信群机器人降价通知。"""

import json
import re
import unicodedata
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx

_BEIJING = timezone(timedelta(hours=8))
_WEBHOOK = re.compile(r"https://qyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key=[A-Za-z0-9_-]+")
_MARKUP = str.maketrans({c: chr(ord(c) + 0xFEE0) for c in r"!*#&<>[]()_`\~|:"})


class DeliveryError(Exception):
    """可记录到日志的发送错误，不含机器人密钥或响应正文。"""


def validate_webhook(url: str) -> None:
    if not isinstance(url, str) or not _WEBHOOK.fullmatch(url):
        raise ValueError("企业微信群机器人地址格式无效")


def _label(value: str, limit: int) -> str:
    text = " ".join(value.split())
    text = "".join(c for c in text if not unicodedata.category(c).startswith("C"))
    return (text if len(text) <= limit else text[:limit] + "…").translate(_MARKUP)


def _link(url: str, label: str) -> str:
    # 只允许贝壳域名和安全的链接字符，防止外部数据闭合链接后插入额外内容。
    if re.fullmatch(r"https://(?:[A-Za-z0-9_-]+\.)*ke\.com/[^()\s<>\\]*", url):
        encoded = quote(url, safe=":/?#=&%+,-._~")
        if len(encoded) <= 2048:
            return f"[{label}]({encoded})"
    return label


def _wan(yuan: int) -> str:
    return f"{yuan / 10_000:.4f}".rstrip("0").rstrip(".")


def _format_row(row: dict) -> str:
    title = " ".join(filter(None, (
        _label(row["city"], 20), _label(row["district"], 20), _label(row["title"], 60)
    ))) or "二手房"
    identifier = row["listing_id"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", identifier):
        identifier = _label(identifier, 80)
    link = _link(row["url"], "编号 " + identifier)
    old, new = row["old_yuan"], row["price_yuan"]
    drop = old - new
    percent = f"{drop / old:.2%}" if drop * 10_000 >= old else "不足 0.01%"
    changed = row["changed_at"]
    timestamp = row["received_at"] if changed is None else changed
    label = "发现时间" if changed is None else "调价时间"
    when = datetime.fromtimestamp(timestamp, _BEIJING)
    return (
        f"**{title}**　{link}\n"
        f"{_wan(old)} → {_wan(new)} 万元，降 {_wan(drop)} 万元（{percent}）\n"
        f"{label} {when:%Y-%m-%d %H:%M:%S}"
    )


def _pack(rows: list[dict], envelope: Callable[[str], dict]) -> tuple[dict, int]:
    """保持输入顺序，将完整的房源消息装入一批。"""
    if not rows:
        return {}, 0
    content = "## 二手房降价提醒（北京时间）"
    count = 0
    for row in rows:
        candidate = content + "\n\n" + _format_row(row)
        payload = envelope(candidate)
        if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > 4000:
            if count == 0:
                raise ValueError("单条房源通知过长")
            break
        content = candidate
        count += 1
    return envelope(content), count


def build_batch(rows: list[dict]) -> tuple[dict, int]:
    return _pack(rows, lambda text: {"msgtype": "markdown", "markdown": {"content": text}})


def send(client: httpx.Client, url: str, payload: dict) -> None:
    try:
        validate_webhook(url)
    except ValueError:
        raise DeliveryError("企业微信群机器人地址格式无效") from None
    _post(client, url, payload, "企业微信")


def _post(client: httpx.Client, url: str, payload: dict, channel: str) -> None:
    """仅向已校验的地址发送，禁止重定向及输出含密钥的请求异常。"""
    try:
        response = client.post(url, json=payload, follow_redirects=False)
        response.raise_for_status()
        result = response.json()
    except httpx.HTTPStatusError as exc:
        message = f"{channel}响应状态异常（{exc.response.status_code}）"
    except Exception:
        # 传输层、客户端钩子和响应解析均可能将完整请求地址带入异常。
        message = f"{channel}请求失败或响应格式无效"
    else:
        code = result.get("errcode") if isinstance(result, dict) else None
        if type(code) in (int, float) and code == 0:
            return
        message = f"{channel}未确认发送成功"
        if type(code) is int and 0 < abs(code) <= 999_999:
            message += f"（错误码 {code}）"
    raise DeliveryError(message)
