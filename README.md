# ADSmcp

ADSmcp 是 Keysight Advanced Design System (ADS) 的本机 MCP 服务。通过支持 MCP 的客户端，可以连接 ADS GUI、启动本地 Python 会话、读取工作区，以及搜索当前 ADS 构建的 API 文档。

项目使用 Rust 前端和 Python worker。运行 ADS 操作需要用户自行安装 ADS 并配置有效许可。项目包附有安装说明和使用指南，ADS 手册索引在用户机器上生成。

## 安装

从可以正常启动 ADS 的桌面终端，在解压后的运行包目录执行以下命令：

```bash
python3 tools/setup_runtime.py discover
python3 tools/setup_runtime.py --ads-root /opt/Keysight/ADS2027
```

安装器读取所选安装的 `config/de_ver.cfg`，使用其完整构建号生成配置与文档索引。小版本可以直接选择安装目录。覆盖升级到新构建后，重新运行安装命令以准备新索引，再更新客户端配置。

安装结果中的 `configuration` 字段给出生成的配置文件。将下面的路径替换为该字段的值，再运行导出命令：

```bash
python3 tools/client_config.py --config /path/to/mcp-profile.json --name ads --client codex
```

将输出合并到客户端配置。导出器支持 Codex、VS Code、Claude Code、Pi、DeepSeek Harness 和通用 stdio。重启 ADS GUI 后可用 `list_sessions` 查看会话。[安装说明](docs/INSTALLATION.md) · [客户端配置](docs/CLIENTS.md)

建议使用带 SQLite FTS5 的 Python 3.12 或更新版本运行安装器。ADS 操作默认使用所选版本自带的 Python。ADS 2024–2027 的具体实测构建见 [版本矩阵](docs/VERSION_MATRIX.md)。

## 工具

| 用途 | 工具 |
|---|---|
| 发现和连接 ADS GUI | `list_sessions`、`connect_session`、`disconnect_session` |
| 启动 Python 会话并检查工作区 | `start_local_session`、`execute_python`、`workspace_summary` |
| 查询所选版本的文档 | `search_docs`、`get_docs` |

`execute_python` 使用当前用户权限。请在可信客户端中连接目标会话，核对工作区后再执行修改。[工具契约](docs/COMPATIBILITY_CONTRACT.md) · [安全说明](SECURITY.md)

## 从源码构建

构建需要 Rust stable 和 C 工具链，SQLite 随 Rust 依赖编译。安装与打包脚本使用 Python 3.12+。可以在未安装 ADS 的机器上编译和运行离线测试。

### Linux x86_64

```bash
cargo fetch --manifest-path mcp/Cargo.toml --locked
cargo build --manifest-path mcp/Cargo.toml --release --locked
python3 -m pip install --target work/runtime-dependencies -r tools/dependencies.txt
python3 tools/setup_runtime.py --ads-root /path/to/ADS \
  --binary "$PWD/mcp/target/release/ads-mcp-classic" \
  --dependencies "$PWD/work/runtime-dependencies"
```

### Windows x64（PowerShell）

安装 Rust MSVC 工具链及 Visual Studio C++ Build Tools（含 Windows SDK）。Windows ADS 的原生运行范围见 [Windows 说明](docs/WINDOWS.md)。

```powershell
cargo fetch --manifest-path mcp/Cargo.toml --locked
cargo build --manifest-path mcp/Cargo.toml --release --locked
py -3 -m pip install --target work/runtime-dependencies -r tools/dependencies.txt
py -3 tools/setup_runtime.py --ads-root 'D:\EDA\ADS2025' `
  --binary "$PWD\mcp\target\release\ads-mcp-classic.exe" `
  --dependencies "$PWD\work\runtime-dependencies"
```

### 打包与测试

```bash
cargo test --manifest-path mcp/Cargo.toml --workspace --locked
python3 -m unittest discover -s tests
python3 tools/package_release.py
```

打包脚本在 Linux 生成 tar.gz，在 Windows 生成 ZIP。若使用 Windows Python 启动器，将脚本命令中的 `python3` 换成 `py -3`。[开发指南](docs/DEVELOPMENT.md) · [验证范围](docs/VALIDATION.md)

## 许可

项目代码使用 [MIT 许可](LICENSE)，依赖许可见 [第三方说明](THIRD_PARTY_NOTICES.md)。ADSmcp 是独立项目。ADS 安装文件与手册由用户通过其 ADS 安装取得。[许可与分发](docs/DISTRIBUTION.md)


