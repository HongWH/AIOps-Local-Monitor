"""一鍵啟動 Demo：後端、值班儀表板、Event 產生器、異動註冊平台。

用法：python start_demo.py（Ctrl+C 結束並關閉所有服務）
"""
import subprocess
import sys
import time

PY = sys.executable
SERVICES = [  # (名稱, 網址, 指令)
    ("後端 API", "http://127.0.0.1:8000/docs",
     [PY, "-m", "uvicorn", "backend:app", "--port", "8000", "--log-level", "warning"]),
    ("值班儀表板", "http://localhost:8501", [PY, "-m", "streamlit", "run", "dashboard.py", "--server.port", "8501"]),
    ("Event 產生器", "http://localhost:8502", [PY, "-m", "streamlit", "run", "simulator_ui.py", "--server.port", "8502"]),
    ("異動註冊平台", "http://localhost:8503",
     [PY, "-m", "streamlit", "run", "change_portal.py", "--server.port", "8503"]),
]
STREAMLIT_FLAGS = ["--server.headless", "true", "--browser.gatherUsageStats", "false"]


def stop_all(procs: list[subprocess.Popen]) -> None:
    """先請子程序正常結束，逾時再強制終止。"""
    for p in procs:
        if p.poll() is None:
            p.terminate()
    deadline = time.time() + 5
    for p in procs:
        try:
            p.wait(timeout=max(0.1, deadline - time.time()))
        except subprocess.TimeoutExpired:
            p.kill()


def main() -> None:
    procs = []
    try:
        for name, _, cmd in SERVICES:
            procs.append(subprocess.Popen(cmd + (STREAMLIT_FLAGS if "streamlit" in cmd else [])))
        print("\n服務啟動中，數秒後可開啟：")
        for name, url, _ in SERVICES:
            print(f"  {name:<10} {url}")
        print("\n按 Ctrl+C 結束所有服務。\n")
        while True:
            for (name, _, _), p in zip(SERVICES, procs):
                if p.poll() is not None:
                    print(f"{name} 已結束（代碼 {p.returncode}），請查看上方訊息；將關閉其餘服務。")
                    return
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n正在關閉所有服務……")
    finally:
        stop_all(procs)


if __name__ == "__main__":
    main()
