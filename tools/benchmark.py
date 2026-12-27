"""在临时目录生成全量表并模拟接收增量，禁止调用真实外部服务。"""

import csv
import tempfile
import time
from datetime import datetime
from pathlib import Path

import httpx

from monitor.model import BEIJING, Settings
from monitor.runtime import deliver
from monitor.sources import import_file, pull
from monitor.store import Store


def main():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        path = root / "测试.csv"
        store = Store(Settings(
            data=root, webhook="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=mock",
            ding_url="https://oapi.dingtalk.com/robot/send?access_token=mock",
            feed_url="https://data.invalid/events",
        ))
        now = time.time()
        for round_no in range(2):
            stamp = datetime.fromtimestamp(now-300+round_no*60, BEIJING).isoformat()
            with path.open("w",encoding="utf-8-sig",newline="") as out:
                writer = csv.writer(out)
                writer.writerow(["房源编号","城市","区域","小区","总价元","采集时间"])
                for index in range(80000):
                    price = 1800000 + index - (100000 if round_no and index%10000==0 else 0)
                    writer.writerow([str(index),"合肥","蜀山区","模拟小区",price,stamp])
            start = time.perf_counter()
            stats = import_file(store,path,now)
            elapsed = time.perf_counter()-start
            assert stats["updated"]==80000 and stats["drops"]==8*round_no
            print(f"第 {round_no+1} 轮，读取、校验、比价、入库 80000 套，降价 {stats['drops']} 套，耗时 {elapsed:.3f} 秒")

        calls = []
        def handler(request):
            if request.method=="GET":
                return httpx.Response(200,json={"next_cursor":"1","items":[{
                    "city":"合肥","listing_id":"51788","price_yuan":1700000,
                    "changed_at":datetime.now(BEIJING).isoformat(),
                }]})
            calls.append(request.url.host)
            return httpx.Response(200,json={"errcode":0})

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            start = time.perf_counter()
            pull(store,client)
            print(f"已有 80000 套时，单条模拟增量读取至入队 {(time.perf_counter()-start)*1000:.2f} 毫秒")
            assert store.summary()["pending"]==9
            for channel in ("wx","ding"):
                deliver(store,channel,client)
            assert len(calls)==2 and store.summary()["pending"]==0
            assert store.alerts(1,"","sent")["count"]==9
            print("两路模拟机器人分别确认 9 条，未发起真实网络请求。")


if __name__ == "__main__":
    main()
