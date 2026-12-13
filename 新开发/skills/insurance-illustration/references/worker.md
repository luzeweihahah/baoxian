# Worker 按需读取

## 独立首接

在 `新开发/` 下执行。协调端用 `--brief` 生成简短任务，附加本款特有的验收要求即可。使用独立上下文（原生 worker 选 `fork_turns="none"`），传产品号、不同于默认的版本和目标，不转发历史聊天、旧回执或整份资料。首接工具对应核验批次 `batch50-20261212` 与隔离基线 `release-04`。换批次先确认来源。正式版已有的 31 款优先取合并说明书，走 [换版](refresh.md)。

```powershell
$py = '.venv-python/Scripts/python.exe'
$w = 'scripts/intake_check/worker.py'
& $py -B -X utf8 $w 267 start kit
& $py -B -X utf8 $w 267 'b?红利实现方式,红利分配' b:142-147 tb:3:h,2,17
& $py -B -X utf8 $w 267 api:live:run_trial,finish_trial api:api.full_illustration_contract:Column,Binding
```

## 只展开要用的部分

| 选择器 | 用法 |
|---|---|
| `b:193-194,213`、`c:108-109` | 读说明书、条款的指定块。关键词匹配后取相邻段落核实上下文 |
| `tb:3:h,2` | 说明书表 3 的表头和第 2 行。条款用 tc，费率用 tr，现价用 tv。块、表、行从 0 起，闭区间。页码沿用原件 |
| `api:live`、`code:live:run_trial` | 先看签名，缺细节才读某个函数或行号（从 1 起）。引擎模块用 api. 前缀。示例源码如 `code:267.hooks:policy` |
| `ref:dividends`、`ref:dividends:1,3` | 看参考目录，按小节读。其他主题换成对应文件名，如 conditions |

单次默认 5,600 UTF-8 字节，超长内容原命令续读。相同任务中已发的行、原件块及签名按位置和内容去重。改动后重查对应位置。上下文压缩后加 `--repeat` 定向回看，后续页去掉它。保留的索引只存摘要。无线程或派工 ID 时传 `--job 独立任务名`，同一线程换任务也换名。不同 worker 各自首读。

## 构建和移交

`--init` 只在缺失时写首接 build 入口。用 `kit` 查共享函数。写本款 assemble、hooks、verify。按合同决定公式和适用条件，在本地遍历完整矩阵。仅将问题坐标送回模型。使用 `--build` 构建自测，失败取末尾短错误和对应日志。已有包先用 `--status` 核验回执摘要，来源、规则或代码变化时重新构建。

协调端复用已交付的包，独立验收走 [accept.py](acceptance.md)。不要重复构建或让 worker 读取协调端答案。只回报结果、缺因、差异位置和回执路径。
