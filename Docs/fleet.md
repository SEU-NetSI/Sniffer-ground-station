# 用地面站更新团队二级 Boot

只需要团队地面站工具、已核对的 `fleet-public.pub` 和发布者提供的 `.fleet` 文件。无需私钥、签名机或逐架按维护键。先确认每台已通过 ST-Link 安装 FleetRecovery，并有可启动且允许接收 OTA 请求的应用。普通应用升级和 SNF2 采集方式不变。

## 先离线核对

在仓库的 `sniffer_storage` 目录，或已解压的独立工具目录中运行。需要 Python 3、OpenSSL 3、C 编译器、make 和 libusb。macOS 如缺少依赖可用 `brew install libusb openssl@3 pkg-config`，必要时先设置 `export OPENSSL="$(brew --prefix openssl@3)/bin/openssl"`。文件名按实际情况替换。

```zsh
make ground_admin ground_ota
python3 -B fleet_ota.py --file r1-test.fleet
```

默认只校验签名、镜像、版本和授权范围，不访问 USB。请核对版本与独立取得的团队公钥指纹。先在隔离单板验证，再用小名单测试。确认各板能重启、可重复升级、能从漏包和断电恢复后才进行全队测试。

## 下面的命令会发射

先停止采集，确认现场只有获准的地面实验机，全部已落地、解除武装、禁止起飞、供电稳定，ST-Link 可用于恢复。进入 OTA 的通知仍会发给当前信道覆盖内的设备，即使名单以外的设备也可能重启等待。停止飞行前不能广播。多台地面站时用 `./ground_ota --list-devices` 查看，并追加 `--device BUS:ADDRESS`。

**名单包**使用发布者签定的地址，按提示输入 `UPDATE 1`（以版本 1 为例）。

```zsh
python3 -B fleet_ota.py --file r1-test.fleet --send
```

**全队包**需要发布者单独签发。先核对，再用 `--send --all` 并按提示输入 `UPDATE ALL 1`。只在地面站当前物理信道发送，不扫描或切换信道。覆盖内安装相同团队公钥、地址在 1–99 且符合版本条件的 Fleet 设备都在授权范围内。0 号不安装。加上 `--all` 无法将名单包扩展为全队包。

```zsh
python3 -B fleet_ota.py --file r1-team.fleet
python3 -B fleet_ota.py --file r1-team.fleet --send --all
```

**本地 ACK 只证明中继发射完成。** 保持供电，逐机核对实际安装版本和应用恢复情况。首测请让维护者按 Boot 仓库的 `Docs/fleet.md` 回读扇区 1。若异常，记录控制台输出和机号，先在隔离单板排查。不要把裸 BIN、旧版 .pkg 或飞控固件改名为 .fleet。
