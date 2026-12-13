$ErrorActionPreference = 'Stop'
$dev = (Resolve-Path -LiteralPath "$PSScriptRoot/../../../..").Path
function Get-PaidStudySettings($name) {
    $container = docker inspect $name | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw '无法读取隔离容器配置' }
    $values = @{}
    foreach ($entry in $container.Config.Env) {
        $key, $value = $entry.Split('=',2)
        $values[$key] = $value
    }
    return $values
}
$mysql = Get-PaidStudySettings 'baoxian-tf03-verify-mysql-1'
$minio = Get-PaidStudySettings 'baoxian-tf03-verify-minio-1'
$previous = @($env:ILLUSTRATION_REVIEW_MYSQL_PASSWORD, $env:ILLUSTRATION_REVIEW_MINIO_USER, $env:ILLUSTRATION_REVIEW_MINIO_PASSWORD)
try {
    $env:ILLUSTRATION_REVIEW_MYSQL_PASSWORD = $mysql['MYSQL_ROOT_PASSWORD']
    $env:ILLUSTRATION_REVIEW_MINIO_USER = $minio['MINIO_ROOT_USER']
    $env:ILLUSTRATION_REVIEW_MINIO_PASSWORD = $minio['MINIO_ROOT_PASSWORD']
    & "$dev/.venv-python/Scripts/python.exe" -B -X utf8 "$PSScriptRoot/rates.py"
    if ($LASTEXITCODE -ne 0) {throw '读取费率失败'}
} finally {
    $env:ILLUSTRATION_REVIEW_MYSQL_PASSWORD = $previous[0]
    $env:ILLUSTRATION_REVIEW_MINIO_USER = $previous[1]
    $env:ILLUSTRATION_REVIEW_MINIO_PASSWORD = $previous[2]
}
