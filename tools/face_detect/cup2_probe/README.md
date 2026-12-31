# CUP2 2.2 命令行

从仓库根目录运行，端口必须明确指定：

```sh
python -m tools.face_detect.cup2_probe.cup2_probe --port /dev/ttyACM0 --seconds 20 --output face-capture
python -m tools.face_detect.cup2_probe.cup2_probe --port /dev/ttyACM0 --register
python -m tools.face_detect.cup2_probe.cup2_probe --port /dev/ttyACM0 --image face.png
python -m tools.face_detect.validate --port /dev/ttyACM0 --output face-validation
python -m unittest discover -s tools/face_detect/tests -v
```

`--config` 按协议文档的顺序接收十项数值；`--defaults` 恢复并保存参数默认值。
`--delete ID` 删除人脸，`--delete 0xffffffff` 清空。注册、删除和配置都是显式操作。
采集输出为 PGM 图像和 JSONL 结果。CLI 退出关闭连接，设备停止运行。
分辨率取自 HELLO；CLI 逐帧请求，在线注册复用 GUI 的四方向流程并在终态提交。
验证脚本不注册人脸、不改变保存的配置；包含启动、帧关联、运行时拒绝改参和停止检查。
旧版 RGB/IR 切换、猫眼、对讲测试已删除，不兼容 CUP2 1.x/2.0/2.1。
