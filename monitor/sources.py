"""房源表和可见网页快照按采集时间比价，授权增量源支持断点续传。"""

import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from pydantic import ValidationError

from .csv_input import read_csv
from .model import BEIJING, Listing, Page
from .store import Store


def csv_items(path: Path):
    for n, row in enumerate(read_csv(path), 2):
        try:
            yield Listing.model_validate(row)
        except ValidationError as exc:
            raise ValueError(f"第 {n} 行数据不合要求，请检查编号、时间、价格及贝壳链接。") from exc


def parse_page(html: str, city: str, when: float, source_url="") -> list[Listing]:
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(strip=True) if soup.title else ""
    if not title.lstrip("【").startswith(city + "二手房"):
        raise ValueError("列表标题与监控城市不符或页面要求验证。")
    # 保存的网页优先从城市导航确定站点，不使用脚本或跟踪属性。
    path = urlsplit(source_url).path
    if not path:
        for a in soup.select('a[href*="/ershoufang"]'):
            href = urlsplit(a["href"])
            if href.hostname in (None, "m.ke.com") and re.match(r"^/[a-z0-9]+/ershoufang", href.path):
                path = href.path
                break
    code = re.match(r"^/([a-z0-9]+)/ershoufang", path)
    received = datetime.fromtimestamp(when, BEIJING)
    results = {}
    nodes = soup.select(".kem__house-tile-ershou[data-id], .sellListContent li.clear, .sellListContent li.listItem")
    for node in nodes:
        link = node.select_one("a[href*='/ershoufang/']")
        if not link:
            link = node.find_parent("a")
        href = link.get("href", "").strip() if link else ""
        match = re.search(r"/ershoufang/([0-9]+)\.html", href)
        number = node.get("data-id") or (match[1] if match else "")
        if not number.isdigit():
            continue
        if href and match and match[1] == number:
            url = urljoin(source_url or "https://m.ke.com/", href).split("?")[0]
        elif code:
            url = f"https://m.ke.com/{code[1]}/ershoufang/{number}.html"
        else:
            url = ""
        price = node.select_one(".price-total, .totalPrice, .totalPrice2")
        if not price:
            continue
        amount = re.fullmatch(r"([0-9]{1,8})(?:\.([0-9]{1,4}))?万(?:元)?", price.get_text(strip=True))
        if not amount:
            continue
        description = node.select_one(".house-desc, .positionInfo a, .house-title, .title")
        name = description.get_text(" ", strip=True) if description else ""
        if "/" in name:
            parts = name.split("/")
            name = " · ".join([parts[-1], *parts[:2]])
        item = Listing(
            city=city, listing_id=number, url=url, title=name[:120],
            price_yuan=int(amount[1])*10000 + int((amount[2] or "").ljust(4, "0")),
            observed_at=received,
        )
        if number in results and results[number].price_yuan != item.price_yuan:
            raise ValueError("网页内同一房源有多个价格，请检查列表。")
        results[number] = item
    if not results:
        raise ValueError("未找到可识别的房源编号与总价，请检查页面或验证提示。")
    return list(results.values())


def import_file(store: Store, path: Path, when: float):
    if path.suffix.lower() == ".csv":
        items = csv_items(path)
    else:
        if path.stat().st_size > 12 * 1024 * 1024:
            raise ValueError("单个网页文件请控制在 12 兆以内。")
        items = parse_page(path.read_text(encoding="utf-8-sig"), store.cfg.city, when)
    return store.ingest(items, "file")


def pull(store: Store, client: httpx.Client) -> bool:
    cfg = store.cfg
    cursor = store.cursor()
    headers = {"Authorization": "Bearer " + cfg.feed_token} if cfg.feed_token else {}
    url = httpx.URL(cfg.feed_url).copy_merge_params({"cursor":cursor, "city":cfg.city, "limit":5000})
    response = client.get(url, headers=headers, follow_redirects=False)
    response.raise_for_status()
    now = time.time()
    page = Page.model_validate_json(response.content)
    if (page.items or page.has_more) and (not page.next_cursor or cursor == page.next_cursor):
        raise ValueError("拉取进度未前进，请检查增量接口。")
    if cursor and not page.next_cursor:
        raise ValueError("增量接口意外清空进度，请检查返回内容。")
    store.ingest(page.items, "feed", cursor=page.next_cursor, received_at=now)
    return page.has_more


def read_authorized_page(store: Store, client: httpx.Client, url: str):
    # 只访问明确配置的列表。关闭跳转，无登录、代理切换或验证流程。
    client.cookies.clear()
    response = client.get(url, follow_redirects=False)
    response.raise_for_status()
    if len(response.content) > 12 * 1024 * 1024:
        raise ValueError("列表响应过大。")
    now = time.time()
    rows = parse_page(response.text, store.cfg.city, now, url)
    return store.ingest(rows, "page", received_at=now)
