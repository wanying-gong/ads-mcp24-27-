# 许可与分发

ADSmcp 通过本机 ADS 安装操作工程并读取该构建的 API 文档。ADS、其文档和运行许可由 Keysight 提供。
本项目的 [MIT 许可](../LICENSE) 适用于项目贡献。依赖及其许可证见 [第三方说明](../THIRD_PARTY_NOTICES.md)。

Python 兼容层早期参考 ADS 提供的实现，随后按本机接口和行为重构，并保留互操作所需的协议约定。
源码包包含项目代码、测试和使用指南。运行包另附可执行文件、运行依赖及许可文本。
文档索引从所选 ADS 安装生成，并存放在本机缓存目录。

运行包使用 `tools/package_release.py` 构建。源码归档由 `tools/export_source.py` 生成，
文件清单见 `distribution/source-files.txt`。本地缓存、ADS 安装文件及用户配置由使用者自行管理。

