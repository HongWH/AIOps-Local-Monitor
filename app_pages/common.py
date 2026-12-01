"""Dashboard 各頁共用：後端連線、群組排序與顯示常數。"""
import requests

API_URL = "http://127.0.0.1:8000/api"
REFRESH_SECONDS = 3
GROUP_ORDER = ["PROD", "UAT", "NGX", "DB", "GCM", "SCH", "LDS"]  # 常見群組的顯示順序
OFFLINE_HINT = "⚠️ 無法連線到後端（http://127.0.0.1:8000）。請先啟動：`python -m uvicorn backend:app --port 8000`"


def call(method: str, path: str, payload: dict | None = None):
    """呼叫後端 API；連線或回應失敗時回傳 None。"""
    try:
        r = requests.request(method, f"{API_URL}{path}", json=payload, timeout=3)
        r.raise_for_status()
        return r.json()
    except requests.RequestException:
        return None


def group_rank(g: str) -> tuple:
    return (GROUP_ORDER.index(g), g) if g in GROUP_ORDER else (len(GROUP_ORDER), g)
