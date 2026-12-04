# CTP

Python 期货 CTP 底层接口。主要面向 Linux x64 无图形界面的命令行应用，另提供可选 PyQt6 界面；两种入口共用同一套连接、请求和回调实现。

## 功能与边界

- 交易 SDK 6.7.13 P1、行情 SDK 6.7.13；对照官方头文件覆盖公开 API、SPI、结构、字段及常量。
- 独立 TD/MD 通道；认证、登录、通用请求、查询多段响应、行情/询价订退订、事件队列、超时与断线处理。
- 生产/模拟配置隔离；支持官方 SDK 生产版和评测版模式，按前置类型配置。
- 严格区分本地接受、柜台拒绝、撤单失败和结果未知；不自动重发交易指令，不自动确认结算。
- 扁平模块及关键线程/数据所有权注释，方便嵌入现有量化模型；不包含策略、OMS、账户风控和资金账本。

完整 API 绑定不代表所有柜台业务已验收。已验证 Windows CPython3.12（126项离线测试，含PyQt）及 Ubuntu24.04 x64 / CPython3.12（120通过、6项可选PyQt跳过）的记录保存在加密归档中。生产柜台、Linux桌面GUI及其他发行版未验证。

## 项目结构

| 路径 | 职责 |
| --- | --- |
| `src/ctp/config.py` | 配置、字段容量及环境隔离 |
| `src/ctp/protocol.py` | 请求、事件、错误、回调快照与SPI工厂 |
| `src/ctp/channel.py` | 单通道连接、生命周期及请求关联 |
| `src/ctp/client.py` | 组合TD/MD和事件队列 |
| `src/ctp/diagnostics.py` | 安全异常提示 |
| `src/ctp/locking.py` | Windows/POSIX流水锁 |
| `tools/build_native.py` | 从官方SDK生成并编译绑定 |
| `third_party/openctp/` | BSD许可的SWIG外围参考及来源哈希 |
| `run.py` / `gui.py` | CLI / 可选PyQt6入口 |
| `tests/` | 离线回归；不依赖真实账号 |

## 构建

使用 x64 CPython3.12。Windows需MSVC与Windows SDK；Linux需C++编译器及Python开发头。

从 [SimNow官方入口](https://www.simnow.com.cn/static/apiDownload.action) 获取对应官方API包，将 `v6.7.13_P1_api_trader.zip` 放在项目根目录；该总包内部包含交易和行情的Windows/Linux64版本。公开源码不附明文SDK二进制、账号配置或原始交易记录。完整项目的持口令恢复方式见[恢复说明](docs/restore.md)。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-build.txt
CTP_BUILD_OPT=0 .venv/bin/python tools/build_native.py
.venv/bin/python tools/check_coverage.py
.venv/bin/python tools/check_fields.py
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
```

Windows使用 `.\.venv\Scripts\python.exe` 替换解释器路径，并省略Unix环境变量前缀；可在PowerShell中设 `$env:CTP_BUILD_OPT = '0'`。低内存Linux构建可能还需调整GCC内存参数，实测环境和受限条件见[执行模式](docs/execution_modes.md)。生成的TD/MD扩展必须与各自SDK、操作系统及Python ABI配套，不能只替换动态库。

## 运行

复制 `config/simnow.local.example.json` 为本地配置并填写配套参数。普通SimNow及CTPTEST评测前置的SDK模式不同，以提供方确认的要求为准；不要把模拟账号一概等同于生产版SDK模式。账号和流水文件不会进入公开Git。

```bash
python run.py --mode cli --environment simnow --config config/simnow.local.json --seconds 60
```

GUI为可选依赖，命令行不会导入PyQt：

```bash
python -m pip install -r requirements-gui.txt
python run.py --mode gui
```

未指定 `--request` 时只连接与监视。显式的 `--request Req... --channel td|md --fields fields.json` 会发送所选SDK请求；交易业务结果须读取异步回报，不以返回0判定成交。图形界面提供行情订阅、限价开平仓、委托查询、成交查询及撤单；交易结果以柜台回报为准。新界面尚未进行真实柜台联测。

## 文档与恢复

- [开发设计说明书](docs/CTP开发设计说明书.md)
- [操作说明手册](docs/CTP操作说明手册.md)
- [模块及线程设计](docs/design.md)
- [异常与交易指令提示](docs/errors.md)
- [CLI和PyQt执行模式](docs/execution_modes.md)
- [成熟参考实现](docs/research.md)
- [完整加密归档与恢复](docs/restore.md)

`backups/` 保存AES-256加密且文件头加密的完整项目归档和恢复验证摘要，口令独立保管；不在仓库内。原始SDK、运行包、验收和私密配置均在归档内，上传前已实际解密并逐文件比对。可重建虚拟环境及编译缓存不归档。

第三方参考的原始许可和版本保存在 `third_party/openctp/LICENSE` 与 `SOURCE.json`；Python GUI及其他依赖沿用各自上游许可。
