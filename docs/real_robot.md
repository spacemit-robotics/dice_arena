# 游戏服务与排障

应用、运行资源和现场配置须已安装。以下命令从 SDK 根目录开始：

```bash
source build/envsetup.sh
cd application/native/dice_arena
```

`SITE` 默认为 `~/.local/share/spacemit-manipulation/site/`。

## 1. 服务管理

游戏会控制真机。机械臂须未持物并位于 HOME、手部张开，装好骰子的杯子位于视觉工作区。
退出其他设备控制程序；现场须有人看护，急停按钮伸手可及。

### 在后台运行

如果已有前台游戏，先结束当前对局并停止前台实例。在应用目录执行以下命令启动游戏和查看状态。

```bash
bash dice_arena_service.sh start
bash dice_arena_service.sh status
```

关闭终端后，后台服务继续运行。首次加载语音模型可能需要几十秒。看到「游戏网页已就绪」后，打开 `http://<主机地址>:8080/`。状态会显示语音、骰子识别和日志路径。脚本自动化可用 `bash dice_arena_service.sh status --json` 获取结构化状态。

使用默认现场目录时，可用以下命令跟踪日志。

```bash
tail -f ~/.local/share/spacemit-manipulation/site/dice_arena/service/server.log
```

等当前对局结束并确认机械臂停稳后，停止游戏、视频和本地语音服务。

```bash
bash dice_arena_service.sh stop
```

如果板上的默认音频输出由另一个用户的 PipeWire 会话管理，在 `SITE/dice_arena/service/config.json` 中保存 `{"pipewire_runtime_dir": "/run/user/999"}`，路径须指向实际包含 `pipewire-0` 套接字的目录。也可在启动命令前设置 `PIPEWIRE_RUNTIME_DIR` 临时指定路径。

### 在前台运行

```bash
bash dice_arena_service.sh run
```

- 服务依次启动视频转发、本地语音和游戏，网页地址为 `http://<主机地址>:8080/`。
- 仅允许本机访问时，使用 `bash dice_arena_service.sh run --host 127.0.0.1`。
- 按 Ctrl+C 停止游戏和视频服务，语音服务保留，供下次启动复用。
- 首次启动时生成 `SITE/dice_arena/config.json`；修改后自动重载，重新安装不覆盖。
- 开始对局前，游戏按需切回 CAN 位置控制，读取七轴关节限位。机械臂须已使能、静止且无故障。检查失败时可按蓝键重新检查。
- 网页右上角可选择板端麦克风并调节输入音量，也可调节板端播报音量。远程访问时可单独调节本网页的播报音量。
- 机械臂获胜时做 V 手势，失败时做竖拇指手势，平局时做开合手势；每局正常结束后返回 HOME 并张开手部。
- 故障后应用不会自动归位或恢复。现场操作人员处理持物和设备后，执行 `bash cup_shake.sh reset`，再重新启动游戏。

| 服务 | 默认端口 |
| --- | --- |
| 游戏网页 | TCP 8080 |
| 标定网页 | TCP 8091 |
| 本地语音 | TCP 18082 |
| 视频 RTSP / WebRTC 信令 | TCP 8554 / 8889 |
| WebRTC 媒体 | UDP 8189 |

## 2. 状态与持物确认

在另一终端进入 `application/native/dice_arena`，然后查询服务。

```bash
bash dice_arena_service.sh health
```

输出机械臂、语音和识别服务的状态。

开启 `grip_confirmation: operator` 时，按以下步骤确认持物：

1. 从 `bash dice_arena_service.sh health` 输出的 `active_round.id` 取得本局标识 `ROUND_ID`。
2. 执行 `bash dice_arena_service.sh events ROUND_ID` 读取本局事件。
3. 收到 `phase=await_grip_confirmation` 后，现场确认实际持杯，再执行 `bash dice_arena_service.sh ack-grip TOKEN OUTPUT`；两个参数分别取本次事件的 `token` 和 `acknowledgement`。

## 3. 组件管理

`bash dice_arena_service.sh component` 按现场配置管理游戏组件，常用命令：

```bash
bash dice_arena_service.sh component list                    # 已注册组件及其健康状态
bash dice_arena_service.sh component health tts_moss_nano    # 单个组件的健康状态
bash dice_arena_service.sh component stop tts_moss_nano      # 停止保留的语音服务
```

组件的完整命令见 [组件包说明](../game/backend/components/README.md)。

## 4. 离线检查

以下命令不连接机械臂、相机或音频设备：

```bash
bash cup_shake.sh mock
bash dice_arena_service.sh check
manipulation check --profile vision
python3 tools/check_assets.py --verify
```

- `mock`：用 Mock 设备执行一次抓杯、摇杯和放杯；
- `check`：检查游戏使用的机械臂接口；
- `manipulation check --profile vision`：检查视觉依赖；
- `check_assets.py --verify`：校验运行资源的 SHA-256。

## 5. 常见问题

| 现象 | 处理 |
| --- | --- |
| 设备连接失败 | 用 `ip -details link show can0` 查看接口；配置要求 1 Mbps，机械臂须按设备规程供电、使能并进入位置控制模式 |
| 提示设备被占用 | 退出厂商 Web、遥操作、标定及其他控制程序；不要删除锁文件或接管运动中的设备 |
| 端口被占用 | 用 `bash dice_arena_service.sh status` 查看后台服务状态。后台服务已运行时使用现有网页。结束当前对局后，再停止占用端口的前台实例。 |
| 缺少 `pyrealsense2` | 安装与主机架构、Python 版本匹配的 RealSense Python 绑定 |
| 缺少模型或视频程序 | 执行 `python3 tools/download_assets.py`，再执行 `mm --with-deps` |
| 桌面记录缺失或外参不匹配 | 退出游戏，在应用目录执行 `bash calibrate.sh table` 重新采集并登记 |
| 任务故障或取消 | 停止游戏，由现场操作人员处理持物和姿态，再执行 `bash cup_shake.sh reset`；应用不会自动重试、张开手部或归位 |

视频服务日志位于 `SITE/dice_arena/mediamtx.log`。
