# 开发与维护

## 架构和约束

Rust 前端处理 stdio MCP、参数验证、会话状态和文档路由。`worker-bridge` 负责带序号的 JSON 行通道及所属进程组清理；Python worker 持有解释器和远程连接。
GUI addon 只负责在目标 ADS 中建立 provider 和登记快照。所有 ADS GUI API 必须通过 Qt 主线程调用，后台 watcher 只发布已取得的快照。
ADS 2024 的原生事件循环空闲时保留 GIL；addon 在主线程创建随应用持有的 Qt 定时器，每 100 ms 让出 1 ms，
使服务线程能处理认证并投递主线程调用。该逻辑仅用于内核 602，关闭 addon 时停止和释放；不是在后台直接操作 GUI。

`ads-protocol` 定义会话与 worker 数据类型，`tool-surface` 定义八工具和可选动态工具面，`docs-index` 实现只读 FTS5 检索。安装器根据实际可执行文件确定完整构建号并生成独立配置。
本地模式使用所选 ADS 自带 Python；外部 Python 需实际 SDK/ABI 兼容，不能用系统解释器替代工程验收。

文档构建器从所选安装的 HTML 生成版本独立缓存。内容指纹检查变化，写者锁串行化构建，临时代次验证成功后原子发布索引；已有读者继续使用不可变页。
生产排序只在 Rust 中维护，`query_corpus.py` 是简化开发预览，不应被当作另一份生产排序实现。

错误分为请求解码、用户异常、请求期限和实际连接失效。RPyC 请求到期保留有效会话；只有已确认传输失败才清理连接。
前端等待期限不调整 RPyC 期限。取消不保证停止代码，重试工程修改前应检查实际状态。

## 分层测试

离线进程测试需要 Linux、`python3` 和 Xvfb；不要求 ADS 或厂商文档。完整测试在宿主进程视图运行，
受限沙箱可能无法创建 X server 或观察其他进程。首次源码检出没有文档缓存时，真实文档集成检查会明确跳过，验证器的负例仍使用临时合成夹具执行。

```bash
python3 -m pip install --target work/runtime-dependencies -r tools/dependencies.txt
(cd mcp && cargo fmt -- --check)
(cd mcp && cargo clippy --all-targets -- -D warnings)
(cd mcp && cargo test --workspace)
python3 -m unittest discover -s tests
python3 tools/verify_docs_links.py
python3 tools/export_source.py --check-only
./tools/matrix.sh --quick --no-evidence
```

离线检查验证协议和错误控制，不能冒充实际 ADS 支持。真实工程需在独立 HOME、Xvfb 和工程目录中用目标安装自带 Python 执行：

```bash
python3 tools/check_package.py --ads-root /path/to/ADS
./tools/matrix.sh --no-evidence
./tools/matrix.sh --ads-root /path/to/ADS2025 --no-evidence
```

启用真实传输测试用 `ADS_MCP_RUN_TRANSPORT_TESTS=1`；原生文档对照用 `ADS_MCP_RUN_NATIVE_DOCS_TESTS=1`。
先在具有所需包、许可和显示环境的目标自带解释器中运行，不凭 Python 版本号推断业务可用。

`tests/test_public_projection.py` 保护失败日志和零测试拒绝；`tests/test_search_formats.py` 保护词边界和每条结果的证据。
隔离源码检查使用独立的 Python 导入路径。部署 RPyC 后，可以运行真实传输帧测试。
`clean-tree` 仍递归扫描；矩阵显式披露允许保留的自建工程/失败证据路径，完整条目写 JSON，终端只显示示例。
源码、语料和其他 work 路径没有通用豁免。

矩阵日志在本地测试目录中。默认汇总位置为：

```text
work/validation/EVIDENCE.md
```

不会自动改写公开的 `docs/VALIDATION.md`。
维护者审阅实际报告后更新公开的验证范围，保留日期、跳过原因和测试层级，不上传原始厂商回复或本机配置。
`--no-evidence` 不写汇总。`--only <子串>` 仅选择命中的门禁；没有匹配项返回失败。
`--ads-root <目录>` 只测明确指定的安装，可重复传入；适用于自动发现目录之外的安装。
完整离线套件包含 FTS5 文档与 TOML 配置工具测试，需要相应开发驱动；SDK、传输与工程验收仍须使用目标自带解释器，不能用系统 Python 的结果代替。
矩阵会将旧版解释器不满足的开发工具套件明确记为 SKIP，并继续执行原生 SDK 门禁。

ADS 2024 DE Python 3.10.8 缺 tomllib 和 SQLite FTS5；ADS 2025 DE Python 3.12.2 已有 tomllib，只缺 FTS5。
这不妨碍实际 SDK/求解门禁。需要补跑完整开发套件时，用对应 DE 解释器安装可选依赖到构建号独立目录：

```bash
/path/to/ADS2024/tools/python/bin/python3 -m pip install --only-binary=:all: --target work/developer-dependencies/602.update2.2 -r tools/developer-dependencies.txt
/path/to/ADS2024/tools/python/bin/python3 tools/run_developer_tests.py --dependencies work/developer-dependencies/602.update2.2
/path/to/ADS2025/tools/python/bin/python3 -m pip install --only-binary=:all: --target work/developer-dependencies/623.update2.3 -r tools/developer-dependencies.txt
/path/to/ADS2025/tools/python/bin/python3 tools/run_developer_tests.py --dependencies work/developer-dependencies/623.update2.3
```

这里的 FTS5 回退来自另一个 SQLite 构建；pip 不会改变 ADS 标准库原来的编译选项。
测试入口先实际创建 FTS5 表，再将 pysqlite3/tomli 仅映射到本次开发测试进程；不改 ADS site-packages、worker 或求解器。
矩阵自动使用上述构建号目录。没有适配本机 Python/平台的二进制 wheel 时仍跳过，不借用其他 ADS 版本的包。
包说明见 [pysqlite3-binary](https://pypi.org/project/pysqlite3-binary/) 和 [Tomli](https://pypi.org/project/tomli/)。
这些 SKIP 属于 DE tools/python，不能通过装进 FEM/EMPro Python 来修复；FEM 使用其本版 emproenv 与 EMPro 解释器，不能混用。
普通 MCP 用户无需安装这些开发依赖。若旧 pip 的 HTTPS 失败，可在联网环境下载适配 cp310/cp312 的 wheel，
再由对应 ADS Python 用 `--no-index --find-links <wheel-directory>` 安装；不要关闭 TLS 证书校验。
40 查询排序门禁逐版运行，准确目标缺失单列；未声明缺失使门禁失败。旧版缺少 829 页参考基准时，该覆盖项仍记为 SKIP。
逐版明确目标搜索、实际文档路径回读与工程检查仍须执行。
不使用 `--allow-user-home`，除非操作者明确授权使用该 HOME 的已有 GUI；普通维护测试应使用自建 GUI。

## 门禁

下表列举矩阵名称，不承诺每个环境都能运行。实际支持范围见 [验证记录](VALIDATION.md)。

| 门禁 | 验证内容 |
|---|---|
| `rust-fmt` | Rust 格式 |
| `rust-clippy` | Rust 静态检查 |
| `rust-tests` | Rust 单元与集成回归 |
| `python-tests` | 离线 Python 测试 |
| `server-offline` | 真实 stdio 前端、替身 worker |
| `docs-links` | 文档链接、入口与计数依据 |
| `source-distribution` | 检查源码归档清单 |
| `public-projection` | 在隔离源码目录编译并执行离线测试 |
| `search-formats` | 本版索引中的格式依据与缺失格式拒绝 |
| `clean-tree` | 仓库外溢的 ADS 配置/工程污染 |
| `docs-contract` | 每个本机语料的 Rust 字段、排序和缺页契约 |
| `native-docs` | 本机官方文档实际转发；无原生服务时明确跳过 |
| `docs-parity` | 文档协议、路径和版本路由 |
| `search-ranking` | 广查询排序回归 |
| `search-quality` | 明确目标首位、稳定性和版本隔离 |
| `docs-coverage` | 结构覆盖与声明缺口精确比对 |
| `python-version-tests` | 每版自带 Python 单测 |
| `transport-runtime` | 真实 SDK 和传输往返 |
| `remote-deadline` | 请求到期后的原命名空间恢复 |
| `guide-examples` | 指南 API 存在性和目标解释器实际执行 |
| `server-live-provider` | 真实 SDK provider 上的 MCP 往返 |
| `headless-local-session` | 自带解释器中的本地业务初始化 |
| `protocol-matrix` | 协议和非法请求边界 |
| `feature-parity` | 工具结构、帮助完整性与日志参数 |
| `session-loss` | 真实传输丢失后的清理与重连 |
| `session-loss-vs-stock` | 有参考程序时追加相同行为检查 |
| `gui-session` | 明确选定已注册 GUI 的检查 |
| `cancellation` | 明确选定会话的取消与后续恢复 |

## 工具入口

按任务定位脚本，而不是依赖历史阶段编号。路径均相对仓库根目录。

| 文件 | 用途 |
|---|---|
| `tools/ads_headless.sh` | 只管理自身创建的 GUI/Xvfb 实例 |
| `tools/build_docs_corpus.py` | 本机 HTML 与项目指南构建版本索引 |
| `tools/capture_tools_list.py` | 从有权使用的本机程序采集结构，剥离说明 |
| `tools/check_client_configs.py` | 在测试 HOME 核对客户端和导出配置 |
| `tools/mcp_test_client.py` | MCP 测试响应解包与独立显示分配的共享辅助函数 |
| `tools/check_guide_examples.py` | 指南代码存在性与真实执行 |
| `tools/check_package.py` | 解压包安装、文档缓存、SDK 和卸载 |
| `tools/client_config.py` | 导出各 agent 客户端配置 |
| `tools/run_developer_tests.py` | 目标自带 Python 的可选进程内开发依赖回退 |
| `tools/developer-dependencies.txt` | 不进入运行包的可选 Linux 开发依赖 |
| `tools/clean_local.py` | 预览或清理可再生成的构建缓存，保留程序和证据 |
| `tools/compare_execution_boundaries.py` | 本机执行长度、等待与恢复观察 |
| `tools/compare_remote_deadline.py` | 真实 SDK 受控 provider 的期限恢复 |
| `tools/drive_inspector.mjs` | 浏览器侧 Inspector 调试 |
| `tools/drive_mcp.py` | 会话发现、连接和执行的调试驱动 |
| `tools/export_source.py` | 按显式清单导出无历史的源码候选 |
| `tools/verify_public_projection.py` | 独立导出公开树后执行编译、测试与文档检查 |
| `tools/verify_search_formats.py` | 根据查询夹具检查实际搜索的格式依据 |
| `tools/fake_session_provider.py` | 不依赖 ADS 的协议替身 |
| `tools/install_addon.py` | 备份、合并和原子更新 addon 注册表 |
| `tools/matrix.sh` | 按目标安装组织分层门禁 |
| `tools/mcp_notify_check.mjs` | TypeScript SDK 通知检查 |
| `tools/native_corpus_spec.py` | 本机文档覆盖事实；不保存正文/示例 |
| `tools/package_release.py` | 只构建不含 ADS 材料的 standalone 包 |
| `tools/package_release.sh` | Python 打包入口的 shell 包装 |
| `tools/probe_mcp.py` | 单次 stdio 探针 |
| `tools/query_corpus.py` | 简化检索开发预览 |
| `tools/setup_runtime.py` | 统一安装、检查、状态和卸载 |
| `tools/start_inspector.sh` | 在维护环境启动 MCP Inspector |
| `tools/start_provider_from_compat.py` | 用所选解释器启动实际 provider |
| `tools/stock_paths.py` | 显式目标的参考程序和库定位 |
| `tools/supervise_gui.py` | 启动器跨进程替换的稳定归属凭据 |
| `tools/verify_cancellation.py` | 取消消息后的实际执行和恢复 |
| `tools/verify_clean_tree.py` | 生成配置与工程污染检测 |
| `tools/verify_docs_coverage.py` | 覆盖事实与已声明缺口检查 |
| `tools/verify_docs_links.py` | 文档链接、清单和计数依据检查 |
| `tools/verify_docs_parity.py` | 文档返回形状、路径与隔离 |
| `tools/verify_feature_parity.py` | 完整工具结构及帮助检查 |
| `tools/verify_local_session.py` | 本地初始化与持续执行 |
| `tools/verify_lost_session.py` | 受控断线后的状态清理与重连 |
| `tools/verify_protocol_matrix.py` | 协议/参数错误边界 |
| `tools/verify_rust_server.py` | 离线及实际 provider 的端到端检查 |
| `tools/verify_search_quality.py` | 明确相关度目标与确定性 |
| `tools/verify_search_ranking.py` | 广查询排序回归 |
| `tools/verify_session.py` | 显式目标会话的业务检查 |
| `tools/version_probe.py` | 实际 SDK、SSL 和 addon 能力探针 |


## Python 回归定位

| 测试 | 保护的边界 |
|---|---|
| `tests/test_ads_headless_instance.py` | 实例与 HOME 的隔离 |
| `tests/test_build_docs_corpus.py` | HTML 解析、模块/分类页和标识符 |
| `tests/test_check_guide_examples.py` | 示例验证不会用无关异常冒充预期 |
| `tests/test_client_config.py` | 客户端格式和特殊路径转义 |
| `tests/test_developer_runtime.py` | 回退前能力探测、原生优先、损坏依赖与缺失依赖区别 |
| `tests/test_clean_local.py` | 清理预览、程序/证据保留与符号链接边界 |
| `tests/test_corpus_publication.py` | 构建失败、并发读者与原子发布 |
| `tests/test_gate_exit_codes.py` | 空结果和跳过不伪装成功 |
| `tests/test_initialization_diagnostics.py` | 必要/可选导入与失败状态 |
| `tests/test_launcher_identity.py` | PID 复用不能授权信号 |
| `tests/test_matrix_filter.py` | 矩阵选择条件和空选择 |
| `tests/test_native_docs_backend.py` | 显式本机文档转发与版本约束 |
| `tests/test_protocol_pipe.py` | 管道、半帧、通知和 stderr 背压 |
| `tests/test_runtime_compat.py` | 文件权限、传输、Qt 和清理边界 |
| `tests/test_runtime_info.py` | 实际能力存在与业务保证的区分 |
| `tests/test_setup_runtime.py` | 安装、指纹、缓存和版本隔离 |
| `tests/test_source_export.py` | 源码归档范围、路径与链接校验 |
| `tests/test_verify_cancellation.py` | 取消门禁的失败控制 |
| `tests/test_verify_clean_tree.py` | 污染规则与窄豁免 |
| `tests/test_verify_docs_coverage.py` | 空内容和错误不是覆盖成功 |
| `tests/test_verify_docs_links.py` | 链接和计数检查的反例 |
| `tests/test_verify_docs_parity.py` | 错误传播与版本实际差异 |
| `tests/test_worker_protocol.py` | Worker 管道编码和帧大小 |
| `tests/test_worker_capture.py` | 默认输出与可选截断预算 |
| `tests/test_worker_error_formatting.py` | 异常与 MCP 错误信封 |
| `tests/test_worker_seed_parity.py` | 预导入与持久命名空间 |
| `tests/test_worker_transport_error_field.py` | 用户错误、请求到期和真断线的区分 |


Rust 集成测试位于 `mcp/crates/ads-mcp-classic/tests/`，覆盖工具结构、文档契约、通知、坏帧、取消与进程清理。
`tests/golden/tools_list.json` 只含结构，不能重新加入官方说明；`tests/fixtures/docs/` 只含路径、API 标识符、类型和计数。
更新夹具先审查真实差异，不能为通过门禁而直接覆盖期望。

## 归档与依赖

`distribution/source-files.txt` 列出源码归档的文件。新增或移除文件后运行
`tools/export_source.py --check-only`。运行包的构建方式见 [项目说明](../README.md)。
测试范围见 [验证记录](VALIDATION.md)。

构建缓存可定期清理，先预览再执行：

```bash
python3 tools/clean_local.py
python3 tools/clean_local.py --apply
```

该工具只删除 Cargo 中间产物和源码目录下的 Python bytecode，保留当前 debug/release 程序、
运行依赖、各版文档缓存和测试报告。清理后 Cargo 下次检查会重新编译依赖。
工程临时目录可按年龄单独预览；确认清单后再加 --apply：

```bash
python3 tools/clean_local.py --scratch-only --scratch-older-than-days 7
python3 tools/clean_local.py --scratch-only --scratch-older-than-days 7 --apply
```

只选择自建 work/engineering 下有成功 result.json/acceptance.json 的已完成测试目录，
按整棵目录最新修改时间计龄；活跃进程、`.keep`、失败、不完整和未知结果均保留。
成功 JSON 先存入本地清理回执目录，再删除较大的工程夹具；不会按整个 work 目录一概删除。
不加 --scratch-only 可同时选择既有构建缓存。默认仍只预览，不自动定时删除。

Windows 平台层和待实机步骤见 [Windows 说明](WINDOWS.md)。`tools/discover_ads.py` 只读发现安装，
`tools/file_lock.py` 为安装与索引提供平台锁；`host-platform` 封装进程身份与 Windows Job Object。
`tests/test_windows_support.py` 包含发现、DLL、认证与 Windows 原生权限/管道回归；原生项在其他平台跳过。

归档通过 `tools/archive_utils.py` 统一清除主机身份与时间；`SOURCE_DATE_EPOCH` 可指定归档时间。
`tests/test_release_artifacts.py` 验证归档复现、许可缺失/篡改负例及合成契约夹具。
打包按依赖版本验证 `distribution/license-overrides.json`，不联网猜测或自动接受新的许可文本。

## 按版本维护原创示例

`docs_corpus/guides/versions.json` 的 `variants` 将内核号及指南逻辑路径映射到
`variants/<kernel>/` 下的独立 Markdown。已实测构建使用 `verified_builds` 中的完整构建号，
其他构建按 `inventory_requires` 从自己的手册 API 选择指南。索引记录选中的源码，
示例门禁按该记录运行。正文更新会改变缓存指纹，下次构建在对应完整构建号下原子更新。
执行验收使用目标安装自带 Python。2024 示例使用 experimental_uu，2025 示例使用 db_uu，
两版库模式均使用枚举。

本版手册缺页时，执行门禁只允许同一完整构建号的实际 SDK 探针确认对象，并明确输出 `SDK-ONLY`；
无会话、探针失败或构建号不一致仍失败。探针不会新增手册记录，也不会借用其他版本索引。

