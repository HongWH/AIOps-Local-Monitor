"""異動註冊平台：定義異動的「預期影響邊界」，驅動後端三態歸因；一張單可涵蓋多台主機。
維護時間一律以按下送出的當下為起點。

啟動：streamlit run change_portal.py --server.port 8503
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import streamlit as st

API_URL = "http://127.0.0.1:8000/api"
TZ = ZoneInfo("Asia/Taipei")  # 與後端一致的時間基準
DURATIONS = {"10 分鐘": 10, "30 分鐘": 30, "1 小時": 60, "2 小時": 120, "4 小時": 240, "自訂": 0}  # 維護時長選項
STATE_TEXT = {"scheduled": "排程中", "active": "進行中", "expired": "已結束"}

st.set_page_config(page_title="異動註冊平台", page_icon="", layout="wide")


def call(method: str, path: str, payload: dict | None = None):
    """呼叫後端 API；失敗時回傳 None。"""
    try:
        r = requests.request(method, f"{API_URL}{path}", json=payload, timeout=3)
        r.raise_for_status()
        return r.json()
    except requests.RequestException:
        return None


def submit_change(payload: dict) -> tuple[dict | None, str]:
    """送出 Change；失敗時回傳後端的具體錯誤原因，方便排查。"""
    try:
        r = requests.post(f"{API_URL}/changes", json=payload, timeout=3)
    except requests.RequestException:
        return None, "無法連線到後端，請確認後端（Port 8000）是否運作。"
    if r.ok:
        return r.json(), ""
    detail = r.json().get("detail", r.text) if "json" in r.headers.get("content-type", "") else r.text
    if isinstance(detail, list):  # FastAPI 欄位驗證錯誤
        if any(d.get("loc", [])[-1:] == ["host"] for d in detail):
            return None, "後端仍是舊版（不支援多台主機），請在後端終端機按 Ctrl+C 後重新啟動。"
        detail = "；".join(str(d.get("msg", d)).removeprefix("Value error, ") for d in detail)
    return None, f"後端拒絕（HTTP {r.status_code}）：{detail}"


st.title("異動註冊平台")
metrics, meta = call("get", "/metrics"), call("get", "/meta")
if metrics is None or meta is None:
    st.warning("無法連線到後端（http://127.0.0.1:8000）。請先啟動：`python -m uvicorn backend:app --port 8000`")
    st.stop()
types, kind_labels = meta["change_types"], meta["kind_labels"]
hosts = sorted(metrics["hosts"])
host_groups = {h: metrics["hosts"][h]["group"] for h in hosts}
groups = sorted(set(host_groups.values()))


def host_text(names: list[str], limit: int = 3) -> str:
    """主機清單的精簡顯示：超過 limit 台時以「等 N 台」表示。"""
    return "、".join(names) if len(names) <= limit else f"{'、'.join(names[:limit])} 等 {len(names)} 台"


# ---------- 註冊表單（5 個欄位） ----------
st.header("註冊異動")
if hosts:
    # 兩種選取方式互斥：整個群組一次涵蓋全部主機；指定主機則逐台挑選（可用群組篩選縮小清單）
    mode = st.segmented_control("選取方式", ["整個群組", "指定主機"], default="指定主機", key="pick_mode") \
        or "指定主機"
    if mode == "整個群組":
        size = {g: sum(1 for h in hosts if host_groups[h] == g) for g in groups}
        picked_groups = st.multiselect("目標群組（可複選）", groups, key="pick_groups",
                                       format_func=lambda g: f"{g}（{size[g]} 台）", placeholder="選擇群組，例如 PROD")
        targets = [h for h in hosts if host_groups[h] in picked_groups]
    else:
        f1, f2 = st.columns([1, 3])
        flt = f1.selectbox("群組篩選", ["全部群組"] + groups, key="host_filter")
        chosen = st.session_state.get("pick_hosts", [])
        options = sorted({h for h in hosts if flt == "全部群組" or host_groups[h] == flt} | set(chosen))
        targets = sorted(f2.multiselect("目標主機（可複選，輸入文字可搜尋）", options, key="pick_hosts",
                                        placeholder="選擇主機，例如 PROD01、PROD02"))
else:  # 後端尚無主機資料：改為手動輸入
    st.warning("後端目前沒有主機資料，請先啟動 Event 產生器（port 8502），或手動輸入主機名稱。")
    raw = st.text_input("目標主機（多台以逗號分隔）", placeholder="例如 PROD01, PROD02")
    targets = sorted({h.strip().upper() for h in raw.split(",") if h.strip()})
if targets:
    st.caption(f"已選 {len(targets)} 台：{host_text(targets, 10)}")
else:
    st.caption("尚未選擇任何主機。")
change_type = st.selectbox("異動項目", list(types), format_func=lambda k: types[k]["label"])
t1, t2 = st.columns(2)
reboot = t1.toggle("需要重開機", value=False)
network = t2.toggle("有網路連線異常疑慮", value=False)

# 維護時長：從按下「送出」的當下開始計算
choice = st.segmented_control("維護時長（從送出時起算）", list(DURATIONS), default="10 分鐘", key="duration") or "10 分鐘"
minutes = DURATIONS[choice]
if choice == "自訂":
    minutes = st.number_input("自訂維護分鐘數", 1, 1440, 60, step=5, key="custom_minutes")
st.caption(f"送出後立即生效，維護 {minutes} 分鐘。")

# 預期影響邊界預覽：讓註冊者清楚知道哪些事件會被視為計畫內
allowed = set(types[change_type]["allowed_kinds"]) | ({"host_reboot", "no_report"} if reboot else set()) \
    | ({"network_down", "no_report"} if network else set())
st.info(f"**預期影響邊界**（送出後 {minutes} 分鐘內）：維護期間 "
        + "、".join(kind_labels[k] for k in sorted(allowed))
        + " 將被自動降噪；其餘事件（例如服務崩潰"
        + ("" if reboot else "、主機重開機") + ("" if network else "、網路中斷")
        + "）視為違反聲明，列為非日常異常。")

if st.button(f"送出異動（{len(targets)} 台）", type="primary", disabled=not targets):
    start = datetime.now(TZ).replace(microsecond=0)  # 以送出當下為準
    end = start + timedelta(minutes=minutes)
    result, error = submit_change({
        "hosts": targets, "change_type": change_type, "reboot_required": reboot, "network_impact": network,
        "start_at": start.isoformat(), "end_at": end.isoformat()})
    if result:
        st.success(f"已註冊 {result['id']}：{host_text(result['hosts'])}（{types[change_type]['label']}）")
    else:
        st.error(f"註冊失敗：{error}")

# ---------- Change 清單 ----------
st.divider()
st.header("異動清單")
st.button("重新整理")
changes = call("get", "/changes") or []
live = [c for c in changes if c["state"] != "expired"]
expired = [c for c in changes if c["state"] == "expired"]

if not live:
    st.info("目前沒有進行中的異動。")
else:
    widths = [1, 2, 1.2, 0.8, 0.8, 2.1, 1, 1.3]
    for col, title in zip(st.columns(widths), ["單號", "主機", "異動項目", "重開機", "網路疑慮", "時間窗", "狀態", "操作"]):
        col.markdown(f"**{title}**")
    for c in live:
        row = st.columns(widths)
        row[0].write(c["id"])
        row[1].markdown(host_text(c["hosts"]), help="、".join(c["hosts"]))
        row[2].write(types[c["change_type"]]["label"])
        row[3].write("是" if c["reboot_required"] else "否")
        row[4].write("是" if c["network_impact"] else "否")
        row[5].write(f"{c['start_at'][5:16].replace('T', ' ')} ～ {c['end_at'][11:16]}")
        row[6].write(STATE_TEXT[c["state"]])
        if row[7].button("結案 / 移除", key=f"close_{c['id']}"):
            call("delete", f"/changes/{c['id']}")
            st.rerun()

with st.expander(f"已結束的異動（{len(expired)}）", expanded=False):
    if expired:
        st.dataframe(pd.DataFrame([{
            "單號": c["id"], "台數": len(c["hosts"]), "主機": "、".join(c["hosts"]), "異動項目": types[c["change_type"]]["label"],
            "重開機": "是" if c["reboot_required"] else "否", "網路疑慮": "是" if c["network_impact"] else "否",
            "開始": c["start_at"][:16].replace("T", " "), "結束": c["end_at"][:16].replace("T", " "),
            "備註": c.get("note", "")} for c in expired]), hide_index=True, width="stretch")
    else:
        st.caption("尚無已結束的異動。")
