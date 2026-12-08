# 월말 커버리지 브리핑(보조 등급) — 매월 마지막 날 18:00, 텔레그램 발송 (2026-12-08 사용자 지시).
# 작업 스케줄러 PodiumCoverageBrief → ops 잡 podium-coverage-brief → 이 스크립트.
# python 을 이름으로 부르지 않는 이유는 run_daily.ps1 주석 참고 (스케줄러 PATH 에 없음).
$env:PYTHONIOENCODING = 'utf-8'
Set-Location C:\ohai\podium

function Resolve-Python {
    $c = (Get-Command python -ErrorAction SilentlyContinue).Source
    if ($c) { return $c }
    $c = & py -3 -c "import sys; print(sys.executable)" 2>$null
    if ($LASTEXITCODE -eq 0 -and $c -and (Test-Path $c.Trim())) { return $c.Trim() }
    return $null
}

$PY = Resolve-Python
if (-not $PY) { Write-Output "FAIL 파이썬을 찾을 수 없다"; exit 9 }

& $PY crawler\coverage_brief.py @args
exit $LASTEXITCODE
