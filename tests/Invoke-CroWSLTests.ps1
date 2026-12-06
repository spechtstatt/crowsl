<#
.SYNOPSIS
Runs CroWSL source and acceptance tests on disposable Ubuntu WSL2 distros.
.DESCRIPTION
Run without arguments for the menu. Scripted runs require -AllowWsl.
-Cleanup unregisters imports created by a successful invocation. Failed tests
always unregister imports created by that invocation. Use
-Stage cleanup -RunId ID to clean imports retained by an earlier run.
#>
[CmdletBinding()]
param(
  [string]$Config,
  [ValidateSet('menu','source','provision','first','existing','login','resume','upgrade','full','cleanup')]
  [string]$Stage = 'menu',
  [string]$Version,
  [string]$Template,
  [ValidateSet('pi','pi-web','paperclip')][string[]]$Variant,
  [string]$Source,
  [string]$Distro,
  [string]$RunId,
  [string]$Profile,
  [ValidateSet('cold','cached')][string]$Build = 'cached',
  [switch]$ExportTemplates,
  [switch]$LiveProvider,
  [switch]$AllowWsl,
  [switch]$Cleanup
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'CroWSL.TestCatalog.ps1')
. (Join-Path $PSScriptRoot 'CroWSL.TestHost.ps1')
$root = Split-Path -Parent $PSScriptRoot
$runnerHeading = 'CroWSL'
$versionPath = Join-Path $root 'VERSION'
if (Test-Path -LiteralPath $versionPath -PathType Leaf) {
  $runnerVersion = ([string](Get-Content -LiteralPath $versionPath -Raw -Encoding UTF8)).Trim()
  if ($runnerVersion -match '\A[0-9]+\.[0-9]+\.[0-9]+\z') { $runnerHeading += " $runnerVersion" }
}
Write-Host "$runnerHeading test runner"

$settings = Get-CroWSLTestConfig -ScriptRoot $PSScriptRoot -Path $Config
$bundled = if (Test-Path -LiteralPath (Join-Path $root 'SHA256SUMS')) { $root }
$packages = @(Get-CroWSLTestPackages -Directory $settings.PackagesDirectory -IncludeDirectory $bundled)
$templates = @(Get-CroWSLTestTemplates -Directory $settings.TemplatesDirectory)
$ubuntuSetup = @(
  if (-not $settings.UbuntuImage) {
    '  ubuntuImage  Set to the path of a plain Ubuntu WSL2 export.'
  } elseif (-not (Test-Path -LiteralPath $settings.UbuntuImage -PathType Leaf)) {
    '  ubuntuImage  Set to an existing Ubuntu WSL2 export. Current path:'
    "    $($settings.UbuntuImage)"
  }
  if (-not $settings.UbuntuUser) { '  ubuntuUser   Set to the non-root Linux user in that export.' }
)
$bareAvailable = $ubuntuSetup.Count -eq 0
$menu = $Stage -eq 'menu'
$instance = 'smoke'
$requestedDistro = $Distro
$options = @(
  @{
    Key='source'; Label='Source tests'; Summary='Run unit tests and Bash syntax checks'
    Inputs=@('source'; if (-not $requestedDistro) { 'ubuntu' })
    Description=@(
      'Copies the selected checkout or test distribution into a disposable Ubuntu WSL distribution.'
      'Runs bash tests/run.sh to check the source code with unit tests and Bash syntax checks.'
      'The suite reports checks skipped when optional tools, such as Linux PowerShell, are missing.'
    )
  },
  @{
    Key='provision'; Label='WSL provisioning'; Summary='Check the Windows installer in Ubuntu'
    Inputs=@('ubuntu','package')
    Description=@(
      'Imports a clean copy of the configured Ubuntu WSL2 export.'
      'Runs the Windows installer and checks WSL settings and certificate trust in the imported copy.'
      'Runs the installer again to check that repeat installation works.'
    )
  },
  @{
    Key='first'; Label='First crow'; Summary='Test first setup for selected agent variants'
    Inputs=@('ubuntu','package')
    Description=@(
      'Provisions Ubuntu once and clones it for each selected agent variant.'
      'Runs scripted crowsl crow to build and configure each variant, then checks it without provider credentials.'
      'The Ubuntu export must support passwordless sudo for the configured test user.'
      'If you opt in to template export, the runner also verifies each export by importing it again.'
    )
  },
  @{
    Key='existing'; Label='Existing setup / final template'; Summary='Check a prepared instance'
    Inputs=@('template')
    Description=@(
      'Imports the selected finished template or uses the disposable distribution specified with -Distro.'
      'Checks saved settings, runtime isolation, lifecycle and persistent state.'
      'Verifies a workspace write from Windows and makes a local HTTP request for browser variants.'
    )
  },
  @{
    Key='login'; Label='Logged-in setup'; Summary='Prepare a private copy for Pi sign-in'
    Inputs=@('template')
    Description=@(
      'Imports a private copy of the selected finished template.'
      'Applies the restricted online provider profile you choose.'
      'Pauses so you can sign in and select a model in the Pi shell before resuming the checks.'
    )
  },
  @{
    Key='resume'; Label='Resume login checks'; Summary='Check a paused run after Pi sign-in'
    Inputs=@('login')
    Description=@(
      'Reopens a paused run after you sign in and select a model.'
      'Checks local startup in the same private WSL distribution.'
      'A live provider request for Pi Terminal requires separate confirmation.'
    )
  },
  @{
    Key='upgrade'; Label='Upgrade'; Summary='Check that an upgrade preserves instance state'
    Inputs=@('template','package')
    Description=@(
      'Imports a finished template from a supported baseline and installs the selected candidate package.'
      'Runs crowsl upgrade with both a running and a stopped instance.'
      'Checks that workspace data, settings and seeded authentication and application state survive.'
    )
  },
  @{
    Key='full'; Label='Full validation'; Summary='Run source, provisioning and first setup checks'
    Inputs=@('ubuntu','package')
    Description=@(
      'Runs the matching source suite when it is available, then tests WSL provisioning.'
      'Runs first setup and existing-instance checks for each selected agent variant.'
      'The Ubuntu export must support passwordless sudo for the configured test user.'
      'Select login or upgrade separately to validate those workflows.'
    )
  }
)
$rerun = '.\Invoke-CroWSLTests.ps1'
if ($Config) { $rerun += " -Config '$($settings.ConfigPath.Replace("'", "''"))'" }

function Get-PausedRuns {
  if (-not (Test-Path -LiteralPath $settings.ReportsDirectory -PathType Container)) { return }
  foreach ($directory in Get-ChildItem -LiteralPath $settings.ReportsDirectory -Directory) {
    if ($directory.Name -notmatch '^[a-f0-9]{12}$') { continue }
    $path = Join-Path $directory.FullName 'run.json'
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { continue }
    try { $item = Get-Content -LiteralPath $path -Raw | ConvertFrom-Json }
    catch { continue }
    if ($item.id -eq $directory.Name -and $item.status -eq 'WAITING FOR LOGIN') {
      [pscustomobject]@{ Label = "$($item.id) | $($item.login.variant) | $($item.login.version)"; Report = $item }
    }
  }
}

function Get-RunReport([string]$Id) {
  if ($Id -notmatch '^[a-f0-9]{12}$') { throw 'Specify a 12-character run ID with -RunId.' }
  $path = Join-Path (Join-Path $settings.ReportsDirectory $Id) 'run.json'
  if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Run report not found: $path" }
  try { $item = Get-Content -LiteralPath $path -Raw | ConvertFrom-Json }
  catch { throw "Run report is not valid JSON: $path" }
  if ($item.id -cne $Id) { throw "Run report ID does not match its directory: $path" }
  return [pscustomobject]@{ Path=$path; Report=$item }
}

if ($menu) {
  Write-Host ''
  $paused = @(Get-PausedRuns)
  $sources = @($packages | Where-Object SourceDirectory)
  if (-not $bundled) {
    $sources += [pscustomobject]@{ Label="Runner checkout | $root"; SourceDirectory=$root }
  }
  if ($settings.SourceDirectory -and (Test-Path -LiteralPath (Join-Path $settings.SourceDirectory 'tests/run.sh'))) {
    $sources += [pscustomobject]@{ Label = "Configured source | $($settings.SourceDirectory)"; SourceDirectory = $settings.SourceDirectory }
  }
  $missing = @{
    ubuntu = -not $bareAvailable
    package = -not $packages.Count
    source = -not ($sources.Count -or ($Source -and (Test-Path -LiteralPath (Join-Path $Source 'tests/run.sh') -PathType Leaf)))
    template = -not $templates.Count
    login = -not $paused.Count
  }
  $available = @($options | Where-Object { -not ($_.Inputs | Where-Object { $missing[$_] }) })
  $configLabel = if ($settings.Created) { 'Config created' } else { 'Config' }
  $setup = @(
    if ($bareAvailable -and $settings.Created) { "$($configLabel): $($settings.ConfigPath)" }
    if (-not $bareAvailable) {
      'Tests that start from Ubuntu'
      "  $($configLabel): $($settings.ConfigPath)"
      $ubuntuSetup
    }
  )
  $otherInputs = @(
    if ($missing.package) {
      '  WSL provisioning, First crow, Upgrade, Full validation'
      '    Place an extracted CroWSL package in packagesDirectory:'
      "    $($settings.PackagesDirectory)"
    }
    if ($missing.source) {
      '  Source tests'
      '    Set sourceDirectory or supply a matching checkout with -Source.'
    }
    if ($missing.template) {
      '  Existing setup / final template, Logged-in setup, Upgrade'
      '    Place a finished template in templatesDirectory:'
      "    $($settings.TemplatesDirectory)"
    }
    if ($missing.login) {
      '  Resume login checks'
      '    Start Logged-in setup to create a paused login run.'
    }
  )
  if (-not $available.Count) {
    Write-Host 'No tests are available with the current inputs.'
    Write-Host ''
    foreach ($line in $setup) { Write-Host $line }
    if ($setup.Count) { Write-Host '' }
    Write-Host 'After setting the inputs for your test, rerun from the tests folder:'
    Write-Host "  $rerun"
    if ($otherInputs.Count) {
      Write-Host ''
      Write-Host 'Other test inputs'
      foreach ($line in $otherInputs) { Write-Host $line }
    }
    return
  }
  if ([Console]::IsInputRedirected -or [Console]::IsOutputRedirected) {
    throw 'The test menu requires a terminal. Specify -Stage and the required inputs for a scripted run.'
  }
  $details = @(
    $setup
    if ($otherInputs.Count) {
      if ($setup.Count) { '' }
      'Other test inputs'
      $otherInputs
    }
  )
  $choice = Select-CroWSLTestItem -Prompt 'Select a test' -Items $available -Details $details
  if (-not $choice) { return }
  $Stage = $choice.Key
  Write-Host ''
  Write-Host $choice.Label
  foreach ($sentence in $choice.Description) { Write-Host "  $sentence" }
  if ($Stage -eq 'source' -and -not $Source) {
    Write-Host ''
    $choice = Select-CroWSLTestItem -Prompt 'Test source' -Items $sources -DefaultFirst
    if (-not $choice) { return }
    $Source = $choice.SourceDirectory
  }
  if ($Stage -eq 'resume' -and -not $RunId) {
    Write-Host ''
    $choice = Select-CroWSLTestItem -Prompt 'Paused run' -Items $paused
    if (-not $choice) { return }
    $RunId = $choice.Report.id
  }
}
$stageLabel = ($options | Where-Object Key -eq $Stage).Label

if ($Stage -eq 'cleanup') {
  if (-not $AllowWsl) { throw 'Specify -AllowWsl to authorize cleanup of disposable WSL distros.' }
  $run = Get-RunReport $RunId
  $expectedPrefix = "crowsl-test-$RunId-"
  $targets = @($run.Report.distributions | Select-Object -Unique)
  foreach ($name in $targets) {
    if ($name -isnot [string] -or -not $name.StartsWith($expectedPrefix, [StringComparison]::Ordinal) -or
        $name -notmatch '^crowsl-test-[a-f0-9]{12}-[a-z0-9-]+$') {
      throw "Run report contains an invalid disposable distro name: $name"
    }
  }
  $registered = @(Get-CroWSLRegisteredDistros)
  $removed = @()
  foreach ($name in $targets) {
    if ($name -notin $registered) {
      Write-Host "NOT FOUND  $name"
      continue
    }
    Write-Host "Unregistering: $name"
    Invoke-CroWSLNative wsl.exe @('--unregister',$name)
    $removed += $name
  }
  $run.Report | Add-Member -NotePropertyName cleanup -NotePropertyValue ([pscustomobject]@{
    completed=[DateTimeOffset]::Now.ToString('o'); distributions=$removed
  }) -Force
  $temporary = "$($run.Path).tmp"
  $run.Report | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $temporary -Encoding UTF8
  [IO.File]::Replace($temporary, $run.Path, [NullString]::Value)
  Write-Host "Cleanup complete: $($removed.Count) distro(s) unregistered."
  return
}

$package = $null
$baseline = $null
if ($Stage -in 'provision','first','full','upgrade' -or ($Stage -eq 'source' -and $Version)) {
  if ($Version) {
    if (Test-Path -LiteralPath $Version -PathType Container) {
      $package = Get-CroWSLTestPackage -Path $Version
    } else {
      $candidates = @($packages | Where-Object { $_.Version -eq $Version -or
        ($Version -match '^[a-f0-9]{6,64}$' -and $_.Fingerprint.StartsWith($Version, [StringComparison]::OrdinalIgnoreCase)) })
      if ($candidates.Count -ne 1) { throw "Select one package by directory or fingerprint. '$Version' matched $($candidates.Count)." }
      $package = $candidates[0]
    }
  } elseif ($menu) {
    Write-Host ''
    $package = Select-CroWSLTestItem -Prompt 'CroWSL package version' -Items $packages -DefaultFirst
    if (-not $package) { return }
  } else { throw 'Specify the candidate package with -Version.' }
}
if ($Stage -in 'existing','login','upgrade') {
  $eligible = @($templates | Where-Object {
    if ($Stage -eq 'upgrade') {
      return [version]$_.Version -ge [version]'0.2.0' -and [version]$_.Version -le [version]$package.Version -and
        $_.Fingerprint -ne $package.Fingerprint
    }
    return (-not $Version -or $_.Version -eq $Version -or $_.Fingerprint -eq $Version)
  })
  if ($Template) {
    $path = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Template)
    $baseline = $eligible | Where-Object ImagePath -eq $path
    if (-not $baseline) { throw "No eligible template found at $path." }
  } elseif ($menu) {
    Write-Host ''
    if (-not @($eligible).Count) {
      Write-Host 'No finished template matches the selected test and version.'
      return
    }
    $baseline = Select-CroWSLTestItem -Prompt 'Source WSL template' -Items $eligible
    if (-not $baseline) { return }
  } else { throw 'Specify the source image with -Template.' }
}
if ($Stage -in 'first','full' -and -not $Variant) {
  if (-not $menu) { throw 'Specify one or more variants with -Variant.' }
  Write-Host ''
  $choices = @(
    @{ Label='Pi Terminal'; Value='pi' },
    @{ Label='Pi WebUI'; Value='pi-web' },
    @{ Label='Paperclip (experimental)'; Value='paperclip' }
  )
  $Variant = @(Select-CroWSLTestItem -Prompt 'Agent variants' -Items $choices -Multiple -DefaultFirst | ForEach-Object { $_.Value })
  if (-not $Variant.Count) { return }
}
if ($menu -and $Stage -in 'first','full') {
  if (-not $PSBoundParameters.ContainsKey('ExportTemplates')) {
    $ExportTemplates = Read-CroWSLTestConfirmation 'Export and verify finished templates?'
  }
}
if ($Stage -eq 'login') {
  $promptForProfile = $menu -and -not $Profile
  if ($promptForProfile) {
    Write-Host ''
    Write-Host 'Choose a restricted online provider profile.'
    Write-Host '  Example: openai'
    Write-Host ''
  }
  while ($true) {
    if ($promptForProfile) {
      $Profile = ([string](Read-Host 'Network profile [Enter to exit]')).Trim()
      if (-not $Profile) { return }
    }
    if ($Profile -cmatch '^[a-z][a-z0-9-]*$' -and $Profile -notin 'offline','unrestricted') { break }
    if (-not $promptForProfile) { throw 'Select a restricted online provider profile with -Profile.' }
    Write-Host 'Enter a restricted profile name using lowercase letters, numbers, and hyphens.'
  }
}
if ($requestedDistro -and ($Stage -notin 'source','existing' -or $requestedDistro -notmatch '^crowsl-test-[a-f0-9]{12}-[a-z0-9-]+$')) {
  throw 'Use -Distro with source or existing checks on a disposable crowsl-test distro.'
}
if (($Stage -in 'provision','first','full' -or ($Stage -eq 'source' -and -not $requestedDistro)) -and -not $bareAvailable) {
  throw ("Set up the Ubuntu WSL2 export in $($settings.ConfigPath).`n" + ($ubuntuSetup -join "`n"))
}
if (-not $AllowWsl) {
  if (-not $menu) { throw 'Specify -AllowWsl to authorize operations on disposable WSL distros.' }
  Write-Host ''
  Write-Host $stageLabel
  if ($package) { Write-Host "  Package: $($package.Label)" }
  if ($baseline) { Write-Host "  Finished template: $($baseline.Label)" }
  if ($Variant) { Write-Host "  Variants: $($Variant -join ', ')" }
  if ($requestedDistro) { Write-Host "  WSL distribution: $requestedDistro" }
  if (-not (Read-CroWSLTestConfirmation 'Run this test on disposable WSL distributions?')) {
    Write-Host 'Test cancelled.'
    return
  }
}
if ($requestedDistro -and $requestedDistro -notin @(Get-CroWSLRegisteredDistros)) {
  throw "The selected test distro is not registered: $requestedDistro"
}

if ($Stage -eq 'resume') {
  $paused = @(Get-PausedRuns | Where-Object { $_.Report.id -eq $RunId })
  if ($paused.Count -ne 1) { throw 'Specify an available paused run with -RunId.' }
  $report = $paused[0].Report
} else {
  $RunId = [guid]::NewGuid().ToString('N').Substring(0, 12)
  $report = [pscustomobject][ordered]@{
    id=$RunId; stage=$Stage; status='RUNNING'; started=[DateTimeOffset]::Now.ToString('o')
    package=$package; baseline=$baseline; variants=@($Variant); build=$Build
    distributions=@(); selectedDistro=$requestedDistro; templates=@(); steps=@(); login=$null; source=$null
  }
}
$reportDirectory = Join-Path $settings.ReportsDirectory $RunId
[void][IO.Directory]::CreateDirectory($reportDirectory)
$staging = "/tmp/crowsl-tests-$RunId"
$scriptPath = "$staging/acceptance.sh"
$owned = @()

function Save-Report {
  $path = Join-Path $reportDirectory 'run.json'
  $temporary = "$path.tmp"
  $report | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $temporary -Encoding UTF8
  if ([IO.File]::Exists($path)) { [IO.File]::Replace($temporary, $path, [NullString]::Value) }
  else { [IO.File]::Move($temporary, $path) }
}

function Invoke-Step([string]$Label, [scriptblock]$Action) {
  Write-Host ''
  Write-Host "Running: $Label"
  $step = [pscustomobject]@{ name=$Label; status='RUNNING'; detail=$null }
  $report.steps += $step
  Save-Report
  try { & $Action; if ($step.status -eq 'RUNNING') { $step.status = 'PASS' } }
  catch { $step.status = 'FAIL'; $step.detail = $_.Exception.Message; throw }
  finally {
    Save-Report
    $result = "$($step.status)  $Label"
    if ($step.detail -and $step.status -ne 'FAIL') { $result += " ($($step.detail))" }
    Write-Host $result
  }
}

function New-TestDistro([string]$Suffix, [string]$Image, [string]$Sha256) {
  Assert-CroWSLFileHash $Image $Sha256
  $name = "crowsl-test-$RunId-$Suffix"
  Import-CroWSLTestDistro $name (Join-Path $settings.InstancesDirectory $name) $Image
  $script:owned += $name
  $report.distributions += $name
  Save-Report
  return $name
}

function Remove-OwnedTestDistros {
  $registered = @(Get-CroWSLRegisteredDistros)
  foreach ($name in $owned) {
    if ($name -in $registered) { Invoke-CroWSLNative wsl.exe @('--unregister',$name) }
  }
}

function Stage-LinuxChecks([string]$Distro, [string]$User) {
  Invoke-CroWSLLinux $Distro $User @('mkdir','-p','-m','700',$staging)
  Copy-CroWSLWslBytes -Distro $Distro -User $User -Path (Join-Path $PSScriptRoot 'wsl/acceptance.sh') -Arguments @('bash','-c','cat > "$1"','stage-checks',$scriptPath)
}

function Invoke-Acceptance([string]$Distro, [string]$User, [string[]]$Arguments) {
  Invoke-CroWSLLinux $Distro $User (@('bash',$scriptPath,'--allow-disposable') + $Arguments)
}

function Install-TestPackage([string]$Distro) {
  $installer = Join-Path $package.Path 'Install-CroWSL.ps1'
  $cacheOptions = @{}
  $installerParameters = (Get-Command $installer).Parameters
  if ($installerParameters -and $installerParameters.ContainsKey('ImageCacheDirectory')) {
    $cacheOptions.ImageCacheDirectory = ''
  }
  & $installer -Distro $Distro -Source $package.Path -NonInteractive -ConfirmShutdown @cacheOptions
}

function Get-TemplateWorkspace($Entry) {
  $path = Get-CroWSLWorkspace $settings.WorkspaceDirectory ([IO.Path]::GetFileName($Entry.Workspace))
  if ($path -ne $Entry.Workspace) { throw "Restore the template's workspace fixture at $($Entry.Workspace)." }
  return $path
}

function Test-Existing([string]$Distro, [string]$User, [string]$Image, [string]$Workspace) {
  $marker = Join-Path $Workspace 'crowsl-acceptance.txt'
  if (Test-Path -LiteralPath $marker) { throw "Workspace test marker already exists at $marker." }
  Invoke-Acceptance $Distro $User @('assert-workspace',$Workspace)
  Invoke-Acceptance $Distro $User @('existing',$Image,$instance,'--keep-running') | ForEach-Object {
    if ($_ -match '^BROWSER_URL=(http://127\.0\.0\.1:[0-9]{1,5})$') {
      $url = $Matches[1]
      $response = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 15 -MaximumRedirection 0
      if ($response.StatusCode -ne 200) { throw "Unexpected Windows HTTP status at $url." }
      Write-Host "Windows reached $url."
    } elseif ($_ -match '^(BLOCKED|NOT RUN)\b') {
      $report.steps += [pscustomobject]@{ name="$Image application observations"; status=$Matches[1]; detail=$_ }
      Write-Host $_
    } else { Write-Host $_ }
  }
  if (-not (Test-Path -LiteralPath $marker -PathType Leaf) -or (Get-Content -LiteralPath $marker -Raw).Trim() -cne $instance) {
    throw 'The Linux workspace marker was not readable from Windows.'
  }
  Remove-Item -LiteralPath $marker
  Invoke-CroWSLLinux $Distro $User @('crowsl','--non-interactive','stop',$instance)
}

function Send-TestTree([string]$Distro, [string]$User, [string]$Directory, [string]$Destination, [string[]]$Files) {
  $files = @($Files | Where-Object { $_ -match '^[a-zA-Z0-9./_-]+$' -and
    $_ -notmatch '(^|/)\.\.(/|$)|^/' -and (Test-Path -LiteralPath (Join-Path $Directory $_) -PathType Leaf) } |
    Sort-Object -Unique)
  if (-not $files.Count) { throw "No files available to stage from $Directory." }
  $list = Join-Path $reportDirectory 'transfer-files.txt'
  $archive = Join-Path $reportDirectory 'transfer.tar'
  [IO.File]::WriteAllLines($list, [string[]]$files, [Text.UTF8Encoding]::new($false))
  try {
    Invoke-CroWSLNative tar.exe @('-cf',$archive,'-C',$Directory,'-T',$list)
    Invoke-CroWSLLinux $Distro $User @('mkdir','-p','-m','700',$Destination)
    Copy-CroWSLWslBytes -Distro $Distro -User $User -Path $archive -Arguments @('tar','-xf','-','-C',$Destination)
  } finally {
    foreach ($file in $list,$archive) {
      if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file }
    }
  }
}

function Invoke-SourceTests {
  $sourceRoot = $Source
  if (-not $sourceRoot -and $package) { $sourceRoot = $package.SourceDirectory }
  if (-not $sourceRoot) { $sourceRoot = $settings.SourceDirectory }
  if (-not $sourceRoot -and $Stage -eq 'source' -and -not $package) { $sourceRoot = $root }
  if (-not $sourceRoot -or -not (Test-Path -LiteralPath (Join-Path $sourceRoot 'tests/run.sh') -PathType Leaf)) {
    if ($Stage -eq 'source') { throw 'Select matching test source with -Source.' }
    $report.steps += [pscustomobject]@{ name='Source tests'; status='NOT RUN'; detail='Matching source is unavailable.' }
    Write-Host 'NOT RUN  Source tests (matching source is unavailable)'
    return
  }
  $sourceInfo = Get-CroWSLTestPackage -Path $sourceRoot
  if ($package -and $sourceInfo.Fingerprint -ne $package.Fingerprint) {
    if ($Stage -eq 'source' -or $Source) { throw 'The selected source does not match the candidate runtime fingerprint.' }
    $report.steps += [pscustomobject]@{ name='Source tests'; status='NOT RUN'; detail='Configured source differs from the candidate.' }
    Write-Host 'NOT RUN  Source tests (configured source differs from the candidate)'
    return
  }
  $report.source = $sourceInfo
  Invoke-Step 'Source tests' {
    if (Test-Path -LiteralPath (Join-Path $sourceInfo.Path '.git')) {
      $files = @(Invoke-CroWSLNative git.exe @('-C',$sourceInfo.Path,'ls-files'))
      $report.source | Add-Member -NotePropertyName Commit -NotePropertyValue (
        Invoke-CroWSLNative git.exe @('-C',$sourceInfo.Path,'rev-parse','HEAD') | Out-String).Trim()
    } else {
      $files = @(Get-Content -LiteralPath (Join-Path $sourceInfo.Path 'install-manifest.txt'), (Join-Path $sourceInfo.Path 'tests/package-manifest.txt'))
      $files += 'Install-CroWSL.ps1','SHA256SUMS','TEST-SHA256SUMS'
    }
    $sourceDistro = if ($requestedDistro) { $requestedDistro }
      else { New-TestDistro 'source' $settings.UbuntuImage $settings.UbuntuImageSha256 }
    $sourceUser = $settings.UbuntuUser
    if (-not $sourceUser) {
      $sourceUser = (Invoke-CroWSLNative wsl.exe @('-d',$sourceDistro,'--cd','/','--exec','id','-un') | Out-String).Trim()
    }
    if (-not $sourceUser -or $sourceUser -eq 'root') { throw 'Source tests require a non-root Linux user.' }
    Send-TestTree $sourceDistro $sourceUser $sourceInfo.Path $staging $files
    Invoke-CroWSLLinux $sourceDistro $sourceUser @('env','PYTHONDONTWRITEBYTECODE=1','bash',"$staging/tests/run.sh")
  }
}

function Add-ImageCache([string]$Distro, [string]$User, [string]$Image) {
  Invoke-Acceptance $Distro $User @('runtime') | Out-Host
  $reference = (Invoke-Acceptance $Distro $User @('cache-image',$Image) | Out-String).Trim()
  if ($reference -notmatch '^[-a-z0-9./:]+@sha256:([a-f0-9]{64})$') { throw 'Invalid pinned upstream image reference.' }
  $digest = $Matches[1]
  $architecture = (Invoke-CroWSLLinux $Distro $User @('uname','-m') | Out-String).Trim()
  if ($architecture -notmatch '^[a-z0-9_]+$') { throw 'Invalid WSL architecture.' }
  $podmanVersion = (Invoke-CroWSLLinux $Distro $User @('podman','version','--format','{{.Client.Version}}') | Out-String).Trim()
  $store = (Invoke-CroWSLLinux $Distro $User @('podman','info','--format','{{.Store.GraphDriverName}}|{{.Store.GraphRoot}}') | Out-String).Trim().Split('|')
  if ($store.Count -ne 2 -or $store[0] -notmatch '^[a-z0-9_-]+$' -or
      $store[1] -notmatch "^/home/$([regex]::Escape($User))/.+/storage$") {
    throw 'Podman returned an unsafe or unsupported rootless storage location.'
  }
  $uid = (Invoke-CroWSLLinux $Distro $User @('id','-u') | Out-String).Trim()
  $gid = (Invoke-CroWSLLinux $Distro $User @('id','-g') | Out-String).Trim()
  $subuid = (Invoke-CroWSLLinux $Distro $User @('bash','-lc',"grep -F '${User}:' /etc/subuid | head -n 1") | Out-String).Trim()
  $subgid = (Invoke-CroWSLLinux $Distro $User @('bash','-lc',"grep -F '${User}:' /etc/subgid | head -n 1") | Out-String).Trim()
  foreach ($value in @($podmanVersion,$uid,$gid,$subuid,$subgid)) {
    if (-not $value -or $value -notmatch '^[a-zA-Z0-9_.:-]+$') { throw 'Invalid Podman cache compatibility value.' }
  }
  $compatibility = "$architecture|$podmanVersion|$($store[0])|$uid|$gid|$subuid|$subgid"
  $compatibilityBytes = [Text.Encoding]::UTF8.GetBytes($compatibility)
  $compatibilityHash = ([BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($compatibilityBytes))).Replace('-','').ToLowerInvariant().Substring(0,16)
  [void][IO.Directory]::CreateDirectory($settings.ImageCacheDirectory)
  $archive = Join-Path $settings.ImageCacheDirectory "$digest-$architecture-$compatibilityHash.storage.tar.gz"
  $metadataPath = "$archive.json"
  $cacheHit = (Test-Path -LiteralPath $archive -PathType Leaf) -and (Test-Path -LiteralPath $metadataPath -PathType Leaf)
  if ($cacheHit) {
    $metadata = Get-Content -LiteralPath $metadataPath -Raw | ConvertFrom-Json
    $actualHash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($metadata.reference -cne $reference -or $metadata.architecture -cne $architecture -or
        $metadata.compatibility -cne $compatibility -or $metadata.sha256 -cne $actualHash) {
      throw 'The Paperclip image cache metadata or archive checksum is invalid.'
    }
    Invoke-CroWSLLinux $Distro $User @('podman','system','reset','--force') | Out-Host
    Invoke-CroWSLLinux $Distro $User @('mkdir','-p','--',$store[1])
    Copy-CroWSLWslBytes -Distro $Distro -User $User -Path $archive -Arguments @('podman','unshare','tar','-C',$store[1],'-xzf','-')
  } else {
    Write-Host 'Image cache miss. Downloading the pinned upstream image.'
    Invoke-CroWSLLinux $Distro $User @('podman','pull',$reference)
    Invoke-CroWSLLinux $Distro $User @('podman','image','exists',$reference)
    $partial = "$archive.$RunId.partial"
    $metadataPartial = "$metadataPath.$RunId.partial"
    try {
      Copy-CroWSLWslBytes -Distro $Distro -User $User -Path $partial -FromLinux -Arguments @('podman','unshare','tar','-C',$store[1],'-czf','-','.')
      $archiveHash = (Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash.ToLowerInvariant()
      [ordered]@{
        schema = 1; reference = $reference; architecture = $architecture
        compatibility = $compatibility; graphDriver = $store[0]; sha256 = $archiveHash
      } | ConvertTo-Json | Set-Content -LiteralPath $metadataPartial -Encoding UTF8
      [IO.File]::Move($partial, $archive)
      [IO.File]::Move($metadataPartial, $metadataPath)
    } finally {
      if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial }
      if (Test-Path -LiteralPath $metadataPartial) { Remove-Item -LiteralPath $metadataPartial }
    }
  }
  Invoke-CroWSLLinux $Distro $User @('podman','image','inspect','--format','{{.Id}}',$reference)
}

function Publish-Template([string]$Distro, [string]$User, [string]$Image, [string]$Workspace) {
  $architecture = (Invoke-CroWSLLinux $Distro $User @('uname','-m') | Out-String).Trim()
  $osRelease = @(Invoke-CroWSLLinux $Distro $User @('cat','/etc/os-release'))
  $ubuntu = ($osRelease | Where-Object { $_ -match '^VERSION_ID=' }) -replace '^VERSION_ID="?|"$', ''
  $name = "crowsl-$($package.Version)-$Image-$RunId.tar"
  $path = Join-Path (Join-Path $settings.TemplatesDirectory 'crowsl') $name
  Invoke-CroWSLLinux $Distro $User @('rm','-f','--',$scriptPath)
  Export-CroWSLTestDistro $Distro $path
  $hash = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
  $restored = New-TestDistro "$Image-restore" $path $hash
  Stage-LinuxChecks $restored $User
  $default = (Invoke-CroWSLNative wsl.exe @('-d',$restored,'--cd','/','--exec','id','-un') | Out-String).Trim()
  if ($default -cne $User) { throw 'Restored template has the wrong default Linux user.' }
  Test-Existing $restored $User $Image $Workspace
  [ordered]@{
    version=$package.Version; fingerprint=$package.Fingerprint; variant=$Image
    sha256=$hash; ubuntuVersion=$ubuntu; architecture=$architecture; linuxUser=$User; workspace=$Workspace
  } | ConvertTo-Json | Set-Content -LiteralPath "$path.json" -Encoding UTF8
  $report.templates += $path
}

function Assert-UbuntuSudo([string]$Distro, [string]$User) {
  try {
    Invoke-CroWSLLinux $Distro $User @('sudo','-n','-k','--','/usr/bin/true') 2>$null
    Invoke-CroWSLLinux $Distro $User @('sudo','-n','-k','-v') 2>$null
  } catch {
    throw (@(
      "First crow requires passwordless sudo for '$User' in the disposable Ubuntu WSL distribution."
      ''
      'Open the imported test copy and confirm the Linux username with whoami:'
      "  wsl.exe -d $Distro -u '$User'"
      'In its WSL shell, add the explicit sudoers rule and remove the test user from the password-bearing sudo group:'
      '  sudo visudo -f /etc/sudoers.d/crowsl-test'
      "  $User ALL=(ALL:ALL) NOPASSWD: ALL"
      "  sudo gpasswd -d $User sudo"
      'Save the rule and verify it works without cached credentials:'
      '  sudo -n -k -- /usr/bin/true'
      '  sudo -n -k -v'
      ''
      'Export this copy to a new test-only Ubuntu archive. Keep the original archive.'
      "Set ubuntuImage to the new archive in $($settings.ConfigPath)."
      'If ubuntuImageSha256 is set, update it for the new archive or clear it.'
    ) -join "`n")
  }
}

function Test-Provisioning {
  $user = $settings.UbuntuUser
  $distro = New-TestDistro 'provision' $settings.UbuntuImage $settings.UbuntuImageSha256
  Invoke-Step 'Check base Ubuntu WSL distribution' {
    $default = (Invoke-CroWSLNative wsl.exe @('-d',$distro,'--cd','/','--exec','id','-un') | Out-String).Trim()
    if ($default -cne $user -or $default -eq 'root') { throw 'The base Ubuntu image must already use the configured non-root default user.' }
    if ($Stage -ne 'provision') { Assert-UbuntuSudo $distro $user }
  }
  Invoke-Step 'Windows provisioning and repeat installation' {
    Install-TestPackage $distro
    Stage-LinuxChecks $distro $user
    Invoke-Acceptance $distro $user @('provision',$user)
    $paths = @('sha256sum','/etc/wsl.conf','/opt/crowsl/.crowsl-install.json')
    $before = @(Invoke-CroWSLLinux $distro $user $paths)
    Install-TestPackage $distro
    $after = @(Invoke-CroWSLLinux $distro $user $paths)
    if (($before -join '|') -cne ($after -join '|')) { throw 'Repeated installation changed provisioning state.' }
  }
  if ($Stage -eq 'provision') { return }
  $provisioned = Join-Path $reportDirectory 'provisioned.tar'
  try {
    Export-CroWSLTestDistro $distro $provisioned
    foreach ($image in $Variant | Select-Object -Unique) {
      Invoke-Step "First crow and credential-free checks for $image" {
        $clone = New-TestDistro $image $provisioned
        $workspace = Get-CroWSLWorkspace $settings.WorkspaceDirectory $clone
        Stage-LinuxChecks $clone $user
        $mode = 'cold'
        if ($Build -eq 'cached' -and $image -eq 'paperclip') {
          Add-ImageCache $clone $user $image
          $mode = 'cached'
        }
        Invoke-Acceptance $clone $user @('first',$image,$instance,$workspace,$mode)
        Test-Existing $clone $user $image $workspace
        if ($ExportTemplates) { Publish-Template $clone $user $image $workspace }
      }
    }
  } finally {
    if (Test-Path -LiteralPath $provisioned) { Remove-Item -LiteralPath $provisioned }
  }
}

function Test-Upgrade([string]$Distro, [string]$User) {
  $snapshot = "$staging/before-upgrade"
  Invoke-Step 'Prepare running and stopped upgrade fixtures' {
    Invoke-Acceptance $Distro $User @('upgrade-prepare',$baseline.Variant,$instance,$snapshot)
  }
  Invoke-Step 'Install candidate files and verify preserved state' {
    # The Windows installer shuts down an existing WSL installation. Use the
    # documented Linux file installer to exercise the running-instance boundary.
    $files = @(Get-Content -LiteralPath (Join-Path $package.Path 'install-manifest.txt'))
    $destination = "$staging/candidate"
    Send-TestTree $Distro $User $package.Path $destination $files
    Invoke-CroWSLLinux $Distro $User @('sudo','bash',"$destination/crowsl",'install','--source',$destination)
    Invoke-Acceptance $Distro $User @('upgrade-files',$instance,$snapshot)
  }
  Invoke-Step 'Apply and repeat runtime upgrade' {
    Invoke-Acceptance $Distro $User @('upgrade',$instance,$snapshot)
  }
}

function Resume-Login {
  $login = $report.login
  if ($login.distro -notmatch "^crowsl-test-$RunId-login-(pi|pi-web|paperclip)$" -or
      $login.distro -notin @($report.distributions) -or $login.distro -notin @(Get-CroWSLRegisteredDistros)) {
    throw 'The private login distro for this run is unavailable.'
  }
  Stage-LinuxChecks $login.distro $login.user
  Invoke-Step 'Verify local login and model selection' {
    Invoke-Acceptance $login.distro $login.user @('login',$login.instance)
  }
  if ($LiveProvider -or ($menu -and (Read-CroWSLTestConfirmation 'Send a live request to the selected model provider?'))) {
    Invoke-Step 'Live provider check' {
      if ($login.variant -eq 'pi') {
        Invoke-Acceptance $login.distro $login.user @('live',$login.variant,$login.instance)
      } else {
        $step.status = 'NOT RUN'
        $step.detail = 'Follow the browser-image acceptance procedure for interactive streaming, cancellation and Pi-local execution.'
      }
    }
  } else {
    $report.steps += [pscustomobject]@{ name='Live provider check'; status='NOT RUN'; detail='Live request was not selected.' }
    Write-Host 'NOT RUN  Live provider check (live request was not selected)'
  }
  $report.status = 'RUNNING'
}

Save-Report
Write-Host ''
Write-Host "Running: $stageLabel"
Write-Host "  Run ID: $RunId"
try {
  if ($Stage -in 'source','full') { Invoke-SourceTests }
  if ($Stage -in 'provision','first','full') { Test-Provisioning }
  if ($Stage -in 'existing','login','upgrade') {
    $user = $baseline.LinuxUser
    $workspace = Get-TemplateWorkspace $baseline
    $distro = if ($requestedDistro) { $requestedDistro }
      else { New-TestDistro "$Stage-$($baseline.Variant)" $baseline.ImagePath $baseline.Sha256 }
    Stage-LinuxChecks $distro $user
    Invoke-Acceptance $distro $user @('assert-workspace',$workspace)
    $installed = (Invoke-CroWSLLinux $distro $user @('cat','/opt/crowsl/VERSION') | Out-String).Trim()
    if ($installed -ne $baseline.Version) { throw 'Installed version does not match the selected baseline metadata.' }
    switch ($Stage) {
      existing {
        Invoke-Step "Existing setup for $($baseline.Variant)" { Test-Existing $distro $user $baseline.Variant $workspace }
      }
      upgrade {
        $marker = Join-Path $workspace 'crowsl-acceptance.txt'
        if (Test-Path -LiteralPath $marker) { throw "Upgrade workspace marker already exists at $marker." }
        try { Test-Upgrade $distro $user }
        finally {
          if ((Test-Path -LiteralPath $marker -PathType Leaf) -and (Get-Content -LiteralPath $marker -Raw).Trim() -ceq 'upgrade fixture') {
            Remove-Item -LiteralPath $marker
          }
        }
      }
      login {
        Invoke-Step 'Apply selected provider profile' {
          Invoke-CroWSLLinux $distro $user @('crowsl','--non-interactive','--yes','network','set',$instance,'--profile',$Profile)
        }
        $report.login = [pscustomobject]@{ distro=$distro; user=$user; instance=$instance; variant=$baseline.Variant; version=$baseline.Version }
        $report.status = 'WAITING FOR LOGIN'
        Save-Report
        Write-Host ''
        Write-Host 'Open the Pi shell, use /login to sign in, and select a model with /model.'
        Write-Host 'Exit the Pi shell to return to PowerShell.'
        Write-Host "  wsl.exe -d $distro -u $user --exec crowsl shell $instance"
        if ($menu -and (Read-CroWSLTestConfirmation 'Open the Pi shell now?')) {
          Invoke-CroWSLLinux $distro $user @('crowsl','shell',$instance)
          if (Read-CroWSLTestConfirmation 'Check the completed sign-in now?') { Resume-Login }
        }
        if ($report.status -eq 'WAITING FOR LOGIN') {
          Write-Host ''
          Write-Host 'After signing in, resume from the tests folder:'
          Write-Host "  $rerun -Stage resume -RunId $RunId -AllowWsl"
        }
      }
    }
  }
  if ($Stage -eq 'resume') { Resume-Login }
  if ($report.status -eq 'RUNNING') {
    $report.status = if ($report.steps.status -contains 'NOT RUN' -or $report.steps.status -contains 'BLOCKED') { 'PARTIAL' } else { 'PASS' }
  }
  if ($Cleanup -and $report.status -in 'PASS','PARTIAL' -and -not $report.login) {
    Invoke-Step 'Unregister distros imported by this run' {
      Remove-OwnedTestDistros
    }
  }
} catch {
  $failure = $_
  if ($report.status -ne 'WAITING FOR LOGIN') { $report.status = 'FAIL' }
  if ($report.status -eq 'FAIL' -and $owned.Count -and -not $report.login) {
    try {
      Invoke-Step 'Unregister distros after test failure' { Remove-OwnedTestDistros }
    } catch {
      Write-Warning "Could not unregister every disposable distro after the test failure. $($_.Exception.Message)"
    }
  }
  throw $failure
} finally {
  Save-Report
  Write-Host ''
  Write-Host "$($report.status)  $stageLabel"
  Write-Host "  Report: $(Join-Path $reportDirectory 'run.json')"
}
