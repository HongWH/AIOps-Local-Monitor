from fastapi import FastAPI
from pydantic import BaseModel
import uvicorn
import requests # 我們用 requests 直接呼叫本機的 Ollama API

app = FastAPI()

class ServerStatus(BaseModel):
    server_id: str
    cpu_usage: float
    memory_usage: float

# 用一個簡單的字典來記憶各伺服器「最新一次」回報的數據
latest_status = {}

@app.post("/submit_server_status/")
async def submit_server_status(status: ServerStatus):
    print(f"[接收] {status.server_id} - CPU: {status.cpu_usage}%, Mem: {status.memory_usage}%")
    latest_status[status.server_id] = status

    # --- 新增：自動化告警觸發機制 ---
    # 設定閾值：當 CPU 或記憶體任一項超過 80% 時，主動喚醒 AI
    if status.cpu_usage >= 80.0 or status.memory_usage >= 80.0:
        print(f"⚠️ [系統警告] 偵測到 {status.server_id} 負載異常，啟動 AI 自動診斷...")

        prompt = f"""
        你是一個資深的 AIOps 系統管理員。請根據以下伺服器狀態，給出一段 50 字以內的繁體中文急救建議：
        伺服器名稱：{status.server_id}
        CPU 使用率：{status.cpu_usage}%
        記憶體使用率：{status.memory_usage}%
        """

        try:
            # 主動呼叫本機的 Gemma 3 模型
            response = requests.post("http://127.0.0.1:11434/api/generate", json={
                "model": "gemma3:12b", # 確保這裡是你剛才成功執行的精確名稱
                "prompt": prompt,
                "stream": False,
                "options": {
                    "temperature": 0.7,
                    "repeat_penalty": 1.2
                }
            })
            ai_reply = response.json().get("response", "AI 分析失敗")

            # 在終端機印出醒目的紅色警告（使用 ANSI 逃脫字元）
            print(f"\033[91m🚨 [AI 緊急處置建議] {ai_reply}\033[0m\n")

        except Exception as e:
            print(f"[錯誤] 無法連線至本地 AI 大腦: {e}\n")

    return {"status": "success"}

# 新增的 AI 診斷 API！
@app.get("/ai-analyze/{server_id}")
async def ai_analyze(server_id: str):
    if server_id not in latest_status:
        return {"error": f"尚未收到來自 {server_id} 的數據"}
    
    # 取出該伺服器最新的健康狀態
    data = latest_status[server_id]
    
    # 設計給 AI 的 Prompt
    prompt = f"""
    你是一個資深的 AIOps 系統管理員。請根據以下伺服器狀態，給出一段 50 字以內的繁體中文維運建議：
    伺服器名稱：{server_id}
    CPU 使用率：{data.cpu_usage}%
    記憶體使用率：{data.memory_usage}%
    """
    
    print(f"[AI 思考中] 正在請示地端大腦分析 {server_id} 的狀態...")
    
    # 呼叫本機的 Ollama 服務 (Gemma 3)
    response = requests.post("http://127.0.0.1:11434/api/generate", json={
        "model": "gemma3:12b",  # 換成你剛下載的模型名稱
        "prompt": prompt,
        "stream": False,
        "options": {
            "temperature": 0.7,
            "repeat_penalty": 1.2
        }
    })

    ai_reply = response.json().get("response", "AI 分析失敗")
    return {
        "server_id": server_id,
        "cpu": data.cpu_usage,
        "memory": data.memory_usage,
        "ai_diagnosis": ai_reply
    }

# --- 給 Streamlit 儀表板抓資料專用的 API ---
@app.get("/api/current_status")
async def get_current_status():
    # 將字典轉換成 list 方便前端處理
    return {"data": list(latest_status.values())}

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
