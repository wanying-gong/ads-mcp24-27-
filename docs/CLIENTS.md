# 将 ADSmcp 接入 agent 客户端

ADSmcp 是本机 **stdio MCP server**。客户端启动 Rust 可执行文件，再通过标准输入/输出调用
八个工具；不需要为它申请模型 API key，也不需要将其安装到模型提供商的云端。
实际 ADS 操作在同一台机器上的 ADS GUI 或所选 ADS 自带 Python 中执行。
已测 ADS 构建见 [版本矩阵](VERSION_MATRIX.md)，各客户端的实际连接范围见 [验证记录](VALIDATION.md)。

## 先安装运行时，再配置客户端

在解压后的 standalone 包中执行，替换 ADS 路径：

```bash
python3 tools/setup_runtime.py --ads-root /opt/Keysight/ADS2027
```

请从能正常运行 ADS 的桌面终端安装。Linux ADS Python 本身要求可用 DISPLAY；安装器会把
当前 DISPLAY 保存到生成条目，也可用 `--display :N` 显式选择已运行的 X server。
agent 后续从不带 DISPLAY 的环境启动时，仍使用该条目。桌面会话或显示号变化后需重新安装/导出。

安装器默认使用该 ADS 自带 Python，准备本机文档和 GUI bridge，输出独立配置文件，例如
`~/.config/ads-mcp/mcp-650.shp.json`。它不会改写 VS Code、Codex、Claude 或 Pi 的设置。
运行目录应保持不变；移动包后重新安装并更新客户端中的绝对路径。

以下示例在包目录运行。先设置生成配置的位置：

```bash
PROFILE="$HOME/.config/ads-mcp/mcp-650.shp.json"
python3 tools/client_config.py --config "$PROFILE" --name ads-2027 --client generic
```

导出器只向 stdout 输出配置，不覆盖客户端文件，不自动读取或加入许可地址等环境值。
有多个条目的输入需用 `--server <源条目名>` 明确选择。新安装使用 `ads-650-shp` 这样的
通用名称；旧配置中的点号会在导出时转成连字符。下面统一取别名 `ads-2027`。
各版本使用不同名字，例如 `ads-2026`、`ads-2027`，并分别选择对应生成文件。

## 通用 stdio 配置

支持 `mcpServers` 的客户端可合并导出的完整条目。下例仅表示格式；优先使用导出器保留
本机实际的 Python、依赖、缓存、DISPLAY 和 HOME 路径：

```json
{
  "mcpServers": {
    "ads-2027": {
      "type": "stdio",
      "command": "/opt/adsmcp/bin/ads-mcp-classic",
      "args": ["--home", "/home/YOUR_USER"],
      "env": {
        "HPEESOF_DIR": "/opt/Keysight/ADS2027",
        "ADS_MCP_PYTHON": "/opt/Keysight/ADS2027/tools/python/bin/python3",
        "DISPLAY": ":YOUR_DISPLAY_NUMBER",
        "ADS_MCP_CACHE": "/home/YOUR_USER/.cache/ads-mcp",
        "ADS_MCP_DOCS_BACKEND": "auto",
        "PYTHONPATH": "/opt/adsmcp/dependencies"
      }
    }
  }
}
```

`command` 是单个可执行文件，参数放在 `args`；不要将整条 shell 命令塞进 `command`。
`DISPLAY` 必须用本机真实值替换，不能把示例占位符当成可用显示。
使用绝对路径；JSON 中的 `~`、`$HOME` 不保证由客户端展开。保留已有的其他服务器条目。
发布包附公开 RPyC/Plumbum，不要求用户创建 venv。源码构建的依赖准备见项目 README。

## VS Code

VS Code 的配置取决于当前选中的 agent harness。

- Local harness 的 `.vscode/mcp.json` 或用户 profile `mcp.json` 使用顶层 `servers`：
  `python3 tools/client_config.py --config "$PROFILE" --name ads-2027 --client vscode`。
  在命令面板打开 **MCP: Open User Configuration** 或工作区 MCP 配置，合并输出；通过
  **MCP: List Servers** 查看启动日志和工具。
- Copilot harness 的便携配置使用 `mcpServers`，可放在工作区根 `.mcp.json` 或
  `$COPILOT_HOME/mcp-config.json`（未设置时为 `~/.copilot/mcp-config.json`）。使用
  `--client generic` 的输出；不要把 `servers` 包装直接复制过去。

SSH/容器工作区应把 stdio server 配在实际安装 ADS 的执行主机上。
[VS Code 配置参考](https://code.visualstudio.com/docs/agents/reference/mcp-configuration)。

## Codex（桌面、CLI、VS Code 扩展）

```bash
python3 tools/client_config.py --config "$PROFILE" --name ads-2027 --client codex
```

将输出的 `[mcp_servers."ads-2027"]` 和其 `.env` 表合并到 `~/.codex/config.toml`
（自定义 `CODEX_HOME` 时使用该目录中的文件），保留现有配置。输出形状如下：

```toml
[mcp_servers."ads-2027"]
command = "/opt/adsmcp/bin/ads-mcp-classic"
args = ["--home", "/home/YOUR_USER"]
startup_timeout_sec = 30
tool_timeout_sec = 300

[mcp_servers."ads-2027".env]
HPEESOF_DIR = "/opt/Keysight/ADS2027"
ADS_MCP_PYTHON = "/opt/Keysight/ADS2027/tools/python/bin/python3"
DISPLAY = ":YOUR_DISPLAY_NUMBER"
ADS_MCP_CACHE = "/home/YOUR_USER/.cache/ads-mcp"
ADS_MCP_DOCS_BACKEND = "auto"
PYTHONPATH = "/opt/adsmcp/dependencies"
```

`codex mcp list` 查看注册项，`codex mcp get ads-2027` 查看该条目；在新会话中验证一次真实
工具调用。Codex 可用 `env_vars` 转发启动环境中的许可变量；如确有需要，将
`env_vars = ["ADS_LICENSE_FILE"]` 放在服务器主表内、`.env` 子表之前。也可在 `.env` 明确设置。
[OpenAI Docs：MCP 配置](https://learn.chatgpt.com/docs/extend/mcp)。

## Claude Code

用户范围添加命令（Bash）：

```bash
claude mcp add-json --scope user ads-2027 "$(python3 tools/client_config.py --config "$PROFILE" --name ads-2027 --client entry)"
claude mcp get ads-2027
```

项目范围可把 `--client claude` 的输出合并到项目根 `.mcp.json`，在 Claude Code 中用 `/mcp`
检查连接。`add-json` 接受单个 server 对象，因此命令使用 `--client entry`，不传外层
`mcpServers`。需要时设置客户端的工具超时以容纳真实仿真。
[Claude Code MCP 文档](https://code.claude.com/docs/en/mcp)。

## Pi agent

当前 Pi 已内置 MCP。使用下面输出，合并到用户 `~/.pi/agent/mcp.json` 或可信项目的
`.pi/mcp.json`：

```bash
python3 tools/client_config.py --config "$PROFILE" --name ads-2027 --client pi
pi mcp list
```

导出包含 `timeout: 300` 和 `exposure: "direct"`，让八个工具直接可见。在已有交互会话中执行
`/reload` 后用 `/mcp` 检查。旧版本若通过 `pi-mcp-adapter` 接入，遵循该扩展的配置；
安装该扩展可能替换内置 MCP，勿把两套状态混为一谈。空闲自动停止 server 的设置会重置 REPL。
[Pi MCP 文档](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/mcp.md)。

## DeepSeek Harness（dsh）

它通过 `@deepseek-ai/dsh-mcp-client` 插件接入，不直接读取通用 `mcpServers` 文件。
先导出一个独立 Cordis overlay，再按需启动：

```bash
python3 tools/client_config.py --config "$PROFILE" --name ads-2027 --client deepseek > ads-mcp.cordis.yml
dsh web --patch "$PWD/ads-mcp.cordis.yml"
```

生成的结构为：

```yaml
- insert:
    - id: mcp-ads-2027
      name: "@deepseek-ai/dsh-mcp-client"
      config:
        serverName: ads-2027
        transport: stdio
        command: /opt/adsmcp/bin/ads-mcp-classic
        args: ["--home", "/home/YOUR_USER"]
        toolCallTimeoutMs: 300000
        env:
          HPEESOF_DIR: /opt/Keysight/ADS2027
          ADS_MCP_PYTHON: /opt/Keysight/ADS2027/tools/python/bin/python3
          DISPLAY: ":YOUR_DISPLAY_NUMBER"
          ADS_MCP_CACHE: /home/YOUR_USER/.cache/ads-mcp
          ADS_MCP_DOCS_BACKEND: auto
          PYTHONPATH: /opt/adsmcp/dependencies
```

长期使用时将该 `insert` 合并到 `$DSH_HOME/cordis.patch.yml` 或选定 profile 的 patch，保留
原有插件。工具会以 `mcp__ads-2027__<工具名>` 形式出现。需要许可变量时在 `config.env`
显式加入该值或按 DSH 文档引用 `process.env`。不同客户端对工具名的转义可能不同。
[官方 MCP 插件](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md)
与 [overlay 使用方法](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/user/guide/mcp-memory.md)。

## ADS 许可与文档后端

ADSmcp 不添加独立的许可证预检，也不要求为了 MCP 再提供一份许可证。ADS API、原生文档
程序和仿真器按各自已有机制获取许可。若它们需要显式许可地址，在客户端的 server `env`
中设置 `ADS_LICENSE_FILE`，值沿用该机器已能正常工作的 ADS 配置；不要把个人配置提交 Git。

- `index`：读取本机 HTML 生成索引；仅检索文档无需调用官方 MCP 或做 ADS 许可预检。
- `native`：两个文档工具调用已安装的官方 MCP，保留其返回，也继承其许可要求。
- `auto`：为所选完整构建号准备本机 HTML 索引，使用本项目排序；2027 也如此。

希望不依赖官方 MCP 的文档启动条件时，安装使用 `--docs index`；也可在已生成条目的 `env`
中选择 `ADS_MCP_DOCS_BACKEND=index`，并先为对应安装构建索引。不要将许可问题当作包未安装，
也不要将 MCP 握手成功当作 ADS API 已初始化成功。

## Agent 验收与使用顺序

新配置连接后，让 agent 完成以下检查；使用同一个服务器进程保持会话：

1. `get_docs({"path":""})`、`search_docs({"query":"workspace"})`，确认文档可读。
2. `list_sessions({})`。要操作 GUI 时由用户选择目标 PID，再 `connect_session`；MCP 与 GUI
   必须使用同一 HOME 才能发现同一注册目录。无 GUI 时调用 `start_local_session({})`。
3. `execute_python({"code":"print(de.version()); print(db.__name__)"})`，确认真实 ADS API 可用。
   检查工具的 `isError` 以及载荷 `success/error`，不要只看“Connected”。
4. 在已有工作区上执行设计前先读文档、调用 `workspace_summary`；没有工作区时摘要报错是正常的。
5. 本地会话用完后 `disconnect_session({})`。断线或客户端重启后重新初始化，先核对已有工程再重试变更。

八个工具：`list_sessions`、`connect_session`、`disconnect_session`、`start_local_session`、
`execute_python`、`workspace_summary`、`search_docs`、`get_docs`。不同客户端可能给它们加服务器前缀。

## 排错与验证范围

- 没有工具：检查配置包装、服务器名、绝对路径和客户端 stderr；不是给 server 配模型 API key。
- 有工具但无法执行：核对目标自带 Python、共享库、实际许可环境和初始化诊断。需要图形环境的
  安装必须具有可用 DISPLAY；仅设置 Qt offscreen 不能代替它。默认本地 worker 使用 Qt offscreen，
  并保留显式平台设置；官方 GUI 应使用其正常 Qt 平台。
- 找不到 GUI：检查 HOME 和 addon 是否在 ADS 重启后加载；不要连接陌生 PID 来试错。
- 版本错配：为每版分别安装、配置，不把 2027 的 Python 指向 2026 内核。
- 远程/容器客户端：stdio 进程及其 ADS 安装必须处于可访问相同工程和会话的环境；本项目不提供 HTTP endpoint。
- 输出被截断或超时：先检查客户端预算；server 默认不附加输出截断或前端 worker 执行期限。
  `--hardened` 才启用额外大小限制，`--timeout` 设置前端等待期限。远程 RPyC 另有与已测官方一致的
  约 30 秒请求期限；`result expired` 后脚本可能继续运行、命名空间应保留，先检查实际状态再重试。
  提高客户端或前端期限不会移除 RPyC 期限；长批量任务可使用本地会话或该版本公开的异步 API。

配置语法与互操作实测分别记录在 [验证范围](VALIDATION.md)。仅核对某客户端的配置格式，不代表已在
该客户端完成整个模型驱动的设计流程。功能差异见 `docs/COMPATIBILITY_CONTRACT.md`。

默认会话结果的字段和错误信封按官方已测行为返回；错误载荷可能伴随 `isError=false`。
安装检查报告保留真实初始化信息，需要额外运行诊断时可在 server 的 `args` 中追加 `--diagnostics`。
详见 [兼容契约](COMPATIBILITY_CONTRACT.md) 和 [搜索说明](SEARCH.md)。
