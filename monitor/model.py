"""统一使用整数元和带时区的时间。"""

import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator
from typing_extensions import Self

BEIJING = timezone(timedelta(hours=8))
MIN_YUAN = 600_000
MAX_YUAN = 99_990_000
DAY_TARGET = 25
ROOT = Path(__file__).resolve().parent.parent


def is_day(stamp: float) -> bool:
    now = datetime.fromtimestamp(stamp, BEIJING)
    return 450 <= now.hour * 60 + now.minute < 1410


@dataclass(frozen=True)
class Settings:
    data: Path
    city: str = "合肥"
    districts: tuple[str, ...] = ()
    webhook: str = ""
    ding_url: str = ""
    ding_secret: str = ""
    push_token: str = ""
    feed_url: str = ""
    feed_token: str = ""
    list_pages: tuple[str, ...] = ()
    page_seconds: int = 60
    day_seconds: int = 5
    night_seconds: int = 120

    @classmethod
    def load(cls) -> Self:
        from . import dingtalk, wecom

        load_dotenv(ROOT / ".env", encoding="utf-8-sig", interpolate=False)
        settings = cls(
            data=ROOT / os.getenv("DATA_DIR", "data"),
            city=os.getenv("CITY", "合肥").strip().removesuffix("市") or "合肥",
            districts=tuple(x.strip() for x in re.split("[,，]", os.getenv("DISTRICTS", "")) if x.strip()),
            webhook=os.getenv("WX_BOT_URL", "").strip(),
            ding_url=os.getenv("DINGTALK_WEBHOOK", "").strip(),
            ding_secret=os.getenv("DINGTALK_SECRET", "").strip(),
            push_token=os.getenv("PUSH_TOKEN", "").strip(),
            feed_url=os.getenv("FEED_URL", "").strip(),
            feed_token=os.getenv("FEED_TOKEN", "").strip(),
            list_pages=tuple(x.strip() for x in os.getenv("AUTHORIZED_PAGES", "").split(",") if x.strip()),
            page_seconds=int(os.getenv("PAGE_SECONDS", "60")),
            day_seconds=int(os.getenv("DAY_SECONDS", "5")),
            night_seconds=int(os.getenv("NIGHT_SECONDS", "120")),
        )
        if settings.webhook:
            wecom.validate_webhook(settings.webhook)
        if settings.ding_url:
            dingtalk.validate_webhook(settings.ding_url)
        if settings.push_token and (len(settings.push_token) < 24 or not settings.push_token.isascii()):
            raise ValueError("接收令牌至少要有 24 位，建议用随机字母和数字。")
        if settings.feed_url:
            url = urlsplit(settings.feed_url)
            if not url.hostname or url.username or url.password or url.fragment or not (
                url.scheme == "https" or url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")
            ):
                raise ValueError("数据接口须为加密地址或本机地址，凭证请单独设置。")
        if any(not re.fullmatch(
            r"https://(?:m\.ke\.com/[a-z0-9]+|[a-z0-9]+\.ke\.com)/ershoufang(?:/[a-zA-Z0-9_-]*)*", x
        ) for x in settings.list_pages):
            raise ValueError("授权列表请填写贝壳二手房列表完整地址，多个地址用英文逗号分隔。")
        if not re.fullmatch(r"[\u3400-\u9fff]{2,20}", settings.city):
            raise ValueError("请填写中文城市名。")
        if min(settings.day_seconds, settings.night_seconds, settings.page_seconds) < 1:
            raise ValueError("拉取间隔最短 1 秒。")
        return settings


class Listing(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    listing_id: str = Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")
    city: str = Field(min_length=1, max_length=30)
    district: str = Field(default="", max_length=40)
    title: str = Field(default="", max_length=120)
    url: str = Field(default="", max_length=512)
    price_yuan: int = Field(strict=True, gt=0, le=10**12)
    old_yuan: int | None = Field(None, strict=True, gt=0, le=10**12)
    changed_at: AwareDatetime | None = None
    observed_at: AwareDatetime | None = None

    @field_validator("city")
    @classmethod
    def clean_city(cls, city: str) -> str:
        city = city.removesuffix("市")
        if not city:
            raise ValueError("城市不能为空。")
        return city

    @field_validator("url")
    @classmethod
    def check_link(cls, url: str) -> str:
        if url and not re.fullmatch(r"https://(?:[\w-]+\.)*ke\.com/[^()\s<>\\]*", url, re.ASCII):
            raise ValueError("仅支持贝壳详情链接。")
        return url

    @field_validator("changed_at", "observed_at", mode="before")
    @classmethod
    def require_date(cls, value):
        if value is not None and not isinstance(value, datetime) and (
            not isinstance(value, str) or not re.match(r"^\d{4}-\d\d-\d\d[T ]", value)
        ):
            raise ValueError("请传入含时区的日期时间。")
        return value

    @model_validator(mode="after")
    def check_time(self) -> Self:
        if not self.changed_at and not self.observed_at:
            raise ValueError("请提供调价时间或采集时间。")
        if self.old_yuan is not None and not self.changed_at:
            raise ValueError("带原价的事件须有实际调价时间。")
        for dt in (self.observed_at, self.changed_at):
            if dt and not 0 < dt.timestamp() <= time.time() + 1:
                raise ValueError("时间应在有效范围内，请检查时区及系统时钟。")
        if self.changed_at and self.observed_at and self.changed_at > self.observed_at:
            raise ValueError("调价时间不能晚于采集时间。")
        return self

    @property
    def stamp(self) -> float:
        return (self.changed_at or self.observed_at).timestamp()


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[Listing] = Field(max_length=5000)


class Page(Batch):
    next_cursor: str = Field(max_length=2048)
    has_more: bool = Field(default=False, strict=True)
