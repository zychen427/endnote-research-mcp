# EndNote科研管理

在 Codex 中用中文指令控制本机 **EndNote X9（19.1）**：导入文献、去重、建立研究主题组与导入批次组、补全中文题名，并将有摘要或全文支持的重要结论写入对应栏目。

本插件包含 Skill、23 个本地 MCP 工具和 Windows 数据库适配器。翻译与结论提取使用当前 Codex 模型，无需另配大模型 API Key。它通过本地接口维护 EndNote 库，在 Codex 中使用；不会在 EndNote 菜单中新增按钮。

## 0.1.9 导入预览

在已建立的隔离会话中调用 `endnote_preview_import`，提供 `references`，或同时提供 `path` 和 `format`（ris 或 xml）。每批 1 至 200 条。返回新增、重复和冲突数量及逐行结果。行号从 1 开始，`same_as_row` 指向本批较早的记录。预览不写入条目或分组。正式导入重新检查，遇到冲突整批停止。文件解析失败时先修复文件再预览。

DOI 链接会移除查询参数及片段。相同 DOI 对应不同规范化题名时须人工核对。PDF 全文核验要求前两页参考文献之前同时出现题名和完整 DOI，缺少 DOI 或排版导致识别失败时可单独读取摘要。

## 已实现功能

| 功能 | 实际行为 |
|---|---|
| DOI 入库 | 请求 Crossref 核实 DOI 和题名，导入期刊文章元数据 |
| 文件入库 | 读取 UTF-8 RIS、EndNote XML 期刊文章；允许输入已经核实的结构化元数据 |
| PDF 附件 | 将本地 PDF 复制到库的 PDF 目录，写入内部附件链接；提取前核对 DOI |
| 去重 | 核对 DOI，再核对规范化题名与年份；歧义或冲突停止处理 |
| 自动分组 | 创建 EndNote 原生组集/自定义组，写入并核验成员；支持同一文献进入多个主题组 |
| 中文题名 | 英文 Title 保留，中文译名写入 Translated Title |
| 主要结论 | 写入 Custom 1；摘要来源自动标记“仅依据摘要” |
| 证据记录 | Research Notes 保留 DOI、原文短引文、页码/位置、证据来源与限制 |
| 写入保护 | 完整副本、读回、完整备份、原库变化检测和恢复信息 |

## 本机字段配置

示例库为 `C:\EndNoteResearch\Library.enl`。已核对 `RefTypeTable.xml`：期刊文章的“主要结论”为 Custom 1（字段 25），中文题名为 Translated Title（字段 46）。默认只补空白栏目，保留已有人工结论。其他库可以指定路径，但列名与字段别名可能不同；请先运行环境检查。

## 环境与安装

- Windows；本机安装且可正常使用的 EndNote X9 19.1。
- Python 3.10 或更新版本；依赖固定为 `mcp==1.29.1`，PDF 解析使用 `pypdf>=5,<7`。
- Windows 自带 32 位 PowerShell 用于 EndNote 的 32 位嵌入式数据库引擎。
- 可运行本地 MCP 与 Skill 的 Codex 客户端。

解压后在插件目录执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install.ps1 `
  -Python python `
  -EndNoteDirectory 'D:\Software\Endnote' `
  -Library 'C:\EndNoteResearch\Library.enl'
```

脚本建立专用 Python 环境并生成 `.runtime.json`。该文件是本机运行配置，不含 API 密钥；打包源代码时排除它。在用户名含非 ASCII 字符的机器上，用 `-RuntimeDirectory` 与 `-StateDirectory` 指定 ASCII 目录，例如 `C:\EndNoteResearch\runtime` 和 `C:\EndNoteResearch\state`。

ZIP 内含本地 marketplace 清单。注册插件目录并安装：

```powershell
codex plugin marketplace add '完整路径\endnote-research' --json
codex plugin add endnote-research@endnote-research-local --json
```

新对话中选择插件。安装到客户端不等于已经在当前对话注入工具；工具发现检查应使用真实安装目录。修改源文件后通过插件安装流程更新，不直接编辑 Codex 缓存。

## 使用示例

> 将这些 DOI 导入 示例，按研究主题分类，并建立本次导入的批次组；补全中文标题，依据摘要或已有 PDF 提取主要结论，保留已有人工内容。

> 导入这个 RIS，将文献加入“SOA氧化应激”组，有全文的记录保留关键实验条件和证据页码。

> 检查缺少中文题名或主要结论的文献，补全有可核实来源的条目，列出需要提供摘要或全文的文章。

实际流程为环境检查、完整副本、入库/去重、来源获取、Codex 翻译与阅读、主题分组、字段写入、表与成员核验、备份提交、EndNote 原生打开检查。处理期间目标库必须保存并关闭；Skill 可调用正常关闭工具保存并关闭目标库。若编辑器或保存对话框阻止关闭，插件会明确报告，不能强制结束 EndNote。

## 结论质量

结论不得由题名推断。写入时需要核实 DOI、从本次会话取得的文本来源 ID、支持结论的原文短引文和位置。工具核对引文存在于正文或摘要；模型仍须审核证据是否真正支持结论、数字与条件是否对应。

没有摘要或正文时保留空白，报告 `NA`。扫描 PDF 尚需 OCR；本插件不内置 OCR。英文题名翻译不要求全文。结论通常 2–4 句，保留关键量值、实验条件、比较基准和适用边界。

## 写库、备份与恢复

数据库操作仅发生在 ASCII 路径下的完整副本。提交前检查原库是否发生外部修改，保存 `.enl` 和整个 `.Data` 的完整备份并核对 SHA-256；成功后读回验证。

EndNote X9 使用 MyISAM，普通数据库事务不能保护本流程。`.enl` 和 `.Data` 替换也不是跨文件原子事务。插件保存 `.endnote-recovery-<会话ID>.json`、完整备份和替换前的 `.Data.previous-<会话ID>`；程序崩溃或系统断电时，先关闭库并检查恢复文件。调用 `endnote_restore_backup` 可恢复插件创建的完整备份，同时保留恢复前副本。不要删除备份来节省空间，除非已另行确认恢复点。

每次阶段修改也保留恢复快照。大库与大量附件会增加磁盘占用；当前版本适合先用有限批次验证。原生打开验证独立于数据库校验：只有观察到 EndNote 中的记录、字段及分组显示，才应报告原生验证成功。

## 支持范围与局限

- 原生库写入只在 EndNote 19.1/X9 上验证，其他版本不能套用本适配器。
- 当前导入适配只支持期刊文章；XML ref-type 为 17，内部数据库 reference_type 为 0。
- Crossref 不保证提供摘要；不会自动突破网站访问限制下载全文。可直接使用已有本地 PDF。
- RIS 必须为 UTF-8；其他编码应先转换。结论写入要求核实 DOI。
- 原生分组目前支持自定义组，不写智能组规则，不改变已有组成员。
- 本插件不自动同步 EndNote 在线账号，也不处理团队并发编辑。
- 文字送入当前 Codex 会话进行翻译和阅读；完整库副本、PDF、备份与工作目录保留在本机。
- PDF 附件写入后由 EndNote 自行维护其检索索引；没有声称直接更新 PDF 全文索引。

## 文件与资料

- `skills/endnote-research/SKILL.md`：完整中文流程与证据要求。
- `server/server.py`：MCP 工具入口；`server/core.py`：X9 库副本与写入逻辑。
- `server/bridge.ps1`：调用安装目录中的 `libmysqld.dll`；交付包不分发 EndNote DLL。
- `scripts/install.ps1`：环境配置；`tests/`：接口与库副本验证。

一级接口资料：[MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk/tree/v1.29.1)、[Crossref REST API](https://www.crossref.org/documentation/retrieve-metadata/rest-api/)、[EndNote 官方帮助](https://docs.endnote.com/)。X9 字段、表结构和分组格式依据本机原生库副本检查与 EndNote 界面验证，属于版本相关适配，不是官方稳定 API。




