# SNF2 采集和 Deck 维护

> 免逐机按键的二级 Boot 升级请看[团队地面站步骤](fleet.md)。原来的类型 2 仍需维护按键。

本页适用于已有团队 SNF2 中继，或由 `crazyflie-firmware-forwarder/adhocuwb` 及其固定的 `AdHocUWB/master` 提交构建的中继。电脑工具在本仓库的 `sniffer_storage` 目录。保留原来的 `capture.py` 和私人分析模块、新建目录保存每次测试。请勿在有本地改动的文件夹中强制覆盖。

## 1. 只采集或离线解析

macOS 先安装 Python 3 和 libusb。离线无绘图模式只用 Python 标准库。下面从仓库根目录运行。Windows 也可用已有的 PyUSB 环境。

```sh
cd sniffer_storage
python3 -m venv .venv
.venv/bin/python -m pip install pyusb
mkdir -p captures
.venv/bin/python capture_snf2.py --raw-first --duration 60 --no-plots --output captures/run01
```

`--raw-first` 采集期间保存 USB 字节，释放设备后再解析。高密度采集建议开启。输出目录需为新目录。多个中继接在同一电脑时，用 `--device-index 0` 等选择 PyUSB 枚举顺序。建议只接一台。Ctrl+C 后等软件完成保存再拔 USB。采集请求不会发送无线命令。

已有 `raw.snf` 可以单独复盘，以下命令不打开 USB，无须连接地面站。

```sh
python3 -B capture_snf2.py --input captures/run01/raw.snf --output captures/replay01 --no-plots --no-network-report
```

| 文件 | 含义 |
| --- | --- |
| `raw.snf` | SNF2 原始字节流，包括可能不完整的末帧 |
| `frames.jsonl` | 逐帧结果，含完整 `raw_hex`。DSR 和 SRv2 的历史及回执分别保留 |
| `stats.jsonl` | 中继设备计数器原始记录 |
| `receipts.csv` | 保持原 DSR 列定义。SRv2 的回执看 `frames.jsonl` 中的 `srv2_receipts` |
| `summary.json` | 采集错误、序号缺口、发射地址、帧长及回执分布、可选网络分析 |

私有 `network_report.py` 可继续放在 `capture_snf2.py` 旁边，由 `report(output_directory)` 读取已有输出。没有此文件也能保存上述五项。`--no-network-report` 会跳过它。`--no-plots` 只关内置图。不要提交自己的抓包、密钥或未公开的报告模块。

读取统计时，先检查 `connection_error`、`transport_crc_errors`、`capture_sequence_gaps`、`pending_stream_bytes` 和 `device_counter_deltas`。设备重启或计数回绕后请分段看。序号缺口还会受 USB、队列、启停和接收盲区影响，无法直接推导空口丢包率或有效新距离。

```sh
python3 - captures/run01/summary.json <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
b=s['frame_budget']
print('地址数',len(s['sender_ids']),'帧数',s['frames'],'最大帧长含 FCS',b['max_bytes_with_fcs'])
print('回执数量分布',b['receipt_counts'])
print('超过 256 B 的空口地址', {k:v for k,v in b['by_sender'].items() if v['over_256']})
PY
```

`frame_budget` 使用抓到的 UWB 字节数加 2 B FCS。报告仅覆盖被采集到的帧。未知 Boot 的旧机在等待更新时可能受其他节点的长帧影响。出现超过 256 B 的包时先排查混版、接入地址和升级准备情况。即使没有超长帧也不能凭此证明 Boot 版本或所有节点都在线。

## 2. 检查电脑端工具

macOS 可用 `brew install libusb pkg-config`。先停止采集，关闭占用 USB 的程序。以下从 `sniffer_storage` 运行。最后一条命令只枚举中继。

```sh
make ground_admin ground_ota test
./ground_ota --self-test
./ground_admin --command ota --dry-run
./ground_ota --list-devices
```

采集与控制共用一个 USB 接口。控制程序先请求结束原始采集并清空存留的 IN 数据。USB 接口被占用、停止请求失败或仍持续有输入时，检查录制进程、中继版本和供电。勿直接忽略本地发射回执。`--device` 指定电脑上的中继，无法限制无线覆盖范围。`AC C0 00 01` 只表示中继完成一次发射。

## 3. 应用更新与二级 Boot 更新

应用更新继续用类型 1，链接地址 `0x08040000`。可先用 `./ground_ota --image-type firmware --file /path/to/app.bin --dry-run` 检查。详见[管理命令](ground_admin_macos_port.md)和[分片广播](ground_ota_macos_port.md)。类型 3 团队二级 Boot 使用 [fleet_ota.py](fleet.md) 自动发起接收请求，无需手动再发。下面的按键流程仅适用于类型 2。

**试验性的二级 Boot**　先在一块可有线恢复的隔离样板上验证。每台设备首次必须通过 ST-Link 安装带团队公钥的 Recovery，确认 `0x08020000` 扇区可用，保留应用和备份。公钥应从可信渠道取得。临时试验私钥、裸 Boot BIN、飞控和中继固件均不得用作无线升级包。

下面假设三个仓库平级，团队提供版本 1 的签名包和公钥。此处只做离线检查。

```sh
BOOT=../../adhoc-deck-bootloader
PKG=/path/to/stage1-r1.pkg
PUB=/path/to/team-public.pem
python3 -B "$BOOT/Tools/stage1.py" verify "$PKG" --public "$PUB"
./ground_ota --image-type bootloader --file "$PKG" --dry-run
```

`--dry-run` 检查目标、长度、版本和分片。它不验签。上一条 `verify` 与 Deck 端验签都需要通过。

**以下会真实广播**　只用于专门授权的隔离台架，保持供电、禁止起飞、确认覆盖内只有目标实验板，且有可用 ST-Link 和备份。依 Boot 仓库说明，用 Deck 本机 PC14 按键在复位时进入维护，确认出现 `Maintenance active`。在 60 秒内开始，按枚举结果和实际签名版本修改 USB 地址与版本号。下例的 `1:7` 是示意。未完成单板验收不做机群升级。

```sh
./ground_ota --device 1:7 --image-type bootloader --file "$PKG" --confirm-stage1 1
```

核对提示中的包名、大小、版本和类型后才能手动确认。禁止 `--yes` 和 `--no-local-ack`。安装是否成功以板上日志、重启、应用通信和扇区回读为准。用 ST-Link 导出 `0x08020000` 起的 128 KiB 到 `slot1.bin`，再离线核对。

```sh
python3 -B "$BOOT/Tools/stage1.py" verify "$PKG" --public "$PUB" --slot slot1.bin
```

若维护未成功，先确认 Recovery 和原应用能否启动，必要时用有线备份恢复。这个流程没有远端逐机安装应答，不能将地面站发送完成数当作升级成功的机数。
