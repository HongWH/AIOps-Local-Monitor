"""AIOps 值班 Dashboard 入口：分為「值班總覽」、「監控門檻設定」與「主機清單管理」三頁。

啟動：streamlit run dashboard.py
Change 註冊：change_portal.py（Port 8503）；Event 產生：simulator_ui.py（Port 8502）。
"""
import streamlit as st

st.set_page_config(page_title="AIOps 值班 Dashboard", page_icon="", layout="wide")

page = st.navigation([
    st.Page("app_pages/oncall.py", title="值班總覽", icon=":material/monitor_heart:", default=True),
    st.Page("app_pages/monitor_rules.py", title="監控門檻設定", icon=":material/tune:"),
    st.Page("app_pages/inventory.py", title="主機清單管理", icon=":material/dns:"),
])
with st.sidebar:
    st.caption("Change 註冊：http://localhost:8503\n\nEvent 產生器：http://localhost:8502")
page.run()
