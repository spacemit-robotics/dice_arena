# 标定与抓杯操作

适用于已安装应用和运行资源的现场。以下命令从 SDK 根目录开始：

```bash
source build/envsetup.sh
cd application/native/dice_arena
```

- `SITE` 默认为 `~/.local/share/spacemit-manipulation/site/`。
- 标定使用当前设备，须为 Nero；不是时先执行 `manipulation use nero`。
- 退出其他设备控制程序；网页标定与命令行标定不要同时运行。
- 在标定网页确认回 HOME、自动采样或恢复相机位置时，固件为 1.20 且已使能、静止的 Nero 可从以太网位置控制切回 CAN。网页收到新的 CAN 位置控制反馈后才开始运动。

## 1. 命令行标定

固定相机、基座和标定板。在 `calibration/config/calibration_workflow.json` 中填写相机序列号、
标定板实测尺寸、HOME 和采集参数。HOME 和 TCP 须与当前安装一致，不能把任意当前姿态当作 HOME。

自动采样会驱动机械臂。现场须有人看护，急停按钮伸手可及，整条路线内无人、无障碍物；不能用断电或失能代替软件停止。
依次执行以下命令，并按提示遮挡或露出对应的标定板：

```bash
bash scripts/calibrate.sh first
bash scripts/calibrate.sh window
bash scripts/calibrate.sh plan
bash scripts/calibrate.sh auto
bash scripts/calibrate.sh register
bash scripts/calibrate.sh apply
```

| 命令 | 作用 |
| --- | --- |
| `first` | 手动示教、采样并求解初始外参 |
| `window` | 设置标定板可见区域 |
| `plan` | 生成自动采样路线 |
| `auto` | 沿路线运动、采样并求解 |
| `register` | 登记固定参考板 |
| `apply` | 备份并安装外参，生成现场算法配置，采集并登记桌面 |
| `solve` | 用已有数据集重新求解外参，不采样 |
| `restore` | 相机移动后，返回 HOME 并通过固定参考板恢复外参 |
| `status` | 只读，显示当前配置和标定进度 |

- 各步骤加 `--dry-run` 时只显示将执行的操作，不访问设备。
- 结果保存在 `SITE/calibration/`，现场算法配置为 `SITE/green_cup.json`。
- 标定网页也可以在后台运行：`bash scripts/calibration_web_service.sh start` 启动，`status` 查询状态，`stop` 停止。

## 2. 更新桌面

相机、基座或外参变化后，重新采集并登记桌面：

```bash
bash scripts/calibrate.sh table
```

- 保持相机、基座和桌面固定；桌布颜色、工作区和杯体尺寸须与 `SITE/green_cup.json` 一致。
- 桌面记录缺失或与外参不匹配时，抓杯任务拒绝运行。
- 不要手动修改记录中的摘要。

## 3. 人工持物确认

默认手部闭合后直接抬杯，不使用力觉或触觉判断是否抓稳。在 `SITE/cup_application.json` 中设置
`"grip_confirmation": "operator"` 后，每次手部闭合后等待人工确认。

以下命令会驱动真机。机械臂须未持物并位于 HOME，杯子位于视觉工作区，操作人员能观察完整动作：

```bash
bash scripts/cup_shake.sh cycle
```

终端显示抓杯、摇骰子、放杯及返回 HOME 的进度。详细诊断保存在 `SITE/dice_arena/cup_shake.log`。需要直接读取原始事件时，执行 `bash scripts/cup_shake.sh cycle --json`。

- 确认实际持杯后输入 `CONFIRM` 才抬杯；输入其他内容则停止任务。
- 人工确认不能替代力觉或触觉检测。
- 故障或持杯时取消，应用不会自动张开手部、归位或恢复，由现场操作人员处理。

## 4. 返回 HOME

仅在未持物且路径无障碍时执行；该命令同时张开手部：

```bash
bash scripts/cup_shake.sh home
```

可能持杯或故障锁定时拒绝执行。故障锁定记录在 `SITE/runtime/task_state.json`，程序重启后仍然有效。
现场操作人员检查并处理机械臂、灵巧手和杯子后，清除记录：

```bash
bash scripts/cup_shake.sh reset
```

该命令不连接设备、不运动，只删除记录；之后重新执行 `bash scripts/cup_shake.sh cycle` 或 `bash scripts/dice_arena_service.sh run`。
