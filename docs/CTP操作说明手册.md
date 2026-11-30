# CTP 操作说明手册

面向接入行情、交易查询及账户委托回报的下游应用。2026-11-30。

## 1. 安装与导入

| 使用场景 | 准备 |
| --- | --- |
| Windows x64 | 解压 Windows CPython 3.12 运行包。CLI 可直接运行；需要 GUI 时向启动用的 Python 安装 PyQt6 |
| Linux x64 | 解压 Linux CPython 3.12 运行包。实测为 x86-64、CPython 3.12.3、glibc 2.39。保持两个扩展和各自原厂 so 在同一目录 |
| 下游 Python 应用 | 将解压目录中的 `src` 加入模块搜索路径。`ctp` 与 `ctp_native` 放在同一导入根下 |

选择 [对应平台运行包（加密归档）](restore.md)，在独立版本目录解压。使用同一解释器检查 `python run.py --help`。不要混用两个平台的原生文件。

```powershell
# Windows PowerShell，在解压目录执行
python --version
python run.py --help
$env:PYTHONPATH = "$PWD\src"
```

```bash
# Linux，在解压目录执行
python3.12 --version
python3.12 run.py --help
export PYTHONPATH="$PWD/src"
```

GUI 可用 `python -m pip install -r requirements-gui.txt` 安装依赖。没有桌面的 Linux 主机采用 CLI。Linux 无 DISPLAY、Wayland 等可用环境时，直接选 GUI 会提示无法启动图形界面。其他发行版及更早的 glibc 未进行兼容验证。

## 2. 本地账户配置

复制 `config/simnow.local.example.json` 到 `config/simnow.local.json` 或自己的配置目录。本地副本填写提供方的实际参数。

| 配置键 | 说明 |
| --- | --- |
| `environment` | `simnow` 用于模拟，`production` 用于生产。与命令行或 Python 加载参数一致 |
| `broker_id`、`user_id`、`password` | 经纪商代码、账号、密码 |
| `td_front`、`md_front` | 交易、行情分别使用提供方给出的 `tcp://host:port` |
| `app_id`、`auth_code` | 认证所需参数，应成对提供 |
| `user_product_info` | 产品信息字段，按提供方要求填写 |
| `sdk_production_mode` | 选择原厂 SDK 工厂模式。当前实测评测 CTPTEST 用 `false`，其他模拟前置以提供方要求为准 |
| `flow_root` | 流水路径。相对路径以配置文件目录为基准，多个进程使用不同流水根 |

兼容的中文键包括用户名、密码、经纪商代码、交易服务器、行情服务器、产品名称和授权编码。生产与模拟各用独立文件，环境标签不能判断一个地址实际属于哪个柜台。真实账号配置和流水仅保留在获授权设备。运行包附带的是空模板。

## 3. 命令行与图形界面

```bash
python run.py --mode cli --environment simnow --config config/simnow.local.json --seconds 15
python run.py --mode cli --environment simnow --config config/simnow.local.json --instrument m2701 --seconds 30
python run.py --mode cli --environment simnow --config config/simnow.local.json --channel td --request ReqQryInstrument --fields request-instrument.json --seconds 5
```

第三条命令的 `request-instrument.json` 是请求字段对象。

```json
{"InstrumentID": "m2701", "ExchangeID": "DCE"}
```

`--instrument` 可指定多次。`--channel` 选 `td` 或 `md`。CLI 查询汇总显示请求号与回包数，读取完整字段和持续处理事件用下面的 Python API。仅连接时不自动报单或确认结算。命令结束会释放本地连接，如仍有未决委托须到柜台核账。

```powershell
python run.py --mode gui --environment simnow --config config/simnow.local.json
```

GUI 打开时先核对配置和环境，点击连接，等 TD、MD 均就绪。填合约 ID 后执行订阅或取消，查询时选择正确通道、输入官方 `Req*` 方法名和 JSON 字段。界面提示“本地接受”的异步操作须看委托和成交回报。结束前先核对活动委托，再断开或关闭界面。

## 4. Python SDK 与只读接入

```python
from ctp import CtpClient, CtpConfig
cfg = CtpConfig.load("config/simnow.local.json", environment="simnow")

with CtpClient(cfg) as client:
    td_login = client.td.wait_ready(20)
    md_login = client.md.wait_ready(20)
    q = client.td.request(
        "ReqQryInstrument", {"InstrumentID": "m2701", "ExchangeID": "DCE"}
    )
    rows = q.wait(12)
    spec = next(
        row["pInstrument"] for row in rows
        if (row.get("pInstrument") or {}).get("InstrumentID") == "m2701"
        and (row.get("pInstrument") or {}).get("ExchangeID") == "DCE"
    )
    print(spec["PriceTick"], spec["IsTrading"])
```

| 接口 | 作用 |
| --- | --- |
| `client.td`、`client.md` | 独立等待登录、请求和查询 |
| `channel.field(class_name, values)` | 构造本通道 SDK 结构。不能跨 TD、MD 传递原生结构对象 |
| `channel.request(method, values, expect_response=None)` | 根据方法和字典构造字段，或使用已构造结构 |
| `Request.request_id`、`Request.wait(timeout)` | 跟踪请求编号，等待查询等多段响应。返回字典列表，末条 `bIsLast` 用于完成判断 |
| `client.md.subscribe(ids, for_quote=False, unsubscribe=False)` | 设置普通行情订阅意图。`for_quote=True` 使用询价订阅 |
| `client.events` | 用户线程持续消费 `Event`。原始参数名在 `Event.data` 中，`Event.notice` 提供诊断摘要 |
| `channel.call(method, *args)` | 直接使用原生参数调用 SDK 的非托管方法。生命周期由连接层负责 |
| `channel.expire(request_id)` | 结束本地同步等待项，业务结果仍待核对 |
| `client.close()` | 关闭双通道并释放流锁 |

### 行情处理示例

在已登录两路的上下文中调用以下逻辑。下游应用持续消费并分发所有事件，下例只提取一个合约的证据。

```python
from datetime import datetime, timedelta, timezone
from queue import Empty
from time import monotonic

CHINA_TIME = timezone(timedelta(hours=8))

def fresh_for(subscription_started):
    def predicate(row):
        try:
            date = row.get("ActionDay") or row["TradingDay"]
            quoted_at = datetime.strptime(date + row["UpdateTime"], "%Y%m%d%H:%M:%S")
            quoted_at = quoted_at.replace(tzinfo=CHINA_TIME, microsecond=row["UpdateMillisec"] * 1000)
        except (KeyError, TypeError, ValueError):
            return False
        age = (datetime.now(CHINA_TIME) - quoted_at).total_seconds()
        return quoted_at >= subscription_started and -2 <= age <= 20
    return predicate

def collect_market(client, symbol, expected_ack, timeout, tick_filter=None):
    deadline = monotonic() + timeout
    ack = False
    tick = None
    while monotonic() < deadline:
        if client.overflow.is_set():
            raise RuntimeError("事件队列溢出")
        try:
            event = client.events.get(timeout=max(0.0, deadline - monotonic()))
        except Empty:
            break
        if event.name == "CallbackFailure":
            raise RuntimeError("回调处理失败")
        if event.channel != "md":
            continue
        p = event.data
        if event.name == expected_ack:
            row = p.get("pSpecificInstrument") or {}
            if row.get("InstrumentID") == symbol:
                code = (p.get("pRspInfo") or {}).get("ErrorID", 0)
                if code:
                    raise RuntimeError(f"行情操作柜台错误 {code}")
                ack = bool(p.get("bIsLast"))
        if event.name == "OnRtnDepthMarketData":
            row = p.get("pDepthMarketData") or {}
            if row.get("InstrumentID") == symbol and tick_filter is not None and tick_filter(row):
                tick = row
        if ack and (tick is not None or tick_filter is None):
            return tick
    raise TimeoutError("等待订阅操作或行情超时")

def read_quote(client, symbol):
    started = datetime.now(CHINA_TIME)
    client.md.subscribe([symbol])
    failure = None
    try:
        return collect_market(client, symbol, "OnRspSubMarketData", 30, fresh_for(started))
    except BaseException as exc:
        failure = exc
        raise
    finally:
        try:
            client.md.subscribe([symbol], unsubscribe=True)
            collect_market(client, symbol, "OnRspUnSubMarketData", 10)
        except Exception as cleanup:
            if failure is None:
                raise
            failure.add_note(f"退订未完成，需核对订阅状态：{type(cleanup).__name__}")
```

订阅与退订以相应 ACK 的 `ErrorID` 为准。订阅后的第一笔也可能是缓存。这个示例等待订阅后产生、接收时距报价最多 20 秒的行情，接入方可按业务阈值调整。等待行情失败时仍尝试退订，退订也失败时保留原异常及退订未完成的提示。示例优先使用 `ActionDay`，`TradingDay` 的回退适用于两者相同的日盘。夜盘的交易日与民用日期可能不同，按前置约定组合。`ExchangeID` 若在推送中留空，先通过合约查询确定市场，再按订阅关系路由。`pSpecificInstrument.reserve1` 可为空，当前合约用 `InstrumentID` 匹配。

### 查询字段和结果

同一通道逐笔查询至少间隔 1.05 秒。`bIsLast` 结束且有效结构为空，可以是合法的无数据结果。部分前置会把关联品种也返回，务必做合约和交易所二次匹配。

| 用途 | 请求及常用字段 | 响应结构 |
| --- | --- | --- |
| 合约与盘口 | `ReqQryInstrument`、`ReqQryDepthMarketData`，填 `InstrumentID`、`ExchangeID` | `pInstrument`、`pDepthMarketData` |
| 资金与持仓 | `ReqQryTradingAccount`、`ReqQryInvestorPosition`，用本地认证身份填写账户字段 | `pTradingAccount`、`pInvestorPosition` |
| 委托与成交 | `ReqQryOrder`、`ReqQryTrade`，按账户、合约、交易所缩小范围 | `pOrder`、`pTrade` |
| 结算确认状态 | `ReqQrySettlementInfoConfirm` | `pSettlementInfoConfirm` |
| 查可报量 | `ReqQryMaxOrderVolume`，加方向、开平和投机套保字段 | `pQryMaxOrderVolume`。实际委托仍以受理回报为准 |

## 5. 委托、撤单与重连

下游应用决定账户、合约、价格、数量和开平。明确使用模拟环境时，按真实前置验证过的字段提交。实盘换用独立配置与上层风控流程。

| 委托字段 | 含义与检查 |
| --- | --- |
| `BrokerID`、`InvestorID`、`UserID` | 取已认证的账户身份 |
| `InstrumentID`、`ExchangeID` | 传原生合约标识和交易所，例如 `m2701` 与 `DCE` |
| `OrderRef` | 结合登录的 `MaxOrderRef` 分配会话内唯一引用 |
| `OrderPriceType`、`LimitPrice`、`VolumeTotalOriginal` | 限价类型为 `2`；核对 `PriceTick`、涨跌停和手数 |
| `Direction`、`CombOffsetFlag`、`CombHedgeFlag` | `0` 买、`1` 卖；开仓标志 `0`，普通平仓 `1`；平今、平昨和投机套保依合约规则选用 |
| `TimeCondition`、`VolumeCondition`、`MinVolume` | 选择该柜台支持的委托有效期和成交量组合。当日限价示例用 `3`，IOC 用 `1` |
| `ContingentCondition`、`ForceCloseReason` 等 | 按普通报单或上层实际需求，从 SDK 定义核对 |

用 `client.td.request("ReqOrderInsert", fields, expect_response=False)` 提交。SDK 返回 0 只表示本地接受。用 `OnRtnOrder` 确认柜台受理和委托状态，用 `OnRtnTrade` 确认成交。关联键按会话的 `FrontID/SessionID/OrderRef` 和交易所的 `ExchangeID/OrderSysID` 保存，并对成交号去重。拒单要检查 `OnRspOrderInsert`、`OnErrRtnOrderInsert` 或委托的 `OrderSubmitStatus`。

撤单用 `ReqOrderAction`，`ActionFlag="0"`。从同一活动原单取账户、合约、会话与单号。撤单后以同一交易所单号的终态及成交量判断是否已撤销。`OrderStatus=5` 也可能伴随报单被拒，须结合提交状态和此前确切受理证据。发现撤单过程中已成交时，按成交回报核账。

等待超时、前置断开和拒撤可能留下已成交或尚活动的订单。重连后先查委托、成交和持仓。柜台结果明确前不重复发送，重连自动恢复的是行情订阅。退出应用释放本地连接，与柜台侧撤单是不同操作。

## 6. 常见故障与验收点

| 现象 | 操作 |
| --- | --- |
| 登录前握手 4040 | 核对前置、原生 SDK 版本和工厂模式。评测前置用提供方指定的模式 |
| 连接超时或 4097 | 核对交易时段及前置可用性，查看是否已出现认证、登录回报 |
| 本地 API 返回频率超限或请求表已满 | 降低查询速率，处理 pending 并持续消费事件 |
| ACK 通过但无新行情 | 确认合约和时段，检查最新行情时间而非只看 ACK |
| CallbackFailure 或队列溢出 | 停止新业务请求，查柜台确认原有委托与成交，修复后重建连接 |
| 交易或撤单未决 | 保留脱敏请求信息及回报，使用只读查询确认终态 |

下游验收建议按“认证和双端登录、账户查询、订阅和新行情、退订、授权范围内的报撤与成交、退出”分别留证。记录事件名、请求号、时间、柜台状态及错误码，避免把完整原始账户和银行字段写入日志。其余实现、伪代码与修改约束见 [开发设计说明书](CTP开发设计说明书.md)。
