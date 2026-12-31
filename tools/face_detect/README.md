# Face Detect 主机工具

仅支持 `apps/rust-face-detect-demo` 的 **CUP2 2.2**，不兼容旧门锁固件。
从 `tools/smart_door_lock` 迁入的 GUI/CLI 已移除场景切换、RGB/IR 切换、猫眼、对讲等业务功能。

从仓库根目录安装并运行：

```sh
python -m pip install -r tools/face_detect/cup2_gui/requirements.txt
python -m tools.face_detect.cup2_gui
python -m tools.face_detect.cup2_probe.cup2_probe --port PORT --seconds 20 --output face-capture
python -m tools.face_detect.validate --port PORT --output face-validation
python -m tools.face_detect.verify_threshold --port PORT --debug-port COM5 --output face-threshold-validation
python -m unittest discover -s tools/face_detect/tests -v
```

设备上电停止，主机分别控制摄像头和算法；断开端口会停止算法和补光。
GUI 沿用暗色三栏布局和下方事件记录，支持只看画面与结果的预览模式。开始预览不保存；开始采集录制 BMP 图像和 JSONL 事件。算法启停独立于摄像头。
GUI 展示固件编译配置的 320×240 或 640×480 灰度输入及同帧结果，提供四方向注册、业务计数、语音、人脸库、参数和 IR 控制。
修改参数后设备自动保存，重启恢复；人脸有效性阈值会同时控制检测输出和候选检测阈值。静态注册仍要求活体，不提供绕过入口。

详见 [GUI](cup2_gui/README.md)、[CLI](cup2_probe/README.md)、[协议](../../apps/rust-face-detect-demo/docs/protocol.md)。
验收脚本只启动采集并检查响应、图像/结果关联、运行中改参拒绝和停止，不烧录、不注册、不改变保存配置。

阈值验证工具临时保存 0.37，核对 COM5 日志中的 10001/10002、重启后读回持久化值，并恢复原配置。若两次恢复均失败，报告标记 `result=manual_recovery_required` 并保留原配置与恢复所需端口，以非零状态退出。
容量验证工具：`validate_face_corpus` 检查离线底库并生成灰度 PGM；`validate_capacity` 校验 CUP2
HELLO 的 50 人容量并可逐张尝试静态注册。静态注册仍要求活体通过，因此离线图片的失败结果必须
按 `NOT_LIVE` 记录，不能单独作为 50 个真实人脸注册成功的证明。
