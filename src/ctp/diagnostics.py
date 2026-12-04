"""只解释底层异常，不判断成交、不重试指令，也不依赖 SDK 或连接对象。"""
from dataclasses import dataclass


LOCAL_RETURN_HINTS = {
    -1: "网络连接失败，本次请求未被 API 接受；恢复连接后先核对账户状态。",
    -2: "未处理请求过多，本次请求未被 API 接受；等待回报并检查调用频率。",
    -3: "发送请求超过频率限制，本次请求未被 API 接受；降低发送频率。",
}

STATE_HINTS = {
    "Channel is not running": "连接尚未启动或已经关闭；请先连接并登录。",
    "Channel is not logged in": "尚未登录或连接已经断开；先恢复登录，交易指令不要自动补发。",
    "Market data channel is not logged in": "行情通道未就绪；先连接并登录行情前置。",
    "Query rate limit: wait at least 1.05 seconds between queries": "查询过于频繁；至少间隔 1.05 秒，程序未自动重发本次请求。",
    "Too many outstanding response requests": "待完成请求过多；先收取响应或处理超时，不能继续堆积请求。",
    "The account/environment flow directory is already in use": "同一账户与环境的流水目录正被其他进程使用；请关闭旧进程或核对实例配置。",
    "Each channel can only be started once": "连接对象已启动或已关闭；重新连接时请创建新的客户端对象。",
    "Event queue overflow; application must stop and reconcile": "事件队列溢出，可能缺少回报；停止提交，关闭连接并核对柜台委托、成交与持仓。",
    "Transport integrity failed; close and reconcile before restarting": "回调数据完整性故障；停止提交，关闭并对账后重新连接。",
}


# 供界面或日志展示的分类提示；uncertain 表示业务状态需要进一步核对。
@dataclass(frozen=True)
class Notice:
    category: str
    message: str
    code: int | None = None
    request_id: int | None = None
    uncertain: bool = False


# 按回调和委托提交状态分类提示；撤单失败不能推断原单已终结。
def callback_notice(name, data):
    """保留原始事件，额外生成可提示信息；撤单失败不代表原委托已结束。"""
    error = data.get("pRspInfo") or {}
    if not error.get("ErrorID"):
        # 银期转账等通知把 ErrorID 放在业务结构内，不另带 pRspInfo。
        error = next((value for value in data.values()
                      if isinstance(value, dict) and value.get("ErrorID")), error)
    code = error.get("ErrorID") or None
    rid = data.get("nRequestID")
    if name == "OnFrontDisconnected":
        return Notice("disconnected", "连接已断开；未确认交易指令的结果未知，恢复后先查委托和成交，勿直接重发。",
                      data.get("nReason"), uncertain=True)
    if name == "OnHeartBeatWarning":
        return Notice("heartbeat_warning", "连接出现心跳延迟；关注后续断线回调和未确认指令。", uncertain=True)
    if name == "CallbackFailure":
        return Notice("callback_failure", "回调处理失败，连接已停止接受受管理请求；关闭并核对柜台状态后重新连接。", uncertain=True)
    order = data.get("pOrder") or {}
    # These flag values come directly from the supplied SDK's OrderSubmitStatus.
    submitted = order.get("OrderSubmitStatus") if name == "OnRtnOrder" else None
    if (name in ("OnRspOrderAction", "OnErrRtnOrderAction") and (code or name.startswith("OnErr"))) or submitted in ("5", "6"):
        return Notice("cancel_or_modify_rejected", "撤单或改单失败；原委托可能仍有效或已成交，先查单与成交，不要假定已撤销。", code, rid, True)
    if (name in ("OnRspOrderInsert", "OnErrRtnOrderInsert") and (code or name.startswith("OnErr"))) or submitted == "4":
        return Notice("order_rejected", "报单被拒绝；核对原始拒绝原因及关联委托，不自动重发。", code, rid)
    if name == "OnRtnOrder" and order.get("OrderStatus") == "a":
        return Notice("order_unknown", "委托状态未知；查询委托及成交后再决定处理，勿根据状态未知重复报单。", code, rid, True)
    if code:
        return Notice("response_error", "柜台返回错误；按错误码查看原始回报。涉及交易时，先核对业务结果再处理。", code, rid, True)
    return None


# 输出通用安全提示而非原始异常全文，减少凭据或账户字段泄露风险。
def exception_hint(error):
    """命令行安全提示：不拼接原始异常内容，避免泄漏密码或账号字段。"""
    if getattr(error, "hint", None):
        return error.hint
    if isinstance(error, TimeoutError):
        return "等待超时，结果可能未知；保留请求编号，查询柜台委托和成交，不自动重发交易指令。"
    if isinstance(error, (ValueError, TypeError, AttributeError)):
        return "参数、配置或 SDK 类型不匹配；本次调用未正常完成，请按字段和类型要求核对。"
    if isinstance(error, OSError):
        return "文件、网络或原生库操作失败；检查配置文件、SDK 依赖和连接状态。"
    if isinstance(error, ImportError):
        return "所需模块未安装或原生绑定尚未构建；CLI 请检查 CTP 绑定，GUI 还需安装 requirements-gui.txt。"
    return "操作异常，当前结果未确认；检查连接状态与原始证据，交易指令须先查单和成交。"
