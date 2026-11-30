# ADSmcp 安装与使用

ADSmcp 为本机 ADS 提供 MCP 工具：会话发现、连接、Python 执行、工作区摘要和文档检索。
已在 Linux 上验证 ADS 2024 Update 2.2、2025 Update 2.3、2026 Update 2.1 与 2027 的外部 MCP 和自建 GUI。
每个版本默认使用其自带 Python，无需建立虚拟环境或复制 ADS 私有 Python 包。
这是外部插件工具：使用者须自行安装并有权使用 ADS，本项目不提供软件激活或 ADS 官方文档。

## 安装

将发布包解压到 ADS 安装目录之外，并保持该目录位置不变。在解压目录执行：

```bash
python3 tools/setup_runtime.py --ads-root /path/to/ADS
```

这里的安装驱动需要 SQLite FTS5，推荐使用系统 Python 3.12+；真正导入 ADS API 的子进程仍使用所选 ADS 的 Python。
2024/2025 自带 SQLite 没有 FTS5，直接用其解释器构建文档会明确报错；不需要为 ADS SDK 自建 venv。
其他版本自带 Python 若具备 FTS5，也可用来运行安装脚本。
脚本会检查实际包和内核版本、准备本地文档、备份并注册用户 addon、生成独立 MCP 配置。
Linux ADS Python 需要可用 DISPLAY；从正常 ADS 桌面环境安装，或用 `--display :N` 选择已运行
的 X server。该值保存在配置中，供不继承桌面环境的 agent 使用；显示号变化后重新安装/导出。
ADS 2024 默认使用 `xcb`，需要实际可用的显示；不要强制 `QT_QPA_PLATFORM=offscreen`，该组合在本机实测会使原生扩展段错误。
ADS 2024 GUI 另需主线程定时让出 GIL，bridge 会自动启用；2025 及以后不启用此兼容逻辑。
安装不会修改 ADS 安装目录或现有虚拟环境。使用 `--home <测试目录>` 可先检查独立配置。

运行包含固定版本的 RPyC、Plumbum 和许可文本。安装器读取所选 ADS 安装的 HTML，
在用户缓存目录生成该构建的索引。重复安装会复用有效且来源未变化的索引，缓存缺失或损坏时会重建。
如需使用本机 ADS 的原生文档服务，安装时指定 `--docs native`。

## 连接 MCP 客户端

安装输出会显示生成的配置文件，位于所选 HOME 的 `.config/ads-mcp/`。
不同客户端的包装不同，不能把 `mcpServers` 原样用于所有客户端。
用 `tools/client_config.py --config <生成配置> --client <客户端>` 导出后合并，保留其他服务器配置。
[客户端接入说明](CLIENTS.md) 覆盖 VS Code、Codex、Claude Code、Pi、DeepSeek Harness 和通用 stdio。
安装器只生成独立文件，不自动改写客户端设置。每个 ADS 构建号有独立条目。

重启所选 ADS GUI 后，在客户端调用 `list_sessions`，选择正确 PID，再调用 `connect_session`。
只有自己打算操作的 GUI 才应被连接。没有打开 GUI 时可以调用 `start_local_session`。

安装检查报告记录已导入包、可选导入失败和实际 API 对象是否存在；默认会话回复保持简明，
需要附加运行诊断时在 server 参数中选择 `--diagnostics`。
缺少某个新 API 时应使用该版本文档中存在的接口；连接成功不代表旧内核具有全部新 API。
`execute_python` 具有完整解释器访问能力，只交给可信客户端及可信脚本。

## 检查与卸载

```bash
python3 tools/setup_runtime.py --ads-root /path/to/ADS --check-only
python3 tools/setup_runtime.py status
python3 tools/setup_runtime.py uninstall --ads-root /path/to/ADS
```

`--check-only` 不注册 addon 或写 MCP 配置；状态查询不启动 ADS。
卸载只移除该安装的生成条目，保留其他 ADS 配置、其他 MCP 服务器及本地文档缓存。
最后一个安装移除后才注销共享 bridge addon。已复制进客户端的条目需在客户端手动移除。
正在运行的 GUI 不会被卸载器关闭；重启 ADS 使 addon 注册变更生效。

## 原路径升级与失效配置清理

保存工程并退出旧 ADS GUI 和使用旧 MCP 的客户端。若同时更新 MCP 运行包，先将新版
解压到固定目录并核对包内校验和，再从新版目录重新运行安装命令。ADS 覆盖原路径时，
`--ads-root` 继续指向该路径。安装器读取当前完整构建号，探测对应的自带 SDK，并按本机
手册生成或复用新版索引。
新配置写入后，会清理已登记但安装消失、或同一路径已换成其他构建的生成配置和客户端片段。
输出中的 `retired_builds` 列出清理的构建号。仍在原位置的并存版本和本地索引缓存继续保留。

只卸载了旧 ADS 时，可运行 `python3 tools/setup_runtime.py prune` 检查并移除失效记录。
清理范围是工具管理的 `.config/ads-mcp/`。在实际客户端设置中更新生成的启动命令、参数与
运行环境路径，保留已有的显式许可变量和客户端选项。许可仅在客户端中配置时，安装前也
需给桌面终端提供有效的许可变量，以供 SDK 探针使用。重启 ADS 和客户端后检查新会话。

## 多版本与可选设置

对每个 ADS 安装分别执行安装命令。文档按目标进程所属安装的完整构建号选择，避免把旧版
API 请求交给新版文档。原生会话只报告内核号时，会从该进程的可执行文件确认安装构建号。

`--python <路径>` 仅供已经安装匹配 ADS 包的外部环境；必须通过实际导入和版本检查。
默认 `--docs auto` 和显式 `--docs index` 均按该完整构建号构建本机 HTML 索引，
使用改进排序；重复安装按源文件内容指纹复用或更新缓存。`--docs native` 显式使用同版本
原生文档服务。检索与版本隔离见 [搜索说明](SEARCH.md)。高级参数、取消/超时边界和 Unix 传输见 `docs/RUNTIME_COMPATIBILITY.md`。

## 许可环境

本项目不做独立的 ADS 许可预检。真正操作 ADS API 或运行仿真时，仍由 ADS 自身使用其
已有许可配置。原生文档模式调用本机官方 MCP，也会继承它的许可要求；只使用 HTML
索引使用默认 `--docs auto` 或显式 `--docs index`。需要显式许可地址时，按 [客户端说明](CLIENTS.md) 在
server 的环境中传入本机有效配置，不把个人许可地址硬编码进公开示例。

许可变量可以来自 `.bashrc`、`/etc/environment` 或登录环境；MCP 继承启动它的客户端进程，
不会自行读取这些文件。隔离客户端未继承环境时，可在 MCP 的 env 节显式配置本机有效的
`ADS_LICENSE_FILE`、`EMPRO_LICENSE_FILE`，确需 Nexus 时再设置其许可变量。
变量存在不代表许可有效；由 ADS API/求解器自行判定。
安装探针及默认本地初始化各有 60 秒等待期限，失败后停止本次尝试并提示检查许可、DISPLAY 和 SDK，
不自动反复重试。显式 server `--timeout` 可调整本地初始化期限；后续执行代码仍保留其原有期限策略。
MCP 进程保留文档/诊断服务，失败的自有 worker 会回收，不会关闭用户 GUI。

## ADS 2024 原生启动排查

先确认 ADS 本身在当前系统上能正常启动。本机曾在不加载任何本项目 addon 的隔离启动中出现
`tcmalloc: Attempt to free invalid pointer`。用户在 Ubuntu 24.04 和 Fedora 44 上采用下面的方法处理：
安装发行版的 gperftools，并将 ADS 2024 自带的旧 tcmalloc 库改名备份，使动态加载器能使用系统库。
本项目随后在 Fedora 44、ADS 2024 Update 2.2（602.update2.2）上完成原生启动和工程验收；
Ubuntu 24.04 的处理结果由用户提供，未在独立 Ubuntu 环境重复验收。

该方法针对上述启动故障，不是所有 ADS 安装都必须执行的步骤，也不代表厂商支持范围。
已经能正常启动的安装无需改动。ADSmcp 安装器不会自动安装系统包或移动 ADS 文件。

先关闭该 ADS 2024 安装的 GUI、Python worker 和仿真进程，再按发行版选择一条安装命令：

```bash
# Ubuntu 24.04
sudo apt install libgoogle-perftools-dev

# Fedora 44
sudo dnf install gperftools-devel
```

包名和依赖见 [Ubuntu 软件包说明](https://packages.ubuntu.com/noble/libgoogle-perftools-dev)
与 [Fedora 软件包说明](https://packages.fedoraproject.org/pkgs/gperftools/gperftools-devel/fedora-44.html)。
安装后可用 `ldconfig -p` 检查系统 tcmalloc 是否可见。

实际库目录为 ADS 安装下的 `lib/linux_x86_64/`。将下面的路径换成自己的 ADS 2024 目录；
先检查三份原库仍在，且没有同名 `.bak`。已有备份时不要重复执行，避免混淆备份来源。
修改受保护的安装目录时需要相应文件权限。

```bash
(
    set -e
    cd /path/to/ADS2024/lib/linux_x86_64
    ls -l libtcmalloc.so libtcmalloc.so.4 libtcmalloc.so.4.1.0

    mv -n -- libtcmalloc.so libtcmalloc.so.bak
    mv -n -- libtcmalloc.so.4 libtcmalloc.so.4.bak
    mv -n -- libtcmalloc.so.4.1.0 libtcmalloc.so.4.1.0.bak
)
```

`mv -n` 不覆盖已有目标文件；保留原库，不复制或分发系统库和 ADS 库。重新启动 ADS 2024，
确认原生启动正常后，再执行 MCP 安装检查或独立工程验收。DE worker 仍需要可用 DISPLAY 和 xcb，
不能用此修复代替显示环境配置。

如需恢复原库，先关闭该安装的所有相关进程，并确认三个原文件名没有被其他文件占用，然后在同一目录执行：

```bash
(
    set -e
    cd /path/to/ADS2024/lib/linux_x86_64
    mv -n -- libtcmalloc.so.bak libtcmalloc.so
    mv -n -- libtcmalloc.so.4.bak libtcmalloc.so.4
    mv -n -- libtcmalloc.so.4.1.0.bak libtcmalloc.so.4.1.0
)
```

Windows 试验版的 MSVC 构建、安装发现、多版本选择和实机步骤见 [Windows 说明](WINDOWS.md)。
