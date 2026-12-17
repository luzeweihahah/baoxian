param([int]$Port = 8765, [int]$InspectProduct, [switch]$Audit)
$ErrorActionPreference = 'Stop'
$appPath = $PSScriptRoot
$devPath = (Resolve-Path -LiteralPath (Join-Path $appPath '../..')).Path
$repoPath = Split-Path $devPath -Parent
$python = Join-Path $devPath '.venv-python/Scripts/python.exe'
$commit = '7391c75630e41488b38e5fb4b30a3155ee33d418'
$runtime = Join-Path $devPath '.runtime/illustration-review'
$engine = Join-Path $runtime "engine-$commit"
if (-not (Test-Path -LiteralPath (Join-Path $engine 'baoxian_api/full_illustration_publication.py'))) {
    New-Item -ItemType Directory -Force -Path $engine | Out-Null
    $zip = Join-Path $runtime "engine-$commit.zip"
    git -C $repoPath archive --format=zip "--output=$zip" "${commit}:新开发/apps/backend-python"
    if ($LASTEXITCODE -ne 0) { throw '读取固定引擎提交失败' }
    & $python -m zipfile -e $zip $engine
    if ($LASTEXITCODE -ne 0) { throw '解包固定引擎失败' }
}
function Get-ContainerEnvironment($name) {
    $container = docker inspect $name | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw '无法读取隔离容器配置' }
    $values = @{}
    foreach ($entry in $container.Config.Env) {
        $key, $value = $entry.Split('=',2)
        $values[$key] = $value
    }
    return $values
}
$mysql = Get-ContainerEnvironment 'baoxian-tf03-verify-mysql-1'
$minio = Get-ContainerEnvironment 'baoxian-tf03-verify-minio-1'
$previous = @($env:ILLUSTRATION_REVIEW_MYSQL_PASSWORD, $env:ILLUSTRATION_REVIEW_MINIO_USER, $env:ILLUSTRATION_REVIEW_MINIO_PASSWORD)
$env:ILLUSTRATION_REVIEW_MYSQL_PASSWORD = $mysql['MYSQL_ROOT_PASSWORD']
$env:ILLUSTRATION_REVIEW_MINIO_USER = $minio['MINIO_ROOT_USER']
$env:ILLUSTRATION_REVIEW_MINIO_PASSWORD = $minio['MINIO_ROOT_PASSWORD']
try {
    if ($InspectProduct) {
        & $python -X utf8 (Join-Path $devPath 'skills/insurance-illustration/scripts/inspect_demo.py') --product $InspectProduct --trial $InspectProduct
    } elseif ($Audit) {
        & $python -X utf8 (Join-Path $appPath 'audit_illustrations.py') --variant --out review-latest
    } else {
        & $python -X utf8 (Join-Path $appPath 'serve.py') --port $Port
    }
    if ($LASTEXITCODE -ne 0) { throw '演示程序未成功完成，请检查上方诊断' }
} finally {
    $env:ILLUSTRATION_REVIEW_MYSQL_PASSWORD = $previous[0]
    $env:ILLUSTRATION_REVIEW_MINIO_USER = $previous[1]
    $env:ILLUSTRATION_REVIEW_MINIO_PASSWORD = $previous[2]
}
