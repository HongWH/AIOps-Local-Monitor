"""Event 產生器：以儀表板匯入的主機清單為基準建立模擬 VM，提供一鍵情境、單一事件與自動 Event，背景每 3 秒批次回報後端。

主機清單每 10 秒自動同步：清單新增的主機自動建立 VM，被移出清單的主機停止回報並從後端移除。

啟動：streamlit run simulator_ui.py --server.port 8502
"""
import random
import re
import threading
import time
from collections import deque
from datetime import datetime, timedelta

import pandas as pd
import requests
import streamlit as st

from sim_core import (CHANGE_MINUTES, INITIAL_GROUPS, INTERVAL, KIND_LABELS, MANUAL_EVENTS, SCENARIO_INFO,
                      SCENARIOS, TZ, VM)

API_URL = "http://127.0.0.1:8000/api"
SYNC_SECONDS = 10  # 主機清單同步頻率
AUTO_EVERY = 30  # 自動 Event：每 30 秒一輪
AUTO_NOISE, AUTO_ANOMALY = 2, 1  # 每輪 2 台維護噪點（情境 A）、1 台異常（情境 B/C/D 隨機）
MANUAL_CYCLES = 6  # 單一事件持續週期（每週期 3 秒）
OS_PROCS = {  # 清單中未知群組的模擬程序：依作業系統挑選
    "Windows": ["w3wp.exe", "sqlservr.exe", "svchost.exe", "MsMpEng.exe", "lsass.exe"],
    "Linux": ["java", "python3", "nginx", "sshd", "systemd"],
}


# 情境／手動 Event 需要後端開啟的偵測項目（對應儀表板「監控門檻設定」）
ITEM_LABELS = {"cpu": "CPU", "memory": "記憶體", "offline": "主機離線", "disk": "磁碟使用率",
               "memory_leak": "記憶體持續緩升", "process": "單一程序暴走", "service": "服務崩潰與程序重啟",
               "maintenance": "維護行為 Log"}
SCENARIO_NEEDS = {"A": ["cpu"], "B": ["offline", "cpu", "memory"], "C": ["offline"], "D": ["cpu"]}  # 任一開啟即可
KIND_NEEDS = {"cpu_high": "cpu", "memory_high": "memory", "disk_high": "disk", "memory_leak": "memory_leak",
              "process_hog": "process", "process_restart": "service", "service_crash": "service",
              "host_reboot": "offline", "network_down": "offline", "maintenance_log": "maintenance"}


def disabled_items(group: str, items: list[str]) -> list[str]:
    """目標群組目前關閉的偵測項目（無法連線後端時回傳空清單）。"""
    try:
        cfg = requests.get(f"{API_URL}/config", timeout=3).json()
    except (requests.RequestException, ValueError):
        return []
    rule = cfg["rules"].get(group, cfg["default"])
    return [ITEM_LABELS[i] for i in items if not rule[i]["enabled"]]


def needs_hint(group: str, items: list[str], what: str) -> None:
    """相關偵測項目全部未開啟時提醒：注入的 Event 不會產生告警。"""
    off = disabled_items(group, items)
    if off and len(off) == len(items):
        st.warning(f"{group} 群組未開啟「{'／'.join(off)}」偵測，{what}不會產生告警。"
                   "請到儀表板「監控門檻設定」→ 進階偵測開啟後再驗證。")


def group_of(item: dict) -> str:
    """與後端一致：清單有填群組以群組為準，否則取主機名稱開頭的英文字母。"""
    m = re.match(r"[A-Za-z]+", item["host"])
    return item["group"] or (m.group().upper() if m else "OTHER")


def procs_for(group: str, os_name: str) -> list[str]:
    return INITIAL_GROUPS.get(group) or OS_PROCS.get(os_name, OS_PROCS["Linux"])


def register_change(host: str, note: str) -> str | None:
    """為情境 A / C 自動註冊 Change（程序升級、不需重開機、無網路疑慮、現在起 10 分鐘）。"""
    now = datetime.now(TZ).replace(microsecond=0)
    try:
        r = requests.post(f"{API_URL}/changes", timeout=3, json={
            "host": host, "change_type": "process_upgrade", "reboot_required": False,
            "network_impact": False, "start_at": now.isoformat(timespec="seconds"),
            "end_at": (now + timedelta(minutes=CHANGE_MINUTES)).isoformat(timespec="seconds"), "note": note})
        r.raise_for_status()
        return r.json()["id"]
    except requests.RequestException:
        return None


class Simulator:
    """執行緒安全的 VM 清單、背景批次回報與自動 Event 產生。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.vms: dict[str, VM] = {}  # 由主機清單同步建立
        self.backend_ok, self.last_cycle = None, None
        self.last_sync, self.synced_at = 0.0, None
        self.activity: deque = deque(maxlen=40)  # 近期操作紀錄（情境、Event、控制指令）
        self.auto_enabled = False
        self.last_auto = 0.0
        threading.Thread(target=self._loop, daemon=True).start()

    def note(self, text: str) -> None:
        self.activity.appendleft(f"[{datetime.now(TZ):%H:%M:%S}] {text}")

    # ----- 背景回報 -----
    def _loop(self):
        session = requests.Session()
        while True:
            started = time.time()
            if started - self.last_sync >= SYNC_SECONDS:
                self.sync_inventory()
            self._auto_round()
            with self.lock:
                batch = [(vm, vm.step()) for vm in self.vms.values()]
            try:
                r = session.post(f"{API_URL}/metrics/batch", json=[p for _, p in batch], timeout=10)
                r.raise_for_status()
                commands = r.json().get("commands", {})
                with self.lock:
                    for vm, _ in batch:
                        if vm.alive and vm.name in commands:
                            vm.apply(commands[vm.name])
                            self.note(f"{vm.name} 收到指令 {'/'.join(commands[vm.name])}")
                for vm, _ in batch:  # 回報途中被移除：再刪一次，避免後端殘留
                    if not vm.alive:
                        session.delete(f"{API_URL}/hosts/{vm.name}", timeout=3)
                self.backend_ok = True
            except requests.RequestException:
                self.backend_ok = False
            self.last_cycle = datetime.now(TZ)
            time.sleep(max(0.0, INTERVAL - (time.time() - started)))

    def _auto_round(self):
        """開啟自動 Event 時，每 AUTO_EVERY 秒隨機挑閒置主機注入噪點（情境 A）與異常（情境 B/C/D）。"""
        if not self.auto_enabled or time.time() - self.last_auto < AUTO_EVERY:
            return
        self.last_auto = time.time()
        with self.lock:
            idle = [v.name for v in self.vms.values() if not v.busy()]
        random.shuffle(idle)
        for host in idle[:AUTO_NOISE]:
            self.run_scenario(host, "A", source="自動")
        for host in idle[AUTO_NOISE:AUTO_NOISE + AUTO_ANOMALY]:
            self.run_scenario(host, random.choice("BCD"), source="自動")

    # ----- 情境與手動 Event -----
    def run_scenario(self, host: str, code: str, source: str = "手動") -> str:
        variant = random.choice(["reboot", "network"])  # 情境 C 的違規：重開機或斷線隨機
        vm = self.vms.get(host)
        if not vm:
            return f"找不到 {host}"
        chg = None
        if code in ("A", "C"):
            chg = register_change(host, f"{source}情境 {code}")
            if not chg:
                return "無法註冊 Change，請確認後端是否運作"
        with self.lock:
            vm.clear()
            vm.scenario = f"情境 {code}" + (f"（{'重開機' if variant == 'reboot' else '斷線'}）" if code == "C" else "")
            vm.schedule(SCENARIOS[code](vm, variant))
        msg = f"{source}：{host} {vm.scenario}" + (f"，已註冊 {chg}" if chg else "")
        self.note(msg)
        return f"{msg}"

    def manual_event(self, host: str, kind: str, duration: int) -> str:
        with self.lock:
            vm = self.vms.get(host)
            if not vm:
                return f"找不到 {host}"
            vm.schedule(MANUAL_EVENTS[kind](vm, duration))
            vm.scenario = f"手動：{KIND_LABELS[kind]}"
        self.note(f"手動 Event：{host} {KIND_LABELS[kind]}")
        return f"已對 {host} 觸發「{KIND_LABELS[kind]}」"

    # ----- 主機清單同步 -----
    def sync_inventory(self) -> str:
        """以後端的主機清單為準：新增主機建立 VM；移出清單的主機停止回報並從後端移除。"""
        self.last_sync = time.time()
        try:
            items = requests.get(f"{API_URL}/inventory", timeout=3).json()
        except (requests.RequestException, ValueError):
            return "無法讀取主機清單，請確認後端是否運作"
        wanted = {i["host"]: i for i in items}
        with self.lock:
            added = [h for h in wanted if h not in self.vms]
            for h in added:
                g = group_of(wanted[h])
                self.vms[h] = VM(h, g, procs_for(g, wanted[h]["os"]))
            removed = [h for h in self.vms if h not in wanted]
            for h in removed:
                self.vms.pop(h).alive = False
        for h in removed:
            try:
                requests.delete(f"{API_URL}/hosts/{h}", timeout=3)
            except requests.RequestException:
                pass
        self.synced_at = datetime.now(TZ)
        if added or removed:
            self.note(f"同步主機清單：新增 {len(added)} 台、移除 {len(removed)} 台，共 {len(self.vms)} 台")
        return f"已同步：清單共 {len(wanted)} 台（新增 {len(added)}、移除 {len(removed)}）"

    def import_demo(self, per_group: int) -> str:
        """把內建示範群組匯入後端主機清單（儀表板與產生器同步看到）。"""
        hosts = [{"host": f"{g}{i:02d}", "os": "Linux"} for g in INITIAL_GROUPS for i in range(1, per_group + 1)]
        try:
            requests.post(f"{API_URL}/inventory", json={"mode": "merge", "hosts": hosts}, timeout=5).raise_for_status()
        except requests.RequestException:
            return "匯入失敗，請確認後端是否運作"
        return self.sync_inventory().replace("已同步", f"已匯入示範清單 {len(hosts)} 台並同步")

    def snapshot(self) -> list[dict]:
        with self.lock:
            return [{"主機": v.name, "群組": v.group, "狀態": v.status, "注入中": v.scenario or "—",
                     "CPU%": v.last["cpu"], "記憶體%": v.last["memory"],
                     "磁碟%": v.last["disk"], "連線數": v.last["connections"]}
                    for v in self.vms.values()]


@st.cache_resource
def get_sim() -> Simulator:
    return Simulator()


sim = get_sim()
st.set_page_config(page_title="Event 產生器", page_icon="", layout="wide")


# ---------- 側邊欄：自動 Event ----------
with st.sidebar:
    st.title("Event 產生器")
    with sim.lock:
        vm_names = sorted(sim.vms)
    st.caption(f"共 {len(vm_names)} 台模擬主機（來源：儀表板主機清單，每 {SYNC_SECONDS} 秒自動同步）")
    sim.auto_enabled = st.toggle("自動 Event", value=sim.auto_enabled, key="auto_on",
                                 help=f"每 {AUTO_EVERY} 秒隨機讓 {AUTO_NOISE} 台主機出現維護噪點、{AUTO_ANOMALY} 台出現異常")
    if sim.auto_enabled:
        st.caption(f"每 {AUTO_EVERY} 秒一輪，下一輪約 {max(0, int(AUTO_EVERY - (time.time() - sim.last_auto)))} 秒後")
    with st.expander("沒有主機清單？"):
        st.caption("可到儀表板「主機清單管理」上傳 Excel，或直接匯入內建示範清單。")
        if st.button("匯入示範清單", width="stretch"):
            st.session_state.side_msg = sim.import_demo(5)
            st.rerun()
    if "side_msg" in st.session_state:
        st.info(st.session_state.side_msg)

# ---------- 主畫面 ----------
st.header("製造 Event")
if not vm_names:
    st.info("等待主機清單：請到儀表板（http://localhost:8501）→「主機清單管理」上傳 Excel，"
            f"產生器每 {SYNC_SECONDS} 秒自動同步；或從側邊欄匯入示範清單。")

    @st.fragment(run_every=INTERVAL)
    def wait_for_list():
        if sim.vms:  # 同步到清單後重繪整頁
            st.rerun()

    wait_for_list()
    st.stop()
name = st.selectbox("目標主機（可輸入文字搜尋）", vm_names, key="tgt_vm")
target_group = sim.vms[name].group if name in sim.vms else ""


def trigger_scenario(code: str, host: str) -> None:
    """按鈕 callback：記錄最後觸發的情境，讓按鈕顏色立即反映。"""
    st.session_state.last_scn = code
    st.session_state.msg = sim.run_scenario(host, code)


st.subheader("一鍵情境")
for col, code in zip(st.columns(4), "ABCD"):
    title, desc = SCENARIO_INFO[code]
    with col.container(border=True):
        st.button(title, key=f"scn_{code}", width="stretch", on_click=trigger_scenario, args=(code, name),
                  type="primary" if st.session_state.get("last_scn") == code else "secondary")
        st.caption(desc)
last = st.session_state.get("last_scn")
if last and SCENARIO_NEEDS[last]:
    needs_hint(target_group, SCENARIO_NEEDS[last], f"情境 {last} 的主要事件")

st.subheader("單一事件")
e1, e2 = st.columns([3, 1], vertical_alignment="bottom")
kind = e1.selectbox("事件類型", list(MANUAL_EVENTS), format_func=KIND_LABELS.get, key="manual_kind")
if e2.button("觸發", width="stretch"):
    st.session_state.msg = sim.manual_event(name, kind, MANUAL_CYCLES)
needs_hint(target_group, [KIND_NEEDS[kind]], f"「{KIND_LABELS[kind]}」")
if "msg" in st.session_state:
    st.info(st.session_state.msg)


# ---------- 注入中的主機（每 3 秒自動更新） ----------
@st.fragment(run_every=INTERVAL)
def status_panel():
    st.divider()
    st.subheader("注入中的主機")
    if sim.backend_ok is False:
        st.warning("無法連線到後端（http://127.0.0.1:8000），資料暫停送出。")
    busy = [r for r in sim.snapshot() if r["注入中"] != "—" or r["狀態"] != "running"]
    if busy:
        st.dataframe(pd.DataFrame(busy), hide_index=True, width="stretch", height=min(300, 38 + 35 * len(busy)),
                     alt="注入中的主機")
    else:
        st.caption("目前沒有主機被注入 Event。")
    if sim.activity:
        with st.expander("近期操作紀錄"):
            st.text("\n".join(list(sim.activity)[:15]))


status_panel()
