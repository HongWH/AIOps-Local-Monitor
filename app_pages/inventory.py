"""主機清單管理頁：下載 Excel 範本 → 填寫 → 上傳檢查 → 匯入；並比對清單與實際回報的主機。"""
from datetime import date

import pandas as pd
import streamlit as st

from app_pages.common import OFFLINE_HINT, call
from app_pages.inventory_io import EXAMPLE_ROWS, HEADERS, build_template, parse_workbook

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MODES = {"合併更新": "merge", "完全取代": "replace"}


@st.cache_data
def template_bytes(example: bool = False) -> bytes:
    return build_template(EXAMPLE_ROWS if example else None)


def to_frame(hosts: list[dict]) -> pd.DataFrame:
    """主機清單 -> 與範本欄位一致的中文表格。"""
    return pd.DataFrame([{
        "主機名稱": h["host"], "群組": h["group"] or "（依名稱）", "IP 位址": h["ip"], "作業系統": h["os"],
        "用途說明": h["description"], "負責人": h["owner"],
    } for h in hosts], columns=HEADERS)


st.title("主機清單管理")
st.caption("用 Excel 匯入要監控的主機：① 下載範本填寫 → ② 上傳檢查 → 確認匯入。清單中的主機都會被監控。")
with st.expander("使用說明"):
    st.markdown("""
- **範本與範例**：空白範本用來填寫；範例檔已填好 9 台示範主機，可參考寫法，也能直接上傳試用。
- **必填只有主機名稱**，需與 Agent 回報的名稱相同。群組留白時取主機名稱開頭的英文字母（PROD01 → PROD）。
- **格式檢查**：任一列有錯整份不會匯入，畫面會列出錯誤的列號，修正後重新上傳即可。
- **匯入方式**：「合併更新」新增或更新列出的主機；「完全取代」以本次清單為準，移除沒列到的主機。
- **匯入之後**：主機會出現在值班總覽，尚未回報的顯示「尚未回報」，超過失聯門檻仍未回報就會告警；
  「監控門檻設定」會依清單中的群組列出門檻。
""")

current = call("get", "/inventory")
if current is None:
    st.warning(OFFLINE_HINT)
    st.stop()

# ---------- 步驟 1：下載範本 ----------
with st.container(border=True):
    st.markdown("**① 下載範本並填寫**")
    st.caption("範本含「主機清單」與「欄位說明」兩個工作表；作業系統欄位有下拉選單。請勿修改工作表名稱與表頭。"
               f"範例檔已填好 {len(EXAMPLE_ROWS)} 台示範主機，可參考寫法，也能直接上傳試用。")
    d1, d2, d3, _ = st.columns([1, 1, 1, 1])
    d1.download_button("下載空白範本", template_bytes(), file_name="server_list_template.xlsx", mime=XLSX,
                       width="stretch")
    d2.download_button("下載範例檔", template_bytes(example=True), file_name="server_list_example.xlsx", mime=XLSX,
                       width="stretch", help="群組留白（依主機名稱判斷）與指定群組兩種寫法的示範")
    d3.download_button("匯出目前清單", build_template(current), file_name=f"server_list_{date.today():%Y%m%d}.xlsx",
                       mime=XLSX, width="stretch", disabled=not current, help="以範本格式匯出，可修改後再匯入")

# ---------- 步驟 2：上傳與檢查 ----------
with st.container(border=True):
    st.markdown("**② 上傳並檢查格式**")
    file = st.file_uploader("選擇填好的範本（.xlsx）", type=["xlsx"], key="inv_file")
    if file:
        hosts, errors = parse_workbook(file.getvalue())
        if errors:
            st.error(f"格式檢查未通過，共 {len(errors)} 項問題，整份檔案不會匯入。請修正後重新上傳：")
            st.markdown("\n".join(f"- {e}" for e in errors[:50]) + ("\n- ……" if len(errors) > 50 else ""))
        else:
            existing = {h["host"] for h in current}
            incoming = {h["host"] for h in hosts}
            mode = st.segmented_control("匯入方式", list(MODES), default="合併更新", key="inv_mode") or "合併更新"
            removed = sorted(existing - incoming) if mode == "完全取代" else []
            st.success(f"格式正確：共 {len(hosts)} 台｜新增 {len(incoming - existing)} 台、"
                       f"更新 {len(incoming & existing)} 台" + (f"、移除 {len(removed)} 台" if mode == "完全取代" else ""))
            if removed:
                st.warning(f"「完全取代」會從清單移除：{'、'.join(removed[:20])}"
                           + (f" 等 {len(removed)} 台" if len(removed) > 20 else "") + "（已回報的數據會保留）")
            st.dataframe(to_frame(hosts), hide_index=True, width="stretch", height=260, alt="匯入預覽")
            if st.button(f"確認匯入（{len(hosts)} 台）", type="primary"):
                result = call("post", "/inventory", {"hosts": hosts, "mode": MODES[mode]})
                st.session_state.inv_msg = (
                    f"匯入完成：新增 {result['added']}、更新 {result['updated']}、移除 {result['removed']}，"
                    f"清單共 {result['total']} 台。" if result else "匯入失敗，請確認後端是否運作。")
                st.session_state.pop("inv_file", None)  # 清除已上傳的檔案
                st.rerun()
if "inv_msg" in st.session_state:
    msg = st.session_state.pop("inv_msg")
    (st.error if "失敗" in msg else st.success)(msg)

# ---------- 目前清單與回報比對 ----------
st.subheader(f"目前主機清單（{len(current)} 台）")
overview = call("get", "/metrics") or {"hosts": {}}
listed = {h["host"] for h in current}
unlisted = sorted(h for h, v in overview["hosts"].items() if h not in listed)
waiting = [h["host"] for h in current if not h["reported"]]
c1, c2, c3 = st.columns(3)
c1.metric("清單主機", len(current))
c2.metric("尚未回報", len(waiting), help="已匯入但還沒收到任何回報的主機")
c3.metric("未列管主機", len(unlisted), help="有回報數據但不在清單中的主機；仍會被監控")
if current:
    frame = to_frame(current)
    frame["回報狀態"] = ["已回報" if h["reported"] else "尚未回報" for h in current]
    frame["最後回報"] = [(h["last_seen"] or "")[11:19] for h in current]
    st.dataframe(frame, hide_index=True, width="stretch", height=320, alt="目前主機清單")
else:
    st.info("尚未匯入主機清單。目前儀表板上的主機都來自 Agent 自動回報。")
if unlisted:
    with st.expander(f"未列管主機（{len(unlisted)} 台）"):
        st.caption("這些主機有回報數據但不在清單中，建議補進清單以便管理。")
        st.write("、".join(unlisted))
