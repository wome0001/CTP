"""账号配置与环境隔离；不连接网络，也不允许把配置或凭据写入日志。"""
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
from urllib.parse import urlparse


# 不可变配置；环境标签与 SDK 正式/评测模式互相独立，敏感字段隐藏于 repr。
@dataclass(frozen=True)
class CtpConfig:
    environment: str
    broker_id: str = field(repr=False)
    user_id: str = field(repr=False)
    password: str = field(repr=False)
    td_front: str = field(repr=False)
    md_front: str = field(repr=False)
    app_id: str = field(default="", repr=False)
    auth_code: str = field(default="", repr=False)
    user_product_info: str = "CTP-Python"
    # SDK production/evaluation selection is distinct from a simulated account.
    # SimNow normal fronts use the production API; false is for SDK evaluation.
    sdk_production_mode: bool = True
    flow_root: Path = Path("runtime")

    # 连接前验证必填项、认证字段配对、编码字节容量和前置格式。
    def __post_init__(self):
        if self.environment not in ("simnow", "production"):
            raise ValueError("environment must be explicitly simnow or production")
        if not self.broker_id or not self.user_id or not self.password:
            raise ValueError("broker_id, user_id and password are required")
        if bool(self.app_id) != bool(self.auth_code):
            raise ValueError("app_id and auth_code must be supplied together")
        if not isinstance(self.sdk_production_mode, bool):
            raise ValueError("sdk_production_mode must be a boolean")
        # Capacities include the trailing NUL in official
        # sdk/td/ThostFtdcUserApiDataType.h; validate before starting SDK threads.
        capacities = {"broker_id": 11, "user_id": 16, "password": 41,
                      "app_id": 33, "auth_code": 17, "user_product_info": 11}
        for name, capacity in capacities.items():
            value = getattr(self, name)
            if not isinstance(value, str) or "\x00" in value or len(value.encode("gb18030")) >= capacity:
                raise ValueError(f"{name} must fit the SDK text field ({capacity - 1} bytes)")
        for name in ("td_front", "md_front"):
            value = urlparse(getattr(self, name))
            if value.scheme != "tcp" or not value.hostname or not value.port:
                raise ValueError(f"{name} must be tcp://host:port")

    # 以环境和账户组合摘要隔离流水；摘要不是对流水内容的加密。
    @property
    def flow_directory(self):
        account = hashlib.sha256((self.broker_id + ":" + self.user_id).encode()).hexdigest()[:16]
        return Path(self.flow_root).resolve() / self.environment / account

    # 读取本地配置并兼容旧中文键；相对流水根目录基于配置文件所在目录。
    @classmethod
    def load(cls, path, *, environment):
        path = Path(path).resolve()
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        aliases = {"用户名": "user_id", "密码": "password", "经纪商代码": "broker_id",
                   "交易服务器": "td_front", "行情服务器": "md_front",
                   "产品名称": "app_id", "授权编码": "auth_code"}
        values = {aliases.get(k, k): v for k, v in raw.items()}
        if values.get("environment", environment) != environment:
            raise ValueError("configuration environment mismatch")
        values["environment"] = environment
        flow = Path(values.get("flow_root", "runtime"))
        values["flow_root"] = (path.parent / flow).resolve() if not flow.is_absolute() else flow
        return cls(**values)
