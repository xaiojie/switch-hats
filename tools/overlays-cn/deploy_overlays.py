#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通过 Switch Link FTP 一键部署 Ultrahand 2.6.4 + 全套最新中文特斯拉插件。

特性：
  1. 自动发现 Switch IP（支持 Switch Link UDP 28771 广播 / find_switch.py / --host）
  2. 部署前自动备份主机上即将被覆盖或清理的旧文件到 downloads/overlays-backup/pre-deploy-<时间戳>/
  3. 逐文件上传并立即 RETR 回读校验 SHA256
  4. 自动清理被新版中文插件替代的 6 个旧英文文件名 .ovl，避免菜单里出现重复项
  5. 绝不覆盖 config/ultrahand/config.ini、theme.ini 及各插件自有 config.ini

用法：
  python3 tools/overlays-cn/deploy_overlays.py --dry-run
  python3 tools/overlays-cn/deploy_overlays.py
  python3 tools/overlays-cn/deploy_overlays.py --host 192.168.10.13
"""

import argparse
import datetime
import ftplib
import hashlib
import io
import json
import socket
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
STAGED_DIR = REPO_ROOT / "downloads" / "overlays-update" / "sd-staged"
BACKUP_ROOT = REPO_ROOT / "downloads" / "overlays-backup"
FIND_SWITCH_DIR = REPO_ROOT / "research" / "dst-mods"

OBSOLETE_OVLS = [
    "/sdmc:/switch/.overlays/ovlEdiZon.ovl",
    "/sdmc:/switch/.overlays/ovlSysmodules.ovl",
    "/sdmc:/switch/.overlays/Status-Monitor-Overlay.ovl",
    "/sdmc:/switch/.overlays/ldnmitm_config.ovl",
    "/sdmc:/switch/.overlays/sys-clk-overlay.ovl",
    "/sdmc:/switch/.overlays/sys-patch-overlay.ovl",
]


def discover_via_udp(timeout=3.0):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    except OSError:
        pass
    try:
        sock.bind(("", 28771))
        sock.settimeout(timeout)
        data, addr = sock.recvfrom(4096)
        info = json.loads(data.decode("utf-8", "replace"))
        return addr[0], int(info.get("ftp_port", 5000))
    except Exception:
        return None
    finally:
        sock.close()


def discover_host(explicit_host, explicit_port):
    if explicit_host:
        return explicit_host, explicit_port or 5000
    hit = discover_via_udp()
    if hit:
        print(f"[发现主机] {hit[0]}:{hit[1]}（来源：Switch Link UDP 广播）")
        return hit
    sys.path.insert(0, str(FIND_SWITCH_DIR))
    import find_switch  # noqa: E402

    host, port, source = find_switch.discover(
        explicit=None, port=explicit_port or 5000, verbose=True
    )
    find_switch.save_cache(host, port)
    print(f"[发现主机] {host}:{port}（来源：{source}）")
    return host, port


def connect_ftp(host, port):
    ftp = ftplib.FTP()
    ftp.connect(host, port, timeout=20)
    ftp.login("anonymous", "")
    ftp.set_pasv(True)
    return ftp


def ensure_remote_dir(ftp, remote_dir):
    parts = [p for p in remote_dir.split("/") if p]
    cur = ""
    for part in parts:
        cur = f"{cur}/{part}"
        if part.endswith(":"):
            continue
        try:
            ftp.mkd(cur)
        except ftplib.error_perm:
            pass


def iter_staged_files(staged_dir):
    if not staged_dir.is_dir():
        raise FileNotFoundError(f"未找到待部署目录：{staged_dir}")
    for path in sorted(staged_dir.rglob("*")):
        if path.is_file() and path.name != ".DS_Store":
            rel = path.relative_to(staged_dir).as_posix()
            yield path, f"/sdmc:/{rel}"


def backup_existing(ftp, files):
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = BACKUP_ROOT / f"pre-deploy-{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    targets = [remote for _, remote in files] + OBSOLETE_OVLS
    backed_up = 0
    for remote_path in sorted(set(targets)):
        buf = io.BytesIO()
        try:
            ftp.retrbinary(f"RETR {remote_path}", buf.write)
        except ftplib.error_perm:
            continue
        rel = remote_path.removeprefix("/sdmc:/")
        dst = backup_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(buf.getvalue())
        backed_up += 1
    print(f"[自动备份] 已备份 {backed_up} 个现有文件到：{backup_dir}")
    return backup_dir


def push_all(ftp, staged_dir, skip_backup=False):
    files = list(iter_staged_files(staged_dir))
    total_bytes = sum(p.stat().st_size for p, _ in files)
    if not skip_backup:
        backup_existing(ftp, files)

    print(f"\n准备推送 {len(files)} 个文件（共 {total_bytes / 1024 / 1024:.2f} MB）...")
    created_dirs = set()
    for idx, (local_path, remote_path) in enumerate(files, 1):
        remote_dir = remote_path.rsplit("/", 1)[0]
        if remote_dir not in created_dirs:
            ensure_remote_dir(ftp, remote_dir)
            created_dirs.add(remote_dir)

        data = local_path.read_bytes()
        local_sha = hashlib.sha256(data).hexdigest()

        ftp.storbinary(f"STOR {remote_path}", io.BytesIO(data), blocksize=32768)

        back = io.BytesIO()
        ftp.retrbinary(f"RETR {remote_path}", back.write)
        remote_sha = hashlib.sha256(back.getvalue()).hexdigest()
        if remote_sha != local_sha:
            raise RuntimeError(
                f"SHA256 校验失败：{remote_path} local={local_sha} remote={remote_sha}"
            )
        print(f"  [{idx:02d}/{len(files):02d}] OK  {len(data):>8d} B  {remote_path}")

    print("\n清理已被新版中文插件替代的旧英文 .ovl（避免菜单重复）：")
    for old_path in OBSOLETE_OVLS:
        try:
            ftp.delete(old_path)
            print(f"  [DEL]  {old_path}")
        except ftplib.error_perm:
            print(f"  [SKIP] {old_path}（不存在）")

    print("\n全部推送、SHA256 校验与旧文件清理完成！")
    print("请重启 Switch（重新进入虚拟系统 EMUMMC），使新版 nx-ovlloader 与后台模块生效。")


def main():
    ap = argparse.ArgumentParser(description="部署 Ultrahand 2.6.4 + 全套最新中文特斯拉插件")
    ap.add_argument("--host", help="Switch IP（留空则自动发现）")
    ap.add_argument("--port", type=int, default=5000, help="FTP 端口，默认 5000")
    ap.add_argument("--source", type=Path, default=STAGED_DIR, help="待部署根目录")
    ap.add_argument("--dry-run", action="store_true", help="仅预览文件清单，不连接 Switch")
    ap.add_argument("--skip-backup", action="store_true", help="跳过部署前自动备份")
    args = ap.parse_args()

    files = list(iter_staged_files(args.source))
    if args.dry_run:
        total = sum(p.stat().st_size for p, _ in files)
        print(f"待部署来源：{args.source}")
        print(f"将上传 {len(files)} 个文件（{total / 1024 / 1024:.2f} MB）：")
        for lp, rp in files:
            print(f"  {lp.stat().st_size:>8d} B  {rp}")
        print("\n将清理的旧英文重名插件：")
        for old in OBSOLETE_OVLS:
            print(f"  {old}")
        return 0

    host, port = discover_host(args.host, args.port)
    ftp = connect_ftp(host, port)
    try:
        push_all(ftp, args.source, skip_backup=args.skip_backup)
    finally:
        try:
            ftp.quit()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"错误：{exc}", file=sys.stderr)
        sys.exit(1)
