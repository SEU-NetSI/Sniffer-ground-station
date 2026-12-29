# 地面站 OTA 日常命令

| 任务 | 工具与文件 |
| --- | --- |
| 首次给 Deck 安装一级恢复程序 | [Boot 仓库的 ST-Link 步骤](https://github.com/SEU-NetSI/adhoc-deck-bootloader/blob/feature/ota-integration/Docs/fleet.md)。旧 Boot 无法用应用广播替代这一步 |
| 无线更新二级 Boot | 已装 FleetRecovery，运行 `fleet_ota.py`，只收签好的 `.fleet` |
| 无线更新 Deck 应用 | `ground_admin` 和 `ground_ota`，使用链接到 `0x08040000` 的应用 BIN，最多 262112 B |

只在静置禁飞、供电稳定的隔离台架操作。先退出采集、cfclient 等占用 USB 的程序。**入口命令会广播到整个当前信道**，名单外设备也可能重启等待。普通应用没有名单，所有能接收的 Deck 都要适配同一份应用。地面站 ACK 只确认本机发射，升级后逐架核验。

## 1. 准备一次

在 `Sniffer-ground-station` 根目录，用同一个 zsh 终端执行。需要 Python 3、C 编译器、make、libusb 和 OpenSSL 3。

```zsh
setopt interactivecomments
# macOS 缺依赖时执行 brew install libusb pkg-config openssl@3
# 若系统 openssl 不是 3.x，执行 export OPENSSL="$(brew --prefix openssl@3)/bin/openssl"
git submodule update --init --recursive  # 仅首次在干净克隆中执行
cd sniffer_storage
make -B ground_admin ground_ota
./ground_ota --list-devices
relay=2:7
usb=()
# usb=(--legacy-usb)   # 已确认是旧 UTXD v1 且支持 CRTP link echo 时，单独执行这一行
```

把 `relay` 换成本次列出的 BUS:ADDRESS。默认使用新版 SNF2，两种中继可能有相同的 USB 型号。旧版模式会核对诊断页并通过本机回显同步 ACK，不能仅凭超时选用。下文的 `"${usb[@]}"` 会把所选模式传给全部步骤。断电时注意 ST-Link 或其他连接仍可能给 Deck 供电。旧版 USB 下行若在一包中途断开，先给地面站本身彻底断电重启，再重新查询地址。详见[旧中继说明](../sniffer_storage/README.md#旧版-utxd-地面站的-ota-确认)。

## 2. 更新二级 Boot

用发布者给的文件，核对独立取得的团队公钥指纹、版本和实际空口地址。示例为名单包，版本号按实际替换。

```zsh
pkg=/path/to/r2-list.fleet
rev=2
python3 -B fleet_ota.py --file "$pkg" --confirm-stage1 "$rev"
```

仅上一步离线验签。确认现场后，下面两种命令**只选一种**。脚本会自动请求进入 OTA，勿再手动执行 `ground_admin`。在交互终端按提示输入 `UPDATE 2` 或 `UPDATE ALL 2`，数字为实际版本。

```zsh
# DCF1 名单包，最多 50 个地址
python3 -B fleet_ota.py --file "$pkg" --confirm-stage1 "$rev" --device "$relay" "${usb[@]}" --send
```

```zsh
# DCA1 全队包，只有发布者另签全队包才可使用
pkg=/path/to/r2-team.fleet
python3 -B fleet_ota.py --file "$pkg" --confirm-stage1 "$rev" &&
python3 -B fleet_ota.py --file "$pkg" --confirm-stage1 "$rev" --device "$relay" "${usb[@]}" --send --all
```

全队限当前物理信道内使用同一公钥、地址 1–99、符合版本条件的设备。地址 0 不安装。`--all` 无法扩大名单。已安装同版或更高版的设备会拒绝重复安装。按 [Boot 仓库回读命令](https://github.com/SEU-NetSI/adhoc-deck-bootloader/blob/feature/ota-integration/Docs/fleet.md) 核对签名、版本与应用启动。

**某一架没升级时**，等本轮结束并确认它已经返回应用，先用 ST-Link 读二级槽。若仍是旧版或槽为空，隔离这架，确认供电稳定，再用上面的同一份签名包重发。若槽已通过验签，无需补发。若读到更高版本或校验异常，先查明原因。补发原包无需提高版本号。

## 3. 更新普通应用

换成实际的 Deck 应用文件。不要传入 Boot、飞控或地面站固件。先离线预演。

```zsh
app=/path/to/adhoc-deck-firmware.bin
./ground_admin --device "$relay" "${usb[@]}" --command ota --dry-run &&
./ground_ota --device "$relay" "${usb[@]}" --image-type firmware --file "$app" --dry-run
```

确认完毕后发入口。若未确认，先核对板端状态，避免连续重复发入口。

```zsh
./ground_admin --device "$relay" "${usb[@]}" --timeout-ms 2500 --command ota --verbose
```

确认目标已处于接收态，在 60 秒接收窗口内开始发送，核对文件、长度和目标后按提示输入 `YES`。

```zsh
./ground_ota --device "$relay" "${usb[@]}" --timeout-ms 2500 --image-type firmware --file "$app"
```

保持供电至自动重启。检查每架机的应用版本、地址及收发，必要时用 ST-Link 比对应用 BIN。接收中断且原应用有效时，等待退出升级后从头重发。若已提交并开始复制，先让 Boot 自行恢复，不要清空暂存区。签名二级 Boot 中断后若回退到一级，可重发同一份获准的包。异常未恢复时隔离单板并保留 Flash 和 FRAM 现场。
