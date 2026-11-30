# 参考 MCP 的兼容范围

以 ADS 2027 `ads-mcp 0.7.0` 与 Update 0.1 `0.7.1` 的八工具契约为参考。Update 0.1 的工具输入类型、必填项和顺序保持原样，输入 schema 移除了 `title`。本项目按所选构建对齐 schema、握手和参数错误载荷。服务器身份、参数帮助、知识说明和 HTML 搜索实现独立维护。
不能将这一目标描述成全部行为逐字节 1:1，也不能由工具列表存在推断所有 ADS 版本或仿真器等价。

对照分别检查握手、会话生命周期、Python 命名空间、异常、工程保存重开、真实仿真、文档路径、取消和断线恢复。各方只在独立工程和自建 GUI 中执行。
已知有意差异包括必要 SDK 初始化失败时拒绝启动、活动工作区刷新、失效连接清理及 HTML 检索排序。
原生文档后端只转发所选安装中的程序，继承其启动和许可要求。

官方说明文字不作为公开测试基准保存；`tests/golden/tools_list.json` 只保留结构事实。
`tools/capture_tools_list.py` 同样剥离说明文字。运行时帮助由项目编写，已测错误字符串作为互操作契约保留。
错误载荷可能含 `error` 或 `success=false` 而 MCP `isError=false`；客户端应检查实际载荷。

参考程序的同分搜索顺序可能波动，本项目索引用固定字段排序。连接后的 `list_sessions.active` 从匹配会话的注册记录刷新工作区路径；需要确认当前工程时，`workspace_summary` 会查询实际工作区。

Update 0.1 的两侧均省略已取消且尚未发出的回复。650 及更早构建仍返回执行结果。GUI 代码可以继续完成，后续调用仍可读取原命名空间。详见 [运行时](RUNTIME_COMPATIBILITY.md)。

使用同一版本的本机 ADS 安装可以复核协议和工具契约。

```bash
python3 tools/verify_protocol_matrix.py --stock --ads-root /path/to/ADS2027
python3 tools/verify_feature_parity.py --stock --ads-root /path/to/ADS2027
```

脚本使用本机许可环境。[验证范围](VALIDATION.md)
