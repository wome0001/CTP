"""使用标准 7z AES 加密项目归档；口令只在内存中使用，不放入命令行。

保存所需源码、SDK、成果、记录、账号和流水。仅排除可重建环境/编译缓存、
根仓库元数据、归档自身及临时恢复目录。逐文件 SHA 写入加密包内，恢复后复算。
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

import py7zr

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED = {".git", ".venv", "build", "backups", ".restore_check", "_backup_manifest.json"}


# 仅在内存读取单行口令，兼容带 BOM 的文件；不得输出或写入归档清单。
def password_from(path):
    raw = Path(path).read_bytes()
    encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    password = raw.decode(encoding).rstrip("\r\n")
    if not password or "\n" in password or "\r" in password:
        raise ValueError("Passphrase file must contain one nonempty line")
    return password


# 分块计算 SHA-256，避免大文件整体进入内存。
def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


# 枚举需要归档的项目文件并记录哈希；发现链接时停止，防止越界或漏归档。
def inventory():
    rows = []
    for path in sorted(ROOT.rglob("*")):
        rel = path.relative_to(ROOT)
        if rel.parts[0] in EXCLUDED or "__pycache__" in rel.parts or path.suffix == ".pyc":
            continue
        if path.is_symlink() or path.is_junction():
            raise ValueError("Archive input contains a link; inspect it before continuing")
        if path.is_file():
            rows.append({"path": rel.as_posix(), "bytes": path.stat().st_size, "sha256": digest(path)})
    return rows


# 只向空目录恢复；校验成员路径及清单内每个文件的大小和哈希。
def restore(archive, destination, password):
    destination = Path(destination).resolve()
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("Restore destination must be empty")
    destination.mkdir(parents=True, exist_ok=True)
    with py7zr.SevenZipFile(archive, "r", password=password) as bundle:
        # Reject traversal explicitly in addition to py7zr's extraction checks.
        for name in bundle.getnames():
            target = (destination / name).resolve()
            if not target.is_relative_to(destination):
                raise ValueError("Unsafe archive member")
        bundle.extractall(path=destination)
    rows = json.loads((destination / "_backup_manifest.json").read_text(encoding="utf-8"))["files"]
    for row in rows:
        path = (destination / row["path"]).resolve()
        if not path.is_relative_to(destination):
            raise ValueError("Unsafe integrity manifest path")
        if not path.is_file() or path.stat().st_size != row["bytes"] or digest(path) != row["sha256"]:
            raise ValueError("Restored file failed integrity verification")
    return len(rows)


# 创建带加密文件名的归档，并执行解密恢复与输入哈希复核；失败不能视为可恢复。
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("create", "restore"))
    parser.add_argument("--password-file", required=True)
    parser.add_argument("--archive", required=True)
    parser.add_argument("--destination")
    args = parser.parse_args()
    archive = Path(args.archive).resolve()
    password = password_from(args.password_file)
    if args.action == "restore":
        if not args.destination:
            parser.error("restore requires --destination")
        count = restore(archive, args.destination, password)
        print(json.dumps({"restored_files": count, "all_hashes_match": True}))
        return
    if archive.exists():
        raise FileExistsError("Archive already exists; use a new version name")
    if not archive.is_relative_to(ROOT / "backups"):
        raise ValueError("Create archives under this project's backups directory")
    rows = inventory()
    archive.parent.mkdir(parents=True, exist_ok=True)
    filters = [{"id": py7zr.FILTER_LZMA2, "preset": 3}, {"id": py7zr.FILTER_CRYPTO_AES256_SHA256}]
    with py7zr.SevenZipFile(archive, "x", password=password, header_encryption=True, filters=filters) as bundle:
        for row in rows:
            bundle.write(ROOT / row["path"], row["path"])
        bundle.writestr(json.dumps({"files": rows}, ensure_ascii=False, indent=2), "_backup_manifest.json")
    # File names must not be readable without the password.
    try:
        with py7zr.SevenZipFile(archive, "r") as bundle:
            bundle.getnames()
    except py7zr.exceptions.PasswordRequired:
        pass
    else:
        raise ValueError("Encrypted archive headers were not protected")
    check_root = ROOT / ".restore_check"
    check_root.mkdir(exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix="verify_", dir=check_root)).resolve()
    try:
        count = restore(archive, temp, password)
        # Check inputs did not change while creating the snapshot.
        for row in rows:
            if digest(ROOT / row["path"]) != row["sha256"]:
                raise ValueError("Project input changed during backup")
    finally:
        # Deletion stays inside the verified temporary restore boundary.
        if temp.parent != check_root.resolve() or not temp.is_relative_to(ROOT.resolve()):
            raise ValueError("Unsafe restore cleanup target")
        shutil.rmtree(temp)
    report = {"archive": archive.name, "sha256": digest(archive), "bytes": archive.stat().st_size,
              "format": "7z AES-256 with encrypted headers", "files_restored_and_verified": count,
              "all_hashes_match": True, "header_password_required": True,
              "excluded_rebuildable_categories": sorted(EXCLUDED | {"__pycache__", "*.pyc"}),
              "secret_values_and_private_file_names": "omitted; file inventory is inside the encrypted archive"}
    archive.with_suffix(".manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
