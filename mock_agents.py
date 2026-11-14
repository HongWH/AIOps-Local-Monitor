import time
import random
import requests

SERVER_URL = "http://127.0.0.1:8000/submit_server_status/"

# 🟢 神奇魔法：用一行程式碼瞬間生出 Server-001 到 Server-100 的名單
NODE_LIST = [f"Server-{i:03d}" for i in range(1, 101)]

print(f"🚀 啟動 {len(NODE_LIST)} 節點 AIOps 壓力測試，目標: {SERVER_URL}")
print("按下 Ctrl+C 隨時停止...\n")

while True:
    for node in NODE_LIST:
        # 為了避免 100 台同時有太多台暴走導致 AI 大塞車，我們把暴走機率調降為 5%
        if random.random() < 0.05:
            cpu = round(random.uniform(85.0, 99.9), 1)
            mem = round(random.uniform(85.0, 99.9), 1)
        else:
            cpu = round(random.uniform(10.0, 60.0), 1)
            mem = round(random.uniform(20.0, 60.0), 1)

        payload = {
            "server_id": node,
            "cpu_usage": cpu,
            "memory_usage": mem
        }

        try:
            requests.post(SERVER_URL, json=payload)
            print(f"[模擬器發送] {node} -> CPU: {cpu}%, Mem: {mem}%")
        except requests.exceptions.ConnectionError:
            print(f"[錯誤] 無法連線到中控台")

        # 🟢 將停頓時間縮短為 0.05 秒，這樣 100 台送完大約只要 5 秒鐘
        time.sleep(0.05)

    print("-" * 50)
    print("✅ 100 台伺服器數據發送完畢，休息 3 秒後啟動下一輪巡迴...")
    time.sleep(3)
