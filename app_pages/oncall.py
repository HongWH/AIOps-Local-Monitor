"""值班總覽：整體狀態 → 各群組狀態（哪個群組有問題）→ 問題主機（哪幾台有問題）。

點選問題主機會跳出「主機詳細狀態」視窗。（VM 操控功能之後再加入。）
"""
import html
from collections import defaultdict

import pandas as pd
import streamlit as st

from app_pages.common import OFFLINE_HINT, REFRESH_SECONDS, call, group_rank
from app_pages.host_table import host_table

# 主機狀態：健康狀態 -> (名稱, 顏色, 徽章顏色)；順序即嚴重程度
HEALTH = {
    "anomaly": ("需處理", "#d64545", "red"),
    "suspected": ("需確認", "#e08a1e", "orange"),
    "offline": ("離線", "#8a8f98", "gray"),
    "maintenance": ("維護中", "#2f7fd8", "blue"),
    "normal": ("正常", "#2e9e5b", "green"),
}
SEVERITY = {k: i for i, k in enumerate(HEALTH)}
# 事件歸因 -> (名稱, 徽章顏色)
CAUSE = {"unexpected_anomaly": ("需處理", "red"), "suspected_unregistered": ("需確認", "orange"),
         "planned_change": ("可不理", "blue")}
STATUS_TEXT = {"running": "執行中", "rebooting": "重開機中", "isolated": "已隔離", "offline": "失聯（未回報）",
               "pending": "尚未回報"}
TILES_PER_ROW = 4
MAX_DOTS = 300  # 群組卡片最多畫出的主機方塊數（問題主機優先）


def hhmmss(ts: str | None) -> str:
    return ts[11:19] if ts else ""


def badge(health: str, text: str | None = None) -> str:
    name, _, color = HEALTH[health]
    return f":{color}-badge[{text or name}]"


# ---------- 互動：選群組、開主機詳細視窗 ----------
def pick_group(group: str | None) -> None:
    st.session_state.focus_group = group


def open_host(host: str) -> None:
    """開啟主機詳細視窗（由 fragment 觸發整頁重跑後顯示）。"""
    st.session_state.dlg_host, st.session_state.dlg_pending, st.session_state.dlg_show = host, True, True


def close_host() -> None:
    st.session_state.dlg_host = None


@st.dialog("主機詳細狀態", width="large", on_dismiss=close_host)
def host_dialog(host: str) -> None:
    """單一主機：狀態、目前數值、目前異常與趨勢。"""
    detail = call("get", f"/hosts/{host}")
    if not detail:
        st.error(f"找不到 {host} 的資料，主機可能已被移除或後端未連線。")
        return
    st.markdown(f"### {host}　{badge(detail['health'])}")
    info = detail.get("info") or {}
    st.caption(f"群組 {detail['group']}｜主機狀態：{STATUS_TEXT.get(detail['status'], detail['status'])}"
               + (f"｜維護中 Change：{detail['active_change']}" if detail["active_change"] else ""))
    if info:  # 主機清單（Excel 匯入）中的資料
        st.caption("｜".join(f"{name}：{info[key]}" for key, name in (
            ("ip", "IP"), ("os", "作業系統"), ("description", "用途"), ("owner", "負責人")) if info.get(key)))
    last = detail["history"][-1] if detail["history"] else {}
    m = st.columns(4)
    for col, key, name, unit in zip(m, ("cpu", "memory", "disk", "connections"), ("CPU", "記憶體", "磁碟", "連線數"),
                                    ("%", "%", "%", "")):
        col.metric(name, "—" if last.get(key) is None else f"{last[key]:,}{unit}")

    opened = [e for e in detail["events"] if not e["resolved_at"] or e.get("held")]
    st.markdown(f"**目前異常（{len(opened)}）**")
    if opened:
        st.dataframe(pd.DataFrame([{
            "判定": CAUSE[e["likely_cause"]][0], "異常類型": e["summary"] + ("（已結束，待確認）" if e["resolved_at"] else ""), "開始": hhmmss(e["started_at"]),
            "說明": e["evidence"]} for e in opened]), hide_index=True, width="stretch", alt="目前異常")
    else:
        st.success("這台主機目前沒有異常。")
    if detail["history"]:
        hist = pd.DataFrame(detail["history"])
        hist["時間"] = pd.to_datetime(hist["timestamp"])
        hist = hist.set_index("時間").rename(columns={"cpu": "CPU", "memory": "記憶體", "disk": "磁碟"})
        st.line_chart(hist[["CPU", "記憶體", "磁碟"]], y_label="使用率 (%)", height=200)
    with st.expander("近期事件與最新 Log"):
        if detail["events"]:
            st.dataframe(pd.DataFrame([{
                "開始": hhmmss(e["started_at"]), "判定": CAUSE[e["likely_cause"]][0], "事件": e["summary"],
                "狀態": "持續中" if not e["resolved_at"] else ("已結束，待確認" if e.get("held") else "已解除"), "說明": e["evidence"]}
                for e in detail["events"]]), hide_index=True, width="stretch", alt="近期事件")
        st.code(detail["log"] or "（尚無 Log）", language="log")
    st.button("重新整理", icon=":material/refresh:", help="重新讀取這台主機的最新狀態")


# ---------- 區塊 1：整體狀態 ----------
def overall(hosts: dict, groups: dict[str, list[str]], stats: dict) -> None:
    count = {k: sum(v["health"] == k for v in hosts.values()) for k in HEALTH}
    bad_groups = [g for g, hs in groups.items() if any(hosts[h]["health"] in ("anomaly", "suspected") for h in hs)]
    if count["anomaly"] or count["suspected"]:
        color = HEALTH["anomaly" if count["anomaly"] else "suspected"][1]
        text = (f"{len(bad_groups)} 個群組有問題：{'、'.join(bad_groups[:6])}{' 等' if len(bad_groups) > 6 else ''}"
                f"　｜　需處理 {count['anomaly']} 台、需確認 {count['suspected']} 台")
    else:
        color, text = HEALTH["normal"][1], "所有群組運作正常"
    st.markdown(f"<div style='border-left:8px solid {color};padding:10px 16px;border-radius:6px;"
                f"background:{color}14;font-size:1.25rem;font-weight:600;color:{color}'>{html.escape(text)}</div>",
                unsafe_allow_html=True)
    with st.container(horizontal=True):
        st.metric("主機總數", f"{len(hosts):,}", border=True)
        for k in HEALTH:
            st.metric(HEALTH[k][0], f"{count[k]:,}", border=True)
        st.metric("已自動排除告警", f"{stats['suppressed_count']:,} 封", border=True,
                  help=f"符合已登記 Change 的告警，系統自動排除（降噪率 {stats['noise_reduction_rate']}%）")


# ---------- 區塊 2：各群組狀態 ----------
def dots(names: list[str], hosts: dict) -> str:
    """每台主機一個色塊（滑鼠移上去顯示主機名稱），問題主機排前面。"""
    shown = names[:MAX_DOTS]
    cells = "".join(
        f"<span title='{html.escape(h)}：{HEALTH[hosts[h]['health']][0]}' style='display:inline-block;width:12px;"
        f"height:12px;margin:1px;border-radius:2px;background:{HEALTH[hosts[h]['health']][1]}'></span>"
        for h in shown)
    more = f"<span style='font-size:0.75rem;opacity:0.7'> +{len(names) - MAX_DOTS}</span>" if len(names) > MAX_DOTS else ""
    return f"<div style='line-height:0;min-height:30px'>{cells}{more}</div>"


def group_grid(hosts: dict, groups: dict[str, list[str]]) -> None:
    def worst(g: str) -> str:
        return min((hosts[h]["health"] for h in groups[g]), key=SEVERITY.get)

    def attention(g: str) -> int:
        """排序用：維護中不需特別關注，視同正常，排在有異常的群組之後。"""
        w = worst(g)
        return SEVERITY["normal"] if w == "maintenance" else SEVERITY[w]

    order = sorted(groups, key=lambda g: (attention(g),
                                          -sum(hosts[h]["health"] == worst(g) for h in groups[g]), group_rank(g)))
    focus = st.session_state.get("focus_group")
    st.subheader("各群組狀態")
    st.caption("有異常的群組排在最前面；每個方塊代表一台主機（滑鼠移上去可看主機名稱）。按「查看」列出該群組的問題主機。")
    for start in range(0, len(order), TILES_PER_ROW):
        cols = st.columns(TILES_PER_ROW)
        for col, g in zip(cols, order[start:start + TILES_PER_ROW]):
            names = sorted(groups[g], key=lambda h: (SEVERITY[hosts[h]["health"]], h))
            c = {k: sum(hosts[h]["health"] == k for h in names) for k in HEALTH}
            w = worst(g)
            label = HEALTH[w][0] + (f" {c[w]} 台" if w != "normal" else "")
            with col.container(border=True):
                st.markdown(f"**{g}**　{badge(w, label)}")
                st.caption(f"{len(names)} 台｜正常 {c['normal']}"
                           + "".join(f"｜{HEALTH[k][0]} {c[k]}" for k in HEALTH if k != "normal" and c[k]))
                st.markdown(dots(names, hosts), unsafe_allow_html=True)
                problems = len(names) - c["normal"] - c["maintenance"]  # 維護中不算需要關注
                st.button("查看" if problems else "無需關注", key=f"grp_{g}", width="stretch",
                          disabled=not problems, on_click=pick_group, args=(g,),
                          type="primary" if focus == g else "secondary")


# ---------- 區塊 3：問題主機 ----------
def problem_hosts(hosts: dict, events: list[dict]) -> None:
    focus = st.session_state.get("focus_group")
    focus = focus if focus in {v["group"] for v in hosts.values()} else None
    by_host = defaultdict(list)
    for e in events:
        if not e["resolved_at"] or e.get("held"):  # held：違反 Change 聲明、Change 結案前持續保留
            by_host[e["host"]].append(e)
    scoped = sorted((h for h, v in hosts.items() if v["health"] != "normal" and (focus is None or v["group"] == focus)),
                    key=lambda h: (SEVERITY[hosts[h]["health"]], h))
    names = [h for h in scoped if hosts[h]["health"] != "maintenance"]
    quiet = [h for h in scoped if hosts[h]["health"] == "maintenance"]
    head, btn = st.columns([4, 1], vertical_alignment="bottom")
    head.subheader(f"問題主機：{focus or '全部群組'}（{len(names)} 台）")
    if focus:
        btn.button("顯示全部群組", on_click=pick_group, args=(None,), width="stretch")
    st.caption("依嚴重程度排序：需處理 → 需確認 → 離線。在列上點兩下開啟主機詳細狀態。")
    now = pd.Timestamp.now(tz="Asia/Taipei")
    colors = {v[0]: v[1] for v in HEALTH.values()}

    def rows_of(hs: list[str]) -> list[dict]:
        rows = []
        for h in hs:
            evs = sorted(by_host[h], key=lambda e: list(CAUSE).index(e["likely_cause"]))
            main = [e for e in evs if e["likely_cause"] != "planned_change"] or evs
            rows.append({
                "狀態": HEALTH[hosts[h]["health"]][0], "主機": h, "群組": hosts[h]["group"],
                "異常": "、".join(dict.fromkeys(e["summary"] + ("（已結束，待確認）" if e["resolved_at"] else "")
                                              for e in main)) or STATUS_TEXT.get(hosts[h]["status"], ""),
                "持續": (f"{int((now - min(pd.Timestamp(e['started_at']) for e in main)).total_seconds() // 60)} 分"
                         if main else ""),
                "說明": main[0]["evidence"] if main else "",
            })
        return rows

    if names:
        host_table(rows_of(names), key_column="主機", color_column="狀態", colors=colors, key="problem_table",
                   on_open=open_host)
    else:
        st.success("沒有需要處理或確認的主機。")
    if quiet:  # 維護中：符合已登記異動，可不理，需要時再展開
        with st.expander(f"維護中（{len(quiet)} 台，可不理）"):
            st.caption("這些主機正在已登記的異動時間窗內，異常已自動降噪。在列上點兩下可查看詳細狀態。")
            host_table(rows_of(quiet), key_column="主機", color_column="狀態", colors=colors, key="quiet_table",
                       on_open=open_host)


# ---------- 頁面 ----------
st.title("值班總覽")
st.caption("先看最上方的整體狀態，再看哪個群組有問題，最後點進問題主機。")
with st.expander("使用說明"):
    st.markdown(f"""
- **整體狀態**：紅色表示有主機需處理；全部正常時顯示綠色。下方數字為各狀態的主機台數。
- **各群組狀態**：每張卡片是一個群組，有問題的排在最前面。每個方塊代表一台主機，顏色代表狀態：
  - :red-badge[需處理] 沒有登記 Change，或維護時出現 Change 沒宣告的狀況
  - :orange-badge[需確認] 沒有登記 Change，但看起來像維護作業，請向負責人確認
  - :gray-badge[離線] 重開機、網路中斷或尚未回報
  - :blue-badge[維護中] 符合已登記 Change 的預期影響，可不理
  - :green-badge[正常]
- **問題主機**：按群組卡片的「查看」只看該群組；在列上點兩下可看數值、異常與趨勢；維護中的主機收在下方折疊區。
- **歷史 Log**：傳統監控會寄出的原始告警，平常不需要看，預設折疊。
- 畫面每 {REFRESH_SECONDS} 秒自動更新（側邊欄可關閉）；開啟主機詳細視窗時暫停更新。
""")
st.sidebar.button("重新整理數據", icon=":material/refresh:", width="stretch")
auto = st.sidebar.toggle(f"自動更新（每 {REFRESH_SECONDS} 秒）", value=True)
if st.sidebar.button("清空後端資料（含 Change）", icon=":material/delete:", width="stretch"):
    call("post", "/reset")
dialog_open = bool(st.session_state.get("dlg_host"))


@st.fragment(run_every=REFRESH_SECONDS if auto and not dialog_open else None)  # 視窗開啟時暫停更新
def live_view() -> None:
    """自動更新區：以 fragment 局部重繪。"""
    overview = call("get", "/metrics")
    event_data = call("get", "/events?raw_limit=150&event_limit=500")
    hosts = overview["hosts"] if overview else None
    if hosts is None or event_data is None:
        st.warning(OFFLINE_HINT)
        return
    if not hosts:
        st.info("尚未有任何主機。請先到「主機清單管理」匯入主機清單，或由 Agent 依 docs/API.md 回報數據。")
        return
    groups: dict[str, list[str]] = defaultdict(list)
    for h, v in hosts.items():
        groups[v["group"]].append(h)

    overall(hosts, groups, event_data["stats"])
    st.write("")
    group_grid(hosts, groups)
    st.write("")
    problem_hosts(hosts, event_data["events"])

    # ---------- 歷史 Log：傳統監控逐封寄出的原始告警，平常不需要看，預設折疊 ----------
    with st.expander("歷史 Log", expanded=False):
        stats = event_data["stats"]
        st.caption(f"傳統監控寄出的原始告警，未經任何過濾（累計 {stats['raw_alarm_count']} 封，顯示最近 150 封）")
        lines = "".join(
            f"<div style='font-family:monospace;font-size:12px;padding:2px 0;"
            f"border-bottom:1px solid rgba(128,128,128,0.15)'>{hhmmss(a['timestamp'])}　<b>{a['host']}</b>　"
            f"{html.escape(a['summary'])}　<span style='opacity:0.7'>{html.escape(a['message'])}</span></div>"
            for a in event_data["raw_stream"])
        with st.container(height=360):
            st.markdown(lines or "尚無告警。", unsafe_allow_html=True)

    if st.session_state.pop("dlg_pending", False):  # 有主機被點選：整頁重跑以開啟視窗並暫停更新
        st.rerun()


live_view()
if st.session_state.pop("dlg_show", False) and st.session_state.get("dlg_host"):  # 只在點擊當次開啟，避免重複彈出
    host_dialog(st.session_state.dlg_host)
