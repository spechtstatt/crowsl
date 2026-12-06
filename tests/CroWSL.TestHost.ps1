# Windows operations used by the opt-in acceptance runner.

function Invoke-CroWSLNative {
  param([string]$Program, [string[]]$Arguments)
  & $Program @Arguments
  if ($LASTEXITCODE -ne 0) { throw "$Program exited with status $LASTEXITCODE." }
}

function ConvertTo-CroWSLProcessArgument([string]$Argument) {
  # ProcessStartInfo.ArgumentList is unavailable in Windows PowerShell 5.1.
  # WSL expects bare option tokens such as -d and --exec.
  if ($Argument -and $Argument -notmatch '[\s"]') { return $Argument }
  $escaped = [regex]::Replace($Argument, '(\\*)"', '$1$1\"')
  $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
  return '"' + $escaped + '"'
}

function Copy-CroWSLWslBytes {
  param(
    [string]$Distro, [string]$User, [string]$Path, [string[]]$Arguments,
    [switch]$FromLinux
  )
  $process = [Diagnostics.Process]::new()
  $process.StartInfo.FileName = (Get-Command wsl.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Path
  $command = @('-d', $Distro, '-u', $User, '--cd', '/', '--exec') + $Arguments
  $process.StartInfo.Arguments = ($command | ForEach-Object { ConvertTo-CroWSLProcessArgument $_ }) -join ' '
  $process.StartInfo.UseShellExecute = $false
  $process.StartInfo.RedirectStandardInput = -not $FromLinux
  $process.StartInfo.RedirectStandardOutput = [bool]$FromLinux
  $file = $null
  try {
    if ($FromLinux) { $file = [IO.File]::Open($Path, [IO.FileMode]::CreateNew) }
    else { $file = [IO.File]::OpenRead($Path) }
    [void]$process.Start()
    if ($FromLinux) {
      $process.StandardOutput.BaseStream.CopyTo($file)
    } else {
      # Disposing only BaseStream sends EOF without a PowerShell encoding/BOM.
      try { $file.CopyTo($process.StandardInput.BaseStream) }
      finally { $process.StandardInput.BaseStream.Dispose() }
    }
    $process.WaitForExit()
    if ($process.ExitCode -ne 0) { throw "WSL byte transfer exited with status $($process.ExitCode)." }
  } finally {
    if ($null -ne $file) { $file.Dispose() }
    $process.Dispose()
  }
}

function Invoke-CroWSLLinux {
  param([string]$Distro, [string]$User, [string[]]$Arguments)
  $command = @('-d', $Distro, '-u', $User, '--cd', '/', '--exec') + $Arguments
  Invoke-CroWSLNative wsl.exe $command
}

function Get-CroWSLRegisteredDistros {
  $list = @(Invoke-CroWSLNative wsl.exe @('--list', '--quiet'))
  return @(($list -join "`n").Replace([string][char]0, '').Split("`n") |
    ForEach-Object { $_.Trim().TrimStart([char]0xFEFF) } | Where-Object { $_ })
}

function Import-CroWSLTestDistro {
  param([string]$Name, [string]$Directory, [string]$Image)
  if (Test-Path -LiteralPath $Directory) {
    throw "Test distro or directory already exists for $Name."
  }
  [void][IO.Directory]::CreateDirectory($Directory)
  $command = @('--import', $Name, $Directory, $Image, '--version', '2')
  if ([IO.Path]::GetExtension($Image) -eq '.vhdx') { $command += '--vhd' }
  Invoke-CroWSLNative wsl.exe $command | Out-Host
}

function Export-CroWSLTestDistro {
  param([string]$Name, [string]$Path)
  if (Test-Path -LiteralPath $Path) { throw "Template already exists at $Path." }
  [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($Path))
  Invoke-CroWSLNative wsl.exe @('--terminate', $Name) | Out-Host
  $partial = "$Path.partial"
  if (Test-Path -LiteralPath $partial) { throw "Partial template already exists at $partial." }
  Invoke-CroWSLNative wsl.exe @('--export', $Name, $partial) | Out-Host
  [IO.File]::Move($partial, $Path)
}

function Assert-CroWSLFileHash {
  param([string]$Path, [string]$Expected)
  if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "Missing input file $Path." }
  if ($Expected -and (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -ne $Expected) {
    throw "SHA256 mismatch for $Path."
  }
}

function Get-CroWSLWorkspace {
  param([string]$Root, [string]$Name)
  if ($Name -notmatch '^crowsl-test-[a-f0-9]{12}-[a-z0-9-]+$') { throw 'Invalid workspace fixture name.' }
  [void][IO.Directory]::CreateDirectory($Root)
  $directory = Join-Path $Root $Name
  foreach ($path in @($Root, $directory)) {
    if ((Test-Path -LiteralPath $path) -and
        ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
      throw "Workspace fixture may not use a reparse point: $path"
    }
  }
  [void][IO.Directory]::CreateDirectory($directory)
  return $directory
}
