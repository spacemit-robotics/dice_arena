# 游戏服务与排障

应用、运行资源和现场配置须已安装。以下命令从 SDK 根目录开始：

```bash
source build/envsetup.sh
cd application/native/dice_arena
```

`SITE` 默认为 `~/.local/share/spacemit-manipulation/site/`。

## 展会工作台

首页操作无需 PIN。同一网络内能访问首页的人都能操作设备，也能请求停止服务。请仅在可信、隔离的网络内使用。审批未达标标定结果等工程师操作仍需工程师 PIN。

按[展会启动说明](../README.md#展会工作台)完成准备后，在 K3 上执行以下命令。

```bash
bash scripts/dice_arena_service.sh start
```

启动成功后，终端会显示使用 K3 局域网 IP 的网址，默认端口为 `8080`。在同一局域网内打开该网址即可。工作台在后台运行，同一终端可继续执行命令。

开场前每盅放 3 颗骰子，共 6 颗。两个杯口和分界都要在判别相机画面内。展开 **扬声器与试音**，选择实际接入的音箱，调节音量并点击 **播放测试音**。没有音箱也可用字幕和按键进行游戏。

确认相机固定、灵巧手未持物且工作区无人后点击 **开始游戏**。工作台会核对已应用的标定和桌面登记，重新读取相机、七轴反馈和静止状态。确认在 HOME 后，页面自动进入摇骰子规则页。此时不抓杯，玩家仍需按页面提示确认规则和开始对局。

如果检查未通过，按现场情况从首页选择相应操作。

| 现场情况 | 操作 |
| --- | --- |
| 设备、固定板和桌面位置都没变 | 点“归位”进入“检查与归位”，按提示检查设备。已经归位就直接返回工作台。 |
| 只移动了原相机，固定板与基座都没动 | 露出已登记的桌面固定板，点“标定”，在标定页左侧选择“相机位置变了”，按提示恢复并应用。 |
| 需要重标，有工程师核对过的示教路线 | 点“标定”进入“重新标定”。采样时遮住桌面固定板，登记时再露出。检查质量，应用本次结果并登记桌面。 |
| 初次安装、更换相机、基座或固定板改变，或不确定 | 点“标定”，在标定页左侧选择“首次安装”，请工程师重新核对安装、路线和工作区。 |
| 上次抓杯中断 | 现场确认机械臂已停稳、手已张开且未持杯、骰盅已放好、工作区无人，再按首页提示重新检查。 |

1. 归位和自动采样会移动机械臂，请先确认手已张开且未持物、全程无障碍、工作区无人。不要离开正在执行作业的页面。
2. 回到工作台，核对归位、标定、桌面三项。归位检查超过 5 分钟需重新检查。可展开“扬声器与试音”选择输出和调节音量。
3. 完成准备后回到首页点“开始游戏”。开局仍会检查 CAN、反馈和七轴关节限位。若仅识别失败，确认每侧都能看清 3 颗骰子，选择重试只重新识别。
4. 若游戏中动作中断，请按页面提示检查机械臂、灵巧手、骰盅和工作区。点“确认空手并重试”并按提示确认现场。检查通过后按绿色按钮开局。若无法确认停稳或仍持杯，请保持暂停并联系工程师。
5. 游戏中点“展台工作台”后，可点“返回游戏”继续体验。要调整设备或结束展示，请先退出本局，等待归位结束，再到工作台确认现场，点“停止接待，返回首页”。设备忙碌时无法切换。

确认空手并恢复后，未再次开局就退出或超时，不会触发归位。正常对局完成结果手势后，退出再进入规则页不会取消上一局的归位。下一局的机械臂检查会等待归位结束。

工作台使用共享会话，须保持 `SITE/dice_arena/config.json` 中的 `input_board_enable` 为 `true`。
工作台日志位于 `SITE/dice_arena/service/booth.log`，工作台启动的游戏日志位于 `SITE/dice_arena/service/booth-game.log`。

### 停止工作台

先在网页退出本局，等待机械臂归位停稳。回到「展台工作台」，确认灵巧手张开且未持杯、骰盅已放好、工作区无人，勾选现场确认并点击「停止接待，返回首页」。此时工作台仍在运行。

**从网页关闭**　确认设备空闲后，点击首页右上角的「停止服务」，再在弹窗中点击「停止服务」。空闲检查通过后，后台工作台会关闭。

**从终端关闭**　在启动工作台的终端执行以下命令。

```bash
bash scripts/dice_arena_service.sh stop
```

两种方式都会检查工作台是否空闲。接待、设备检查、归位或标定期间，工作台会拒绝关停。请先停止接待或等待作业结束，确认设备停稳且工作台空闲后再试。

重新开启工作台时，在 K3 上执行 `bash scripts/dice_arena_service.sh start`，打开终端显示的网址。命令行启动和停止须使用同一账号及现场目录。自定义目录时，`--site` 要写在子命令前，例如 `bash scripts/dice_arena_service.sh --site /data/dice/site stop`。

## 1. 服务管理

本节供工程师调试独立游戏。先[停止工作台](#停止工作台)。游戏会控制真机。机械臂须未持物并位于 HOME、手部张开，装好骰子的杯子位于视觉工作区。
退出其他设备控制程序；现场须有人看护，急停按钮伸手可及。

### 在后台运行

如果已有前台游戏，先结束当前对局并停止前台实例。在应用目录执行以下命令启动游戏和查看状态。

```bash
bash scripts/dice_arena_service.sh start --game-only
bash scripts/dice_arena_service.sh status --game-only
```

关闭终端后，后台服务继续运行。首次加载语音模型可能需要几十秒。看到「游戏网页已就绪」后，打开 `http://<主机地址>:8080/`。状态会显示语音、骰子识别和日志路径。脚本自动化可用 `bash scripts/dice_arena_service.sh status --game-only --json` 获取结构化状态。

使用默认现场目录时，可用以下命令跟踪日志。

```bash
tail -f ~/.local/share/spacemit-manipulation/site/dice_arena/service/server.log
```

等当前对局结束并确认机械臂停稳后，停止游戏、视频和本地语音服务。

```bash
bash scripts/dice_arena_service.sh stop --game-only
```

如果板上的默认音频输出由另一个用户的 PipeWire 会话管理，在 `SITE/dice_arena/service/config.json` 中保存 `{"pipewire_runtime_dir": "/run/user/999"}`，路径须指向实际包含 `pipewire-0` 套接字的目录。也可在启动命令前设置 `PIPEWIRE_RUNTIME_DIR` 临时指定路径。

### 在前台运行

```bash
bash scripts/dice_arena_service.sh run
```

- 服务依次启动视频转发、本地语音和游戏，网页地址为 `http://<主机地址>:8080/`。
- 仅允许本机访问时，使用 `bash scripts/dice_arena_service.sh run --host 127.0.0.1`。
- 按 Ctrl+C 停止游戏和视频服务，语音服务保留，供下次启动复用。
- 首次启动时生成 `SITE/dice_arena/config.json`；修改后自动重载，重新安装不覆盖。
- 开始对局前，游戏按需切回 CAN 位置控制，读取七轴关节限位。机械臂须已使能、静止且无故障。
- 开局检查时，如果机械臂反馈不完整或已过期，游戏会间隔 50 毫秒重新读取，最多重读两次。若仍未通过，游戏不会抓杯。请检查 CAN 连接，确认工作区已清空后按蓝键重新检查。检查通过后会直接开始抓杯。
- 网页右上角可选择板端麦克风并调节输入音量，也可调节板端播报音量。远程访问时可单独调节本网页的播报音量。
- 玩家输时机械臂比倒赞，玩家赢时比点赞，平局时做开合手势。每局正常结束后返回 HOME 并张开手部。
- 若显示“机械臂动作中断，请确认现场”，确认机械臂已停稳、灵巧手张开且未持杯、骰盅已放好，人员已离开运动范围，再点击网页上的 **确认空手并重试**。没有手指位置反馈时，必须由现场人员确认手已松开。
- 游戏会重新连接设备并检查机械臂、灵巧手、CAN 控制和七轴关节限位。通过后回到待命页，按绿色按钮再开局。检查未通过时，处理页面提示的问题后可再次点击。整个过程无需终端重置或重启游戏。

| 服务 | 默认端口 |
| --- | --- |
| 展会工作台或独立游戏网页 | TCP 8080 |
| 独立标定网页 | TCP 8091 |
| 本地语音 | TCP 18082 |
| 视频 RTSP / WebRTC 信令 | TCP 8554 / 8889 |
| WebRTC 媒体 | UDP 8189 |

## 2. 状态与持物确认

在另一终端进入 `application/native/dice_arena`，然后查询服务。

```bash
bash scripts/dice_arena_service.sh health
```

输出机械臂、语音和识别服务的状态。

开启 `grip_confirmation: operator` 时，按以下步骤确认持物：

1. 从 `bash scripts/dice_arena_service.sh health` 输出的 `active_round.id` 取得本局标识 `ROUND_ID`。
2. 执行 `bash scripts/dice_arena_service.sh events ROUND_ID` 读取本局事件。
3. 收到 `phase=await_grip_confirmation` 后，现场确认实际持杯，再执行 `bash scripts/dice_arena_service.sh ack-grip TOKEN OUTPUT`；两个参数分别取本次事件的 `token` 和 `acknowledgement`。

## 3. 组件管理

`bash scripts/dice_arena_service.sh component` 按现场配置管理游戏组件，常用命令：

```bash
bash scripts/dice_arena_service.sh component list                    # 已注册组件及其健康状态
bash scripts/dice_arena_service.sh component health tts_moss_nano    # 单个组件的健康状态
bash scripts/dice_arena_service.sh component stop tts_moss_nano      # 停止保留的语音服务
```

组件的完整命令见 [组件包说明](../game/backend/components/README.md)。

## 4. 离线检查

以下命令不连接机械臂、相机或音频设备：

```bash
bash scripts/cup_shake.sh mock
bash scripts/dice_arena_service.sh check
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
| 端口被占用 | 用 `bash scripts/dice_arena_service.sh status` 查看工作台状态，独立游戏用 `bash scripts/dice_arena_service.sh status --game-only`。后台服务已运行时使用现有网页。结束当前对局后，再停止占用端口的前台实例。 |
| 缺少 `pyrealsense2` | 安装与主机架构、Python 版本匹配的 RealSense Python 绑定 |
| 缺少模型或视频程序 | 执行 `python3 tools/download_assets.py`，再执行 `mm --with-deps` |
| 桌面记录缺失或外参不匹配 | 退出游戏，在应用目录执行 `bash scripts/calibrate.sh table` 重新采集并登记 |
| 游戏抓杯中断 | 现场检查后点击网页上的 **确认空手并重试**。红键只退出本局，保留待处理记录。单独运行抓杯脚本时仍按脚本说明处理 |
| 标定与游戏的设备不一致 | 确认当前设备、`MANIPULATION_DEVICE` 和抓杯配置都指向原设备。请工程师核对后重新检查，保留中断记录 |
| 未检测到音箱、未选择音箱或静音 | 检查连接，在“扬声器与试音”中重新检测，选择音箱并调高音量。点击“播放测试音”验证 |

若选中音箱后仍无声，且展台日志反复出现 `no target node available`，请工程师确认游戏、标定作业及其他音视频流均已停止。在 K3 上以运行展台的同一用户执行 `systemctl --user restart wireplumber`。此操作会短暂影响该用户的音视频设备。等实际音箱重新出现后，在首页重新检测并试音。

视频服务日志位于 `SITE/dice_arena/mediamtx.log`。
