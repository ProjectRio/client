# Turns a finished Windows build into the files players download.
#
#   package-windows.ps1 stage -Arch x64    copies what ships into Binary\x64
#   package-windows.ps1 pack  -Arch x64    makes the zip and the installer from Binary\x64
#
# They are separate because the ARM64 build is staged on the x64 machine that built it, and packed
# on an ARM64 one after the unit tests pass there.
param(
  [Parameter(Mandatory)][ValidateSet('stage', 'pack')][string]$Action,
  [Parameter(Mandatory)][ValidateSet('x64', 'arm64')][string]$Arch,
  # stage: the folder CMake put the programs in.
  [string]$Binaries = "build\release\$Arch\Binaries",
  # pack: the version the installer shows, and the start of both file names.
  [string]$Version,
  [string]$FileName
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
Set-Location "$PSScriptRoot\.."

$names = @{}
Get-Content Tools\package-names.env | Where-Object { $_ -match '^([A-Z_]+)=(.*)$' } |
  ForEach-Object { $names[$Matches[1]] = $Matches[2] }
# Installer.nsi takes everything from this folder.
$stage = "Binary\$Arch"

function Get-Machine([string]$path) {
  $bytes = [IO.File]::ReadAllBytes($path)
  $header = [BitConverter]::ToInt32($bytes, 0x3c)
  switch ([BitConverter]::ToUInt16($bytes, $header + 4)) {
    0x8664 { 'x64' }
    0xAA64 { 'arm64' }
    default { 'other' }
  }
}

if ($Action -eq 'stage') {
  if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
  # CMake makes Sys, Licenses and a few files as symlinks. robocopy copies what they point at.
  $source = (Resolve-Path $Binaries).Path
  robocopy $source $stage /E /XD "$source\Tests" /XF *.pdb *.lib *.exp *.ilk /NFL /NDL /NJH /NP
  if ($LASTEXITCODE -ge 8) { throw "robocopy failed ($LASTEXITCODE)" }

  # Players who don't have the Visual C++ runtime find this next to the program that won't start.
  # It has to be the runtime of the compiler used here, or a newer one. The x64 download also
  # installs the ARM64 runtime on an ARM64 PC.
  'Download and install this: https://aka.ms/vc14/vc_redist.x64.exe' |
    Set-Content -Encoding ascii "$stage\FIX-VCRUNTIME140-ERROR.txt"

  foreach ($file in $names.WINDOWS_EXE, 'DolphinTool.exe', 'Updater.exe', 'build_info.txt', 'qt.conf',
      'Qt6Core.dll', 'Qt6Gui.dll', 'Qt6Widgets.dll', 'QtPlugins\platforms\qwindows.dll',
      'Sys\GameSettings', 'Languages', 'Licenses', 'COPYING') {
    if (-not (Test-Path "$stage\$file")) { throw "$stage\$file is missing" }
    if ((Get-Item "$stage\$file").LinkType) { throw "$stage\$file is a link" }
  }
  # The updater reads this to see whether a player needs a newer runtime.
  if (-not (Select-String -Quiet '^VCToolsVersion=\d+\.\d+' "$stage\build_info.txt")) {
    throw 'build_info.txt has no Visual C++ runtime version'
  }
  $programs = Get-ChildItem -Recurse -File $stage -Include *.exe, *.dll
  foreach ($program in $programs) {
    $machine = Get-Machine $program.FullName
    if ($machine -ne $Arch) { throw "$($program.Name) is $machine, not $Arch" }
  }
  Write-Output "$($programs.Count) programs and libraries, all $Arch"

  # List of every file this build ships, relative and '/' separated. The updater compares it with
  # the next version's files to delete what that version no longer ships. Must be written last, and
  # before the zip and the installer are made so both include it.
  $root = (Resolve-Path $stage).Path
  $files = @(Get-ChildItem -Recurse -File $root |
    ForEach-Object { $_.FullName.Substring($root.Length + 1).Replace('\', '/') }) + 'install_manifest.txt'
  [IO.File]::WriteAllLines("$root\install_manifest.txt", $files)
  Write-Output "$($files.Count) files in $stage"
  exit 0
}

if (-not $Version -or -not $FileName) { throw 'pack needs -Version and -FileName' }
New-Item -ItemType Directory -Force artifact | Out-Null

Push-Location $stage
7z a -bso0 -bsp0 "..\..\artifact\$FileName.zip" .
if ($LASTEXITCODE -ne 0) { throw "7z failed ($LASTEXITCODE)" }
Pop-Location

# 2609b's installer still shows Data\license.txt, which Dolphin has since replaced with COPYING.
if (-not (Test-Path Data\license.txt)) { Copy-Item COPYING Data\license.txt }
$makensis = "${env:ProgramFiles(x86)}\NSIS\makensis.exe"
& $makensis /V2 "/DDOLPHIN_ARCH=$Arch" "/DPRODUCT_VERSION=$Version" Installer\Installer.nsi
if ($LASTEXITCODE -ne 0) { throw "makensis failed ($LASTEXITCODE)" }
# The installer names its own output, so take whatever it made.
$installers = @(Get-ChildItem Installer\*.exe)
if ($installers.Count -ne 1) { throw "Expected one installer, found $($installers.Count)" }
Move-Item $installers[0].FullName "artifact\$FileName.exe"
Get-ChildItem artifact | Format-Table Name, Length
