"""验证房源模板、表格编码和价格换算。"""

import io
import unittest
from pathlib import Path
from unittest.mock import Mock

from monitor.csv_input import read_csv

_HEADER = "房源编号,城市,总价万元,采集时间\n"
_TIME = "2025-06-01 07:30:00"


def _rows(content: str | bytes, encoding: str = "utf-8"):
    path = Mock(spec=Path)
    path.open.return_value = io.BytesIO(content.encode(encoding) if isinstance(content, str) else content)
    return read_csv(path)


class CsvInputTests(unittest.TestCase):
    def test_template(self):
        template = Path(__file__).resolve().parents[1] / "examples" / "房源模板.csv"
        self.assertEqual(list(read_csv(template)), [])
        data = template.read_bytes() + (
            '0012,武汉,武昌区,"示例,小区",https://wh.ke.com/ershoufang/0012.html,'
            '60.0001,100.5,2025/6/1 7:30,2025-05-31T23:29:59Z\n'
        ).encode()
        self.assertEqual(list(_rows(data)), [{
            "listing_id": "0012", "city": "武汉", "district": "武昌区", "title": "示例,小区",
            "url": "https://wh.ke.com/ershoufang/0012.html",
            "price_yuan": 600001, "old_yuan": 1005000,
            "observed_at": "2025-06-01T07:30:00+08:00",
            "changed_at": "2025-05-31T23:29:59+00:00",
        }])

    def test_encodings_and_english_header(self):
        for encoding in ("utf-8", "utf-8-sig", "utf-16", "gbk", "gb18030"):
            with self.subTest(encoding=encoding):
                data = "listing_id,city,price_yuan,old_yuan,changed_at,title\n" \
                       " 001 , 济南 ,99990000,100000000,2025-06-01T11:01:03.123+09:00,\n"
                self.assertEqual(list(_rows(data, encoding)), [{
                    "listing_id": "001", "city": "济南",
                    "price_yuan": 99990000, "old_yuan": 100000000,
                    "changed_at": "2025-06-01T11:01:03.123000+09:00",
                }])

    def test_optional_fields_and_mixed_units(self):
        data = "房源编号,城市,总价（元）,原价(万元),调价时间,采集时间\n" \
               f"1,深圳,600000,70,{_TIME},\n\n2,深圳,600001,,,{_TIME}"
        first, second = _rows(data, "gb18030")
        self.assertEqual(first["price_yuan"], 600000)
        self.assertEqual(first["old_yuan"], 700000)
        self.assertNotIn("changed_at", second)
        self.assertNotIn("old_yuan", second)
        self.assertEqual(second["observed_at"], "2025-06-01T07:30:00+08:00")

    def test_bad_headers(self):
        for header in ("", "城市,总价万元,采集时间", "房源编号,城市,总价,采集时间",
                       "房源编号,城市,总价元", "房源编号,城市,总价万元,price_yuan,采集时间"):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, "^第1行"):
                list(_rows(header))

    def test_bad_values(self):
        for row in (f",杭州,60,{_TIME}", f"1,,60,{_TIME}", f"1,杭州,,{_TIME}",
                    "1,杭州,60,", "1,杭州,60,2025-06-01", "1,杭州,60,2025-13-01 12:30",
                    f"1,杭州,60,{_TIME},多余", '1,杭州,60,"引号未闭合'):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, "^第2行"):
                list(_rows(_HEADER + row))
        with self.assertRaisesRegex(ValueError, "^第2行.*调价时间"):
            list(_rows(_HEADER.rstrip() + f",原价元\n1,杭州,60,{_TIME},700000"))

    def test_bad_units(self):
        for unit, values in (("元", ["+600000", "60.5", "60万", "6e5", "零", "0"]),
                             ("万元", ["60.00001", "60万", "1e2", "0.0000", "-1", "100000001"])):
            for value in values:
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, "^第2行.*总价"):
                    list(_rows(_HEADER.replace("万元", unit) + f"1,杭州,{value},{_TIME}"))

    def test_streaming_and_error_location(self):
        rows = _rows(_HEADER + f'1,杭州,60,{_TIME}\n\n"编号\n内容",杭州,秘密内容,{_TIME}\n')
        self.assertEqual(next(rows)["listing_id"], "1")
        with self.assertRaisesRegex(ValueError, "^第4行") as caught:
            next(rows)
        self.assertNotIn("秘密内容", str(caught.exception))
        with self.assertRaisesRegex(ValueError, "^第2行.*编码"):
            list(_rows(_HEADER.encode("utf-8-sig") + b"\xff"))


if __name__ == "__main__":
    unittest.main()
