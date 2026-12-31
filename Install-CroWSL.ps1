# Provisioning uses Windows -> WSL transport without interop or drive mounts.
# Windows PowerShell 5.1 / PowerShell 7. Existing Ubuntu distributions only.
[CmdletBinding()]
param(
  [string]$Distro,
  [string]$Source = $PSScriptRoot,
  [switch]$RepairCertificates,
  [switch]$ConfirmShutdown,
  [switch]$NonInteractive,
  [string]$ImageCacheDirectory = 'C:\WSL\crowsl\image-cache',
  [bool]$PopulateImageCache = $true,
  [string[]]$TestUrls = @(
    'https://registry.npmjs.org/-/ping',
    'https://github.com/',
    'https://api.githubcopilot.com/'
  )
)

$ErrorActionPreference = 'Stop'
$cacheConfig = '/etc/crowsl-image-cache.conf'
if (-not $RepairCertificates -and $ImageCacheDirectory) {
  $ImageCacheDirectory = $ImageCacheDirectory.Replace('\', '/')
  if ($ImageCacheDirectory -notmatch '\A[A-Za-z]:/[^\x00-\x1f]+\z') {
    throw 'ImageCacheDirectory must be an absolute Windows folder below a drive root.'
  }
  $ImageCacheDirectory = [IO.Path]::GetFullPath($ImageCacheDirectory).Replace('\', '/').TrimEnd('/')
  if ($ImageCacheDirectory.Length -le 3) { throw 'ImageCacheDirectory cannot be a drive root.' }
}

function Invoke-Wsl {
  param(
    [string]$AsUser = 'root',
    [string[]]$LinuxArgs
  )

  # Execute argv directly; do not let the default shell expand embedded scripts.
  & wsl.exe -d $Distro -u $AsUser --exec @LinuxArgs
  if ($LASTEXITCODE -ne 0) {
    throw "WSL command failed ($LASTEXITCODE): $($LinuxArgs -join ' ')"
  }
}

function Get-SourceFile([string]$Relative) {
  if (-not $Relative -or $Relative.Contains('\') -or $Relative.Contains(':') -or
      $Relative.StartsWith('/') -or $Relative -match '[\x00-\x1f]' -or
      @($Relative.Split('/') | Where-Object { $_ -in @('', '.', '..') }).Count) {
    throw "Unsafe manifest path: $Relative"
  }

  $path = $Source
  foreach ($part in $Relative.Split('/')) {
    $path = Join-Path $path $part
    $item = Get-Item -LiteralPath $path -Force
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
      throw "Symlink/reparse source paths are not accepted: $path"
    }
  }
  if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
    throw "Missing source file: $path"
  }

  return $path
}

function Send-Bytes([byte[]]$Bytes, [string]$Target) {
  # Only public application files and public CA DER certificates cross stdin.
  $encoded = [Convert]::ToBase64String($Bytes)
  $encoded | & wsl.exe -d $Distro -u root --exec python3 -c 'import base64,sys; from pathlib import Path; p=Path(sys.argv[1]); p.parent.mkdir(parents=True,exist_ok=True); p.write_bytes(base64.b64decode(sys.stdin.read()))' $Target
  if ($LASTEXITCODE -ne 0) {
    throw "Failed transferring $Target"
  }
}

function Send-Source([string]$Relative, [string]$Stage) {
  Send-Bytes -Bytes ([IO.File]::ReadAllBytes((Get-SourceFile $Relative))) -Target "$Stage/$Relative"
}

function Send-WindowsCAs([string]$Target) {
  $seen = New-Object 'System.Collections.Generic.HashSet[string]'
  foreach ($store in @(
    'Cert:\CurrentUser\Root',
    'Cert:\CurrentUser\CA',
    'Cert:\LocalMachine\Root',
    'Cert:\LocalMachine\CA'
  )) {
    foreach ($cert in Get-ChildItem -Path $store) {
      if (-not $seen.Add($cert.Thumbprint)) {
        continue
      }

      $now = Get-Date
      if ($cert.NotBefore -gt $now -or $cert.NotAfter -lt $now) {
        continue
      }

      $basic = $cert.Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.19' } | Select-Object -First 1
      if (-not $basic) {
        continue
      }

      $constraints = New-Object System.Security.Cryptography.X509Certificates.X509BasicConstraintsExtension
      $constraints.CopyFrom($basic)
      if (-not $constraints.CertificateAuthority) {
        continue
      }
      if ($cert.Subject -ne $cert.Issuer) {
        continue
      }

      $chain = New-Object System.Security.Cryptography.X509Certificates.X509Chain

      try {
        # Build checks signatures, validity and local Windows trust. No private-key export.
        # Revocation checks are not used to avoid a circular network dependency during repair.
        $chain.ChainPolicy.RevocationMode = [System.Security.Cryptography.X509Certificates.X509RevocationMode]::NoCheck
        $chain.ChainPolicy.VerificationFlags = [System.Security.Cryptography.X509Certificates.X509VerificationFlags]::NoFlag
        if (-not $chain.Build($cert)) {
          Write-Warning "Skipping Windows CA with invalid/untrusted chain: $($cert.Subject)"
          continue
        }

        $der = $cert.Export([System.Security.Cryptography.X509Certificates.X509ContentType]::Cert)
        Send-Bytes -Bytes $der -Target "$Target/$($cert.Thumbprint).der"
      } finally {
        $chain.Dispose()
      }
    }
  }
}

$Source = [IO.Path]::GetFullPath($Source)
$sourceItem = Get-Item -LiteralPath $Source
if (($sourceItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
  throw 'Source must not be a reparse point.'
}

$heading = 'CroWSL'
$versionPath = Join-Path $Source 'VERSION'
if (-not $RepairCertificates -or (Test-Path -LiteralPath $versionPath -PathType Leaf)) {
  $sourceVersion = [IO.File]::ReadAllText((Get-SourceFile 'VERSION')).Trim()
  if ($sourceVersion -match '\A[0-9]+\.[0-9]+\.[0-9]+\z') { $heading += " $sourceVersion" }
}
$workflow = if ($RepairCertificates) { 'certificate repair' } else { 'installer' }
Write-Host "$heading $workflow"
Write-Host ''

$null = Get-Command wsl.exe -ErrorAction Stop
$instances = @(& wsl.exe --list --quiet | ForEach-Object { ($_ -replace "`0", '').Trim() } | Where-Object { $_ })
if ($LASTEXITCODE -ne 0) {
  throw 'Could not list WSL distributions.'
}
if ($instances.Count -eq 0) {
  throw 'No WSL distributions found. Install Ubuntu WSL2 and complete its normal-user setup first.'
}

$canPrompt = -not ($NonInteractive -or [Console]::IsInputRedirected -or [Console]::IsOutputRedirected)
if (-not $Distro) {
  if (-not $canPrompt) {
    throw 'Supply -Distro with the registered WSL distribution name when running without an interactive terminal.'
  }
  Write-Host 'WSL distribution'
  Write-Host 'Choose a dedicated Ubuntu WSL2 distribution for CroWSL.'
  Write-Host 'CroWSL changes Windows integration settings in the selected distribution.'
  Write-Host ''

  for ($i = 0; $i -lt $instances.Count; $i++) {
    Write-Host ("  {0}) {1}" -f ($i + 1), $instances[$i])
  }
  Write-Host '  0) Exit'
  Write-Host ''

  do {
    $answer = ([string](Read-Host 'Choose a distribution [0]')).Trim()
    if ($answer -in '', '0', 'q') {
      throw 'Installation cancelled. No distribution was changed.'
    }

    $choice = 0
    $valid = [int]::TryParse($answer, [ref]$choice) -and $choice -ge 1 -and $choice -le $instances.Count
    if (-not $valid) {
      Write-Host 'Choose a number from the list, or enter 0 to exit.'
    }
  } until ($valid)

  $Distro = $instances[$choice - 1]
}

if ($Distro -notin $instances) {
  throw "WSL distribution '$Distro' was not found.`nList registered distributions:`n  wsl --list --quiet`nRerun with -Distro and a dedicated Ubuntu WSL2 distribution."
}

# Capture launch state before any Linux probe can start the selected distribution.
$runningInstances = @(& wsl.exe --list --running --quiet | ForEach-Object { ($_ -replace "`0", '').Trim() } | Where-Object { $_ })
if ($LASTEXITCODE -ne 0) { throw 'Could not list running WSL distributions.' }
$wasRunning = $Distro -in $runningInstances
if (-not $wasRunning) {
  Write-Host "Starting WSL distribution '$Distro'..."
  Write-Host ''
}

$kernel = (Invoke-Wsl -LinuxArgs @('uname', '-r') | Out-String).Trim()
if ($kernel -notmatch '(?i)microsoft.*WSL2') {
  throw "Target must run WSL2; kernel reported: $kernel"
}

# Windows PowerShell 5.1 native argument passing strips embedded double quotes.
# POSIX case preserves empty/whitespace values without quotes across that boundary.
Invoke-Wsl -LinuxArgs @('sh', '-c', '. /etc/os-release && case ${ID-} in ubuntu) exit 0;; *) exit 1;; esac')

# Discover the configured launch user WITHOUT -u root; never turn the privileged
# transport identity into the distribution's default account.
$defaultUser = (& wsl.exe -d $Distro --exec id -un | Out-String).Trim()
if ($LASTEXITCODE -ne 0) {
  throw 'Cannot determine the distribution default Linux user.'
}

$defaultUid = (& wsl.exe -d $Distro --exec id -u | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $defaultUid -notmatch '^\d+$' -or $defaultUid -eq '0') {
  throw 'Configure an existing non-root default Linux user before provisioning. Root is only the file-transfer identity.'
}

Invoke-Wsl -LinuxArgs @('python3', '-c', "import shutil; required=('python3','openssl','curl','update-ca-certificates'); missing=[x for x in required if not shutil.which(x)]; assert not missing, 'Missing minimum Ubuntu prerequisites: '+', '.join(missing)")
Invoke-Wsl -LinuxArgs @('test', '-s', '/etc/ssl/certs/ca-certificates.crt')

# Validate local files before any target staging/configuration writes.
$helpers = @('provisioning/wsl_config.py', 'provisioning/certificates.py')
foreach ($helper in $helpers) {
  $null = Get-SourceFile $helper
}

$files = @()
if (-not $RepairCertificates) {
  $manifestPath = Get-SourceFile 'install-manifest.txt'
  $seen = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::Ordinal)
  foreach ($line in [IO.File]::ReadAllLines($manifestPath)) {
    $relative = $line.Trim()
    if (-not $relative -or $relative.StartsWith('#')) {
      continue
    }
    if (-not $seen.Add($relative)) {
      throw "Duplicate manifest entry: $relative"
    }
    $null = Get-SourceFile $relative
    $files += $relative
  }

  foreach ($required in @('VERSION', 'crowsl', 'install-manifest.txt', 'lib/install.sh')) {
    if ($required -notin $files) {
      throw "Manifest missing required runtime file: $required"
    }
  }
}

# Read metadata only; do not execute the previous installation.
$previousVersion = ''
$leaveStopped = $false
if (-not $RepairCertificates) {
  $previousVersion = (Invoke-Wsl -LinuxArgs @(
    'python3', '-c',
    'from pathlib import Path; p=Path(''/opt/crowsl/VERSION''); print(p.read_text().strip() if p.is_file() else str())'
  ) | Out-String).Trim()
  if ($previousVersion) {
    if ($wasRunning -and -not $ConfirmShutdown) {
      if (-not $canPrompt) {
        throw 'Updating a running distribution requires -ConfirmShutdown; no installation files were changed.'
      }
      Write-Host ''
      Write-Host "The update will shut down WSL distribution '$Distro'."
      Write-Host 'All processes in it will stop, including work unrelated to CroWSL.'
      Write-Host ''
      do {
        $answer = ([string](Read-Host 'Update CroWSL and shut down the distribution? [y/N]')).Trim()
        if ($answer -in '', 'n', 'no') { throw 'Update cancelled. No installation files were changed.' }
        if ($answer -notin 'y', 'yes') { Write-Host 'Enter y or n, or press Enter for No.' }
      } until ($answer -in 'y', 'yes')
    }
    $leaveStopped = $true
  }
}

# WSL must restart after configuration changes. Ubuntu may clear /tmp at boot;
# retain helpers and public certificate candidates across that restart, then clean up.
$stage = $null
try {
  $stage = (Invoke-Wsl -LinuxArgs @('mktemp', '-d', '/var/tmp/crowsl-provision.XXXXXXXX') | Out-String).Trim()
  if ($stage -notmatch '^/var/tmp/crowsl-provision\.[A-Za-z0-9]+$') {
    $stage = $null
    throw 'Unexpected staging path returned by mktemp.'
  }
  foreach ($relative in @($files + $helpers | Select-Object -Unique)) {
    Send-Source $relative $stage
  }
  Invoke-Wsl -LinuxArgs @('mkdir', '-p', "$stage/candidates")

  $checkArgs = @('python3', "$stage/provisioning/certificates.py", '--check-only')
  foreach ($url in $TestUrls) {
    $checkArgs += @('--url', $url)
  }

  Write-Host 'Testing HTTPS connectivity...'
  & wsl.exe -d $Distro -u root --exec @checkArgs
  $trustCheck = $LASTEXITCODE

  if ($trustCheck -eq 2) {
    Send-WindowsCAs "$stage/candidates"
  } elseif ($trustCheck -ne 0) {
    throw 'Initial HTTPS reachability checks failed; see probe results and guidance above.'
  }

  if (-not $RepairCertificates) {
    Invoke-Wsl -LinuxArgs @('bash', "$stage/crowsl", 'install', '--source', $stage)

    $changed = (
      Invoke-Wsl -LinuxArgs @(
        'python3',
        "$stage/provisioning/wsl_config.py",
        'configure',
        '--default-user',
        $defaultUser
      ) | Out-String
    ).Trim()

    if ($changed -eq 'changed') {
      & wsl.exe --terminate $Distro
      if ($LASTEXITCODE -ne 0) {
        throw "Could not restart target distribution: $Distro"
      }
    } elseif ($changed -ne 'unchanged') {
      throw "Unexpected WSL configuration result: $changed"
    }

    Invoke-Wsl -LinuxArgs @('chmod', '755', $stage, "$stage/provisioning")
    Invoke-Wsl -AsUser $defaultUser -LinuxArgs @('python3', "$stage/provisioning/wsl_config.py", 'verify')
    $installedVersion = (Invoke-Wsl -AsUser $defaultUser -LinuxArgs @('/usr/local/bin/crowsl', 'version') | Out-String).Trim()
  }

  $certificateArgs = @('python3', "$stage/provisioning/certificates.py", '--candidates', "$stage/candidates")
  foreach ($url in $TestUrls) {
    $certificateArgs += @('--url', $url)
  }

  Invoke-Wsl -LinuxArgs $certificateArgs

  if (-not $RepairCertificates) {
    $encodedCache = (Invoke-Wsl -LinuxArgs @('python3', '-c',
      'from pathlib import Path; import base64,sys; p=Path(sys.argv[1]); print(base64.b64encode(p.read_bytes()).decode() if p.is_file() else str())',
      $cacheConfig) | Out-String).Trim()
    $currentCache = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encodedCache)).TrimEnd("`n") -split "`n"
    $cachePath = $ImageCacheDirectory
    $populate = if ($PopulateImageCache) { 'yes' } else { 'no' }
    if ($currentCache.Count -eq 2) {
      if (-not $PSBoundParameters.ContainsKey('ImageCacheDirectory')) { $cachePath = $currentCache[0] }
      if (-not $PSBoundParameters.ContainsKey('PopulateImageCache')) { $populate = $currentCache[1] }
    }
    if ($cachePath -and $populate -eq 'yes') {
      try {
        [void][IO.Directory]::CreateDirectory($cachePath)
      } catch {
        Write-Warning "Could not create the bundled image cache directory: $cachePath"
      }
    }
    if ($currentCache.Count -ne 2 -or $currentCache[0] -cne $cachePath -or $currentCache[1] -cne $populate) {
      Send-Bytes -Bytes ([Text.Encoding]::UTF8.GetBytes("$cachePath`n$populate`n")) -Target "$stage/image-cache.conf"
      Invoke-Wsl -LinuxArgs @('python3', '-B', '-c',
        'from pathlib import Path; import sys; sys.path.insert(0,sys.argv[1]); from wsl_config import atomic_write; atomic_write(Path(sys.argv[2]),Path(sys.argv[3]).read_text(encoding=''utf-8''))',
        "$stage/provisioning", $cacheConfig, "$stage/image-cache.conf")
    }
  }

} finally {
  try {
    if ($stage) { Invoke-Wsl -LinuxArgs @('rm', '-rf', '--', $stage) }
  } finally {
    # Cleanup invokes WSL too: termination must be the final target operation,
    # including failed updates. Never shut down other distributions.
    if ($leaveStopped) {
      & wsl.exe --terminate $Distro
      if ($LASTEXITCODE -ne 0) { throw "Could not leave target distribution stopped: $Distro" }
    }
  }
}

# Keep the completion summary after all checks and staging cleanup.
Write-Host ''
if ($RepairCertificates) {
  Write-Host 'CroWSL certificate repair complete.'
} else {
  if (-not $previousVersion) {
    Write-Host "CroWSL $installedVersion installed in $Distro."
  } elseif ($previousVersion -eq $installedVersion) {
    Write-Host "CroWSL $installedVersion reinstalled in $Distro (version unchanged)."
  } else {
    Write-Host "CroWSL updated from $previousVersion to $installedVersion in $Distro."
  }
  Write-Host '  PASS  WSL configuration and runtime signals'
}
Write-Host '  PASS  HTTPS connectivity checks'

if (-not $RepairCertificates) {
  # Single-quote the distribution name for a copyable PowerShell command.
  $quotedDistro = $Distro.Replace("'", "''")
  Write-Host ''
  if ($previousVersion) { Write-Host "WSL distribution '$Distro' is stopped." }
  Write-Host 'Open the WSL shell from PowerShell:'
  Write-Host "  wsl -d '$quotedDistro'"
  Write-Host ''
  if (-not $previousVersion) {
    Write-Host 'Set up CroWSL in the WSL shell as your normal Linux user:'
    Write-Host '  crowsl crow'
  } else {
    Write-Host 'Finish the environment upgrade in the WSL shell:'
    Write-Host '  crowsl upgrade'
  }
}
Write-Host ''
