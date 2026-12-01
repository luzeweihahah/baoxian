# 协会 OCR 返修 S3 / S5

> 状态：本机离线验收记录

固定基线 **36dde3b95fce4994eed1d4be6a319dc81f8bc74e**。固定清单 14 页，真实 10 页、受控 4 页。既往独立审查证据在同级 Orca scratch 的 4bf50b45e8c3cd4613d42ca264204c1f 目录。输入保留原图、RapidOCR 权重和原始 PDF 拼装口径。代码范围为正文解析器和离线评估。业务数据库、正式桶、发布服务和在途数值表归一化未参与运行。

## S3 · 说明书、现金价值表

基线说明书 3/8 页有正文与坐标，章节 0。先从说明书开发页第 2 页原图检查正文和独立标题。现行编号规则未收到这些独立冒号标签。候选按独立 OCR 行、与前文的垂直间距、与后文的同列关系、以及同一行的后续 OCR 框识别候选标题，并识别明确的目录注记，排除目录页候选。通过现有章节和分块契约传出，原文、原始识别框、置信度与页号继续可查。标题和层级为待复核候选。

现金价值表三页基线均为 ocr_grid_missing，文档 failed、表格 0。原图文字为横排，基线竖长框是密集小字被聚为纵列的检测结果。另一处留存的第 1–3 页哈希逐字相同，第 4 页是同一附件的额外留存页，大小也是 1754×1241。可用文件名范围内没有更清晰的同附件来源。第 4 页单独用于像素试验，14 页清单及其开发与留出拆分不变。留出页只用于固定验证，形态和阈值未从留出页调参。

人工使用原图左上区域定位行列并逐格查看；原图金额字形已混为灰色像素，无法独立核对数值，因此 12 个探测区域没有产生任何金额金标。探测坐标记录在 cash-pixel-probe.json，放大裁片和探测图显示原像素位置。模型试验仅作为失败诊断。AC-02 的真实现金价值格网、数值、坐标核验仍未达成，受控现金价值续表覆盖照常独立报告。真实现金价值可评分格分母依旧为 0。

## S5 · 评估

原始检测框计数使用 OCR 初次检测，业务状态按实际页格网判定。OCR 有检测、数值页缺格网时记 business_failed，逐页保留原因、检测框计数、实际 OCR 耗时和 layout 内的坐标置信度。失败照常留在全部调度页和现有金标分母内。正文评分按产物实际坐标纳入标题框，基线另以同一标题投影重打分。

## 复现命令

从本工作树根目录运行。模型指向 OCR-02 已有的本地 RapidOCR 权重。以下是使用的解释器、环境和固定输入。

~~~powershell
$env:PYTHONPATH = (Resolve-Path '新开发/apps/backend-python').Path + ';' + (Resolve-Path '新开发/apps/backend-python/tests').Path
$lab = 'C:/Users/zx/orca/workspaces/保险项目/association-ocr-02/新开发/.runtime/ocr02'
$env:BAOXIAN_OCR_MODEL_DIR = "$lab/models"
$py = "$lab/backend-env/Scripts/python.exe"
$raw = 'C:/Users/zx/Desktop/保险项目/新开发/.runtime/hermes-tool-demo'
$out = 'C:/Users/zx/AppData/Roaming/orca/chat-scratch/ddeb0583d3dd3b3c07a9621c08d3d326'
$eval = '新开发/scripts/association-ocr-eval.py'
& $py -X utf8 $eval verify-images --retained-root $raw
& $py -X utf8 -m unittest -v test_numeric_pdf_ocr.LocalOcrTests.test_scanned_brochure_marks_standalone_titles_and_preserves_source test_association_ocr_eval.AssociationOcrEvalTests.test_measurement_counts_ocr_boxes_without_grid_as_business_failure
& $py -X utf8 '新开发/apps/backend-python/tests/measure_numeric_pdf_ocr.py' --retained-root $raw --out-dir "$out/candidate"
& $py -X utf8 "$out/compare.py" $out
& $py -X utf8 $eval score --split all --run "$out/baseline/parser-run-common-text-projection.json" --run "$out/candidate/parser-run.json" --out "$out/score-all.json"
& $py -X utf8 $eval score --split holdout --run "$out/baseline/parser-run-common-text-projection.json" --run "$out/candidate/parser-run.json" --out "$out/score-holdout.json"
& $py -X utf8 -m unittest -v test_numeric_pdf_layout test_text_pdf_layout test_numeric_pdf_ocr test_saved_layouts test_association_ocr_eval test_numeric_agent_eval test_agent_artifacts test_agent_numeric_tables
$alt = 'C:/Users/zx/Desktop/保险项目/新开发/.runtime/association-detail/太平盛世吉祥终身寿险/pdf-pages'
& $py -X utf8 "$out/probe-cash.py" $out "新开发/apps/backend-python/tests/fixtures/association_ocr_eval/controlled-pages/enumerated-rate-p001.png" "$alt/05_19d8f877-6333-4513-be02-e904d246db93_VALUE.PDF-p004.png" "$raw/05-19d8f877-6333-4513-be02-e904d246db93/p001.png"
~~~

同一条定向 unittest 命令先取得 2 个 RED，确认基线分别返回空章节和 partial。随后取得 2 个 GREEN。基线全量回放执行相同测量命令，输入代码为固定基线，输出目录参数为 "$out/baseline"。日志分别为 red.log、green.log、baseline.log、candidate.log。相对链接检查见 doc-links.log。仓库无独立文档检查入口。



## 实测结果

候选 Git SHA 为 ea4875b6fee6e8572e163879625e1cd31a6132e0，父提交为固定基线。14 张输入图均通过 SHA-256 校验。固定清单 SHA-256 为 bff2446a67ba5aea8a348b2c1a8b9dffc7966379aab36d1130f08a816b5eebfe。基线与候选拼装的六份 PDF 字节一致，四份数值 layout 的表结果逐项一致。

真实说明书章节 0 → 3，分块 22 → 23。第 2 页原图逐一核对「投保须知：」「保险费的支付：」「主要保障利益：」。三条的原图像素框依次为 [184,149,299,180]、[186,290,329,314]、[186,482,348,509]，OCR 置信度依次为 0.99907、0.99951、0.99958。目录页章节为 0。真实条款仍有 34 个章节候选和 49 个分块。

第 1、4 页的整图均在生产当前判线参数下得到水平及垂直线像素 0。左上两处 3×4 个金额位置的字形，4 像素高的观察窗仅含 0–2 行低于灰度 170 的像素。最近邻和双三次均放大 8 倍，交由同一固定 RapidOCR 识别器在相同原图坐标读值。两种放大在第 4 页只得到 0/12 个相同字符串，在第 1 页只得到 1/12 个相同字符串。该唯一相同字符串也无法由原图确认。两次读取一页的 12 格批次分别约用 0.30–0.32 秒。第 1 页与额外第 4 页的图像 SHA-256 分别为 481ef4b5ff2c4a476d85a25bf54bda03e26d83005be3dd4d7336e39ab2d4771c 和 4451d05c4e7f48a35c6217285e50f04749d8d248b5517cf67dd72e1621e727c9。

| 固定批次 | 业务页 ok / partial / failed | 初次 OCR 有框 | 数值准确且对位 / 观察 / 金标 | 非数值格准确 | 结构通过 | 正文 CER |
| --- | --- | --- | --- | --- | --- | --- |
| 全量 14 页 | 7 / 4 / 3 | 14/14 | 52/52/52 | 0/9 | 37/44 | 116/427 |
| 真实 10 页 | 6 / 1 / 3 | 10/10 | 34/34/34 | 0/6 | 10/16 | 49/311 |
| 受控 4 页 | 1 / 3 / 0 | 4/4 | 18/18/18 | 0/3 | 27/28 | 67/116 |
| 留出 9 页 | 3 / 3 / 3 | 9/9 | 44/44/44 | 0/8 | 30/37 | 35/173 |
| 留出真实 6 页 | 2 / 1 / 3 | 6/6 | 34/34/34 | 0/6 | 10/16 | 2/114 |
| 留出受控现金价值 3 页 | 1 / 2 / 0 | 3/3 | 10/10/10 | 0/2 | 20/21 | 33/59 |

真实 34 个金标均来自费率页。真实现金价值 1–3 页分别检测到 42、44、40 个初始 OCR 框，实测耗时 61.788、53.333、45.965 秒，页级均为 business_failed，格网 0/3。基线对应三页均错误计作 partial。基线全量 7 ok、7 partial。基线和候选采用相同正文投影时，CER、结构、金额和非数值格结果一致。候选仍有 14/14 页要求复核。原附件 18 个未进入固定批次的页号保留在来源覆盖层。

Python 3.14.4，RapidOCR 3.10.0，ONNX Runtime 1.32.0，CPU。三份模型权重哈希随测量记录保存，基线和候选一致。实测基线 / 候选冷页 3.502 / 2.718 秒，13 个计时热页 p50 为 17.229 / 18.037 秒，p95 为 46.972 / 61.788 秒，峰值工作集 801,591,296 / 801,366,016 字节。候选真实组热页 p50/p95 为 25.360/61.788 秒，受控组为 1.047/1.194 秒。六份文档总解析耗时 284.552 / 326.143 秒，扣除页级 OCR 计时后为 0.775 / 0.763 秒。每个版本实跑一次，热页长尾差异发生在 OCR 计时区间。

定向加相关回归运行 45 项，44 项通过，历史真实 PDF 与 layout 输入目录未配置，跳过 1 项。9 条相对文档链接通过，固定范围 git diff --check 通过。仓库状态干净。受控现金价值仍保留首次续表绑定和重复表头的复核边界。

## 证据索引

- baseline/ 与 candidate/ 保存各六份 PDF、原始 layout 及逐页运行 JSON。候选 parser-run.json 的 SHA-256 为 685de030153d40c6ed27d368258ffb8253122d4cd5478a992c145704d99afac9。
- score-all.json 的 SHA-256 为 cc90d60fcfd771882133cf0e4a4b609938ab6ea89c02440718290e3e12b06d59。score-holdout.json 的 SHA-256 为 716751df6704e6e4bf6b1b98665a6eaddb993345aa02c799d7cb466ba4c5f0e5。score-development.json 为同清单的开发拆分。
- compare.log 含六份原件比对及说明书逐标题证据。brochure-p002-nearest.png 保留人工核对裁片。cash-pixel-probe.json 与 p001-probe-nearest.png、p004-probe-bicubic.png 等保留启发试验和原像素坐标。试验脚本单独在证据目录。
