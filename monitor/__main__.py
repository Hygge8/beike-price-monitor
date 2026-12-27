"""本机启动入口。"""

import uvicorn

if __name__ == "__main__":
    uvicorn.run("monitor.app:create_app", factory=True, host="127.0.0.1", port=8787, access_log=False)
