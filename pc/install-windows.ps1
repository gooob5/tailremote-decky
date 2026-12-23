# Installs the TailRemote Deck Helper on a Windows PC, beside the official TailRemote (https://tailremote.com).
# With it, the Steam Deck plugin can start and close this PC's Steam games and send controllers.
#
#   irm https://github.com/gooob5/tailremote-decky/releases/latest/download/install-windows.ps1 | iex
#
# In PowerShell, as your normal user; Windows asks once for permission, for the firewall and the controller
# driver. Run it again to update. To remove it, run this first:  $env:TAILREMOTE_HELPER = 'uninstall'
#
# $env:TAILREMOTE_DECKY_BASE  download address override (testing)
# $env:TAILREMOTE_HELPER      'uninstall', or 'no-admin' to skip the step that needs permission
& {
  $ErrorActionPreference = 'Stop'
  $ProgressPreference = 'SilentlyContinue'
  [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
  $base = if ($env:TAILREMOTE_DECKY_BASE) { $env:TAILREMOTE_DECKY_BASE } else { 'https://github.com/gooob5/tailremote-decky/releases/latest/download' }
  $dir = Join-Path $env:LOCALAPPDATA 'Programs\TailRemote Deck Helper'
  $exe = Join-Path $dir 'tailremote-deck-helper.exe'
  $log = Join-Path $dir 'helper.log'
  $run = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
  $name = 'TailRemote Deck Helper'
  function Say($t) { Write-Host "==> $t" -ForegroundColor Cyan }
  function Stop-Helper {
    Get-Process tailremote-deck-helper -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe } | ForEach-Object {
      Stop-Process -Id $_.Id -Force
      try { $_.WaitForExit(5000) | Out-Null } catch { }
    }
  }
  # Runs a script with administrator rights; Windows asks first.
  function Invoke-Admin([string]$script) {
    $enc = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($script))
    $ps = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
    $o = @{ FilePath = $ps; ArgumentList = "-NoProfile -ExecutionPolicy Bypass -EncodedCommand $enc"; Verb = 'RunAs'; WindowStyle = 'Hidden'; Wait = $true; PassThru = $true }
    try { return (Start-Process @o).ExitCode } catch { return -1 }
  }

  if ($env:TAILREMOTE_HELPER -eq 'uninstall') {
    Stop-Helper
    Remove-ItemProperty -Path $run -Name $name -ErrorAction SilentlyContinue
    foreach ($f in $exe, $log, "$log.old") { if (Test-Path $f) { Remove-Item $f -Force } }
    if ((Test-Path $dir) -and -not (Get-ChildItem $dir)) { Remove-Item $dir }
    if (Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue) {
      Invoke-Admin "Remove-NetFirewallRule -DisplayName '$name'" | Out-Null
    }
    Say 'Removed. The controller driver (ViGEmBus) stays, as other programs may use it: Settings > Apps removes it.'
    return
  }

  $arch = switch ($env:PROCESSOR_ARCHITEW6432, $env:PROCESSOR_ARCHITECTURE | Where-Object { $_ } | Select-Object -First 1) {
    'AMD64' { 'amd64' } 'ARM64' { 'arm64' } default { throw "There is no build for this PC ($_)." }
  }
  $file = "tailremote-deck-helper-windows-$arch.exe"
  $tmp = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid())
  New-Item -ItemType Directory $tmp | Out-Null
  try {
    Say 'Downloading the helper'
    Invoke-WebRequest -UseBasicParsing "$base/$file" -OutFile "$tmp\$file"
    Invoke-WebRequest -UseBasicParsing "$base/SHA256SUMS.txt" -OutFile "$tmp\SHA256SUMS.txt"
    $want = Get-Content "$tmp\SHA256SUMS.txt" | Where-Object { $_ -match "^([0-9a-f]{64}) [ *]$([regex]::Escape($file))$" } | ForEach-Object { $Matches[1] }
    if (-not $want -or (Get-FileHash "$tmp\$file" -Algorithm SHA256).Hash -ne $want) { throw 'The download is damaged; try again.' }
    Stop-Helper
    New-Item -ItemType Directory -Force $dir | Out-Null
    Copy-Item "$tmp\$file" $exe -Force
  } finally { Remove-Item $tmp -Recurse -Force }

  if ($env:TAILREMOTE_HELPER -ne 'no-admin') {
    $driver = [bool](Get-Service ViGEmBus -ErrorAction SilentlyContinue)
    $rule = Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue
    if (-not $driver -or -not $rule) {
      Say 'Windows asks for permission now, for two things:'
      if (-not $rule) { Write-Host '    - Firewall: the Deck may reach the helper, from your home network and Tailscale only' }
      if (-not $driver) { Write-Host '    - Controllers: the ViGEmBus driver by Nefarius, from its own release page (github.com/nefarius/ViGEmBus)' }
      # Everything the administrator part trusts is fetched and checked by itself, in a folder others can't write to.
      $admin = @'
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'; $rc = 0
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
if (__RULE__) {
  try {
    New-NetFirewallRule -DisplayName '__NAME__' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 7446 -Program '__EXE__' `
      -RemoteAddress LocalSubnet,100.64.0.0/10,fd7a:115c:a1e0::/48 | Out-Null
  } catch { $rc = $rc -bor 1 }
}
if (__DRIVER__) {
  $d = Join-Path $env:ProgramData ('tailremote-' + [Guid]::NewGuid())
  try {
    New-Item -ItemType Directory $d | Out-Null
    icacls $d /inheritance:r /grant '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' | Out-Null
    $f = Join-Path $d 'ViGEmBus.exe'
    Invoke-WebRequest -UseBasicParsing 'https://github.com/nefarius/ViGEmBus/releases/download/v1.22.0/ViGEmBus_1.22.0_x64_x86_arm64.exe' -OutFile $f
    if ((Get-FileHash $f -Algorithm SHA256).Hash -ne '89220A7865076B342892F98865F3499FB7C4CFD673159E89D352C360FD014C6A') { throw 'checksum' }
    if ((Get-AuthenticodeSignature $f).Status -ne 'Valid') { throw 'signature' }
    $p = Start-Process $f -ArgumentList '/exenoui /qn /norestart' -Wait -PassThru
    if ($p.ExitCode -eq 3010) { $rc = $rc -bor 4 } elseif ($p.ExitCode -ne 0) { throw "installer $($p.ExitCode)" }
  } catch { $rc = $rc -bor 2 } finally { if (Test-Path $d) { Remove-Item $d -Recurse -Force -ErrorAction SilentlyContinue } }
}
exit $rc
'@
      $admin = $admin.Replace('__RULE__', $(if ($rule) { '$false' } else { '$true' })).Replace('__DRIVER__', $(if ($driver) { '$false' } else { '$true' }))
      $admin = $admin.Replace('__NAME__', $name).Replace('__EXE__', $exe.Replace("'", "''"))
      $rc = Invoke-Admin $admin
      if ($rc -lt 0) { Write-Warning 'No permission given: the Deck may not reach this PC, and controllers will not work. Run this again to change that.' }
      else {
        if ($rc -band 1) { Write-Warning 'The firewall rule could not be made: the Deck may not reach the helper.' }
        if ($rc -band 2) { Write-Warning 'The controller driver could not be installed. Games start, but controllers will not work. Try its own installer: https://github.com/nefarius/ViGEmBus/releases' }
        if ($rc -band 4) { Write-Warning 'Restart Windows to finish the controller driver.' }
      }
    }
  }

  # The helper runs in your session, as Steam does, and starts when you sign in.
  $cmd = '"' + $exe + '" --log "' + $log + '"'
  if (-not (Test-Path $run)) { New-Item -Path $run -Force | Out-Null } # a new account has none yet
  New-ItemProperty -Path $run -Name $name -Value $cmd -PropertyType String -Force | Out-Null
  Start-Process -FilePath $exe -ArgumentList ('--log "' + $log + '"') -WorkingDirectory $dir
  Start-Sleep 2
  if (-not (Get-Process tailremote-deck-helper -ErrorAction SilentlyContinue)) { throw "The helper did not stay running. Its log: $log" }
  Say 'The helper is running, and starts when you sign in.'
  if (Test-Path $log) { Get-Content $log -Tail 1 }
  Say "Done. On the Deck: TailRemote's menu > Your PC > Look again."
}
