# SNF2 采集和离线解析

SNF2 是地面站通过 USB 交给电脑的记录格式，包含 UWB 报文、序号和设备统计。使用 `capture.py`、`raw.snf` 的同学可以并排保留原脚本和 [capture_snf2.py](../sniffer_storage/capture_snf2.py)。旧版 18 B 数据流另见[旧采集工具](../sniffer_storage/README.md)。

| 任务 | 路径 |
| --- | --- |
| 连接 SNF2 中继采集 | 第 1、2、4 节 |
| 已有 `raw.snf`，只做离线复盘 | 第 1、3、4 节，不需要 USB、PyUSB 或虚拟环境 |
| 更新应用或二级 Boot | 先退出采集，再按[地面站 OTA 指南](fleet.md)操作 |

## 1. 打开终端

在 VS Code 点 **文件 → 打开文件夹**，选 `Sniffer-ground-station` 根目录。点 **终端 → 新建终端**，以下命令用同一个 macOS zsh 终端执行。第一次获取工程看[地面站指南第 1 节](fleet.md#1-准备地面站)。若已在 `sniffer_storage` 则跳过 `cd`。

```zsh
cd sniffer_storage
python3 -B capture_snf2.py --help
```

## 2. 连接中继采集

确认使用支持 SNF2 的中继，例如 [crazyflie-firmware-forwarder 的 adhocuwb 分支](https://github.com/SEU-NetSI/crazyflie-firmware-forwarder/tree/adhocuwb) 对应固件。关闭占用该 USB 接口的程序。只接一台最容易核对。采集不会发出无线升级命令。

首次准备 Python 环境，系统缺少 libusb 时先执行 `brew install libusb`。若已有可用的 `.venv`，无需重复创建。安装了 VS Code Python 扩展的同学也可在 `⌘⇧P` 中选 `Python: Select Interpreter`，指向本工程 `sniffer_storage/.venv/bin/python`。下面命令已显式指定解释器，无需激活环境。

```zsh
python3 -m venv .venv &&
.venv/bin/python -m pip install pyusb &&
.venv/bin/python -c 'from usb.backend import libusb1; assert libusb1.get_backend() is not None; print("libusb OK")'
```

每轮运行整个命令块，它会新建输出目录。下面采 60 秒，五分钟改成 `--duration 300`。`--raw-first` 在 USB 采集期间保存原始字节，释放设备后再解析，适合密集收包。要提前停止按 **Ctrl+C**，等文件写完再断开 USB。

```zsh
base=$(mktemp -d "$HOME/DeckCapture.XXXXXXXX") &&
run="$base/run" &&
printf '本次记录在 %s\n' "$run" &&
.venv/bin/python -B capture_snf2.py --raw-first --duration 60 --no-plots --output "$run"
```

`--output` 要求目录尚不存在。若连接多台，可用 `--device-index` 指定从 0 开始的 PyUSB 枚举序号。这个序号不是 OTA 的 `BUS:ADDRESS`。采集结束后直接到第 4 节。

## 3. 离线复盘

在 Finder 选中原来的 `raw.snf`，按 `⌥⌘C` 复制路径。运行下行后，粘贴文件绝对路径，回车。无需引号。

```zsh
read -r 'raw?raw.snf 的绝对路径 > '
```

以下命令只读原文件，重新生成一套数据，最后检查两份原始流是否相同。

```zsh
test -f "$raw" &&
base=$(mktemp -d "$HOME/DeckReplay.XXXXXXXX") &&
run="$base/replay" &&
printf '复盘结果在 %s\n' "$run" &&
python3 -B capture_snf2.py --input "$raw" --output "$run" --no-plots --no-network-report &&
cmp "$raw" "$run/raw.snf" && echo RAW_OK
```

## 4. 查看结果

在第 2 或 3 节的同一个终端执行。若此前关过终端，先把 `run` 设为当时打印的结果目录绝对路径。`RAW_OK` 仅表示保存的字节一致，仍要检查帧数和传输质量。

```zsh
python3 - "$run/summary.json" <<'PY'
import json, sys
from pathlib import Path
s = json.loads(Path(sys.argv[1]).read_text())
b = s["frame_budget"]
print("地址数", len(s["sender_ids"]), "帧数", s["frames"], "最大帧长含 FCS", b["max_bytes_with_fcs"])
print("回执数量分布", b["receipt_counts"])
print("超过 256 B 的地址", {k: v for k, v in b["by_sender"].items() if v["over_256"]})
for k in ("connection_error", "transport_crc_errors", "capture_sequence_gaps",
          "pending_stream_bytes", "device_counter_reset", "device_counter_deltas"):
    print(k, s[k])
PY
```

| 文件 | 用途 |
| --- | --- |
| `raw.snf` | 原始字节流，可能含未收完的末帧，优先保留 |
| `frames.jsonl` | 每帧的 `raw_hex`、解析结果和 SRv2 的 `srv2_receipts` 等字段 |
| `stats.jsonl` | 中继上报的设备统计 |
| `receipts.csv` | 保留原 DSR 回执列。SRv2 回执看 `frames.jsonl` |
| `summary.json` | 地址、帧长、回执数、连接错误、传输缺口和设备计数 |

- 若 `frames` 为 0，先确认文件和中继格式。若 `connection_error` 有内容、CRC 错误或序号缺口明显，先排查 USB 和采集队列。设备计数重置时分段分析。`pending_stream_bytes` 表示未拼成完整记录的尾部字节。
- `frame_budget` 在抓到的长度上加 2 B FCS。出现超过 256 B 的包时，升级前核对旧版 Boot 长帧兼容性。采集到的地址数、回执数、序号缺口都不能直接换算成实际机数、板上有效新距离或纯空口丢包率。
- 私有分析脚本 `network_report.py` 可保留在 `capture_snf2.py` 同目录，提供返回字典的 `report(output_directory)`。只使用信任的脚本。`--no-network-report` 关闭该模块，`--no-plots` 关闭内置绘图。缺少私人模块也可生成上面五项。不要提交抓包、虚拟环境或未公开的分析脚本。
