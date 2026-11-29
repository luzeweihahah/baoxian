# 协会资料 OCR 引擎实测

> 状态：现行 · OCR-02

应用选用 RapidOCR 3.10.0、ONNX Runtime 1.32.0 和 PP-OCRv6 small 检测及识别模型，启用 PP-OCRv4 mobile 行方向分类。它可在项目现行的 Windows Python 3.14 上使用 CPU 离线推理。PaddleOCR 同样使用 PP-OCRv6 small 检测及识别作对照，页面方向、整页矫正及行方向分类关闭。

## 固定权重与安装

RapidOCR 权重取自 [RapidAI v3.10.0 模型发布](https://www.modelscope.cn/models/RapidAI/RapidOCR/files?revision=v3.10.0)。以下相对路径接在 `https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/` 后。下载三个文件到同一目录，保留文件名，核对 SHA-256。加载时 [OCR 适配器](../../../baoxian_api/numeric_pdf/ocr.py) 验证三份权重，缺失或不匹配时抛出可定位的错误。

| 路径 | SHA-256 |
| --- | --- |
| `PP-OCRv6/det/PP-OCRv6_det_small.onnx` | `090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f` |
| `PP-OCRv6/rec/PP-OCRv6_rec_small.onnx` | `6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884` |
| `PP-OCRv4/cls/ch_ppocr_mobile_v2.0_cls_mobile.onnx` | `e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c` |

从仓库根目录用 PowerShell 准备应用和复跑环境。已有权重可直接复制到 `$rapidModels`，用 `Get-FileHash "$rapidModels/*.onnx"` 核对。

```powershell
$runtime = '新开发/.runtime/ocr02'
New-Item -ItemType Directory -Force $runtime | Out-Null
$runtime = (Resolve-Path $runtime).Path
uv venv "$runtime/backend-env" --python 3.14
$rapidPy = "$runtime/backend-env/Scripts/python.exe"
uv pip install --python $rapidPy './新开发/apps/backend-python[ocr]' psutil==7.2.2
$rapidModels = "$runtime/models"
New-Item -ItemType Directory -Force $rapidModels | Out-Null
$release = 'https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx'
foreach ($file in @(
    'PP-OCRv6/det/PP-OCRv6_det_small.onnx',
    'PP-OCRv6/rec/PP-OCRv6_rec_small.onnx',
    'PP-OCRv4/cls/ch_ppocr_mobile_v2.0_cls_mobile.onnx'
)) {
    & $rapidPy -c "import sys,urllib.request; urllib.request.urlretrieve(sys.argv[1],sys.argv[2])" "$release/$file" "$rapidModels/$(Split-Path -Leaf $file)"
    if ($LASTEXITCODE -ne 0) { throw "Download failed for $file" }
}
Get-FileHash "$rapidModels/*.onnx"
$env:BAOXIAN_OCR_MODEL_DIR = $rapidModels
```

PaddlePaddle 3.3.1 在本机 Windows x64 通过 PyPI 提供 `cp39` / `cp310` / `cp311` / `cp312` / `cp313`，Python 3.14 的 `uv pip install --dry-run --python <3.14-python.exe> paddlepaddle==3.3.1 paddleocr==3.7.0` 解析失败。本机现成 CPython 3.13.15 的隔离环境安装成功。Paddle 首次导入会使用账户的默认数据集缓存目录，运行账户需能创建该目录。在本机，Paddle 原生加载器使用含中文的权重路径时报告空 JSON，权重原样复制到纯 ASCII 路径后可运行。

Paddle 下载归档来自 [官方检测模型页](https://www.paddleocr.ai/v3.7.0/en/version3.x/module_usage/text_detection.html)和[官方识别模型页](https://www.paddleocr.ai/main/en/version3.x/module_usage/text_recognition.html)。下表 SHA-256 对应官方归档，运行 JSON 另记录解包的两个 `inference.pdiparams` 及配套图、配置文件各自哈希。

| 归档 | 归档 SHA-256 | 解包权重 `inference.pdiparams` SHA-256 |
| --- | --- | --- |
| `PP-OCRv6_small_det_infer.tar` | `bfb7c1e59f0faa6b540ebdca93aea3f4b1f2477805b389fbee117820d68fe9f5` | `5043d4ccc8d63402ccea8feefcee4db57077431a873e78d2191836a178a492da` |
| `PP-OCRv6_small_rec_infer.tar` | `da460f968ce9f88325ac3a34fa302077d6e9b0dcefb16ba3137cd7796f879d06` | `406e1e689c9a7fbb04178007a3fe10cf852afe7bf8bb3bc6dbb9d532b13bd907` |

```powershell
uv venv "$runtime/paddle-env" --python 3.13
$paddlePy = "$runtime/paddle-env/Scripts/python.exe"
uv pip install --python $paddlePy --index-url https://pypi.org/simple paddlepaddle==3.3.1 paddleocr==3.7.0 paddlex==3.7.2 numpy==2.3.5 opencv-contrib-python==4.10.0.84 pillow==13.0.0 psutil==7.2.2
$paddleModels = 'C:/ocr02-paddle-models'  # 改成本机可写的纯 ASCII 路径
New-Item -ItemType Directory -Force $paddleModels | Out-Null
$release = 'https://paddle-model-ecology.bj.bcebos.com/paddlex/official_inference_model/paddle3.0.0'
$archives = @{
    'PP-OCRv6_small_det_infer.tar' = 'bfb7c1e59f0faa6b540ebdca93aea3f4b1f2477805b389fbee117820d68fe9f5'
    'PP-OCRv6_small_rec_infer.tar' = 'da460f968ce9f88325ac3a34fa302077d6e9b0dcefb16ba3137cd7796f879d06'
}
foreach ($file in $archives.Keys) {
    $archive = "$runtime/$file"
    & $paddlePy -c "import sys,urllib.request; urllib.request.urlretrieve(sys.argv[1],sys.argv[2])" "$release/$file" $archive
    if ($LASTEXITCODE -ne 0) { throw "Download failed for $file" }
    if ((Get-FileHash $archive).Hash -ne $archives[$file]) { throw "SHA-256 mismatch for $file" }
    & $paddlePy -c "import sys,tarfile; tarfile.open(sys.argv[1]).extractall(sys.argv[2],filter='data')" $archive $paddleModels
    if ($LASTEXITCODE -ne 0) { throw "Extraction failed for $file" }
}
$env:PADDLE_PDX_CACHE_HOME = "$runtime/paddle-cache"
$env:PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK = 'True'
```

## 复跑与评分

测量用 [OCR-01 清单](manifest.json)中的 14 张原始 PNG，逐份验证字节哈希后，按一致顺序在两个独立进程推理。记录原图像素坐标、文字与置信度。耗时从已解码页交给引擎开始，到识别结果整理为像素框结束，首个样本含初始化。峰值内存为 Windows 进程的峰值工作集。两次运行均限制为 2 个推理线程。Windows 11 x64，Intel Core i7-14650HX。

```powershell
$retained = 'C:/Users/zx/Desktop/保险项目/新开发/.runtime/hermes-tool-demo'
$measure = '新开发/scripts/association-ocr-measure.py'
$eval = '新开发/scripts/association-ocr-eval.py'
& $rapidPy -X utf8 $eval verify-images --retained-root $retained --out "$runtime/image-verification.json"
& $rapidPy -X utf8 $measure --engine rapidocr --retained-root $retained --model-dir $rapidModels --out "$runtime/rapidocr.json"
& $paddlePy -X utf8 $measure --engine paddleocr --retained-root $retained --model-dir $paddleModels --out "$runtime/paddleocr-cp313-ascii.json"
& $rapidPy -X utf8 $measure --engine paddleocr --retained-root $retained --unavailable-reason 'PyPI paddlepaddle 3.3.1 has no CPython 3.14 Windows x64 wheel' --out "$runtime/paddle-cp314.json"
& $rapidPy -X utf8 $eval score --split all --run "$runtime/rapidocr.json" --run "$runtime/paddleocr-cp313-ascii.json" --run "$runtime/paddle-cp314.json" --out "$runtime/score-all.json"
& $rapidPy -X utf8 $eval score --split holdout --run "$runtime/rapidocr.json" --run "$runtime/paddleocr-cp313-ascii.json" --run "$runtime/paddle-cp314.json" --out "$runtime/score-holdout.json"
& $rapidPy -X utf8 -m unittest discover -s 新开发/apps/backend-python/tests -p test_numeric_pdf_ocr.py -v
```

## 实测结果

清单 SHA-256 为 `bff2446a67ba5aea8a348b2c1a8b9dffc7966379aab36d1130f08a816b5eebfe`。时间为本机单次观测。两个可运行候选各有一个冷样本和 13 个热样本。

| CPU 候选 | 有框页 | CER | 数值精确率 | 数值覆盖率 | 非数值槽正确 | 冷页 s | 热跑 p50 / p95 s | 峰值工作集 bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| RapidOCR 3.10.0 · Python 3.14.4 | 14/14 | 27.17%（116/427） | 100%（52/52） | 100%（52/52） | 8/9 | 3.894 | 7.040 / 20.231 | 589,484,032 |
| PaddleOCR 3.7.0 · Python 3.13.15 | 14/14 | 29.04%（124/427） | 100%（52/52） | 100%（52/52） | 9/9 | 8.759 | 17.800 / 61.362 | 1,196,978,176 |
| PaddleOCR 安装探测 · Python 3.14.4 | 0/14（引擎不可用） | 100%（缺失输出） | —（零命中） | 0%（0/52） | 0/9 | — | — | — |

留出集 9 页上两个可运行候选均达到 20.23% CER（35/173）、44/44 精确命中和覆盖，非数值槽 8/8。留出集的协会正文 CER 均为 2/114，受控正文区域均为 33/59。留存协会费率的 34 个数值槽全部命中且正确，受控页的 18 个槽也全部命中且正确。全样本对照中 RapidOCR 的热跑中位耗时约为 PaddleOCR 的 40%，峰值工作集约为 49%。RapidOCR 同时符合应用 Python 3.14 环境，作为本地默认引擎。

逐页 JSON、两种拆分评分、依赖解析与回归记录位于本工作树 `新开发/.runtime/ocr02/`。主要文件为 `image-verification.json`、`rapidocr.json`、`paddleocr-cp313-ascii.json`、`paddle-cp314.json`、`score-all.json`、`score-holdout.json`、`backend-install.log`、`paddle-cp314.log` 和 `regression.log`。原始逐页输出保存在本机。

## 测量范围

- **引擎识别**直接送入固定 PNG。正文 CER 使用 427 个已转录字符。数值命中是框中心落入已有金标区域后的精确文本比对，共 52 个数字槽。三张协会现金价值表仅计页级运行与性能。全部数值结构的 44 项检查在引擎轨道标为不支持。
- **解析器 OCR**通过已有 `recognize_page` 渲染 PDF MediaBox，将引擎坐标还原到源 PDF 坐标。现行 DPI、短文本复跑、低置信度复核和数值表候选列切分继续使用项目配置。实机冒烟从图片 PDF 调现有正文入口，验证了 `document-content-v1`、页级引擎证据、文本和像素多边形。
- **端到端 grid**需要同样本的格网坐标、行列、合并和续表结果，由 OCR-03 四类产物验证。现有引擎证据只支持人工复核的候选，暂未验证自动确认业务金额的范围。
