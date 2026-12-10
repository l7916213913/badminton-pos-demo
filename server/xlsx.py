"""讀 Excel（.xlsx）第一個工作表，轉成「條碼,名稱,分類,售價」文字，交給商品匯入檢查。只用標準函式庫。"""
import io
import re
import zipfile
import xml.etree.ElementTree as ET

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def _col(ref):
    letters = re.match(r"[A-Z]+", ref).group(0)
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n - 1


def _number_text(value):
    """Excel 把條碼存成數字時可能變成 4710000000001.0 或 4.71E+12，轉回整數字串。"""
    try:
        f = float(value)
    except ValueError:
        return value
    return str(int(f)) if f.is_integer() else value


def read_rows(data):
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("這不是 Excel（.xlsx）檔案")
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
            shared.append("".join(t.text or "" for t in si.iter(f"{{{NS['m']}}}t")))
    workbook = ET.fromstring(z.read("xl/workbook.xml"))
    first = workbook.find("m:sheets/m:sheet", NS)
    target = "xl/worksheets/sheet1.xml"
    if first is not None and "xl/_rels/workbook.xml.rels" in z.namelist():
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        for rel in rels:
            if rel.get("Id") == first.get(REL_NS):
                t = rel.get("Target").lstrip("/")
                target = t if t.startswith("xl/") else "xl/" + t
    sheet = ET.fromstring(z.read(target))
    rows = []
    for row in sheet.iter(f"{{{NS['m']}}}row"):
        cells = {}
        for c in row.findall("m:c", NS):
            kind, v = c.get("t"), c.find("m:v", NS)
            if kind == "s" and v is not None:
                text = shared[int(v.text)]
            elif kind == "inlineStr":
                text = "".join(t.text or "" for t in c.iter(f"{{{NS['m']}}}t"))
            elif v is not None:
                text = _number_text(v.text or "")
            else:
                text = ""
            cells[_col(c.get("r"))] = text.strip()
        if cells:
            rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
    return rows


def to_import_text(data):
    """回傳給 service.import_products 的文字；只取前 4 欄。"""
    lines = []
    for r in read_rows(data):
        cells = (r + ["", "", "", ""])[:4]
        if any(cells):
            lines.append(",".join(c.replace(",", "，") for c in cells))
    return "\n".join(lines)
