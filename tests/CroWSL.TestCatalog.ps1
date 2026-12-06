# Windows-side input discovery for the acceptance runner. Loading this file has no side effects.

function Get-CroWSLTestConfig {
  [CmdletBinding()]
  param([Parameter(Mandatory)][string]$ScriptRoot, [string]$Path)

  $example = Join-Path $ScriptRoot 'test-config.example.json'
  if (-not $Path) { $Path = 'C:\WSL\tests\test-config.json' }
  $Path = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Path)
  $parent = Split-Path -Parent $Path
  $created = $false
  if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
    [void][IO.Directory]::CreateDirectory($parent)
    try {
      [IO.File]::Copy($example, $Path)
      $created = $true
    } catch [IO.IOException] {
      # A concurrent first launch may have created the config between Test-Path and Copy.
      if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw }
    }
  }
  $defaults = Get-Content -LiteralPath $example -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
  $settings = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
  if ($settings -isnot [PSCustomObject]) { throw "Expected a JSON object in $Path" }
  $config = [ordered]@{ ConfigPath = $Path; Created = $created }
  foreach ($entry in $defaults.PSObject.Properties) {
    $name = $entry.Name
    $supplied = $settings.PSObject.Properties[$name]
    $value = if ($null -eq $supplied) { $entry.Value } else { $supplied.Value }
    if ($value -isnot [string]) { throw "Setting '$name' in $Path must be a string." }
    $value = $value.Trim()
    if ($name.EndsWith('Directory') -or $name -eq 'ubuntuImage') {
      if ($value -and -not [IO.Path]::IsPathRooted($value)) { $value = Join-Path $parent $value }
      if ($value) { $value = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($value) }
    }
    if ($name.EndsWith('Directory') -and $name -ne 'sourceDirectory' -and -not $value) {
      throw "Setting '$name' in $Path must specify a directory."
    }
    $config[$name] = $value
  }
  if ($config.ubuntuImageSha256 -and $config.ubuntuImageSha256 -notmatch '\A[0-9a-f]{64}\z') {
    throw "Setting 'ubuntuImageSha256' in $Path must contain a SHA-256 digest."
  }
  if ($config.ubuntuUser -and $config.ubuntuUser -notmatch '\A[a-z_][a-z0-9_-]*\$?\z') {
    throw "Setting 'ubuntuUser' in $Path must be a Linux username."
  }
  return [PSCustomObject]$config
}

function Get-CroWSLTestPackage {
  [CmdletBinding()]
  param([Parameter(Mandatory)][string]$Path)

  $folder = Get-Item -LiteralPath $Path -ErrorAction Stop
  if (-not $folder.PSIsContainer) { throw "Expected an extracted CroWSL directory: $Path" }
  $root = $folder.FullName
  $version = (Get-Content -LiteralPath (Join-Path $root 'VERSION') -Raw -Encoding UTF8 -ErrorAction Stop).Trim()
  if ($version -notmatch '\A[0-9]+\.[0-9]+\.[0-9]+\z') { throw "Invalid CroWSL version in $root" }
  $manifest = Join-Path $root 'install-manifest.txt'
  $files = @{}
  foreach ($line in Get-Content -LiteralPath $manifest -Encoding UTF8 -ErrorAction Stop) {
    $relative = $line.Trim()
    if (-not $relative -or $relative.StartsWith('#')) { continue }
    if ($relative -match '[\\:<>"|?*\x00-\x1F]' -or ($relative.Split('/') -contains '') -or
        ($relative.Split('/') -contains '.') -or ($relative.Split('/') -contains '..') -or
        $files.ContainsKey($relative)) {
      throw "Invalid or duplicate runtime manifest path in $manifest`: $relative"
    }
    $files[$relative] = $true
  }
  foreach ($required in 'VERSION', 'crowsl', 'install-manifest.txt') {
    if (-not $files.ContainsKey($required)) { throw "Missing $required in $manifest" }
  }
  $files['Install-CroWSL.ps1'] = $true
  [string[]]$names = @($files.Keys)
  [Array]::Sort($names, [StringComparer]::Ordinal)
  $records = foreach ($name in $names) {
    $file = Join-Path $root $name
    $hash = (Get-FileHash -LiteralPath $file -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant()
    "$hash  $name`n"
  }
  $sha = [Security.Cryptography.SHA256]::Create()
  try {
    $fingerprint = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes(($records -join '')))).Replace('-', '').ToLowerInvariant()
  } finally {
    $sha.Dispose()
  }
  $source = if (Test-Path -LiteralPath (Join-Path $root 'tests/run.sh') -PathType Leaf) { $root } else { '' }
  return [PSCustomObject]@{
    Path = $root
    Version = $version
    Fingerprint = $fingerprint
    SourceDirectory = $source
    Label = "$version (build $($fingerprint.Substring(0, 12)), $($folder.Name))"
  }
}

function Get-CroWSLTestPackages {
  [CmdletBinding()]
  param([string]$Directory, [string]$IncludeDirectory)

  $paths = @()
  if ($IncludeDirectory) { $paths += $IncludeDirectory }
  if ($Directory -and (Test-Path -LiteralPath $Directory -PathType Container)) {
    $paths += @(Get-ChildItem -LiteralPath $Directory -Directory -Filter 'crowsl-*' |
      Sort-Object -Property Name | ForEach-Object FullName)
  }
  $found = [ordered]@{}
  foreach ($path in $paths | Select-Object -Unique) {
    try {
      $package = Get-CroWSLTestPackage -Path $path
      if (-not $found.Contains($package.Fingerprint) -or
          ($package.SourceDirectory -and -not $found[$package.Fingerprint].SourceDirectory)) {
        $found[$package.Fingerprint] = $package
      }
    } catch {
      Write-Warning "Could not read CroWSL package at $path. $($_.Exception.Message)"
    }
  }
  return $found.Values | Sort-Object { [version]$_.Version } -Descending
}

function Get-CroWSLTestTemplates {
  [CmdletBinding()]
  param([string]$Directory)

  if (-not $Directory -or -not (Test-Path -LiteralPath $Directory -PathType Container)) { return }
  $images = Get-ChildItem -LiteralPath $Directory -Recurse -File | Where-Object { $_.Extension -in '.tar', '.vhdx' }
  foreach ($image in $images | Sort-Object -Property FullName) {
    $metadata = $image.FullName + '.json'
    if (-not (Test-Path -LiteralPath $metadata -PathType Leaf)) { continue }
    try {
      $item = Get-Content -LiteralPath $metadata -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
      if ($item -isnot [PSCustomObject]) { throw 'Expected a JSON object.' }
      foreach ($name in 'version', 'fingerprint', 'variant', 'sha256', 'ubuntuVersion', 'architecture', 'linuxUser', 'workspace') {
        if (-not $item.PSObject.Properties[$name] -or $null -eq $item.$name) { throw "Missing $name." }
      }
      if ($item.version -notmatch '\A[0-9]+\.[0-9]+\.[0-9]+\z' -or
          $item.fingerprint -notmatch '\A[0-9a-f]{64}\z' -or $item.sha256 -notmatch '\A[0-9a-f]{64}\z' -or
          $item.variant -cnotin 'pi', 'pi-web', 'paperclip' -or
          $item.linuxUser -notmatch '\A[a-z_][a-z0-9_-]*\$?\z' -or -not $item.ubuntuVersion -or -not $item.architecture) {
        throw 'Invalid version, fingerprint, checksum, variant, Ubuntu version, architecture, or Linux user.'
      }
      $item | Add-Member -NotePropertyMembers @{
        ImagePath = $image.FullName
        MetadataPath = $metadata
        Label = "$($item.variant) $($item.version) (build $($item.fingerprint.Substring(0, 12)), Ubuntu $($item.ubuntuVersion), $($item.architecture), $($image.Name))"
      } -Force
      $item
    } catch {
      Write-Warning "Could not read template metadata at $metadata. $($_.Exception.Message)"
    }
  }
}

function Read-CroWSLTestConfirmation([string]$Prompt) {
  Write-Host ''
  while ($true) {
    switch -Regex (([string](Read-Host "$Prompt [y/N]")).Trim()) {
      '^(y|yes)$' { return $true }
      '^(n|no)?$' { return $false }
    }
    Write-Host 'Enter y or n, or press Enter for No.'
  }
}

function Select-CroWSLTestItem {
  [CmdletBinding()]
  param(
    [Parameter(Mandatory)][string]$Prompt, [object[]]$Items, [string[]]$Details,
    [switch]$DefaultFirst, [switch]$Multiple
  )

  $choices = @($Items | Where-Object { $null -ne $_ })
  if ($choices.Count -eq 0) {
    Write-Host "`n$Prompt"
    Write-Host 'No eligible choices are available.'
    return
  }
  Write-Host $Prompt
  for ($i = 0; $i -lt $choices.Count; $i++) {
    $item = $choices[$i]
    $line = "  $($i + 1)) $($item.Label)"
    if ($item -is [System.Collections.IDictionary] -and $item.Contains('Summary')) {
      $line += " - $($item.Summary)"
    }
    Write-Host $line
  }
  Write-Host '  0) Exit'
  if ($Details) {
    Write-Host ''
    foreach ($line in $Details) { Write-Host $line }
  }
  Write-Host ''
  $question = if ($Multiple) { 'Choose one or more numbers separated by commas' } else { 'Choose a number' }
  $question += if ($DefaultFirst) { ' [1]' } else { ' [0]' }
  while ($true) {
    $answer = Read-Host $question
    if ([string]::IsNullOrWhiteSpace($answer)) {
      if ($DefaultFirst) { return $choices[0] }
      return
    }
    if ($answer.Trim() -eq '0') { return }
    $selected = @()
    foreach ($part in $answer.Split(',')) {
      $index = 0
      if (-not [int]::TryParse($part, [ref]$index) -or $index -lt 1 -or $index -gt $choices.Count) {
        $selected = @()
        break
      }
      $selected += $index - 1
    }
    if ($selected.Count -eq 1 -or ($Multiple -and $selected.Count -gt 0)) {
      return $choices[($selected | Select-Object -Unique)]
    }
    Write-Host 'Choose from the displayed options, or enter 0 to exit.'
  }
}
