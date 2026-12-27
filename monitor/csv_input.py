"""逐行导入房源，统一价格单位和时间格式。"""

import codecs
import csv
import io
import re
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO

_BEIJING = timezone(timedelta(hours=8))
_COLUMNS = {
    "房源编号": "listing_id", "城市": "city", "区域": "district",
    "小区或标题": "title", "小区": "title", "标题": "title", "链接": "url",
    "总价元": "price_yuan", "总价万元": "price_wan",
    "原价元": "old_yuan", "原价万元": "old_wan",
    "采集时间": "observed_at", "调价时间": "changed_at",
}
_COLUMNS.update({key: key for key in _COLUMNS.values()})
_REQUIRED = {"listing_id": "房源编号", "city": "城市", "price_yuan": "总价"}
_TIMES = {"observed_at": "采集时间", "changed_at": "调价时间"}


def _encoding(source: BinaryIO) -> str:
    # 分块判别，避免首行全是英文时把后面的中文按错误编码读取。
    prefix = source.read(3)
    if prefix.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    if prefix == codecs.BOM_UTF8:
        return "utf-8-sig"
    source.seek(0)
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        while block := source.read(65536):
            decoder.decode(block)
        decoder.decode(b"", final=True)
        return "utf-8"
    except UnicodeDecodeError:
        return "gb18030"


def _columns(header: list[str]) -> tuple[list[str], set[str]]:
    names, in_wan = [], set()
    for index, cell in enumerate(header, 1):
        name = _COLUMNS.get(re.sub(r"[()（）\s]", "", cell.lower()))
        if not name:
            raise ValueError(f"第{index}列表头无法识别，请按模板填写，价格须标明元或万元")
        if name.endswith("_wan"):
            name = name.removesuffix("_wan") + "_yuan"
            in_wan.add(name)
        if name in names:
            raise ValueError(f"第{index}列与前面的列重复，每项价格只能选一种单位")
        names.append(name)
    for key, label in _REQUIRED.items():
        if key not in names:
            raise ValueError(f"缺少{label}列")
    if not _TIMES.keys() & set(names):
        raise ValueError("缺少采集时间或调价时间列")
    return names, in_wan


def _price(value: str, in_wan: bool, label: str) -> int:
    if in_wan:
        if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,4})?", value):
            raise ValueError(f"{label}按万元填写，最多保留四位小数，不要附加单位")
        whole, _, fraction = value.partition(".")
        yuan = int(whole) * 10000 + int(fraction.ljust(4, "0"))
    else:
        if not re.fullmatch(r"[0-9]{1,13}", value):
            raise ValueError(f"{label}按整数元填写，不要附加单位")
        yuan = int(value)
    if not 0 < yuan <= 10**12:
        raise ValueError(f"{label}超出范围，请检查单位并填写正数")
    return yuan


def _time(value: str, label: str) -> str:
    try:
        if "/" in value:
            fmt = "%Y/%m/%d %H:%M" + (":%S" if value.count(":") == 2 else "")
            stamp = datetime.strptime(value, fmt)
        else:
            if not re.fullmatch(
                r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d(?::\d\d(?:\.\d{1,6})?)?(?:Z|[+-]\d\d:?[0-5]\d)?",
                value,
            ):
                raise ValueError
            stamp = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{label}无效，请按年-月-日 时:分:秒填写") from None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=_BEIJING)
    return stamp.isoformat()


def _record(row: list[str], names: list[str], in_wan: set[str]) -> dict:
    if len(row) > len(names):
        raise ValueError("数据列多于表头，含逗号的内容请用双引号包住")
    item = {key: cell.strip() for key, cell in zip(names, row) if cell.strip()}
    for key, label in _REQUIRED.items():
        if key not in item:
            raise ValueError(f"{label}不能为空")
    if "old_yuan" in item and "changed_at" not in item:
        raise ValueError("填写原价时必须同时填写调价时间")
    if not _TIMES.keys() & item.keys():
        raise ValueError("采集时间和调价时间至少填写一项")
    for key, label in _TIMES.items():
        if key in item:
            item[key] = _time(item[key], label)
    for key, label in (("price_yuan", "总价"), ("old_yuan", "原价")):
        if key in item:
            item[key] = _price(item[key], key in in_wan, label)
    return item


def read_csv(path: Path) -> Iterator[dict]:
    """按文件顺序返回房源，错误定位到原始文件中的行，不回显内容。"""
    with path.open("rb") as source:
        encoding = _encoding(source)
        source.seek(0)
        with io.TextIOWrapper(source, encoding=encoding, newline="") as stream:
            reader = csv.reader(stream, strict=True)
            line = 1
            try:
                names, in_wan = _columns(next(reader, []))
                while True:
                    line = reader.line_num + 1
                    row = next(reader, None)
                    if row is None:
                        return
                    if any(cell.strip() for cell in row):
                        yield _record(row, names, in_wan)
            except UnicodeDecodeError as exc:
                line = reader.line_num + 1 + exc.object[:exc.start].count(b"\n")
                raise ValueError(f"第{line}行文件编码无效，请重新导出表格") from None
            except csv.Error:
                raise ValueError(f"第{line}行格式错误，请检查引号和单元格长度") from None
            except ValueError as exc:
                raise ValueError(f"第{line}行{exc}") from None
