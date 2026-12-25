"""飞书 Webhook 消息卡片。"""

import json
import urllib.request
from datetime import datetime


def _post_card(webhook_url: str, card: dict):
    if not webhook_url:
        return
    body = {"msg_type": "interactive", "card": card}
    request = urllib.request.Request(
        webhook_url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = response.read()
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
    if payload:
        result = json.loads(payload.decode("utf-8"))
        code = result.get("code", result.get("StatusCode", 0))
        if code not in (0, "0", None):
            raise RuntimeError(f"飞书返回错误 {code}: {result.get('msg', result.get('StatusMessage', ''))}")


def _send_card(webhook_url: str, header_text: str, header_color: str, content_lines: list):
    if not webhook_url:
        return
    _post_card(webhook_url, {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": header_text}, "template": header_color},
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(content_lines)}},
            {"tag": "note", "elements": [{"tag": "plain_text", "content":
                f"BiliLiveMonitor · {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"}]},
        ],
    })


def _duration_str(seconds: int) -> str:
    h, r = divmod(seconds, 3600)
    m, s = divmod(r, 60)
    return f"{h}时{m}分{s}秒" if h else f"{m}分{s}秒"


def _operator_line(operator: str) -> list:
    return [f"**监测人：** {operator}"] if operator else []


def _room_tuple(item):
    if isinstance(item, int):
        return item, "", ""
    return item[0], item[1] if len(item) > 1 else "", item[2] if len(item) > 2 else ""


def _display(value):
    if value is None or value == "":
        return "未获取"
    if isinstance(value, (int, float)):
        return f"{value:,}"
    return str(value)


def _table(columns, rows):
    """飞书表格每页最多展示 10 行，其余房间保留在后续页。"""
    return {
        "tag": "table",
        "page_size": min(10, max(1, len(rows))),
        "row_height": "low",
        "header_style": {"background_style": "grey", "bold": True},
        "columns": [{"name": key, "display_name": title, "data_type": "text"} for key, title in columns],
        "rows": rows,
    }


def _elapsed(live_start, now=None):
    if not live_start:
        return "未获取"
    try:
        started = datetime.strptime(live_start, "%Y-%m-%d %H:%M:%S")
        seconds = int(((now or datetime.now()) - started).total_seconds())
        return _duration_str(seconds) if seconds >= 0 else "未获取"
    except (TypeError, ValueError, OverflowError):
        return "未获取"


def _display_live_end(info):
    """展示首次观察到的下播时间，并区分手动与自动结束。"""
    end_time = info.get("live_end")
    reason = info.get("end_reason")
    if reason == "manual":
        return f"{_display(end_time) if end_time else '未知'}（手动停止监控）"
    if reason == "offline":
        return f"{_display(end_time) if end_time else '未知'}（超时自动停止）"
    return _display(end_time or "尚未观测到下播")


def _send_results(webhook_url, room_info, started_at, stats, operator="", title="直播监控结果"):
    if not webhook_url:
        return
    elements = []
    if operator:
        elements.append({"tag": "markdown", "content": f"**监测人：** {operator}"})
    rows = []
    for item in room_info:
        rid, name, live_start = _room_tuple(item)
        info = (stats or {}).get(rid, {})
        monitor_start = info.get("started_at", started_at)
        if isinstance(monitor_start, datetime):
            monitor_date = monitor_start.strftime("%Y-%m-%d")
        else:
            monitor_date = str(monitor_start or "")[:10]
        rows.append({
            "date": _display(monitor_date),
            "author": f"{name or '未获取'}（{rid}）",
            "live_start": _display(info.get("live_start", live_start)),
            "live_end": _display_live_end(info),
            "watched": _display(info.get("watched")),
            "peak": _display(info.get("audience")),
        })
    elements.append(_table([
        ("date", "监控日期"), ("author", "作者 / 房间"), ("live_start", "开播时间"),
        ("live_end", "下播时间"), ("watched", "累计观众数"), ("peak", "同接峰值"),
    ], rows))
    elements.append({"tag": "markdown", "content":
        "累计观众数为直播期间最后一次有效采样；同接峰值为采样峰值，下播时间为首次观察到下播的时间。"})
    _post_card(webhook_url, {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": title}, "template": "blue"},
        "body": {"direction": "vertical", "elements": elements},
    })


def notify_start(webhook_url: str, room_info: list, interval: int, output: str, operator: str = "",
                 title: str = "直播监控已启动"):
    if not webhook_url:
        return
    now = datetime.now()
    rows = [{"author": f"{name or '未获取'}（{rid}）", "live_start": _display(live_start),
             "elapsed": _elapsed(live_start, now)} for rid, name, live_start in map(_room_tuple, room_info)]
    metadata = f"**采样间隔：** {interval} 秒" if interval is not None else ""
    if operator:
        metadata += ("    " if metadata else "") + f"**监测人：** {operator}"
    elements = []
    if metadata:
        elements.append({"tag": "markdown", "content": metadata})
    elements.append(_table([("author", "作者 / 房间"), ("live_start", "开播时间"), ("elapsed", "已播时长")], rows))
    _post_card(webhook_url, {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": title}, "template": "green"},
        "body": {"direction": "vertical", "elements": elements},
    })


def notify_stop(webhook_url: str, room_info: list, started_at: datetime, stats: dict = None, operator: str = ""):
    _send_results(webhook_url, room_info, started_at, stats, operator, "直播监控结果")


def notify_add_room(webhook_url: str, room_id: int, anchor_name: str = "", live_start: str = "", operator: str = ""):
    notify_start(webhook_url, [(room_id, anchor_name, live_start)], None, "", operator,
                 title="已添加监控房间")


def notify_room_alert(webhook_url: str, room_id: int, anchor_name: str = "", kind: str = "unavailable", operator: str = ""):
    if not webhook_url:
        return
    if kind == "not_live":
        title = "直播间未开播"
        detail = "当前房间未开播；监控将等待 5 分钟，仍未开播则自动停止该房间。"
    else:
        title = "直播间暂时无法识别"
        detail = "无法获取房间信息，可能是房间 ID、网络或接口异常；请检查后重试。"
    _send_card(webhook_url, title, "orange", [*_operator_line(operator),
        f"**房间：** {anchor_name or '未获取作者'}（{room_id}）", f"**说明：** {detail}"])


def notify_remove_room(webhook_url: str, room_id: int, anchor_name: str = "", reason: str = "manual", stats: dict = None, operator: str = ""):
    info = {**(stats or {}), "end_reason": reason}
    _send_results(webhook_url, [(room_id, anchor_name, info.get("live_start", ""))],
                  info.get("started_at", datetime.now()), {room_id: info}, operator,
                  "直播监控结果")
