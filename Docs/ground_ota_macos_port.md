# ground_ota 广播协议与参数参考（macOS）

日常升级按[地面站操作手册](fleet.md)执行。普通应用 `.bin` 用类型 1，独立按键维护 `.pkg` 用类型 2，团队 `.fleet` 用类型 3。类型 3 要由 `fleet_ota.py` 验证两份签名并确认范围。本文命令均从地面站仓库根目录运行。

## 程序架构与通信方向

`ground_ota` 是 PC 侧 OTA 镜像广播工具，不是串口程序、采集文件解析器或接收端刷写程序。它通过 libusb 打开 Crazyflie vendor USB 接口，把 typed downlink metadata 和 OTA payload 发送给作为中继的 Crazyflie；中继固件再构造 `UWB_OTA_MESSAGE` 并通过 UWB 广播。

每条 OTA 消息的主机侧发送顺序如下：

1. 向 Bulk OUT 端点发送 20 字节 typed metadata。
2. 将 OTA payload 按最多 64 字节拆分，继续通过 Bulk OUT 发送。
3. 中继通过 UWB 完成本地发送后，可由 Bulk IN 返回 `AC C0 00 01`。
4. 同一个 USB handle 会用于整个 START、DATA 和 END 过程，退出时才释放 interface 并关闭设备。

`AC C0 00 01` 只表示中继侧一次 UWB TX 已完成，不表示远端接收机已收到、CRC 校验通过或镜像已经写入成功。实际升级结果仍需通过接收端日志、状态或启动结果确认。

## USB typed metadata 与 OTA 数据格式

typed metadata 使用 little-endian，固定为 20 字节：

| 偏移 | 长度 | 含义 |
| --- | ---: | --- |
| 0 | 4 | magic `0x0000CCCD` |
| 4 | 2 | UWB 目的地址，当前固定为广播地址 `0xFFFF` |
| 6 | 2 | sequence |
| 8 | 2 | 后续 OTA payload 长度 |
| 10 | 8 | txTime，当前写入 `0` |
| 18 | 1 | UWB message type，OTA 为 `11` |
| 19 | 1 | 保留字段，当前写入 `0` |

OTA payload 以 6 字节 little-endian header 开始：

| 偏移 | 长度 | 含义 |
| --- | ---: | --- |
| 0 | 1 | command type：START `0`、DATA `1`、END `2` |
| 1 | 1 | image type：firmware `1`、本地维护 `2`、Fleet `3`。旧类型 0 停用 |
| 2 | 2 | body 长度 |
| 4 | 2 | DATA chunk index；START/END 使用 `0` |

类型 3 的 START body 为 160 B，包含长度、CRC、授权范围、版本和两份签名。类型 1 和 2 的 START body 为 8 字节，依次包含 32 位镜像长度和 CRC32。DATA body 最大为 224 字节，END 没有 body。CRC 使用 CRC-32/ISO-HDLC。应用 BIN 链接到 0x08040000，最大 262112 字节。二级 Boot 链接到 0x08020000，原始镜像最大 130960 字节，加入 80 字节签名尾部后的 .pkg 最大 131040 字节。类型 3 的 .fleet 文件额外包含 160 字节授权，合计最大 131200 字节。

每条消息默认重复发送 3 次，作为固定广播冗余，不是收到远端 NACK 后的自适应重试。程序先广播约 10.24 秒 START announcement，为已经进入 OTA receive mode 的节点提供接收窗口，然后发送 DATA 和 END。这个 START 阶段是 OTA 协议时序，不是 USB 启动卡顿，不应通过缩短 `--timeout-ms` 消除。

## 固件兼容前提

真实发送前必须确认中继固件同时支持：

- 20 字节 typed metadata 和 magic `0x0000CCCD`；
- 从 metadata byte 18 读取 UWB message type；
- `UWB_OTA_MESSAGE` type `11`；
- 为 OTA TX 注册完成回调，并在本地 TX 完成后通过 USB 返回 `AC C0 00 01`；
- 接收端已经进入与 image type 对应的 OTA 接收模式。

只支持旧式 18 字节 metadata、magic `0x0000CCCC`，或把 UWB type 固定为其他值的固件不能直接配合本工具。不要通过修改主机端 magic、长度或 type 来猜测兼容；应先核对设备实际运行的固件协议。

## Windows 与 macOS 接口对应关系

程序在 Windows 和 macOS 上都使用 libusb。Windows 依赖绑定到 interface 0 的 WinUSB/libusbK 驱动；macOS 使用系统安装的 libusb，不需要也不应改成 `/dev/cu.*` 串口。

平台相关实现保持在很小范围内：

- Windows 使用 `Sleep`，macOS 和其他 POSIX 平台使用 `nanosleep`。
- Windows 可使用 `C:\path\firmware.bin`，macOS 使用 `/path/to/firmware.bin`；包含空格的路径应加引号。
- macOS 在 claim interface 后直接使用 Bulk OUT/IN，跳过可能等待到超时的 link-select vendor control request；退出时同样不发送 restore link-select。
- Windows/非 Apple 构建保留原 link-select 行为，OTA 数据格式和 ACK 判断不因平台改变。

## 跨平台设计与工程集成

- `sniffer_storage/ground_ota.c` 保留 Windows 原版的 CRC、typed metadata、START/DATA/END、sequence、分片、重复发送和 ACK 格式。
- 命令行支持 `--device BUS:ADDRESS`，同时兼容旧版的匹配序号。
- interface、Bulk endpoint 和 transfer timeout 均可通过参数覆盖。
- `--list-devices` 只枚举匹配设备，不会 open、claim 或发送 OTA。
- `sniffer_storage/makefile` 提供 Windows 和 macOS 共用的 `ground_ota` 构建目标。

## 构建依赖

需要 C11 编译器、GNU Make、pkg-config 和 libusb 1.0。Makefile 优先使用 `pkg-config`，并通过 `brew --prefix libusb` 兼容 Apple Silicon Homebrew 路径。

macOS 缺少依赖时可执行：

```sh
brew install libusb pkg-config
```

Windows 可在 MSYS2 UCRT64 中构建，并需要为目标 USB interface 安装兼容 libusb 的 WinUSB/libusbK 驱动。

## 编译

从仓库根目录执行：

```sh
make -C sniffer_storage ground_ota
```

需要强制重建但不删除其他构建产物时：

```sh
make -C sniffer_storage -B ground_ota
```

编译使用 C11、`-Wall -Wextra -Wpedantic`，macOS 的 libusb 参数由 pkg-config/Homebrew 提供。

## 参数与设备选择

```text
--file PATH             应用 BIN、二级 Boot 签名包 .pkg 或 .fleet 路径
--image-type VALUE      firmware/1（默认）、bootloader/2 或 fleet/3。批量模式使用 fleet_ota.py 验签和确认
--confirm-stage1 N      实际发送二级 Boot 必须给出与签名包一致的版本号
--all                   仅在发送 DCA1 全队包时使用，不能扩大名单
--legacy-usb            仅用于已确认兼容的旧 UTXD 中继，实发需指定 --device
--device BUS:ADDRESS    精确选择设备
--vid VALUE             默认 0x0483
--pid VALUE             默认 0x5740
--interface VALUE       默认 0
--endpoint-in VALUE     默认 0x81
--endpoint-out VALUE    默认 0x01
--timeout-ms VALUE      Bulk transfer/ACK poll 单次超时，默认 1000 ms；非 Apple 也用于 link-select
--list-devices          列出匹配 VID/PID 的 BUS:ADDRESS
--yes                   只限应用，跳过接收端就绪确认
--no-local-ack          只限应用，不等待中继本地 UWB TX 完成 ACK
--verbose               打印 typed metadata 和收到的 ACK 字节
--dry-run               不打开 USB，构造完整 OTA 序列并跳过延时
--self-test             执行 CRC 和序列化测试后退出
--help                  显示帮助后退出
```

`--image-type` 也接受缩写 `fw` 和 `bl`。本地 ACK 每次最多轮询 100 ms，总等待窗口固定为 1500 ms；增大 `--timeout-ms` 不会扩大该总窗口。

ACK 总等待窗口按单调时钟的实际经过时间计算。Bulk IN 同时承载 Sniffer
上行，立即读到其他数据不会扣除完整的 100 ms 轮询预算。旧实现按每次
读取的请求超时累加，在持续上行时可能只读 15 个 USB 包就提前报超时。
超时日志现在包含实际经过毫秒数、读到的 USB 包数和字节数，便于区分
没有 USB 上行和有上行但未收到匹配 ACK 的情况。

先使用程序自身枚举设备：

```sh
./sniffer_storage/ground_ota --list-devices
```

如有多个相同 VID/PID 的设备，应使用输出中的 `BUS:ADDRESS` 精确选择。USB 重新连接后 address 可能变化，应重新枚举。

也可查看 macOS USB 树，但 `system_profiler` 不一定显示 libusb address：

```sh
system_profiler SPUSBDataType
```

## 离线自检

```zsh
./sniffer_storage/ground_ota --self-test
```

`--dry-run` 会检查分区、长度、类型和分片，**不会验签**。请按[第 2 节](fleet.md#2-更新二级-boot)先用 `fleet_ota.py` 验签，再做团队包的分片检查。普通应用检查、通知和发送看[第 3 节](fleet.md#3-更新普通应用)。为避免重复触发接收、选错文件或漏掉本地 ACK，不要跳过交互确认与回读。

## 按键维护

仅用于已核对的类型 2、有独立公钥的维护设备。团队 FleetRecovery 日常升级跳过本节。应先持有正确公钥和对应的原始 `.pkg`，确保终端已配置 OpenSSL 3，使用下列离线检查。示例假设仓库平级，每次提示一项，输入实际绝对路径或整数。

```zsh
boot=../adhoc-deck-bootloader
read -r 'button_pkg?按键包 .pkg 的绝对路径 > '
read -r 'button_pub?对应公钥 PEM 的绝对路径 > '
read -r 'button_rev?发布版本整数 > '
python3 -B "$boot/Tools/stage1.py" verify "$button_pkg" --public "$button_pub" &&
./sniffer_storage/ground_ota --image-type bootloader --file "$button_pkg" --confirm-stage1 "$button_rev" --dry-run
```

只有验签通过、版本和接收设备一致才能继续。确保落地、解除武装、供电稳定、现场仅有获授权的目标。按 [Bootloader 按键维护说明](https://github.com/SEU-NetSI/adhoc-deck-bootloader/blob/feature/ota-integration/README.md)使用目标板的维护键。先枚举中继并记录 USB 地址，出现 `Maintenance active` 后在 60 秒内发送。此流程不发 `ground_admin` 的 OTA 请求。

```zsh
./sniffer_storage/ground_ota --list-devices
read -r 'relay?本次 USB 中继 BUS:ADDRESS > '
```

**实际发送**。下面按新中继写，已确认为旧 UTXD v1 的设备再按[兼容说明](../sniffer_storage/README.md#旧版-utxd-地面站的-ota-确认)添加 `--legacy-usb`。

```zsh
./sniffer_storage/ground_ota --device "$relay" --image-type bootloader --file "$button_pkg" --confirm-stage1 "$button_rev"
```

按提示确认，保持供电到重启。用 ST-Link 取回完整的扇区 1，再给上面的 `stage1.py verify` 命令追加 `--slot` 和回读文件路径。

## 常见错误

- `libusb header not found` 或链接找不到 `usb_*`：运行 `brew install libusb pkg-config`，并确认 `pkg-config --cflags --libs libusb-1.0` 有输出。
- `No matching USB device`：确认连接、VID/PID，并重新运行 `--list-devices`；USB 重连后不要沿用旧 address。
- `could not open` / `claim interface failed`：关闭 cfclient 和其他占用程序，检查 interface；Windows 还需确认 WinUSB/libusbK 驱动绑定。
- endpoint direction mismatch：Bulk IN 必须包含方向位 `0x80`，Bulk OUT 不得包含该位。
- Bulk OUT/IN timeout：核对 interface、endpoint 和线缆；`--timeout-ms` 是单次 USB transfer 超时，不会取消约 10 秒 START announcement。
- macOS 仍出现 `USB link-select request failed`：可能正在运行旧二进制，应使用 `make -C sniffer_storage -B ground_ota` 重建并确认执行路径。
- 应用大小或目标检查失败时，确认文件为 10–262112 字节且链接到 `0x08040000` 的应用 BIN。
- `Timed out waiting for relay UWB TX completion ACK`：先确认运行的是按实际时间等待的新主机程序，再确认中继支持 `0x0000CCCD` typed downlink、type `11` 和 `AC C0 00 01` 本地 TX ACK。若中继用零等待 `usbTrySendData()` 排队 ACK，USB 队列满时也可能丢弃 ACK；需查看相应固件的 `otaUsbAckDroppedCount` 等计数验证。主机等待修复不能恢复已被中继丢弃的 ACK；该错误不能通过接收端已经刷写成功来替代判断。
- `OTA send failed: phase=... chunk=... repeat=... sequence=...`：根据日志定位失败阶段；修复连接或协议问题后，应从完整 OTA 流程重新开始。
- 接收端没有 OTA 日志：确认其已进入 OTA receive mode、监听 type `11`，且镜像类型与固件设计一致。
- 程序长时间显示 START announcement：约 10 秒为预期协议行为；如果明显更长，再检查每次本地 ACK 是否超时。

## 安全边界

`--dry-run` 和 `--self-test` 不会打开 USB。`--list-devices` 只枚举设备。任何带有效镜像的非 dry-run 执行都会在确认后至少广播 START，不能作为只打开设备或只测试 ACK 的无副作用命令。

不要把本地 `AC C0 00 01` 或主机的 `Local broadcast completed` 当作端到端升级成功证明，也不要在飞行中、接收端模式未知或固件协议未确认时发送 OTA。
