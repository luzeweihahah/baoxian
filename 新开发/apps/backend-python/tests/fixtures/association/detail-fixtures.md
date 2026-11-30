# F01 协会详情与条款首页回归样本

> 状态：现行 · AC-02

样本来自主工作树 `新开发/.runtime/association-detail/` 的已留存资料。详情记录是已解密的响应，留存脚本用请求参数补录顶层 `termsno`。JSON fixture 仅将留存文件的 CRLF 改为 LF，表中记录仓库内样本的哈希。源站线上读取按请求绑定记录并核对任何响应回显的 `termsno`。导入留存样本要求记录中的 `termsno` 与调用者指定的记录一致。首页 PNG 是协会预览的第 1 页，哈希针对保存的图像字节。原获取时间未随样本留存，离线回放取证时间填空值。

| 文件 | 来源与观察结果 | SHA-256 |
| --- | --- | --- |
| `detail-taiping.json` | 太平盛世吉祥终身寿险（分红型），四类资料均有附件标识 | `24e3406028654b2847d7f482ae5b0b90901ad4f60823dc40116766a5465a575e` |
| `detail-taiping-terms-p001.png` | 同一记录类型 `03` 条款首页，RapidOCR 识别 `太平人寿[2026]终身寿险100号`，置信度 0.99996 | `4451caba488404e30ac7578e4d2510acadb7f9b1af7e0badca8681b0eb8eb9ce` |
| `detail-dajia.json` | 大家悠享泰两全保险（万能型），现金价值表条目缺失，标记 `unknown` | `3a24ad7f8e738e2ed8ec26374d4299bf17de814514e1b76451f7277a5804e2db` |

公开入口已实际验证到人工步骤。在「消费者查询」选择「人寿保险」，输入「太平盛世吉祥终身寿险」，点击「查询」。命中产品行后点击「详细信息」，出现「验证您的身份」弹窗及验证码输入框。验证通过后可进入详情，并打开条款预览。页面来源为 [中国保险行业协会产品查询](https://tiaokuan.iachina.cn/#/index)。

## 后续持久化接口样例

详情模块返回普通 JSON 数据。下游可用下列形状连接现有读写逻辑，`repository` 为后续接入示意。人工挑战及答案只作为本次调用参数，返回值不包含它们。

```python
from baoxian_api.association_detail import collect_association_detail

previous = await repository.read_association_evidence(termsno)
snapshot = await collect_association_detail(
    gateway, termsno, verification=operator_answer, previous=previous,
)
await repository.save_association_evidence(termsno, snapshot)
```

- `detail` 表示本次读取状态、来源、获取时间、失败原因及原始详情。无人工验证输入时返回 `manual_required`。
- `company` 保存详情中的保司法人全称与其原字段。比较备案身份时，使用公司与完整编码。
- `filing` 保留优先的结构化原样值、规范化值、全部识别候选和首页来源、附件标识、页号、SHA-256、OCR 位置及置信度。只有两种证据经格式规范化后相符时才为 `verified`。`structured_only`、`homepage_only`、`missing`、`unreliable`、`conflict` 各自保留取证结果。
- `disclosures` 表示本次四类状态，键为 `clause`、`rate_table`、`cash_value_table`、`prospectus`。显式空字符串可支持 `not_disclosed`，缺项、无效或矛盾保持 `unknown`。有效值保留协会文件类型和原始附件标识。
- `effective_disclosures` 按类型携带最近可证实的清单。当前读取失败或当前字段为未知时保留该类原来的记录、来源和时间。写入时仍应保留本次 `detail` 与 `disclosures` 供排查。

## 复验

从 `新开发/apps/backend-python` 执行以下命令。当前机器重用同项目 OCR-02 工作树的已安装环境和权重。

```powershell
$ocr = 'C:/Users/zx/orca/workspaces/保险项目/association-ocr-02/新开发/.runtime/ocr02'
$python = "$ocr/backend-env/Scripts/python.exe"
$env:BAOXIAN_OCR_MODEL_DIR = "$ocr/models"
& $python -m unittest discover -s tests -p 'test_association*.py' -v
& $python -m unittest discover -s tests -p 'test_numeric_pdf_ocr.py' -v
Get-FileHash 'tests/fixtures/association/detail-*.json','tests/fixtures/association/detail-*.png'
```

RED 使用同一 Python 执行 `-m unittest discover -s tests -p test_association_detail.py -v`，初始五例均因详情模块缺失而报错。协议测试使用留存详情和首页字节回放，由测试传输模拟人工验证成功、网络应答和异常。带权重的留存首页测试运行实际 RapidOCR 识别。

GREEN 中协会回归 19 项通过，既有数值 PDF OCR 回归 4 项通过。线上尝试停在人工验证入口，本轮详情响应与首页的验证来自留存数据。
