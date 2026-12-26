param([string]$CommonPath = (Join-Path $PSScriptRoot '../../packaging/windows/scripts/Common-Redis.ps1'))

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0

if ($env:OS -cne 'Windows_NT') {
    Write-Host 'Windows path trust tests skipped on a non-Windows host.'
    return
}

. $CommonPath

function Assert-Throws {
    param(
        [Parameter(Mandatory = $true)][scriptblock]$Action,
        [Parameter(Mandatory = $true)][string]$Message
    )
    try {
        & $Action
    } catch {
        return
    }
    throw $Message
}

$stage = Join-Path $env:ProgramFiles "Redis-Unofficial-Trust-Test-$([Guid]::NewGuid().ToString('N'))"
$canary = Join-Path $env:ProgramFiles "Redis-Unofficial-Canary-$([Guid]::NewGuid().ToString('N'))"
$junction = $null
try {
    New-Item -ItemType Directory -Path $stage -ErrorAction Stop | Out-Null
    Set-RedisAdministrativeAcl -Path $stage
    $file = Join-Path $stage 'payload.txt'
    [IO.File]::WriteAllText($file, 'trusted', [Text.Encoding]::UTF8)
    & icacls.exe $stage /setowner '*S-1-5-32-544' /T /C /L | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Unable to prepare the trusted owner fixture.' }
    Assert-RedisTrustedTree -Path $stage
    Assert-NoReparsePoint -Path $stage -Recurse

    Set-RedisAdministrativeTreeAcl -Path $stage
    Assert-RedisTrustedTree -Path $stage
    if ([IO.File]::ReadAllText($file, [Text.Encoding]::UTF8) -cne 'trusted') {
        throw 'Administrative tree protection made the backup unreadable.'
    }

    & icacls.exe $file /grant '*S-1-5-19:RX' /L | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Unable to prepare the read-only service fixture.' }
    Assert-RedisTrustedTree -Path $stage

    & icacls.exe $file /grant '*S-1-5-32-545:M' /L | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Unable to prepare the untrusted ACL fixture.' }
    Assert-Throws -Action { Assert-RedisTrustedTree -Path $stage } `
        -Message 'An untrusted writable ACL was accepted.'

    New-Item -ItemType Directory -Path $canary -ErrorAction Stop | Out-Null
    $canaryFile = Join-Path $canary 'canary.txt'
    [IO.File]::WriteAllText($canaryFile, 'canary', [Text.Encoding]::UTF8)
    & icacls.exe $canary /grant '*S-1-5-32-545:(OI)(CI)RX' /L | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Unable to prepare the junction canary ACL fixture.' }
    $canarySddlBefore = (Get-Acl -LiteralPath $canary).Sddl
    $canaryFileSddlBefore = (Get-Acl -LiteralPath $canaryFile).Sddl

    $nestedDir = Join-Path $stage 'log'
    New-Item -ItemType Directory -Path $nestedDir -ErrorAction Stop | Out-Null
    $junction = Join-Path $nestedDir 'linked-canary'
    New-Item -ItemType Junction -Path $junction -Target $canary -ErrorAction Stop | Out-Null

    Assert-Throws -Action { Assert-NoReparsePoint -Path $stage -Recurse } `
        -Message 'A nested directory junction was accepted by Assert-NoReparsePoint -Recurse.'

    Assert-Throws -Action { Set-RedisAdministrativeTreeAcl -Path $stage } `
        -Message 'Administrative ACL updates must reject nested junctions.'
    $script:RedisPrefix = $stage
    Assert-Throws -Action { Set-RedisAccessControl } `
        -Message 'Installation ACL updates must reject nested junctions.'
    $canarySddlAfter = (Get-Acl -LiteralPath $canary).Sddl
    $canaryFileSddlAfter = (Get-Acl -LiteralPath $canaryFile).Sddl
    if ($canarySddlAfter -cne $canarySddlBefore -or $canaryFileSddlAfter -cne $canaryFileSddlBefore) {
        throw 'Recursive ACL operations altered the target of a directory junction.'
    }
} finally {
    if ($null -ne $junction -and [IO.Directory]::Exists($junction)) {
        [IO.Directory]::Delete($junction)
    }
    if ([IO.Directory]::Exists($stage)) {
        Remove-Item -LiteralPath $stage -Recurse -Force
    }
    if ([IO.Directory]::Exists($canary)) {
        Remove-Item -LiteralPath $canary -Recurse -Force
    }
}

Write-Host 'Windows path trust tests passed.'
