"""打包入口：记录启动异常并给用户可见提示。"""
import os
import sys
import traceback
from datetime import datetime


def _log_path():
    if sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support/BiliLiveMonitor")
    elif sys.platform == "win32":
        base = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "BiliLiveMonitor")
    else:
        base = os.path.expanduser("~/.bililivemonitor")
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, "debug.log")


def main():
    try:
        from live_monitor_gui import LiveMonitorGUI
        LiveMonitorGUI().run()
    except Exception as exc:
        log_path = ""
        try:
            log_path = _log_path()
            with open(log_path, "a", encoding="utf-8") as log:
                log.write(f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}] 应用启动失败\n{traceback.format_exc()}\n")
        except OSError:
            pass
        try:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("启动失败", f"无法启动直播监控：{exc}\n\n日志：{log_path or '无法创建日志'}", parent=root)
            root.destroy()
        except Exception:
            pass
        raise


if __name__ == "__main__":
    main()
