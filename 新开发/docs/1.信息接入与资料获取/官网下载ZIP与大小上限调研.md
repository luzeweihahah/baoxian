# 官网下载 ZIP 与大小上限调研

> 状态：费率表 32 MiB 与共用 ZIP 资料获取已实现。大页数 PDF 的完整解析性能仍待验证。
> 日期：2026-12-02
> 固定集成基线：71f23fc524199dfd4284526977626518106a9737
> 范围：调研、隔离原型、中邮原试点四份定向补证及共用费率表下载上限。

## 结论

共用目录验收、Worker 和 Hermes 下载 ZIP 后解压，最终只保存通过核验的 PDF 成员。来源快照记录原 ZIP 的地址、大小和 SHA-256，以及成员名称、序号和 SHA-256。已知资料类型的单 PDF 包复用现有归属和解析流程，多成员包分别留存 PDF 并保持归属待确认。下文保留调研基线与原方案备选，现行规则见 [P1/P2 规格](P1-P2-Spec.md)。

平安四份现金价值 ZIP 的完整响应已留存，各含一份可由现有依赖 PdfDocument 打开的 PDF，可实施“保留原 ZIP → 有界读取成员 → 为成员创建独立原件身份 → 复用现有 PDF 解析”。本轮只验证 ZIP、CRC、成员摘要与 PDF 打开及页数，未运行完整 layout/OCR/数值表归一化，不能将可打开等同于解析验收通过。最大成员 42,713,213 字节却达 7,250 页，解析工作量不能仅以下载字节数判断。

中邮原试点的两份历史 ZIP 与两份超限费率表已完成定向补证。两份 ZIP 共 10 个 PDF 成员，逐一通过 CRC、SHA-256 和可打开性检查。目录名包含备案线索和部分停用日期，历史归属仍需核对成员正文。两份费率 PDF 实得 21,968,555 和 22,428,788 字节，均可打开。

共用下载入口已按资料类型将费率表提高到 32 MiB（33,554,432 字节）。现金价值表的上限为 100 MiB，其他 PDF 使用 20 MiB。两份中邮费率原件已通过共用下载器离线复验，哈希和页数均与留存回执一致。ZIP 原件与成员仍需单独的格式和溯源支持。

## 现行依据及取证边界

按 [项目状态](../../../PROJECT_STATE.md)、[P1/P2 规格第 6 节](P1-P2-Spec.md)、[Hermes 上游规格](Hermes上游资料获取规格.md)、[协会索引衔接规格](协会索引与官网原件衔接规格.md) 判断现行行为；旧规格中按名称归组等已被后续规格替代的描述不作为依据。

本机只读原证据根目录：

- 平安：C:/Users/zx/orca/workspaces/保险项目/adapter-pa/新开发/pa-evidence/live。核查 http.json、manifest.json、receipts/*.json 和 http/<sha256> 原响应。
- 中邮：C:/Users/zx/orca/workspaces/保险项目/adapter-post/.post-evidence。核查 manifest、pilot-manifest、capture.py、receipts 及 originals 清单。capture.py 使用普通 httpx 客户端和验收下载入口，没有平安式全响应缓存；16 份 originals 均为已成功 PDF，本次目标四份不在其中。

平安的可复算成员清单、原响应 URL、响应头、大小和父子摘要保留在 `research-download` 工作树的 `新开发/.runtime/zip-size-research/`，见 `inputs.json`、`real.json`、`results.json`、`probe.py` 和 `verify.py`。

## 实际字节与结构

平安均为 HTTP 200、application/zip;charset=UTF-8，Content-Disposition 为 PingAn_CashValue_Table.zip，chunked 响应。http/<sha256> 复算与 http.json 一致；逐 ZipInfo 读取完成并通过 ZIP CRC 校验。成员魔数均为 %PDF-，每包一个 PDF。

| planCode / versionNo | ZIP 实得字节 | 成员字节 | PDF 页数 | 原包 SHA-256 | 成员 SHA-256 |
| --- | ---: | ---: | ---: | --- | --- |
| 4052 / 4052-1 | 1606786 | 2015006 | 729 | a239e54c162fcc86a15c3723f8906b59248254fe7da0bbd760ac3c03aac2ac7d | acaf929e656ca7e1c87affdeab4be9e4aac7ed93b0cf0d3ad5824e04194f4847 |
| 1860 / 1860-1 | 2274684 | 3655170 | 985 | 763bbfcefab4504b7fe1e161ba2d1c0d4d72ff66a74a2a622e5ccf89d61f0545 | f0eff5a58b066cb3794233cab4265439f68bc2fedaf6aa3007c688f1be6bd6d3 |
| 2120 / 2120-1 | 2264357 | 3579781 | 1129 | 41c3c4b566b53057a489931ddfbef7e5bebbcd934994135bf4b2d0f232abe1af | 59646ec69aa7879fdd555b6f67a45306eb0456559b1cd7e16e09d5b495afb7b4 |
| 2143 / 2143-1 | 30231603 | 42713213 | 7250 | 0b3766d590e3a24b9e4dfdff2adcf1a2be4ebf93afa3f5d5f59cf32ea3834856 | 15463ef416b6f3d94530f94759cb4fb3b436ed95b35ed1dcddd5e7d34240c3bc |

来源下载入口为 https://life.pingan.com/ilife-home/product/getPlanClausePdf ，参数 planCode、versionNo 见表，attachmentType=12。来源行 ref 保留 catalog_key、row_key、version_key、field、item_key；4052/2143 为 products_Y、1860 为 products_N、2120 为 history_products_Y。它们是官网目录版本线索，不等于已经匹配协会产品或完成业务归属。对应失败回执 ID 前缀依次为 247f7842、75e2785e、07c6c537、0a926442。

4052、1860 的成员名正常中文；2120、2143 的默认 ZIP 解码名有乱码。不得用名称修复来改变成员身份或据此推断归属，应保留原文件名字段、编码标志、序号和摘要，显示名可另存候选编码解释。

四份平安 PDF 的首页都有现金价值列。最大样本 2143 的成员名按 GBK 作显示解读，是平安鑫瑞1号养老年金保险（分红型）的现金价值全表。分段抽查第 1、2、3、1,813、3,626、5,438 和 7,250 页，确认逐项列出年龄、性别、交费期、开始领取时间和保单年度。第 3,626 页另列「交清增额现金价值」。组合逐项展开及不同权益口径解释了页数和体积。该包为 30,231,603 字节，展开后单个 PDF 为 42,713,213 字节（约 40.73 MiB）。页面摘录和成员摘要保留在 Orca 会话证据 `pa-cash-value-pages.json`。

| 中邮目标 | 留存证据 | 缺口 |
| --- | --- | --- |
| 历史包 P020240929361192627698.zip | 详情 t20230629_6338.html；回执 183bcdde…；other_material / format | 未留包字节、大小、SHA、成员列表 |
| 历史包 P020230913368456009033.zip | 详情 t20230629_6366.html；回执 2961768a…；other_material / format | 同上，不能判断含 PDF、目录或其他格式 |
| 福享版费率 P020260618386943481397.pdf | 详情 t20260618_11007.html；回执 585f661c…；declaredBytes=21968555 | 实际流、SHA、页数和解析均未知 |
| 尊享版费率 P020260618386369520800.pdf | 详情 t20260618_11006.html；回执 8f00dc2f…；declaredBytes=22428788 | 同上 |

上表是原试点时的证据状态。全部来源域名为 `www.chinapost-life.com`，完整路径及字段在原回执的 `attachment.url`、`reference.row` 和 `sources` 中。

协调者按原回执 URL 补取四份原件，均返回 HTTP 200。ZIP 按 20 MiB、费率 PDF 按 32 MiB 分别检查声明和实收字节。两份 ZIP 完整读取成员并校验 CRC，所有非目录成员均为可打开的 PDF。完整原件、逐项 SHA-256、请求回执和可复跑脚本留存于 Orca 会话证据目录 `post-zip-size-samples/`。

| 补取原件 | 实得字节 | 内容复核 |
| --- | ---: | --- |
| P020240929361192627698.zip | 1,939,483 | 4 个目录项、6 份 PDF，文件夹标注 3 个备案版本及停用日期 |
| P020230913368456009033.zip | 927,681 | 2 个目录项、4 份 PDF，文件夹标注 1 个备案版本 |
| P020260618386943481397.pdf | 21,968,555 | PDF 可打开，共 749 页 |
| P020260618386369520800.pdf | 22,428,788 | PDF 可打开，共 765 页 |

## 限制来源、单位与跨链路传参

| 链路 | 基线行为与影响 |
| --- | --- |
| [downloader.py](../../apps/backend-python/baoxian_api/downloader.py) | PDF_MAX_BYTES=20×1024²=20,971,520；CASH_VALUE_TABLE_MAX_BYTES=100×1024²=104,857,600，均为二进制 MiB。material_max_bytes 仅现金价值返回 100 MiB。download_material 仅现金价值显式传 max_bytes，其余依赖 download_pdf 默认参数；后续费率调整必须同步这里，不能仅改查询函数。 |
| 同文件下载检查 | identity 编码时先检查 Content-Length，严格大于上限才拒绝；缺少/非法长度继续流式计数。aiter_bytes 对实际解码字节计数，超限块不加入 chunks。非 identity 编码不直接用压缩传输长度拒绝，以解码流限制为准。完整拼接后查 %PDF-，因此 ZIP 被 format 拒绝。too_large/format/empty 不自动重试。 |
| [catalog_acceptance.py](../../apps/backend-python/baoxian_api/catalog_acceptance.py) | 通过 download_material 按 kind 选限额；同 URL 先取最大限额下载，再逐 reference 应用自身限额。PdfDocument 可读后才写 originals/<sha>.pdf；离线 _verified 和 _report 也假定 .pdf 并复核大小。只让下载器接受 ZIP 会造成验收留存/读回不一致。 |
| [Worker runtime](../../apps/backend-python/baoxian_api/worker_runtime.py) / [采集服务](../../apps/backend-python/baoxian_api/document_ingestion.py) | runtime 的 download 闭包透传 **kwargs 到 download_pdf；download_candidate → download_material，ingest_candidate 使用 candidate.type。成功固定 documents/<sha>.pdf；失败返回 maxBytes/declaredBytes/receivedBytes，document_failure 表只保存 reason/message 等，数值字段没有独立列。 |
| [公司 Worker](../../apps/backend-python/baoxian_api/company_worker.py) / [Hermes upstream](../../apps/backend-python/baoxian_api/agent_runtime/upstream.py) | Hermes acquire_product_document 复用 processor.acquire_candidate，与 Worker 共用采集服务；prepare_numeric_handoff 只允许 stored、linked 的数值 PDF，复核源哈希、layout 类型和 document_version_id。ZIP 本身不能直接交接，成员要独立文档身份。 |
| [CompanyHttpGateway](../../apps/backend-python/baoxian_api/company_gateway.py) / [公司披露](../../apps/backend-python/baoxian_api/company_disclosures.py) | 直接 download_pdf，仅传 timeout，仍默认 20 MiB；不应顺带放宽所有保司披露。产品附件实现必须避免误走这个无资料类型入口。 |
| [对象存储](../../apps/backend-python/baoxian_api/storage.py) | put 用 BytesIO(body)、len(body)，get 用 response.read 全量读回；本封装未设 20/100 MiB 限额。未测试 MinIO 服务端极限，不将下载限制归因于 MinIO。 |
| [文档解析](../../apps/backend-python/baoxian_api/documents.py) | 原件按 sha 校验，数值表经 extract_mapping_input，layout 键绑定 document ID/type/sha。未在上述入口看到同下载器等价的 20/100 MiB 参数；读取、解析及 handoff 导出仍持有完整 PDF，不能因为下载成功就承诺内存和时延可接受。 |

chunks 加 b''.join 的瞬时内存可接近两份响应，再叠加 BytesIO、展开成员和 PDF 解析对象；HTTP 库可能先交付大块，流限制不是进程内存硬上限。首轮建议每个任务串行处理成员，使用临时文件增量写入、哈希和计数，解析独立有界任务，失败/取消清理临时文件，原 ZIP 保持不可变。

## 可实施方案与明确输入输出（待批准）

1. 仅留 ZIP：输入目录候选、来源、版本 ref 与有界响应；输出原包 SHA、实际大小、最终 URL、响应类型、原来源快照与 archived 状态。适合中邮历史包先保全证据，但没有 layout，不能标记四类 PDF 解析完成。需要扩展当前固定 .pdf 的存储/验收契约。
2. 有界成员读取：输入已校验的原包引用与策略版本；输出不可变成员清单，每项含 parentArchiveSha256、entryIndex、原名/编码标志、成员大小/压缩大小/CRC、成员 SHA、检测格式、提取结果。按 ZipInfo 而非字符串文件名读取，禁止 extractall 和执行内容。拒绝重复/大小写冲突路径、绝对路径、盘符、..、符号链接、加密、嵌套包和非 PDF；不支持项留清单与失败原因，不静默丢弃后宣称完整。
3. 成员接入：仅 PDF 成员在独立 sha 身份下复用现有解析。来源需串起 company → 官网目录行/版本 → 原 ZIP → entryIndex/member SHA → document ID → 产品归属决定 → documentVersionId → layout source_sha256。原 ZIP 与成员分别按内容去重，来源关联不可因相同内容去重而丢失。同包多产品、多历史版本需逐成员证据核验，不能整包继承为当前产品或按文件名猜配。中邮 other_material 保持历史/待分类，平安也继续走当前备案身份核验。
4. 现行 PDF 上限按 kind 区分，现金价值表为 100 MiB，费率表为 32 MiB，其他 PDF 为 20 MiB。ZIP 下载上限仍是待确认策略，未知历史包的原型按 20 MiB 验证。

展开建议首轮边界：最多 64 项、每 PDF 成员 100 MiB（费率确认后按 32 MiB）、累计 128 MiB；存储/解析逐成员串行。已测最大 40.73 MiB 成员在此范围内。页数超过 2,000 的文件先保留原件并返回 parse_deferred，另做有界分批解析验证，不能直接判下载失败；此建议会暂缓平安 2143 解析而保留下载成功。128 MiB/64 项与 2,000 页是本机首轮建议，不是已测性能容量，应通过最大真实样本测峰值内存与耗时后定值。

失败回执分下载、归档验证、成员读取、产品归属、解析五阶段，至少有 task/candidate/source ref、策略版本、maxBytes 和 declared/received、已留存 parent SHA、成员序号、失败原因及可重试性。成员失败不删除已留存 ZIP，也不让不完整包变为全量成功；重复提取按 parent SHA+entryIndex+策略版本复用，业务归属仍独立复核。父子关系需新增可读回的清单/关联契约，当前库表不能假定已有该能力，正式存储路线按项目协议另行批准。

## 最小可执行验证与复现

隔离目录 新开发/.runtime/zip-size-research，probe.py 使用标准库读取原留存，不执行包内内容；verify.py 使用本机现有 httpx 与 pypdfium2，对真实成员做 CRC、SHA、PDF 页面打开检查，并测试受控边界。results.json 记录全部结果。

实跑通过：4 个真实 ZIP；有效合成 ZIP；同名成员拒绝；../、绝对路径、Windows 盘符路径拒绝；exe 成员拒绝；展开单成员上限拒绝；生产 download_pdf 的 Content-Length 超限（max=10、declared=17）；缺长度实际流超限（received=16）；现金价值/费率参数传递与 too_large 不重试。合成 ZIP 使用真实已留存 PDF 字节，没有执行成员。本轮未覆盖的工程专项为损坏 CRC、加密、软链接、嵌套包、累计展开与成员数量超限、取消恢复和落盘原子性；这些在实施验收补齐。

默认 Python 没有 httpx；已有 venv 启动 verify.py 无输出失败，改用同版本系统 Python 显式加入既有 site-packages 后成功，未安装依赖。复现：在仓库根目录运行 Python，将 C:/Users/zx/Desktop/保险项目/新开发/.venv-python/Lib/site-packages 插入 sys.path，再用 runpy.run_path('新开发/.runtime/zip-size-research/verify.py', run_name='__main__')。probe.py 可直接 python 运行。原型未纳入生产测试，不访问数据库、队列、MinIO 或官网。

## 迁移与复测范围

费率上限由 downloader 的共用资料类型策略传给目录验收和采集服务，无数据迁移。ZIP 实施时需要同步目录验收、采集留存、Worker 与 Hermes 回执及解析入口，保留原包和成员各自的哈希及来源。

后续隔离联验可复用平安 4 份缓存、中邮 2 份 ZIP 和 2 份费率 PDF。验收覆盖包和成员独立哈希、来源读回、重复采集、版本变化、历史件保留、同包多成员归属、两类大小超限、同 URL 多 kind、成员失败、取消及重试。用隔离 MinIO 和测试库验证 Worker 与 Hermes 的一致表现及子 PDF layout 交接，再测 7,250 页样本的分批解析预算。

费率上限变更后，下载器、目录验收、官网网关和 Hermes 上游单元回归 26 项通过。保存的两份中邮费率原件已通过生产下载器的离线回放，验证 32 MiB 上限和原件读回。Markdown 链接与差异检查另行核对。
