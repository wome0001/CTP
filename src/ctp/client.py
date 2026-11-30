"""双通道薄入口：只组合行情、交易和事件队列，不转发数百个业务方法。"""
from queue import Queue, Full
import threading

from .config import CtpConfig
from .channel import Channel
# 保留既有导入入口；实现职责在 protocol/channel，避免重复封装。
from .protocol import CtpError, RequestRejected, ResponseError, Event, Request, copy_value, make_spi


class CtpClient:
    def __init__(self, config: CtpConfig, *, auto_login=True, event_capacity=100000):
        from ctp_native import thosttraderapi as td, thostmduserapi as md
        self.config = config
        self.events = Queue(maxsize=event_capacity)
        self.overflow = threading.Event()
        self.td = Channel("td", td, config, self._publish, auto_login=auto_login, healthy=lambda: not self.overflow.is_set())
        self.md = Channel("md", md, config, self._publish, auto_login=auto_login, healthy=lambda: not self.overflow.is_set())

    def _publish(self, event):
        try:
            self.events.put_nowait(event)
        except Full:
            self.overflow.set()
            # Overflow is fatal to the channel; never silently continue trading.
            raise CtpError("Event queue overflow; application must stop and reconcile")

    def start(self):
        try:
            self.td.start()
            self.md.start()
        except BaseException:
            self.close()
            raise
        return self

    def close(self):
        try:
            self.md.close()
        finally:
            self.td.close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *args):
        self.close()

