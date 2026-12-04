"""传输协议与值对象：不依赖原生 SDK，也不负责连接。

Request 仅关联一个精确响应；Event 保存已复制的回调数据。
原始事件可以包含账户字段，应用保存前应自行脱敏。
"""
from dataclasses import dataclass, field
import inspect
import threading
import time
from .diagnostics import LOCAL_RETURN_HINTS, STATE_HINTS, callback_notice


# 底层状态或完整性异常的共同基类，提示文本不应泄露配置值。
class CtpError(RuntimeError):
    def __init__(self, message):
        super().__init__(message)
        self.hint = getattr(self, "hint", None) or STATE_HINTS.get(
            message, "CTP 操作未正常完成；检查连接与原始回报，未确认交易指令须先查单和成交。")



# 本地 SDK 以非零返回码拒绝请求；保留方法名与原始代码。
class RequestRejected(CtpError):
    def __init__(self, method, code):
        self.method, self.code = method, code
        self.hint = LOCAL_RETURN_HINTS.get(code, "API 未接受请求；保留原始返回码并核对对应 SDK 说明，不自动重发。")
        super().__init__(f"{method}: native return code {code}; {self.hint}")



# 柜台响应包含错误时保留错误码和原始消息，调用方仍须核对业务状态。
class ResponseError(CtpError):
    def __init__(self, code, message):
        self.code, self.message = code, message
        self.hint = "柜台返回错误；根据错误码检查原始回报，涉及交易指令时先查委托及成交。"
        super().__init__(f"CTP error {code}: {message}")



# 回调快照；received_ns 是本机接收时间，不等同交易所行情时间。
@dataclass(frozen=True)
class Event:
    channel: str
    name: str
    data: dict
    received_ns: int = field(default_factory=time.time_ns)

    @property
    def notice(self):
        """需要提示的异常信息；原始字段仍完整保存在 data 中。"""
        return callback_notice(self.name, self.data)



# 保存一个请求的响应片段、结束信号和异常；交易结果通常来自异步事件。
@dataclass
class Request:
    method: str
    request_id: int
    responses: list = field(default_factory=list)
    error: Exception | None = None
    done: threading.Event = field(default_factory=threading.Event, repr=False)
    _owner: object = field(default=None, repr=False)
    expects_response: bool = True
    response_callback: str = ""

    # 仅等待需要响应的请求直到末段；超时或断线不代表柜台未处理。
    def wait(self, timeout=10.0):
        """Wait for an OnRsp... bIsLast response, never for an exchange fill."""
        if not self.expects_response:
            raise CtpError("This request is locally accepted only; inspect asynchronous notifications for its outcome")
        if self._owner and self._owner.in_callback():
            raise CtpError("Do not block waiting for responses inside a CTP callback")
        if not self.done.wait(timeout):
            if self._owner:
                self._owner.expire(self.request_id)
            raise TimeoutError(f"{self.method} request {self.request_id} timed out; outcome may be unknown")
        if self.error:
            raise self.error
        return list(self.responses)



# 在原生回调内递归复制字段，避免 SDK 回收临时内存后引用失效。
def copy_value(value):
    """Copy callback memory before returning to C++; retain every public field."""
    if value is None or isinstance(value, (str, bytes, bool, int, float)):
        return value
    if isinstance(value, (list, tuple)):
        return [copy_value(x) for x in value]
    if isinstance(value, dict):
        return {k: copy_value(v) for k, v in value.items()}
    result = {}
    for cls in type(value).__mro__:
        for name, descriptor in vars(cls).items():
            if isinstance(descriptor, property) and name not in ("this", "thisown"):
                try:
                    field = getattr(value, name)
                except UnicodeDecodeError:
                    # The SDK marks this legacy instrument slot as invalid.
                    # Some ACKs leave non-text bytes there; InstrumentID is authoritative.
                    if cls.__name__ != "CThostFtdcSpecificInstrumentField" or name != "reserve1":
                        raise
                    field = None
                result[name] = copy_value(field)
    if not result and not type(value).__name__.startswith("CThostFtdc"):
        # 未识别类型不能静默转为空对象，否则上层可能误认为回报完整。
        raise TypeError("Unsupported CTP callback type: " + type(value).__name__)
    return result



# 根据 SDK SPI 声明动态生成转发函数，升级时无需人工逐项添加回调。
def make_spi(base, channel):
    """按完整 SDK 声明创建 SPI，升级版本不靠手工增补回调转发函数。"""
    methods = {}
    for name in dir(base):
        if not name.startswith("On") or not callable(getattr(base, name)):
            continue
        parameters = tuple(inspect.signature(getattr(base, name)).parameters)[1:]

        # 默认参数固定每一轮的回调名和参数名，避免闭包引用循环的最终值。
        def callback(self, *args, _name=name, _parameters=parameters):
            channel.on_callback(_name, dict(zip(_parameters, args)))

        methods[name] = callback
    return type("Python" + base.__name__, (base,), methods)()

