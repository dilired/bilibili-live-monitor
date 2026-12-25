"""B站直播监控桌面界面。所有网络和文件操作均在工作线程中执行。"""

import asyncio
import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
from collections import deque
from datetime import datetime
from tkinter import filedialog, messagebox, simpledialog, ttk

from live_monitor_core import LiveMonitor, MAX_ROOMS, debug_log, record_session
from live_monitor_notify import notify_start, notify_stop, notify_remove_room, notify_room_alert

BG = "#f3f6fb"
PANEL = "#ffffff"
BORDER = "#e4eaf3"
INK = "#182641"
MUTED = "#75839a"
BLUE = "#426ce4"
BLUE_LIGHT = "#edf2ff"
GREEN = "#13a779"
RED = "#df6470"
FONT = "Microsoft YaHei UI" if sys.platform == "win32" else "PingFang SC"
DEFAULT_OUTPUT = os.path.join(os.path.expanduser("~"), "Documents", "BiliLiveMonitor")


class Button(tk.Canvas):
    def __init__(self, parent, text, command, color=BLUE, width=140, height=38, foreground="white"):
        super().__init__(parent, width=width, height=height, bg=parent.cget("bg"), highlightthickness=0, cursor="hand2")
        self.command, self.color, self.foreground = command, color, foreground
        self.enabled = True
        self.width, self.height, self.text = width, height, text
        self.bind("<Button-1>", lambda _event: self.command() if self.enabled else None)
        self._draw()

    def set_enabled(self, enabled):
        self.enabled = enabled
        self.config(cursor="hand2" if enabled else "arrow")
        self._draw()

    def _draw(self):
        self.delete("all")
        w, h, r = self.width, self.height, 10
        self.create_polygon(r, 1, w-r, 1, w-1, 1, w-1, r, w-1, h-r,
                            w-1, h-1, w-r, h-1, r, h-1, 1, h-1, 1, h-r,
                            1, r, 1, 1, smooth=True, fill=self.color if self.enabled else "#e7ebf2", outline="")
        self.create_text(w/2, h/2, text=self.text, fill=self.foreground if self.enabled else "#9aa6b8", font=(FONT, 11, "bold"))


def display_number(value):
    return f"{value:,}" if isinstance(value, (int, float)) else "—"


class Job:
    def __init__(self, monitor, webhook, operator):
        self.monitor = monitor
        self.room_id = monitor.room_id
        self.webhook = webhook
        self.operator = operator
        self.started_at = datetime.now()
        self.reason = None
        self.thread = None
        self.name_ready = threading.Event()
        self.identification_error = False
        self.alerted = set()
        self.notice_lock = threading.Lock()
        self.notice_claimed = False
        self.stop_batch = None


class StopBatch:
    """将一次“停止全部”中属于同一通知目标的房间汇总为一张卡片。"""
    def __init__(self, webhook, operator):
        self.webhook, self.operator = webhook, operator
        self.lock = threading.Lock()
        self.pending = set()
        self.results = {}
        self.sealed = False
        self.sent = False

    def register(self, job):
        with self.lock:
            self.pending.add(job.room_id)

    def complete(self, job, stats):
        with self.lock:
            self.results[job.room_id] = (job, stats)
            self.pending.discard(job.room_id)
            return self._ready()

    def seal(self):
        with self.lock:
            self.sealed = True
            return self._ready()

    def _ready(self):
        if not self.sealed or self.pending or self.sent or not self.results:
            return None
        self.sent = True
        results = list(self.results.values())
        rooms = [(job.room_id, job.monitor.anchor_name, stats["live_start"]) for job, stats in results]
        return rooms, min(job.started_at for job, _ in results), {job.room_id: stats for job, stats in results}


class LiveMonitorGUI:
    CONFIG_FILE = os.environ.get("BILI_MONITOR_CONFIG", os.path.join(os.path.expanduser("~"), ".bili_live_monitor.json"))

    def __init__(self):
        self.root = tk.Tk()
        self.root.title("B站直播数据监控")
        self.root.geometry("1120x760")
        self.root.minsize(900, 720)
        self.root.configure(bg=BG)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.jobs = {}
        self.pending_starts = {}
        self.views = {}
        self.worker_threads = []
        self.msg_queue = queue.Queue()
        self._closing = False
        self._build_ui()
        self._load_config()
        self.root.after(150, self._poll_queue)

    def _label(self, parent, text, size=11, color=INK, bold=False, bg=None, **kwargs):
        return tk.Label(parent, text=text, font=(FONT, size, "bold" if bold else "normal"),
                        fg=color, bg=bg or parent.cget("bg"), **kwargs)

    def _entry(self, parent, variable, width=20, show=None):
        holder = tk.Frame(parent, bg=BORDER, padx=1, pady=1)
        holder.pack(fill="x", pady=(3, 7))
        entry = tk.Entry(holder, textvariable=variable, font=(FONT, 11), width=width,
                         relief="flat", bd=4, bg="white", fg=INK, insertbackground=INK, show=show)
        entry.pack(fill="x")
        return entry

    def _build_ui(self):
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill="x", padx=25, pady=(18, 14))
        mark = tk.Label(header, text="◉", font=(FONT, 25, "bold"), fg=BLUE, bg=BG)
        mark.pack(side="left", padx=(0, 10))
        title = tk.Frame(header, bg=BG)
        title.pack(side="left")
        self._label(title, "直播数据监控", 19, INK, True).pack(anchor="w")
        self._label(title, "BILIBILI LIVE MONITOR", 9, MUTED).pack(anchor="w")
        self.header_status = self._label(header, "●  就绪", 10, MUTED, True)
        self.header_status.pack(side="right")

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=24, pady=(0, 12))
        sidebar = tk.Frame(body, bg=PANEL, highlightbackground=BORDER, highlightcolor=BORDER, highlightthickness=1, width=260)
        sidebar.pack(side="left", fill="y", padx=(0, 14))
        sidebar.pack_propagate(False)
        side = tk.Frame(sidebar, bg=PANEL)
        side.pack(fill="both", expand=True, padx=18, pady=12)
        self._label(side, "监控设置", 15, INK, True).pack(anchor="w")
        self._label(side, "填写房间后即可开始采集", 10, MUTED).pack(anchor="w", pady=(3, 8))

        self.rooms_var = tk.StringVar(value="")
        self.interval_var = tk.StringVar(value="60")
        self.output_var = tk.StringVar(value=DEFAULT_OUTPUT)
        self.operator_var = tk.StringVar()
        self.webhook_var = tk.StringVar()
        self._label(side, "直播间 ID", 10, INK, True).pack(anchor="w")
        self.room_entry = self._entry(side, self.rooms_var)
        self._label(side, "多个房间用空格或逗号分隔", 9, MUTED).pack(anchor="w", pady=(0, 5))
        self._label(side, "采样间隔 · 秒", 10, INK, True).pack(anchor="w")
        self.interval_entry = self._entry(side, self.interval_var)
        self._label(side, "保存位置", 10, INK, True).pack(anchor="w")
        path_row = tk.Frame(side, bg=PANEL)
        path_row.pack(fill="x", pady=(3, 7))
        path_entry = tk.Entry(path_row, textvariable=self.output_var, font=(FONT, 10), relief="solid", bd=1,
                              bg="white", fg=INK)
        path_entry.pack(side="left", fill="x", expand=True, ipady=5)
        self._label(path_row, "选择", 10, BLUE, True, cursor="hand2").pack(side="right", padx=(5, 0))
        path_row.winfo_children()[-1].bind("<Button-1>", lambda _event: self._browse_output())
        self._label(side, "监测人 · 选填", 10, INK, True).pack(anchor="w")
        self._entry(side, self.operator_var)
        self._label(side, "飞书 Webhook · 选填", 10, INK, True).pack(anchor="w")
        self._entry(side, self.webhook_var, show="•")
        self.start_button = Button(side, "开始监控", self._start, width=222, height=40)
        self.start_button.pack(anchor="w", pady=(4, 8))
        controls = tk.Frame(side, bg=PANEL)
        controls.pack(anchor="w")
        self.add_button = Button(controls, "＋ 添加房间", self._add_room, color=BLUE_LIGHT,
                                 foreground=BLUE, width=108, height=38)
        self.add_button.pack(side="left", padx=(0, 6))
        self.stop_button = Button(controls, "停止全部", self._stop_all, color=BLUE_LIGHT,
                                  foreground=BLUE, width=108, height=38)
        self.stop_button.pack(side="left")
        self.add_button.set_enabled(False)
        self.stop_button.set_enabled(False)
        self._label(side, "数据自动写入 CSV，可随时关闭房间", 9, MUTED, wraplength=220, justify="left").pack(anchor="w", pady=(7, 0))

        content = tk.Frame(body, bg=BG)
        content.pack(side="left", fill="both", expand=True)
        top = tk.Frame(content, bg=BG)
        top.pack(fill="x", pady=(0, 10))
        self._label(top, "监控概览", 15, INK, True).pack(side="left")
        self.count_label = self._label(top, "0 个运行中", 10, MUTED)
        self.count_label.pack(side="left", padx=(10, 0))
        self.stop_selected_button = Button(top, "停止所选房间", self._stop_selected,
                                           color=BLUE_LIGHT, foreground=BLUE, width=120, height=32)
        self.stop_selected_button.pack(side="right")
        self.start_selected_button = Button(top, "启动所选房间", self._start_selected,
                                            color=BLUE_LIGHT, foreground=BLUE, width=120, height=32)
        self.start_selected_button.pack(side="right", padx=(0, 8))
        self.start_selected_button.set_enabled(False)
        self.stop_selected_button.set_enabled(False)

        table_frame = tk.Frame(content, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        table_frame.pack(fill="x")
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("Live.Treeview", background=PANEL, fieldbackground=PANEL, foreground=INK,
                        rowheight=28, borderwidth=0, font=(FONT, 10))
        style.configure("Live.Treeview.Heading", background="#f8faff", foreground=MUTED,
                        relief="flat", font=(FONT, 10, "bold"), padding=(8, 7))
        style.map("Live.Treeview", background=[("selected", BLUE_LIGHT)], foreground=[("selected", INK)])
        cols = ("room", "status", "watched", "likes", "audience", "peak", "updated")
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", height=3, style="Live.Treeview", selectmode="browse")
        for name, title_text, width in [("room", "房间 / 作者", 150), ("status", "状态", 70),
                ("watched", "看过人数", 90), ("likes", "点赞数", 75),
                ("audience", "实时观众", 85), ("peak", "同接峰值", 85), ("updated", "最近采样", 90)]:
            self.tree.heading(name, text=title_text)
            self.tree.column(name, width=width, minwidth=60, anchor="w")
        scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y", pady=6)
        self.tree.pack(side="left", fill="x", expand=True, padx=(8, 0), pady=6)
        self.tree.bind("<<TreeviewSelect>>", lambda _event: self._refresh_detail())

        detail_header = tk.Frame(content, bg=BG)
        detail_header.pack(fill="x", pady=(16, 10))
        self.detail_title = self._label(detail_header, "房间详情", 15, INK, True)
        self.detail_title.pack(side="left")
        self.detail_subtitle = self._label(detail_header, "选择房间查看趋势", 10, MUTED)
        self.detail_subtitle.pack(side="right")

        self.metric_labels = {}
        metrics = tk.Frame(content, bg=BG)
        metrics.pack(fill="x")
        for index, (key, title_text) in enumerate([("popularity", "人气值"), ("watched", "累计看过"),
                                                   ("likes", "点赞数"), ("audience", "观众数")]):
            card = tk.Frame(metrics, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
            card.pack(side="left", fill="x", expand=True, padx=(0, 9 if index < 3 else 0))
            self._label(card, title_text, 10, MUTED).pack(anchor="w", padx=14, pady=(12, 3))
            value = self._label(card, "—", 19, INK, True)
            value.pack(anchor="w", padx=14, pady=(0, 12))
            self.metric_labels[key] = value

        chart_frame = tk.Frame(content, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        chart_frame.pack(fill="both", expand=True, pady=(12, 0))
        chart_top = tk.Frame(chart_frame, bg=PANEL)
        chart_top.pack(fill="x", padx=15, pady=(12, 0))
        self._label(chart_top, "人数趋势", 12, INK, True).pack(side="left")
        self._label(chart_top, "● 观众数", 9, GREEN).pack(side="right")
        self._label(chart_top, "● 看过人数   ", 9, BLUE).pack(side="right")
        self.chart = tk.Canvas(chart_frame, bg=PANEL, height=130, highlightthickness=0)
        self.chart.pack(fill="both", expand=True, padx=10, pady=(4, 6))
        self.chart.bind("<Configure>", lambda _event: self._draw_chart())

        log_frame = tk.Frame(content, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        log_frame.pack(fill="x", pady=(12, 0))
        self._label(log_frame, "运行动态", 11, INK, True).pack(anchor="w", padx=15, pady=(8, 3))
        self.log_text = tk.Text(log_frame, height=3, bg=PANEL, fg=MUTED, font=(FONT, 10),
                                relief="flat", bd=0, state="disabled", wrap="word")
        self.log_text.pack(fill="x", padx=15, pady=(0, 8))
        self._log("输入直播间 ID，点击开始监控")

    def _parse_inputs(self, room_text=None):
        try:
            room_text = self.rooms_var.get() if room_text is None else room_text
            rooms = list(dict.fromkeys(int(x) for x in room_text.replace(",", " ").replace("，", " ").replace("、", " ").split()))
            interval = int(self.interval_var.get())
            if not rooms or any(r <= 0 for r in rooms):
                raise ValueError("请输入有效的直播间 ID")
            if interval < 10:
                raise ValueError("采样间隔不能小于 10 秒")
            if len(set(self.jobs) | set(rooms)) > MAX_ROOMS:
                raise ValueError(f"最多同时监控 {MAX_ROOMS} 个房间")
            output = self.output_var.get().strip() or DEFAULT_OUTPUT
            return rooms, interval, output
        except ValueError as exc:
            messagebox.showwarning("请检查设置", str(exc) or "房间 ID 和采样间隔需要是数字", parent=self.root)
            return None

    def _start(self):
        if self.jobs or self._closing:
            return
        parsed = self._parse_inputs()
        if not parsed:
            return
        rooms, interval, output = parsed
        self._start_rooms(rooms, interval, output)

    def _add_room(self):
        if not self.jobs or self._closing:
            return
        text = simpledialog.askstring("添加房间", "输入要添加的直播间 ID（多个用空格或逗号分隔）：", parent=self.root)
        if text is None:
            return
        parsed = self._parse_inputs(text)
        if parsed:
            self._start_rooms(*parsed, adding=True)

    def _start_rooms(self, rooms, interval, output, adding=False):
        for rid in rooms:
            job = self.jobs.get(rid)
            if job and job.reason == "manual":
                self.pending_starts[rid] = (interval, output, self.webhook_var.get().strip(), self.operator_var.get().strip())
                self._log(f"房间 {rid} 正在结束，结束后自动重新开始")
        new_rooms = [rid for rid in rooms if rid not in self.jobs]
        if not new_rooms:
            if not any(rid in self.pending_starts for rid in rooms):
                self._log("这些房间已经在监控中")
            return
        self._save_config()
        self.worker_threads = [thread for thread in self.worker_threads if thread.is_alive()]
        new_jobs = []
        for rid in new_rooms:
            new_jobs.append(self._launch_job(rid, interval, output, self.webhook_var.get().strip(), self.operator_var.get().strip()))
        self._send_background(self._send_start_notification, self.webhook_var.get().strip(), new_jobs, interval, output,
                              self.operator_var.get().strip(), adding)
        if not self.tree.selection():
            self.tree.selection_set(str(new_rooms[0]))
        self._update_status()
        self._log(f"已开始监控 {len(new_rooms)} 个房间，间隔 {interval} 秒")
        self._refresh_detail()

    def _launch_job(self, rid, interval, output, webhook, operator):
        monitor = LiveMonitor(rid, os.path.join(output, f"live_{rid}.csv"), interval)
        job = Job(monitor, webhook, operator)
        self._bind_monitor(job)
        self.jobs[rid] = job
        self.views[rid] = {"name": "", "status": "连接中", "data": {}, "points": deque(maxlen=200)}
        self._update_row(rid)
        job.thread = threading.Thread(target=self._run_monitor, args=(job,), daemon=True)
        self.worker_threads.append(job.thread)
        job.thread.start()
        return job

    @staticmethod
    def _send_start_notification(webhook, jobs, interval, output, operator, adding=False):
        # 并行采集已启动；后台最多等待一段时间取主播名，不阻塞界面。
        deadline = time.monotonic() + 15
        for job in jobs:
            job.name_ready.wait(max(0, deadline - time.monotonic()))
        rooms = [(job.room_id, job.monitor.anchor_name, job.monitor.live_start_time)
                 for job in jobs if job.reason is None and not job.identification_error]
        if rooms:
            notify_start(webhook, rooms, interval, output, operator,
                         title="已添加监控房间" if adding else "直播监控已启动")

    def _bind_monitor(self, job):
        monitor = job.monitor
        def emit(kind, payload=None):
            self.msg_queue.put((job, kind, payload))
        monitor.on_data = lambda rid, data: emit("data", data)
        monitor.on_change = lambda rid, field, old, new, delta: emit("change", (field, new, delta))
        monitor.on_offline = lambda rid, seconds: emit("offline", not monitor._ever_live)
        def offline_end(_rid):
            if job.reason is None:
                job.reason = "offline"
        monitor.on_offline_end = offline_end
        monitor.on_error = lambda rid, error: emit("error", error)
        monitor.on_relive = lambda rid: emit("relive")
        def on_name(_rid, name):
            job.identification_error = False
            job.name_ready.set()
            emit("name", name)
        monitor.on_name = on_name
        def on_identify_error(_rid, error):
            job.identification_error = True
            job.name_ready.set()
            emit("identify_error", error)
        monitor.on_identify_error = on_identify_error
        monitor.on_write_blocked = lambda rid: emit("error", "CSV 文件被占用，写入失败")

    def _run_monitor(self, job):
        monitor = job.monitor
        try:
            asyncio.run(monitor.run())
        except Exception as exc:
            job.reason = job.reason or "error"
            debug_log(f"[room {job.room_id}] monitor failed: {exc!r}")
            self.msg_queue.put((job, "error", str(exc)))
        finally:
            job.name_ready.set()
            reason = job.reason or "stopped"
            try:
                record_session(os.path.dirname(monitor.output) or ".", job.room_id, monitor.anchor_name,
                    job.started_at.strftime("%Y-%m-%d %H:%M:%S"), datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    reason, monitor._last_watched, monitor._max_likes, monitor.live_start_time)
            except Exception as exc:
                self.msg_queue.put((job, "error", f"监控记录写入失败: {exc}"))
            stats = {"watched": monitor._last_watched, "audience": monitor._max_audience,
                     "live_start": monitor.live_start_time, "live_end": monitor.live_end_time,
                     "started_at": job.started_at, "end_reason": reason}
            with job.notice_lock:
                job.notice_claimed = True
                batch = job.stop_batch
            try:
                if batch is None:
                    notify_remove_room(job.webhook, job.room_id, monitor.anchor_name, reason, stats, job.operator)
                else:
                    report = batch.complete(job, stats)
                    if report:
                        notify_stop(batch.webhook, report[0], report[1], report[2], batch.operator)
            except Exception as exc:
                self.msg_queue.put((job, "error", f"飞书推送失败: {exc}"))
            self.msg_queue.put((job, "done", reason))

    def _send_background(self, func, *args, **kwargs):
        if not args or not args[0]:
            return
        def send():
            try:
                func(*args, **kwargs)
            except Exception as exc:
                self.msg_queue.put((None, "error", f"飞书推送失败: {exc}"))
        t = threading.Thread(target=send, daemon=True)
        self.worker_threads.append(t)
        t.start()

    def _request_stop(self, rid):
        pending = self.pending_starts.pop(rid, None)
        job = self.jobs.get(rid)
        if not job or job.reason is not None:
            if pending is not None:
                self._log(f"已取消房间 {rid} 的自动重启")
                self._update_status()
                self._refresh_detail()
            return
        job.reason = "manual"
        job.monitor.stop()
        self.views[rid]["status"] = "停止中"
        self._update_row(rid)
        self._log(f"房间 {rid} 正在结束，最终结果将自动保存")
        self._update_status()
        self._refresh_detail()

    def _stop_selected(self):
        selected = self.tree.selection()
        if selected:
            self._request_stop(int(selected[0]))
        else:
            self._log("请先选择要停止的房间")

    def _start_selected(self):
        selected = self.tree.selection()
        if not selected or self._closing:
            return
        rid = int(selected[0])
        job = self.jobs.get(rid)
        if (job is not None and job.reason != "manual") or rid in self.pending_starts:
            return
        parsed = self._parse_inputs(str(rid))
        if parsed:
            self._start_rooms(*parsed, adding=bool(self.jobs))
        self._update_status()

    def _stop_all(self):
        batches = {}
        for job in list(self.jobs.values()):
            key = (job.webhook, job.operator)
            with job.notice_lock:
                if job.notice_claimed or job.stop_batch is not None:
                    continue
                batch = batches.setdefault(key, StopBatch(*key))
                batch.register(job)
                job.stop_batch = batch
        for rid in list(self.jobs):
            self._request_stop(rid)
        for batch in batches.values():
            report = batch.seal()
            if report:
                self._send_background(notify_stop, batch.webhook, report[0], report[1], report[2], batch.operator)

    def _poll_queue(self):
        try:
            while True:
                job, kind, payload = self.msg_queue.get_nowait()
                if job is None:
                    self._log(payload)
                    continue
                # 旧线程消息不能修改后来启动的同一房间。
                if self.jobs.get(job.room_id) is not job:
                    continue
                rid = job.room_id
                view = self.views[rid]
                if kind == "data":
                    view["data"] = payload
                    if job.reason != "manual":
                        view["status"] = "直播中" if payload.get("is_live") else "等待开播"
                    view["points"].append(payload)
                    self._update_row(rid)
                    self._refresh_detail()
                elif kind == "name":
                    view["name"] = payload
                    self._update_row(rid)
                    self._refresh_detail()
                elif kind == "offline":
                    view["status"] = "未开播" if payload else "已下播"
                    self._update_row(rid)
                    self._log(f"房间 {rid} {'未开播' if payload else '已下播'}，等待 5 分钟确认")
                    if payload:
                        self._alert_once(job, "not_live")
                elif kind == "relive":
                    view["points"].clear()
                    self._log(f"房间 {rid} 已重新开播")
                elif kind == "error":
                    self._log(f"房间 {rid}: {payload}")
                elif kind == "identify_error":
                    view["status"] = "识别失败"
                    self._update_row(rid)
                    self._log(f"房间 {rid} 暂时无法识别: {payload}")
                    self._alert_once(job, "unavailable")
                elif kind == "done":
                    self.jobs.pop(rid, None)
                    view["status"] = "已结束" if payload == "offline" else "已停止"
                    self._update_row(rid)
                    self._update_status()
                    self._log(f"房间 {rid} 的监控已结束")
                    pending = self.pending_starts.pop(rid, None)
                    if pending and not self._closing:
                        restarted = self._launch_job(rid, *pending)
                        self._send_background(self._send_start_notification, pending[2], [restarted], pending[0], pending[1], pending[3], True)
                        self._update_status()
                        self._log(f"房间 {rid} 已重新开始监控")
                    self._refresh_detail()
        except queue.Empty:
            pass
        if not self._closing:
            self.root.after(150, self._poll_queue)

    def _alert_once(self, job, kind):
        if kind in job.alerted:
            return
        job.alerted.add(kind)
        self._send_background(notify_room_alert, job.webhook, job.room_id,
                              job.monitor.anchor_name, kind, job.operator)

    def _update_row(self, rid):
        view = self.views[rid]
        data = view["data"]
        name = f"{view['name']} · {rid}" if view["name"] else str(rid)
        values = (name, view["status"], display_number(data.get("watched_num")),
                  display_number(data.get("likes")), display_number(data.get("audience_count")),
                  display_number(data.get("audience_peak")),
                  data.get("timestamp", "—")[11:19] if data.get("timestamp") else "—")
        if self.tree.exists(str(rid)):
            self.tree.item(str(rid), values=values)
        else:
            self.tree.insert("", "end", iid=str(rid), values=values)

    def _update_status(self):
        count = sum(job.reason != "manual" for job in self.jobs.values())
        self.start_button.set_enabled(not self.jobs and not self._closing)
        self.add_button.set_enabled(count > 0 and not self._closing)
        self.stop_button.set_enabled((count > 0 or bool(self.pending_starts)) and not self._closing)
        self.count_label.config(text=f"{count} 个运行中")
        self.header_status.config(text="●  监控中" if count else "●  就绪", fg=GREEN if count else MUTED)
        self._update_selected_buttons()

    def _update_selected_buttons(self):
        selected = self.tree.selection()
        rid = int(selected[0]) if selected else None
        job = self.jobs.get(rid)
        can_start = rid is not None and rid in self.views and (
            job is None or job.reason == "manual"
        ) and rid not in self.pending_starts
        can_stop = (job is not None and job.reason is None) or rid in self.pending_starts
        self.start_selected_button.set_enabled(bool(can_start and not self._closing))
        self.stop_selected_button.set_enabled(bool(can_stop and not self._closing))

    def _refresh_detail(self):
        self._update_selected_buttons()
        selected = self.tree.selection()
        if not selected:
            self._draw_chart()
            return
        rid = int(selected[0])
        view = self.views.get(rid)
        if not view:
            return
        data = view["data"]
        self.detail_title.config(text=view["name"] or f"房间 {rid}")
        self.detail_subtitle.config(text=f"{view['status']}   ·   房间 {rid}")
        for key, field in [("popularity", "popularity"), ("watched", "watched_num"),
                           ("likes", "likes"), ("audience", "audience_count")]:
            self.metric_labels[key].config(text=display_number(data.get(field)))
        self._draw_chart()

    def _draw_chart(self):
        canvas = self.chart
        canvas.delete("all")
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 100 or height < 80:
            return
        selection = self.tree.selection()
        view = self.views.get(int(selection[0])) if selection else None
        points = list(view["points"]) if view else []
        if not points:
            canvas.create_text(width/2, height/2, text="等待第一条采样数据", fill=MUTED, font=(FONT, 11))
            return
        left, right, top, bottom = 55, width-50, 18, height-32
        for i in range(4):
            y = top + (bottom-top)*i/3
            canvas.create_line(left, y, right, y, fill="#edf1f7")
        for field, color in [("watched_num", BLUE), ("audience_count", GREEN)]:
            values = [p.get(field) if isinstance(p.get(field), (int, float)) else None for p in points]
            valid = [v for v in values if v is not None]
            if not valid:
                continue
            low, high = min(valid), max(valid)
            pad = max((high-low)*0.15, 1)
            low, high = max(0, low-pad), high+pad
            segments = []
            current = []
            for index, value in enumerate(values):
                if value is None:
                    if current: segments.append(current)
                    current = []
                    continue
                x = left + (right-left)*index/max(1, len(values)-1)
                y = bottom - (bottom-top)*(value-low)/(high-low)
                current.extend([x, y])
            if current: segments.append(current)
            for segment in segments:
                if len(segment) >= 4:
                    canvas.create_line(*segment, fill=color, width=2, smooth=False)
                elif len(segment) == 2:
                    x, y = segment
                    canvas.create_oval(x-2, y-2, x+2, y+2, fill=color, outline=color)
            side_x = left-6 if field == "watched_num" else right+6
            anchor = "e" if field == "watched_num" else "w"
            canvas.create_text(side_x, top, text=display_number(max(valid)), fill=color, anchor=anchor, font=(FONT, 9))
            canvas.create_text(side_x, bottom, text=display_number(min(valid)), fill=color, anchor=anchor, font=(FONT, 9))
        canvas.create_text(left, height-12, text=points[0].get("timestamp", "")[11:16], fill=MUTED, anchor="w", font=(FONT, 9))
        canvas.create_text(right, height-12, text=points[-1].get("timestamp", "")[11:16], fill=MUTED, anchor="e", font=(FONT, 9))

    def _browse_output(self):
        path = filedialog.askdirectory(title="选择 CSV 保存目录")
        if path:
            self.output_var.set(path)

    def _load_config(self):
        try:
            with open(self.CONFIG_FILE, encoding="utf-8") as source:
                cfg = json.load(source)
            self.rooms_var.set(cfg.get("rooms", ""))
            self.interval_var.set(str(cfg.get("interval", 60)))
            output = cfg.get("output") or DEFAULT_OUTPUT
            # 老版本的相对默认路径在打包应用中可能落到不可写目录。
            if output in ("./data", "./data/", ".\\data", ".\\data\\"):
                output = DEFAULT_OUTPUT
            self.output_var.set(output)
            self.operator_var.set(cfg.get("operator", ""))
            self.webhook_var.set(cfg.get("webhook", ""))
        except (OSError, ValueError, TypeError):
            pass

    def _save_config(self):
        try:
            cfg = {"rooms": self.rooms_var.get().strip(), "interval": self.interval_var.get().strip(),
                   "output": self.output_var.get().strip(), "operator": self.operator_var.get().strip(),
                   "webhook": self.webhook_var.get().strip()}
            with open(self.CONFIG_FILE, "w", encoding="utf-8") as target:
                json.dump(cfg, target, ensure_ascii=False, indent=2)
        except OSError as exc:
            self._log(f"设置保存失败: {exc}")

    def _log(self, message):
        self.log_text.config(state="normal")
        self.log_text.insert("end", f"{datetime.now().strftime('%H:%M:%S')}  {message}\n")
        if int(self.log_text.index("end-1c").split(".")[0]) > 500:
            self.log_text.delete("1.0", "101.0")
        self.log_text.see("end")
        self.log_text.config(state="disabled")

    def _on_close(self):
        self._save_config()
        self._closing = True
        self._stop_all()
        self.header_status.config(text="●  正在保存并关闭", fg=MUTED)
        self._wait_for_workers(datetime.now().timestamp() + 40)

    def _wait_for_workers(self, deadline):
        if any(t.is_alive() for t in self.worker_threads) and datetime.now().timestamp() < deadline:
            self.root.after(150, lambda: self._wait_for_workers(deadline))
        else:
            self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    LiveMonitorGUI().run()
