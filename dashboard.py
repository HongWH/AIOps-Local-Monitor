import streamlit as st
import requests
import pandas as pd
import time

# 設定網頁標題與排版佈局 (寬螢幕模式)
st.set_page_config(page_title="AIOps 實時監控中心", layout="wide")
st.title("AIOps 本地端監控大廳 🖥️")
st.markdown("本面板每 3 秒自動更新一次，由本機 FastAPI 中控台與 Gemma 3 驅動。")

# 用來放動態內容的空殼
placeholder = st.empty()

API_URL = "http://127.0.0.1:8000/api/current_status"

# 無窮迴圈，讓網頁實時更新
while True:
    try:
        # 1. 向中控台要最新資料
        response = requests.get(API_URL)
        data = response.json().get("data", [])

        # 在空殼裡面重新繪製所有元件
        with placeholder.container():
            if not data:
                st.warning("⚠️ 目前尚未收到任何 Agent 回報的資料...")
            else:
                # 將 JSON 轉為 Pandas DataFrame 以便畫圖
                df = pd.DataFrame(data)

                # 2. 上方統計數據卡片 (Metrics)
                st.subheader("即時狀態總覽")
                col1, col2, col3 = st.columns(3)
                
                total_nodes = len(df)
                warning_nodes = len(df[(df['cpu_usage'] >= 80) | (df['memory_usage'] >= 80)])
                avg_cpu = df['cpu_usage'].mean()

                col1.metric("連線伺服器總數", f"{total_nodes} 台")
                col2.metric("危急節點數", f"{warning_nodes} 台", delta_color="inverse")
                col3.metric("全網平均 CPU 負載", f"{avg_cpu:.1f}%")

                st.markdown("---")

                # 3. 雙欄設計：左邊放詳細表格，右邊畫長條圖
                col_left, col_right = st.columns([1, 1])

                with col_left:
                    st.subheader("節點詳細數據")
                    # 將高負載的節點標示紅色
                    def highlight_danger(val):
                        if isinstance(val, (int, float)) and val >= 80:
                            return 'color: red; font-weight: bold'
                        return ''
                    
                    styled_df = df.style.applymap(highlight_danger, subset=['cpu_usage', 'memory_usage'])
                    st.dataframe(styled_df, use_container_width=True)

                with col_right:
                    st.subheader("CPU 負載長條圖")
                    # 設定 DataFrame 的 index 為 server_id，讓圖表 X 軸自動抓到名字
                    chart_df = df.set_index('server_id')
                    st.bar_chart(chart_df[['cpu_usage']], color="#FF4B4B")

    except requests.exceptions.ConnectionError:
        st.error("❌ 無法連線到 FastAPI 中控台，請確認 main.py 已啟動！")
    
    # 4. 休息 3 秒後自動重整下一輪畫面
    time.sleep(3)
