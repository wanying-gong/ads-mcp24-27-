# ADS 版本支持

下表列出本机实际验证过的构建。

| 版本 | 完整构建号 | 默认解释器 | 本机证据 |
|---|---|---|---|
| ADS 2024 Update 2.2 | 602.update2.2 | 自带 Python 3.10.8 | 外部/自建 GUI、Unix 传输、工程、S 参数仿真及文档；需满足原生系统库依赖 |
| ADS 2025 Update 2.3 | 623.update2.3 | 自带 Python 3.12.2 | 外部/自建 GUI、Unix 传输、工程、S 参数仿真及文档 |
| ADS 2026 Update 2.1 | 641.update2.1 | 自带 Python 3.13 | 本地/自建 GUI、工程、S 参数仿真、文档和解包安装 |
| ADS 2027 | 650.shp | 自带 Python 3.14 | 同上，另有本机原生 MCP 对照 |
| ADS 2027 Update 0.1 | 651.update0.1 | 自带 Python 3.14 | Linux 本地及 GUI 工程、文档、RFPro 与新版 MCP 对照 |

安装发现读取所选目录的 `config/de_ver.cfg`，识别任何格式有效的完整构建号。
例如安装根目录改过名字或并存多个小版本时，可重复传入
`python3 tools/discover_ads.py --root /path/to/ADS` 的 `--root` 参数。
SDK 提供完整构建号时，安装探针会核对到补丁版。只有内核号可用时，
探针要求使用该安装内的 Python，并在报告中注明识别依据。

每个完整构建号单独建立文档索引。未实测的构建可从自己的手册索引选择符合 API 条件的
入门指南。指南标注需在该构建执行验证。工程功能覆盖以目标 SDK 和求解器实测为准。

TLS-PSK 用于具备对应 SSL API 的运行时。2024/2025 已实测私有 Unix socket 加 challenge-response，长 HOME 的端点使用短路径私有目录，凭据仍留在 HOME。
2024 需要可用 DISPLAY 和 xcb；文档构建驱动需要 SQLite FTS5，与 worker 的 Python 版本分别选择。
外部 Python 只在实际 SDK 与内核兼容时用于本地模式；远程模式仍受目标传输要求限制。

```bash
python3 tools/version_probe.py --help
./tools/matrix.sh --no-evidence
```

能力探针中的对象存在性与工程支持是两件事。完整测试层级见 [开发指南](DEVELOPMENT.md)，当前结果见 [验证记录](VALIDATION.md)。
