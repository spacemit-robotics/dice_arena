# 自动手眼标定示教轨迹

这组轨迹来自一次人工手眼标定，包含 20 个停稳采样姿态；按 10° 最大关节步长生成计划后，共 181 个路径点。

- 目录保存示教路径、可见范围和参考标定结果，不保存采样图片。
- 逐帧关节反馈 `teaching_frames.jsonl` 体积较大，不随源码提供，由 `python3 tools/download_assets.py` 下载。

## 内容

| 文件 | 用途 |
| --- | --- |
| `manifest.json` | 相机、裁剪、标定板和 TCP 信息 |
| `board_window.json` | 手背标定板允许出现的图像范围 |
| `teaching_frames.jsonl` | 人工移动期间记录的逐帧关节反馈 |
| `teaching_poses.json` | 20 个停稳采样姿态 |
| `sample_*.json` | 每个采样姿态的关节和板位姿记录 |
| `calibration_reference.json` | 生成自动轨迹时使用的参考手眼结果 |

- 参考结果的质量标志为 `false`，属于临时结果；须在 `calibration/config/calibration_workflow.json` 中设置 `allow_provisional: true`，才能用它生成计划。
- 计划文件包含本机绝对路径和源文件摘要，不能跨目录复制；须在目标主机上执行 `bash scripts/calibrate.sh plan` 重新生成，见[命令行标定](../../../docs/grasp.md#1-命令行标定)。

## 使用条件

仅在以下条件均保持一致时复用：

- Nero 基座、D435i 和手背标定板的安装关系未改变。
- 相机序列号为 `346222071954`。
- 彩色源图为 1280×720，裁剪为 `[220, 0, 960, 720]`。
- 使用 4×5 手背板，实测四格总宽 86.5 mm、五格总高 108 mm。

任一安装关系、相机分辨率或裁剪区域改变后，须重新人工示教并生成新轨迹。
