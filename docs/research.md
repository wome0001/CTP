# 成熟 Python CTP 参考实现

调研日期：2026-11-29。原始目标是既有量化模型接入CTP；用户随后明确先完整实现底层，上层后续按需增加。

| 实现 | 原始来源与许可 | 本项目采用范围 |
| --- | --- | --- |
| openctp | [主仓库](https://github.com/openctp/openctp)、[Python绑定](https://github.com/openctp/openctp/tree/master/ctpapi-python)，BSD-3-Clause | 外围SWIG/directors参考和类型封装；保留许可，用用户6.7.13总包生成自有完整绑定 |
| vnpy_ctp | [主仓库](https://github.com/vnpy/vnpy_ctp)，MIT | 成熟网关对照；不引入框架、OMS和策略层 |
| ctpbee | [主仓库](https://github.com/ctpbee/ctpbee)，MIT | 候选对照；上游README声明维护不定期，未用作基座 |

研究包 openctp-ctp 6.7.11.0 提供本机CPython3.12 Windows64 wheel，已按PyPI SHA-256核对并做导入/API结构自检。当前自有实现不依赖它；6.7.11 wheel及上游默认旧SDK源码不冒充6.7.13 P1。

查询时 vnpy_ctp main 为6.7.11.5，PyPI为6.7.11.4，后者依赖vnpy；当前Windows wheel对应Python3.13。本机没有为此改造模型或安装其框架。

稀疏源码快照固定版本：openctp `1cc9b6a1fcd34398c9d7b2e0441fa2d484944acb`；vnpy_ctp `1be9bfb5292208e5c258cc769c90be4abe83f9a9`。这些不是完整可构建仓库，许可证及逐文件哈希见references和evidence/source_manifest.json。

官方来源由用户指定为 [SimNow API下载](https://www.simnow.com.cn/static/apiDownload.action)。自动访问仅取得探针页，未获得官方远程哈希，不冒充官网校验成功。采用用户提供的API总包及CHM帮助包，保留原件并做ZIP CRC/SHA-256核对；API总包内同时有交易6.7.13 P1、行情6.7.13的Windows/Linux64版本。

采用原则：复用官方二进制协议和成熟绑定外围，Python层完整覆盖公开接口并自行管理连接、请求和事件；不从零重写CTP私有网络协议，不把模拟成交当作柜台真实成交。完整性与联测状态按验收记录分别报告。
