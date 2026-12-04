"""双通道薄入口：只组合行情、交易和事件队列，不转发数百个业务方法。"""
from queue import Queue, Full
import threading

from .config import CtpConfig
from .channel import Channel
# 保留既有导入入口；实现职责在 protocol/channel，避免重复封装。
from .protocol import CtpError, RequestRejected, ResponseError, Event, Request, copy_value, make_spi


# 统一持有两个独立通道与共享事件队列；上层负责持续消费和业务核账。
class CtpClient:
    # 原生模块在创建客户端时加载；溢出标志由两个通道共同检查。
    def __init__(self, config: CtpConfig, *, auto_login=True, event_capacity=100000):
        from ctp_native import thosttraderapi as td, thostmduserapi as md
        self.config = config
        self.events = Queue(maxsize=event_capacity)
        self.overflow = threading.Event()
        self.td = Channel("td", td, config, self._publish, auto_login=auto_login, healthy=lambda: not self.overflow.is_set())
        self.md = Channel("md", md, config, self._publish, auto_login=auto_login, healthy=lambda: not self.overflow.is_set())

    # 回调线程不得阻塞：队列满时标记完整性故障并抛错，不能继续假定事件齐全。
    def _publish(self, event):
        try:
            self.events.put_nowait(event)
        except Full:
            self.overflow.set()
            # Overflow is fatal to the channel; never silently continue trading.
            raise CtpError("Event queue overflow; application must stop and reconcile")

    # 按交易、行情的顺序启动；任何一步失败均尝试释放已创建的资源。
    def start(self):
        try:
            self.td.start()
            self.md.start()
        except BaseException:
            self.close()
            raise
        return self

    # 先停行情，再停交易；即使行情关闭失败也要尝试释放交易通道。
    def close(self):
        try:
            self.md.close()
        finally:
            self.td.close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *args):
        self.close()

