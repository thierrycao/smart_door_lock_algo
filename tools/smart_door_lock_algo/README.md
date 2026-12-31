# Smart Door Lock Algorithm Lab

独立上位机入口，复用 `tools/face_detect/cup2_gui` 的三栏布局、预览控件、彩色通知、语音和录制组件。
注册与识别规则由设备公共业务模块执行，上位机不再独立判定成功。

macOS/Linux 可使用启动脚本自动创建虚拟环境、安装依赖并启动工作台：

```bash
./tools/smart_door_lock_algo/run.sh
```

脚本会将虚拟环境保存到 `tools/smart_door_lock_algo/.venv`。可通过 `PYTHON_BIN` 指定创建虚拟环境所使用的 Python，或通过 `SMART_DOOR_LOCK_VENV` 指定虚拟环境路径。

```powershell
python -m pip install PySide6 pyserial Pillow
python -m tools.smart_door_lock_algo.gui
```

也支持从仓库根目录直接运行入口脚本：

```powershell
python .\tools\smart_door_lock_algo\launcher.py
```

Windows EXE 打包与 `cup2_gui` 使用相同的 PyInstaller 目录模式。从仓库根目录执行：

```powershell
python -m pip install -r tools/smart_door_lock_algo/requirements.txt
.\tools\smart_door_lock_algo\package.ps1
```

产物为 `tools/smart_door_lock_algo/dist/Smart-Door-Lock-Workbench/Smart-Door-Lock-Workbench.exe`。
分发时复制或压缩整个 `Smart-Door-Lock-Workbench` 目录，包含 `_internal`，不能只发送 EXE。
包内包含 Python、Qt、串口和图像依赖，以及共享 CUP2 GUI 的离线语音资源。
打包无需开发板；连接测试需要设备 USB CDC。运行后可在左侧选择采集保存目录。

### 在 macOS 上用 Wine 打包 Windows x64 版本

在 Intel Mac 上安装 Wine Staging，从仓库根目录执行：

```bash
./tools/smart_door_lock_algo/package-wine.sh
```

脚本默认使用 `~/.wine-smart-door-lock-package`，复用其中的 `C:\sdl-qt673` 虚拟环境。首次创建环境时会下载并校验 Windows Python 3.12.10 x64 安装包。Wine 打包固定使用已在 Windows 实机验证的 PySide6 6.7.3，以避免旧包中 QtCore 与 ICU 的入口点不匹配。

如需指定 Wine 可执行文件或独立的构建环境，可设置 `WINE_BIN` 或 `WINEPREFIX`。将生成的 `tools/smart_door_lock_algo/dist/Smart-Door-Lock-Workbench-win64-wine-Qt6.7.3.zip` 完整解压到 Windows 的新目录后，双击其中的 EXE。

选择 USB CDC 端口后连接；连接不会启动相机。COM5 为烧录/日志口，当前 CDC 为 COM11。

连接后，“算法”页顶部的“设备算法版本”显示固件选用的人脸、掌静脉算法包完整版本，可选中复制。版本由设备只读接口提供，无需启动算法；旧固件未提供该能力时显示“固件未提供”，断开后清空。这里显示构建选用的包版本，不是运行时引擎 `GetVersion` 返回值。

- 预览：仅显示画面，不写磁盘。
- 摄像头角度：唯一旋转设置，表示摄像头顺时针安装角度，和引擎参数同值。选择即生效，画面及检测框逆时针旋回正立；相机原始采集和保存像素不变；离线图片上传按下述流程适配设备角度。
- 连续检测中修改会自动停启算法；注册/识别业务中暂时禁用。连接时读取设备值，设置后读回确认；断开重连保留，设备重启恢复固件默认值。旧固件禁用控件，无须手动换算或点击应用。
- 每次连接握手后优先读取设备当前摄像头角度，用于选择器、预览逆向旋转及录制参数，不主动写入本地默认值。读回失败仍可连接，但角度显示“未确认”、预览显示原图、录制角度记为 null；重连会重新读取。断开时清除旧设备角度。
- 采集：保存原始灰度 BMP、`events.jsonl`、`summary.json`。
- 启动算法：在预览/采集中查看连续逐帧结果，停止算法后仍可预览及调参。
- 仅启动算法也会启动摄像头输入但不显示或保存画面；上方状态栏显示算法结果帧率、结果数量和平均端到端耗时。COM5 日志在开启 profiling 的固件上输出 `[PIPE]` 行，可进一步查看采集、提交、AP 推理、回调和 CP 分发阶段耗时。

阶段耗时日志可导出后分析：

```powershell
python -m tools.smart_door_lock_algo.analyze_pipeline_log build/<run>/device.log --output build/<run>/pipeline-summary.json
```

摘要包含 `cp`（采集、提交、AP 往返、分发、总耗时）、`ap`（预处理、推理、通知）以及 `rotate` 各阶段的样本数、平均值、P50、P95 和最大值，单位为微秒。Face/Palm 请分别采集日志，避免合并统计。

开启 `CONFIG_BIOMETRIC_PIPELINE_PROFILE` 的人脸固件还会输出 `bio_begin`、`bio_frame` 和
`bio_end`，用于按一次识别会话分析前 10 帧的真实耗时和成功帧分布。`bio_frame` 的
`elapsed_us` 从识别命令被设备收到开始计算，不应把不同帧的 P95 直接相加：

```powershell
python -m tools.smart_door_lock_algo.analyze_recognition_sessions build/<run>/device.log --output build/<run>/recognition-summary.json
```

报告包含每个帧序号的帧间隔/累计耗时、`success_by_frame`、首次成功帧号和成功延迟分布。
对 `venusa_rd_evb` 的临时 270° 旋转测试，先用 COM5 完成烧录，再关闭烧录工具并重新打开
COM5 采集日志；CDC 端口作为测试命令参数传入。

旧预处理固件的 SHT 默认在 AP 上旋转 270°；新算法固件使用算法内部方向参数。`rotate.total_us` 为 setup、cache_before、dma、cache_after 之和；irq 和 wake 是 dma 的细分，不重复相加。旋转时间包含在 AP 的 `prep_us` 中。已有预览/采集时点击“启动算法”会保留画面；仅未开启预览时使用纯结果订阅。
- 摄像头注册 / 开始识别：无需预先启动算法，自动准备相机与算法，每个动作创建独立业务记录并保存到左侧目录。
- 图片注册：人脸与掌静脉均支持单张正立 PNG/JPEG/BMP/PGM。先读取设备当前摄像头角度，并按 EXIF 纠正源图方向；90°/270°按交换后的宽高居中裁剪缩放，再按设备角度顺时针旋转，最终生成设备原始宽高的灰度图。比如设备 90°，上位机先顺时针转 90°，引擎逆时针转回正立。
- 确认窗口展示实际上传图和使用的设备角度；取消不会启动注册或创建录制。确认后上传前再读角度，变化则中止并要求重新确认；读取失败或固件不支持查询时不上传、不猜测 0°。注册记录保存源文件、使用角度及预处理方式。人脸仍需通过活体检查，掌静脉不宣称支持活体。
- 人脸注册采用四方向引导，显示当前步骤、角度目标和本步剩余帧数；当前角度只使用配对的同帧结果。每阶段独立帧预算；识别由设备按同目标、同身份累计确认。与参考 GUI 一致，四方向按单轴阈值推进，不要求阶段之间先回正。
- 掌静脉使用有效采样数量、Top1 通过阈值、重复注册阈值，并要求 `Top1-Top2 > 0.10`；有效采样默认 12，Top1 通过阈值默认 0.65。原始检测索引不是身份 ID。确认身份允许 ID 0。
- 业务结束后停止算法、恢复业务开始前的摄像头开关状态，并保留完成结果。取消、正常超时、重复注册均有完整记录；通信和磁盘错误标为不完整。
- 识别结束提示显示耗时（两位小数，单位秒），从点击“开始识别”计时到 GUI 收到设备结束结果，包含启动准备与通信时间。
- MOSS 固件通过 HELLO capability bit 8 (`CAP_FACE_RECOG_BLOCK`) 暴露识别输出间隔参数。支持时，GUI 的“识别输出间隔（帧）”控件可读写 `PARAM_DOOR_RECOG_BLOCK_SIZE_THRES`（50013），默认 5，范围 1..2147483647；配置通过 `GET_CONFIG_EXT/SET_CONFIG_EXT` 的 44 字节报文保存。旧固件仍使用 40 字节配置报文，控件自动禁用。
- 新版人脸固件通过能力位 19 暴露七个级联活体/纸张检测参数，GUI 使用 72 字节 `GET_CONFIG_EXT2/SET_CONFIG_EXT2`（0x0125/0x0126）读写；不支持时隐藏这些控件并继续使用 40/44 字节接口。旧接口写入不覆盖已保存的新参数。
- 能力位 20 表示可通过 `SET_FACE_DETAILS`（0x0150）启用 156 字节逐帧结果；默认仍是 152 字节。GUI 显示并记录独立的纸张攻击标志，任意非零值都拒绝匹配和注册，不把“纸张攻击”改写成“非活体”。设备业务事件也携带独立原因，关闭逐帧结果订阅不影响拒绝。
- 未声明 `CAP_PALM` 的固件隐藏掌静脉选择、参数和版本，不发送掌静脉查询、启动、注册、删除命令。重连或能力刷新后恢复到人脸，不沿用旧设备的掌静脉选择；已有掌静脉模板不会因隐藏入口而自动删除。
- 注册库支持查询、删除和按算法清空。格式不兼容时不会自动擦除，初始化全部数据需要窗口中的明确确认。
- 预览模式仅改变布局；静音不影响彩色通知。

人脸算法参数使用原配置接口；掌静脉检测阈值为 `(0,1]`，上电默认 0.8，当前不持久化。业务参数随每次开始命令下发并记录，执行期间不能修改。

支持通用光照事件的新固件在人脸、掌静脉实时运行时均显示光照、分析耗时和调参模式。有手掌时显示手掌区域均值，无目标时显示全图判断；手动写寄存器后继续判断，开关开启时停止再启动算法恢复自动调参。掌静脉静态图片不触发摄像头调参。

“场景识别与自动调节”开关默认开启。关闭后设备继续识别并上报人脸、掌静脉或全图场景，但不会自动写摄像头寄存器；重新开启后继续从已知档位调节；手动接管或尚未应用档位时先重建 0 档。支持能力位 15 的固件中，该状态通过 `GET_IMAGE_TUNING (0x013B)` / `SET_IMAGE_TUNING (0x013C)` 与设备同步，设备重启后恢复默认开启。

```powershell
python -m unittest discover -s tools/smart_door_lock_algo/tests -v
python -m tools.smart_door_lock_algo.hardware_smoke --cdc-port COM11 --flash-port COM5 --log-port COM5 --output build/algo-smoke
python -m tools.smart_door_lock_algo.hardware_business_smoke --cdc-port COM11 --output build/business-smoke
python -m tools.smart_door_lock_algo.hardware_gui_smoke --cdc-port COM11 --output build/gui-smoke
```

`hardware_business_smoke` 可通过 `--palm-image <图片>` 验证掌静脉图片注册和重复检查，仅删除自己新建的模板，不初始化设备或清空已有库。
硬件脚本不自动烧录。烧录必须使用 `-C venusa`，并先确保固件与协议匹配。

首版摄像头寄存器自动验收目标为 `venusa_rd_evb`；烧录和日志串口固定为 `COM5`，USB CDC 调试端口单独通过 `--cdc-port` 传入。验收会读取 GC0328 芯片 ID `P0:0xF0`，读写亮度、对比度、锐度原始寄存器，并验证不支持格式和错误设备地址被拒绝：

```powershell
pwsh -NoProfile -File .\build.ps1 -S apps/smart-door-lock-algo-demo -B build/smart-door-lock-algo-demo-reg -DBOARD=venusa_rd_evb -DFACE_DEMO_RESOLUTION=320 -DBUILD_REMOTE=y -DPACK_IMAGES=y -DCOPY_BINARY=y
python -m tools.smart_door_lock_algo.hardware_smoke --cdc-port <CDC端口> --flash-port COM5 --output build/algo-register-smoke
```

验收期间会同时以 921600 波特率采集 `--log-port` 的设备日志到输出目录 `device.log`，并在 `report.json` 的 `log_capture` 中记录端口、文件、字节数和采集结果。

公共模块位于 `src/category/smart-door-lock/biometric`，直接使用 `biometric_registry_storage`，不依赖 `face_registry` / `palm_registry`。demo 启用 `CONFIG_SMART_DOOR_LOCK_BIOMETRIC_WORKFLOW`；完整产品通过同一开关选择新适配器与业务结果 UI，默认关闭。产品两种 CP 配置已构建，产品实板回归尚待完成。

上位机采用按已有字节读取和 Qt 事件通知，保留单帧 credit；测量方法和结果见 [GUI 等待优化](../../apps/smart-door-lock-algo-demo/docs/gui-wait-optimization.md)。

### 光照诊断与耗时对照

支持 HELLO bit 12 的 VenusA 固件会在 GUI 人脸结果区显示同帧光照标签及光照分析毫秒数。
录制时 `events.jsonl` 同时保留诊断事件。无有效脸部统计时显示 `—`，旧固件隐藏这两项。
该耗时来自 CP 微秒定时器，在关闭逐段串口日志的普通固件中也有效。

从仓库根目录执行以下命令。将端口和镜像路径换成实际设备与本轮烧录产物。
每轮 105 帧包含 5 帧预热，3 轮交替关闭/开启光照分析。
静态输入通过诊断专用接口保留图片，图片按本轮设备分辨率缩放，使用设备当前安装角。

```bash
python -m tools.smart_door_lock_algo.profile_pipeline \
  --cdc-port <CDC> --log-port <UART> --output build/scene-static-320 \
  --image <原始方向人脸图片.bmp> --compare-scene --rounds 3 --frames 105 --warmup 5 \
  --firmware build/scene-rd-320-profile/smart-door-lock-algo-demo-flash-all.bin

python -m tools.smart_door_lock_algo.profile_pipeline \
  --cdc-port <CDC> --log-port <UART> --output build/scene-live-320 \
  --compare-scene --rounds 3 --frames 105 --warmup 5

python -m tools.smart_door_lock_algo.profile_gui_pipeline \
  --cdc-port <CDC> --algorithm face --output build/scene-gui-320 \
  --compare-scene --rounds 3 --frames 105 --warmup 5
```

诊断构建使用 `CONFIG_BIOMETRIC_PIPELINE_PROFILE=y`，采集 AP 算法调用区间和 CP 分段日志。
普通构建设为 `n`，复测 GUI 帧率和光照耗时。320×240 与 640×480 分别烧录、握手和采样。
报告保存逐帧数据、有效/无效/缺失诊断数量、均值、P50（median）、P95、最大值和帧率，
并在传入 `--firmware` 时记录镜像 SHA-256。AP 算法区间包含当前人脸 pipeline 调用。
AP、CP 与主机时间各自计算，按帧关联。静态 SINGLE 与实时 CONTINUOUS 模式分别统计。

静态诊断与 GUI 联调可运行以下检查。它分别使用旧订阅掩码 3 和新掩码 7，验证原图、
结果和光照事件配对、计时字段为正、GUI 显示设备数值，并检查注册列表在测试前后一致。

```bash
python -m tools.smart_door_lock_algo.hardware_scene_smoke \
  --cdc-port <CDC> --log-port <UART> --image <原始方向人脸图片.bmp> \
  --output build/scene-gui-static
```

### 五档调节功能冒烟

共享模块与产品参数配置见[image_tuning](../../src/category/smart-door-lock/image_tuning/README.md)。
在 venusa_rd_evb 上烧录观察模式固件后运行：

```sh
PYTHONPATH=. tools/smart_door_lock_algo/.venv/bin/python -m tools.smart_door_lock_algo.hardware_image_tuning_smoke \
  --cdc-port <CDC> --log-port <UART> --output build/image-tuning-smoke
```

脚本验证未订阅时仍执行观察、手动写入同值暂停、新会话恢复、原寄存器与注册库不变，输出帧率和分析/决策耗时。带寄存器诊断的固件加 `--expect-register-smoke`；该诊断回放原值，不代表五档已标定。

当前 GC0328 demo 已启用等差五档表，功能冒烟命令添加 `--expect-automatic`。

支持运行期开关的固件可在重启后执行以下实机检查：

```sh
python -m tools.smart_door_lock_algo.hardware_tuning_switch_smoke \
  --cdc-port <CDC> --log-port <UART> --output build/tuning-switch-smoke
```

脚本使用摄像头实时输入，检查默认开启、运行中关闭、跨识别会话保持关闭、重新开启和手动接管恢复，并回读五档寄存器。测试会临时降低曝光和亮度以触发暗场景，结束后恢复这两项参数、开启自动调节并停止识别及摄像头；不修改注册库。实际掌静脉目标识别仍需配合手掌入镜验证。

光照区域显示人脸/无目标全图的均值和建议；“调参模式”一行区分自动写入、手动接管、只观察和故障。
手动写寄存器后判断应持续更新，自动写入暂停；开关开启时重新启动识别会话恢复自动应用。旧版固件没有能力位 13 时保留原人脸光照显示。

“手动曝光”页需要固件能力位 16。先打开预览，再点击“启用手动曝光”：设备关闭五档自动写入和传感器 AEC，冻结当前实际曝光。此页只提供帧率、`P0:03/04` 曝光行数和 `P0:70/71/72` 三项原始增益；AEC 目标亮度与增益上限仍在“摄像头调节”页，不在此页显示。曝光和增益可能在后续帧才锁存，滑杆拖动期间合并写入，松手补发最终值；串口忙时仅保留最新待写值。帧率按设备支持的档位选择，曝光行数按旧帧率／新帧率比例换算，最大行数随新帧率更新。点击“从设备读取”刷新实际曝光；退出手动曝光、停止预览或正常断开时尝试恢复进入前的增益、AEC 与五档开关状态。

### HC 4+4 内存诊断

支持 HELLO 能力位 `CAP_MEMORY_STATUS`（bit 17）的固件提供 `MEMORY_STATUS=0x014E`。空请求返回四个小端 uint32：CP PSRAM 堆空闲字节、最大连续空闲块、历史最低空闲字节、已分配字节（不含静态区）。使用 `struct.unpack('<4I', client.command(p.MEMORY_STATUS))` 读取；带参数的请求会被拒绝。查询不修改设备状态，可在 640 预览及算法运行中调用。

HC 固件借用主任务图像进行 USB 发送，发送结束后才允许复用缓冲。电脑暂停接收时，图像发送和主任务命令响应会等待 USB 超时；断开后重新连接会建立新的会话。640 静态图上传同样借用解析器存储，格式及尺寸校验沿用 CUP2 2.2。
