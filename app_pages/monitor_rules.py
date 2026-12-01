"""監控門檻設定頁：依群組選擇首要監控策略（CPU／記憶體／磁碟／網路），並逐項微調門檻。"""
import pandas as pd
import streamlit as st

from app_pages.common import OFFLINE_HINT, call, group_rank

FOCUS_LABELS = {
    "balanced": "均衡監控（一般應用）",
    "cpu": "CPU 為主（運算、批次作業）",
    "memory": "記憶體為主（JVM、快取、資料庫）",
    "disk": "磁碟為主（Log、檔案服務）",
    "network": "網路為主（Gateway、Load Balancer）",
}
# 各策略的建議值（以預設規則為底覆寫；網路下限另依群組平常連線數推算）
PRESETS = {
    "balanced": {},
    "cpu": {"cpu": {"threshold": 70}, "process": {"cpu": 40}, "memory": {"threshold": 85}},
    "memory": {"memory": {"threshold": 70}, "memory_leak": {"rise": 5}, "process": {"memory": 30},
               "cpu": {"threshold": 85}},
    "disk": {"disk": {"threshold": 75}, "cpu": {"threshold": 85}},
    "network": {"cpu": {"threshold": 85}},
}
FIELDS = [  # (項目, 欄位)：對應 widget key「群組:項目:欄位」
    ("cpu", "enabled"), ("cpu", "threshold"), ("memory", "enabled"), ("memory", "threshold"),
    ("disk", "enabled"), ("disk", "threshold"), ("network", "enabled"), ("network", "min_connections"),
    ("process", "enabled"), ("process", "cpu"), ("process", "memory"),
    ("memory_leak", "enabled"), ("memory_leak", "rise"),
]


def k(g: str, item: str, field: str) -> str:
    return f"{g}:{item}:{field}"


def load_rule(g: str, rule: dict) -> None:
    """把規則寫入該群組的 widget 狀態。"""
    st.session_state[k(g, "focus", "")] = rule["focus"]
    for item, field in FIELDS:
        st.session_state[k(g, item, field)] = rule[item][field]


def apply_preset(g: str, default: dict, avg_conn: int) -> None:
    """切換首要監控策略時，自動帶入該策略的建議值（之後仍可逐項微調）。"""
    focus = st.session_state[k(g, "focus", "")]
    rule = {item: dict(val) if isinstance(val, dict) else val for item, val in default.items()}
    for item, val in PRESETS[focus].items():
        rule[item] |= val
    if focus == "network":  # 連線數低於平常的 30% 視為網路異常
        rule["network"]["min_connections"] = int(avg_conn * 0.3)
    rule["focus"] = focus
    load_rule(g, rule)


def collect(g: str) -> dict:
    """從 widget 狀態組出要送到後端的規則。"""
    rule = {"focus": st.session_state[k(g, "focus", "")]}
    for item, field in FIELDS:
        rule.setdefault(item, {})[field] = st.session_state[k(g, item, field)]
    return rule


def rule_text(rule: dict) -> dict:
    """總覽表的一列（停用的項目顯示「停用」）。"""
    def show(item: str, text: str) -> str:
        return text if rule[item]["enabled"] else "停用"
    return {
        "首要監控": FOCUS_LABELS[rule["focus"]].split("（")[0],
        "CPU": show("cpu", f"> {rule['cpu']['threshold']}%"),
        "記憶體": show("memory", f"> {rule['memory']['threshold']}%"),
        "磁碟": show("disk", f"> {rule['disk']['threshold']}%"),
        "網路": show("network", f"連線 ≤ {rule['network']['min_connections']}" if rule["network"]["min_connections"]
                   else "僅斷線"),
        "程序暴走": show("process", f"CPU > {rule['process']['cpu']}% / MEM > {rule['process']['memory']}%"),
        "記憶體緩升": show("memory_leak", f"+{rule['memory_leak']['rise']}%"),
    }


st.title("⚙️ 監控門檻設定")
st.caption("依群組特性選擇「首要監控項目」並逐項調整門檻。首要監控項目的事件會在值班行動清單中以 ⭐ 標示並優先排序。")

cfg, overview = call("get", "/config"), call("get", "/metrics")
if cfg is None or overview is None:
    st.warning(OFFLINE_HINT)
    st.stop()
hosts, default = overview["hosts"], cfg["default"]
rules = cfg["rules"]
groups = sorted({v["group"] for v in hosts.values()} | set(rules), key=group_rank)

# ---------- 所有群組總覽 ----------
st.subheader("📋 各群組監控規則總覽")
st.dataframe(pd.DataFrame([{"群組": g, "主機數": sum(1 for v in hosts.values() if v["group"] == g),
                            **rule_text(rules.get(g, default))} for g in groups]),
             hide_index=True, width="stretch", alt="各群組監控規則總覽")

# ---------- 單一群組詳細設定 ----------
st.subheader("🛠️ 群組詳細設定")
g = st.selectbox("選擇群組", groups, key="rule_group")
members = [v for v in hosts.values() if v["group"] == g and v["status"] == "running"]
avg_conn = int(sum(v["connections"] for v in members) / len(members)) if members else 0
if k(g, "focus", "") not in st.session_state:  # 第一次開啟該群組：載入後端目前的規則
    load_rule(g, rules.get(g, default))

st.selectbox("首要監控項目（切換時自動帶入建議值）", list(FOCUS_LABELS), format_func=FOCUS_LABELS.get,
             key=k(g, "focus", ""), on_change=apply_preset, args=(g, default, avg_conn))

c1, c2 = st.columns(2)
with c1.container(border=True):
    st.markdown("**🧮 CPU**")
    st.toggle("監控 CPU 使用率", key=k(g, "cpu", "enabled"))
    st.slider("CPU 告警門檻 (%)", 1, 100, key=k(g, "cpu", "threshold"),
              disabled=not st.session_state[k(g, "cpu", "enabled")])
with c2.container(border=True):
    st.markdown("**🧠 記憶體**")
    st.toggle("監控記憶體使用率", key=k(g, "memory", "enabled"))
    st.slider("記憶體告警門檻 (%)", 1, 100, key=k(g, "memory", "threshold"),
              disabled=not st.session_state[k(g, "memory", "enabled")])

c3, c4 = st.columns(2)
with c3.container(border=True):
    st.markdown("**💾 磁碟**")
    st.toggle("監控磁碟使用率", key=k(g, "disk", "enabled"))
    st.slider("磁碟告警門檻 (%)", 1, 100, key=k(g, "disk", "threshold"),
              disabled=not st.session_state[k(g, "disk", "enabled")])
with c4.container(border=True):
    st.markdown("**🌐 網路**")
    st.toggle("監控網路連線", key=k(g, "network", "enabled"))
    st.number_input("連線數下限（低於或等於即告警；0 表示僅在完全斷線時告警）", 0, 100000, step=50,
                    key=k(g, "network", "min_connections"),
                    disabled=not st.session_state[k(g, "network", "enabled")])
    st.caption(f"此群組目前平均連線數：{avg_conn:,}（建議下限約為平常的 30%：{int(avg_conn * 0.3):,}）")

c5, c6 = st.columns(2)
with c5.container(border=True):
    st.markdown("**🔥 單一程序暴走**")
    st.toggle("監控單一程序資源占用", key=k(g, "process", "enabled"))
    off = not st.session_state[k(g, "process", "enabled")]
    st.slider("程序 CPU 門檻 (%)", 1, 100, key=k(g, "process", "cpu"), disabled=off)
    st.slider("程序記憶體門檻 (%)", 1, 100, key=k(g, "process", "memory"), disabled=off)
with c6.container(border=True):
    st.markdown("**📈 記憶體持續緩升（疑似 Memory Leak）**")
    st.toggle("監控記憶體緩升趨勢", key=k(g, "memory_leak", "enabled"))
    st.slider("連續 5 筆回報累計上升幅度 (%)", 1, 50, key=k(g, "memory_leak", "rise"),
              disabled=not st.session_state[k(g, "memory_leak", "enabled")])

# ---------- 套用前影響試算：以各主機最新一筆回報估算會觸發告警的台數 ----------
rule = collect(g)
hits = {
    "CPU": sum(v["cpu"] > rule["cpu"]["threshold"] for v in members) if rule["cpu"]["enabled"] else 0,
    "記憶體": sum(v["memory"] > rule["memory"]["threshold"] for v in members) if rule["memory"]["enabled"] else 0,
    "磁碟": sum(v["disk"] > rule["disk"]["threshold"] for v in members) if rule["disk"]["enabled"] else 0,
    "網路": sum(v["connections"] <= rule["network"]["min_connections"] for v in members)
    if rule["network"]["enabled"] else 0,
}
st.info(f"**套用前試算**：以 {g} 群組 {len(members)} 台主機的最新數據，套用後會觸發告警的台數 → "
        + "、".join(f"{name} {n} 台" for name, n in hits.items()))

s1, s2, _ = st.columns([1, 1, 2])
if s1.button("💾 儲存此群組設定", type="primary", width="stretch"):
    result = call("post", "/config", {"rules": {g: rule}})
    st.session_state.rule_msg = f"✅ 已儲存 {g} 的監控規則，下一個回報週期生效。" if result else "❌ 儲存失敗，請確認後端是否運作。"
    st.rerun()
s2.button("↩️ 還原為預設值", width="stretch", on_click=load_rule, args=(g, default),
          help="只還原畫面上的數值，按「儲存」後才會生效")
if "rule_msg" in st.session_state:
    msg = st.session_state.pop("rule_msg")
    (st.success if msg.startswith("✅") else st.error)(msg)
