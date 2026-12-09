# 协会资料 OCR 固定候选复审

## 范围与结论

- 初始基线 `269a609f1ff697da2d41ae5ef971943b0c8c6332`
- 初审候选 `36dde3b95fce4994eed1d4be6a319dc81f8bc74e`
- 集成候选 `8583a6f832b10cf933666efab58c360ef1c2edc6`
- 两段祖先关系已核实。全量差异 29 个文件，初审后差异 10 个文件。两段 `git diff --check` 均通过，代码工作树干净。
- 使用同一独立 Orca Codex 会话，只读审查 Spec 与 Standards。实际使用 `C:/Users/zx/.agents/skills/dev-review/SKILL.md`、`C:/Users/zx/.agents/skills/orchestration/SKILL.md` 和 `orca skills get orchestration`。读取共用技能索引、项目状态、工作区入口、Coordinator 新书接入工作区的《协会资料OCR规格》，以及派工给出的三处初审、质量、存储证据。未使用 DSH。生产存储、数据库和归一化代码或数据均未修改。验证产物在本票 scratch。

**Spec**：AC-01、AC-03 的专项故障测试和 AC-05 通过。AC-02 缺真实可辨读现金价值表。AC-04 单服务实例和隔离测试桶范围通过，双实例并发仍有覆盖缺口。**Standards**：保留两项 P2，分别涉及正式键并发与入口文档。首轮真实业务覆盖仍未达到完整验收。

## Spec 验收

| 验收 | 结论 | 证据与缺项 |
| --- | --- | --- |
| AC-01 | 通过定向回归 | 原生费率、现金价值、条款及说明书的 schema、格网、合并结构、源哈希、坐标及公开 API 契约检查通过。相关回归共 50 项，49 通过，1 项因历史真实 PDF/layout 评估目录未配置跳过。 |
| AC-02 | 部分通过，S3 仍有 P1 样本缺口 | 真实条款 3/11 页、34 个章节候选和 49 块。真实说明书 3/8 页、3 个章节候选和 23 块。说明书原图第 2 页核对「投保须知：」「保险费的支付：」「主要保障利益：」，三处像素框分别为 [184,149,299,180]、[186,290,329,314]、[186,482,348,509]，均待复核。真实费率 1/1 页有两张格网，34/34 金标金额与源区域、行列吻合，6 个非数值/表头单位槽未通过。受控现金价值第 2 页续接第 1 页，第 3 页重复表头仍需复核，10/10 金标通过。真实现金价值固定 3 页均无格网。 |
| AC-03 | 通过故障和诊断专项 | 输入页序、页图及 PDF 哈希、绑定像素、缺页、不可识别、缺模型、对象写入失败分别验证。绑定独立 layout、证据清单、正式键三个失败阶段都没有发布新正式对象，诊断给出失败键。正式键写失败后，已暂存证据在正式键发布前不能通过两个读回入口。支持同键重试。双实例竞态另见 Standards。 |
| AC-04 | 单实例及隔离桶通过，双实例仍有 P2 | 新隔离 MinIO 2/2 项通过，四类回读分别使用真实条款 3/11、真实说明书 3/8、真实费率 1/1、受控现金价值 3/3。绑定文档 401 的原有 HTTP saved-layout 与正式对象和证据绑定 layout 字节一致。实际运行验证了清单与正式键写失败、后续同键发布和复用，验证了来源 PDF 或页图分别缺失及 SHA 不符。另用无正式 ID 附件验证同样四种错误同时阻止按来源读回与重复复用。 |
| AC-05 | 通过量化和复现 | 固定 14 张图的 SHA 全部一致。全量、开发、留出以及三引擎全量记录评分均逐字节重放。引擎版本、权重哈希、页级状态和 CPU/峰值内存可查。自动确认业务结果的范围仍未验证，固定批次 14/14 页需复核。 |

### S1、S2、S4、S5 复审

- **S1 已修复，发布并发例外见下文。** `association_layouts.py:289–305` 先写独立 layout，再写清单，然后条件创建正式键。隔离 MinIO 在清单和正式键写入时分别用不存在的隔离目标桶触发 S3 失败。附加内存探针在独立 layout 写入时注入故障，确认清单和正式键均缺失。清单尚未持久化时重跑 OCR 的计时可改变独立 layout 内容哈希，来源、清单和正式键稳定。清单已持久化后的重试保持 layout 键和内容不变，继续提交返回 reused。
- **S2 已修复。** `documents.py:181–190` 对普通强制重跑执行完整、含警告和部分旧结果的保护。条款、说明书单测经 HTTP 422 确认 partial/failed 保留原字节，数值回归也通过。普通成功强制重跑继续更新传统正式键，旧 HTTP 读当前版本。已绑定的源清单仍固定原发布字节，之后读回或复用遇到不同正式字节明确返回 `existing_saved_layout_conflict`。
- **S4 已修复。** `association_layouts.py:182–188,337–374` 在读回和复用时读取来源对象并核对字节 SHA。已绑定四种来源损坏由真实 MinIO 辨别。未绑定附加探针分别删改 PDF 和页图，两个入口返回各自的 missing/hash_mismatch，恢复原件后同清单键复用，解析器累计只调用一次。
- **S5 已修复。** `tests/measure_numeric_pdf_ocr.py:145–155` 把有检测框且没有业务格网的数值页标为 `business_failed`，逐页保留 OCR 状态、失败原因和耗时。三页真实现金价值分别为 42、44、40 个初次框和 61.788、53.333、45.965 秒，3/3 无格网。隔离读回亦逐页给出 `ocr_grid_missing`，尝试 1–3 页，覆盖 0/8。
- **S3 说明书已修复，真实现金价值仍待输入。** 人工对照说明书原图裁片和候选布局，目录页无章节，三个真实标题均留有坐标和待复核状态。重跑真实现金价值第 1 页与额外留存第 4 页的同像素 8 倍最近邻和双三次探针，两页均为 1754×1241，当前判线参数下横线和竖线像素均为 0。两种放大仅有第 1 页 1/12、第 4 页 0/12 个同串，唯一同串也无法从原图确认。第 4 页 SHA 为 `4451d05c4e7f48a35c6217285e50f04749d8d248b5517cf67dd72e1621e727c9`，单列诊断，未计入固定 14 页。待取得可人工辨读的协会现金价值原页，再核验格网、数值和坐标。

### 固定评估分母

| 分组 | 业务页 ok / partial / failed | 有 OCR 框 | 金标数值准确且对位 / 观察 / 金标 | 非数值正确 | 结构通过 | 正文 CER |
| --- | --- | --- | --- | --- | --- | --- |
| 全量 14 页 | 7 / 4 / 3 | 14/14 | 52/52/52 | 0/9 | 37/44 | 116/427 |
| 真实 10 页 | 6 / 1 / 3 | 10/10 | 34/34/34 | 0/6 | 10/16 | 49/311 |
| 受控 4 页 | 1 / 3 / 0 | 4/4 | 18/18/18 | 0/3 | 27/28 | 67/116 |
| 留出 9 页 | 3 / 3 / 3 | 9/9 | 44/44/44 | 0/8 | 30/37 | 35/173 |

真实 34 个金额全部来自费率页，真实现金价值可辨读数值金标分母为 0。受控 18 个金额由受控费率 8 个和受控现金价值 10 个组成。固定清单另记录 18 个原件未入批页号。RapidOCR 与 PaddleOCR 的原图引擎 CER 为 116/427、124/427，均为 52/52 数值命中，结构检查在引擎轨道不支持。Python 3.14 Paddle 不可用对照为 0/14 有框和 0/52 覆盖。RapidOCR/PaddleOCR 的引擎 CPU 热页 p50/p95 为 7.040/20.231 和 17.800/61.362 秒，峰值工作集 589,484,032 和 1,196,978,176 字节。质量候选端到端 CPU 热页 p50/p95 为 18.037/61.788 秒，峰值 801,366,016 字节。这里引用留存实跑计时，复审重放评分，实际以集成候选和固定 RapidOCR 权重复跑 MinIO 解析及现金价值像素探针。未重跑 Paddle 推理。初审后，合入质量提交 `ea4875b6fee6e8572e163879625e1cd31a6132e0` 至固定集成候选之间只变更存储/服务文件及其测试，正文解析器和评估脚本逐文件未变。

## Standards findings

1. **P2 · 多服务实例下普通非强制写可覆盖同键刚发布的协会结果。** `documents.py:85–86,151–152,166–190` 的锁是实例内的；`association_layouts.py:196–213,253` 对协会写采用共享实例锁和条件创建。单实例交错测试通过，MinIO 对同对象的两次条件创建只有一胜者。附加探针使用两个 DocumentService 实例共享存储。普通 `force=False` 在首次 exists 判空后暂停，协会提交清单和正式键并读回成功，再恢复普通路径，普通无条件 put 覆盖协会已发布字节。已复现普通成功和普通失败两种返回。后者使传统 GET 读到失败内容，两个变体都令来源读回和同键重试转为冲突。当前风险范围是共享同一存储的多实例调用。建议普通首次发布也使用持久层条件写并在竞争失败后读回胜出结果，继续保留显式成功强制重跑的语义。
2. **P2 · 入口文档仍把扫描数值解析排除在外。** [新开发/README.md](C:/Users/zx/orca/workspaces/保险项目/association-ocr-rereview/新开发/README.md:27) 仍称数值入口仅支持原生 PDF，[PROJECT_STATE.md](C:/Users/zx/orca/workspaces/保险项目/association-ocr-rereview/PROJECT_STATE.md:55) 仍描述旧范围。候选的数值扫描路径已返回 grid 与 OCR 诊断。建议同步公开入口与项目状态，写明扫描结果的复核条件及旧保存路径语义。四份关联文档的 21 个相对链接目标存在，仓库未找到独立文档检查脚本。

按受审差异及实际命令，未发现范围越界、数据库迁移、生产回填或归一化改动。

## 执行与证据

使用 `../association-ocr-02/新开发/.runtime/ocr02/backend-env/Scripts/python.exe`，`-X utf8`，`PYTHONPATH` 指向候选的 backend-python 与 tests，`BAOXIAN_OCR_MODEL_DIR` 指向 OCR-02 的 `models`。真实留存根为 `C:/Users/zx/Desktop/保险项目/新开发/.runtime/hermes-tool-demo`。第 4 页读取主工作区 `新开发/.runtime/association-detail/太平盛世吉祥终身寿险/pdf-pages/05_19d8f877-6333-4513-be02-e904d246db93_VALUE.PDF-p004.png`。

- `git rev-parse HEAD 36dde3b95fce4994eed1d4be6a319dc81f8bc74e 269a609f1ff697da2d41ae5ef971943b0c8c6332`、`git merge-base --is-ancestor` 两段、`git diff --stat`、`git diff --check` 两段及 `git status --porcelain=v1`。
- `python -X utf8 -m unittest -v test_numeric_pdf_layout test_text_pdf_layout test_numeric_pdf_ocr test_saved_layouts test_association_ocr_eval test_numeric_agent_eval test_agent_artifacts test_agent_numeric_tables`。49 通过，1 跳过，留档复跑 13.153 秒，见 `rereview-unit.log`。
- `python -X utf8 <scratch>/rereview-publication-probe.py [--failed-ordinary]` 和 `python -X utf8 <scratch>/rereview-unbound-probe.py`。两种跨实例变体、独立 layout 写失败及未绑定来源损坏探针均命中断言。
- `docker run --rm -d --pull never --name baoxian-ocr-rereview-a8568c5755e9 --tmpfs /data -p 127.0.0.1::9000 -e MINIO_ROOT_USER=… -e MINIO_ROOT_PASSWORD=… pgsty/minio:latest server /data`，只使用本机已有镜像及临时凭据。`python -X utf8 -u -m unittest -v test_storage` 的两个测试在 260.243 秒内通过。测试代码清理随机桶，子进程退出时执行 `docker stop baoxian-ocr-rereview-a8568c5755e9`，返回该容器名，`--rm` 销毁容器。
- MinIO 实测端点 `127.0.0.1:56276`，正式链路所在隔离桶为 `python-tdd-713ab6539f22464f8121ab1dae5b66c0`。对象清单共 32 个，30 个协会前缀、1 个 PDF、1 个正式 layout。证据 `rereview-minio-objects.json` SHA-256 为 `d8f6bc07cab5d2bbcca9eeafa0d977bf58c1418c1d8c77c37537d0f9e9f56d59`。401 的正式键是 `layouts/v1/401/rate_table/1be68c29480e699e95bf0d0c0023a564280ca467e6d45887066c2b444de63c3f.json`，正式、证据内 layout 和 HTTP 三处共同 SHA-256 为 `a2c1d2dbb03542ec6da41e87f38a6b4309c13a6e443d2ca60680c4f10757a08d`。
- `python -X utf8 新开发/scripts/association-ocr-eval.py verify-images --retained-root <留存根>`。14 个 SHA 一致，清单 SHA-256 为 `bff2446a67ba5aea8a348b2c1a8b9dffc7966379aab36d1130f08a816b5eebfe`。用 `score --split {all,holdout,development} --run <质量证据>/baseline/parser-run-common-text-projection.json --run <质量证据>/candidate/parser-run.json --out <scratch>/rereview-score-*.json` 逐字节重放三份归档评分。另以 OCR-02 的 `rapidocr.json`、`paddleocr-cp313-ascii.json`、`paddle-cp314.json` 跑 `score --split all`，与初审引擎评分逐字节一致。
- `python -X utf8 <质量证据>/probe-cash.py <scratch> <受控热身图> <真实第4页> <真实第1页>` 重跑成功，见 `cash-pixel-probe.json`。用 `rereview-doc-links.py` 检查批准规格、新开发 README、评估 README 和引擎测量说明。
