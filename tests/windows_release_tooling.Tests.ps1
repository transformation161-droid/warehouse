# Native Windows PowerShell 5/Git tests. Docker jobs are tested separately on Linux.
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot '../tools/Invoke-OwnerRelease.ps1') -LibraryOnly
$root=Join-Path ([IO.Path]::GetTempPath()) ('ksu release synthetic '+[Guid]::NewGuid().ToString('N'))
New-PrivateReleaseDirectory $root
$oldGlobal=$env:GIT_CONFIG_GLOBAL;$oldSystem=$env:GIT_CONFIG_NOSYSTEM
$checks=New-Object 'System.Collections.Generic.List[string]'
function Passed($Name) { $checks.Add($Name);Write-Host "PASS: $Name" }
function Assert($Value,$Message) { if (-not $Value) { throw $Message } }
function Refused($Call,$Code='') {
    $failed=$false
    try { & $Call } catch {
        if ($Code -and $_.Exception.Message -notmatch $Code) { throw }
        $failed=$true
    }
    Assert $failed 'Unsafe operation was accepted'
}
function GitText($Repo,[string[]]$Arguments) { (Invoke-ReleaseGit $Repo $Arguments).Text.Trim() }
function WriteUtf8($Path,$Value) { [IO.File]::WriteAllText($Path,$Value,(New-Object Text.UTF8Encoding($false))) }
function SourceFixture($Directory,$Sha,$Text) {
    New-Item -ItemType Directory -Path $Directory | Out-Null
    WriteUtf8 (Join-Path $Directory 'amvera.yml') "DEMO: same-config\n"
    WriteUtf8 (Join-Path $Directory 'text.txt') $Text
    [IO.File]::WriteAllBytes((Join-Path $Directory 'binary.dat'),[byte[]](0,13,10,255,1,13,10,2))
    $files=@{}
    foreach ($file in Get-ChildItem -File $Directory) { $files[$file.Name]=(Get-FileHash -Algorithm SHA256 $file.FullName).Hash.ToLowerInvariant() }
    WriteUtf8 (Join-Path $Directory 'release-manifest.json') (@{format='ksu-source-delivery-v1';source_sha=$Sha;profile='postgresql';files=$files} | ConvertTo-Json -Depth 4)
}
function BackupFixture($File) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $File) | Out-Null
    $tables=@{};foreach ($table in $ReleaseTables) { $tables[$table]=@{count=0;sha256=('0'*64)} }
    $dump=[Text.Encoding]::UTF8.GetBytes('DEMO synthetic gate fixture, NOT a PG restore test')
    $hash=[Security.Cryptography.SHA256]::Create()
    try { $dumpHash=([BitConverter]::ToString($hash.ComputeHash($dump))).Replace('-','').ToLowerInvariant() } finally { $hash.Dispose() }
    $manifest=@{format='ksu-pg-backup-v1';schema_version=4;sessions_revoked=$true;tables=$tables;dump_sha256=$dumpHash}
    # .NET Framework NoCompression can still use DEFLATE. Match the actual Python
    # producer's ZIP_STORED format, without changing production validation.
    $manifestPath=$File+'.manifest.json';WriteUtf8 $manifestPath ($manifest | ConvertTo-Json -Depth 5)
    $code="import sys,zipfile; z=zipfile.ZipFile(sys.argv[1],'w',compression=zipfile.ZIP_STORED); z.writestr('database.dump',sys.argv[3].encode('utf-8')); z.write(sys.argv[2],'manifest.json'); z.close()"
    Invoke-ReleaseNative 'python' @('-c',$code,$File,$manifestPath,'DEMO synthetic gate fixture, NOT a PG restore test') | Out-Null
}
function ProofFixture($State,$Output) {
    New-Item -ItemType Directory -Force -Path $Output | Out-Null
    $package=Get-ReleaseBackupPackage $State.backupPath
    WriteUtf8 (Join-Path $Output 'restore.json') (@{verified=$true;sessions_revoked=$true;package_sha256=$package.Hash;tables=$package.Manifest.tables} | ConvertTo-Json -Depth 6)
}
try {
    $env:GIT_CONFIG_GLOBAL=Join-Path $root 'global.gitconfig';$env:GIT_CONFIG_NOSYSTEM='1'
    WriteUtf8 $env:GIT_CONFIG_GLOBAL "[core]`n autocrlf = true`n eol = crlf`n"
    $globalHash=(Get-FileHash $env:GIT_CONFIG_GLOBAL).Hash
    $repo=Join-Path $root 'repository';$remote=Join-Path $root 'remote.git'
    Invoke-ReleaseNative git @('init','--initial-branch=master',$repo) | Out-Null
    Invoke-ReleaseNative git @('init','--bare','--initial-branch=master',$remote) | Out-Null
    Set-ReleaseAuthor $repo
    Assert ((GitText $repo @('config','--local','user.name')) -ceq 'Andrey Kiyanov') 'Default name not local'
    Assert ((GitText $repo @('config','--local','user.email')) -ceq 'kiyanish@users.noreply.github.com') 'Default email not local'
    Passed 'native_windows_missing_author_configured_locally'
    Invoke-ReleaseGit $repo @('config','--local','user.name','DEMO Existing Author') | Out-Null
    Invoke-ReleaseGit $repo @('config','--local','user.email','demo-existing@example.invalid') | Out-Null
    $localConfig=Join-Path $repo '.git/config';$configHash=(Get-FileHash $localConfig).Hash
    Set-ReleaseAuthor $repo
    Assert ((Get-FileHash $localConfig).Hash -ceq $configHash) 'Existing valid identity overwritten'
    Assert ((Get-FileHash $env:GIT_CONFIG_GLOBAL).Hash -ceq $globalHash) 'Global Git config changed'
    Passed 'native_windows_existing_author_and_global_config_preserved'

    $a='a'*40;$b='b'*40
    $before=Join-Path $root 'before-input';SourceFixture $before $a "DEMO LF`nsecond`n"
    Get-ChildItem -Force $before | Copy-Item -Destination $repo -Recurse
    Invoke-ReleaseGit $repo @('add','--all','--','.') | Out-Null
    Invoke-ReleaseGit $repo @('commit','-m','DEMO previous release') | Out-Null
    $base=GitText $repo @('rev-parse','HEAD')
    Invoke-ReleaseGit $repo @('remote','add','origin',$remote) | Out-Null
    Invoke-ReleaseGit $repo @('push','origin','HEAD:master') | Out-Null
    Invoke-ReleaseGit $repo @('fetch','origin') | Out-Null
    $work=Join-Path $root 'work';New-PrivateReleaseDirectory $work
    $source=Join-Path $work 'source';SourceFixture $source $b "DEMO new LF`nand intentional CRLF`r`n"
    $envFile=Join-Path $root 'synthetic.env';WriteUtf8 $envFile 'KSU_PG_BACKUP_DSN=SYNTHETIC_ONLY'
    $s=New-ReleaseState $b $base $a 'off' $repo 'https://synthetic.invalid' $envFile
    Export-ReleaseTree $repo $base (Join-Path $work 'before') $a
    # Fail an actual native Git commit, then repair only the hook.
    $hook=Join-Path $repo '.git/hooks/pre-commit';WriteUtf8 $hook "#!/bin/sh`necho hit > ../hook-fired.txt`necho SECRET_SENTINEL >&2`nexit 1`n"
    Refused { Prepare-ReleaseDelivery $work $s } 'NATIVE_FAILED'
    Assert (Test-Path (Join-Path $work 'hook-fired.txt')) 'Git hook was not actually executed'
    Remove-Item -LiteralPath $hook
    Prepare-ReleaseDelivery $work $s
    Test-ReleaseSource (Join-Path $work ('commit-'+$s.commit)) $b | Out-Null
    Assert ((GitText (Join-Path $work 'delivery') @('show','HEAD:text.txt')) -match 'DEMO new LF') 'Prepared file missing'
    Assert ((Invoke-ReleaseNative git @('-C',$repo,'config','--get','core.autocrlf')).Text.Trim() -ceq 'true') 'Global autocrlf was altered'
    Passed 'native_windows_autocrlf_true_archives_and_stages_exact_lf_crlf_binary_bytes'
    Passed 'native_windows_real_commit_failure_recovered_without_reset'
    $commit=$s.commit
    $s=Read-ReleaseState $work
    Prepare-ReleaseDelivery $work $s
    Assert ($s.commit -ceq $commit) 'Resume created a second commit'
    Assert ((Get-FileHash $env:GIT_CONFIG_GLOBAL).Hash -ceq $globalHash) 'Global config changed during resume'
    Passed 'native_windows_process_state_reload_reuses_prepared_commit'
    $preferences=Join-Path $root 'preferences.json';WriteUtf8 $preferences (@{backupEnv=$envFile} | ConvertTo-Json)
    Assert ((Get-ReleaseEnv '' '' $preferences) -ceq $envFile) 'Backup env hint not reused'
    Assert (-not (Get-Content -Raw (Join-Path $work 'release-state.json')).Contains('SYNTHETIC_ONLY')) 'DSN value persisted in release state'
    Passed 'previous_backup_env_path_reused_without_persisting_or_printing_secret'

    $script:dumpCalls=0;$script:restoreCalls=0;$script:verifyCalls=0;$script:failCurrent=$false;$script:failRestore=$true
    # Fault injection tests checkpoints only; this does NOT claim native Docker restore.
    function Invoke-ReleaseOwnerTool($Tool,[string[]]$Arguments) {
        $outIndex=[Array]::IndexOf($Arguments,'-OutputDirectory');$out=$Arguments[$outIndex+1]
        if ($Tool -eq 'Invoke-ManagedPostgres.ps1' -and $Arguments -contains 'verify') {
            $script:verifyCalls++
            if ($script:failCurrent) { Fail-Release 'PG_BACKUP_NOT_CURRENT' }
            return
        } elseif ($Tool -eq 'Invoke-ManagedPostgres.ps1') {
            $script:dumpCalls++;BackupFixture (Join-Path $out 'backup.ksubackup')
        } else {
            $script:restoreCalls++
            if ($script:failRestore) { throw 'DEMO recoverable restore interruption' }
            ProofFixture $s $out
        }
    }
    function Get-ReleaseHealth($Address) { [pscustomobject]@{status='ok';backend='postgresql';build=$s.oldBuild;offline='off'} }
    Refused { Publish-Release $work $s } 'BACKUP_PACKAGE_INVALID'
    Assert ((GitText $repo @('rev-parse','origin/master')) -ceq $base) 'Publish occurred without backup'
    Passed 'publish_refuses_unconfirmed_backup_before_git_push'
    Refused { Backup-Release $work $s } 'DEMO recoverable restore interruption'
    Assert ($script:dumpCalls -eq 1 -and $script:restoreCalls -eq 1) 'First fault injection did not run expected stages'
    $s=Read-ReleaseState $work;$script:failRestore=$false
    Backup-Release $work $s
    Backup-Release $work $s
    Assert ($script:dumpCalls -eq 1 -and $script:restoreCalls -eq 2) 'Resume repeated a completed dump/restore'
    Passed 'checkpoint_fault_injection_reuses_dump_and_successful_restore'
    $date=$s.backupStartedAt;$s.backupStartedAt=[DateTimeOffset]::UtcNow.AddMinutes(-61).ToString('o')
    Refused { Publish-Release $work $s } 'BACKUP_STALE';$s.backupStartedAt=$date
    Passed 'publish_refuses_stale_backup'
    $proof=Get-Content -Raw $s.proofPath
    [IO.File]::AppendAllText($s.proofPath,' ')
    Refused { Assert-ReleaseBackup $s } 'RESTORE_PROOF_CHANGED';WriteUtf8 $s.proofPath $proof
    # Restore original bytes exactly; ReadAllText and UTF8 are deterministic for this fixture.
    $s.proofHash=(Get-FileHash -Algorithm SHA256 $s.proofPath).Hash.ToLowerInvariant()
    $savedHash=$s.backupHash;$s.backupHash='f'*64;Refused { Assert-ReleaseBackup $s } 'BACKUP_CHANGED';$s.backupHash=$savedHash
    Passed 'publish_refuses_changed_backup_or_restore_proof'
    $script:failCurrent=$true
    Refused { Publish-Release $work $s } 'PG_BACKUP_NOT_CURRENT'
    Assert ($script:dumpCalls -eq 2 -and $script:restoreCalls -eq 3) 'Stale-backup refresh must run once with independent restore'
    $script:failCurrent=$false
    Passed 'publish_refuses_changed_database_checkpoint_injection'
    Publish-Release $work $s
    Assert ((GitText $repo @('rev-parse','origin/master')) -ceq $s.commit) 'Local bare remote not updated'
    # Acknowledging a previously successful push must not repeat/refresh DB stages.
    $date=$s.backupStartedAt;$s.backupStartedAt=[DateTimeOffset]::UtcNow.AddMinutes(-61).ToString('o')
    Publish-Release $work $s
    Assert ($script:dumpCalls -eq 2) 'Acknowledgement repeated the dump'
    $s.backupStartedAt=$date
    Passed 'lost_push_reply_acknowledged_without_new_backup_or_deploy'
    # Actual revert/push to a LOCAL bare Git repository. Database call remains a fixture.
    $pushHook=Join-Path $repo '.git/hooks/pre-push';WriteUtf8 $pushHook "#!/bin/sh`nexit 1`n"
    Refused { Rollback-Release $work $s }
    $rollbackDumpCalls=$script:dumpCalls
    Remove-Item -LiteralPath $pushHook
    $s=Read-ReleaseState $work;Rollback-Release $work $s
    Assert ($script:dumpCalls -eq $rollbackDumpCalls) 'Rollback repeated a completed safety backup'
    Assert ((GitText $repo @('rev-parse','origin/master')) -ceq $s.rollback) 'Rollback not pushed to local fixture'
    Invoke-ReleaseGit (Join-Path $work 'delivery') @('diff','--exit-code',$base,'HEAD','--','.') | Out-Null
    Rollback-Release $work $s
    Passed 'native_windows_git_code_rollback_and_retry_preserve_previous_tree'
    Refused { Assert-ReleaseRemote $repo }
    Passed 'public_driver_refuses_unapproved_local_remote'
    $report=[pscustomobject]@{platform='native-windows-powershell';checks=@($checks);docker_restore_tested_here=$false;production_accessed=$false}
    if ($env:KSU_TEST_REPORT) { WriteUtf8 $env:KSU_TEST_REPORT ($report | ConvertTo-Json -Depth 4) }
} finally {
    $env:GIT_CONFIG_GLOBAL=$oldGlobal;$env:GIT_CONFIG_NOSYSTEM=$oldSystem
    # Owned synthetic files only; Git worktrees are kept inside this disposable root.
    if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force }
}
