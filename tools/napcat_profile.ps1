# napcat_profile.ps1 - one place that knows how this machine starts NapCat.
#
# Why: the watchdog, the console and qqbot_control each hard-coded "F:\NapCat.Shell +
# launcher-user.bat", while the launcher that actually works on this machine is
# F:\bootmain\napcat.bat (its own portable QQ + its own NapCat home). Whenever the two
# disagreed, the watchdog injected NapCat into an already-running QQ, never got a
# listener on 3001, and the user had to start NapCat by hand outside the console.
#
# Profiles live in tools\napcat_profiles.json so there is exactly one definition per
# launcher layout; every script resolves paths through here.
#
# NOTE: no [CmdletBinding()] and no param() block, so dot-sourcing this from scripts
# that have their own parameters cannot disturb their binding.
# Stored as UTF-8 WITH BOM (PowerShell 5.1 misreads BOM-less files as ANSI).

$script:NapcatProfileFile = Join-Path $PSScriptRoot "napcat_profiles.json"

function Get-NapcatProfileFile {
    return $script:NapcatProfileFile
}

function Get-NapcatProfile {
    <#
      Returns the effective profile. Missing fields are filled in from "shell" (the
      built-in legacy layout) so a half-written profile in the JSON cannot break
      startup silently.
    #>
    param([string]$Name = "bootmain")
    if ([string]::IsNullOrWhiteSpace($Name)) { $Name = "bootmain" }

    $file = Get-NapcatProfileFile
    if (-not (Test-Path -LiteralPath $file)) { return $null }
    $raw = $null
    try { $raw = Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json } catch { return $null }
    if ($null -eq $raw) { return $null }

    $profiles = $raw.PSObject.Properties["profiles"]
    if ($null -eq $profiles) { return $null }
    $entry = $profiles.Value.PSObject.Properties[$Name]
    if ($null -eq $entry) { return $null }
    $entry = $entry.Value

    $defaults = if ($Name -ne "shell") { $profiles.Value.PSObject.Properties["shell"] } else { $null }
    $fallback = if ($defaults) { $defaults.Value } else { $entry }

    function Get-Field {
        param($Object, $Fallback, [string]$Field)
        if ($null -ne $Object) {
            $property = $Object.PSObject.Properties[$Field]
            if ($null -ne $property -and -not [string]::IsNullOrWhiteSpace([string]$property.Value)) {
                return [string]$property.Value
            }
        }
        if ($null -ne $Fallback) {
            $property = $Fallback.PSObject.Properties[$Field]
            if ($null -ne $property) { return [string]$property.Value }
        }
        return ""
    }

    $label = Get-Field $entry $fallback "label"
    if (-not $label) { $label = $Name }

    $launcher = Get-Field $entry $fallback "launcher"
    $launcherDir = Get-Field $entry $fallback "launcherDir"
    if (-not $launcherDir -and $launcher) { $launcherDir = Split-Path -Parent $launcher }
    $configRoot = Get-Field $entry $fallback "configRoot"
    $qqExe = Get-Field $entry $fallback "qqExe"

    return [pscustomobject]@{
        RequiresElevation = ((Get-Field $entry $null "requiresElevation") -eq "True")
        Name         = $Name
        Label        = $label
        Launcher     = $launcher
        LauncherDir  = $launcherDir
        ConfigRoot   = $configRoot
        QqExe        = $qqExe
        ConfigDir    = if ($configRoot) { Join-Path $configRoot "config" } else { "" }
        QrPath       = if ($configRoot) { Join-Path $configRoot "cache\qrcode.png" } else { "" }
        Exists       = [bool]($launcher -and (Test-Path -LiteralPath $launcher))
        ConfigExists = [bool]($configRoot -and (Test-Path -LiteralPath $configRoot))
    }
}

function Get-NapcatProfileNames {
    $file = Get-NapcatProfileFile
    if (-not (Test-Path -LiteralPath $file)) { return @() }
    try {
        $raw = Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json
        return @($raw.profiles.PSObject.Properties | ForEach-Object { $_.Name })
    } catch {
        return @()
    }
}

function Resolve-NapcatQuickLoginAccount {
    <#
      Which QQ number to pass as "-q <number>". Order: explicit argument, the
      profile's webui.json autoLoginAccount, then the single account-specific config
      file in the profile's config dir (bootmain's webui.json has an empty
      autoLoginAccount, so that last fallback is what keeps its login scan-free).
    #>
    param($Profile, [string]$Explicit = "")
    if (-not [string]::IsNullOrWhiteSpace($Explicit)) { return $Explicit.Trim() }
    if ($null -eq $Profile -or [string]::IsNullOrWhiteSpace($Profile.ConfigDir)) { return "" }

    $webui = Join-Path $Profile.ConfigDir "webui.json"
    if (Test-Path -LiteralPath $webui) {
        try {
            $cfg = Get-Content -LiteralPath $webui -Raw -Encoding UTF8 | ConvertFrom-Json
            $property = $cfg.PSObject.Properties["autoLoginAccount"]
            if ($null -ne $property -and -not [string]::IsNullOrWhiteSpace([string]$property.Value)) {
                return ([string]$property.Value).Trim()
            }
        } catch { }
    }

    $configs = @(Get-ChildItem -LiteralPath $Profile.ConfigDir -Filter "napcat_*.json" -ErrorAction SilentlyContinue |
        Where-Object { $_.BaseName -match '^napcat_\d+$' })
    if ($configs.Count -eq 1) { return ($configs[0].BaseName -replace '^napcat_', '') }
    return ""
}

function Get-NapcatQqProcess {
    <#
      QQ processes belonging to one profile's install.

      QQ is single-instance per installation, so this answers both questions that
      matter: "would this QQ swallow a NapCat injection?" (before launching) and
      "which install is NapCat actually running in right now?" (for the report).
      Path is $null where the environment denies process paths; with no -ExePath the
      caller gets every QQ process.
    #>
    param([string]$ExePath = "")
    $result = @()
    $wanted = ""
    if (-not [string]::IsNullOrWhiteSpace($ExePath)) {
        try { $wanted = [System.IO.Path]::GetFullPath($ExePath) } catch { $wanted = "" }
    }
    try {
        foreach ($process in @(Get-Process -Name QQ -ErrorAction SilentlyContinue)) {
            $path = $null
            try { $path = $process.Path } catch { }
            $include = $true
            if ($wanted) {
                if (-not $path) {
                    $include = $false             # unknown ownership must not authorize termination
                } else {
                    try { $include = ([System.IO.Path]::GetFullPath($path) -eq $wanted) } catch { $include = $false }
                }
            }
            if ($include) {
                $result += [pscustomobject]@{ Id = $process.Id; Path = $path; StartTime = $process.StartTime }
            }
        }
    } catch { }
    return @($result)
}
