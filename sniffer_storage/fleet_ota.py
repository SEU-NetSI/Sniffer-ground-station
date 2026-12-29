#!/usr/bin/env python3
"""Verify a DCF1 list or DCA1 all-fleet file offline. --send prompts once on an isolated bench."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import zlib


HERE = Path(__file__).resolve().parent
EXE = ".exe" if os.name == "nt" else ""
OTA = HERE / ("ground_ota" + EXE)
ADMIN = HERE / ("ground_admin" + EXE)
OPENSSL = os.environ.get("OPENSSL", "openssl")


def verify(data, public, tmp):
    if not 160 + 90 <= len(data) <= 160 + 131072 - 32:
        raise ValueError("批量升级包大小不正确")
    ticket, pkg = data[:160], data[160:]
    size, crc, tag, rev, mask, image_sig, ticket_sig = struct.unpack("<II4sI16s64s64s", ticket)
    ids = [i for i in range(128) if mask[i // 8] & (1 << (i % 8))]
    footer = struct.unpack("<4sIII", pkg[-80:-64])
    all_devices = tag == b"DCA1" and not ids
    listed = tag == b"DCF1" and 1 <= len(ids) <= 50 and 1 <= ids[0] and ids[-1] <= 99
    if (not (all_devices or listed) or not rev or size != len(pkg) or crc != zlib.crc32(pkg)
            or image_sig != pkg[-64:] or footer != (b"DCK1", 0x08020000, size - 80, rev)):
        raise ValueError("升级包、地址列表或版本与授权信息不符")
    sp, pc = struct.unpack_from("<II", pkg)
    ram = ((0x20000000, 0x20020000), (0x24000000, 0x24080000),
           (0x30000000, 0x30048000), (0x38000000, 0x38010000))
    if (sp % 8 or not any(lo < sp <= hi for lo, hi in ram) or not pc & 1
            or not 0x08020008 <= (pc & ~1) <= 0x08020000 + size - 82):
        raise ValueError("镜像向量与二级 Boot 分区不匹配")
    key = tmp / "public.pem"
    key.write_bytes(public.read_bytes())
    der = subprocess.check_output([OPENSSL, "pkey", "-pubin", "-in", key, "-outform", "DER"])
    if len(der) != 44 or not der.startswith(bytes.fromhex("302a300506032b6570032100")):
        raise ValueError("要求团队 Ed25519 公钥")
    if b"DCKFH743" + der[-32:] not in pkg[:-80]:
        raise ValueError("未找到与团队公钥匹配的批量升级版 H743 二级 Boot 标记")
    msg, sig = tmp / "message", tmp / "signature"
    for payload, signature in ((ticket[:96], ticket_sig), (pkg[:-64], image_sig)):
        msg.write_bytes(payload)
        sig.write_bytes(signature)
        subprocess.run([OPENSSL, "pkeyutl", "-verify", "-pubin", "-inkey", key,
                        "-rawin", "-in", msg, "-sigfile", sig], check=True, stdout=subprocess.DEVNULL)
    print("授权和镜像签名通过，公钥 SHA-256", hashlib.sha256(der).hexdigest())
    if all_devices:
        print(f"DCA1 二级 Boot 版本 {rev}，当前信道覆盖内使用同一公钥的所有 Fleet Deck，地址 1–99。")
        print("地址 0 和未配置设备不参与安装。广播前请确认现场没有其他组使用同一公钥的设备。")
    else:
        print(f"DCF1 二级 Boot 版本 {rev}，共 {len(ids)} 个授权地址：", *ids)
    return rev, all_devices


def relay(requested):
    listing = subprocess.check_output([OTA, "--list-devices"], text=True)
    devices = re.findall(r"^device=(\d+:\d+) ", listing, flags=re.M)
    if requested is None and len(devices) == 1:
        return devices[0]
    if requested is None or devices.count(requested) != 1:
        raise ValueError("请连接一台地面站或用 --device 选择唯一的 BUS:ADDRESS。当前可见 " +
                         (", ".join(devices) or "无"))
    return requested


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--file", type=Path, required=True, help="带签名的 .fleet 文件")
    parser.add_argument("--public", type=Path, default=HERE / "fleet-public.pub")
    parser.add_argument("--legacy-usb", action="store_true", help="仅用于支持 UTXD v1 诊断的旧地面站，启用本机 USB 回显同步")
    parser.add_argument("--device", help="USB BUS:ADDRESS，多台中继时必填")
    parser.add_argument("--confirm-stage1", type=int, help="额外核对版本，仍需人工确认")
    parser.add_argument("--send", action="store_true", help="确认后广播，默认仅离线验证")
    parser.add_argument("--all", action="store_true", help="发送 DCA1 全队包时必填，不能扩展 DCF1 名单")
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        tmp = Path(folder)
        data = args.file.read_bytes()
        revision, all_devices = verify(data, args.public, tmp)
        if args.all and not all_devices:
            parser.error("--all 只适用于已签名的 DCA1 全队包，无法扩大名单范围")
        if all_devices and args.send and not args.all:
            parser.error("发送 DCA1 全队包必须显式指定 --all")
        if args.confirm_stage1 is not None and args.confirm_stage1 != revision:
            parser.error("指定的版本与签名版本不一致")
        if not args.send:
            print("仅完成离线验证。没有打开 USB 或发出广播。")
            return
        if not sys.stdin.isatty():
            parser.error("请在交互式终端运行并手动确认")
        # All checks and the final transfer use the same verified snapshot.
        snapshot = tmp / "verified.fleet"
        snapshot.write_bytes(data)
        ota = [OTA, "--image-type", "fleet", "--file", snapshot, "--confirm-stage1", str(revision)]
        if all_devices:
            ota.append("--all")
        admin = [ADMIN, "--command", "ota"]
        for command in (ota, admin):
            if args.legacy_usb:
                command.append("--legacy-usb")
            subprocess.run([*command, "--dry-run"], check=True, stdout=subprocess.DEVNULL)
        device = relay(args.device)
        print(f"USB 地面站 {device}。进入 OTA 的命令会广播给当前信道的所有设备，未列入名单的设备也可能重启。")
        print("仅限隔离台架，确认全部已落地、解除武装、禁止起飞、供电稳定，且现场地址唯一。")
        print("请核对各板已安装支持批量升级的 Recovery。旧版可能只进入等待，同版或更高版会拒绝安装。")
        phrase = f"UPDATE ALL {revision}" if all_devices else f"UPDATE {revision}"
        if input(f"确认授权本次广播，请输入 {phrase} 并回车：").strip() != phrase:
            raise ValueError("已取消，未发送")
        if relay(args.device) != device:
            raise ValueError("地面站已变化")
        link = ["--device", device, "--timeout-ms", "2500"]
        subprocess.run([*admin, *link], check=True)
        time.sleep(1)
        # Forward the operator's single explicit approval to ground_ota.
        approval = (phrase + "\n").encode("ascii") if all_devices else b"YES\n"
        subprocess.run([*ota, *link], input=approval, check=True)
        print("地面站已完成本地发送。请逐板核对安装和启动结果，地面站 ACK 仅确认发射。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, EOFError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
