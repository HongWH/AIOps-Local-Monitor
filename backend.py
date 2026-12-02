"""AIOps FastAPI 後端：事件偵測、三態歸因分流（含證據）、Change 註冊、VM 控制指令佇列。

啟動：python -m uvicorn backend:app --port 8000
"""
import copy
import ipaddress
import itertools
import re
import threading
from collections import defaultdict, deque
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

TZ = ZoneInfo("Asia/Taipei")  # 全系統統一時間基準：台北時間（帶時區）

HISTORY_SIZE = 20  # 每台主機保留的回報筆數
TREND_POINTS = 5  # 記憶體緩升：連續 5 筆遞增（上升幅度門檻見監控規則）
BUSY_PROC_CPU = 30  # 高負載程序判定 (%)，用於比對維護程序名稱
REPEAT_EVERY = 5  # 傳統監控：事件持續期間每 5 個週期（約 15 秒）重發一封告警
RAW_LIMIT, EVENT_LIMIT = 1000, 3000  # 記憶體中保留的原始告警與事件筆數

KIND_LABELS = {
    "cpu_high": "CPU 飆高", "memory_high": "記憶體飆高", "disk_high": "磁碟使用率過高",
    "memory_leak": "記憶體持續緩升", "process_hog": "程序暴走", "process_restart": "程序重啟／重載",
    "service_crash": "服務崩潰", "host_reboot": "主機重開機", "network_down": "網路中斷",
    "no_report": "失聯（未收到回報）", "maintenance_log": "維護行為 Log",
}
# 事件類型 -> 資料來源層（對齊研究計畫：iLO 底層狀態／Zabbix 系統指標／ELK 應用日誌）
SOURCE_LAYERS = {
    "host_reboot": "iLO", "network_down": "iLO", "no_report": "iLO",
    "cpu_high": "Zabbix", "memory_high": "Zabbix", "disk_high": "Zabbix", "memory_leak": "Zabbix",
    "process_hog": "Zabbix",
    "process_restart": "ELK", "service_crash": "ELK", "maintenance_log": "ELK",
}
LAYER_LABELS = {"iLO": "iLO（底層狀態）", "Zabbix": "Zabbix（系統指標）", "ELK": "ELK（應用日誌）"}
CROSS_LAYER_NOTE = "（跨層關聯：同時偵測到底層與應用層異常）"
# 異動項目 -> (中文名稱, 預期影響範圍)；勾選重開機 / 網路疑慮會再加入 host_reboot / network_down
CHANGE_TYPES = {
    "process_upgrade": ("程序升級", {"process_restart", "cpu_high", "memory_high", "maintenance_log"}),
    "os_update": ("OS 更新", {"process_restart", "cpu_high", "disk_high", "maintenance_log"}),
    "db_maintenance": ("DB 維護", {"process_restart", "cpu_high", "memory_high", "disk_high", "maintenance_log"}),
    "app_deploy": ("App 部署", {"process_restart", "cpu_high", "memory_high", "maintenance_log"}),
}
# 標準維護行為特徵（比對 Log 與高負載程序名稱，不分大小寫）
MAINT_SIGNATURES = ["apt-get", "yum", "unattended-upgrade", "WindowsUpdate", "TiWorker.exe",
                    "package-update", "Scheduled Reboot", "systemctl reload", "Deploy:"]
MAINT_KINDS = {"maintenance_log", "process_restart", "cpu_high", "memory_high", "disk_high", "host_reboot"}
CRASH_PATTERN = re.compile(r"FATAL|crash|segfault|core dumped|OutOfMemory", re.I)
NETWORK_PATTERN = re.compile(r"link down|network unreachable", re.I)
# 首要監控項目 -> 對應事件類型（命中者在值班清單以 ⭐ 標示並優先排序）
FOCUS_KINDS = {"cpu": {"cpu_high", "process_hog"}, "memory": {"memory_high", "memory_leak"},
               "network": {"host_reboot", "network_down", "no_report"}, "balanced": set()}
# 監控規則預設值：預設只啟用 CPU、記憶體、主機離線三項；其餘為進階偵測（預設關閉）
DEFAULT_RULE = {
    "focus": "balanced",
    "cpu": {"enabled": True, "threshold": 80},
    "memory": {"enabled": True, "threshold": 80},
    "offline": {"enabled": True, "timeout": 15},  # 重開機中、連線數 0／網路 Log、超過 timeout 秒未回報
    "disk": {"enabled": False, "threshold": 85},
    "memory_leak": {"enabled": False, "rise": 8},
    "process": {"enabled": False, "cpu": 50, "memory": 40},
    "service": {"enabled": False},  # 程序重啟（PID 變更）、服務崩潰（程序消失／崩潰 Log）
    "maintenance": {"enabled": False},  # 維護行為 Log
}
ADVANCED_ITEMS = ("disk", "memory_leak", "process", "service", "maintenance")
CAUSE_PRIORITY = {"unexpected_anomaly": "high", "suspected_unregistered": "medium", "planned_change": "low"}

app = FastAPI(title="AIOps Backend")
lock = threading.Lock()

store: dict[str, deque] = defaultdict(lambda: deque(maxlen=HISTORY_SIZE))  # 主機 -> 最近回報
pending: dict[str, list[str]] = defaultdict(list)  # 主機 -> 待下發控制指令
changes: dict[str, dict] = {}  # Change id -> Change
open_events: dict[str, dict[str, dict]] = defaultdict(dict)  # 主機 -> 事件類型 -> 未解除事件
events: deque = deque(maxlen=EVENT_LIMIT)  # 所有事件（含已解除）
raw_stream: deque = deque(maxlen=RAW_LIMIT)  # 傳統監控視角的原始告警
held_events: dict[str, list[dict]] = defaultdict(list)  # 主機 -> 違反 Change 聲明的事件（結案前保留）
operator_reboots: set[str] = set()  # 由 Dashboard 下達重啟的主機
last_seen: dict[str, datetime] = {}  # 主機 -> 最後一次收到回報的時間（判斷失聯）
inventory: dict[str, dict] = {}  # 主機清單（Excel 匯入）：主機 -> 群組、IP、OS、用途、負責人、匯入時間
EMPTY_ROW = {"log": "", "processes": []}  # 尚未回報的主機在歸因時使用的空白回報
seq = {"chg": itertools.count(1), "evt": itertools.count(1), "alm": itertools.count(1)}


def make_rule(**overrides) -> dict:
    """以預設規則為底，覆寫指定項目（巢狀欄位逐項合併）。"""
    rule = copy.deepcopy(DEFAULT_RULE)
    for key, val in overrides.items():  # dict 逐欄合併；其他（focus）直接取代
        rule[key] = rule[key] | val if isinstance(val, dict) else val
    return rule


# 群組 -> 監控規則；未設定的群組套用 DEFAULT_RULE
config = {"rules": {
    "PROD": make_rule(cpu={"threshold": 75}, memory={"threshold": 75}),
    "UAT": make_rule(cpu={"threshold": 90}, memory={"threshold": 90}, disk={"threshold": 90}),
    "NGX": make_rule(focus="network"),
    "DB": make_rule(focus="memory", memory={"threshold": 75}, memory_leak={"rise": 5}),
}}


def now_tw() -> datetime:
    """目前的台北時間（帶時區）。"""
    return datetime.now(TZ)


def to_tw(dt: datetime) -> datetime:
    """統一換算為台北時間：未帶時區者視為台北時間，帶時區者換算過來。"""
    return dt.replace(tzinfo=TZ) if dt.tzinfo is None else dt.astimezone(TZ)


def rule_of(host: str) -> dict:
    return config["rules"].get(get_group(host), DEFAULT_RULE)


# ---------- 資料模型 ----------
class Process(BaseModel):
    pid: int
    name: str
    cpu: float
    memory: float


class Metric(BaseModel):
    host: str
    cpu: float
    memory: float
    disk: float = 0
    connections: int | None = None  # 未提供時不以連線數判斷離線
    processes: list[Process] = []
    log: str
    timestamp: str  # ISO 8601 字串（模擬器時間，僅供顯示）
    status: Literal["running", "rebooting", "isolated"] = "running"

    @field_validator("host")
    @classmethod
    def normalize_host(cls, v: str) -> str:
        """主機名稱統一為大寫（與主機清單匯入規則一致），避免大小寫不同被當成兩台主機。"""
        return v.strip().upper()


class Control(BaseModel):
    host: str
    action: Literal["reboot", "isolate", "unisolate"]


class Toggle(BaseModel):
    enabled: bool = True


class Limit(Toggle):
    threshold: int = Field(80, ge=1, le=100)


class OfflineRule(Toggle):
    timeout: int = Field(15, ge=5, le=3600)  # 超過幾秒未收到回報視為失聯


class ProcessRule(Toggle):
    enabled: bool = False
    cpu: int = Field(50, ge=1, le=100)
    memory: int = Field(40, ge=1, le=100)


class LeakRule(Toggle):
    enabled: bool = False
    rise: int = Field(8, ge=1, le=100)


class MonitorRule(BaseModel):
    focus: Literal["balanced", "cpu", "memory", "network"] = "balanced"
    cpu: Limit = Limit()
    memory: Limit = Limit()
    offline: OfflineRule = OfflineRule()
    disk: Limit = Limit(enabled=False, threshold=85)
    memory_leak: LeakRule = LeakRule()
    process: ProcessRule = ProcessRule()
    service: Toggle = Toggle(enabled=False)
    maintenance: Toggle = Toggle(enabled=False)


class InventoryHost(BaseModel):
    """主機清單的一列（欄位與 Excel 範本一致）。"""
    host: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,39}$")
    group: str = Field("", pattern=r"^[A-Za-z0-9_-]{0,20}$")
    ip: str = ""
    os: Literal["Windows", "Linux", "其他", ""] = ""
    description: str = Field("", max_length=200)
    owner: str = Field("", max_length=50)

    @field_validator("host", "group")
    @classmethod
    def upper(cls, v: str) -> str:
        return v.strip().upper()

    @field_validator("ip")
    @classmethod
    def check_ip(cls, v: str) -> str:
        if v.strip():
            ipaddress.ip_address(v.strip())  # 格式錯誤時拋出 ValueError
        return v.strip()


class InventoryImport(BaseModel):
    hosts: list[InventoryHost] = Field(min_length=1)
    mode: Literal["merge", "replace"] = "merge"  # merge：新增或更新；replace：清單以本次匯入為準

    @model_validator(mode="after")
    def unique_hosts(self):
        names = [h.host for h in self.hosts]
        dup = sorted({n for n in names if names.count(n) > 1})
        if dup:
            raise ValueError(f"主機名稱重複：{'、'.join(dup)}")
        return self


class ConfigUpdate(BaseModel):
    rules: dict[str, MonitorRule]


class ChangeIn(BaseModel):
    hosts: list[str] = []  # 一張 Change 可涵蓋多台主機（批次升級）
    host: str | None = None  # 相容舊格式：單一主機
    change_type: Literal["process_upgrade", "os_update", "db_maintenance", "app_deploy"]
    reboot_required: bool = False
    network_impact: bool = False
    start_at: datetime
    end_at: datetime
    note: str = ""

    @field_validator("start_at", "end_at")
    @classmethod
    def normalize_tz(cls, v: datetime) -> datetime:
        return to_tw(v)

    @model_validator(mode="after")
    def check_window(self):
        names = self.hosts + ([self.host] if self.host else [])
        self.hosts = list(dict.fromkeys(h.strip().upper() for h in names if h.strip()))  # 去重並保留順序
        self.host = None
        if not self.hosts:
            raise ValueError("至少需要指定一台目標主機")
        if self.end_at <= self.start_at:
            raise ValueError("維護時間窗的結束時間必須晚於開始時間")
        return self


def get_group(host: str) -> str:
    """主機群組：以主機清單指定者為準，否則取主機名稱開頭的英文字母（PROD01 -> PROD）。"""
    if inventory.get(host, {}).get("group"):
        return inventory[host]["group"]
    m = re.match(r"[A-Za-z]+", host)
    return m.group().upper() if m else "OTHER"


# ---------- 事件偵測 ----------
def maint_signature(row: dict) -> str | None:
    """Log 或高負載程序名稱是否符合標準維護行為特徵。"""
    texts = [row["log"]] + [p["name"] for p in row["processes"] if p["cpu"] > BUSY_PROC_CPU]
    for sig in MAINT_SIGNATURES:
        if any(sig.lower() in t.lower() for t in texts):
            return sig
    return None


def is_maint_process(name: str) -> bool:
    return any(sig.lower() in name.lower() for sig in MAINT_SIGNATURES)


def pid_map(row: dict) -> dict[str, set]:
    result = defaultdict(set)
    for p in row["processes"]:
        result[p["name"]].add(p["pid"])
    return result


def detect(host: str, rows: list[dict]) -> dict[str, str]:
    """比對最新與前一筆回報，回傳目前成立的事件 {事件類型: 偵測細節}（失聯由 check_heartbeats 判斷）。"""
    cur = rows[-1]
    prev = rows[-2] if len(rows) > 1 else None
    rule = rule_of(host)
    offline = rule["offline"]["enabled"]
    if cur["status"] == "rebooting":
        return {"host_reboot": "主機狀態為 rebooting"} if offline else {}
    if cur["status"] != "running":  # 值班人員主動隔離：不產生事件（ingest 已先行略過）
        return {}

    found = {}
    for key, kind, name in (("cpu", "cpu_high", "CPU"), ("memory", "memory_high", "記憶體"),
                            ("disk", "disk_high", "磁碟")):
        limit = rule[key]["threshold"]
        if rule[key]["enabled"] and cur[key] > limit:
            found[kind] = f"{name} {cur[key]}% > 門檻 {limit}%"

    leak = rule["memory_leak"]
    recent = rows[-TREND_POINTS:]
    if leak["enabled"] and len(recent) == TREND_POINTS and all(r["status"] == "running" for r in recent):
        mems = [r["memory"] for r in recent]
        if all(a < b for a, b in zip(mems, mems[1:])) and mems[-1] - mems[0] >= leak["rise"]:
            found["memory_leak"] = f"記憶體連續 {TREND_POINTS} 筆上升 {mems[0]}% → {mems[-1]}%（門檻 +{leak['rise']}%）"

    proc = rule["process"]
    hogs = [p for p in cur["processes"] if (p["cpu"] > proc["cpu"] or p["memory"] > proc["memory"])
            and not is_maint_process(p["name"])] if proc["enabled"] else []  # 維護程序交給 maintenance_log 判斷
    if hogs:
        p = hogs[0]
        found["process_hog"] = (f"{p['name']} (PID {p['pid']}) CPU {p['cpu']}% / MEM {p['memory']}%"
                                f"（門檻 {proc['cpu']}% / {proc['memory']}%）")

    if rule["service"]["enabled"]:
        if prev and prev["status"] == "running":  # 重開機後的 PID 變化不算程序重啟
            before, after = pid_map(prev), pid_map(cur)
            restarted = [n for n in before if n in after and before[n] != after[n]]
            gone = [n for n in before if n not in after and not is_maint_process(n)]
            if restarted:
                found["process_restart"] = f"{', '.join(restarted)} PID 變更"
            if gone:
                found["service_crash"] = f"程序消失：{', '.join(gone)}"
        if CRASH_PATTERN.search(cur["log"]):
            found.setdefault("service_crash", f"Log：{cur['log'][:80]}")
    if offline:
        if cur["connections"] == 0:
            found["network_down"] = "連線數為 0"
        elif NETWORK_PATTERN.search(cur["log"]):
            found["network_down"] = f"Log：{cur['log'][:80]}"
    sig = maint_signature(cur)
    if sig and rule["maintenance"]["enabled"]:
        found["maintenance_log"] = f"維護特徵：{sig}"
    return found


def stale_seconds(host: str, now: datetime) -> float | None:
    """執行中（或已匯入但從未回報）的主機超過失聯門檻未回報時，回傳經過秒數；否則回傳 None。"""
    rows = store.get(host)
    if rows:
        if rows[-1]["status"] != "running" or host not in last_seen:
            return None
        since = last_seen[host]
    elif host in inventory:  # 已匯入清單但從未回報：從匯入時間起算
        since = inventory[host]["imported_at"]
    else:
        return None
    age = (now - since).total_seconds()
    return age if age > rule_of(host)["offline"]["timeout"] else None


def check_heartbeats(now: datetime) -> None:
    """失聯偵測：執行中的主機超過門檻秒數沒有回報 -> no_report 事件；收到回報後由 ingest 自動解除（需持有 lock）。"""
    for host in [*store, *(h for h in inventory if h not in store)]:
        age = stale_seconds(host, now)
        if age is None or not rule_of(host)["offline"]["enabled"]:
            continue
        timeout = rule_of(host)["offline"]["timeout"]
        detail = (f"已 {int(age)} 秒未收到回報（門檻 {timeout} 秒）" if store.get(host)
                  else f"匯入主機清單後 {int(age)} 秒仍未收到第一筆回報（門檻 {timeout} 秒）")
        ev = open_events[host].get("no_report")
        if ev:
            ev["last_seen_at"], ev["detail"] = now, detail
        else:
            open_event(host, "no_report", detail, store[host][-1] if store.get(host) else EMPTY_ROW, now)
            apply_cross_layer(host)


# ---------- 三態歸因 ----------
def active_change(host: str, now: datetime) -> dict | None:
    """該主機在 now 時刻生效中的 Change（多筆時取最新註冊者）。"""
    for c in reversed(list(changes.values())):
        if host in c["hosts"] and c["start_at"] <= now <= c["end_at"]:
            return c
    return None


def classify(host: str, kind: str, detail: str, row: dict, now: datetime) -> dict:
    """依 Change 聲明與維護特徵，判定 likely_cause 並產生一行證據。"""
    label = KIND_LABELS[kind]
    if kind == "host_reboot" and host in operator_reboots:
        return {"likely_cause": "planned_change", "change_id": None,
                "evidence": "值班人員於 Dashboard 手動下達重啟"}
    ch = active_change(host, now)
    if ch:
        ref = f"{ch['id']}（{CHANGE_TYPES[ch['change_type']][0]}）"
        if kind in ch["allowed_kinds"]:
            cause, evidence = "planned_change", f"符合 {ref} 預期影響範圍：{label}"
        elif kind == "host_reboot":
            cause, evidence = "unexpected_anomaly", f"違反 {ref} 聲明「無須重開機」：{now:%H:%M:%S} 偵測到主機重啟"
        elif kind in ("network_down", "no_report"):
            cause, evidence = ("unexpected_anomaly",
                               f"違反 {ref} 聲明「無網路連線疑慮」：{now:%H:%M:%S} 偵測到網路中斷（{detail}）")
        else:
            cause, evidence = "unexpected_anomaly", f"超出 {ref} 預期影響範圍：{label}（{detail}）"
        return {"likely_cause": cause, "change_id": ch["id"], "evidence": evidence}
    sig = maint_signature(row)
    if sig and kind in MAINT_KINDS:
        return {"likely_cause": "suspected_unregistered", "change_id": None,
                "evidence": f"無進行中 Change，但 Log／程序符合標準維護行為（{sig}）：{label}"}
    return {"likely_cause": "unexpected_anomaly", "change_id": None,
            "evidence": f"無進行中 Change：{label}（{detail}）"}


def push_raw(ev: dict, now: datetime) -> None:
    """模擬傳統監控寄出的一封告警。"""
    raw_stream.append({"alarm_id": f"ALM-{next(seq['alm']):05d}", "timestamp": now, "host": ev["host"],
                       "kind": ev["kind"], "summary": ev["summary"], "message": ev["detail"],
                       "event_id": ev["event_id"]})


def ingest(m: Metric, now: datetime) -> list[str]:
    """寫入一筆回報、更新事件狀態，回傳該主機待執行的控制指令（呼叫端需持有 lock）。"""
    host = m.host
    store[host].append(m.model_dump(exclude={"host"}))
    last_seen[host] = now
    if m.status == "isolated":  # 隔離只是圍堵、不代表恢復：凍結既有事件（不新增、不解除、不重發告警）
        return pending.pop(host, [])
    rows = list(store[host])
    found = detect(host, rows)
    host_open = open_events[host]
    for kind, detail in found.items():
        ev = host_open.get(kind)
        if ev is None:  # 新事件：判定歸因並寄出第一封傳統告警
            open_event(host, kind, detail, rows[-1], now)
        else:  # 持續中：傳統監控定期重發
            ev["cycles"] += 1
            ev["last_seen_at"], ev["detail"] = now, detail
            if ev["cycles"] % REPEAT_EVERY == 0:
                ev["raw_count"] += 1
                push_raw(ev, now)
    for kind in [k for k in host_open if k not in found]:  # 狀況解除
        host_open.pop(kind)["resolved_at"] = now
        if kind == "host_reboot":
            operator_reboots.discard(host)
    apply_cross_layer(host)
    return pending.pop(host, [])


def open_event(host: str, kind: str, detail: str, row: dict, now: datetime) -> dict:
    """建立新事件：判定歸因、加入未解除清單，並寄出第一封傳統告警。"""
    ev = {"event_id": f"EVT-{next(seq['evt']):05d}", "host": host, "group": get_group(host),
          "kind": kind, "source_layer": SOURCE_LAYERS[kind], "summary": KIND_LABELS[kind],
          "detail": detail, "cross_layer": False,
          **classify(host, kind, detail, row, now),
          "focus": kind in FOCUS_KINDS[rule_of(host)["focus"]],
          "started_at": now, "last_seen_at": now, "resolved_at": None, "raw_count": 1, "cycles": 0}
    ev["priority"] = CAUSE_PRIORITY[ev["likely_cause"]]
    open_events[host][kind] = ev
    if ev["likely_cause"] == "unexpected_anomaly" and ev["change_id"]:
        held_events[host].append(ev)
    events.append(ev)
    push_raw(ev, now)
    return ev


def apply_cross_layer(host: str) -> None:
    """基礎跨層關聯：同一主機同時存在未排除的 iLO 層與 ELK 層事件時，於雙方證據結尾附註。"""
    actionable = [e for e in open_events[host].values() if e["likely_cause"] != "planned_change"]
    layers = {e["source_layer"] for e in actionable}
    if {"iLO", "ELK"} <= layers:
        for e in actionable:
            if e["source_layer"] in ("iLO", "ELK") and not e["cross_layer"]:
                e["cross_layer"] = True
                e["evidence"] += CROSS_LAYER_NOTE


def is_held(ev: dict) -> bool:
    """已解除、但屬於「違反 Change 聲明」且該 Change 尚未結案的事件：持續保留為需處理，避免值班漏看。"""
    return (ev["resolved_at"] is not None and ev["likely_cause"] == "unexpected_anomaly"
            and ev.get("change_id") in changes)


def host_health(host: str, status: str, now: datetime) -> str:
    """健康矩陣顏色：anomaly(紅) > suspected(橘) > maintenance(藍) > offline(灰) > normal(綠)。"""
    held_events[host] = [e for e in held_events[host] if e["resolved_at"] is None or is_held(e)]  # 清掉已結案者
    causes = {e["likely_cause"] for e in open_events[host].values()}
    if "unexpected_anomaly" in causes or any(is_held(e) for e in held_events[host]):
        return "anomaly"
    if "suspected_unregistered" in causes:
        return "suspected"
    if "planned_change" in causes or active_change(host, now):
        return "maintenance"
    return "offline" if status != "running" else "normal"


def compute_stats(now: datetime) -> dict:
    evs = list(events)
    raw = sum(e["raw_count"] for e in evs)
    suppressed = sum(e["raw_count"] for e in evs if e["likely_cause"] == "planned_change")
    actionable = sum(1 for h in open_events.values() for e in h.values()
                     if e["likely_cause"] != "planned_change")
    by_cause = {c: sum(1 for e in evs if e["likely_cause"] == c) for c in CAUSE_PRIORITY}
    return {"raw_alarm_count": raw, "suppressed_count": suppressed, "actionable_count": actionable,
            "noise_reduction_rate": round(suppressed / raw * 100, 1) if raw else 0.0,
            "event_count_by_cause": by_cause,
            "active_change_count": sum(1 for c in changes.values() if c["start_at"] <= now <= c["end_at"])}


# ---------- 指標 API ----------
@app.post("/api/metrics")
def post_metrics(m: Metric):
    """接收單台主機回報，Response 夾帶待執行的控制指令。"""
    with lock:
        return {"ok": True, "commands": ingest(m, now_tw())}


@app.post("/api/metrics/batch")
def post_metrics_batch(batch: list[Metric]):
    """一次接收多台主機回報，回傳 {主機: [指令]}（僅列出有指令的主機）。"""
    now = now_tw()
    with lock:
        commands = {m.host: ingest(m, now) for m in batch}
    return {"ok": True, "commands": {h: c for h, c in commands.items() if c}}


def current_status(host: str, now: datetime) -> str:
    """主機目前狀態：最後回報的 status；執行中但超過失聯門檻未回報者為 offline；已匯入但從未回報者為 pending。"""
    if not store.get(host):
        return "pending"
    return "offline" if stale_seconds(host, now) is not None else store[host][-1]["status"]


def host_info(host: str) -> dict | None:
    """主機清單中的資料（不含內部欄位）；不在清單中時回傳 None。"""
    info = inventory.get(host)
    return {k: v for k, v in info.items() if k != "imported_at"} if info else None


@app.get("/api/metrics")
def get_metrics():
    """輕量總覽：每台主機的最新數值與健康狀態，以及降噪統計。"""
    now = now_tw()
    with lock:
        check_heartbeats(now)
        hosts = {}
        for host in [*store, *(h for h in inventory if h not in store)]:
            rows = store.get(host)
            last = rows[-1] if rows else {"cpu": None, "memory": None, "disk": None, "connections": None, "log": ""}
            ch = active_change(host, now)
            status = current_status(host, now)
            hosts[host] = {"group": get_group(host), "status": status,
                           "health": host_health(host, status, now),
                           "cpu": last["cpu"], "memory": last["memory"], "disk": last["disk"],
                           "connections": last["connections"], "log": last["log"],
                           "active_change": ch["id"] if ch else None, "pending": list(pending.get(host, [])),
                           "info": host_info(host)}
        return {"hosts": hosts, "stats": compute_stats(now)}


@app.get("/api/hosts/{host}")
def get_host(host: str):
    """單機詳細資料：歷史、程序、相關事件。"""
    with lock:
        if not store.get(host) and host not in inventory:
            raise HTTPException(404, f"找不到主機 {host}")
        now = now_tw()
        check_heartbeats(now)
        rows = list(store.get(host, []))
        last = rows[-1] if rows else EMPTY_ROW
        host_events = [{**e, "held": is_held(e)} for e in [e for e in events if e["host"] == host][-20:][::-1]]
        ch = active_change(host, now)
        status = current_status(host, now)
        return {"host": host, "group": get_group(host), "history": rows, "processes": last["processes"],
                "log": last["log"], "status": status, "events": host_events, "info": host_info(host),
                "health": host_health(host, status, now), "active_change": ch["id"] if ch else None,
                "pending": list(pending.get(host, []))}


def capture_real_screenshot(host: str) -> str | None:
    """【預留實作】向 VM 上的 Agent 要求擷取「工作管理員」畫面，回傳 PNG 的 base64 字串。

    實際部署時的建議流程：
      1. Dashboard 呼叫本 API → 後端將 "screenshot" 放入該主機的指令佇列（同 /api/control 機制）。
      2. Windows Agent 收到指令後執行 `taskmgr`，以 PowerShell（System.Drawing / CopyFromScreen）擷取畫面；
         Linux 則改為擷取 `top -b -n 1` 的文字輸出。
      3. Agent 將 PNG 以 base64 回傳至後端，後端快取最新一張並回傳給 Dashboard。
    目前為模擬環境，沒有真實 VM，固定回傳 None，由 Dashboard 依回報資料繪製模擬畫面。
    """
    return None


@app.get("/api/hosts/{host}/screenshot")
def get_screenshot(host: str):
    """VM 畫面擷取：有真實截圖時回傳 image（base64 PNG），否則回傳模擬工作管理員所需的資料。"""
    with lock:
        if host not in store:
            raise HTTPException(404, f"找不到主機 {host}")
        rows = list(store[host])
    image = capture_real_screenshot(host)
    cur = rows[-1]
    return {"host": host, "captured_at": now_tw(), "mode": "real" if image else "simulated",
            "image": image, "status": cur["status"],
            "performance": {k: [r[k] for r in rows] for k in ("cpu", "memory", "disk", "connections")},
            "processes": sorted(cur["processes"], key=lambda p: p["cpu"], reverse=True)}


@app.delete("/api/hosts/{host}")
def delete_host(host: str):
    """移除主機：清除歷史、待執行指令，並解除其未結事件。"""
    now = now_tw()
    with lock:
        removed = store.pop(host, None) is not None
        pending.pop(host, None)
        last_seen.pop(host, None)
        for ev in open_events.pop(host, {}).values():
            ev["resolved_at"] = now
    return {"ok": True, "removed": removed}


@app.get("/api/events")
def get_events(raw_limit: int = 150, event_limit: int = 400):
    """傳統告警流（新到舊）、事件（未解除者 + 最近事件）與統計。"""
    now = now_tw()
    with lock:
        check_heartbeats(now)
        recent = list(events)[-event_limit:]
        opened = [e for h in open_events.values() for e in h.values()]
        held = [e for h in held_events.values() for e in h if is_held(e)]
        merged = {e["event_id"]: e for e in opened + recent}
        for e in held:  # 保留中的違規事件即使已不在最近事件內也要回傳
            merged.setdefault(e["event_id"], e)
        evs = sorted(({**e, "held": is_held(e)} for e in merged.values()), key=lambda e: e["started_at"], reverse=True)
        return {"raw_stream": list(raw_stream)[-raw_limit:][::-1], "events": evs, "stats": compute_stats(now)}


@app.post("/api/control")
def post_control(c: Control):
    """將控制指令放入待執行佇列；重啟會被記錄為值班人員操作。"""
    with lock:
        if c.host not in store:
            raise HTTPException(404, f"找不到主機 {c.host}")
        if c.action not in pending[c.host]:
            pending[c.host].append(c.action)
        if c.action == "reboot":
            operator_reboots.add(c.host)
    return {"ok": True, "host": c.host, "queued": c.action}


# ---------- Change API ----------
def change_view(c: dict, now: datetime) -> dict:
    state = "scheduled" if now < c["start_at"] else ("active" if now <= c["end_at"] else "expired")
    return {**c, "allowed_kinds": sorted(c["allowed_kinds"]), "state": state}


@app.get("/api/meta")
def get_meta():
    """異動項目、影響範圍與事件類型名稱（供前端顯示）。"""
    return {"change_types": {k: {"label": v[0], "allowed_kinds": sorted(v[1])} for k, v in CHANGE_TYPES.items()},
            "kind_labels": KIND_LABELS, "source_layers": SOURCE_LAYERS, "layer_labels": LAYER_LABELS,
            "advanced_items": list(ADVANCED_ITEMS)}


@app.get("/api/changes")
def get_changes():
    now = now_tw()
    with lock:
        return [change_view(c, now) for c in reversed(list(changes.values()))]


def register_change(c: ChangeIn, now: datetime) -> dict:
    """註冊 Change，並以新聲明重新判定涵蓋主機的未解除事件（呼叫端需持有 lock；評估腳本可傳入模擬時間）。"""
    cid = f"CHG-{next(seq['chg']):03d}"
    allowed = set(CHANGE_TYPES[c.change_type][1])
    if c.reboot_required:
        allowed |= {"host_reboot", "no_report"}  # 重開機期間 Agent 無法回報，失聯也在預期內
    if c.network_impact:
        allowed |= {"network_down", "no_report"}
    changes[cid] = {**c.model_dump(exclude={"host"}), "id": cid, "allowed_kinds": allowed, "created_at": now}
    for host in c.hosts:
        rows = store.get(host)
        if not rows:
            continue
        for ev in open_events[host].values():
            ev.update(classify(host, ev["kind"], ev["detail"], rows[-1], now), cross_layer=False)
            ev["priority"] = CAUSE_PRIORITY[ev["likely_cause"]]
        apply_cross_layer(host)
    return change_view(changes[cid], now)


@app.post("/api/changes")
def post_change(c: ChangeIn):
    with lock:
        return register_change(c, now_tw())


@app.delete("/api/changes/{change_id}")
def delete_change(change_id: str):
    """結案並移除 Change。"""
    with lock:
        if changes.pop(change_id, None) is None:
            raise HTTPException(404, f"找不到 Change {change_id}")
    return {"ok": True}


# ---------- 主機清單 API（Excel 匯入） ----------
@app.get("/api/inventory")
def get_inventory():
    """主機清單與回報狀況（是否已回報、最後回報時間）。"""
    with lock:
        return [{"host": h, **host_info(h), "reported": bool(store.get(h)), "last_seen": last_seen.get(h)}
                for h in sorted(inventory)]


@app.post("/api/inventory")
def post_inventory(body: InventoryImport):
    """匯入主機清單：merge 新增或更新；replace 以本次清單為準，移除未列出的主機（已回報的數據保留）。"""
    now = now_tw()
    with lock:
        incoming = {h.host: h for h in body.hosts}
        removed = [h for h in inventory if h not in incoming] if body.mode == "replace" else []
        for h in removed:
            del inventory[h]
            if not store.get(h):  # 從未回報的主機一併解除其失聯事件
                for ev in open_events.pop(h, {}).values():
                    ev["resolved_at"] = now
        added = [h for h in incoming if h not in inventory]
        for h, item in incoming.items():
            imported_at = inventory.get(h, {}).get("imported_at", now)  # 更新時不重設失聯計時
            inventory[h] = item.model_dump() | {"imported_at": imported_at}
    return {"ok": True, "added": len(added), "updated": len(incoming) - len(added), "removed": len(removed),
            "total": len(inventory)}


@app.delete("/api/inventory/{host}")
def delete_inventory(host: str):
    """從主機清單移除（已回報的數據保留，可另用 DELETE /api/hosts/{host} 清除）。"""
    with lock:
        if inventory.pop(host.upper(), None) is None:
            raise HTTPException(404, f"主機清單中沒有 {host}")
    return {"ok": True}


# ---------- 設定 API ----------
@app.get("/api/config")
def get_config():
    return config | {"default": DEFAULT_RULE}


@app.post("/api/config")
def post_config(u: ConfigUpdate):
    """更新群組監控規則（只覆寫有傳入的群組；未設定的群組套用預設規則）。"""
    with lock:
        config["rules"].update({k.upper(): v.model_dump() for k, v in u.rules.items()})
    return config | {"default": DEFAULT_RULE}


@app.post("/api/reset")
def reset():
    """清空主機資料、事件、告警流與 Change（門檻設定與主機清單保留）。"""
    with lock:
        reset_state()
    return {"ok": True}


def reset_state() -> None:
    """清空所有執行期資料（不含監控規則）；評估腳本每次實驗前也會呼叫。"""
    for obj in (store, pending, changes, open_events, held_events, events, raw_stream, operator_reboots, last_seen):
        obj.clear()
    seq.update(chg=itertools.count(1), evt=itertools.count(1), alm=itertools.count(1))
    now = now_tw()
    for item in inventory.values():  # 主機清單保留，失聯計時從清空當下重新起算
        item["imported_at"] = now
