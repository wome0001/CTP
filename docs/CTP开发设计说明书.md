# CTP 开发设计说明书

2026-11-30 · Windows/Linux x64 · CPython 3.12

## 1. 目标和设计边界

本项目提供期货 CTP 原生绑定和可嵌入的 Python 连接层。交易通道 TD 负责认证、交易登录、查询和交易请求，行情通道 MD 负责行情登录、订阅和推送。Linux 无图形 CLI 是主要运行形态。Windows 和有图形环境的 Linux 可以使用可选 PyQt6 界面。CLI、GUI 和下游程序使用同一套 Python SDK。

底层覆盖范围以项目使用的官方 SDK 头文件为准。账户权限、柜台会话、资金、交易风控、订单账本和策略由上层决定；期权行权、组合、银期等操作接口存在，并不据此推定任何柜台已验收。模拟盘验收中的报撤阶梯是一次性测试程序，未加入运行层的默认行为。

## 2. 分层结构

```mermaid
flowchart TD
    D[下游应用] --> C[CtpClient]
    R[run.py CLI] --> C
    G[gui.py / PyQt6] --> C
    C --> T[TD Channel]
    C --> M[MD Channel]
    T --> ST[交易 SWIG TD 模块]
    M --> SM[行情 SWIG MD 模块]
    ST --> FT[配置的交易前置]
    SM --> FM[配置的行情前置]
    T --> Q[Event 队列]
    M --> Q
    Q --> D
    Q --> R
    Q --> G
```

| 位置 | 职责 | 维护入口 |
| --- | --- | --- |
| `src/ctp_native/` | 分别绑定交易 SDK 6.7.13 P1 与行情 SDK 6.7.13。导出 API、SPI、字段类型、常量与原厂 DLL/so | `tools/build_native.py`、`sdk/td`、`sdk/md` |
| `src/ctp/config.py` | 读取本地配置，检查环境、字段容量与前置写法，计算流水目录 | `CtpConfig` |
| `src/ctp/locking.py` | Windows 与 POSIX 的流水写锁 | `lock_flow_file` |
| `src/ctp/channel.py` | 一条通道的原生生命周期、登录、查询关联、订阅意图、断开清理 | `Channel` |
| `src/ctp/protocol.py` | 请求句柄、异常、事件快照、SPI 回调工厂 | `Request`、`Event`、`copy_value`、`make_spi` |
| `src/ctp/client.py` | 持有 TD/MD 与有界事件队列，负责统一启动与关闭 | `CtpClient` |
| `src/ctp/diagnostics.py` | 以请求类型、错误码、回调和委托提交状态生成安全提示 | `Notice`、`exception_hint` |
| `run.py`、`gui.py` | CLI 与可选图形壳。GUI 耗时工作走后台执行器 | 两个入口共用底层 |

### 原生绑定、编码和平台

TD、MD 分别用对应头文件编译，即使类名一样也不共享 SWIG 指针类型元数据。使用同一 `Channel` 创建并提交其原生结构。原厂库与生成的扩展、Python 包装保持同平台、同组。Linux 使用 basename 记录 `DT_NEEDED`，运行时从扩展同目录的 `$ORIGIN` 查找对应原厂库。更换 SDK 时从完整匹配的头文件、包装与动态库重新构建。

固定长度文本按 GB18030 编解码，写入保留字节容量检查、拒绝内嵌 NUL 以及零填充。五腿组合的 `CombOffsetFlag`、`CombHedgeFlag` 是定长 ASCII 代码数组。结算报告 `Content` 以 bytes 返回，可将整个响应按原顺序拼接后统一解码。SDK 六位多字符交易代码按原字符串导出。

## 3. 配置与生命周期

- `environment` 是应用账户隔离标签，必须为 `simnow` 或 `production`。同一文件的标签如存在，必须与调用方一致。调用方负责确保真实前置和账号类型对应。
- `sdk_production_mode` 独立选择原厂 SDK 工厂模式。真实柜台和标准模拟前置可能使用 `true`，本次实测 CTPTEST 前置使用 `false`，以提供方配套要求为准。
- 流水目录包含环境、经纪商和用户组合的哈希及通道。一条通道持有自己的文件锁。应用同时运行多个实例时分配不同的 `flow_root`，每套连接由明确的下游实例持有。
- `CtpClient.start()` 先启动 TD 再启动 MD。构建或启动失败时释放已创建对象和锁。退出时先关 MD 后关 TD。上下文管理器只负责启动与释放，请分别等待两个通道就绪。
- 生命周期锁串行化启动和释放，状态锁保护单通道的原生对象、登录、请求表和订阅意图。事件中不执行策略。SDK 释放时不持回调所需的状态锁，避免后台回调与退出互等。

### 连接、断开与就绪伪代码

```text
start():
    for channel in (TD, MD):
        acquire(channel.flow_lock)
        api = create_api(channel.native, sdk_mode)
        register_spi_and_front(api)
        configure_private_public_topic_if_TD(api)
        api.Init()

on_front_connected(channel):
    clear_ready()
    if auto_login:
        if TD and auth_code: request_authentication()
        else: request_login()

on_last_auth_response(TD):
    if ErrorID == 0: request_login()
    else: fail_login(ErrorID)

on_last_login_response(channel):
    if ErrorID != 0: fail_login(ErrorID)
    else:
        replace_login_snapshot()
        set_ready()
        if MD: replay_desired_subscriptions_in_batches()

on_disconnect(channel):
    clear_ready_and_login_snapshot()
    mark_pending_requests_outcome_unknown()
    SDK handles transport reconnect
    reauthenticate_and_login_after_next_OnFrontConnected

close(channel):
    stop_accepting_requests_and_clear_waiters()
    unregister_spi_and_release_native_outside_state_lock()
    release_flow_lock()
```

断开时尚未确认的报单、撤单、转账等需要柜台对账。重新就绪只恢复行情订阅意图，登录时也不会自动确认结算。关闭客户端释放本地原生资源，不能用退出成功推导柜台未平仓或挂单状态。

## 4. 请求关联与回调投递

1. `field(class_name, values)` 以本通道的原生字段类检查属性。禁止写 `this`、`thisown` 这类 SWIG 所有权字段。
2. `request(method, values)` 只接受 `Req*`，用原生方法的参数注解找到对应结构类型。传字典会构造本通道结构，也可直接传其原生结构。
3. 每个通道在锁内分配递增的请求号。查询至少间隔 1.05 秒，超过等待表上限也会在本地拒绝。查询和登录等等待响应请求登记到 `pending`，报单等异步请求默认不登记同步等待。
4. API 非零返回立即抛 `RequestRejected` 并清理该登记项。API 返回 0 只代表本地已接受请求。同步响应按请求号和预期回调名匹配，通用 `OnRspError` 也可终结对应请求。以末段 `bIsLast` 唤醒等待者，错误由 `ResponseError` 反馈。超时则移除等待项并保留结果未知语义，后到回报仍进事件队列。

### 回调伪代码

```text
SDK.On*(native_arguments):
    try:
        data = copy_fields_before_returning_to_SDK(native_arguments)
        enqueue(Event(channel, callback_name, data, received_at))
        if pending[request_id] matches expected callback:
            collect(data)
            if ErrorID: save_error()
            if bIsLast: finish_and_remove()
        apply_lifecycle_transition_if_needed()
    except error:
        mark_channel_fatal_and_clear_waiters()
        try_emit_CallbackFailure()
```

事件包含 `channel`、`name`、`data`、本机接收时间。字段按官方 SPI 参数名保留，结构快照属于 Python。调用方可以在应用线程同时处理事件和同步查询。底层的事件队列默认容量 100000。应用需要持续消费，溢出后两个通道禁止继续正常提交。未预期的回调字段解码故障保持严格失败。

## 5. 订阅修复与重复连接约束

原生 SWIG `char**` 入参在 CPython 3 需要 `list[bytes]`。公共 `Channel.subscribe` 保留 ASCII 的 `str` 与 `bytes` 输入，对混合值进行统一去重。每次 1 至 500 个不同的有效合约，单个 1 至 80 个 ASCII 字节且无 NUL。交易所后缀由应用拆分，向 SDK 提供 `InstrumentID`。成功本地提交后以字符串保存订阅意图，普通行情和询价状态分开，重连按每批最多 500 个重发。

行情订阅和退订以 `OnRspSubMarketData`、`OnRspUnSubMarketData` 为准。`CThostFtdcSpecificInstrumentField.reserve1` 是 SDK 标记的旧保留字段，只有该字段出现 Unicode 解码错误时记为 `None`。`InstrumentID` 和 `ErrorID` 保留真实值；其他业务字段解码错误仍中止通道。已在 T2612.CFFEX 实测两类成功回报与订阅后新产生的行情。

```text
subscribe(ids, for_quote, unsubscribe):
    under MD lock:
        assert ready and healthy
        canonical_ids, bytes_ids = validate_ASCII_deduplicate(ids)
        choose Subscribe/UnSubscribe + MarketData/ForQuoteRsp
        rc = native(bytes_ids, number_of_distinct_ids)
        if rc != 0: raise RequestRejected
        update_desired_subscription_set(canonical_ids)
    application waits for per-instrument ACK and then actual matching ticks
```

## 6. 验证与业务边界

公共运行层不内置模拟试单阶梯或自动下单流程。测试应逐项核对行情新鲜度、价格边界、订单引用、异步拒单/撤单/成交、前后持仓以及未决结果；任何交易仍需明确授权。实际账户、原始成交/查单和具体测试计划保存在加密备份中，见[恢复说明](restore.md)。

## 7. 维护和验收

1. 使用同一份 Python 源码运行 Windows 和 Linux 包。检查成品清单中 `channel.py` 与 `protocol.py` 的 SHA-256 一致，原生文件匹配各自 ABI。
2. SDK 更新先检查原厂头文件与运行库版本，再执行 `tools/build_native.py`、`tools/check_coverage.py` 和 `tools/check_fields.py`。验收保留编译、ABI、动态依赖和重定位结果。
3. 对两个平台重新运行 `python -m unittest discover -s tests -p 'test_*.py' -v`。Linux 无 PyQt6 时记录跳过项，Windows 有 PyQt6 时补齐 GUI 假通道测试。源代码执行自检和独立裁决分别记录。
4. 新流程优先对模拟前置执行公开接口键路径、真实异步回报和异常用例。交易动作依据用户当次授权，日志只留必要的脱敏字段。项目编译产物、测试、说明书与证据保留在各目录。本地真实账户配置和运行流水独立保存。

### 跟进位置

- [CTP 操作说明手册](CTP操作说明手册.md)
- [验收基线（加密归档）](restore.md) · [诊断契约](errors.md)
- [T2612 行情与 m2701 模拟验证（加密归档）](restore.md)
- [本轮阶梯模拟与运行包验收（加密归档）](restore.md)
