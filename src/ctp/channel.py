"""单个行情或交易通道：通过注入 SDK module 和 publish 函数保持松耦合。

所有原生回调先复制数据再投递；本层不计算仓位、成交或模型状态。
应用线程负责请求/退出，SDK 回调线程只做非阻塞状态处理。
"""
import inspect
import threading
import time

from .protocol import (CtpError, RequestRejected, ResponseError, Event, Request, copy_value, make_spi)
from .locking import lock_flow_file


# 封装一条 TD 或 MD 会话；通道状态与生命周期分别加锁，回调只做基础处理。
class Channel:
    # 初始化状态机、待响应表及订阅意图；不同通道各自持有请求编号。
    def __init__(self, kind, module, config, publish, *, auto_login=True, max_pending=1024, healthy=lambda: True):
        self.kind, self.module, self.config = kind, module, config
        self.publish, self.auto_login, self.max_pending = publish, auto_login, max_pending
        self.healthy = healthy
        self.api = None
        self.spi = None
        self.state = "created"
        self.ready = threading.Event()
        self._login_signal = threading.Event()
        self._fatal = False
        self.last_error = None
        self.login = {}
        self.settlement_confirmed = False
        self._lock = threading.RLock()
        # 只由应用线程使用；整个 Init/Release 串行，回调不取得此锁。
        self._lifecycle_lock = threading.RLock()
        self._local = threading.local()
        self._next_id = 0
        self._pending = {}
        self._subscriptions = {"MarketData": set(), "ForQuoteRsp": set()}
        self._query_time = 0.0
        self._closed = False
        self._flow_lock = None

    # 用线程局部标志识别原生回调线程，禁止其中执行可能互等的阻塞操作。
    def in_callback(self):
        return getattr(self._local, "callback", False)

    # 向持有者发布已复制的事件；实际队列和故障策略由客户端提供。
    def _emit(self, name, data):
        self.publish(Event(self.kind, name, data))

    # 同一实例只允许启动一次；失败时释放资源，原生 Init 不持状态锁。
    def start(self):
        with self._lifecycle_lock:
            with self._lock:
                if self.state != "created":
                    raise CtpError("Each channel can only be started once")
                self.state = "preparing"
            try:
                with self._lock:
                    self._prepare()
                # Keep the callback lock out of Init/Release; SDK threads may call back.
                self.api.Init()
            except BaseException:
                self.close()
                raise

    # 在状态锁内准备流水锁、原生对象、回调和前置；实际网络初始化在锁外执行。
    def _prepare(self):
        """Called under the channel lock; failure cleanup happens outside it."""
        with self._lock:
            flow = self.config.flow_directory / self.kind
            flow.mkdir(parents=True, exist_ok=True)
            try:
                self._flow_lock = lock_flow_file(flow / ".instance.lock")
            except OSError:
                raise CtpError("The account/environment flow directory is already in use") from None
            api_class = getattr(self.module, "CThostFtdcTraderApi" if self.kind == "td" else "CThostFtdcMdApi")
            factory = api_class.CreateFtdcTraderApi if self.kind == "td" else api_class.CreateFtdcMdApi
            if self.kind == "td":
                self.api = factory(str(flow) + "/", self.config.sdk_production_mode)
            else:
                self.api = factory(str(flow) + "/", False, False, self.config.sdk_production_mode)
            self.spi = make_spi(getattr(self.module, "CThostFtdcTraderSpi" if self.kind == "td" else "CThostFtdcMdSpi"), self)
            self.api.RegisterSpi(self.spi)
            if self.kind == "td":
                # 从 SDK 流水位置续传公有/私有主题；恢复时可能收到历史及其他业务回报。
                self.api.SubscribePrivateTopic(self.module.THOST_TERT_RESUME)
                self.api.SubscribePublicTopic(self.module.THOST_TERT_RESUME)
            self.api.RegisterFront(self.config.td_front if self.kind == "td" else self.config.md_front)
            self.state = "connecting"

    # 等待登录完成而非仅等待 TCP 连接；失败或超时必须反馈调用者。
    def wait_ready(self, timeout=20):
        if self.in_callback():
            raise CtpError("Do not wait for login inside a callback")
        if not self._login_signal.wait(timeout):
            if self.last_error:
                raise self.last_error
            raise TimeoutError(f"{self.kind} login timed out (state={self.state})")
        if not self.ready.is_set() or self._fatal or not self.healthy():
            raise self.last_error or CtpError("Channel is not ready")
        return dict(self.login)

    # 仅接受本通道 SDK 公开字段，防止误写 SWIG 内部所有权属性。
    def field(self, class_name, values=None):
        if not class_name.startswith("CThostFtdc"):
            raise ValueError("Only SDK CThostFtdc structures are supported")
        if any(name in ("this", "thisown") or name.startswith("_") for name in (values or {})):
            raise ValueError("SWIG ownership internals are not CTP fields")
        struct = getattr(self.module, class_name)()
        for name, value in (values or {}).items():
            if not isinstance(getattr(type(struct), name, None), property):
                raise ValueError(f"Unknown field {class_name}.{name}")
            setattr(struct, name, value)
        return struct

    # 从生成绑定的签名取得请求字段类型；特殊签名应通过 call 使用原生参数。
    def _request_struct(self, method, values):
        fn = getattr(type(self.api), method)
        parameters = list(inspect.signature(fn).parameters.values())[1:]
        if len(parameters) != 2 or parameters[1].name != "nRequestID":
            raise ValueError("Use call() with native arguments for this signature")
        class_name = str(parameters[0].annotation).strip("'\"")
        if not class_name.startswith("CThostFtdc"):
            raise ValueError("Request structure annotation is unavailable")
        return self.field(class_name, values)

    # 分配请求号并提交 SDK；本地接受不等于柜台接受或成交，交易不会自动重发。
    def request(self, method, values=None, *, expect_response=None, _bootstrap=False):
        """Invoke ANY SDK Req* method. Zero means locally accepted, never filled.

        Order/transfer/action requests complete through asynchronous notifications;
        expect_response defaults to false for them. Inspect the event stream.
        Queries and authentication collect multipart OnRsp responses via wait().
        No automatic resubmission is ever performed.
        """
        if not method.startswith("Req"):
            raise ValueError("request() requires an SDK Req* method")
        with self._lock:
            if self.api is None or self._closed:
                raise CtpError("Channel is not running")
            if self._fatal or not self.healthy():
                raise CtpError("Transport integrity failed; close and reconcile before restarting")
            if not _bootstrap and not self.ready.is_set() and method not in (
                    "ReqAuthenticate", "ReqUserLogin", "ReqUserLoginWithCaptcha", "ReqUserLoginWithText",
                    "ReqUserLoginWithOTP", "ReqUserAuthMethod", "ReqGenUserCaptcha", "ReqGenUserText", "ReqGenSMSCode"):
                raise CtpError("Channel is not logged in")
            if method.startswith("ReqQry"):
                # CTP 查询有前置限流；直接拒绝过快调用，避免在回调线程 sleep。
                # 不自动重发，调用方始终能看到原始错误/未知结果。
                now = time.monotonic()
                if now - self._query_time < 1.05:
                    raise CtpError("Query rate limit: wait at least 1.05 seconds between queries")
                self._query_time = now
            if expect_response is None:
                expect_response = method.startswith("ReqQry") or method in (
                    "ReqAuthenticate", "ReqUserLogin", "ReqUserLogout", "ReqSettlementInfoConfirm",
                    "ReqUserPasswordUpdate", "ReqTradingAccountPasswordUpdate", "ReqUserAuthMethod",
                    "ReqGenUserCaptcha", "ReqGenUserText", "ReqGenSMSCode", "ReqUserLoginWithCaptcha",
                    "ReqUserLoginWithText", "ReqUserLoginWithOTP")
            if len(self._pending) >= self.max_pending:
                raise CtpError("Too many outstanding response requests")
            self._next_id += 1
            if self._next_id > 2_147_483_647:
                raise CtpError("Request ID space exhausted; restart client")
            record = Request(method, self._next_id, _owner=self, expects_response=expect_response)
            record.response_callback = "OnRspUserLogin" if method in (
                "ReqUserLoginWithCaptcha", "ReqUserLoginWithText", "ReqUserLoginWithOTP"
            ) else "OnRsp" + method[3:]
            # 订阅回报也可能带相同 nRequestID，必须同时匹配回调名。
            struct = self._request_struct(method, values) if values is None or isinstance(values, dict) else values
            if expect_response:
                # 必须在调用原生方法前登记，避免快速回调先于登记而无法匹配。
                self._pending[record.request_id] = record
            try:
                code = getattr(self.api, method)(struct, record.request_id)
                if code != 0:
                    raise RequestRejected(method, code)
            except BaseException:
                self._pending.pop(record.request_id, None)
                raise
            if not expect_response:
                record.done.set()
            return record

    # 保留非生命周期原生方法入口；复杂调用者负责对应 SDK 参数和结果语义。
    def call(self, method, *args):
        """Native escape hatch for every public API, with native arguments.

        Use request() for managed IDs and response collection. Lifecycle calls
        are owned by Channel; use the public native binding for custom lifecycles.
        """
        if method in ("Release", "Init", "Join", "RegisterSpi") or method.startswith("_"):
            raise ValueError("Lifecycle method is managed by Channel; use ctp_native for a custom lifecycle")
        with self._lock:
            if self.api is None or self._closed:
                raise CtpError("Channel is not running")
            if self._fatal or not self.healthy():
                raise CtpError("Transport integrity failed")
            return getattr(self.api, method)(*args)

    # 校验并归一化 ASCII 合约，维护期望订阅集合；最终结果以逐合约回报为准。
    def subscribe(self, instruments, *, for_quote=False, unsubscribe=False):
        kind = "ForQuoteRsp" if for_quote else "MarketData"
        method = ("UnSubscribe" if unsubscribe else "Subscribe") + kind
        with self._lock:
            if self.kind != "md" or self._closed or self._fatal or not self.healthy() or not self.ready.is_set():
                raise CtpError("Market data channel is not logged in")
            encoded = {}
            for instrument in instruments:
                if not isinstance(instrument, (str, bytes)) or not instrument.isascii():
                    raise ValueError("Provide 1..500 ASCII instrument IDs")
                raw = instrument.encode("ascii") if isinstance(instrument, str) else instrument
                if not 1 <= len(raw) <= 80 or b"\0" in raw:
                    raise ValueError("Instrument IDs must be 1..80 ASCII bytes without NUL")
                encoded[raw.decode("ascii")] = raw
            if not 1 <= len(encoded) <= 500:
                raise ValueError("Provide 1..500 ASCII instrument IDs")
            # The native SWIG char** typemap takes bytes on Python 3.
            code = getattr(self.api, method)(list(encoded.values()), len(encoded))
            if code != 0:
                raise RequestRejected(method, code)
            # 这里只记录期望订阅集合；本地返回 0 不代表每个合约订阅成功。
            if unsubscribe:
                self._subscriptions[kind].difference_update(encoded)
            else:
                self._subscriptions[kind].update(encoded)
        return code

    # 等待超时后移除请求关联；迟到事件仍可能进入队列，业务结果不能推定失败。
    def expire(self, request_id):
        with self._lock:
            record = self._pending.pop(request_id, None)
            if record:
                record.error = TimeoutError("Response expired; outcome may be unknown")
                record.done.set()

    # 连接丢失或关闭时唤醒全部等待者，告知其结果可能未知。
    def _fail_pending(self, error):
        for record in self._pending.values():
            record.error = error
            record.done.set()
        self._pending.clear()

    # 按配置向当前通道发登录请求；认证与登录失败不会自动确认结算。
    def _login(self):
        self.state = "logging_in"
        self.request("ReqUserLogin", {"BrokerID": self.config.broker_id, "UserID": self.config.user_id,
                                     "Password": self.config.password,
                                     "UserProductInfo": self.config.user_product_info}, _bootstrap=True)

    # 先拷贝原生内存，再匹配请求和更新状态；回调异常不允许穿透 C++ 边界。
    def on_callback(self, name, raw):
        """SDK 线程入口：拷贝临时指针，关联响应，更新连接状态，不运行业务。"""
        self._local.callback = True
        try:
            data = {key: copy_value(value) for key, value in raw.items()}
            with self._lock:
                if self._closed:
                    return
                self._emit(name, data)
                if self._fatal or not self.healthy():
                    self.ready.clear()
                    return
                error_info = data.get("pRspInfo") or {}
                error = ResponseError(error_info["ErrorID"], error_info.get("ErrorMsg", "")) if error_info.get("ErrorID") else None
                request_id = data.get("nRequestID")
                record = self._pending.get(request_id)
                # 请求号和响应名共同匹配，避免其他回调误结束相同编号的等待。
                if record and name in (record.response_callback, "OnRspError"):
                    record.responses.append(data)
                    if error:
                        record.error = error
                        if record.method in ("ReqAuthenticate", "ReqUserLogin"):
                            self.last_error, self.state = error, "failed"
                            self._login_signal.set()
                    if data.get("bIsLast", True):
                        record.done.set()
                        self._pending.pop(request_id, None)
                if name == "OnFrontConnected":
                    self.state = "connected"
                    self.last_error = None
                    self.ready.clear()
                    self._login_signal.clear()
                    if self.auto_login:
                        if self.kind == "td" and self.config.auth_code:
                            self.state = "authenticating"
                            self.request("ReqAuthenticate", {"BrokerID": self.config.broker_id,
                                "UserID": self.config.user_id, "AppID": self.config.app_id,
                                "AuthCode": self.config.auth_code,
                                "UserProductInfo": self.config.user_product_info}, _bootstrap=True)
                        else:
                            self._login()
                elif name == "OnRspAuthenticate" and data.get("bIsLast"):
                    if error:
                        self.last_error, self.state = error, "failed"
                        self._login_signal.set()
                    elif self.auto_login:
                        self._login()
                elif name == "OnRspUserLogin" and data.get("bIsLast"):
                    if error:
                        self.last_error, self.state = error, "failed"
                    else:
                        self.login = data.get("pRspUserLogin") or {}
                        self.state = "ready"
                        self.ready.set()
                        if self.kind == "md":
                            # 恢复的是进程内订阅意图；重新订阅后仍须等待新行情。
                            for kind, instruments in self._subscriptions.items():
                                for start in range(0, len(instruments), 500):
                                    self.subscribe(sorted(instruments)[start:start + 500], for_quote=kind == "ForQuoteRsp")
                    self._login_signal.set()
                elif name == "OnRspSettlementInfoConfirm" and data.get("bIsLast") and not error:
                    self.settlement_confirmed = True
                elif name in ("OnFrontDisconnected", "OnRspUserLogout"):
                    if name == "OnFrontDisconnected" or not error:
                        self.ready.clear()
                        self._login_signal.clear()
                        self.login = {}
                        self.settlement_confirmed = False
                        self.state = "disconnected" if name == "OnFrontDisconnected" else "connected"
                        self._fail_pending(CtpError("Connection or login lost; outstanding outcomes may be unknown"))
        except BaseException as exc:
            # 丢失或无法解析回调时不能保证状态完整：停止受管理请求并唤醒等待者。
            with self._lock:
                self.last_error = exc
                self._fatal = True
                self.state = "failed"
                self.ready.clear()
                self._login_signal.set()
                self._fail_pending(CtpError("Callback processing failed"))
            # No exception may escape into a C++ director. The owner exposes
            # last_error; do not include request credentials in error events.
            try:
                self._emit("CallbackFailure", {"exception_type": type(exc).__name__, "callback": name})
            except BaseException:
                pass
        finally:
            self._local.callback = False

    # 应用线程先停止接受请求，再在状态锁外释放原生对象，最后解除流水锁。
    def close(self):
        """应用线程退出：先停接收，再释放 SDK，最后释放 SPI 引用和流水锁。"""
        if self.in_callback():
            raise CtpError("Close from the application thread, never a CTP callback")
        with self._lifecycle_lock:
            with self._lock:
                if self._closed:
                    return
                self._closed = True
                self.state = "closing"
                self.ready.clear()
                self._login_signal.set()
                self._fail_pending(CtpError("Channel closed; outstanding outcomes may be unknown"))
                api, self.api = self.api, None
            # Release joins native callback threads: do not hold the callback lock.
            try:
                if api is not None:
                    api.RegisterSpi(None)
                    api.Release()
            finally:
                self.spi = None
                if self._flow_lock:
                    self._flow_lock.close()
                    self._flow_lock = None
                self.state = "closed"

