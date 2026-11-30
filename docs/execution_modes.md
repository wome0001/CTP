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

界面只承担：选择配置和环境、连接/退出、行情订阅/取消、输入官方 Req 方法名和 JSON 字段、观察回调和异常提示。界面不是账户风控/策略/订单管理系统，未暗中补入上层业务。当前不提供持仓终端和成交账本。

耗时操作由单个后台执行器串行执行；PyQt 主线程通过信号和定时器显示结果，SDK 回调不操作控件。关闭窗口会先取消未完成连接等待、释放客户端，再销毁窗口；失败提示保留未知结果边界。

Windows 截图与控件测试仅证明界面离线行为，不能代替 Linux 桌面或账户联测。验证状态以项目状态和对应 evidence 为准。

参考：[Python 文件锁文档](https://docs.python.org/3/library/fcntl.html)、[PyQt6 上游发行](https://pypi.org/project/PyQt6/)、[SWIG Python 绑定文档](https://www.swig.org/Doc4.3/Python.html)。
