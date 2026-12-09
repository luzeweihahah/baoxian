# Hermes 上游接入工具盘点

> 状态：现行代码盘点。新增对话工具已通过受控联验。

保险对话可提交选定产品的官网资料任务、按任务号查询进度、诊断当前产品的资料接入结果，并按章节或物理页查阅正式原件。诊断工具提供协会与官网各自的证据，原件工具提供可回查的版本与原页。 [对话工具定义](../../apps/backend-python/baoxian_api/insurance_conversation.py) · [任务状态摘要](../../apps/backend-python/baoxian_api/conversation_crawl.py#L23) · [产品资料证据工具](../../apps/backend-python/baoxian_api/conversation_materials.py)

## 已有入口

| 入口 | 已有能力与实际范围 |
| --- | --- |
| 独立上游任务 `run_upstream` | `lookup_product_index` 按任务产品 ID 读主库详情，已有协会详情证据、当前及历史原件和逐类官网结果。`read_association_index` 读取已授权类别的一页协会索引，返回任务范围内的匹配项和游标。`query_product_catalog` 查询保司官网根目录或行关联子目录，返回候选，并可记录逐类查证结果。`acquire_product_document` 校验本任务候选及备案归属，再经共用服务获取和留存原件。`prepare_numeric_handoff` 将本任务已关联的费率或现价原件与同源布局输出到任务目录。可使用调用方提供的已有采集任务上下文，由调用方管理任务生命周期。 [工具定义](../../apps/backend-python/baoxian_api/agent_runtime/upstream.py#L398) · [产品详情读回](../../apps/backend-python/baoxian_api/agent_runtime/upstream.py#L122) · [运行契约](../../apps/backend-python/baoxian_api/agent_runtime/upstream.py#L555) |
| 独立保司披露任务 | `query_company_disclosures` 和 `acquire_company_disclosure` 已支持友邦公司概况、偿付能力报告及限定报告期，查询和获取回执与原件保存于任务目录。公司 ID、法人及官网域名由 runtime 核验。 [法人及域核验](../../apps/backend-python/baoxian_api/agent_runtime/upstream.py#L76) · [披露工具](../../apps/backend-python/baoxian_api/agent_runtime/upstream.py#L488) · [首轮验收范围](Hermes上游资料获取规格.md) |
| 保险对话中的 Hermes | 网页和 WorkBuddy 共用的保险对话已有产品搜索、选择、已核验公式证据与三个试算工具。本次为原生 Gateway 和进程内两种执行方式接入 `submit_company_document_task(product_ids?)` 与 `get_crawl_task(task_id)`。提交默认取当前已选产品，也可给出同一保司的非空产品 ID 列表。公司取自主库，后端已有接口创建任务，由 Worker 处理。回执保留任务号和状态，同回合重复范围复用回执，提交结果未知时先核对任务列表。 [进程内工具](../../apps/backend-python/baoxian_api/insurance_conversation.py#L367) · [Gateway 插件](../../apps/backend-python/baoxian_api/agent_runtime/insurance_plugin.py#L117) · [共用 HTTP 入口](../../apps/backend-python/baoxian_api/app.py#L531) |
| WorkBuddy MCP 及 HTTP | stdio MCP 直接发布的是 `insurance_chat`、会话列表、会话读回和三个试算工具。WorkBuddy 经 `insurance_chat` 使用保险对话中的采集工具。现有内部 HTTP 另有产品、文档、公司、采集任务、报告和待确认相关接口，中台和服务可直接调用。 [MCP 注册](../../apps/backend-python/baoxian_api/insurance_mcp.py#L74) · [HTTP 接口与副作用](../0.项目整体/后端Python接口与测试行为映射.md#http-路由逐项核对) |
| Worker、CLI 与业务服务 | Worker 处理协会索引、官网资料和官网发现，并按配置驱动队列及复查。单条协会详情人工刷新由 `baoxian_api.association_operator` 发起。整站目录取样、续跑和离线逐引用验收由 `baoxian_api.catalog_acceptance run/read` 处理，有独立证据目录。 [Worker 组装](../../apps/backend-python/baoxian_api/worker_runtime.py#L72) · [人工详情刷新](协会详情人工刷新.md) · [目录验收 CLI](../../apps/backend-python/baoxian_api/catalog_acceptance.py#L395) |

## 已补齐的资料核查入口

| 能力 | 运行方式与证据 |
| --- | --- |
| `diagnose_product_materials` | 通过当前产品详情读取协会披露、最近官网结果和现行、历史原件。回执分别保留「协会未知」「明确未提供」「已披露未找到」「下载失败」「归属待确认」的证据，历史件与当前件分别列出。 [产品详情实现](../../apps/backend-python/baoxian_api/products.py#L229) · [逐类状态语义](../0.项目整体/后端Python接口与测试行为映射.md#协会索引详情证据) |
| `read_product_document` | 核查当前产品文档归属，按章节或物理页读取条款、说明书正文，提交版本、哈希、源快照、原页与文字跨度。复用同版解析或按需解析，正文查阅可独立于公式发布运行。 [工具契约](../0.项目整体/保险Agent对话HTTP契约.md#产品资料核查工具) · [隔离回归](../../apps/backend-python/tests/test_conversation_materials.py) |

验收覆盖后端会话与解析 19 项、固定 Hermes Gateway 4 项、MCP 4 项，全部通过。隔离 MySQL 与 MinIO 使用留存的 13 页友邦官网条款，验证正文、来源快照、文档版本、SHA-256 和第 1 页引用随会话读回。原件解析回执保留 `completed_with_warnings`。本机证据记录于 `conversation-materials-tests/aia-retained-materials.log`。

## 仍缺的 Hermes 入口

| 能力缺口 | 现有依据与业务影响 |
| --- | --- |
| **保险对话按证据补查官网目录或候选** | `run_upstream` 已能按目录键、关键词、页码和子目录引用继续查证，再以候选 ID 取原件。当前对话新增工具提交 Worker 任务，仍没有会话内逐页补查和核对同名候选的入口。只有需要让 Hermes 从实时来源选择补查路径时，才有必要接入现有上游工具。涉及原件归属时继续沿用同一备案校验与人工待确认。 [上游目录查询](../../apps/backend-python/baoxian_api/agent_runtime/upstream.py#L265) · [候选获取](../../apps/backend-python/baoxian_api/agent_runtime/upstream.py#L337) · [现行归属规格](协会索引与官网原件衔接规格.md) |
| **按协会记录号补取详情** | `read_association_index` 只读取索引页。备案号和四类披露清单由索引 Worker 的详情链路收集并存入产品库。单条 `termsno` 刷新可保留共享游标，由现有 CLI 让操作者完成协会官方验证。Hermes 可先读已有证据，再提示具体缺哪条记录及需要的人工步骤。详情接入若要在会话内续接，需要专门的人工交互入口。 [Worker 详情刷新](../../apps/backend-python/baoxian_api/index_worker.py#L20) · [有界操作入口](协会详情人工刷新.md) |
| **缺官网时为单家保司发起发现** | 既有 `company_site_discovery` task 可接明确的 `companyIds`。Worker 从协会披露按法人匹配，现有官网有值时不覆盖，无法确认时保留待确认。对话目前只能提交已有官网的产品资料任务。若需要对话从「公司官网未配置」继续，可复用现有的单公司任务，完成后查状态再决定是否提交产品资料。 [创建任务](../../apps/backend-python/baoxian_api/app.py#L552) · [官网发现 Worker](../../apps/backend-python/baoxian_api/site_worker.py#L21) |
| **保司披露查询范围** | 友邦公司概况和偿付能力已有独立上游工具，保险对话尚无对应入口。扩至其他保司或披露类型还需来源契约、解析及留存验收。保司产品官网 adapter 走的是「产品基本信息」目录，现有产品覆盖与法人登记不能替代公司披露适配。 [披露实现](../../apps/backend-python/baoxian_api/company_disclosures.py#L233) · [现行产品适配边界](产品接入与会话联验.md#接入链路与模块分工) |

## 保留在现有业务入口的操作

- **索引批量入库、复查与整司采集。** 协会按类别创建索引任务，可限定页数或销售日期，由 Worker 按共享游标写库。复查按设置和到期状态触发。整司产品和批量官网发现已有 HTTP 入口。若对话确有更新需求，可先读类别覆盖与任务状态，再由明确的业务请求决定要不要提交有界任务。 [协会索引与报告 HTTP](../../apps/backend-python/baoxian_api/app.py#L505) · [索引 Worker](../../apps/backend-python/baoxian_api/index_worker.py#L46) · [复查调度](../../apps/backend-python/baoxian_api/index_refresh.py#L6)
- **任务维护与人工裁决。** 任务列表、SSE、取消、续跑、重试和按失败单元建子任务都已有 HTTP 入口。状态查询可供 Hermes 回答问题，维护操作涉及队列和进度。待确认列表可提供诊断线索，归并、指定归属、采纳更正和选择官网继续走现行中台人工确认。 [任务维护](../../apps/backend-python/baoxian_api/app.py#L578) · [待确认与必要校验](../0.项目整体/后端Python接口与测试行为映射.md#http-路由逐项核对)
- **解析、存储与验收。** 原件下载、ZIP 处理、校验、快照和留存由共用服务执行。一键解析已有确定性入口，解析结果可复用。整目录续跑、哈希读回、覆盖报告和采集缺口核对继续由验收 CLI 完成。Hermes 有业务判断价值的环节在读版次与来源、解释缺口、选择是否补查。 [共用接入链路](产品接入与会话联验.md#接入链路与模块分工) · [保存解析结果](../../apps/backend-python/baoxian_api/documents.py#L183) · [逐引用验收 CLI](../../apps/backend-python/baoxian_api/catalog_acceptance.py#L395)

本盘点依据现行需求、工具注册、HTTP 契约和业务实现。新增工具通过 14 项会话回归、3 项固定 Gateway 验证及 1 项隔离 Worker 联验。Worker 联验使用友邦和中国人寿的受控官网样本，实际走任务 API、BullMQ、MySQL 和任务状态读回。线上覆盖以既有逐家验收为准。 [任务工具回归](../../apps/backend-python/tests/test_conversation_crawl.py) · [固定 Gateway 回归](../../apps/backend-python/tests/test_insurance_gateway_native.py) · [Worker 联验](../../apps/backend-python/tests/test_company_worker.py) · [项目状态](../../../PROJECT_STATE.md) · [现行验收记录](产品接入与会话联验.md)
