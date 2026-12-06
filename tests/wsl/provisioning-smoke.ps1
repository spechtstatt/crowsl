# Explicit opt-in: this changes an EXISTING disposable Ubuntu WSL2 distribution.
[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$Distro,
  [switch]$AllowProvisioning,
  [string[]]$TestUrls = @('https://registry.npmjs.org/-/ping', 'https://github.com/', 'https://api.githubcopilot.com/')
)
$ErrorActionPreference = 'Stop'
if (-not $AllowProvisioning) { throw 'Use -AllowProvisioning only for an explicitly disposable test distribution.' }
$source = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../..'))
$installer = Join-Path $source 'Install-CroWSL.ps1'
function Linux([string[]]$LinuxArgs) {
  $output = & wsl.exe -d $Distro -- @LinuxArgs
  if ($LASTEXITCODE -ne 0) { throw "WSL test command failed: $($LinuxArgs -join ' ')" }
  return ($output | Out-String).Trim()
}
$beforeUser = Linux @('id', '-un')
& $installer -Distro $Distro -Source $source -TestUrls $TestUrls
$firstConfig = Linux @('sha256sum', '/etc/wsl.conf')
$firstTime = Linux @('stat', '-c', '%Y', '/etc/wsl.conf')
Start-Sleep -Seconds 1
& $installer -Distro $Distro -Source $source -TestUrls $TestUrls
if ((Linux @('sha256sum', '/etc/wsl.conf')) -ne $firstConfig -or
    (Linux @('stat', '-c', '%Y', '/etc/wsl.conf')) -ne $firstTime) { throw 'Repeated provisioning changed wsl.conf.' }
if ((Linux @('id', '-un')) -ne $beforeUser) { throw 'Default Linux user changed.' }
$ownership = Linux @('sha256sum', '/opt/crowsl/.crowsl-install.json')
& $installer -Distro $Distro -Source $source -RepairCertificates -TestUrls $TestUrls
if ((Linux @('sha256sum', '/opt/crowsl/.crowsl-install.json')) -ne $ownership) { throw 'Certificate repair changed application ownership.' }
if ((Linux @('sha256sum', '/etc/wsl.conf')) -ne $firstConfig) { throw 'Certificate repair changed wsl.conf.' }
Write-Host 'PASS  Repeated provisioning, configured boundary, default user and certificate-only repair'
Write-Host 'NOT RUN  Container runtime, template import/export, revocation and application API authentication (outside provisioning scope)'
