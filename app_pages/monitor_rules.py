"""監控門檻設定頁：依主機清單的群組，設定 CPU、記憶體、主機離線三項門檻；進階偵測預設關閉。"""
import pandas as pd
import streamlit as st

from app_pages.common import OFFLINE_HINT, call, group_rank

BASIC_FIELDS = [("cpu", "enabled"), ("cpu", "threshold"), ("memory", "enabled"), ("memory", "threshold"),
                ("offline", "enabled"), ("offline", "timeout")]
ADVANCED_FIELDS = [("disk", "enabled"), ("disk", "threshold"), ("memory_leak", "enabled"), ("memory_leak", "rise"),
                   ("process", "enabled"), ("process", "cpu"), ("process", "memory"),
                   ("service", "enabled"), ("maintenance", "enabled")]
ADVANCED_NAMES = {"disk": "磁碟", "memory_leak": "記憶體緩升", "process": "程序暴走", "service": "服務崩潰／重啟",
                  "maintenance": "維護 Log"}


def k(g: str, item: str, field: str) -> str:
    """widget key：「群組:項目:欄位」。"""
    return f"{g}:{item}:{field}"


def load_rule(g: str, rule: dict) -> None:
    """把規則寫入該群組的 widget 狀態。"""
    for item, field in BASIC_FIELDS + ADVANCED_FIELDS:
        st.session_state[k(g, item, field)] = rule[item][field]


def collect(g: str, base: dict) -> dict:
    """從 widget 狀態組出要送到後端的規則（其餘欄位沿用後端現有設定）。"""
    rule = {"focus": base.get("focus", "balanced")}
    for item, field in BASIC_FIELDS + ADVANCED_FIELDS:
        rule.setdefault(item, {})[field] = st.session_state[k(g, item, field)]
    return rule


def rule_text(rule: dict) -> dict:
    """總覽表的一列（停用的項目顯示「停用」）。"""
    def show(item: str, text: str) -> str:
        return text if rule[item]["enabled"] else "停用"
    return {
        "CPU": show("cpu", f"> {rule['cpu']['threshold']}%"),
        "記憶體": show("memory", f"> {rule['memory']['threshold']}%"),
        "主機離線": show("offline", f"{rule['offline']['timeout']} 秒未回報"),
        "進階偵測": "、".join(name for item, name in ADVANCED_NAMES.items() if rule[item]["enabled"]) or "—",
    }


st.title("監控門檻設定")
st.caption("依主機清單的群組設定告警門檻。預設監控 CPU、記憶體與主機離線三項，選好群組、調整數值後按「儲存」即可。")
with st.expander("使用說明"):
    st.markdown("""
- **群組從哪來**：依「主機清單管理」匯入的 Excel，群組欄位留白時取主機名稱開頭的英文字母（PROD01 → PROD）。
- **CPU／記憶體**：使用率超過門檻就告警。
- **主機離線**：主機回報重開機中、網路中斷（連線數為 0），或超過設定秒數沒有回報，都算離線。
- **進階偵測**：磁碟、程序、服務崩潰等，預設關閉，需要時再展開開啟。
- **套用前試算**：以各主機目前的數據，預估儲存後會有幾台告警，避免門檻設太低造成大量告警。
- 儲存後下一個回報週期（約 3 秒）生效；沒有個別儲存過的群組套用預設值。
""")

cfg, overview = call("get", "/config"), call("get", "/metrics")
if cfg is None or overview is None:
    st.warning(OFFLINE_HINT)
    st.stop()
default, rules = cfg["default"], cfg["rules"]
# 群組以匯入的主機清單（Excel）為準：只列出清單中的主機與其群組
hosts = {h: v for h, v in overview["hosts"].items() if v.get("info")}
if not hosts:
    st.info("尚未匯入主機清單。請先到「主機清單管理」上傳 Excel，這裡會依清單中的群組列出監控規則。")
    st.page_link("app_pages/inventory.py", label="前往主機清單管理", icon=":material/dns:")
    st.stop()
groups = sorted({v["group"] for v in hosts.values()}, key=group_rank)

# ---------- 所有群組總覽 ----------
st.subheader("各群組目前的門檻")
st.dataframe(pd.DataFrame([{"群組": g, "主機數": sum(1 for v in hosts.values() if v["group"] == g),
                            **rule_text(rules.get(g, default))} for g in groups]),
             hide_index=True, width="stretch", alt="各群組監控規則總覽")

# ---------- 單一群組設定 ----------
st.subheader("調整群組門檻")
g = st.selectbox("選擇群組", groups, key="rule_group")
members = [v for v in hosts.values() if v["group"] == g]
if k(g, "cpu", "enabled") not in st.session_state:  # 第一次開啟該群組：載入後端目前的規則
    load_rule(g, rules.get(g, default))

c1, c2, c3 = st.columns(3)
with c1.container(border=True):
    st.markdown("**CPU**")
    st.toggle("監控 CPU 使用率", key=k(g, "cpu", "enabled"))
    st.slider("超過幾 % 告警", 1, 100, key=k(g, "cpu", "threshold"),
              disabled=not st.session_state[k(g, "cpu", "enabled")])
with c2.container(border=True):
    st.markdown("**記憶體**")
    st.toggle("監控記憶體使用率", key=k(g, "memory", "enabled"))
    st.slider("超過幾 % 告警", 1, 100, key=k(g, "memory", "threshold"),
              disabled=not st.session_state[k(g, "memory", "enabled")])
with c3.container(border=True):
    st.markdown("**主機離線**")
    st.toggle("監控主機是否離線", key=k(g, "offline", "enabled"))
    st.number_input("超過幾秒沒回報算離線", 5, 3600, step=5, key=k(g, "offline", "timeout"),
                    disabled=not st.session_state[k(g, "offline", "enabled")])

# ---------- 進階偵測（預設關閉） ----------
any_advanced = any(st.session_state[k(g, item, "enabled")] for item in ADVANCED_NAMES)
with st.expander("進階偵測（預設關閉，需要時再開啟）", expanded=any_advanced):
    a1, a2 = st.columns(2)
    with a1.container(border=True):
        st.toggle("磁碟使用率", key=k(g, "disk", "enabled"))
        st.slider("磁碟超過幾 % 告警", 1, 100, key=k(g, "disk", "threshold"),
                  disabled=not st.session_state[k(g, "disk", "enabled")])
    with a2.container(border=True):
        st.toggle("記憶體持續緩升（疑似 Memory Leak）", key=k(g, "memory_leak", "enabled"))
        st.slider("連續 5 筆累計上升幾 % 告警", 1, 50, key=k(g, "memory_leak", "rise"),
                  disabled=not st.session_state[k(g, "memory_leak", "enabled")])
    a3, a4 = st.columns(2)
    with a3.container(border=True):
        st.toggle("單一程序暴走", key=k(g, "process", "enabled"))
        off = not st.session_state[k(g, "process", "enabled")]
        st.slider("程序 CPU 超過幾 %", 1, 100, key=k(g, "process", "cpu"), disabled=off)
        st.slider("程序記憶體超過幾 %", 1, 100, key=k(g, "process", "memory"), disabled=off)
    with a4.container(border=True):
        st.toggle("服務崩潰與程序重啟", key=k(g, "service", "enabled"),
                  help="程序消失、程序 PID 變更，或 Log 出現 FATAL、crash、OutOfMemory 等")
        st.toggle("維護行為 Log", key=k(g, "maintenance", "enabled"),
                  help="Log 出現 apt-get、yum、WindowsUpdate、Deploy: 等維護特徵")

# ---------- 套用前試算：以各主機最新一筆回報估算會觸發告警的台數 ----------
rule = collect(g, rules.get(g, default))
running = [v for v in members if v["status"] == "running"]
hits = {
    "CPU": sum(v["cpu"] > rule["cpu"]["threshold"] for v in running) if rule["cpu"]["enabled"] else 0,
    "記憶體": sum(v["memory"] > rule["memory"]["threshold"] for v in running) if rule["memory"]["enabled"] else 0,
    "主機離線": sum(v["status"] in ("rebooting", "offline", "pending") or v["connections"] == 0 for v in members)
    if rule["offline"]["enabled"] else 0,
}
st.info(f"**套用前試算**：{g} 群組 {len(members)} 台中，儲存後會告警的台數 → "
        + "、".join(f"{name} {n} 台" for name, n in hits.items()))

s1, s2, _ = st.columns([1, 1, 2])
if s1.button("儲存", type="primary", width="stretch"):
    result = call("post", "/config", {"rules": {g: rule}})
    st.session_state.rule_msg = f"已儲存 {g} 的門檻，約 3 秒後生效。" if result else "儲存失敗，請確認後端是否運作。"
    st.rerun()
s2.button("還原預設值", width="stretch", on_click=load_rule, args=(g, default),
          help="只還原畫面上的數值，按「儲存」後才會生效")
if "rule_msg" in st.session_state:
    msg = st.session_state.pop("rule_msg")
    (st.error if "失敗" in msg else st.success)(msg)
