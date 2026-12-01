"""主機清單 Excel 範本：產生範本（含下拉選單與欄位說明）與嚴格格式檢查的匯入解析。

範本格式由 COLUMNS 定義；匯入時工作表名稱與表頭必須與範本一致。
重新產生 repo 內的範本與範例檔：python -m app_pages.inventory_io
"""
import ipaddress
import re
from io import BytesIO

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

TEMPLATE_VERSION = "v1"
SHEET, GUIDE = "主機清單", "欄位說明"
MAX_ROWS = 5000  # 下拉選單套用的列數
OS_OPTIONS = ["Windows", "Linux", "其他"]
# (表頭, 欄位, 必填, 格式, 範例, 說明, 欄寬)
COLUMNS = [
    ("主機名稱", "host", True, "英文字母開頭，可含英數字、- 與 _，最多 40 字", "PROD01",
     "需與 Agent 回報的 host 相同；不分大小寫，匯入後轉為大寫", 16),
    ("群組", "group", False, "英數字、- 與 _，最多 20 字", "PROD",
     "留白時取主機名稱開頭的英文字母（PROD01 → PROD）；監控門檻依群組套用", 12),
    ("IP 位址", "ip", False, "IPv4 或 IPv6", "10.1.2.11", "供值班查詢", 16),
    ("作業系統", "os", False, "下拉選單：Windows／Linux／其他", "Linux", "", 12),
    ("用途說明", "description", False, "最多 200 字", "訂單服務 API", "", 30),
    ("負責人", "owner", False, "最多 50 字", "王小明", "異常時的聯絡窗口", 12),
]
HEADERS = [c[0] for c in COLUMNS]
# 範例檔內容：示範「群組留白（依名稱判斷）」與「指定群組」兩種寫法，可直接匯入試用
EXAMPLE_ROWS = [
    {"host": "PROD01", "group": "", "ip": "10.1.1.11", "os": "Linux", "description": "訂單服務 API", "owner": "王小明"},
    {"host": "PROD02", "group": "", "ip": "10.1.1.12", "os": "Linux", "description": "訂單服務 API", "owner": "王小明"},
    {"host": "PROD03", "group": "", "ip": "10.1.1.13", "os": "Linux", "description": "會員服務 API", "owner": "王小明"},
    {"host": "DB01", "group": "", "ip": "10.1.2.21", "os": "Linux", "description": "PostgreSQL 主庫", "owner": "陳大華"},
    {"host": "DB02", "group": "", "ip": "10.1.2.22", "os": "Linux", "description": "PostgreSQL 備庫", "owner": "陳大華"},
    {"host": "NGX01", "group": "", "ip": "10.1.0.5", "os": "Linux", "description": "對外 Nginx 閘道", "owner": "林小美"},
    {"host": "NGX02", "group": "", "ip": "10.1.0.6", "os": "Linux", "description": "對外 Nginx 閘道", "owner": "林小美"},
    {"host": "RPTSRV01", "group": "REPORT", "ip": "10.1.3.31", "os": "Windows", "description": "報表服務（IIS）",
     "owner": "張志明"},
    {"host": "RPTSRV02", "group": "REPORT", "ip": "10.1.3.32", "os": "Windows", "description": "報表服務（IIS）",
     "owner": "張志明"},
]
HOST_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,39}$")
GROUP_RE = re.compile(r"^[A-Za-z0-9_-]{0,20}$")
HEAD_FILL = PatternFill("solid", fgColor="1F4E78")


def build_template(rows: list[dict] | None = None) -> bytes:
    """產生主機清單範本；傳入 rows 時填入現有清單（作為匯出檔，可修改後再匯入）。"""
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET
    ws.append([f"{h}*" if req else h for h, _, req, *_ in COLUMNS])
    for i, (_, _, req, fmt, _, _, width) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=i)
        cell.font = Font(bold=True, color="FFC7CE" if req else "FFFFFF")
        cell.fill, cell.alignment = HEAD_FILL, Alignment(horizontal="center")
        letter = cell.column_letter
        ws.column_dimensions[letter].width = width
        ws.column_dimensions[letter].number_format = "@"  # 文字格式：避免 Excel 自動轉成數字或日期
    for row in rows or []:
        ws.append([row.get(key, "") for _, key, *_ in COLUMNS])
    ws.freeze_panes = "A2"
    col = ws.cell(row=1, column=[c[1] for c in COLUMNS].index("os") + 1).column_letter
    dv = DataValidation(type="list", formula1=f'"{",".join(OS_OPTIONS)}"', allow_blank=True, showErrorMessage=True,
                        errorTitle="格式錯誤", error=f"請從下拉選單選擇：{'／'.join(OS_OPTIONS)}")
    dv.add(f"{col}2:{col}{MAX_ROWS + 1}")
    ws.add_data_validation(dv)

    guide = wb.create_sheet(GUIDE)
    guide.append([f"主機清單匯入範本（{TEMPLATE_VERSION}）"])
    guide["A1"].font = Font(bold=True, size=14)
    for note in ["1. 請在「主機清單」工作表填寫，一列一台主機；請勿修改工作表名稱與表頭。",
                 "2. 表頭有 * 的欄位為必填；主機名稱不可重複。",
                 "3. 任一列格式錯誤時整份檔案不會匯入，系統會列出錯誤的列號，修正後重新上傳即可。",
                 "4. 匯入方式：「合併更新」新增或更新列出的主機；「完全取代」以本次清單為準，移除未列出的主機。",
                 "5. 清單中的主機都會被監控；匯入後尚未回報的主機顯示「尚未回報」，超過失聯門檻仍未回報即告警。"]:
        guide.append([note])
    guide.append([])
    guide.append(["欄位", "必填", "格式", "範例", "說明"])
    for cell in guide[guide.max_row]:
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), HEAD_FILL
    for header, _, req, fmt, example, desc, _ in COLUMNS:
        guide.append([header, "是" if req else "", fmt, example, desc])
    for letter, width in zip("ABCDE", (14, 6, 40, 16, 60)):
        guide.column_dimensions[letter].width = width
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _text(value) -> str:
    """儲存格內容轉文字（數字型的 10 不會變成 10.0）。"""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def parse_workbook(data: bytes) -> tuple[list[dict], list[str]]:
    """解析上傳的範本：回傳 (主機清單, 錯誤訊息)。有任何錯誤時應整份拒絕匯入。"""
    try:
        wb = load_workbook(BytesIO(data), read_only=True, data_only=True)
    except Exception:  # 非 xlsx、檔案損毀或加密
        return [], ["無法讀取檔案，請確認是 .xlsx 格式（可先下載範本再填寫）。"]
    if SHEET not in wb.sheetnames:
        return [], [f"找不到「{SHEET}」工作表，請使用系統提供的範本，且不要修改工作表名稱。"]
    rows = list(wb[SHEET].iter_rows(values_only=True))
    if not rows:
        return [], ["「主機清單」工作表是空的。"]
    header = [_text(v).rstrip("*").strip() for v in rows[0]]
    while header and not header[-1]:
        header.pop()
    if header != HEADERS:
        return [], [f"表頭與範本不一致。應為：{'、'.join(HEADERS)}；實際為：{'、'.join(header) or '（空白）'}。"]

    hosts, errors, seen = [], [], {}
    for line, values in enumerate(rows[1:], start=2):
        cells = {key: _text(values[i]) if i < len(values) else "" for i, (_, key, *_) in enumerate(COLUMNS)}
        if not any(cells.values()):
            continue  # 空白列略過
        problems = []
        host = cells["host"].upper()
        if not host:
            problems.append("主機名稱為必填")
        elif not HOST_RE.match(host):
            problems.append(f"主機名稱「{cells['host']}」格式錯誤（需英文字母開頭，只能含英數字、- 與 _）")
        elif host in seen:
            problems.append(f"主機名稱「{host}」與第 {seen[host]} 列重複")
        else:
            seen[host] = line  # 即使本列其他欄位有錯，也記下主機名稱以檢查重複
        if not GROUP_RE.match(cells["group"]):
            problems.append(f"群組「{cells['group']}」格式錯誤（只能含英數字、- 與 _，最多 20 字）")
        if cells["ip"]:
            try:
                ipaddress.ip_address(cells["ip"])
            except ValueError:
                problems.append(f"IP 位址「{cells['ip']}」格式錯誤")
        if cells["os"] and cells["os"] not in OS_OPTIONS:
            problems.append(f"作業系統「{cells['os']}」需為 {'／'.join(OS_OPTIONS)}")
        if len(cells["description"]) > 200:
            problems.append("用途說明超過 200 字")
        if len(cells["owner"]) > 50:
            problems.append("負責人超過 50 字")
        if problems:
            errors.append(f"第 {line} 列：" + "；".join(problems))
            continue
        hosts.append({**cells, "host": host, "group": cells["group"].upper()})
    if not hosts and not errors:
        errors.append("「主機清單」沒有任何資料列。")
    return hosts, errors


if __name__ == "__main__":
    from pathlib import Path
    folder = Path(__file__).resolve().parent.parent / "templates"
    folder.mkdir(exist_ok=True)
    for name, data in (("server_list_template.xlsx", build_template()),
                       ("server_list_example.xlsx", build_template(EXAMPLE_ROWS))):
        (folder / name).write_bytes(data)
        print(f"已產生 {folder / name}")
