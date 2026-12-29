# Sniffer 电脑端工具

- 读取 `raw.snf` 或使用旧 `capture.py` 的同学，按 [SNF2 采集与离线解析](../Docs/snf2_boot.md)使用 `capture_snf2.py`。可保留原来的分析脚本。
- 广播团队 `.fleet` 或应用 `.bin`，按[地面站操作手册](../Docs/fleet.md)逐步执行。旧中继参数见[下方说明](#旧版-utxd-地面站的-ota-确认)。现场无需私钥。
- 下文的 `sniffer_storage` 采集程序只解析旧版 18 B 元数据流。USB 中继固件决定采集格式，扩展名不能转换格式。

`sniffer_storage` captures the firmware's raw Sniffer byte stream without changing its wire or file format:

```text
[18-byte little-endian meta][msgLength-byte payload]
```

The actual transport in this repository is a vendor-specific **libusb bulk interface**, not a serial port. The defaults are VID:PID `0483:5740`, interface `0`, Bulk IN endpoint `0x81`. Consequently `/dev/cu.*`, `termios`, and baud rates do not apply.

## Build on macOS

Install libusb if needed:

```bash
brew install libusb pkg-config
```

Then build and test:

```bash
cd sniffer_storage
make clean
make
make test
```

The macOS Makefile uses `pkg-config` first and enables `-std=c11 -Wall -Wextra -Wpedantic`.

## 旧版 UTXD 地面站的 OTA 确认

仅在确定地面站使用支持 UTXD v1 诊断和 CRTP link echo 的实验室批量 USB 固件时，加上 `--legacy-usb`。SNF2 继续用原命令。只看到相同的 USB 型号无法区分这两种固件。

适用现象是飞机已进入升级等待，电脑却只读到先前的测距尾片，随后报本地 TX ACK 超时。兼容模式会先核对诊断页，再用带标记的 USB 本机回显隔开历史数据。每次完整下行后，若等待时间达到 6、40、200 ms，工具各最多补发一次 USB 本机回显。回显不会触发额外的 OTA 广播。工具只接受独立的四字节 `AC C0 00 01`，整体等待上限仍为 1500 ms。该确认只证明地面站本地发射完成，安装结果需在各 Deck 上核对。

先退出抓包、cfclient 和占用该 USB 接口的程序。若上次 USB 下行写到一半中断，旧中继可能还在等剩余载荷。**先给地面站断开 USB 和自身电池，再正常上电**，重新查询 USB 地址。不要用回显或下一条命令补齐旧载荷。

按[连接地面站](../Docs/fleet.md#连接地面站)设置 `usb=(--legacy-usb)`。该变量只对当前 zsh 终端有效。`fleet_ota.py` 会把这个选项交给两个发送工具，无需修改包或重复发送入口。切回 SNF2 时恢复 `usb=()`。

## Automatic USB device selection

When exactly one matching UWB USB device is connected, capture can start without
listing or entering its changing bus/address:

```bash
./sniffer_storage --output capture.bin
```

Automatic selection is intentionally refused when multiple matching devices are
connected. In that case, discover and select the exact device as follows.

## Discover the exact USB device

This lists only devices matching the selected VID/PID and reports interface endpoint descriptors; it does not claim an interface or send data:

```bash
./sniffer_storage --list-devices
```

If multiple matching devices exist, select the printed bus/address explicitly:

```bash
./sniffer_storage --device 1:7 --output capture.bin
```

Bus/address values can change after reconnecting the device, so list again before use.

## Capture

```bash
./sniffer_storage \
  --output capture.bin \
  --max-payload 4096
```

For a short hardware check, stop after a known number of valid records:

```bash
./sniffer_storage --output smoke.bin --max-records 10
```

By default, every complete meta is printed immediately in the same multi-line
format as `sniffer_storage_original.c`, before its payload is read. Disable this
high-volume output with `--no-print-records`:

```bash
./sniffer_storage \
  --output "raw_sensor_data_$(date +%Y%m%d_%H%M%S).bin" \
  --timeout-ms 1000
```

To append the payload as continuous uppercase hexadecimal on each record line:

```bash
./sniffer_storage \
  --output "raw_sensor_data_$(date +%Y%m%d_%H%M%S).bin" \
  --timeout-ms 1000 \
  --print-records \
  --print-payload
```

`--print-payload` requires record printing to remain enabled. Per-record terminal
output, especially payload output, can reduce capture performance at high data
rates. Detailed final counters remain available with `--print-stats`.

On macOS, phase analysis can run automatically after the capture file closes:

```bash
./sniffer_storage \
  --output "raw_sensor_data_$(date +%Y%m%d_%H%M%S).bin" \
  --timeout-ms 1000 \
  --plot-after-capture
```

The default plot directory is `outputs_binary/<capture-name>/`; override it
with `--plot-output DIR`. Automatic plotting is off unless requested. The
analysis globally unwraps the 40-bit timestamp and subtracts the first captured
timestamp, so the first captured record is plotted at `y=0`.

The default plotting period is **29.96025 ms**, measured from consecutive
sequence numbers in the two 2026-10-31 captures (`115348` and `115452`). Using
30 ms instead accumulates about -39.75 microseconds of phase drift per cycle,
which makes otherwise stable transmissions appear diagonal. This adjusts only
the plotting reference; actual phase changes and timing jitter remain visible.
Use `--plot-period-ms N` to override it for other captures. Remove an explicit
`--plot-period-ms 30` from older commands to use the calibrated default.

The reader uses a large USB staging buffer so that a device's 18/64-byte USB packet is never requested into the parser's smaller 4-byte magic window. It then accumulates partial parser reads, continues across timeouts, checks the 18-byte meta magic and payload length, resynchronizes on the existing magic when bytes are misaligned, and writes only complete records. `Ctrl-C` closes the file, releases interface 0, closes the device, and exits libusb. Final counters include received/stored records and bytes, magic/length errors, truncation, timeouts, transport errors, file failures, and resynchronization.

Run `./sniffer_storage --help` for VID/PID, interface, endpoint, timeout, and output options.

## Raw Bulk OUT sending and its boundary

The low-level `sniffer_storage --send-hex` option sends caller-supplied USB data. Use the [dedicated OTA tools](../Docs/fleet.md) for upgrades. The relay firmware lives in the separate [Forwarder repository](https://github.com/SEU-NetSI/crazyflie-firmware-forwarder/tree/adhocuwb).

The template below requires the exact endpoint, bus address and packet format of the installed firmware. Do not paste the placeholders into a terminal.

```text
./sniffer_storage \
  --device BUS:ADDRESS \
  --endpoint-out 0x01 \
  --send-hex "ACTUAL_FIRMWARE_SUPPORTED_FRAME" \
  --send-only
```

`--send-hex` refuses to run without an explicit `--device BUS:ADDRESS`; it never sends to the first automatic VID/PID match. Before transferring, the program prints the selected bus/address, endpoint, byte count, and normalized hex. OUT timeouts have a finite retry budget. USB transfer success proves only that the host transfer completed; it does not prove firmware application handling or acknowledgement. Do not use `--send-hex` until the installed firmware's descriptor, endpoint, and packet format have been confirmed.
