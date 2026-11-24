# LED Studio

<!-- File version: 0.3.36 -->

[English](README.md)

LED Studio 在 64 × 64 画板上绘制图案，向 Finnox 灯板发送 8 × 8 RGB 帧，也可以在灯板上运行灯效。Python 程序和网页共用同一个灯控实现。

## 获取源码

安装 Git 和 Python 3.11 或更新版本。需要运行 JavaScript 测试时，再安装 Node.js 20 或更新版本。

```sh
git clone git@github.com:emoraos/devkit-example-led-studio.git
cd devkit-example-led-studio
```

## 离线预览

```sh
python3 -m http.server 8080 --bind 127.0.0.1 --directory web/dist
```

打开[离线预览](http://127.0.0.1:8080/?preview=1)。移动鼠标或开启「演示自动轨迹」，画板和 8 × 8 预览会显示动画。此入口无需 SDK、消息代理或灯板。按 Ctrl+C 停止服务。

## 安装实灯控制环境

在 Finnox 设备管理中发现灯板，确认有可用的 USB 或无线控制路径。从开发者包取得公开 Finnox SDK wheel，将 `FINNOX_SDK_WHEEL` 设为其完整路径。若桌面包中的文件名为 `finnox_sdk.whl`，先使用该 SDK 发布时的带版本文件名，例如 `finnox_sdk-0.2.18-py3-none-any.whl`。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install "$FINNOX_SDK_WHEEL" '.[test]'
```

SDK 支持范围为 `>=0.2.14,<0.3`。在 Finnox 设备管理中应用所需输出模式和频率，导出 **operator** 应用访问 JSON。把 `FINNOX_APP_ACCESS` 设为该文件路径，将 `FINNOX_LED_UID` 设为灯板完整的 24 位十六进制 UID。访问文件放在源码目录之外。

### 网页

```sh
python launch.py --access "$FINNOX_APP_ACCESS" --uid "$FINNOX_LED_UID" --require-real --open-browser
```

启动器会打印本机网址。点击「开始输出」，用完后点「关灯」。按 Ctrl+C 结束启动器。`--route usb|wireless` 核对当前控制路径，`--web-port 0` 自动选空闲端口，`--runtime 10..86400` 可按秒限制测试时长。

「开始」会提交表单中的最新模板参数。开始前的编辑仅更新预览，播放中的编辑沿用已有控制权。诊断区的「首条模板回执」会保留开始时的原始回执。关闭标签页会请求释放该页的控制权。如果释放请求未送达，Studio 在连续八秒未收到页面心跳后回收控制权。

### Python 直接控灯

先在 Finnox 设备管理中应用「灯板灯效」和适用频率。运行下面的代码，灯板会以低亮度显示琥珀色约一秒，然后关灯。

```python
from os import environ
from time import sleep
from aibox_led.lighting import open_lamp

with open_lamp(environ["FINNOX_APP_ACCESS"], environ["FINNOX_LED_UID"]) as lamp:
    lamp.solid("#ff6400", brightness=24)
    sleep(1)
```

也可以直接运行示例脚本。第一条命令前在设备管理中应用「逐帧画面」，第二条命令前应用「灯板灯效」。

```sh
python examples/control_lamp.py --access "$FINNOX_APP_ACCESS" --uid "$FINNOX_LED_UID" --mode frame
```

逐帧示例会提交一秒的低亮度琥珀色画面。在 25 Hz 下通常打印 `Frames queued: 25/25` 和 `Stop returned.`。

```sh
python examples/control_lamp.py --access "$FINNOX_APP_ACCESS" --uid "$FINNOX_LED_UID" --mode effect
```

这次会打印 `Effect submitted: solid` 和 `Stop returned.`。终端显示接口结果。实际显示以灯板或设备输出证据为准。脚本退出时释放当前写入者并关闭 SDK 连接。`--allow-fixture` 用于明确选用的 Finnox 软件夹具。

## Python 接口

常用操作通过 `aibox_led.lighting` 的 `open_lamp(access_file, uid)` 完成，跟随驱动当前模式和频率。灯效模式调用 `lamp.solid(color, brightness=24)`，逐帧模式调用 `lamp.frame(rgb)`。逐帧返回入队回执，连续发帧按 `lamp.period_us` 给出的微秒间隔发送。可在退出 `with` 前用 `lamp.off()` 提前关灯。出现异常离开 `with` 时也会清理控制权和连接。

需显式管理实例和写入者时，从 `aibox_led.connection` 导入 `FinnoxClient`、`FinnoxError`，从 `aibox_led.lighting` 导入 `FinnoxProducer`。导入时不会启动服务或连接。原有的 `aibox_led.finnox_client`、`aibox_led.finnox_producer`、`aibox_led.soak` 和 `aibox_led.soak_evidence` 导入路径仍可用。

| 调用 | 约定 |
| --- | --- |
| `FinnoxClient(access_file)` 和 `catalog()` | 用 operator 访问文件通过 SDK 连接，目录返回 LED 执行器条目。 |
| `FinnoxProducer(client, uid=...)` 和 `snapshot()` | 按硬件 UID 选灯板，读取当前实例、已生效驱动设置、路径和写入者。明确控制实灯时设 `require_real=True`。 |
| `start(settings, instance_id, settings_revision=...)` | 取得当前写入者。使用最近一次快照的实例及字符串修订号。亮度为 0–255 整数。灯效还需要受支持的名称、两组 RGB 列表（各含 3 个 0–255 整数）、以毫秒计的周期和过渡、方向 `1` 或 `-1`、形态 `1..16` 和布尔值 `keep_phase`。范围受设备能力限制。`update(...)` 在当前写入者下更新画面或灯效。 |
| `frame(body)` | 传入当前实例和流 ID、递增序号、Unix 毫秒生成时刻，以及从逻辑左上角逐行排列的 192 个 0–255 RGB 整数。把帧亮度缩放一次后送入，按 `effective.period_us` 给出的微秒间隔发送。回执给出入队结果和跳过原因，SDK 帧时限为 200 毫秒。 |
| `stop(instance_id, expected_writer_id=...)` 后 `close()` | 请求关灯并查看快照中可用的释放证据。保留 `start` 返回的写入者 ID。`close()` 结束续租，尝试释放未结束的控制，并关闭连接。若构造控制器失败，直接关连接。 |

处理 `FinnoxError` 时查看 `code` 和可用的 `request_id`。结果未知时先查询原请求证据，再决定是否发起新操作。重连后读取新实例和当前设置，再重新开始。输出模式和频率在 Finnox 设备管理中修改。

## 源码目录

| 路径 | 用途 |
| --- | --- |
| [`src/aibox_led/connection/`](src/aibox_led/connection/) | Finnox SDK 连接、设备发现、状态读取与连接清理 |
| [`src/aibox_led/lighting/`](src/aibox_led/lighting/) | 共用的选灯、控制权、逐帧、灯效、关灯 |
| [`src/aibox_led/web/`](src/aibox_led/web/) 与 [`web/dist/`](web/dist/) | 本机 HTTP 适配与网页资源 |
| [`src/aibox_led/diagnostics/`](src/aibox_led/diagnostics/) | 长测客户端及证据写入 |
| [`examples/`](examples/) 和 [`tests/`](tests/) | 无网页的灯控示例与 Python／Chromium 测试 |

wheel 保留 Finnox 桌面入口 `share/aibox-led-studio/launch.py` 及其相邻资源，也保留 `aibox-led-soak` 命令。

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

仓库测试使用模拟灯板、本地服务和可控时钟，覆盖离线预览、页面操作、启动时限、兼容导入和资源定位。另用 Finnox 软件夹具可验证 SDK 连接、逐帧和模板提交、写入者清理。真实 USB／无线链路、实际出光和性能需要实板测试。

## 文件版本

[`file_versions.json`](file_versions.json) 记录每个 Git 跟踪文件最近一次实质改动所属的发布或独立修订，清单自身也在其中。可注释文件在文件顶部使用对应的 `File version:` 标记。JSON、许可证及第三方声明只使用清单标注。发布其他文件时，保留未变文件原版本。独立修订可使用 `0.3.34-doc.1` 这样的后缀。

文件有实质修改时，同步更新清单和适用的文件内版本。增删文件时同步增删清单路径，清单变更也更新它自己的版本。先暂存涉及的路径，再运行 `python tools/check_file_versions.py`，它会对照 `git ls-files` 并核对文件内标记。用 `git log --follow -- <path>` 可追查文件历史。

## 常见问题

| 现象 | 检查项 |
| --- | --- |
| 无法打开离线预览 | 从工作区提供 `web/dist` 静态文件，使用带 `?preview=1` 的网址。 |
| SDK 安装失败 | 检查 SDK 文件名是否带版本、版本是否在支持范围、当前是否使用正确的虚拟环境。 |
| 找不到灯板或驱动设置未生效 | 在设备管理中检查完整 UID、operator 权限、当前 USB／无线路径、设置是否已应用。 |
| 提示忙、实例过期或结果未知 | 读取当前写入者与实例。结果未知时核对原回执，等当前路径和设置就绪后再手动开始。 |

[MIT 许可证](LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md) · [Google 发布准备指南](https://opensource.google/documentation/reference/releasing/preparing) · [Google Python 风格指南](https://google.github.io/styleguide/pyguide.html)
