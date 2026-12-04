# CI only. Actual owner main/scripts; adapters reach only disposable TLS/PG and local bare Git.
param([string]$Kit,[string]$TestAction,[string]$TestRoot,[string]$TestRepository,[string]$TestRemote,
      [string]$TestWorkDirectory,[string]$TestOrigin,[string]$TestSha,[string]$TestNetwork,[string]$TestCa,[switch]$Paused,[switch]$Confirm)
$ErrorActionPreference='Stop'
$env:LOCALAPPDATA=Join-Path $TestRoot 'local-app-data'
. (Join-Path $Kit 'owner-tools/Invoke-OwnerRelease.ps1') -LibraryOnly
$realDocker=(Get-Command docker -CommandType Application | Select-Object -First 1).Source
function docker {
    $values=@($args)
    if ($values[0] -eq 'run' -and $values -contains 'server.managed_pg' -and $values -notcontains '--network') {
        $values=@('run','--network',$TestNetwork)+@($values | Select-Object -Skip 1)
    }
    if ($values -contains '-i') { $input | & $realDocker @values } else { & $realDocker @values }
}
function Assert-ReleaseRemote($Repo) {
    $value=(Invoke-ReleaseGit $Repo @('remote','get-url','origin')).Text.Trim()
    if ($value -cne $TestRemote -or -not $value.StartsWith($TestRoot+[IO.Path]::DirectorySeparatorChar)) { throw 'Synthetic local remote required' }
}
function Get-ReleaseHealth($Address) {
    if ($Address -cne $TestOrigin -or -not $Address.StartsWith('https://127.0.0.1:')) { throw 'Disposable localhost HTTPS required' }
    $code='import json,ssl,sys,urllib.request; print(urllib.request.urlopen(sys.argv[1]+"/api/health",context=ssl.create_default_context(cafile=sys.argv[2]),timeout=15).read().decode())'
    $result=Invoke-ReleaseNative 'python' @('-c',$code,$Address,$TestCa)
    $health=$result.Text | ConvertFrom-Json
    if ($health.status -ne 'ok' -or $health.backend -ne 'postgresql') { throw 'Actual synthetic health refused' }
    $health
}
function Invoke-ReleaseOwnerTool($Tool,[string[]]$Arguments) {
    # Linux bind mount modes differ from Docker Desktop. Only synthetic proof files
    # beneath a private 0700 parent are made readable by container UID 10001.
    for ($i=0;$i -lt $Arguments.Count-1;$i++) {
        if ($Arguments[$i] -in @('-Source','-Backup') -and (Test-Path -LiteralPath $Arguments[$i+1] -PathType Leaf)) {
            & chmod 644 -- $Arguments[$i+1]
            if ($LASTEXITCODE -ne 0) { throw 'Synthetic bind input setup failed' }
        }
    }
    $operation=if($Tool -eq 'Test-ManagedPostgresBackup.ps1'){'restore'}else{$Arguments[1]}
    [IO.File]::AppendAllText((Join-Path $TestRoot 'operations.txt'),$operation+[Environment]::NewLine)
    # PS scripts need named hashtable splatting; production passes these exact
    # pairs to a separate powershell.exe -File process.
    if ($Arguments.Count % 2 -ne 0) { throw 'Synthetic named-argument adapter requires pairs' }
    $bindings=@{}
    for ($i=0;$i -lt $Arguments.Count;$i+=2) {
        $key=$Arguments[$i].TrimStart('-')
        if ($key -notin @('Operation','Role','EnvFile','Source','OutputDirectory','Image','Backup') -or $bindings.ContainsKey($key)) { throw 'Unknown synthetic tool binding' }
        $bindings[$key]=$Arguments[$i+1]
    }
    $captured=New-Object 'System.Collections.Generic.List[string]'
    try { & (Join-Path $Kit ('owner-tools/'+$Tool)) @bindings 2>&1 | ForEach-Object { $captured.Add($_.ToString()) } }
    catch {
        Write-Host ('SYNTHETIC_TOOL_REFUSED: '+$Tool+'; type='+$_.Exception.GetBaseException().GetType().Name+'; line='+$_.InvocationInfo.ScriptLineNumber)
        $reason='NATIVE_FAILED'
        $safeInput=$_.Exception.Message+[Environment]::NewLine+($captured -join [Environment]::NewLine)
        if ($safeInput -match 'PG_SITE_[A-Z_]+|PG_BACKUP_NOT_CURRENT') {
            $reason=$Matches[0]
            if ($safeInput -match 'stage=([a-zA-Z0-9_.-]+)') { $reason+='; stage='+$Matches[1] }
            if ($safeInput -match 'sqlstate=([A-Z0-9]{5}|none)') { $reason+='; sqlstate='+$Matches[1] }
        }
        Fail-Release $reason
    }
}
$Action=$TestAction;$SourceDirectory=Join-Path $Kit 'app-source';$ExpectedSha=''
$ExpectedProductionSha='1f484d0a89d93d71f02134008dada42f7197207f'
$Repository=$TestRepository;$Origin=$TestOrigin;$BackupEnv=Join-Path $TestRoot 'backup.env';$AdminEnv=Join-Path $TestRoot 'admin.env'
$WorkDirectory=$TestWorkDirectory;$WritesPaused=$Paused;$ConfirmDeployment=$Confirm
Invoke-OwnerReleaseMain
