# CTP 设计实现说明书

版本：2026-12-04　状态：文档已通过限定范围的独立审查，详细记录保存于本地加密项目归档，参见[恢复说明](restore.md)。本文记录现有实现，不承诺未验证的业务行为。需求、可复核条件和验证边界见 [CTP 需求规格说明书](CTP需求规格说明书.md)。

## 1. 架构与职责

```mermaid
flowchart TD
  A[量化程序] --> C[CtpClient]
  B[run.py 命令行] --> C
  G[gui.py 可选 PyQt6] --> C
  C --> T[交易 Channel]
  C --> M[行情 Channel]
  T --> N[TD SWIG 绑定及官方库]
  M --> P[MD SWIG 绑定及官方库]
  T --> Q[有界事件队列]
  M --> Q
  Q --> A
  Q --> B
  Q --> G
```

| 文件 | 职责 |
| --- | --- |
| [src/ctp/config.py](../src/ctp/config.py) | 配置校验、环境标签、账户流水路径。 |
| [src/ctp/locking.py](../src/ctp/locking.py) | Windows/POSIX 流水目录排他锁。 |
| [src/ctp/client.py](../src/ctp/client.py) | 双通道组合、事件队列、溢出标记和统一生命周期。 |
| [src/ctp/channel.py](../src/ctp/channel.py) | 原生 API 生命周期、登录、请求管理、订阅意图与回调状态。 |
| [src/ctp/protocol.py](../src/ctp/protocol.py) | 请求句柄、异常、事件、原生字段拷贝和 SPI 回调工厂。 |
| [src/ctp/diagnostics.py](../src/ctp/diagnostics.py) | 生成异常与错误提示，保留原始事件供调用方核查。 |
| [run.py](../run.py)、[gui.py](../gui.py) | CLI、可选 PyQt6 界面；共享同一底层客户端。 |
| [tools/build_native.py](../tools/build_native.py)、[tools/check_coverage.py](../tools/check_coverage.py)、[tools/check_fields.py](../tools/check_fields.py) | 分别构建绑定及对 SDK 的声明和字段检查。 |

## 2. 原生绑定和构建

官方总包 `v6.7.13_P1_api_trader.zip` 是构建输入；交易使用 6.7.13 P1，行情使用 6.7.13，各自使用匹配头文件与库。绑定参考 [third_party/openctp](../third_party/openctp/)；其许可证与来源随项目保留。SWIG 分别生成模块，不跨 TD/MD 共用原生结构对象。公开接口、回调、结构字段和常量由脚本对照对应头文件，不依赖逐个手写包装；检查输出针对指定 SDK 和检查脚本，而非自动证明柜台业务。

固定数组文本按 GB18030 解码和编码，写入检查容量并保留末尾 NUL；结算单 `Content` 以字节返回，按响应顺序合并后再按实际编码解码。五腿组合标志按定长 ASCII 代码处理。Linux 扩展通过 `$ORIGIN` 寻找同目录官方动态库；Windows `.pyd`、Linux `.so` 和 Python ABI 不可互换。

重建步骤、依赖及平台细节见 [执行模式](execution_modes.md) 和 [已有开发说明](CTP开发设计说明书.md)。下列构建和测试步骤不连接 CTP；其中 pip 默认可能联网，离线环境须事先备齐依赖并配置本地 wheel 来源：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-build.txt
CTP_BUILD_OPT=0 .venv/bin/python tools/build_native.py
.venv/bin/python tools/check_coverage.py
.venv/bin/python tools/check_fields.py
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
```

`CTP_BUILD_OPT` 可选 0、1、2，默认 1；0 曾用于 Linux 低内存构建，但所需工具链和内存依平台而异。覆盖脚本会写入证据目录，重跑前应保留需追溯的既有证据。安装 GUI 需另装 `requirements-gui.txt`；无桌面 CLI 不导入 PyQt。

## 3. 配置与隔离

`CtpConfig.load(path, environment=...)` 接受项目英文键及部分旧中文别名；支持环境、经纪商、用户、口令、TD/MD 前置、AppID、AuthCode、产品信息、SDK 模式与流水根目录。必填字段、AppID/AuthCode 成对、GB18030 字节容量、`tcp://host:port`、布尔值及环境一致性在创建时检查。相对 `flow_root` 以配置文件目录解析。

`environment` 是应用隔离标签，不检测实际柜台真伪；`sdk_production_mode` 是 SDK 工厂的独立开关，不可直接等同真实/模拟标签。各柜台应按其提供的配套资料配置。本项目先前 CTPTEST 评测前置使用过评测模式，不能推广到其他服务。账户目录为环境加账号组合摘要，TD/MD 各持独占锁；流水可能包含敏感信息，不能公开。示例字段与操作参阅 [操作手册](CTP操作说明手册.md)，不得复制真实凭据到归档文档。

## 4. 生命周期、线程和回调

`CtpClient.start()` 依次启动 TD、MD，启动失败释放已创建资源；`close()` 先 MD 后 TD。每个 `Channel` 对象只启动一次，调用者分别使用 `wait_ready()` 等待就绪。连接时 TD 若配置认证码先认证再登录，否则登录；MD 登录。`OnFrontDisconnected` 清除就绪与登录快照，未完成请求进入结果可能未知的失败状态。后续连接回调触发登录，MD 登录后按批恢复内存中的订阅意图；这不是交易指令重发，也不保证恢复后的行情新鲜。

状态锁保护通道状态和请求表；生命周期锁串行化 Init/Release。不能在 SDK 回调线程等待 `Request.wait()` 或调用 `close()`；释放 SDK 时不持回调需要的状态锁。原生回调参数在返回 SDK 前通过 `copy_value()` 复制到 Python 值，并由 SPI 工厂自动转发。指定 `CThostFtdcSpecificInstrumentField.reserve1` 的旧无效字段解码失败时才设为 `None`，其他解码故障继续暴露。事件包含通道、回调名、复制的数据和本机接收时间；接收时间不等于交易所事件时间。数据可能含账号信息，消费方保存或输出前需脱敏。

事件队列默认容量 100000；入队溢出设置共享标记并触发故障，后续受管理请求停止，必须关闭并核对柜台。消费者必须持续及时消费。多个消费者共享一个队列会竞争事件，不能假设每个消费者均收到完整流；需要广播时由上层实现。

## 5. 请求、行情和交易语义

`channel.field(class_name, values)` 构造本通道字段；`channel.request(method, values, expect_response=...)` 按 SDK 签名构造结构和分配请求号。查询有本地 1.05 秒间隔与默认 1024 条待响应上限；超限直接报错，不在底层自动重试。响应按请求号和预期回调名（或 `OnRspError`）匹配，末段完成 `Request.wait()`；超时移除等待项，迟到回报仍可能进入事件流。`channel.call()` 为非生命周期原生调用保留入口；更复杂的原生调用须遵守 SDK 类型及生命周期要求。

行情 `md.subscribe([...], for_quote=False, unsubscribe=False)` 使用不带交易所后缀的 ASCII 原始合约 ID；每批 1–500 个，每个最多 80 字节。字符串和字节串均可，逐合约订阅响应及 `OnRtnDepthMarketData` 是独立事件。行情字段中的 `TradingDay`、`ActionDay`、`UpdateTime`、`UpdateMillisec` 应按柜台和交易所实际含义处理；夜盘交易日与自然日可能不同，本地接收时间不能代替交易所时间。策略必须自行判定订阅后的新鲜度和有效价、盘口及涨跌停。

| 阶段 | 含义与上层责任 |
| --- | --- |
| `ReqOrderInsert`/`ReqOrderAction` 返回 0 | 原生 API 本地接受；既不证明柜台接受也不证明成交或撤销。 |
| `OnRspOrderInsert`、`OnErrRtnOrderInsert` | 结合请求身份和错误识别报单拒绝；原始消息和错误码需要保留。 |
| `OnRtnOrder`、`OnRtnTrade` | 委托和成交异步到达，顺序不可假定；按交易日、会话、委托及交易所编号关联，并查询交叉核对。 |
| `OnRspOrderAction`、`OnErrRtnOrderAction` | 撤改单失败不代表原单终结；仍需检查委托及成交。 |
| 断线、超时、队列溢出、回调失败 | 结果可能未知；停止相关指令，重新核对委托、成交、持仓后再由授权主体决定。 |

底层不提供持久化订单账本或跨进程幂等恢复，不自动确认结算，不自动重发交易指令。TD 订阅 `THOST_TERT_RESUME`，回放可能包含其他业务历史；不得把未关联事件当成当前订单结果，也不能忽略无法归属的风险。GUI 使用当前登录会话、最大委托号和本进程高水位生成编号；不构成跨进程/重启的完整订单管理保障。

### GUI 当前使用的限价和撤单字段

以下是 `gui.py` 的实际字段和值，供对照 SDK 复现，不是对所有交易所、合约和柜台的通用许可。调用方须先确认合约、价格最小变动、涨跌停、手数、账户权限、可平持仓和结算状态，并遵守当次授权。GUI 的 `OrderRef` 从登录返回 `MaxOrderRef`、本进程高水位和时间构造起始值，在 TD 锁内按会话递增，失败也不复用；这不解决跨进程唯一性。

| 报单字段 | GUI 当前取值或来源 |
| --- | --- |
| `BrokerID`、`InvestorID`、`UserID` | 配置中的经纪商和用户标识。 |
| `InstrumentID`、`ExchangeID`、`OrderRef` | 用户输入的原始合约、选择的交易所、当前会话生成的编号。 |
| `OrderPriceType`、`LimitPrice`、`VolumeTotalOriginal` | `"2"`（限价）、用户输入价格及手数。 |
| `Direction` | `"0"` 买、`"1"` 卖。 |
| `CombOffsetFlag` | `"0"` 开仓、`"1"` 平仓、`"3"` 平今、`"4"` 平昨；具体交易所规则需独立确认。 |
| `CombHedgeFlag` | `"1"`，投机标志。 |
| `TimeCondition`、`VolumeCondition`、`MinVolume` | `"3"`、`"1"`、`1`，分别为当日有效、任意成交量和最小成交量。 |
| `ContingentCondition`、`ForceCloseReason` | `"1"` 立即、`"0"` 非强平。 |
| `IsAutoSuspend`、`UserForceClose` | 均为 `0`。 |

GUI 撤单 `ReqOrderAction` 使用配置中的 `BrokerID`、`InvestorID`、`UserID`，以及已选委托的 `InstrumentID`、`ExchangeID`、`OrderSysID`，`ActionFlag="0"` 表示删除。界面要求 `OrderStatus` 为 `"1"` 或 `"3"` 且有交易所编号，发撤前需用户确认；提交后仍须核对撤单回报及最终委托、成交。当前界面以 `(FrontID, SessionID, OrderRef)` 组织委托行；跨会话和跨交易日核对还须结合 `TradingDay`、`ExchangeID`、`OrderSysID`、成交 `TradeID` 等信息，空值与重放均需处理。此表描述现有实现，具体字段和枚举以匹配 SDK 头文件、交易所和柜台要求为准。

### 只读 Python 接入示例

下例会连接所选前置并进行行情订阅和合约查询，不发报单、撤单或结算确认。配置路径、环境、合约须由授权使用者提供；生产行情和查询也须遵守账户和服务商约定。事件队列应在真实应用中持续消费，并将订阅回报、响应错误和断线另行处理。

```python
from ctp import CtpClient, CtpConfig

config = CtpConfig.load("本机受保护配置.json", environment="simnow")
instrument = "替换为实际的ASCII合约代码"
with CtpClient(config) as client:
    client.td.wait_ready(timeout=20)
    client.md.wait_ready(timeout=20)
    client.md.subscribe([instrument])  # 提交订阅；逐合约结果见事件队列
    ticket = client.td.request("ReqQryInstrument", {"InstrumentID": instrument})
    responses = ticket.wait(timeout=15)  # 等待末段；查询仍是某一时点快照
    # 在独立消费循环中读取 client.events；保存前先脱敏。
    client.md.subscribe([instrument], unsubscribe=True)
```

确保项目 `src` 在 Python 模块搜索路径中。示例只说明接口组合；适配程序需自行处理请求频率、异常、事件队列、回调顺序、重连及退出。不要把这些代码直接改成交易请求而省略核账与授权。

## 6. CLI 和 GUI

`python run.py --help` 可离线查看入口。CLI 明确给出 `--environment` 和 `--config`，可选 `--instrument` 订阅；`--request`、`--channel`、`--fields` 是显式通用 SDK 指令，可能产生真实业务行为，须先核对环境和授权。未指定请求时不会主动发业务请求，但会连接登录；这不是纯离线模式。

GUI 由 `python run.py --mode gui` 启动：顶部菜单，环境/配置、行情订退与行情表，买卖及开平/平今/平昨限价手数输入，委托/成交表和日志。确认对话框后发送报撤，撤单要求表中可撤状态、交易所及系统编号；查询结果与实时状态冲突时禁止该行撤单。断开 TD 清除委托显示并提示重查，断开 MD 清除旧报价。后台单工作线程执行阻塞任务，Qt 定时器在主线程消费事件。界面提供手动委托和成交查询，不是完整持仓、风险或订单管理系统；有桌面的 Linux 仍需安装对应 PyQt/Qt 和 Linux 原生库，并单独验证桌面环境。

## 7. 验证、恢复与升级

现有离线、模拟和生产证据及未完成项见 [需求说明书第 4 节](CTP需求规格说明书.md#4-当前实现和验证状态截至-2026-12-04-的历史资料)。以前的测试程序、一次性防重 guard 和账户流水属于历史现场资料，并非可直接复用的生产交易服务；历史生产交易候选从未发送订单，既有 guard 不得删除或绕过。维护时按[恢复说明](restore.md)查看加密归档中的交接和验收基线，保护已有用户修改和敏感资料。

升级 SDK 时应校验来源/许可及匹配的 TD/MD 头文件和动态库，重建两个绑定，检查原生依赖、声明和字段覆盖，运行离线回归并保留结果；按条件及当次授权分别进行模拟、生产只读和交易验证，由独立审查者核对。不得把新版本表面覆盖或 fake 测试报告当作生产业务验收。
