# 命令行与 PyQt6 执行模式

## Linux 无图形界面

默认 CLI，只依赖标准库和本项目原生 CTP 绑定，不导入 PyQt。现有官方总包内同时包含 Linux x64 SDK；构建脚本按执行操作系统选择 Windows DLL/LIB 或 Linux SO/头文件。Linux 需已有 C++ 编译器、CPython 开发头和对应系统运行库。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-build.txt
.venv/bin/python tools/build_native.py
.venv/bin/python tools/check_coverage.py
.venv/bin/python tools/check_fields.py
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
.venv/bin/python run.py --mode cli --environment simnow --config config/simnow.local.json --seconds 60
```

不安装 `requirements-gui.txt` 仍能运行 CLI；可选图形测试会明确 skip。`python -S run.py --help` 不需要任何 site-packages。无 DISPLAY/Wayland 的 Linux 若显式选 GUI，会提前提示使用 CLI，避免直接进入 Qt 显示连接初始化。

通用指令：显式使用 `--request Req... --channel td|md --fields 请求字段.json`。未指定 --request 时仅连接与监视，不主动发送业务请求。交易请求必须填写完整 SDK 字段；命令不会把请求返回 0 当作成交。

## 有图形界面的系统

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-gui.txt
.\.venv\Scripts\python.exe run.py --mode gui
```

Linux 桌面使用同一条 `python run.py --mode gui`，另需可用显示会话、Qt 平台运行库和字体。PyQt6 为用户明确指定的可选依赖，核心模块不依赖它。

界面提供连接、行情订退与显示、限价开平仓、委托撤单、委托及成交查询和通用请求入口；详见下方图形交易界面。界面不是账户风控、策略或完整订单管理系统；成交表不是持久成交账本，当前也不提供完整持仓终端。

耗时操作由单个后台执行器串行执行；PyQt 主线程通过信号和定时器显示结果，SDK 回调不操作控件。关闭窗口会先取消未完成连接等待、释放客户端，再销毁窗口；失败提示保留未知结果边界。

Windows 截图与控件测试仅证明界面离线行为，不能代替 Linux 桌面或账户联测。验证状态以项目状态和对应 evidence 为准。

参考：[Python 文件锁文档](https://docs.python.org/3/library/fcntl.html)、[PyQt6 上游发行](https://pypi.org/project/PyQt6/)、[SWIG Python 绑定文档](https://www.swig.org/Doc4.3/Python.html)。


## 图形交易界面

顶部菜单提供连接与视图入口；填写环境及本地配置后手动连接。输入合约订阅行情，双击行情可带入合约和交易所；如行情不含交易所，须手动选择。左侧选择买卖、开仓/平仓/平今/平昨、限价和手数，确认后提交。选择委托表中有交易所编号的可撤委托并确认撤单；可手动查询委托和成交。请求被本地 API 接受不等于柜台接受或成交。断线后报价清空，委托需重新查询；出现状态冲突时须核对柜台。结算不自动确认。

Linux 桌面需要适配的 Python、PyQt6、图形会话及 Linux CTP 扩展和动态库；Windows 编译的原生扩展不能复制到 Linux 使用。本次新版 GUI 的 Linux 桌面与柜台业务尚未联测。
