# 完整项目恢复

公开目录包含 Python 源码、配置模板、构建脚本和通用文档。敏感配置、流水、原始验收资料、官方 SDK 原件、已生成的运行包与受支持历史资料保存在 `backups/` 的标准加密 7z 包内；不是因为敏感而省略。

归档采用 AES-256 和文件头加密，口令不在仓库或归档中。口令由所有者单独保管；没有口令不能恢复受保护内容。普通 7-Zip 工具也可以解密，不依赖本机路径或账号。

## 使用 Python 恢复并逐文件验证

```bash
python -m pip install -r requirements-backup.txt
python tools/archive_project.py restore \
  --archive backups/ctp_project_20261130.7z \
  --password-file /path/to/your/passphrase-file \
  --destination /path/to/empty-restore-directory
```

Windows PowerShell 使用同样参数，可写成一行。口令从本地文件在进程内读取，不通过命令参数传入真实值。目标目录必须为空；恢复后根据加密包内 `_backup_manifest.json` 逐文件核对大小和 SHA-256。

## 包含和排除的内容

- 包含：源码、第三方参考与许可证、原始 SDK/帮助包、实际依赖清单、文档、交接、既往验收记录和失败证据、运行包、账号配置、流水、历史候选。
- 排除：可重建 `.venv`、编译缓存 `build`、`__pycache__`/`.pyc`、根 Git 元数据、归档自身和临时解密检查目录。公开 Git 提交及归档哈希另行保留。
- 不备份机器外的登录令牌、Git 凭据或恢复口令；它们不是本项目归档内容，也不能混入仓库。

恢复后先离线构建/检查。任何生产连接或模拟交易仍由操作者明确授权；恢复本身不应自动启动连接、确认结算或重放历史委托。

归档和逐文件实际恢复检查结果见 `backups/*.manifest.json`。原始金融账户/交易记录不以明文方式放入公开仓库，公共文档中的对应历史链接统一指向这里的恢复入口。

私密恢复资料应放在独立空目录，公开 Git 保持当前维护代码和公开清单；不要直接将解密目录整体提交公开仓库。`_backup_manifest.json` 是恢复校验元数据，再次备份时会自动排除旧副本并生成新的加密清单，支持恢复后继续归档。
