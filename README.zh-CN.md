# LED Studio

[English](README.md)

在 64 × 64 画板上绘制彗星，也可以选择由灯板播放的灯效。8 × 8 预览采用固定的展示亮度。实灯输出使用 Finnox 设备管理的生效设置。

## 离线预览

在仓库根目录运行：

```sh
python3 -m http.server 8080 --bind 127.0.0.1 --directory web/dist
```

打开[离线预览](http://127.0.0.1:8080/?preview=1)，移动指针或启用「自动绘制」。离线预览无需 SDK、Broker 或硬件。

## 控制灯板

使用 Python 3.11 或更新版本。从你的 Finnox 设备管理发行包取得 Finnox Python SDK wheel。如果文件名只有 `finnox_sdk.whl`，请使用该 SDK 发行版对应的版本化文件名。例如 SDK 0.2.18 使用 `finnox_sdk-0.2.18-py3-none-any.whl`。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install /path/to/finnox_sdk-0.2.18-py3-none-any.whl '.[test]'
```

1. 在 Finnox 设备管理发现灯板，应用输出模式和速率。导出 operator 应用的连接文件，并保存在仓库以外。
2. 运行 `python launch.py --access /path/to/app-access.json --open-browser`。
3. 按完整硬件标识选择灯板，点击「开始输出」。结束时点击「关灯」。

可选启动参数包括 `--uid`（完整 24 位十六进制标识）、`--route usb|wireless`（要求当前路径匹配）和 `--web-port`。启动器会持续运行，直到主动停止。需要限时测试时，可使用 `--runtime` 指定 10 到 86400 秒。仅在使用 Finnox 软件仿真设备时指定 `--allow-fixture`。完整参数见 `python launch.py --help`。

| 模式 | 控件 |
| --- | --- |
| 逐帧画面 | 彗星画板、尾迹与色彩周期、0 至 255 的实灯亮度 |
| 灯板灯效 | 已支持的灯效、颜色、周期、方向和亮度。支持暗闪的灯板会显示「两次暗闪」。 |

展开「诊断」查看驱动设置和画面计数。驱动提交、灯板接纳、已确认电气输出各自计数。灯板重连后，等新连接的设置生效，再手动开始输出。

## 开发与测试

浏览器代码在 `web/dist/`，本机服务和生产者在 `web_server.py` 与 `src/aibox_led/`。浏览器通过 HTTP 访问本机生产者，生产者通过 Finnox SDK 使用 MQTT 和设备操作。

```sh
node --test web/tests/protocol.test.mjs
python -m playwright install chromium
python -m pytest
python -m pip install build
python -m build
```

测试使用合成灯板状态和回环 HTTP。安装后的 wheel 保留 `share/aibox-led-studio/launch.py` 入口和 `aibox-led-soak` 命令。

[MIT 许可证](LICENSE) · [第三方许可说明](THIRD_PARTY_NOTICES.md)
