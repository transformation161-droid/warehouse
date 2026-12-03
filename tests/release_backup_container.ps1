# CI only: direct backup client to the disposable source PG container's network.
# All other args execute the actual owner scripts and real Docker/PG tools.
param([string]$SourceContainer,[string]$EnvFile,[string]$BackupOutput,[string]$RestoreOutput,[string]$Image)
$ErrorActionPreference='Stop'
$realDocker=(Get-Command docker -CommandType Application).Source
function docker {
    $values=@($args)
    if ($values[0] -eq 'run' -and $values -contains 'server.managed_pg' -and $values -contains '--name') {
        $values=@('run','--network',("container:"+$SourceContainer)) + @($values | Select-Object -Skip 1)
    }
    & $realDocker @values
}
& (Join-Path $PSScriptRoot '../tools/Invoke-ManagedPostgres.ps1') -Operation backup -Role backup -EnvFile $EnvFile -OutputDirectory $BackupOutput -Image $Image
if ($LASTEXITCODE -ne 0) { throw 'Synthetic backup script failed' }
& (Join-Path $PSScriptRoot '../tools/Test-ManagedPostgresBackup.ps1') -Backup (Join-Path $BackupOutput 'backup.ksubackup') -OutputDirectory $RestoreOutput -Image $Image
if ($LASTEXITCODE -ne 0) { throw 'Synthetic restore script failed' }
