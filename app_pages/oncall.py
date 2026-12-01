"""值班總覽頁：狀態卡 → 處置中 VM → 三個分頁（待處置異常／主機健康／噪點稽核）→ 歷史 Log（折疊）。

點選任何清單中的主機會跳出「主機詳細狀態與處置」視窗，健康狀態、異常、趨勢與隔離／重啟操作都在視窗內完成。
"""
import base64
import html

import pandas as pd
import streamlit as st

from app_pages.common import OFFLINE_HINT, REFRESH_SECONDS, call, group_rank

HEALTH_STYLE = {  # 健康狀態：顏色與說明
    "normal": ("#2e9e5b", "正常"), "maintenance": ("#2f7fd8", "維護中"),
    "anomaly": ("#d64545", "非預期異常"), "suspected": ("#e08a1e", "疑似未登記異動"),
    "offline": ("#8a8f98", "重開機／隔離中"),
}
CAUSE_LABEL = {"unexpected_anomaly": "🔴 非日常異常", "suspected_unregistered": "🟠 疑似未登記異動",
               "planned_change": "🔵 已排除噪點"}
CAUSE_ORDER = {"unexpected_anomaly": 0, "suspected_unregistered": 1, "planned_change": 2}
STATE_COLS = [("anomaly", "🔴 非預期"), ("suspected", "🟠 疑似未登記"), ("maintenance", "🔵 維護中"),
              ("offline", "⚪ 離線")]
SEVERITY = {"anomaly": 0, "suspected": 1, "offline": 2, "maintenance": 3, "normal": 4}  # 需關注主機排序
STATUS_TEXT = {"running": "執行中", "rebooting": "🔄 重開機中", "isolated": "🚫 已隔離"}
GROUP_BY = {  # 待處置異常的分群依據：顯示名稱 -> (事件欄位, 值的顯示轉換)
    "異常類型": ("summary", str),
    "主機群組": ("group", str),
    "來源層": ("source_layer", {"iLO": "iLO（底層狀態）", "Zabbix": "Zabbix（系統指標）",
                               "ELK": "ELK（應用日誌）"}.get),
    "歸因": ("likely_cause", CAUSE_LABEL.get),
}


def hhmmss(ts: str | None) -> str:
    return ts[11:19] if ts else ""


def card(title: str, value: str, sub: str, color: str | None = None) -> None:
    """狀態列指標卡。"""
    style = f"color:{color};" if color else ""
    st.markdown(f"<div style='font-size:0.9rem;opacity:0.75'>{title}</div>"
                f"<div style='font-size:2.6rem;font-weight:700;line-height:1.2;{style}'>{value}</div>"
                f"<div style='font-size:0.8rem;opacity:0.7'>{sub}</div>", unsafe_allow_html=True)


# ---------- 主機詳細視窗的開關 ----------
def open_host(host: str) -> None:
    """開啟主機詳細視窗（由 fragment 觸發整頁重跑後顯示）。"""
    st.session_state.dlg_host, st.session_state.dlg_pending, st.session_state.ctrl_msg = host, True, ""


def close_host() -> None:
    """關閉主機詳細視窗，並清除各表格的勾選狀態。"""
    st.session_state.dlg_host = None
    for key in ("pick_anom", "pick_host"):
        st.session_state.pop(key, None)


def on_pick(table_key: str, rows_key: str) -> None:
    """表格勾選一列 → 開啟該主機的詳細視窗。"""
    rows = st.session_state[table_key].selection.rows
    if rows:
        open_host(st.session_state[rows_key][rows[0]])


def control(host: str, action: str, label: str) -> None:
    ok = call("post", "/control", {"host": host, "action": action})
    st.session_state.ctrl_msg = (f"✅ 已對 {host} 送出「{label}」，約 {REFRESH_SECONDS} 秒內生效，可按「重新整理」確認。"
                                 if ok else f"❌ 對 {host} 送出「{label}」失敗。")


def take_screenshot(host: str) -> None:
    """擷取 VM 畫面：結果存入 session_state，畫面凍結在擷取當下。"""
    shot = call("get", f"/hosts/{host}/screenshot")
    st.session_state.shots = st.session_state.get("shots", {}) | ({host: shot} if shot else {})
    st.session_state.ctrl_msg = "📸 已擷取，請切到「工作管理員截圖」分頁查看。" if shot else f"❌ 擷取 {host} 畫面失敗。"


def task_manager(shot: dict) -> None:
    """以「工作管理員」樣式呈現截圖；後端有真實截圖（base64 PNG）時直接顯示圖片。"""
    st.caption(f"擷取時間 {hhmmss(shot['captured_at'])}｜狀態：{STATUS_TEXT.get(shot['status'], shot['status'])}｜"
               + ("真實截圖" if shot["mode"] == "real"
                  else "模擬畫面：依擷取當下的回報資料繪製（尚未串接真實 VM 截圖）"))
    if shot["image"]:
        st.image(base64.b64decode(shot["image"]), alt=f"{shot['host']} 工作管理員截圖")
        return
    if shot["processes"]:
        st.dataframe(pd.DataFrame([{
            "名稱": p["name"], "PID": p["pid"], "CPU": p["cpu"], "記憶體": p["memory"],
        } for p in shot["processes"]]), hide_index=True, width="stretch", alt="處理程序清單",
            column_config={k: st.column_config.ProgressColumn(k, min_value=0, max_value=100, format="%.1f%%")
                           for k in ("CPU", "記憶體")})
    perf = shot["performance"]
    cols = st.columns(4)
    for col, (key, name, unit) in zip(cols, [("cpu", "CPU", "%"), ("memory", "記憶體", "%"),
                                             ("disk", "磁碟", "%"), ("connections", "乙太網路", "")]):
        with col:
            st.metric(name, f"{perf[key][-1]:g}{unit}")
            st.area_chart(pd.DataFrame({name: perf[key]}), height=90, x_label="", y_label="")


@st.dialog("🖥️ 主機詳細狀態與處置", width="large", on_dismiss=close_host)
def host_dialog(host: str) -> None:
    """單一主機：健康狀態、目前異常、處置操作、趨勢與截圖，全部集中在一個視窗。"""
    detail = call("get", f"/hosts/{host}")
    if not detail:
        st.error(f"找不到 {host} 的資料，主機可能已被移除或後端未連線。")
        return
    if "health" not in detail:  # 相容舊版後端：從總覽資料補上健康狀態與生效 Change
        info = ((call("get", "/metrics") or {}).get("hosts") or {}).get(host, {})
        detail["health"] = info.get("health", "normal")
        detail["active_change"] = info.get("active_change")
    color, text = HEALTH_STYLE[detail["health"]]
    last = detail["history"][-1]
    st.markdown(f"### {host}　<span style='color:{color}'>■ {text}</span>", unsafe_allow_html=True)
    st.caption(f"群組 {detail['group']}｜主機狀態：{STATUS_TEXT.get(detail['status'], detail['status'])}"
               + (f"｜生效 Change：{detail['active_change']}" if detail["active_change"] else "")
               + (f"｜待執行指令：{', '.join(detail['pending'])}" if detail["pending"] else ""))
    m = st.columns(4)
    m[0].metric("CPU", f"{last['cpu']}%")
    m[1].metric("記憶體", f"{last['memory']}%")
    m[2].metric("磁碟", f"{last['disk']}%")
    m[3].metric("連線數", f"{last['connections']:,}")

    status = detail["status"]
    b = st.columns(5)
    b[0].button("🚫 隔離", width="stretch", disabled=status != "running", help="切斷網路連線，避免異常擴散",
                on_click=control, args=(host, "isolate", "隔離 VM"))
    b[1].button("🔄 重啟", width="stretch", disabled=status == "rebooting", help="重開機嘗試恢復（記錄為值班人員操作）",
                on_click=control, args=(host, "reboot", "重啟 VM"))
    b[2].button("✅ 解除隔離", width="stretch", disabled=status != "isolated",
                on_click=control, args=(host, "unisolate", "解除隔離"))
    b[3].button("📸 擷取畫面", width="stretch", help="擷取工作管理員畫面，凍結在擷取當下供事後比對",
                on_click=take_screenshot, args=(host,))
    b[4].button("🔄 重新整理", width="stretch", help="重新讀取這台主機的最新狀態")
    if st.session_state.get("ctrl_msg"):
        st.caption(st.session_state.ctrl_msg)

    opened = [e for e in detail["events"] if not e["resolved_at"]]
    t_now, t_trend, t_proc, t_hist, t_shot = st.tabs(
        [f"目前異常（{len(opened)}）", "趨勢", "處理程序與 Log", "近期事件", "工作管理員截圖"])
    with t_now:
        if opened:
            st.dataframe(pd.DataFrame([{
                "異常類型": e["summary"], "來源": e["source_layer"], "歸因": CAUSE_LABEL[e["likely_cause"]],
                "開始": hhmmss(e["started_at"]), "證據": e["evidence"]} for e in opened]),
                hide_index=True, width="stretch", alt="目前異常")
        else:
            st.success("這台主機目前沒有進行中的異常。")
    with t_trend:
        hist = pd.DataFrame(detail["history"])
        hist["時間"] = pd.to_datetime(hist["timestamp"])
        hist = hist.set_index("時間").rename(columns={"cpu": "CPU", "memory": "記憶體", "disk": "磁碟"})
        st.line_chart(hist[["CPU", "記憶體", "磁碟"]], y_label="使用率 (%)", height=220)
    with t_proc:
        procs = sorted(detail["processes"], key=lambda p: p["cpu"], reverse=True)
        if procs:
            st.dataframe(pd.DataFrame(procs)[["pid", "name", "cpu", "memory"]]
                         .rename(columns={"pid": "PID", "name": "程序", "cpu": "CPU%", "memory": "記憶體%"}),
                         hide_index=True, width="stretch", alt="處理程序")
        else:
            st.caption("無程序資料（主機可能正在重開機）。")
        st.code(detail["log"], language="log")
    with t_hist:
        if detail["events"]:
            st.dataframe(pd.DataFrame([{
                "開始": hhmmss(e["started_at"]), "事件": e["summary"], "來源": e["source_layer"],
                "歸因": CAUSE_LABEL[e["likely_cause"]], "狀態": "持續中" if not e["resolved_at"] else "已解除",
                "證據": e["evidence"]} for e in detail["events"]]), hide_index=True, width="stretch", alt="近期事件")
        else:
            st.caption("此主機尚無事件。")
    with t_shot:
        shot = st.session_state.get("shots", {}).get(host)
        if shot:
            task_manager(shot)
        else:
            st.caption("尚未擷取。按上方「📸 擷取畫面」即可取得此主機的工作管理員畫面。")


# ---------- 主畫面各區塊 ----------
def group_summary(hosts: dict, groups: list[str]) -> pd.DataFrame:
    """依群組彙總各健康狀態台數（數千台時以群組為單位呈現）。"""
    rows = []
    for g in groups:
        states = [v["health"] for v in hosts.values() if v["group"] == g]
        row = {"群組": g, "主機數": len(states),
               "健康率": round(100 * states.count("normal") / len(states), 1) if states else 100.0}
        row.update({label: states.count(k) for k, label in STATE_COLS})
        rows.append(row)
    return pd.DataFrame(rows).sort_values(["🔴 非預期", "🟠 疑似未登記", "⚪ 離線", "🔵 維護中", "群組"],
                                          ascending=[False, False, False, False, True], ignore_index=True)


def on_pick_group() -> None:
    rows = st.session_state.pick_group.selection.rows
    st.session_state.focus_group = st.session_state.group_rows[rows[0]] if rows else None


def on_pick_category() -> None:
    rows = st.session_state.pick_cat.selection.rows
    st.session_state.anom_cat = st.session_state.cat_rows[rows[0]] if rows else None


def reset_category() -> None:
    st.session_state.anom_cat = None


def handled_panel(hosts: dict) -> None:
    """值班處置中的 VM：已隔離／重開機中的主機集中列出，避免處置後找不到。"""
    handled = sorted((h for h, v in hosts.items() if v["status"] in ("isolated", "rebooting")),
                     key=lambda h: (hosts[h]["status"] != "isolated", h))
    if not handled:
        return
    with st.container(border=True):
        st.markdown(f"**🚫 值班處置中的 VM（{len(handled)} 台）**　"
                    "<span style='font-size:0.8rem;opacity:0.7'>隔離只是先圍堵，異常會保留到解除隔離後重新判定</span>",
                    unsafe_allow_html=True)
        for h in handled:
            v = hosts[h]
            c = st.columns([1.2, 1.4, 2.4, 1.2, 1.2])
            c[0].markdown(f"**{h}**")
            c[1].markdown(STATUS_TEXT[v["status"]])
            c[2].markdown(f"<span style='color:{HEALTH_STYLE[v['health']][0]}'>■</span> "
                          f"{HEALTH_STYLE[v['health']][1]}" + ("　（指令執行中）" if v["pending"] else ""),
                          unsafe_allow_html=True)
            c[3].button("詳細", key=f"handled_open_{h}", width="stretch", on_click=open_host, args=(h,))
            if v["status"] == "isolated":
                c[4].button("✅ 解除隔離", key=f"handled_{h}", width="stretch", disabled=bool(v["pending"]),
                            on_click=control, args=(h, "unisolate", "解除隔離"))


def anomaly_tab(events: list[dict], hosts: dict) -> None:
    """待處置異常：分群統計（左）＋ 異常清單（右），勾選一筆即開啟主機詳細視窗。"""
    o1, o2, o3 = st.columns([2, 1, 1])
    by = o1.segmented_control("分群依據", list(GROUP_BY), default="異常類型", key="anom_by",
                              on_change=reset_category) or "異常類型"
    with_planned = o2.toggle("包含已排除噪點", key="anom_planned")
    with_resolved = o3.toggle("包含已解除事件", key="anom_resolved")
    pool = [e for e in events if (with_planned or e["likely_cause"] != "planned_change")
            and (with_resolved or not e["resolved_at"])]
    if not pool:
        st.success("目前沒有需要值班處置的異常 🎉")
        return

    field, label_of = GROUP_BY[by]
    cats: dict[str, list] = {}
    for e in pool:
        cats.setdefault(label_of(e[field]) or e[field], []).append(e)
    summary = pd.DataFrame([{
        by: c, "事件數": len(es), "主機數": len({e["host"] for e in es}),
        "🔴 非日常": sum(e["likely_cause"] == "unexpected_anomaly" for e in es),
        "🟠 疑似": sum(e["likely_cause"] == "suspected_unregistered" for e in es),
    } for c, es in cats.items()]).sort_values(["🔴 非日常", "🟠 疑似", "事件數"], ascending=False, ignore_index=True)
    st.session_state.cat_rows = summary[by].tolist()
    picked = st.session_state.get("anom_cat")
    picked = picked if picked in cats else None

    left, right = st.columns([1, 2.4])
    with left:
        st.caption("☑ 勾選一類 → 右側只看該類")
        st.dataframe(summary, hide_index=True, width="stretch", height=380, key="pick_cat",
                     on_select=on_pick_category, selection_mode="single-row", alt=f"依{by}分群的異常統計")
    with right:
        rows = sorted(cats[picked] if picked else pool,
                      key=lambda e: (CAUSE_ORDER[e["likely_cause"]], not e.get("focus"),
                                     e["resolved_at"] is not None, e["host"]))
        st.caption(f"**{picked or '全部'}**：{len(rows)} 筆｜☑ 勾選一筆 → 開啟主機詳細狀態與處置"
                   "｜標記：⭐ 首要監控項目、🔗 跨層關聯、🚫 主機已隔離")
        st.session_state.anom_hosts = [e["host"] for e in rows]
        now = pd.Timestamp.now(tz="Asia/Taipei")
        st.dataframe(pd.DataFrame([{
            "標記": ("⭐" if e.get("focus") else "") + ("🔗" if e.get("cross_layer") else "")
                    + ("🚫" if hosts.get(e["host"], {}).get("status") == "isolated" else ""),
            "主機": e["host"], "異常類型": e["summary"], "來源": e["source_layer"],
            "歸因": CAUSE_LABEL[e["likely_cause"]],
            "持續": (f"{int((now - pd.Timestamp(e['started_at'])).total_seconds() // 60)} 分"
                     if not e["resolved_at"] else "已解除"),
            "證據": e["evidence"],
        } for e in rows]), hide_index=True, width="stretch", height=380, key="pick_anom",
            on_select=lambda: on_pick("pick_anom", "anom_hosts"), selection_mode="single-row",
            column_config={"證據": st.column_config.TextColumn("證據", width="large")}, alt="待處置異常清單")


def health_tab(hosts: dict, groups: list[str]) -> None:
    """主機健康總覽：群組彙總（左）＋ 需關注主機（右），勾選主機即開啟詳細視窗。"""
    g_col, h_col = st.columns([1.1, 1])
    with g_col:
        summary = group_summary(hosts, groups)
        st.session_state.group_rows = summary["群組"].tolist()
        st.caption("各群組健康狀況｜☑ 勾選一個群組 → 右側只看該群組")
        st.dataframe(summary, hide_index=True, width="stretch", height=380, key="pick_group",
                     on_select=on_pick_group, selection_mode="single-row",
                     column_config={"健康率": st.column_config.ProgressColumn(
                         "健康率", min_value=0, max_value=100, format="%.1f%%")}, alt="各群組主機健康狀態彙總")
    with h_col:
        focus = st.session_state.get("focus_group")
        focus = focus if focus in groups else None
        abnormal = sorted((h for h, v in hosts.items()
                           if v["health"] != "normal" and (focus is None or v["group"] == focus)),
                          key=lambda h: (SEVERITY[hosts[h]["health"]], h))
        st.caption(f"需關注主機（{focus or '全部群組'}：{len(abnormal)} 台）｜☑ 勾選一台 → 開啟詳細狀態與處置")
        st.session_state.host_rows = abnormal
        if abnormal:
            st.dataframe(pd.DataFrame([{
                "主機": h, "健康": HEALTH_STYLE[hosts[h]["health"]][1], "主機狀態": STATUS_TEXT[hosts[h]["status"]],
                "CPU%": hosts[h]["cpu"], "記憶體%": hosts[h]["memory"],
                "Change": hosts[h]["active_change"] or "—"} for h in abnormal]),
                hide_index=True, width="stretch", height=380, key="pick_host",
                on_select=lambda: on_pick("pick_host", "host_rows"), selection_mode="single-row",
                alt="需關注主機清單")
        else:
            st.success("所選範圍內的主機全部正常。")


def audit_tab(planned: list[dict]) -> None:
    st.caption(f"共 {len(planned)} 筆被自動排除的噪點，以及每筆的排除依據（供事後稽核）")
    if planned:
        st.dataframe(pd.DataFrame([{
            "開始": hhmmss(e["started_at"]), "主機": e["host"], "事件": e["summary"], "來源": e["source_layer"],
            "對應 Change": e["change_id"] or "值班操作", "被收斂告警封數": e["raw_count"],
            "狀態": "持續中" if not e["resolved_at"] else "已解除", "排除依據": e["evidence"],
        } for e in planned]), hide_index=True, width="stretch", height=380, alt="已排除噪點稽核表")


# ---------- 頁面 ----------
st.sidebar.button("🔄 重新整理數據", width="stretch")
auto = st.sidebar.toggle(f"自動刷新（每 {REFRESH_SECONDS} 秒）", value=True)
if st.sidebar.button("🗑️ 清空後端資料（含 Change）", width="stretch"):
    call("post", "/reset")
dialog_open = bool(st.session_state.get("dlg_host"))


@st.fragment(run_every=REFRESH_SECONDS if auto and not dialog_open else None)  # 視窗開啟時暫停刷新
def live_view() -> None:
    """自動刷新區：以 fragment 局部重繪。"""
    overview = call("get", "/metrics")
    event_data = call("get", "/events?raw_limit=150&event_limit=500")
    hosts = overview["hosts"] if overview else None
    if hosts is None or event_data is None:
        st.warning(OFFLINE_HINT)
        return
    if not hosts:
        st.info("後端已連線，但尚未收到主機資料。請啟動：`python -m streamlit run simulator_ui.py --server.port 8502`")
        return
    groups = sorted({v["group"] for v in hosts.values()}, key=group_rank)
    stats, events = event_data["stats"], event_data["events"]
    planned = [e for e in events if e["likely_cause"] == "planned_change"]

    # ---------- 狀態卡 ----------
    n_act = stats["actionable_count"]
    n_anom = sum(1 for e in events if not e["resolved_at"] and e["likely_cause"] == "unexpected_anomaly")
    n_normal = sum(1 for v in hosts.values() if v["health"] == "normal")
    c1, c2, c3, c4 = st.columns(4)
    with c1.container(border=True):
        card("🚨 待處置異常數", str(n_act), f"非日常 {n_anom}｜疑似未登記 {n_act - n_anom}",
             "#d64545" if n_act else "#2e9e5b")
    with c2.container(border=True):
        n_maint = sum(1 for v in hosts.values() if v["health"] == "maintenance")
        card("🔧 進行中 Change", str(stats["active_change_count"]), f"維護中主機 {n_maint} 台", "#2f7fd8")
    with c3.container(border=True):
        card("🔇 已自動降噪", f"{stats['noise_reduction_rate']}%",
             f"降噪 {stats['suppressed_count']} 封／傳統 {stats['raw_alarm_count']} 封")
    with c4.container(border=True):
        rate = 100 * n_normal / len(hosts)
        card("🖥️ 整體主機健康率", f"{rate:.1f}%", f"{len(hosts):,} 台中 {len(hosts) - n_normal} 台需關注",
             "#2e9e5b" if rate >= 99 else "#e08a1e" if rate >= 95 else "#d64545")
    handled_panel(hosts)

    # ---------- 三個分頁（分頁名稱固定，自動刷新時不會跳回第一頁） ----------
    t_anom, t_health, t_audit = st.tabs(["🚨 待處置異常", "🗺️ 主機健康總覽", "🔇 已排除噪點稽核"])
    with t_anom:
        anomaly_tab(events, hosts)
    with t_health:
        health_tab(hosts, groups)
    with t_audit:
        audit_tab(planned)

    # ---------- 歷史 Log：傳統監控逐封寄出的原始告警，值班平常不需要看，預設折疊 ----------
    with st.expander("📜 歷史 Log", expanded=False):
        st.caption(f"傳統監控寄出的原始告警，未經任何過濾（累計 {stats['raw_alarm_count']} 封，顯示最近 150 封）")
        lines = "".join(
            f"<div style='font-family:monospace;font-size:12px;padding:2px 0;"
            f"border-bottom:1px solid rgba(128,128,128,0.15)'>{hhmmss(a['timestamp'])}　<b>{a['host']}</b>　"
            f"{html.escape(a['summary'])}　<span style='opacity:0.7'>{html.escape(a['message'])}</span></div>"
            for a in event_data["raw_stream"])
        with st.container(height=360):
            st.markdown(lines or "尚無告警。", unsafe_allow_html=True)

    if st.session_state.pop("dlg_pending", False):  # 有主機被點選：整頁重跑以開啟視窗並暫停刷新
        st.rerun()


live_view()
if st.session_state.get("dlg_host"):
    host_dialog(st.session_state.dlg_host)
