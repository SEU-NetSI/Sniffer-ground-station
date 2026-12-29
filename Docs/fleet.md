# ADHOC03 地面站 OTA 操作手册

先选任务。**第 2 节与第 3 节相互独立**，只更新应用时可直接跳过第 2 节。

| 目标 | 需要的文件 | 顺序 | 成功依据 |
| --- | --- | --- | --- |
| 首次装一级 Boot | `FleetRecovery` 的 ELF 或 BIN | [Bootloader 安装指南](https://github.com/SEU-NetSI/adhoc-deck-bootloader/blob/feature/ota-integration/Docs/fleet.md)，用 ST-Link | `VERIFY_OK` |
| 更新二级 Boot | 解压出的 `.fleet` | [准备](#1-准备地面站) → [二级 Boot](#2-更新二级-boot) → [回读](#4-每次升级后用-st-link-回读) | `Stage 1 readback matches` |
| 更新 Deck 普通应用 | 应用 `.bin` | [准备](#1-准备地面站) → [应用](#3-更新普通应用) → [回读](#4-每次升级后用-st-link-回读) | `APP_OK` 并确认应用运行 |

**发送前**让实验机落地、解除武装、禁止起飞，保持供电稳定。确认空口地址唯一、应用已启动且空闲。进入 OTA 的通知会覆盖**整个当前信道**，名单外设备也可能重启等待。普通应用没有名单。升级单机时，确认覆盖范围内只有目标 Deck 上电，注意 USB 或 ST-Link 也可能使板子带电。地面站的 ACK 只证明本地发射完成。

## 1. 准备地面站

以下使用 macOS 的 zsh 和已安装兼容固件的 USB 中继。只执行离线检查无需连接设备。已有工程可跳过克隆。新同学在与其他工程相同的父目录执行一次。

```zsh
git clone --recurse-submodules --branch master https://github.com/SEU-NetSI/Sniffer-ground-station.git
```

1. 在 VS Code 点 **文件 → 新建窗口**，再点 **文件 → 打开文件夹**，选择 `Sniffer-ground-station` 根目录。有的旧克隆本地名为 `drone-communication-simulation-system`，以包含 `sniffer_storage/` 和 `Docs/` 的层级为准。
2. 点 **终端 → 新建终端**，使用 zsh。可以按 `⌘⇧P`，运行 `Terminal: Select Default Profile` 选择 `zsh`，再新建终端。这里用 Make 编译电脑工具，**无需 CMake 预设，也不用 F5**。若缺编译器先安装 Xcode Command Line Tools，缺库可运行 `brew install libusb pkg-config openssl@3 python`。
3. 下面命令从根目录运行一次。后面始终保留这个终端，每个命令块成功后再继续。若重新打开终端，从这一步恢复环境，再重新设置本次路径、版本和 USB 参数。

```zsh
export OPENSSL="$(brew --prefix openssl@3)/bin/openssl"
"$OPENSSL" version &&
cd sniffer_storage &&
make -B ground_admin ground_ota &&
./ground_ota --self-test
```

看到 OpenSSL 3 和 `SELF-TEST PASSED` 后，当前目录应为 `sniffer_storage`。可以先跳到第 2 或 3 节准备文件。需要连接硬件时再做下面的步骤。

### 连接地面站

结束采集、cfclient、其他占用 USB 的程序和目标 Deck 上的调试会话。接入地面站。下面只枚举设备。

```zsh
./ground_ota --list-devices
```

在终端执行下面两行。按提示只输入本次输出中 `device=` 后的总线和设备号，例如 `2:7`。这是电脑选择的 USB 中继，与 Deck 空口机号和 UWB 物理信道无关。重新插拔后重新查询和设置。

```zsh
usb=()
read -r 'relay?输入本次列出的 BUS:ADDRESS > '
```

上面默认使用新版 SNF2。**仅在已确认是支持 UTXD v1 诊断和 CRTP link echo 的旧地面站时**，在同一终端再执行一行。后续命令通过 `"${usb[@]}"` 继承选项。

```zsh
usb=(--legacy-usb)
```

两种中继可能有相同的 USB 型号，不能仅凭超时选用旧版模式。旧版 USB 下行若在一包中途断开，先给地面站彻底断电重启，再重新查询地址。详见[旧中继说明](../sniffer_storage/README.md#旧版-utxd-地面站的-ota-确认)。

如果不确定机号，旧版 18 字节上行格式可用下面的命令确认连续多帧的 `Sender Address`。确认序号在持续增长，并与目标 Deck 配置核对。收不到时用 Ctrl+C 停止，避免把历史缓存当作现场数据。新版 SNF2 请参照[采集说明](snf2_boot.md)。

```zsh
make sniffer_storage
capture=$(mktemp -d "$HOME/DeckCapture.XXXXXXXX") &&
./sniffer_storage --device "$relay" --max-records 20 --print-records --output "$capture/addr.bin"
```

## 2. 更新二级 Boot

**前提**是目标 Deck 已装团队版 FleetRecovery，并回到支持请求 OTA 的应用。若 VS Code 还停在 `main`，先点继续，等应用启动再结束调试。团队 `.fleet` 包无需逐机按维护键。普通 Boot、未签名的二级 BIN、按键维护的 `.pkg` 和飞控固件不适用。

### 取包与核对摘要

1. 登录 [Bootloader Actions](https://github.com/SEU-NetSI/adhoc-deck-bootloader/actions)，找到 **FleetStage1 OTA**，核对 `feature/ota-integration` 分支及本次提交号。确认 **build 和 sign 均成功**。点运行摘要的下载链接，或从 **Artifacts** 下载 `OTA-` 开头的 ZIP。中间产物 `internal-not-for-OTA-` 不可用于烧录。
2. 在 Finder 双击解压，记录运行摘要里的版本、范围、文件 SHA-256。若由[离线发布者](https://github.com/SEU-NetSI/adhoc-deck-bootloader/blob/feature/ota-integration/Docs/fleet.md#二级-boot-发布与签名)交付，直接使用原包和发布记录。现场电脑无需私钥。
3. 回到地面站的 `sniffer_storage` 终端。每次只粘贴一个带 `read` 的命令，按回车，再按提示填值。路径写实际绝对路径，不加引号，不使用 `~` 或变量。可在 Finder 中选中文件，按 `⌥⌘C` 复制路径。

```zsh
read -r 'pkg?解压后 .fleet 文件的绝对路径 > '
```

```zsh
read -r 'rev?包的版本号（例如 r101-all.fleet 填 101）> '
```

```zsh
shasum -a 256 "$pkg"
```

输出应与**解压后的包**在运行摘要中的 SHA-256 一致。ZIP 摘要和公钥指纹各有用途，不要混用。版本须高于目标设备已安装的有效版本。

### 离线验签和发送

没有 USB 设备时也可执行下列命令。命令只验签和检查分片，不发广播。

```zsh
python3 -B fleet_ota.py --file "$pkg" --confirm-stage1 "$rev" &&
./ground_ota --image-type fleet --file "$pkg" --confirm-stage1 "$rev" --dry-run
```

应看到“授权和镜像签名通过”和 `Dry run completed. No RF transmission.`。团队公钥指纹为 `3a99d7f5b472ac9447c4bec011dc67ed3c8abfa0724577c4878b63352be67bd9`。确认版本、范围、文件摘要都与发布记录一致。

### 实际发送

回到[连接地面站](#连接地面站)确认已设置 `relay` 和 `usb`。根据**刚才验签显示的类型**只选下表的一行。`fleet_ota.py` 自动发送进入 OTA 的通知，请勿另发 `ground_admin`。没有核对清楚时取消，勿自动确认。

| 验签结果 | 范围 | 以版本 101 为例的输入 |
| --- | --- | --- |
| `DCA1` 全队包 | 当前信道内使用同一公钥、地址 1–99、满足版本条件的 Fleet 设备 | `UPDATE ALL 101` |
| `DCF1` 名单包 | 仅签名列出的 1–50 个地址，可只含一台 | `UPDATE 101` |

**全队包 DCA1**。这是团队默认范围。签名不绑定物理信道，广播前务必确认覆盖范围。地址 0 不参与安装。

```zsh
python3 -B fleet_ota.py --file "$pkg" --confirm-stage1 "$rev" --device "$relay" "${usb[@]}" --send --all
```

**名单包 DCF1**。`--all` 无法扩大名单，也不能把全队包临时改成单机包。

```zsh
python3 -B fleet_ota.py --file "$pkg" --confirm-stage1 "$rev" --device "$relay" "${usb[@]}" --send
```

按提示输入含**实际版本号**的确认语。看到“地面站已完成本地发送”后，等设备自动重启并核对原应用，再按[第 4 节](#4-每次升级后用-st-link-回读)逐台核对二级槽。仅看到原应用恢复不能证明二级 Boot 已安装，因为一级也能启动原应用。

## 3. 更新普通应用

使用与目标板匹配、链接起点为 `0x08040000` 的 `adhoc-deck-firmware.bin`，长度为 10–262112 B。普通应用使用 CRC32 和向量检查，务必核对文件来源。不能传入 ELF、Boot、地面站或飞控镜像。

### 选择应用文件

**手里已有正确的应用 BIN** 时，运行下行，输入文件的实际绝对路径，然后直接到“检查应用”。

```zsh
read -r 'app?普通应用 .bin 文件的绝对路径 > '
```

**需要自行编译** 时，按[应用仓库说明](https://github.com/SEU-NetSI/adhoc-deck-firmware/blob/main/Docs/bootloader.md)在 VS Code 构建并取得 BIN，再用上面的命令选择文件。或者用下面这个命令块完成编译和选择。示例默认两个仓库在同一父目录。本地目录名不同时，把第一行换成应用工程根目录的绝对路径。括号内编译不会改变地面站的工作目录。

```zsh
fw=../../adhoc-deck-firmware
app="$fw/build/Debug/adhoc-deck-firmware.bin"
(cd "$fw" && cmake --preset Debug && cmake --build --preset Debug) &&
python3 -B "$fw/Tools/check_ota_image.py" "$app"
```

### 检查应用

先离线检查入口和分片，无需打开 USB。

```zsh
./ground_admin --command ota --dry-run &&
./ground_ota --image-type firmware --file "$app" --dry-run
```

### 实际发送

先按[连接地面站](#连接地面站)设置 `relay` 和 `usb`。

离线检查应显示 `DRY RUN` 和 `Dry run completed. No RF transmission.`。核对文件名、长度和 CRC。**普通应用会广播给当前信道内所有可接收的 Deck，不受之前签名名单限制。** 确认范围后发送进入 OTA 的通知。

```zsh
./ground_admin --device "$relay" "${usb[@]}" --timeout-ms 2500 --command ota --verbose
```

确认本地显示 `UWB TX ACK received`，目标已进入接收态后，尽快运行下一条并按提示输入 `YES`。本版 Boot 等待有效 START 的窗口为 60 秒，接收时按新分片进度刷新超时。未确认时先核对状态，不要连续重复发入口。

```zsh
./ground_ota --device "$relay" "${usb[@]}" --timeout-ms 2500 --image-type firmware --file "$app"
```

保持供电至自动重启。接收中断且原应用有效时，等待退出升级后从头重发。若已提交并开始复制，先让 Boot 自行恢复，不要清空暂存区。异常未恢复时保留 Flash 和 FRAM 现场。

## 4. 每次升级后用 ST-Link 回读

以下步骤只读，适用于 Apple Silicon Mac 和已连接目标 Deck 的 ST-Link。先准备 `adhoc-deck-bootloader` 的 `feature/ota-integration` 分支。以下假设仓库平级，若不一致请将 `boot` 设为 Bootloader 工程根目录的绝对路径。可以在该工程的 VS Code 终端运行 `pwd` 取得路径。每次等自动重启并恢复应用后执行。退出其他调试会话，保持原地面站终端中的 `pkg` 或 `app` 变量。首次安装工具的 `fleet_install.py verify` 以初装时的整片 Flash 为基准，完成 OTA 后请改用对应分区核验。

```zsh
boot=../../adhoc-deck-bootloader
tool="$boot/Tools/openocd/macos/xpack-openocd-0.12.0-7"
deck_read() {
  "$tool/bin/openocd" -s "$tool/openocd/scripts" -f interface/stlink.cfg -f target/stm32h7x.cfg \
    -c 'adapter speed 1800; gdb port disabled; tcl port disabled; telnet port disabled; init' \
    -c 'echo "UID [read_memory 0x1ff1e800 32 3]"; if {[read_memory 0xe000ed08 32 1] != 0x08040000} {error app_not_running}' \
    -c "dump_image {$1} $2 $3" -c shutdown
}
```

**核对二级 Boot**。核对 UID、团队公钥、签名、实际安装内容和提交记录。看到 `Stage 1 readback matches` 即完成。

```zsh
cmp "$boot/Config/fleet-public.pub" fleet-public.pub &&
checkdir=$(mktemp -d "$HOME/DeckVerify.XXXXXXXX") &&
deck_read "$checkdir/slot1.bin" 0x08020000 0x20000 &&
python3 -B "$boot/Tools/stage1.py" verify "$pkg" --public fleet-public.pub --slot "$checkdir/slot1.bin"
```

**核对普通应用**。核对 UID，比较镜像覆盖的全部字节。看到 `APP_OK` 后用[采集工具](snf2_boot.md)确认原机号和收发恢复。若使用旧版中继，用[第 1 节的旧采集命令](#连接地面站)。

```zsh
size=$(wc -c < "$app" | tr -d ' ') &&
test "$size" -ge 10 && test "$size" -le 262112 &&
checkdir=$(mktemp -d "$HOME/DeckVerify.XXXXXXXX") &&
deck_read "$checkdir/app.bin" 0x08040000 "$size" &&
cmp "$app" "$checkdir/app.bin" && echo APP_OK
```

## 5. 现场常见问题

| 现象 | 处理 |
| --- | --- |
| 设备找不到、拔插后连接失败 | 先结束采集和其他 USB 程序，重新运行 `./ground_ota --list-devices`，更新 `relay` |
| 开始后约 10 秒都在发 START | 这是默认约 10.24 秒的[开始通知阶段](ground_ota_macos_port.md)，等待进入 DATA |
| 本地发射未收到 ACK | 先停止后续步骤，核对中继固件、USB 占用和兼容模式。不要跳过 ACK 检查 |
| 同队有的板更新了，有的板仍是旧版 | 先逐板核对地址、版本、授权范围和第 4 节的回读。确认设备状态后再安排补发 |
| `app_not_running` 或读回不一致 | 检查是否还在等待 OTA、复制或调试暂停。保持供电，保留备份和日志，核对设备 UID 和实际使用的包 |
