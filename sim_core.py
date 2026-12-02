"""模擬器核心（無 GUI）：VM 模型、情境劇本 A–D 與手動 Event 腳本。

simulator_ui.py（GUI）與 eval_runner.py（批次評估）共用本模組，確保兩者注入的情境完全一致。
"""
import random
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Taipei")  # 與後端一致的時間基準
INTERVAL = 3  # 回報週期（秒）
REBOOT_CYCLES = 3  # 重開機持續週期數
VMS_PER_GROUP = 30
CHANGE_MINUTES = 10  # 情境 A / C 自動註冊的 Change 時間窗
NORMAL_LOG = "[INFO] System operating normally."
MEM_JITTER = 1.5  # 正常主機記憶體最大偏移 (%)
PAD_PROCS = ["systemd", "python3", "sshd", "cron", "rsyslogd"]  # 新群組程序不足 5 個時補齊
DEFAULT_CONN = (50, 300)
CONN_RANGE = {"PROD": (150, 400), "UAT": (20, 100), "NGX": (800, 1500), "DB": (60, 200)}
INITIAL_GROUPS = {
    "PROD": ["java", "java", "python3", "nginx", "systemd"],
    "UAT": ["java", "python3", "postgres", "nginx", "systemd"],
    "NGX": ["nginx", "nginx", "python3", "rsyslogd", "systemd"],
    "DB": ["postgres", "postgres", "postgres", "python3", "systemd"],
    "GCM": ["java", "redis-server", "python3", "rsyslogd", "systemd"],
    "SCH": ["java", "cron", "python3", "rsyslogd", "systemd"],
    "LDS": ["nginx", "java", "python3", "rsyslogd", "systemd"],
}
KIND_LABELS = {
    "cpu_high": "CPU 飆高", "memory_high": "記憶體飆高", "disk_high": "磁碟使用率過高",
    "memory_leak": "記憶體持續緩升", "process_hog": "程序暴走", "process_restart": "程序重啟／重載",
    "service_crash": "服務崩潰", "host_reboot": "主機重開機", "network_down": "網路中斷",
    "maintenance_log": "維護行為 Log",
}
SCENARIO_INFO = {
    "A": ("情境 A：日常維護噪點", "自動註冊 Change（程序升級）＋ CPU 升高 → 預期降噪為「可不理」"),
    "B": ("情境 B：純非日常異常", "無 Change 下網路中斷、CPU 與記憶體同時飆高 → 預期出現紅色「需處理」"),
    "C": ("情境 C：異動期間的意外異常", "Change 進行中，第 3 週期發生違反聲明的重開機／斷線 → 預期紅燈保留到 Change 結案"),
    "D": ("情境 D：未登記的偷跑異動", "無 Change 但 CPU 升高並出現 apt-get 維護 Log → 預期「需確認」"),
}


def fx(kind: str, left: int, **kw) -> dict:
    """建立一個持續 left 個週期的效果。"""
    return {"type": kind, "left": left, **kw}


# ---------- 情境劇本：回傳 [(延遲週期, 效果)] ----------
def maintenance_noise(main: str) -> list:
    return [(0, fx("log", 6, text=f"[INFO] Deploy: upgrading {main} to v2.4.1 (package-update)")),
            (0, fx("cpu", 6, range=(92, 96))),
            (2, fx("restart", 1, proc=main)),
            (2, fx("log", 1, text=f"[INFO] systemctl reload {main}: service reloaded"))]


SCENARIOS = {
    "A": lambda vm, variant: maintenance_noise(vm.main),
    "B": lambda vm, variant: [(0, fx("network", 6, text="[ERROR] eth0: link down, network unreachable")),
                              (0, fx("cpu", 6, range=(92, 96))), (0, fx("memory", 6, range=(90, 95)))],
    "C": lambda vm, variant: maintenance_noise(vm.main) + (
        [(3, fx("reboot", 1))] if variant == "reboot"
        else [(3, fx("network", 4, text="[ERROR] eth0: link down, network unreachable"))]),
    "D": lambda vm, variant: [
        (0, fx("log", 6, text="[INFO] apt-get upgrade (unattended-upgrades): Unpacking libssl3 ...")),
        (0, fx("cpu", 6, range=(92, 96))),
        (2, fx("restart", 1, proc=vm.main)),
        (2, fx("log", 1, text=f"[INFO] systemctl reload {vm.main} after package upgrade"))],
}

# 手動 Event：事件類型 -> 產生效果（dur 為持續週期）
MANUAL_EVENTS = {
    "cpu_high": lambda vm, dur: [(0, fx("cpu", dur, range=(92, 97)))],
    "memory_high": lambda vm, dur: [(0, fx("memory", dur, range=(90, 95)))],
    "disk_high": lambda vm, dur: [(0, fx("disk", dur, range=(95, 98)))],
    "memory_leak": lambda vm, dur: [(0, fx("leak", max(dur, 10)))],
    "process_hog": lambda vm, dur: [(0, fx("hog", dur, pid=vm.procs[0]["pid"]))],
    "process_restart": lambda vm, dur: [(0, fx("restart", 1, proc=vm.main)),
                                        (0, fx("log", 1, text=f"[WARN] {vm.main} restarted by watchdog"))],
    "service_crash": lambda vm, dur: [(0, fx("crash", dur, proc=vm.main,
                                             text=f"[FATAL] {vm.main} terminated unexpectedly, core dumped"))],
    "host_reboot": lambda vm, dur: [(0, fx("reboot", 1))],
    "network_down": lambda vm, dur: [(0, fx("network", dur, text="[ERROR] eth0: link down, network unreachable"))],
    "maintenance_log": lambda vm, dur: [(0, fx("log", dur, text="[INFO] yum update: Installing kernel-5.14 ..."))],
}


class VM:
    """單台模擬主機：基準值 + 排程效果（情境 / 手動 Event）+ 進階手動覆寫。"""

    def __init__(self, name: str, group: str, proc_names: list[str]):
        self.name, self.group, self.proc_names = name, group, proc_names
        self.conn_range = CONN_RANGE.get(group, DEFAULT_CONN)
        lo, hi = self.conn_range
        # 基準值偏低，正常波動不會觸發任何門檻
        self.base = {"cpu": random.uniform(20, 42), "memory": random.uniform(25, 42),
                     "disk": random.uniform(25, 45), "connections": (lo + hi) // 2}
        self.mem_offset = 0.0  # 記憶體相對基準值的偏移（均值回歸）
        self.procs = self.new_procs()
        self.alive, self.isolated, self.reboot_left = True, False, 0
        self.effects: list[dict] = []  # 進行中的效果
        self.scheduled: list[list] = []  # [剩餘延遲週期, 效果]
        self.override: dict = {}  # 進階手動覆寫的數值
        self.custom_log = None  # 進階手動覆寫的 Log
        self.scenario = None  # 目前注入的情境標籤
        self.status = "running"
        self.last = {"cpu": 0, "memory": 0, "disk": 0, "connections": 0}

    @property
    def main(self) -> str:
        return self.procs[0]["name"]

    def new_procs(self) -> list[dict]:
        return [{"pid": random.randint(1000, 32000), "name": n,
                 "cpu": random.uniform(1, 10), "mem": random.uniform(2, 12)} for n in self.proc_names]

    def busy(self) -> bool:
        return bool(self.effects or self.scheduled or self.override or self.custom_log
                    or self.reboot_left or self.isolated)

    def clear(self) -> None:
        self.effects, self.scheduled, self.override, self.custom_log, self.scenario = [], [], {}, None, None

    def schedule(self, items: list) -> None:
        self.scheduled += [[d, dict(e)] for d, e in items]

    def apply(self, commands: list[str]) -> None:
        """處理後端下發的控制指令。"""
        for cmd in commands:
            if cmd == "reboot":
                self.reboot_left = REBOOT_CYCLES
            elif cmd in ("isolate", "unisolate"):
                self.isolated = cmd == "isolate"

    def activate(self, e: dict) -> None:
        """啟動一個效果；重啟程序與重開機為一次性動作。"""
        if e["type"] == "restart":
            for p in self.procs:
                if p["name"] == e["proc"]:
                    p["pid"] = random.randint(1000, 32000)
                    break
        elif e["type"] == "reboot":
            self.reboot_left = REBOOT_CYCLES
        else:
            if e["type"] == "leak":
                e["mem"] = self.last["memory"] or self.base["memory"]
            self.effects.append(e)

    def step(self) -> dict:
        """產生一筆回報資料。"""
        payload = {"host": self.name, "timestamp": datetime.now(TZ).isoformat(timespec="seconds")}
        for item in list(self.scheduled):  # 啟動到期的排程效果
            if item[0] <= 0:
                self.scheduled.remove(item)
                self.activate(item[1])
            else:
                item[0] -= 1

        if self.reboot_left > 0:  # 重開機中：指標歸零，完成後清除所有效果並換新 PID
            self.reboot_left -= 1
            if self.reboot_left == 0:
                self.clear()
                self.procs = self.new_procs()
            self.status = "rebooting"
            self.last = {"cpu": 0, "memory": 0, "disk": 0, "connections": 0}
            return payload | self.last | {"processes": [], "status": "rebooting",
                                          "log": "[INFO] System is rebooting..."}

        # 記憶體：在基準值附近微幅震盪並回拉（最大偏移 ±MEM_JITTER），
        # 連續 5 筆最多累計上升 2×MEM_JITTER，低於任何預設的記憶體緩升門檻，不會產生假告警
        self.mem_offset = max(-MEM_JITTER, min(MEM_JITTER, self.mem_offset * 0.5 + random.uniform(-1, 1)))
        m = {"cpu": self.base["cpu"] + random.uniform(-4, 4),
             "memory": self.base["memory"] + self.mem_offset,
             "disk": self.base["disk"] + random.uniform(-0.5, 0.5),
             "connections": random.randint(*self.conn_range)}
        procs = [{"pid": p["pid"], "name": p["name"], "cpu": max(0.5, p["cpu"] + random.uniform(-2, 2)),
                  "memory": max(1, p["mem"] + random.uniform(-1, 1))} for p in self.procs]
        log = NORMAL_LOG

        for e in self.effects:  # 依啟動順序套用，後啟動者的 Log 優先
            t = e["type"]
            if t in ("cpu", "memory", "disk"):
                m[t] = random.uniform(*e["range"])
            elif t == "log":
                log = e["text"]
            elif t == "crash":
                procs = [p for p in procs if p["name"] != e["proc"]]
                log = e["text"]
            elif t == "network":
                m["connections"], log = 0, e["text"]
            elif t == "leak":
                e["mem"] = min(97, e["mem"] + random.uniform(4, 6))
                m["memory"] = e["mem"]
                log = "[WARN] Heap usage rising steadily, GC pressure increasing"
            elif t == "hog":
                for p in procs:
                    if p["pid"] == e["pid"]:
                        p["cpu"] = random.uniform(70, 95)
                        log = f"[ERROR] Process {p['name']}[{p['pid']}] consuming abnormal CPU"
                m["cpu"] = random.uniform(50, 75)
            e["left"] -= 1
        self.effects = [e for e in self.effects if e["left"] > 0]
        if not self.effects and not self.scheduled and not self.override:
            self.scenario = None

        if self.override:  # 進階手動覆寫優先
            m.update(self.override)
        if self.custom_log:
            log = self.custom_log
        self.status = "isolated" if self.isolated else "running"
        if self.isolated:
            m["connections"] = 0
            log = "[WARN] Host isolated from network by operator."
        for p in procs:
            p["cpu"], p["memory"] = round(p["cpu"], 1), round(p["memory"], 1)
        self.last = {"cpu": round(m["cpu"], 1), "memory": round(m["memory"], 1),
                     "disk": round(m["disk"], 1), "connections": int(m["connections"])}
        return payload | self.last | {"processes": procs, "status": self.status, "log": log}
