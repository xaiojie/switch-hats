#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通过 Switch Link FTP 部署或卸载 Switch Frame Tap（带 SHA256 回读校验）。

用法：
  python3 tools/switch-frame-tap/deploy_ftp.py --dry-run      # 仅预览要写入的文件清单
  python3 tools/switch-frame-tap/deploy_ftp.py                # 自动发现 Switch IP 并推送 + SHA256 校验
  python3 tools/switch-frame-tap/deploy_ftp.py --host 192.168.10.3
  python3 tools/switch-frame-tap/deploy_ftp.py --remove       # 从 SD 卡完整移除 Switch Frame Tap
"""

import argparse
import ftplib
import hashlib
import io
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOURCE = REPO_ROOT / "downloads" / "switch-frame-tap" / "switch-sd"
FIND_SWITCH_DIR = REPO_ROOT / "research" / "dst-mods"

REMOVE_PATHS = [
    "/sdmc:/atmosphere/contents/0100000000000C20",
    "/sdmc:/atmosphere/contents/0100000000000C21",
    "/sdmc:/config/switch-frame-tap",
    "/sdmc:/switch/switch-frame-tap",
    "/sdmc:/switch/.overlays/switch-frame-tap.ovl",
]


def discover_host(explicit_host, explicit_port):
    sys.path.insert(0, str(FIND_SWITCH_DIR))
    import find_switch  # noqa: E402

    host, port, source = find_switch.discover(
        explicit=explicit_host, port=explicit_port or 5000, verbose=True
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
    if not parts:
        return
    cur = ""
    for part in parts:
        cur = f"{cur}/{part}"
        if part.endswith(":"):
            continue
        try:
            ftp.mkd(cur)
        except ftplib.error_perm:
            pass


def iter_local_files(source_dir):
    if not source_dir.is_dir():
        raise FileNotFoundError(f"未找到解包目录：{source_dir}")
    for path in sorted(source_dir.rglob("*")):
        if path.is_file() and path.name != ".DS_Store":
            rel = path.relative_to(source_dir).as_posix()
            yield path, f"/sdmc:/{rel}"


def push_all(ftp, source_dir):
    files = list(iter_local_files(source_dir))
    total_bytes = sum(p.stat().st_size for p, _ in files)
    print(f"准备推送 {len(files)} 个文件（共 {total_bytes / 1024 / 1024:.2f} MB）...")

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
                f"校验失败：{remote_path} local={local_sha} remote={remote_sha}"
            )
        print(f"  [{idx:02d}/{len(files):02d}] OK  {len(data):>8d} B  {remote_path}")

    print("\n全部推送并 SHA256 回读校验通过！请重启 Switch 使 sysmodule 生效。")


def remove_tree(ftp, remote_path):
    try:
        ftp.delete(remote_path)
        print(f"  [DEL FILE] {remote_path}")
        return
    except ftplib.error_perm:
        pass

    try:
        entries = ftp.nlst(remote_path)
    except ftplib.error_perm:
        print(f"  [SKIP]     {remote_path}（不存在）")
        return

    for entry in entries:
        name = entry.rstrip("/").rsplit("/", 1)[-1]
        if name in (".", ".."):
            continue
        child = entry if entry.startswith("/") else f"{remote_path.rstrip('/')}/{name}"
        if child.rstrip("/") == remote_path.rstrip("/"):
            continue
        remove_tree(ftp, child)

    try:
        ftp.rmd(remote_path)
        print(f"  [DEL DIR]  {remote_path}")
    except ftplib.error_perm as exc:
        print(f"  [WARN]     删除目录失败 {remote_path}: {exc}")


def main():
    parser = argparse.ArgumentParser(description="通过 FTP 部署/卸载 Switch Frame Tap")
    parser.add_argument("--host", help="Switch IP（留空则自动发现）")
    parser.add_argument("--port", type=int, default=5000, help="FTP 端口，默认 5000")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE, help="解包后的 switch-sd 目录")
    parser.add_argument("--dry-run", action="store_true", help="仅列出要写入的路径，不连接 Switch")
    parser.add_argument("--remove", action="store_true", help="从 SD 卡移除 Switch Frame Tap")
    args = parser.parse_args()

    if args.dry_run:
        if args.remove:
            print("将移除以下路径：")
            for p in REMOVE_PATHS:
                print(f"  {p}")
            return 0
        files = list(iter_local_files(args.source))
        total = sum(p.stat().st_size for p, _ in files)
        print(f"来源目录：{args.source}")
        print(f"共 {len(files)} 个文件（{total / 1024 / 1024:.2f} MB）：")
        for local_path, remote_path in files:
            print(f"  {local_path.stat().st_size:>8d} B  {remote_path}")
        return 0

    host, port = discover_host(args.host, args.port)
    ftp = connect_ftp(host, port)
    try:
        if args.remove:
            print("开始从 SD 卡移除 Switch Frame Tap...")
            for path in REMOVE_PATHS:
                remove_tree(ftp, path)
            print("移除完成，重启 Switch 后生效。")
        else:
            push_all(ftp, args.source)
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
