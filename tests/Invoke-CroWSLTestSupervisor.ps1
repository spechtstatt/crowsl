<#
.SYNOPSIS
Runs a scripted CroWSL acceptance stage with durable logs and compact state.
.DESCRIPTION
This wrapper closes standard input so an unexpected prompt cannot consume
input, redirects complete output to files, and atomically updates state.json
while Invoke-CroWSLTests.ps1 is running.
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory=$true)][string]$OutputDirectory,
  [string]$Runner = (Join-Path $PSScriptRoot 'Invoke-CroWSLTests.ps1'),
  [string]$Config,
  [ValidateSet('source','provision','first','existing','upgrade','full')]
  [string]$Stage = 'full',
  [string]$Version,
  [string]$Template,
  [ValidateSet('pi','pi-web','paperclip')][string[]]$Variant = @('pi','pi-web','paperclip'),
  [ValidateSet('cold','cached')][string]$Build = 'cached',
  [switch]$ExportTemplates,
  [switch]$Cleanup,
  [ValidateRange(1,300)][int]$PollSeconds = 5
)

$ErrorActionPreference = 'Stop'

function ConvertTo-PowerShellLiteral([string]$Value) {
  return "'" + $Value.Replace("'", "''") + "'"
}

function Save-State($Value) {
  $Value.updated = [DateTimeOffset]::Now.ToString('o')
  $temporary = "$statePath.tmp"
  $Value | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $temporary -Encoding UTF8
  if ([IO.File]::Exists($statePath)) { [IO.File]::Replace($temporary, $statePath, [NullString]::Value) }
  else { [IO.File]::Move($temporary, $statePath) }
}

$runnerPath = (Resolve-Path -LiteralPath $Runner).ProviderPath
if (-not (Test-Path -LiteralPath $runnerPath -PathType Leaf)) { throw "Runner not found: $Runner" }
$outputPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
if (Test-Path -LiteralPath $outputPath) {
  if (-not (Test-Path -LiteralPath $outputPath -PathType Container)) { throw "Output path is not a directory: $outputPath" }
  if (Get-ChildItem -LiteralPath $outputPath -Force | Select-Object -First 1) { throw "Output directory must be empty: $outputPath" }
} else {
  [void][IO.Directory]::CreateDirectory($outputPath)
}

$stdoutPath = Join-Path $outputPath 'stdout.log'
$stderrPath = Join-Path $outputPath 'stderr.log'
$statePath = Join-Path $outputPath 'state.json'
$command = "& $(ConvertTo-PowerShellLiteral $runnerPath) -Stage $(ConvertTo-PowerShellLiteral $Stage)" +
  " -Build $(ConvertTo-PowerShellLiteral $Build) -AllowWsl"
if ($Config) { $command += " -Config $(ConvertTo-PowerShellLiteral $Config)" }
if ($Version) { $command += " -Version $(ConvertTo-PowerShellLiteral $Version)" }
if ($Template) { $command += " -Template $(ConvertTo-PowerShellLiteral $Template)" }
if ($Variant.Count) {
  $values = ($Variant | ForEach-Object { ConvertTo-PowerShellLiteral $_ }) -join ','
  $command += " -Variant @($values)"
}
if ($ExportTemplates) { $command += ' -ExportTemplates' }
if ($Cleanup) { $command += ' -Cleanup' }
$encodedCommand = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))

$hostPath = (Get-Process -Id $PID).Path
$process = [Diagnostics.Process]::new()
$process.StartInfo.FileName = $hostPath
$process.StartInfo.Arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand $encodedCommand"
$process.StartInfo.UseShellExecute = $false
$process.StartInfo.CreateNoWindow = $true
$process.StartInfo.RedirectStandardInput = $true
$process.StartInfo.RedirectStandardOutput = $true
$process.StartInfo.RedirectStandardError = $true
$started = [DateTimeOffset]::Now
$state = [ordered]@{
  status='STARTING'; stage=$Stage; variants=@($Variant); started=$started.ToString('o')
  updated=$started.ToString('o'); processId=$null; exitCode=$null; report=$null
  promptDetected=$false; stdout=$stdoutPath; stderr=$stderrPath
}
Save-State $state

$stdoutFile = [IO.File]::Open($stdoutPath, 'CreateNew', 'Write', 'Read')
$stderrFile = [IO.File]::Open($stderrPath, 'CreateNew', 'Write', 'Read')
try {
  [void]$process.Start()
  $process.StandardInput.Close()
  $state.status = 'RUNNING'
  $state.processId = $process.Id
  Save-State $state
  $stdoutCopy = $process.StandardOutput.BaseStream.CopyToAsync($stdoutFile)
  $stderrCopy = $process.StandardError.BaseStream.CopyToAsync($stderrFile)
  while (-not $process.WaitForExit($PollSeconds * 1000)) {
    Save-State $state
  }
  [void]$stdoutCopy.GetAwaiter().GetResult(); [void]$stderrCopy.GetAwaiter().GetResult()
  $stdoutFile.Dispose(); $stderrFile.Dispose()
  $state.exitCode = $process.ExitCode
  $text = [IO.File]::ReadAllText($stdoutPath) + "`n" + [IO.File]::ReadAllText($stderrPath)
  $matches = [regex]::Matches($text, '(?im)^\s*Report:\s*(.+run\.json)\s*$')
  if ($matches.Count) { $state.report = $matches[$matches.Count - 1].Groups[1].Value.Trim() }
  $state.promptDetected = [bool]($state.promptDetected -or $text -match '(?im)^\[sudo: authenticate\] Password:|^Password:\s*$')
  $state.status = if ($process.ExitCode -eq 0) { 'PASS' } else { 'FAIL' }
  Save-State $state
  Write-Host "$($state.status)  CroWSL $Stage supervisor"
  Write-Host "  State: $statePath"
  if ($state.report) { Write-Host "  Report: $($state.report)" }
  exit $process.ExitCode
} finally {
  $stdoutFile.Dispose(); $stderrFile.Dispose(); $process.Dispose()
}
