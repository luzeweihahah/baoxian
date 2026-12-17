# Recalculate only in a dedicated, hidden Excel process, using read-only experiment copies.
param([string]$Plan = 'cases.json',[switch]$BoundLookups)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '../../.runtime/dividend-basis-lab')).Path
$jobs = Get-Content -LiteralPath (Join-Path $root $Plan) -Raw -Encoding UTF8 | ConvertFrom-Json
function Save-CaseReceipt($receipts, $file) {
    $temp = $file + '.writing'
    ConvertTo-Json -InputObject @($receipts.Values) -Depth 9 -Compress |
        Set-Content -LiteralPath $temp -Encoding utf8
    [IO.File]::Move($temp,$file,$true)
}
function Limit-ArrayLookups($sheet) {
    # Only a lab copy, and only formerly whole-column references in single-cell arrays.
    $used=$sheet.UsedRange
    $bottom=[int]($used.Row + $used.Rows.Count - 1)
    if($bottom -ne 18569){throw 'Unexpected data extent'}
    $edits=0
    $regex=[regex]'(?<![A-Z0-9])([A-Z]+):\1(?![A-Z0-9])'
    foreach ($cell in $sheet.Range('M9:O114').Cells) {
        $formula=[string]$cell.FormulaArray
        if((-not $cell.HasArray) -or $cell.CurrentArray.Count -ne 1 -or $formula -notmatch '^=INDEX\([A-Z]+:[A-Z]+,MATCH\(1,' -or $regex.Matches($formula).Count -ne 5) {
            throw ('Unexpected lookup '+$cell.Address())
        }
        $limited=$regex.Replace($formula, {param($m) $m.Groups[1].Value+'1:'+$m.Groups[1].Value+$bottom})
        $cell.FormulaArray=$limited
        if ($cell.FormulaArray -ne $limited) {throw ('Formula readback failed '+$cell.Address())}
        $edits++
    }
    if($edits -ne 318){throw 'Wrong number of arrays'}
    Write-Output "In-memory bounded array lookups: $edits, rows 1-$bottom"
}
$excel = New-Object -ComObject Excel.Application
try {
    if ($excel.Workbooks.Count -ne 0) { throw "Excel instance is not isolated" }
    $excel.Visible = $false
    $excel.DisplayAlerts = $false
    $excel.EnableEvents = $false
    $excel.AskToUpdateLinks = $false
    $excel.AutomationSecurity = 3
    if($BoundLookups){
        $blank=$excel.Workbooks.Add()
        $excel.Calculation=-4135
    }
    foreach ($job in $jobs) {
        $path = (Resolve-Path -LiteralPath (Join-Path $root $job.source)).Path
        if (-not $path.StartsWith((Join-Path $root 'copies\'),[StringComparison]::OrdinalIgnoreCase)) {throw 'Not an experiment copy'}
        if ($job.key -notmatch '^[0-9]+-[0-9a-f]{10}$') {throw 'Invalid receipt key'}
        $target = Join-Path $root ($job.key+'.actual.json')
        if($BoundLookups){
            if ($job.family -ne 'reserve') {throw 'Expected the reserve and net premium layout'}
            $target=Join-Path $root ($job.key+'.bounded.json')
        }
        $results = [ordered]@{}
        if (Test-Path -LiteralPath $target) {
            $prior = Get-Content -LiteralPath $target -Raw -Encoding utf8 | ConvertFrom-Json
            foreach ($record in $prior) {
                if ($null -ne $record.output) { $results[[string]$record.id]=$record }
            }
        }
        $pending = @($job.cases | Where-Object { -not $results.Contains([string]$_.id) })
        if (-not $pending.Count) {Write-Output "$($job.key) already recorded";continue}
        $book = $null
        try {
            Write-Output "$($job.key) opening $($pending.Count) remaining cases"
            $book = $excel.Workbooks.Open($path,0,$true)
            $excel.Calculation = -4135
            if($BoundLookups){ Limit-ArrayLookups $book.Worksheets.Item(2) }
            $inputSheet=$book.Worksheets.Item([int]$job.inputSheet)
            $outputSheet=$book.Worksheets.Item([int]$job.outputSheet)
            foreach ($case in $pending) {
                $watch = [Diagnostics.Stopwatch]::StartNew()
                $id = [string]$case.id
                try {
                    foreach ($property in $case.write.PSObject.Properties) {
                        $cell = $inputSheet.Range($property.Name)
                        if ($cell.HasFormula) {throw "Would replace formula $($property.Name)"}
                        if ($property.Value -is [string]) {
                            if ($cell.Value2 -cne $property.Value) { $cell.Value2=[string]$property.Value }
                        } elseif ($cell.Value2 -ne [double]$property.Value) { $cell.Value2=[double]$property.Value }
                    }
                    $excel.Calculate()
                    if ($excel.CalculationState -ne 0) {throw 'Excel calculation incomplete'}
                    $output = @{}
                    foreach($col in $job.columns){
                        $range=$outputSheet.Range($col+[string]$job.first+':'+$col+[string]$job.last)
                        $output[$col]=@($range.Value2)
                    }
                    $results[$id]=[ordered]@{id=$id;output=$output;inputs=$case.write;ms=$watch.ElapsedMilliseconds}
                } catch {
                    $results[$id]=[ordered]@{id=$id;error=$_.Exception.Message;inputs=$case.write}
                }
                Save-CaseReceipt $results $target
                Write-Output "$($job.key) case $id/$($job.cases.Count) $($watch.ElapsedMilliseconds)ms $($results[$id].error)"
            }
        } finally {
            if($null -ne $book){$book.Close($false)}
        }
    }
} finally {
    if ($null -ne $blank) {$blank.Close($false)}
    $excel.Quit()
    [void][Runtime.InteropServices.Marshal]::ReleaseComObject($excel)
}
