# For the build machines: what became of the virtual controller.
Get-CimInstance Win32_OperatingSystem | Select-Object -ExpandProperty Caption
Get-ChildItem "$env:SystemRoot\INF\xusb*.inf", "$env:SystemRoot\System32\drivers\xusb*.sys", "$env:SystemRoot\System32\DriverStore\FileRepository\xusb*" -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName }
Get-CimInstance Win32_PnPEntity | Where-Object { $_.ConfigManagerErrorCode -ne 0 -or $_.PNPDeviceID -match 'VID_045E|IG_' -or $_.Name -match 'ViGEm|Virtual Gamepad|Xbox' } |
  ForEach-Object { '{0} | {1} | problem {2} | {3}' -f $_.Name, $_.PNPDeviceID, $_.ConfigManagerErrorCode, $_.Service }
