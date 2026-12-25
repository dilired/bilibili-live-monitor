"""Regression tests for live/offline state, reconnect, UI lifecycle and cards."""
import asyncio
import json
import queue
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import live_monitor_core as core
import live_monitor_gui as gui
import live_monitor_notify as notify


def test_offline_zero_does_not_replace_last_live_values(monkeypatch, tmp_path):
    responses = iter([
        {"anchor_info": {"base_info": {}}},
        {"room_info": {"live_status": 1, "live_start_time": 1700000000},
         "watched_show": {"num": 123}, "like_info_v3": {"total_likes": 10},
         "room_rank_info": {"user_rank_entry": {"user_contribution_rank_entry": {"count": 20}}}},
        {"room_info": {"live_status": 0, "live_start_time": 0},
         "watched_show": {"num": 0}, "like_info_v3": {"total_likes": 0}},
    ])
    class Room:
        def __init__(self, **kwargs): pass
        async def get_room_info(self): return next(responses)
    async def no_ws(): monitor._ws_ready.set()
    monkeypatch.setattr(core.live, "LiveRoom", Room)
    monkeypatch.setattr(core, "STARTUP_JITTER", 0)
    monkeypatch.setattr(core, "OFFLINE_TIMEOUT", 0)
    monkeypatch.setattr(core, "debug_log", lambda message: None)
    monitor = core.LiveMonitor(123, str(tmp_path / "room.csv"), interval=0)
    samples = []
    monitor.on_data = lambda _room, data: samples.append(data)
    monitor._run_ws = no_ws
    asyncio.run(monitor.run())
    assert monitor._last_watched == 123
    assert monitor._last_likes == 10
    assert monitor._max_audience == 20
    assert samples[0]["audience_peak"] == 20
    assert monitor.live_start_time
    assert monitor.live_end_time


def test_zero_is_preserved_in_session_record(tmp_path):
    import csv
    core.record_session(str(tmp_path), 1, "author", "start", "end", "manual", 0, 0)
    with (tmp_path / "sessions_v2.csv").open(encoding="utf-8-sig", newline="") as source:
        row = next(csv.DictReader(source))
    assert row["final_watched"] == "0"
    assert row["max_likes"] == "0"


def test_stop_before_worker_starts_never_starts_network(monkeypatch, tmp_path):
    monkeypatch.setattr(core.live, "LiveRoom", Mock(side_effect=AssertionError("unexpected network")))
    monitor = core.LiveMonitor(1, str(tmp_path / "room.csv"))
    monitor.stop()
    asyncio.run(monitor.run())


def test_disconnect_clears_old_websocket_value_and_reconnects(monkeypatch, tmp_path):
    instances = []
    monitor = core.LiveMonitor(1, str(tmp_path / "room.csv"))
    monitor._running = True
    class FakeDanmaku:
        STATUS_ESTABLISHED, STATUS_CLOSED, STATUS_ERROR = 2, 4, 5
        def __init__(self, **kwargs):
            self.listeners = {}
            instances.append(self)
        def add_event_listener(self, name, callback): self.listeners[name] = callback
        def get_status(self): return self.STATUS_ESTABLISHED
        async def connect(self):
            if len(instances) == 1:
                self.listeners["WATCHED_CHANGE"]({"data": {"data": {"num": 42}}})
                raise ConnectionError("disconnected")
            assert monitor._ws_watched is None
            assert not monitor._ws_ready.is_set()
            monitor.stop()
        async def disconnect(self): pass
    monkeypatch.setattr(core.live, "LiveDanmaku", FakeDanmaku)
    monkeypatch.setattr(core, "WS_BACKOFF_BASE", 0)
    monkeypatch.setattr(core.random, "uniform", lambda *_args: 0)
    async def run_ws():
        monitor._ws_ready = asyncio.Event()
        await monitor._run_ws()
    asyncio.run(run_ws())
    assert len(instances) == 2


def test_old_worker_completion_cannot_stop_new_job():
    app = gui.LiveMonitorGUI.__new__(gui.LiveMonitorGUI)
    old = SimpleNamespace(room_id=123)
    new = SimpleNamespace(room_id=123)
    app.jobs = {123: new}
    app.views = {123: {"status": "直播中"}}
    app.msg_queue = queue.Queue()
    app.msg_queue.put((old, "done", "offline"))
    app.root = SimpleNamespace(after=Mock())
    app._closing = False
    app._poll_queue()
    assert app.jobs[123] is new
    assert app.views[123]["status"] == "直播中"


def test_start_button_does_not_launch_duplicate_jobs():
    app = gui.LiveMonitorGUI.__new__(gui.LiveMonitorGUI)
    app.jobs = {123: object()}
    app._closing = False
    app._parse_inputs = Mock()
    app._start()
    app._parse_inputs.assert_not_called()


def test_selected_stopped_room_starts_without_reentering_id():
    app = gui.LiveMonitorGUI.__new__(gui.LiveMonitorGUI)
    app.tree = SimpleNamespace(selection=lambda: ("42",))
    app.jobs = {99: SimpleNamespace(reason=None)}
    app.pending_starts = {}
    app._closing = False
    app._parse_inputs = Mock(return_value=([42], 60, "/tmp/data"))
    app._start_rooms = Mock()
    app._update_status = Mock()
    app._start_selected()
    app._parse_inputs.assert_called_once_with("42")
    app._start_rooms.assert_called_once_with([42], 60, "/tmp/data", adding=True)
    assert 99 in app.jobs


def test_selected_running_room_is_not_started_twice():
    app = gui.LiveMonitorGUI.__new__(gui.LiveMonitorGUI)
    app.tree = SimpleNamespace(selection=lambda: ("42",))
    app.jobs = {42: SimpleNamespace(reason=None)}
    app.pending_starts = {}
    app._closing = False
    app._start_rooms = Mock()
    app._start_selected()
    app._start_rooms.assert_not_called()


def test_selected_stopping_room_is_queued_to_restart():
    app = gui.LiveMonitorGUI.__new__(gui.LiveMonitorGUI)
    app.tree = SimpleNamespace(selection=lambda: ("42",))
    app.jobs = {42: SimpleNamespace(reason="manual")}
    app.pending_starts = {}
    app._closing = False
    app.webhook_var = SimpleNamespace(get=lambda: "hook")
    app.operator_var = SimpleNamespace(get=lambda: "user")
    app._parse_inputs = Mock(return_value=([42], 60, "/tmp/data"))
    app._update_status = Mock()
    app._log = Mock()
    app._start_selected()
    assert app.pending_starts[42] == (60, "/tmp/data", "hook", "user")


def test_pending_selected_restart_can_be_cancelled():
    app = gui.LiveMonitorGUI.__new__(gui.LiveMonitorGUI)
    monitor = SimpleNamespace(stop=Mock())
    app.jobs = {42: SimpleNamespace(reason="manual", monitor=monitor)}
    app.pending_starts = {42: (60, "/tmp/data", "hook", "user")}
    app._log = Mock()
    app._update_status = Mock()
    app._refresh_detail = Mock()
    app._request_stop(42)
    assert 42 not in app.pending_starts
    monitor.stop.assert_not_called()
    app._update_status.assert_called_once()
    app._refresh_detail.assert_called_once()


def test_selected_buttons_follow_room_state():
    app = gui.LiveMonitorGUI.__new__(gui.LiveMonitorGUI)
    app.tree = SimpleNamespace(selection=lambda: ("42",))
    app.views = {42: {}}
    app.jobs = {}
    app.pending_starts = {}
    app._closing = False
    app.start_selected_button = SimpleNamespace(set_enabled=Mock())
    app.stop_selected_button = SimpleNamespace(set_enabled=Mock())
    app._update_selected_buttons()
    app.start_selected_button.set_enabled.assert_called_with(True)
    app.stop_selected_button.set_enabled.assert_called_with(False)
    app.jobs[42] = SimpleNamespace(reason=None)
    app._update_selected_buttons()
    app.start_selected_button.set_enabled.assert_called_with(False)
    app.stop_selected_button.set_enabled.assert_called_with(True)
    app.jobs[42].reason = "manual"
    app._update_selected_buttons()
    app.start_selected_button.set_enabled.assert_called_with(True)
    app.pending_starts[42] = ()
    app._update_selected_buttons()
    app.start_selected_button.set_enabled.assert_called_with(False)
    app.stop_selected_button.set_enabled.assert_called_with(True)


def test_batch_can_finish_before_stop_all_is_sealed():
    monitor = SimpleNamespace(room_id=1, anchor_name="主播")
    job = gui.Job(monitor, "hook", "")
    batch = gui.StopBatch("hook", "")
    batch.register(job)
    assert batch.complete(job, {"live_start": "", "watched": 5}) is None
    report = batch.seal()
    assert report[0] == [(1, "主播", "")]
    assert batch.seal() is None


def test_initially_offline_room_notifies_once(monkeypatch, tmp_path):
    class Room:
        def __init__(self, **_kwargs): pass
        async def get_room_info(self):
            return {"room_info": {"live_status": 0}, "anchor_info": {"base_info": {"uname": "主播"}}}
    async def no_ws(): monitor._ws_ready.set()
    monkeypatch.setattr(core.live, "LiveRoom", Room)
    monkeypatch.setattr(core, "STARTUP_JITTER", 0)
    monkeypatch.setattr(core, "OFFLINE_TIMEOUT", 0)
    monkeypatch.setattr(core, "debug_log", lambda message: None)
    monitor = core.LiveMonitor(12, str(tmp_path / "room.csv"), interval=0)
    monitor._run_ws = no_ws
    notices = []
    monitor.on_offline = lambda rid, _seconds: notices.append((rid, monitor._ever_live))
    asyncio.run(monitor.run())
    assert notices == [(12, False)]


def test_identification_failure_alert_is_emitted_before_retry(monkeypatch, tmp_path):
    class Room:
        def __init__(self, **_kwargs): self.attempt = 0
        async def get_room_info(self):
            self.attempt += 1
            if self.attempt == 1:
                raise ConnectionError("unavailable")
            return {"room_info": {"live_status": 1}, "watched_show": {"num": 4},
                    "like_info_v3": {"total_likes": 2}, "anchor_info": {"base_info": {"uname": "主播"}}}
    async def no_ws(): monitor._ws_ready.set()
    monkeypatch.setattr(core.live, "LiveRoom", Room)
    monkeypatch.setattr(core, "STARTUP_JITTER", 0)
    monkeypatch.setattr(core, "debug_log", lambda message: None)
    monitor = core.LiveMonitor(13, str(tmp_path / "room.csv"), interval=0)
    monitor._run_ws = no_ws
    notices = []
    monitor.on_identify_error = lambda rid, error: notices.append((rid, error))
    monitor.on_data = lambda rid, data: monitor.stop()
    asyncio.run(monitor.run())
    assert notices == [(13, "unavailable")]
    assert monitor.anchor_name == "主播"


def test_alerts_are_once_per_room_and_kind():
    app = gui.LiveMonitorGUI.__new__(gui.LiveMonitorGUI)
    app._send_background = Mock()
    job = gui.Job(SimpleNamespace(room_id=1, anchor_name="主播"), "hook", "operator")
    app._alert_once(job, "not_live")
    app._alert_once(job, "not_live")
    app._alert_once(job, "unavailable")
    assert app._send_background.call_count == 2


@pytest.mark.parametrize("kind,title", [("not_live", "直播间未开播"), ("unavailable", "直播间暂时无法识别")])
def test_alert_card_includes_room_and_distinguishes_failure(monkeypatch, kind, title):
    cards = []
    monkeypatch.setattr(notify, "_post_card", lambda _url, card: cards.append(card))
    notify.notify_room_alert("hook", 4788550, "主播", kind)
    assert cards[0]["header"]["title"]["content"] == title
    assert "4788550" in cards[0]["elements"][0]["text"]["content"]


def test_invalid_room_payload_is_not_mistaken_for_live():
    with pytest.raises(ValueError, match="直播状态不可用"):
        core._validate_room_info({"room_info": {}})


def test_stop_result_is_a_real_table_and_preserves_zero(monkeypatch):
    cards = []
    monkeypatch.setattr(notify, "_post_card", lambda url, card: cards.append(card))
    notify.notify_stop("https://example.invalid", [(1, "主播", "2026-01-02 19:00:00")],
        datetime(2026, 1, 2, 19), {1: {"watched": 0, "audience": 78,
        "live_end": "2026-01-02 20:00:00"}})
    assert cards[0]["schema"] == "2.0"
    table = next(e for e in cards[0]["body"]["elements"] if e["tag"] == "table")
    assert table["row_height"] == "low"
    assert [col["display_name"] for col in table["columns"]] == [
        "监控日期", "作者 / 房间", "开播时间", "下播时间", "累计观众数", "同接峰值"]
    assert table["rows"] == [{"date": "2026-01-02", "author": "主播（1）",
        "live_start": "2026-01-02 19:00:00", "live_end": "2026-01-02 20:00:00",
        "watched": "0", "peak": "78"}]


@pytest.mark.parametrize("reason,live_end,expected", [
    ("manual", "", "未知（手动停止监控）"),
    ("manual", "2026-01-02 20:00:00", "2026-01-02 20:00:00（手动停止监控）"),
    ("offline", "2026-01-02 20:00:00", "2026-01-02 20:00:00（超时自动停止）"),
    ("offline", "", "未知（超时自动停止）"),
    ("error", "", "尚未观测到下播"),
])
def test_single_room_result_distinguishes_stop_reason(monkeypatch, reason, live_end, expected):
    cards = []
    monkeypatch.setattr(notify, "_post_card", lambda _url, card: cards.append(card))
    notify.notify_remove_room("hook", 1, "主播", reason, {"live_end": live_end})
    table = next(element for element in cards[0]["body"]["elements"] if element["tag"] == "table")
    assert table["rows"][0]["live_end"] == expected


def test_combined_result_preserves_each_rooms_stop_reason(monkeypatch):
    cards = []
    monkeypatch.setattr(notify, "_post_card", lambda _url, card: cards.append(card))
    notify.notify_stop("hook", [(1, "主播甲", ""), (2, "主播乙", "")], datetime(2026, 1, 2), {
        1: {"end_reason": "manual", "live_end": ""},
        2: {"end_reason": "offline", "live_end": "2026-01-02 20:00:00"},
    })
    table = next(element for element in cards[0]["body"]["elements"] if element["tag"] == "table")
    assert [row["live_end"] for row in table["rows"]] == [
        "未知（手动停止监控）", "2026-01-02 20:00:00（超时自动停止）",
    ]


def test_stop_all_renders_one_table_with_one_row_per_room(monkeypatch):
    cards = []
    monkeypatch.setattr(notify, "_post_card", lambda _url, card: cards.append(card))
    notify.notify_stop("hook", [(1, "主播甲", ""), (2, "主播乙", "")], datetime(2026, 1, 2),
                       {1: {"watched": 23, "audience": 4}, 2: {"watched": 56, "audience": 7}})
    tables = [e for e in cards[0]["body"]["elements"] if e["tag"] == "table"]
    assert len(tables) == 1
    assert [(row["author"], row["watched"], row["peak"]) for row in tables[0]["rows"]] == [
        ("主播甲（1）", "23", "4"), ("主播乙（2）", "56", "7")]


def test_start_card_has_times_and_elapsed_duration(monkeypatch):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls): return cls(2026, 1, 2, 20, 1, 1)
    cards = []
    monkeypatch.setattr(notify, "datetime", FixedDateTime)
    monkeypatch.setattr(notify, "_post_card", lambda _url, card: cards.append(card))
    notify.notify_start("hook", [(1, "主播甲", "2026-01-02 19:00:00"), (2, "主播乙", "")], 60, "")
    tables = [e for e in cards[0]["body"]["elements"] if e["tag"] == "table"]
    assert len(tables) == 1
    assert tables[0]["rows"] == [
        {"author": "主播甲（1）", "live_start": "2026-01-02 19:00:00", "elapsed": "1时1分1秒"},
        {"author": "主播乙（2）", "live_start": "未获取", "elapsed": "未获取"},
    ]


def test_initial_live_start_is_ready_before_name_callback(monkeypatch, tmp_path):
    timestamp = 1700000000
    class Room:
        def __init__(self, **_kwargs): pass
        async def get_room_info(self):
            return {"room_info": {"live_status": 1, "live_start_time": timestamp},
                    "anchor_info": {"base_info": {"uname": "主播"}}}
    monkeypatch.setattr(core.live, "LiveRoom", Room)
    monkeypatch.setattr(core, "STARTUP_JITTER", 0)
    monkeypatch.setattr(core, "debug_log", lambda _message: None)
    monitor = core.LiveMonitor(123, str(tmp_path / "room.csv"), interval=0)
    observed = []
    def on_name(_rid, _name):
        observed.append(monitor.live_start_time)
        monitor.stop()
    monitor.on_name = on_name
    asyncio.run(monitor.run())
    assert observed == [datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")]


def test_feishu_business_error_is_not_reported_as_success(monkeypatch):
    response = Mock()
    response.status = 200
    response.read.return_value = json.dumps({"code": 19021, "msg": "bad signature"}).encode()
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(notify.urllib.request, "urlopen", lambda *_a, **_kw: response)
    with pytest.raises(RuntimeError, match="19021"):
        notify._post_card("https://example.invalid", {})


def test_webhook_serializes_table_as_interactive_card(monkeypatch):
    captured = []
    response = Mock()
    response.status = 200
    response.read.return_value = b'{"code":0}'
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    def send(request, **_kwargs):
        captured.append(json.loads(request.data.decode("utf-8")))
        return response
    monkeypatch.setattr(notify.urllib.request, "urlopen", send)
    notify.notify_remove_room("https://example.invalid", 123, "主播", stats={
        "started_at": datetime(2026, 1, 2), "watched": 100, "audience": 20})
    assert captured[0]["msg_type"] == "interactive"
    assert captured[0]["card"]["schema"] == "2.0"
    table = next(e for e in captured[0]["card"]["body"]["elements"] if e["tag"] == "table")
    assert table["row_height"] == "low"
    assert {col["display_name"] for col in table["columns"]} == {
        "监控日期", "作者 / 房间", "开播时间", "下播时间", "累计观众数", "同接峰值"}


def test_start_notification_waits_for_names_without_stopping_other_rooms(monkeypatch):
    calls = []
    monkeypatch.setattr(gui, "notify_start", lambda *a, **kw: calls.append((a, kw)))
    one = gui.Job(SimpleNamespace(room_id=1, anchor_name="主播甲", live_start_time=""), "hook", "")
    two = gui.Job(SimpleNamespace(room_id=2, anchor_name="主播乙", live_start_time=""), "hook", "")
    one.name_ready.set()
    two.name_ready.set()
    gui.LiveMonitorGUI._send_start_notification("hook", [one, two], 60, "/tmp", "")
    assert calls[0][0][1] == [(1, "主播甲", ""), (2, "主播乙", "")]
    assert calls[0][1]["title"] == "直播监控已启动"


def test_add_room_action_sends_name_and_distinct_title(monkeypatch):
    calls = []
    monkeypatch.setattr(gui, "notify_start", lambda *a, **kw: calls.append((a, kw)))
    job = gui.Job(SimpleNamespace(room_id=3, anchor_name="新增主播", live_start_time=""), "hook", "")
    job.name_ready.set()
    gui.LiveMonitorGUI._send_start_notification("hook", [job], 60, "/tmp", "", adding=True)
    assert calls[0][0][1][0][1] == "新增主播"
    assert calls[0][1]["title"] == "已添加监控房间"


def test_stop_all_emits_one_combined_card_after_all_jobs_finish(monkeypatch):
    calls = []
    monkeypatch.setattr(gui, "notify_stop", lambda *a, **kw: calls.append((a, kw)))
    monkeypatch.setattr(gui, "notify_remove_room", lambda *a, **kw: pytest.fail("should combine results"))
    monkeypatch.setattr(gui, "record_session", lambda *a, **kw: None)
    class Monitor:
        def __init__(self, room_id):
            self.room_id, self.anchor_name = room_id, f"主播{room_id}"
            self.output = "/tmp/example.csv"
            self.live_start_time, self.live_end_time = "start", "end"
            self._last_watched, self._max_audience, self._max_likes = 100, 30, 2
        async def run(self): pass
        def stop(self): pass
    app = gui.LiveMonitorGUI.__new__(gui.LiveMonitorGUI)
    app.jobs = {i: gui.Job(Monitor(i), "hook", "operator") for i in (1, 2)}
    app.pending_starts = {}
    app.msg_queue = queue.Queue()
    app.views = {i: {} for i in app.jobs}
    app._update_row = Mock()
    app._log = Mock()
    app._update_status = Mock()
    app._refresh_detail = Mock()
    app._send_background = lambda func, *args: func(*args)
    app._stop_all()
    app._run_monitor(app.jobs[1])
    assert calls == []
    app._run_monitor(app.jobs[2])
    assert len(calls) == 1
    assert {item[0] for item in calls[0][0][1]} == {1, 2}
    assert all(stats["end_reason"] == "manual" for stats in calls[0][0][3].values())


def test_manual_stop_does_not_replace_existing_offline_reason():
    app = gui.LiveMonitorGUI.__new__(gui.LiveMonitorGUI)
    monitor = SimpleNamespace(stop=Mock())
    job = SimpleNamespace(reason="offline", monitor=monitor)
    app.jobs = {42: job}
    app.pending_starts = {}
    app._request_stop(42)
    assert job.reason == "offline"
    monitor.stop.assert_not_called()


def test_stop_all_card_keeps_manual_and_offline_reasons(monkeypatch):
    cards = []
    monkeypatch.setattr(notify, "_post_card", lambda _url, card: cards.append(card))
    monkeypatch.setattr(gui, "record_session", lambda *args: None)

    class Monitor:
        def __init__(self, room_id, live_end):
            self.room_id, self.anchor_name = room_id, f"主播{room_id}"
            self.output = "/tmp/example.csv"
            self.live_start_time, self.live_end_time = "start", live_end
            self._last_watched, self._max_audience, self._max_likes = 100, 30, 2
        async def run(self): pass
        def stop(self): pass

    app = gui.LiveMonitorGUI.__new__(gui.LiveMonitorGUI)
    app.jobs = {1: gui.Job(Monitor(1, ""), "hook", ""),
                2: gui.Job(Monitor(2, "2026-01-02 20:00:00"), "hook", "")}
    app.jobs[2].reason = "offline"
    app.pending_starts = {}
    app.msg_queue = queue.Queue()
    app.views = {1: {}, 2: {}}
    app._update_row = Mock()
    app._log = Mock()
    app._update_status = Mock()
    app._refresh_detail = Mock()
    app._send_background = lambda func, *args: func(*args)
    app._stop_all()
    app._run_monitor(app.jobs[1])
    app._run_monitor(app.jobs[2])

    assert len(cards) == 1
    table = next(element for element in cards[0]["body"]["elements"] if element["tag"] == "table")
    assert [row["live_end"] for row in table["rows"]] == [
        "未知（手动停止监控）", "2026-01-02 20:00:00（超时自动停止）",
    ]
