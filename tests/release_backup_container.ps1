# CI only: direct backup client to the disposable source PG container's network.
# All other args execute the actual owner scripts and real Docker/PG tools.
param([string]$SourceContainer,[string]$EnvFile,[string]$BackupOutput,[string]$RestoreOutput,[string]$Image,[switch]$VerifyOnly,[string]$VerifyReport,[string]$VerifyOutput)
$ErrorActionPreference='Stop'
$realDocker=(Get-Command docker -CommandType Application | Select-Object -First 1).Source
function docker {
    $values=@($args)
    if ($values[0] -eq 'run' -and $values -contains 'server.managed_pg' -and $values -contains '--name') {
        $values=@('run','--network',("container:"+$SourceContainer)) + @($values | Select-Object -Skip 1)
    }
    if ($values -contains '-i') { $input | & $realDocker @values }
    else { & $realDocker @values }
}
if ($VerifyOnly) {
    & (Join-Path $PSScriptRoot '../tools/Invoke-ManagedPostgres.ps1') -Operation verify -Role backup -EnvFile $EnvFile -Source $VerifyReport -OutputDirectory $VerifyOutput -Image $Image
    if ($LASTEXITCODE -ne 0) { throw 'Synthetic current-backup verification failed' }
    return
}
& (Join-Path $PSScriptRoot '../tools/Invoke-ManagedPostgres.ps1') -Operation backup -Role backup -EnvFile $EnvFile -OutputDirectory $BackupOutput -Image $Image
if ($LASTEXITCODE -ne 0) { throw 'Synthetic backup script failed' }
# Linux bind mounts retain host UID/mode, unlike Windows Docker file sharing.
# This is a synthetic file under an owner-only (0700) parent, mounted read-only.
if ($env:OS -ne 'Windows_NT') {
    & chmod 644 -- (Join-Path $BackupOutput 'backup.ksubackup')
    if ($LASTEXITCODE -ne 0) { throw 'Synthetic fixture input permission setup failed' }
}
& (Join-Path $PSScriptRoot '../tools/Test-ManagedPostgresBackup.ps1') -Backup (Join-Path $BackupOutput 'backup.ksubackup') -OutputDirectory $RestoreOutput -Image $Image
if ($LASTEXITCODE -ne 0) { throw 'Synthetic restore script failed' }
