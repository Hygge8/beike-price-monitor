"""监控调度与本地配置。每个发送渠道单独消费，互不阻塞。"""

import json
import logging
import os
import secrets
import threading
import time
from dataclasses import replace

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import dingtalk, wecom
from .model import Settings, is_day
from .sources import pull, read_authorized_page
from .store import Store

LOG = logging.getLogger("monitor")


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    city: str = Field(pattern=r"^[\u3400-\u9fff]{2,20}$")
    wx: bool
    ding: bool
    webhook: str = Field(default="", max_length=512)
    ding_url: str = Field(default="", max_length=512)
    ding_secret: str = Field(default="", max_length=256)
    clear_secret: bool = False


def deliver(store: Store, channel: str, client: httpx.Client, now=time.time) -> float:
    rows, wait = store.reserve(channel, now())
    if not rows:
        return wait or 0.5
    sender = wecom if channel == "wx" else dingtalk
    payload, count = sender.build_batch(rows)
    try:
        if channel == "wx":
            wecom.send(client, store.cfg.webhook, payload)
        else:
            dingtalk.send(client, store.cfg.ding_url, payload, store.cfg.ding_secret)
    except wecom.DeliveryError as exc:
        store.finish(channel, rows[:count], now(), str(exc))
    else:
        store.finish(channel, rows[:count], now())
    return 0.1


class Runtime:
    def __init__(self, cfg: Settings):
        self.initial = cfg
        cfg.data.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.file = cfg.data / "settings.json"
        self.lock = threading.RLock()
        saved = json.loads(self.file.read_text("utf8")) if self.file.exists() else {}
        token = cfg.push_token or saved.get("push_token") or secrets.token_urlsafe(32)
        cfg = replace(cfg, push_token=token)
        if saved.get("city"):
            cfg = self._updated(cfg, Preferences.model_validate(saved["options"]))
        self.store = Store(cfg)
        if not self.file.exists():
            self._save({"push_token":token} if not self.initial.push_token else {})
        elif not self.initial.push_token and not saved.get("push_token"):
            self._save({**saved, "push_token":token})
        self.shutdown = threading.Event()
        self.jobs = []
        self.signals = {key:threading.Event() for key in ("wx","ding","feed","page")}

    def _updated(self, cfg, form):
        city = form.city.removesuffix("市")
        if len(city) < 2:
            raise ValueError("请填写完整的城市名。")
        wx = (form.webhook or cfg.webhook) if form.wx else ""
        ding = (form.ding_url or cfg.ding_url) if form.ding else ""
        secret = "" if form.clear_secret or not ding else form.ding_secret or cfg.ding_secret
        if form.wx:
            wecom.validate_webhook(wx)
        if form.ding:
            dingtalk.validate_webhook(ding)
        return replace(
            cfg, city=city, webhook=wx, ding_url=ding, ding_secret=secret,
            districts=self.initial.districts if city == self.initial.city else (),
            list_pages=self.initial.list_pages if city == self.initial.city else (),
        )

    def _save(self, values):
        temp = self.file.with_suffix(".tmp")
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf8") as output:
            json.dump(values, output, ensure_ascii=False)
        os.replace(temp, self.file)

    def configure(self, form: Preferences):
        with self.lock:
            cfg = self._updated(self.store.cfg, form)
            store = Store(cfg)
            values = {"city":cfg.city, "options":dict(
                city=cfg.city, wx=bool(cfg.webhook), ding=bool(cfg.ding_url),
                webhook=cfg.webhook, ding_url=cfg.ding_url, ding_secret=cfg.ding_secret,
            )}
            if not self.initial.push_token:
                values["push_token"] = cfg.push_token
            self._save(values)
            self.store = store
            self.wake_all()

    def wake_all(self):
        for signal in self.signals.values():
            signal.set()

    def start(self):
        self.shutdown.clear()
        for name in self.signals:
            job = threading.Thread(target=self._run, args=(name,), daemon=True, name=name)
            job.start()
            self.jobs.append(job)

    def stop(self):
        self.shutdown.set()
        self.wake_all()
        for job in self.jobs:
            job.join(10)
        self.jobs.clear()

    def _run(self, name):
        signal = self.signals[name]
        active = None
        until = 0
        with httpx.Client(timeout=httpx.Timeout(5, connect=3), trust_env=False) as client:
            while not self.shutdown.is_set():
                signal.clear()
                store = self.store
                cfg = store.cfg
                if store is not active:
                    page_index = 0
                    next_pull = 0
                    paused = False
                    active = store
                now = time.time()
                day = is_day(now)
                delay = 60
                try:
                    if name in store.channels:
                        if until > now:
                            delay = until - now
                        else:
                            delay = deliver(store, name, client)
                            if delay == 0.1:
                                until = time.time() + 3.1
                    elif name == "feed" and cfg.feed_url:
                        # 夜间间隔再长也在早上七点半恢复白天调度。
                        period = cfg.day_seconds if day else cfg.night_seconds
                        if now >= next_pull or (day and next_pull > now + period):
                            more = pull(store, client)
                            next_pull = time.time() + (0.1 if more else period)
                        delay = min(max(0.05, next_pull - time.time()), 1)
                    elif name == "page" and cfg.list_pages and not paused:
                        period = cfg.page_seconds if day else max(cfg.page_seconds, cfg.night_seconds)
                        if now >= next_pull or (day and next_pull > now + period):
                            read_authorized_page(store, client, cfg.list_pages[page_index])
                            page_index = (page_index + 1) % len(cfg.list_pages)
                            next_pull = time.time() + period
                        delay = min(max(0.05, next_pull - time.time()), 1)
                except Exception as exc:
                    # 异常对象及请求地址可能含凭证，只记类型和安全的提示语。
                    LOG.warning("后台任务异常（%s）", type(exc).__name__)
                    if name == "page":
                        paused = True
                        reason = "列表读取已暂停，请检查页面权限、城市和格式，修复后重新保存设置。"
                    elif name == "feed":
                        reason = "增量接口返回格式或进度无效。" if isinstance(exc,(ValueError,ValidationError)) else "增量接口暂不可用。"
                    else:
                        reason = "发送任务异常，等待重试。"
                    try:
                        store.record_error(name, reason)
                    except Exception:
                        LOG.error("无法写入任务状态，请检查存储。")
                    delay = max(5, cfg.day_seconds if day else cfg.night_seconds)
                signal.wait(delay)
