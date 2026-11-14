import time
import psutil
import requests

# 定義中控台的 API 網址與本機的節點名稱
SERVER_URL = "http://127.0.0.1:8000/submit_server_status/"
NODE_ID = "RTX5070-Node-01"

print(f"啟動 AIOps 監控 Agent，目標伺服器: {SERVER_URL}")
print("按下 Ctrl+C 可停止發送...\n")

while True:
    # 1. 抓取真實系統數據 (interval=1 代表計算 1 秒內的 CPU 平均使用率)
    cpu = psutil.cpu_percent(interval=1)
    mem = psutil.virtual_memory().percent

    # 2. 依照我們剛才定義好的 Pydantic 格式打包 JSON
    # 把原本讀取真實 cpu, mem 的變數，直接寫死成危險數值
    payload = {
        "server_id": NODE_ID,
        "cpu_usage": 98.5,       # 模擬 CPU 快燒起來了
        "memory_usage": 92.3     # 模擬記憶體快要 OOM (Out of Memory) 了
    }

    try:
        # 3. 發送 POST 請求給中控台
        response = requests.post(SERVER_URL, json=payload)
        print(f"[Agent 回報] 成功送出資料 -> CPU: {cpu}%, Mem: {mem}%")
    except requests.exceptions.ConnectionError:
        print("[Agent 錯誤] 無法連線到中控台，請確認 FastAPI 伺服器已啟動。")

    # 每 5 秒回報一次
    time.sleep(5)
