# LED Studio

<!-- File version: 0.3.69 -->

[English](README.md)

LED Studio 在 64 × 64 画板上绘制图案，向 EmoraOS Dev Kit 的 LED Module 发送 8 × 8 RGB 帧。Python 程序和网页共用同一个灯控实现。

## 获取源码

安装 Git 和 Python 3.11 或更新版本。需要运行 JavaScript 测试时，再安装 Node.js 20 或更新版本。

打开当前发行版提供的 LED Studio 源码目录。构建 EmoraOS Dev Kit Manager 安装包时，使用交付清单固定的 LED Studio 源码提交。LED Studio 0.3.66 采用已冻结的第 3 版坐标表，使用配套的 EmoraOS Dev Kit Manager Python SDK 0.4.3。

## 离线预览

```sh
python3 -m http.server 8080 --bind 127.0.0.1 --directory web/dist
```

打开[离线预览](http://127.0.0.1:8080/?preview=1)。移动鼠标或开启「自动绘制」，画板和 8 × 8 预览会显示动画。此入口无需 SDK、消息代理或 LED Module。按 Ctrl+C 停止服务。

## 安装实灯控制环境

在 EmoraOS Dev Kit Manager 中选择 LED Module，确认 USB 或无线控制路径就绪，然后应用 **25 或 50 Hz 全画面**。导出 **operator** 应用访问 JSON，将 `FINNOX_APP_ACCESS` 设为该文件路径，将 `FINNOX_LED_UID` 设为 LED Module 的完整 24 位十六进制 UID。将访问文件放在源码目录之外。

将 `EMORAOS_MANAGER_SDK_WHEEL` 设为配套 `emoraos_manager-0.4.3-py3-none-any.whl` 的完整路径。Python 分发名为 `emoraos-manager`，导入名为 `emoraos_manager`。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install "$EMORAOS_MANAGER_SDK_WHEEL" '.[test]'
python -c "from emoraos_manager import Client"
```

### 网页

在 EmoraOS Dev Kit Manager 的「示例程序」中打开 LED Studio。也可以在开发者源码目录运行下面的命令。

```sh
python launch.py --access "$FINNOX_APP_ACCESS" --uid "$FINNOX_LED_UID" --require-real --open-browser
```

启动器会打印本机网址。点击「开始输出」，用完后点「关灯」。按 Ctrl+C 结束启动器。`--route usb|wireless` 核对当前控制路径，`--web-port 0` 自动选空闲端口，`--runtime 10..86400` 可按秒限制测试时长。

开始前可以在画板上编辑和预览。旧链接与已保存的输出设置均打开画板。如果页面要求应用全画面，请在 EmoraOS Dev Kit Manager 中应用并等待读回，然后点击「开始输出」。

完成时点击「关灯」或关闭原控制页，释放该页的 writer。切换标签页或打开另一个 LED Studio 标签页时，控制权仍属于原页。连续八秒没有收到该页心跳时，LED Studio 会释放其 writer。浏览器限制后台计时器可能降低绘画输出速率。输出会等待画板完成新的绘制，并使用该帧原始生成时间。如果无线短时失联且原页仍在播放，EmoraOS Dev Kit Manager 确认原绑定、旧输出已停止和新设置已生效后，原页可恢复输出。等待期间点击「关灯」可取消。Manager 分别限制恢复连接、安全和设置核验以及重新开播的时间。若无法自动恢复，等到设置重新确认，再点击「开始输出」。

LED Module 列表显示硬件 UID 的前 8 个十六进制字符。有相同前缀时，每次延长两个字符。可在「诊断」查看并复制所选设备的完整 UID。

正对 LED Module 发光面，USB-C 和按键所在边朝下。画板和矩阵拾取使用 SDK 的同一灯面布局，轴向见画板提示，两轴均为 1–8。

在这个朝向下，(2,3) 是第 11 颗灯。本机电量环从 (5,8) 开始，为第 40 颗灯。(8,5) 是第 61 颗灯。

### 不打开网页，用 Python 控制

最短 SDK 示例使用 operator 文件和 LED Module 的完整 UID。示例从 `emoraos_manager` 导入 `Client`，按已生效的 25 或 50 Hz 发送约一秒的全画面，并检查原 STOP 回执。

```sh
python examples/sdk_frame.py "$FINNOX_APP_ACCESS" "$FINNOX_LED_UID"
python examples/sdk_frame.py "$FINNOX_APP_ACCESS" "$FINNOX_LED_UID" --point 2 3
```

单点示例用配套 SDK 的 `pixel_frame()` 将用户坐标打包成 192 字节 RGB888，再直接传给 `control.frame()`。

长期运行的 Python 界面可参考[可取消的播放示例](examples/sdk_frame_recovery.py)。在一个工作线程里运行 `play()`，用户按停止或关闭窗口时设置其停止事件。续租失败后，示例在原 STOP 确认且只读回查显示原控制范围空闲时，最多在同进程开启一次新流。关断待确认时，查看日志中的原操作编号。

viewer 文件用于发现和只读应用。SDK 入队计数表示 MQTT 提交，实际显示通过 LED Module 核对。SDK wheel 请用套件交付方提供的配套版本。 [开发者安装指南](https://developers.finnox.cn/docs/emoraos/install)

需要复用 LED Studio 的 Python 包装时，运行以下示例。

先在 EmoraOS Dev Kit Manager 应用所需的全画面帧率，再按当前路径运行其中一条命令。省略 `--route` 时使用服务报告的当前路径。

```sh
python examples/control_lamp.py --access "$FINNOX_APP_ACCESS" --uid "$FINNOX_LED_UID" --route usb
python examples/control_lamp.py --access "$FINNOX_APP_ACCESS" --uid "$FINNOX_LED_UID" --route wireless
```

脚本发送约一秒的低亮度琥珀色画面，打印排队帧数，然后释放 writer。观察 LED Module 或查看它的输出证据确认实际显示。

## Python API

从 `aibox_led.lighting` 导入 `open_lamp(access_file, uid, route=...)`。调用 `lamp.frame(rgb)` 时，按从左上角开始的逐行顺序提供 192 个 0–255 整数 RGB 通道值，发送前将亮度应用到像素。首个有效帧开启当前画面流。按 `lamp.period_us`（微秒）发送后续帧。`lamp.off()` 显式关灯。退出上下文会释放本会话的 writer 并关闭 SDK 连接。

需要控制权和回执时，使用 `aibox_led.lighting.FinnoxProducer`。从 `snapshot()` 读取所选实例、生效设置修订号和 `features.canvas`，以 `{"brightness": 128}`、当前实例和修订号启动。发送时使用返回的流 ID、递增序号、原 Unix 毫秒生成时刻和 RGB 通道值。SDK 帧有效期为 200 ms。保存启动返回的 writer ID，在 `stop()` 时作为 `expected_writer_id` 传入。

检查 `FinnoxError.code` 和可用的 `request_id`。写入结果未知时先按原号查询，再决定是否重试。

## 源码目录

| 路径 | 用途 |
| --- | --- |
| [`src/aibox_led/connection/`](src/aibox_led/connection/) | EmoraOS Dev Kit Manager Python SDK 连接、设备发现、状态读取与连接清理 |
| [`src/aibox_led/lighting/`](src/aibox_led/lighting/) | 共用的选灯、控制权、逐帧、关灯 |
| [`src/aibox_led/web/`](src/aibox_led/web/) 与 [`web/dist/`](web/dist/) | 本机 HTTP 适配与网页资源 |
| [`src/aibox_led/diagnostics/`](src/aibox_led/diagnostics/) | 长测客户端及证据写入 |
| [`examples/`](examples/) 和 [`tests/`](tests/) | LED Module 的命令行示例与 Python／Chromium 测试 |

## 检查画面送达

用 LED Module 的 UID 和对应的 `--route` 启动 LED Studio。只读预检使用 `--check`。帧率需与 EmoraOS Dev Kit Manager 中已生效的值一致。

```sh
aibox-led-soak --uid "$FINNOX_LED_UID" --route wireless --fps 25 --seconds 30 --out ./evidence/frame-25
```

50 Hz 使用 `--fps 50`。30 分钟采样使用 `--seconds 1800`。

无线全画面长测中，一次周期 STATUS 的两次读取均明确返回未发送的 BUSY 时，记作一次缺样，一秒内补采。连续两次缺样，或发现保护、身份及路径异常，立即结束并走常规关灯和释放控制权流程。出现 STATUS 缺样的场次仍标为证据不完整。

压缩后的画面状态可能省略控制字段。长测工具会按同一个 LED Module 和画面流只读复核一次。证据仍缺时报告 `EVIDENCE_INCOMPLETE`，用原 writer 收尾。读到控制持有人、画面流或输出状态明确变更时报告 `OUTPUT_INTERRUPTED`。网页源序号、SDK 入队回执和电气输出计数各自记录。

原生 RF 路径的长测分别记录原号关灯、释放控制权和矩阵电源证据。STATUS 无法确认矩阵电源轨。

### 桌面打包

EmoraOS Dev Kit Manager 从交付清单记录的带版本号 `aibox_led_studio-*.whl` 提取 LED Studio。wheel 包含入口 `share/aibox-led-studio/launch.py`、网页资源和 `aibox-led-soak` 命令。

## 测试与构建

```sh
node --test web/tests/protocol.test.mjs
python -m playwright install chromium
python -m pytest
python tools/check_file_versions.py
python -m pip install build
python -m build
aibox-led-soak --help
```

仓库测试使用模拟的 LED Module、本地服务和可控时钟，覆盖离线预览、页面操作、启动时限、兼容导入和资源定位。另用 Finnox 软件夹具可验证 SDK 连接、逐帧提交、写入者清理。真实 USB／无线链路、实际出光和性能需要实板测试。

## Manager 示例程序发行

从稳定标签构建 wheel，再使用发行方的 Ed25519 密钥生成两个平台的 Manager 更新包。

```sh
python tools/build_demo_release.py dist/aibox_led_studio-0.3.69-py3-none-any.whl demo-release --signing-key "$LED_STUDIO_DEMO_KEY"
```

两个 `.emoraos-demo.zip`、`demo-release.json` 和 `demo-release.ed25519` 随同版本发行。离线导入时，在 Manager 中选择本平台的离线 ZIP。Manager 使用随包 Python 和 SDK 0.4.3，经正常启动器和 operator 权限校验打开 LED Studio。发行方保管私钥，向 Manager 提供发行公钥。

## 文件版本

[`file_versions.json`](file_versions.json) 记录每个 Git 跟踪文件最近一次实质改动所属的发布或独立修订，清单自身也在其中。可注释文件在文件顶部使用对应的 `File version:` 标记。JSON、许可证及第三方声明只使用清单标注。发布其他文件时，保留未变文件原版本。独立修订可使用 `0.3.34-doc.1` 这样的后缀。

文件有实质修改时，同步更新清单和适用的文件内版本。增删文件时同步增删清单路径，清单变更也更新它自己的版本。先暂存涉及的路径，再运行 `python tools/check_file_versions.py`，它会对照 `git ls-files` 并核对文件内标记。用 `git log --follow -- <path>` 可追查文件历史。

## 常见问题

| 现象 | 检查项 |
| --- | --- |
| 无法打开离线预览 | 从工作区提供 `web/dist` 静态文件，使用带 `?preview=1` 的网址。 |
| SDK 安装失败 | 检查 `emoraos_manager-*.whl` 文件名是否带版本、版本是否在支持范围，以及当前虚拟环境。 |
| 未检测到可用的 2.4G 接收机 | 重新连接 2.4G 接收机，或在 EmoraOS Dev Kit Manager 切换为有线模式，并用 USB 数据线连接 LED Module。控制路径就绪后，LED Studio 会清除提示。设置核验后，点击「开始输出」。 |
| 找不到 LED Module 或驱动设置未生效 | 在 EmoraOS Dev Kit Manager 中检查完整 UID、operator 权限、当前 USB／无线路径、设置是否已应用。 |
| 提示忙、实例过期或结果未知 | 读取当前写入者与实例。结果未知时核对原回执，等当前路径和设置就绪后再手动开始。 |

Finnox 的摘要未包含所选 LED Module 的控制能力时，LED Studio 保留当前选择并重新读取当前状态。控制适配器和生效设置均确认后，才能开始输出。

LED Studio 根据 Finnox 的当前设备状态显示所选 LED Module 使用的 2.4G 接收机和控制路径。2.4G 接收机就绪后，LED Module 的控制路径和输出设置仍可能在核验中。

[MIT 许可证](LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md) · [Google 发布准备指南](https://opensource.google/documentation/reference/releasing/preparing) · [Google Python 风格指南](https://google.github.io/styleguide/pyguide.html)

### 返回覆盖与 USB 重连

无线私链真正中断时，灯板关闭矩阵。连续失联满 10 秒后，支持该策略的固件才显示白色呼吸环。计时从灯板判定失联开始。页面仍可预览，本地白圈、供电与保护状态均由灯板决定。USB 重新枚举单独处理。

保持原页面打开并处于播放状态。返回后，Manager 核对同一盏灯和启动代、当前路径、旧输出独立关断、温控许可、控制权和本次设置。无线还核对接收机、成员槽、绑定代和新预约；USB 核对同一台灯的新 USB 连接。取得新控制权后，Studio 才发送新流中新生成的画面。关灯、关页、换目标或其它控制者接手后需重新点「开始输出」。设备重启后应等待当前状态与设置核实，再手动开始。
