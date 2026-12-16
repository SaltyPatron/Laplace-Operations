#Requires -Version 7
[CmdletBinding()]
param([string]$Root=$env:LAPLACE_DATA, [switch]$Offline)
$ErrorActionPreference='Stop'
if (!$Root) {throw 'Specify -Root or LAPLACE_DATA.'}
$parameters=@('--root',$Root)
if ($Offline) {$parameters+='--offline'}
& python (Join-Path $PSScriptRoot 'alpoge.py') @parameters
if ($LASTEXITCODE) {throw 'November acquisition or verification failed'}
