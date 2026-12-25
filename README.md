# B站直播数据监控

B站直播间数据监控工具，定时采集人气值、看过人数、点赞数，流式写入 CSV。

## 快速开始

### 直接下载（推荐）

到 [Releases](https://github.com/dilired/bilibili-live-monitor/releases) 下载对应平台版本：
- **Mac**：`BiliLiveMonitor-mac.zip` → 解压后双击运行
- **Windows**：`BiliLiveMonitor-windows.zip` → 解压后双击文件夹内的 `BiliLiveMonitor.exe`

打开后输入直播间 ID，点击「开始监控」即可。

### 命令行使用

```bash
git clone https://github.com/dilired/bilibili-live-monitor.git
cd bilibili-live-monitor
pip install -r requirements.txt

# 监控单个房间
python kubo_test_watch.py -r 13308358

# 监控多个房间
python kubo_test_watch.py -r 26044264 13308358 -i 60 -o ./data/
```

### 后台运行

```bash
nohup python kubo_test_watch.py -r 13308358 -o ./data/ > monitor.log 2>&1 &
tail -f monitor.log  # 查看日志
```

## CSV 输出

| timestamp | room_id | popularity | popularity_text | watched_num | watched_text | likes | audience_count | live_start_time |
|-----------|---------|------------|-----------------|-------------|-------------|-------|----------------|-----------------|
| 2026-05-26 16:30:00 | 13308358 | 165000 | 16.5万人气 | 33437 | 3.3万人看过 | 28998 | 1200 | 2026-05-26 16:00:00 |

用 Excel / Pandas 打开即可绘制增长曲线。

## 使用说明

- 输入一个或多个房间 ID，最短采样间隔为 10 秒。运行中点击「添加房间」可以继续添加；「开始监控」在已有任务运行或停止中时会置灰。
- 选中房间可查看趋势，使用「启动所选房间」或「停止所选房间」单独控制；「停止全部」结束所有房间。监控概览展示实时观众数和同接峰值。
- 数据持续追加到房间 CSV，监控结束时追加 `sessions_v2.csv`。设置中的飞书 Webhook 为选填，配置后会收到启停通知、结果表格卡片，以及未开播或房间暂时无法识别的告警。
- 配置会保存在本机，重新打开不会自动启动监控；运行期间通过「添加房间」临时加入的 ID 不会保存到输入框中。
- 开始和结束通知按房间展示表格；开始通知包含开播时间及已播时长。结果卡片的累计观众数是直播期间最后一次有效采样，同接峰值是采样到的峰值。下播时间是首次观察到下播的时间，可能比实际下播略晚；字段会标明手动停止或超时自动停止，未观察到下播时显示「未知」。
- WebSocket 断开时会重连，期间以 HTTP 数据兜底；上游接口、网络波动及轮询间隔可能导致数据不完整。
- 打包使用目录模式。Mac 分发 `.app`，Windows 分发 ZIP，必须保留解压后的整个文件夹。

## 自己打包

```bash
# Mac
bash build_mac.sh

# Windows
build_windows.bat
```
