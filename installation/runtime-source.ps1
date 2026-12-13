#Requires -Version 7
# The same product checkout supplies setup, provisioning and live readback.
function Get-LaplaceRuntimeRepository {
    if ($IsWindows) { . "$PSScriptRoot/../laplace.env.ps1" }
    if ($env:LAPLACE_MONOREPO) { return $env:LAPLACE_MONOREPO }
    if ($env:LAPLACE_SRC) { return Join-Path $env:LAPLACE_SRC 'Laplace' }
    return [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../../Laplace'))
}

function Get-LaplaceRuntimeSource {
    param(
        [Parameter(Mandatory)]
        [ValidateSet('application-runtime.py','database-sync.py','database-role.py')]
        [string]$Name,
        [string]$Repository
    )
    if (-not $PSBoundParameters.ContainsKey('Repository')) {
        $Repository = Get-LaplaceRuntimeRepository
    }
    if (-not [IO.Path]::IsPathFullyQualified($Repository)) { throw 'The Laplace checkout must be an absolute path.' }
    $file = [IO.Path]::GetFullPath((Join-Path $Repository "deploy/linux/runtime/$Name"))
    if (-not [IO.File]::Exists($file)) { throw "Missing product runtime source $file" }
    return $file
}
