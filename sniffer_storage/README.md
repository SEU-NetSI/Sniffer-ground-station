# Cross-platform Sniffer host

> 免逐机按键的二级 Boot 升级请看[团队地面站步骤](../Docs/fleet.md)。原来的类型 2 仍需维护按键。

> 使用同学的 `capture.py` 或记录 `raw.snf` 的设备，请用[新版 SNF2 采集与维护说明](../Docs/snf2_boot.md)。下文 `sniffer_storage` 的 18 字节上行数据格式属于旧采集链路。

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

在 `sniffer_storage` 中运行。先退出抓包、cfclient 和其他占用该 USB 接口的软件。若上次 USB 下行写到一半中断，旧中继可能还在等剩余载荷，**先给地面站彻底断电重启**，再查询 USB 地址。请勿用回显或下一条命令补齐旧载荷。

```zsh
make ground_admin ground_ota
./ground_ota --list-devices
# 替换为刚查到的地址与已核验的普通应用路径
relay=2:7
app=/path/to/application.bin
./ground_admin --device "$relay" --legacy-usb --command ota --dry-run
./ground_ota --device "$relay" --legacy-usb --image-type firmware --file "$app" --dry-run
```

以下操作会向整个当前信道广播。确认仅有本次授权、静置禁飞、供电稳定且 Boot 兼容的实验机。入口成功后先核对目标处于接收状态，再单独运行第二条并按提示确认。入口或分片未确认时停止核查，禁止自动重发或跳过 ACK。

```zsh
./ground_admin --device "$relay" --legacy-usb --command ota --verbose
# 确认下位机已进入 OTA 接收状态后单独运行
./ground_ota --device "$relay" --legacy-usb --image-type firmware --file "$app"
```

`fleet_ota.py` 也接受相同选项，并传给两个工具。签名、目标和人工确认步骤不变。[普通应用与二级 Boot 常用命令](../Docs/fleet.md)提供了两种地面站的参数选择。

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

No application-level host-to-Sniffer command protocol or device-side handler exists in this repository. The external Crazyflie USB stack is also absent, and this repository explicitly does not contain directly flashable Sniffer firmware. For that reason the host does not invent a command type or claim that a command was executed.

For firmware that already defines an exact USB/CRTP packet, the host can transfer caller-supplied bytes through a descriptor-validated Bulk OUT endpoint:

```bash
./sniffer_storage \
  --device BUS:ADDRESS \
  --endpoint-out 0x01 \
  --send-hex "ACTUAL_FIRMWARE_SUPPORTED_FRAME" \
  --send-only
```

`--send-hex` refuses to run without an explicit `--device BUS:ADDRESS`; it never sends to the first automatic VID/PID match. Before transferring, the program prints the selected bus/address, endpoint, byte count, and normalized hex. OUT timeouts have a finite retry budget. USB transfer success proves only that the host transfer completed; it does not prove firmware application handling or acknowledgement. Do not use `--send-hex` until the installed firmware's descriptor, endpoint, and packet format have been confirmed.
