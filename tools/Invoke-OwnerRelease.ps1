# Owner-local release driver. Explicit Upgrade/rollback policies; Publish/Rollback require confirmation.
[CmdletBinding()]
param(
    [ValidateSet('Prepare','Check','Upgrade','Backup','Status','Publish','Rollback')][string]$Action='Status',
    [string]$SourceDirectory='',
    [string]$ExpectedSha='',
    [string]$ExpectedProductionSha='c2428c8b301c61112b9bb93f98204fd9c4ffaa65',
    [string]$Repository='C:\KSU\PR46-Delivery',
    [string]$Origin='https://instrakt-ksu-control-kiyanish.msk1.amvera.tech',
    [string]$BackupEnv='',
    [string]$AdminEnv='',
    [string]$WorkDirectory='',
    [switch]$WritesPaused,
    [switch]$RefreshBackup,
    [switch]$ConfirmDeployment,
    [switch]$LibraryOnly
)
$ErrorActionPreference='Stop'
$ReleaseTables=@('users','user_sites','records','audit','mutations','media','imports','decision_records',
 'decision_documents','decision_versions','decision_entries','decision_retirements','checklist_versions',
 'operation_receipts','media_keys','offline_packages')
$PgImage='postgres:17-bookworm@sha256:839fbb5a4942a7758dd93e18b42ea5649807491a0545b5eeeb8f0b8bb11857a5'

function Fail-Release($Code) { throw "KSU_RELEASE_$Code. Existing data/resources retained; correct the cause and repeat the same action." }
function Invoke-ReleaseNative($Program,[string[]]$Arguments,[switch]$AllowFailure) {
    if (-not (Get-Command $Program -ErrorAction SilentlyContinue)) { Fail-Release 'PREREQUISITE_MISSING' }
    $ErrorActionPreference='Continue'
    $output=@(& $Program @Arguments 2>&1)
    $code=$LASTEXITCODE
    $text=($output | ForEach-Object { $_.ToString() }) -join [Environment]::NewLine
    if ($code -ne 0 -and -not $AllowFailure) {
        $reason='NATIVE_FAILED'
        if ($text -match '\bKSU_RELEASE_ACL_FAILED\b') { $reason='ACL_FAILED' }
        elseif ($text -match '\bPG_SITE_[A-Z_]+\b') {
            $reason=$Matches[0]
            if ($text -match 'stage=([a-zA-Z0-9_.-]+)') { $reason+='; stage='+$Matches[1] }
            if ($text -match 'sqlstate=([A-Z0-9]{5}|none)') { $reason+='; sqlstate='+$Matches[1] }
        }
        elseif ($text -match 'PG_TEMP_UNAVAILABLE|PG_TOOL_UNAVAILABLE|PG_TOOL_DISK_FULL|PG_TOOL_TLS|PG_TOOL_AUTH|PG_TOOL_PERMISSION|PG_TOOL_CONNECT|PG_TOOL_EXIT|PG_BACKUP_NOT_CURRENT|PG_BACKUP_FAILED') { $reason=$Matches[0] }
        elseif ($text -match 'Author identity unknown') { $reason='GIT_AUTHOR_MISSING' }
        elseif ($text -match 'index.lock') { $reason='GIT_INDEX_LOCK' }
        Fail-Release "$reason exit=$code"
    }
    [pscustomobject]@{Code=$code;Text=$text}
}
function Invoke-ReleaseGit($Repo,[string[]]$Arguments,[switch]$AllowFailure) {
    Invoke-ReleaseNative 'git' (@('-c','core.autocrlf=false','-c','core.eol=lf','-C',$Repo)+$Arguments) -AllowFailure:$AllowFailure
}
function Test-PrivateReleasePath($Path) {
    $next=[IO.Path]::GetFullPath($Path)
    while ($next) {
        if (Test-Path -LiteralPath $next) {
            if ((Get-Item -Force -LiteralPath $next).Attributes -band [IO.FileAttributes]::ReparsePoint) { Fail-Release 'REPARSE_PATH' }
            if (Test-Path -LiteralPath (Join-Path $next '.git')) { Fail-Release 'PRIVATE_PATH_IN_GIT' }
        }
        $parent=Split-Path -Parent $next
        if ($parent -eq $next) { break };$next=$parent
    }
}
# Write only Access (DACL). Never mark Owner, Group or Audit/SACL as modified.
# Kept identical in the three standalone owner scripts: no extra delivery dependency.
function Set-PrivateDirectoryDacl([string]$Path) {
    try {
        $full=[IO.Path]::GetFullPath($Path)
        $directory=New-Object IO.DirectoryInfo($full)
        if (-not $directory.Exists -or ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Regular private directory required.'
        }
        $sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
        $acl=New-Object Security.AccessControl.DirectorySecurity
        $acl.SetAccessRuleProtection($true,$false)
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
            $sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow')))
        if ($PSVersionTable.PSEdition -eq 'Desktop') {
            # .NET Framework / Windows PowerShell 5.1 persists modified Access only.
            [IO.Directory]::SetAccessControl($full,$acl)
            $actual=[IO.Directory]::GetAccessControl($full,[Security.AccessControl.AccessControlSections]::Access)
        } else {
            # The equivalent .NET API on PowerShell 7; Windows only.
            [IO.FileSystemAclExtensions]::SetAccessControl($directory,$acl)
            $actual=[IO.FileSystemAclExtensions]::GetAccessControl($directory,[Security.AccessControl.AccessControlSections]::Access)
        }
        $rules=@($actual.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]))
        if (-not $actual.AreAccessRulesProtected -or $rules.Count -ne 1) { throw 'Private DACL verification failed.' }
        $rule=$rules[0]
        if ($rule.IdentityReference.Value -cne $sid.Value -or $rule.IsInherited -or
            $rule.AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow -or
            $rule.FileSystemRights -ne [Security.AccessControl.FileSystemRights]::FullControl -or
            $rule.InheritanceFlags -ne ([Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [Security.AccessControl.InheritanceFlags]::ObjectInherit) -or
            $rule.PropagationFlags -ne [Security.AccessControl.PropagationFlags]::None) { throw 'Private DACL verification failed.' }
    } catch {
        $cause=$_.Exception.GetBaseException()
        # Fixed code/type/HResult only; exception messages can contain private paths.
        throw ('KSU_RELEASE_ACL_FAILED. DACL-only apply/verification refused; type='+$cause.GetType().Name+
            '; hresult='+$cause.HResult.ToString('X8')+
            '. No owner or SACL change requested. Use a current-user writable private directory; retain existing files.')
    }
}

function New-PrivateReleaseDirectory($Path) {
    $full=[IO.Path]::GetFullPath($Path)
    if ($full.TrimEnd([IO.Path]::DirectorySeparatorChar) -eq ([IO.Path]::GetPathRoot($full)).TrimEnd([IO.Path]::DirectorySeparatorChar)) { Fail-Release 'PRIVATE_DIRECTORY_IS_ROOT' }
    Test-PrivateReleasePath $Path
    New-Item -ItemType Directory -Force -Path $Path | Out-Null
    if ($env:OS -eq 'Windows_NT') {
        Set-PrivateDirectoryDacl $full
    } else { Invoke-ReleaseNative 'chmod' @('700','--',$Path) | Out-Null }
}
function Save-ReleaseState($Root,$State) {
    $file=Join-Path $Root 'release-state.json';$temporary=$file+'.'+[Guid]::NewGuid().ToString('N')
    [IO.File]::WriteAllText($temporary,($State | ConvertTo-Json -Depth 8),(New-Object Text.UTF8Encoding($false)))
    if (Test-Path -LiteralPath $file) {
        # Windows PowerShell 5 coerces $null string parameters to an empty path.
        $previous=$file+'.previous-'+[Guid]::NewGuid().ToString('N')
        [IO.File]::Replace($temporary,$file,$previous)
        [IO.File]::Delete($previous)
    } else { [IO.File]::Move($temporary,$file) }
}
function Read-ReleaseState($Root) {
    Test-PrivateReleasePath $Root
    $s=Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $Root 'release-state.json') | ConvertFrom-Json
    if ($s.format -ne 'ksu-owner-release-v1' -or $s.sha -cnotmatch '^[a-f0-9]{40}$') { Fail-Release 'STATE_INVALID' }
    $s
}
function Set-ReleaseAuthor($Repo) {
    foreach ($entry in @(@('user.name','Andrey Kiyanov'),@('user.email','kiyanish@users.noreply.github.com'))) {
        $current=Invoke-ReleaseGit $Repo @('config','--get',$entry[0]) -AllowFailure
        $value=$current.Text.Trim()
        $valid=$current.Code -eq 0 -and -not [string]::IsNullOrWhiteSpace($value) -and $value -notmatch '[\r\n<>]'
        if ($entry[0] -eq 'user.email') { $valid=$valid -and $value -match '^[^\s@]+@[^\s@]+$' }
        if (-not $valid) { Invoke-ReleaseGit $Repo @('config','--local',$entry[0],$entry[1]) | Out-Null }
    }
    Invoke-ReleaseGit $Repo @('var','GIT_AUTHOR_IDENT') | Out-Null
    Invoke-ReleaseGit $Repo @('var','GIT_COMMITTER_IDENT') | Out-Null
}
function Test-ReleaseSource($Directory,$Sha) {
    if ($Sha -cnotmatch '^[a-f0-9]{40}$') { Fail-Release 'SHA_INVALID' }
    $manifestPath=Join-Path $Directory 'release-manifest.json'
    if ((Get-Item -Force -LiteralPath $manifestPath).Attributes -band [IO.FileAttributes]::ReparsePoint) { Fail-Release 'REPARSE_PATH' }
    $m=Get-Content -Raw -Encoding UTF8 -LiteralPath $manifestPath | ConvertFrom-Json
    if ($m.format -ne 'ksu-source-delivery-v1' -or $m.profile -ne 'postgresql' -or $m.source_sha -cne $Sha) { Fail-Release 'MANIFEST_IDENTITY' }
    foreach ($entry in $m.files.PSObject.Properties) {
        if ($entry.Name -match '(^/|\\|(^|/)\.\.(/|$))' -or $entry.Value -cnotmatch '^[a-f0-9]{64}$') { Fail-Release 'MANIFEST_PATH' }
        $file=Get-Item -Force -LiteralPath (Join-Path $Directory $entry.Name)
        if ($file.PSIsContainer -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) { Fail-Release 'SOURCE_NOT_REGULAR' }
        if ((Get-FileHash -Algorithm SHA256 -LiteralPath $file.FullName).Hash.ToLowerInvariant() -cne $entry.Value) { Fail-Release 'SOURCE_BYTES_MISMATCH' }
    }
    if (@(Get-ChildItem -Force -Recurse -File -LiteralPath $Directory).Count -ne @($m.files.PSObject.Properties).Count+1) { Fail-Release 'SOURCE_EXTRA_FILES' }
    $m
}
function Export-ReleaseTree($Repo,$Ref,$Target,$Sha) {
    if (Test-Path -LiteralPath $Target) { Test-ReleaseSource $Target $Sha | Out-Null;return }
    $attempt=$Target+'.attempt-'+[Guid]::NewGuid().ToString('N')
    $zip=$attempt+'.zip'
    Invoke-ReleaseGit $Repo @('archive','--format=zip',"--output=$zip",$Ref) | Out-Null
    Expand-Archive -LiteralPath $zip -DestinationPath $attempt
    Test-ReleaseSource $attempt $Sha | Out-Null
    [IO.Directory]::Move($attempt,$Target)
}
function Prepare-ReleaseDelivery($Root,$s) {
    $s.stage='delivery';Save-ReleaseState $Root $s
    $delivery=Join-Path $Root 'delivery'
    if (-not (Test-Path -LiteralPath $delivery)) {
        Invoke-ReleaseGit $s.repository @('worktree','add','--no-checkout','--detach',$delivery,$s.before) | Out-Null
    }
    $head=(Invoke-ReleaseGit $delivery @('rev-parse','HEAD')).Text.Trim()
    if ($head -ne $s.before) {
        if ((Invoke-ReleaseGit $delivery @('rev-parse','HEAD^')).Text.Trim() -ne $s.before) { Fail-Release 'DELIVERY_UNEXPECTED_HISTORY' }
        Export-ReleaseTree $delivery $head (Join-Path $Root ('commit-'+$head)) $s.sha
        $s.commit=$head;Save-ReleaseState $Root $s;return
    }
    Invoke-ReleaseGit $delivery @('read-tree','--empty') | Out-Null
    Get-ChildItem -Force -LiteralPath (Join-Path $Root 'source') | Copy-Item -Destination $delivery -Recurse
    Invoke-ReleaseGit $delivery @('add','--all','--','.') | Out-Null
    $tree=(Invoke-ReleaseGit $delivery @('write-tree')).Text.Trim()
    Export-ReleaseTree $delivery $tree (Join-Path $Root ('tree-'+$tree)) $s.sha
    Invoke-ReleaseGit $delivery @('commit','-m',('Deliver approved source '+$s.sha)) | Out-Null
    $s.commit=(Invoke-ReleaseGit $delivery @('rev-parse','HEAD')).Text.Trim()
    Export-ReleaseTree $delivery $s.commit (Join-Path $Root ('commit-'+$s.commit)) $s.sha
    Save-ReleaseState $Root $s
}
function Assert-ReleaseRemote($Repo) {
    $remote=(Invoke-ReleaseGit $Repo @('remote','get-url','origin')).Text.Trim().TrimEnd('/')
    if ($remote -cne 'https://git.msk1.amvera.ru/kiyanish/instrakt-ksu-control') { Fail-Release 'REMOTE_NOT_APPROVED' }
}
function Get-ReleaseHealth($Address) {
    $uri=[Uri]$Address
    if ($uri.Scheme -ne 'https' -or $uri.UserInfo -or $uri.AbsolutePath -ne '/' -or $uri.Query -or $uri.Fragment) { Fail-Release 'ORIGIN_INVALID' }
    $h=Invoke-RestMethod -Uri ($Address.TrimEnd('/')+'/api/health') -TimeoutSec 20
    if ($h.status -ne 'ok' -or $h.backend -ne 'postgresql' -or $h.build -cnotmatch '^[a-f0-9]{40}$') { Fail-Release 'HEALTH_NOT_POSTGRES' }
    $h
}
function Assert-ReleaseEnv($File) {
    Test-PrivateReleasePath $File
    $item=Get-Item -LiteralPath $File
    if ($item.PSIsContainer) { Fail-Release 'ENV_NOT_REGULAR' }
    $bindings=@(Get-Content -Encoding UTF8 -LiteralPath $File | Where-Object { $_ -match '^KSU_PG_BACKUP_DSN(?:_FILE)?=.+$' })
    if ($bindings.Count -ne 1) { Fail-Release 'BACKUP_ENV_BINDING_MISSING_OR_AMBIGUOUS' }
}
function Get-ReleaseEnv($Explicit,$Saved,$Preferences) {
    $candidates=@($Explicit,$Saved)
    foreach ($file in @($Preferences,(Join-Path $env:LOCALAPPDATA 'INSTRAKT/Release-47-45/release-state.json'))) {
        if (Test-Path -LiteralPath $file) {
            try { $old=Get-Content -Raw -Encoding UTF8 -LiteralPath $file | ConvertFrom-Json;$candidates+=@($old.backupEnv) } catch {}
        }
    }
    foreach ($candidate in $candidates) {
        if ($candidate) {
            Write-Host ('Previously selected backup configuration: '+$candidate)
            if (Test-Path -LiteralPath $candidate) {
                Assert-ReleaseEnv $candidate
                return [IO.Path]::GetFullPath($candidate)
            }
            if ($candidate -eq $Explicit) { Fail-Release 'ENV_MISSING' }
        }
    }
    if ($env:OS -ne 'Windows_NT') { Fail-Release 'ENV_REQUIRED' }
    Add-Type -AssemblyName System.Windows.Forms
    $picker=New-Object Windows.Forms.OpenFileDialog
    $picker.Title='Select existing private backup.env used for the previous release'
    $picker.Filter='Environment files|*.env|All files|*.*'
    $last=@($candidates | Where-Object { $_ }) | Select-Object -First 1
    if ($last) { $picker.InitialDirectory=Split-Path -Parent $last;$picker.FileName=Split-Path -Leaf $last }
    if ($picker.ShowDialog() -ne 'OK') { Fail-Release 'ENV_SELECTION_CANCELLED' }
    Assert-ReleaseEnv $picker.FileName
    $picker.FileName
}
function Get-ReleaseImageId($Tag) {
    $image=Invoke-ReleaseNative 'docker' @('image','inspect','--format','{{.Id}}',$Tag) -AllowFailure
    if ($image.Code -ne 0) { return '' };$image.Text.Trim()
}
function Ensure-ReleaseImage($Root,$s) {
    $s.stage='image';Save-ReleaseState $Root $s
    $id=Get-ReleaseImageId $s.image
    if ($id) {
        $labels=(Invoke-ReleaseNative 'docker' @('image','inspect','--format','{{json .Config.Labels}}',$s.image)).Text | ConvertFrom-Json
        $sha=$labels.'org.opencontainers.image.revision'
        if ($sha -cne $s.sha -or ($s.imageId -and $s.imageId -cne $id)) { Fail-Release 'IMAGE_CHANGED' }
    } else {
        Write-Host 'Building the approved local image...'
        Invoke-ReleaseNative 'docker' @('build','-t',$s.image,'-f',(Join-Path $Root 'source/Dockerfile.managed-postgres'),(Join-Path $Root 'source')) | Out-Null
        $id=Get-ReleaseImageId $s.image
        if (-not $id) { Fail-Release 'IMAGE_NOT_BUILT' }
        $sha=(Invoke-ReleaseNative 'docker' @('run','--rm','--pull','never','--network','none','--read-only','--entrypoint','cat',$id,'/app/RELEASE_SHA')).Text.Trim()
        if ($sha -cne $s.sha) { Fail-Release 'IMAGE_IDENTITY' }
    }
    $s.imageId=$id;Save-ReleaseState $Root $s
}
function Get-ReleaseBackupPackage($File) {
    try {
        $item=Get-Item -LiteralPath $File
        if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.Length -gt 536870912) { Fail-Release 'BACKUP_PACKAGE_INVALID' }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip=[IO.Compression.ZipFile]::OpenRead($item.FullName)
        try {
            if ($zip.Entries.Count -ne 2 -or -not $zip.GetEntry('database.dump') -or -not $zip.GetEntry('manifest.json')) { Fail-Release 'BACKUP_PACKAGE_INVALID' }
            foreach ($entry in $zip.Entries) { if ($entry.CompressedLength -ne $entry.Length) { Fail-Release 'BACKUP_PACKAGE_INVALID' } }
            $entry=$zip.GetEntry('manifest.json')
            if ($entry.Length -gt 65536) { Fail-Release 'BACKUP_PACKAGE_INVALID' }
            $reader=New-Object IO.StreamReader($entry.Open())
            try { $manifest=$reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose() }
            if ($manifest.format -ne 'ksu-pg-backup-v1' -or $manifest.schema_version -ne 4 -or $manifest.sessions_revoked -isnot [bool] -or $manifest.sessions_revoked -ne $true) { Fail-Release 'BACKUP_PACKAGE_INVALID' }
            $keys=@($manifest.tables.PSObject.Properties.Name | Sort-Object)
            if (($keys -join ',') -cne (($ReleaseTables | Sort-Object) -join ',')) { Fail-Release 'BACKUP_TABLES_INVALID' }
            foreach ($table in $ReleaseTables) {
                if ($manifest.tables.$table.sha256 -cnotmatch '^[a-f0-9]{64}$' -or [string]$manifest.tables.$table.count -notmatch '^\d+$') { Fail-Release 'BACKUP_TABLES_INVALID' }
            }
            $stream=$zip.GetEntry('database.dump').Open();$hash=[Security.Cryptography.SHA256]::Create()
            try { $actual=([BitConverter]::ToString($hash.ComputeHash($stream))).Replace('-','').ToLowerInvariant() } finally { $stream.Dispose();$hash.Dispose() }
            if ($actual -cne $manifest.dump_sha256) { Fail-Release 'BACKUP_DUMP_CHECKSUM' }
        } finally { $zip.Dispose() }
        [pscustomobject]@{Hash=(Get-FileHash -Algorithm SHA256 -LiteralPath $item.FullName).Hash.ToLowerInvariant();Manifest=$manifest}
    } catch {
        if ($_.Exception.Message -match '^KSU_RELEASE_(BACKUP_PACKAGE_INVALID|BACKUP_TABLES_INVALID|BACKUP_DUMP_CHECKSUM)\.') { Fail-Release $Matches[1] }
        Fail-Release 'BACKUP_PACKAGE_INVALID'
    }
}
function Test-ReleaseProof($s,$Package) {
    if (-not $s.proofPath -or -not (Test-Path -LiteralPath $s.proofPath)) { Fail-Release 'RESTORE_NOT_VERIFIED' }
    $proof=Get-Content -Raw -Encoding UTF8 -LiteralPath $s.proofPath | ConvertFrom-Json
    if ($proof.verified -isnot [bool] -or $proof.verified -ne $true -or $proof.sessions_revoked -isnot [bool] -or $proof.sessions_revoked -ne $true -or $proof.package_sha256 -cne $Package.Hash) { Fail-Release 'RESTORE_NOT_VERIFIED' }
    $keys=@($proof.tables.PSObject.Properties.Name | Sort-Object)
    if (($keys -join ',') -cne (($ReleaseTables | Sort-Object) -join ',')) { Fail-Release 'RESTORE_TABLES_INVALID' }
    foreach ($table in $ReleaseTables) {
        if ($proof.tables.$table.sha256 -cne $Package.Manifest.tables.$table.sha256 -or $proof.tables.$table.count -ne $Package.Manifest.tables.$table.count) { Fail-Release 'RESTORE_TABLE_CHECKSUM' }
    }
    $actual=(Get-FileHash -Algorithm SHA256 -LiteralPath $s.proofPath).Hash.ToLowerInvariant()
    if ($s.proofHash -and $s.proofHash -cne $actual) { Fail-Release 'RESTORE_PROOF_CHANGED' }
    $actual
}
function Assert-ReleaseBackup($s) {
    $package=Get-ReleaseBackupPackage $s.backupPath
    if ($package.Hash -cne $s.backupHash) { Fail-Release 'BACKUP_CHANGED' }
    Test-ReleaseProof $s $package | Out-Null
    if (-not $s.verifiedAt -or -not $s.backupStartedAt) { Fail-Release 'RESTORE_NOT_VERIFIED' }
    $age=([DateTimeOffset]::UtcNow-[DateTimeOffset]::Parse($s.backupStartedAt)).TotalMinutes
    if ($age -lt 0 -or $age -gt 60) { Fail-Release 'BACKUP_STALE_USE_REFRESH_BACKUP' }
    Test-PrivateReleasePath $s.backupEnv
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $s.backupEnv).Hash.ToLowerInvariant() -cne $s.backupEnvHash) { Fail-Release 'BACKUP_CONFIG_CHANGED' }
}
function Invoke-ReleaseOwnerTool($Tool,[string[]]$Arguments) {
    $shell=if ($env:OS -eq 'Windows_NT') { 'powershell.exe' } else { 'pwsh' }
    Invoke-ReleaseNative $shell (@('-NoProfile','-ExecutionPolicy','Bypass','-File',(Join-Path $PSScriptRoot $Tool))+$Arguments) | Out-Null
}
function Backup-Release($Root,$s,[switch]$Refresh) {
    $s.stage='backup';Save-ReleaseState $Root $s
    $configHash=(Get-FileHash -Algorithm SHA256 -LiteralPath $s.backupEnv).Hash.ToLowerInvariant()
    $usable=$false
    if ($s.backupPath -and (Test-Path -LiteralPath $s.backupPath) -and -not $Refresh -and $s.backupEnvHash -ceq $configHash) {
        $age=([DateTimeOffset]::UtcNow-[DateTimeOffset]::Parse($s.backupStartedAt)).TotalMinutes
        if ($age -ge 0 -and $age -le 60) {
            try {
                $package=Get-ReleaseBackupPackage $s.backupPath
                if ($s.backupHash -and $s.backupHash -cne $package.Hash) { Fail-Release 'BACKUP_CHANGED' }
                $usable=$true
            }
            catch { if ($s.verifiedAt) { throw } }
        }
    }
    if (-not $usable) {
        $directory=Join-Path $Root ('backup-'+[Guid]::NewGuid().ToString('N'))
        $s.backupPath=Join-Path $directory 'backup.ksubackup';$s.backupHash='';$s.proofPath='';$s.proofHash='';$s.verifiedAt=''
        $s.backupStartedAt=[DateTimeOffset]::UtcNow.ToString('o');$s.backupEnvHash=$configHash;Save-ReleaseState $Root $s
        Write-Host 'Creating a fresh read-only PG17 backup...'
        Invoke-ReleaseOwnerTool 'Invoke-ManagedPostgres.ps1' @('-Operation','backup','-Role','backup','-EnvFile',$s.backupEnv,'-OutputDirectory',$directory,'-Image',$s.imageId)
        $package=Get-ReleaseBackupPackage $s.backupPath
    } else { Write-Host 'Reusing the completed backup after checksum/context verification.' }
    $s.backupHash=$package.Hash;Save-ReleaseState $Root $s
    $proofValid=$false
    if ($s.proofPath -and (Test-Path -LiteralPath $s.proofPath)) {
        try { $s.proofHash=Test-ReleaseProof $s $package;$proofValid=$true }
        catch { if ($s.verifiedAt) { throw } }
    }
    if (-not $proofValid) {
        $directory=Join-Path $Root ('restore-'+[Guid]::NewGuid().ToString('N'))
        $s.proofPath=Join-Path $directory 'restore.json';$s.proofHash='';Save-ReleaseState $Root $s
        $s.stage='restore';Save-ReleaseState $Root $s
        Write-Host 'Independently restoring into a new local PG17 container...'
        Invoke-ReleaseOwnerTool 'Test-ManagedPostgresBackup.ps1' @('-Backup',$s.backupPath,'-OutputDirectory',$directory,'-Image',$s.imageId)
        $s.proofHash=Test-ReleaseProof $s $package
    } else { Write-Host 'Reusing the independently verified restore proof.' }
    $s.verifiedAt=[DateTimeOffset]::UtcNow.ToString('o');Save-ReleaseState $Root $s
    Assert-ReleaseBackup $s
}
function New-ReleaseState($Sha,$Before,$OldBuild,$Offline,$Repo,$Address,$EnvFile) {
    [pscustomobject]@{format='ksu-owner-release-v1';sha=$Sha;before=$Before;oldBuild=$OldBuild;offline=$Offline;
        repository=$Repo;origin=$Address;backupEnv=$EnvFile;image=('ksu-owner-release:'+$Sha.Substring(0,12));
        imageId='';commit='';backupPath='';backupHash='';backupStartedAt='';backupEnvHash='';
        proofPath='';proofHash='';verifiedAt='';published='';rollback='';rollbackBackup='';rollbackBackupStartedAt='';currentCheckedAt='';stage='preflight';lastError=''}
}
function Assert-ReleaseBackupCurrent($Root,$s) {
    $s.stage='current-backup';Save-ReleaseState $Root $s
    Assert-ReleaseBackup $s
    $package=Get-ReleaseBackupPackage $s.backupPath
    $report=Join-Path $Root ('backup-manifest-'+[Guid]::NewGuid().ToString('N')+'.json')
    [IO.File]::WriteAllText($report,($package.Manifest | ConvertTo-Json -Depth 6),(New-Object Text.UTF8Encoding($false)))
    $output=Join-Path $Root ('current-check-'+[Guid]::NewGuid().ToString('N'))
    Invoke-ReleaseOwnerTool 'Invoke-ManagedPostgres.ps1' @('-Operation','verify','-Role','backup','-EnvFile',$s.backupEnv,'-Source',$report,'-OutputDirectory',$output,'-Image',$s.imageId)
    Assert-ReleaseBackup $s
    $s.currentCheckedAt=[DateTimeOffset]::UtcNow.ToString('o');Save-ReleaseState $Root $s
}


function Get-ReleaseAdminEnv($Explicit,$Saved,$BackupFile) {
    $value=if ($Explicit) { $Explicit } else { $Saved }
    if (-not $value) {
        if ($env:OS -ne 'Windows_NT') { Fail-Release 'ADMIN_ENV_REQUIRED' }
        Add-Type -AssemblyName System.Windows.Forms
        $picker=New-Object Windows.Forms.OpenFileDialog
        $picker.Title='Select existing private admin.env for the same PostgreSQL (never paste a DSN)'
        $picker.Filter='Environment files|*.env|All files|*.*'
        if ($BackupFile) { $picker.InitialDirectory=Split-Path -Parent $BackupFile }
        if ($picker.ShowDialog() -ne 'OK') { Fail-Release 'ADMIN_ENV_NOT_SELECTED' }
        $value=$picker.FileName
    }
    Test-PrivateReleasePath $value
    $item=Get-Item -Force -LiteralPath $value
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { Fail-Release 'ADMIN_ENV_NOT_REGULAR' }
    $bindings=@(Get-Content -Encoding UTF8 -LiteralPath $value | Where-Object { $_ -match '^KSU_PG_ADMIN_DSN(?:_FILE)?=.+$' })
    if ($bindings.Count -ne 1) { Fail-Release 'ADMIN_ENV_BINDING_MISSING_OR_AMBIGUOUS' }
    $item.FullName
}
function Set-ReleasePolicyFields($s) {
    foreach ($entry in @(@('requiredSitePolicy',0),@('adminEnv',''),@('adminEnvHash',''),@('readinessPath',''),@('policyReport',''),@('backupReusedFrom',''))) {
        if ($null -eq $s.PSObject.Properties[$entry[0]]) { $s | Add-Member -NotePropertyName $entry[0] -NotePropertyValue $entry[1] }
    }
}
function Import-ReleaseBackup($Root,$s,$Preferences) {
    if (-not (Test-Path -LiteralPath $Preferences) -or $s.backupPath) { return }
    try {
        $priorRoot=(Get-Content -Raw -Encoding UTF8 $Preferences | ConvertFrom-Json).workDirectory
        if ([IO.Path]::GetFullPath($priorRoot) -eq [IO.Path]::GetFullPath($Root)) { return }
        $old=Read-ReleaseState $priorRoot
        if ($old.published -or $old.oldBuild -cne $s.oldBuild -or $old.before -cne $s.before -or $old.repository -cne $s.repository -or $old.origin -cne $s.origin) { return }
        Assert-ReleaseBackup $old
        if ((Get-FileHash $s.backupEnv).Hash.ToLowerInvariant() -cne $old.backupEnvHash) { return }
        foreach ($name in @('backupPath','backupHash','backupStartedAt','backupEnvHash','proofPath','proofHash','verifiedAt')) { $s.$name=$old.$name }
        $s.backupReusedFrom=$old.sha
        Write-Host 'Retained verified backup/restore proof from the previous unpublished candidate; no files moved or overwritten.'
    } catch { Write-Host 'Previous backup is not reusable under the unchanged freshness/hash/context checks; refresh only in the paused window.' }
}
function Read-ReleasePolicyReport($Directory) {
    $path=Join-Path $Directory 'site-policy.json'
    if (-not (Test-Path -LiteralPath $path)) { Fail-Release 'POLICY_REPORT_MISSING' }
    $report=Get-Content -Raw -Encoding UTF8 -LiteralPath $path | ConvertFrom-Json
    if ($report.format -ne 'ksu-site-operation-v2' -or $report.policy_state -notin @('legacy','installed')) { Fail-Release 'POLICY_REPORT_INVALID' }
    $report
}
function Invoke-ReleasePolicyCheck($Root,$s,[switch]$Full) {
    Set-ReleasePolicyFields $s
    if ($s.requiredSitePolicy -ne 1) { return $null }
    if (-not $s.adminEnv) { Fail-Release 'PREPARE_ADMIN_READINESS_FIRST' }
    if ((Get-FileHash $s.adminEnv).Hash.ToLowerInvariant() -cne $s.adminEnvHash) { Fail-Release 'ADMIN_CONFIG_CHANGED_RUN_PREPARE' }
    $operation=if ($Full) { 'check-sites' } else { 'site-policy-state' }
    $directory=Join-Path $Root ('policy-check-'+[Guid]::NewGuid().ToString('N'))
    $s.stage='policy-readiness';Save-ReleaseState $Root $s
    Invoke-ReleaseOwnerTool 'Invoke-ManagedPostgres.ps1' @('-Operation',$operation,'-Role','admin','-EnvFile',$s.adminEnv,'-OutputDirectory',$directory,'-Image',$s.imageId)
    $admin=Read-ReleasePolicyReport $directory
    if (-not $admin.readiness_verified) { Fail-Release 'POLICY_READINESS_NOT_VERIFIED' }
    if ($Full) {
        $backupDirectory=Join-Path $Root ('backup-readiness-'+[Guid]::NewGuid().ToString('N'))
        Invoke-ReleaseOwnerTool 'Invoke-ManagedPostgres.ps1' @('-Operation','check-sites','-Role','backup','-EnvFile',$s.backupEnv,'-OutputDirectory',$backupDirectory,'-Image',$s.imageId)
        $backup=Read-ReleasePolicyReport $backupDirectory
        if (-not $backup.readiness_verified -or $admin.connection_identity -cne $backup.connection_identity -or $admin.policy_state -cne $backup.policy_state) { Fail-Release 'ADMIN_BACKUP_TARGET_MISMATCH' }
        $s.readinessPath=Join-Path $directory 'site-policy.json';Save-ReleaseState $Root $s
    }
    Write-Host ('PostgreSQL readiness: '+$admin.server_version+'; policies='+$admin.policy_state+'; role='+$admin.role+'. No policy change performed.')
    $admin
}
function Ensure-ReleaseCurrentBackup($Root,$s) {
    Backup-Release $Root $s
    try { Assert-ReleaseBackupCurrent $Root $s }
    catch {
        if ($_.Exception.Message -notmatch 'PG_BACKUP_NOT_CURRENT') { throw }
        Write-Host 'Verified snapshot is no longer current: refreshing backup and independent restore while writes are paused.'
        Backup-Release $Root $s -Refresh
        Assert-ReleaseBackupCurrent $Root $s
    }
}
function Set-ReleaseSitePolicy($Root,$s,[switch]$Rollback) {
    Set-ReleasePolicyFields $s
    if ($s.requiredSitePolicy -ne 1) { return }
    $observed=Invoke-ReleasePolicyCheck $Root $s
    $wanted=if ($Rollback) { 'legacy' } else { 'installed' }
    if ($observed.policy_state -eq $wanted) {
        # No DDL: publication has its own final current-backup gate. A code
        # rollback still needs a current snapshot even if policies are legacy.
        if ($Rollback) { Ensure-ReleaseCurrentBackup $Root $s } else { Backup-Release $Root $s }
        Write-Host ('Policies already '+$wanted+'; DDL and policy fingerprint scans will not be repeated.')
        return
    }
    Backup-Release $Root $s
    $operation=if ($Rollback) { 'rollback-sites' } else { 'upgrade-sites' }
    $directory=Join-Path $Root ('policy-'+[Guid]::NewGuid().ToString('N'))
    $s.stage=$operation;Save-ReleaseState $Root $s
    try {
        Invoke-ReleaseOwnerTool 'Invoke-ManagedPostgres.ps1' @('-Operation',$operation,'-Role','admin','-EnvFile',$s.adminEnv,'-Source',$s.proofPath,'-OutputDirectory',$directory,'-Image',$s.imageId)
    } catch {
        # Move the existing stale-backup refresh here instead of scanning the
        # same live DB immediately before change_policies scans it under lock.
        # Only a confirmed PRE-DDL data mismatch can refresh/re-enter once.
        # Never retry a connection/DDL/grant/COMMIT/unknown-outcome failure.
        $original=$_
        $failurePath=Join-Path $directory 'site-policy.json'
        $safeRefresh=$false
        if (Test-Path -LiteralPath $failurePath) {
            try {
                $failure=Get-Content -Raw -Encoding UTF8 -LiteralPath $failurePath | ConvertFrom-Json
                $ddl=@($failure.completed | Where-Object { $_.stage -like 'ddl.*' -or $_.stage -like 'grants.*' })
                $safeRefresh=$failure.code -ceq 'PG_SITE_POLICY_BACKUP_NOT_CURRENT' -and
                    $failure.diagnostic.stage -ceq 'backup.current' -and $failure.rollback_confirmed -eq $true -and
                    $failure.transaction_committed -is [bool] -and $failure.transaction_committed -eq $false -and $ddl.Count -eq 0
            } catch { $safeRefresh=$false }
        }
        if (-not $safeRefresh) { throw $original }
        Write-Host 'Pre-DDL snapshot differs from the verified backup; refreshing backup/independent restore once while writes are paused.'
        Backup-Release $Root $s -Refresh
        $directory=Join-Path $Root ('policy-'+[Guid]::NewGuid().ToString('N'))
        Invoke-ReleaseOwnerTool 'Invoke-ManagedPostgres.ps1' @('-Operation',$operation,'-Role','admin','-EnvFile',$s.adminEnv,'-Source',$s.proofPath,'-OutputDirectory',$directory,'-Image',$s.imageId)
    }
    $report=Read-ReleasePolicyReport $directory
    $integrity=$report.status -eq 'verified' -and $report.business_tables_verified -eq 16
    $noChange=$report.status -eq 'already_applied' -and $report.policy_changed -eq $false -and $report.business_tables_verified -eq 0
    if ($report.policy_state -ne $wanted -or -not $report.business_data_unchanged -or -not ($integrity -or $noChange)) { Fail-Release 'POLICY_CHANGE_UNCONFIRMED' }
    $s.policyReport=Join-Path $directory 'site-policy.json';Save-ReleaseState $Root $s
}

function Publish-Release($Root,$s) {
    Set-ReleasePolicyFields $s
    if ($s.requiredSitePolicy -eq 1) {
        $ready=Invoke-ReleasePolicyCheck $Root $s
        if ($ready.policy_state -ne 'installed') { Fail-Release 'SITE_POLICIES_NOT_INSTALLED_RUN_UPGRADE' }
    }
    Invoke-ReleaseFinancialPolicy $Root $s -CheckInstalled
    $s.stage='publish';Save-ReleaseState $Root $s
    $delivery=Join-Path $Root 'delivery'
    if ((Invoke-ReleaseGit $delivery @('rev-parse','HEAD')).Text.Trim() -cne $s.commit) { Fail-Release 'DELIVERY_CHANGED' }
    Export-ReleaseTree $delivery $s.commit (Join-Path $Root ('commit-'+$s.commit)) $s.sha
    # Export validation is strict even when a previous verification directory exists.
    $actualTree=(Invoke-ReleaseGit $delivery @('rev-parse',($s.commit+'^{tree}'))).Text.Trim()
    Export-ReleaseTree $delivery $actualTree (Join-Path $Root ('publish-tree-'+$actualTree)) $s.sha
    Invoke-ReleaseGit $delivery @('fetch','origin') | Out-Null
    $remote=(Invoke-ReleaseGit $delivery @('rev-parse','origin/master')).Text.Trim()
    if ($remote -eq $s.commit) { $s.published=$s.commit;Save-ReleaseState $Root $s;return }
    if ($remote -cne $s.before) { Fail-Release 'REMOTE_ADVANCED' }
    $h=Get-ReleaseHealth $s.origin
    if ($h.build -cne $s.oldBuild -or $h.offline -ne $s.offline) { Fail-Release 'PRODUCTION_CHANGED' }
    # Recheck freshness/checksums at the last possible point, after network checks.
    Assert-ReleaseBackupCurrent $Root $s
    Invoke-ReleaseGit $delivery @('push','origin',($s.commit+':refs/heads/master')) | Out-Null
    $s.published=$s.commit;Save-ReleaseState $Root $s
}

function Invoke-ReleaseFinancialPolicy($Root,$s,[switch]$Upgrade,[switch]$CheckInstalled) {
    if (-not (Test-Path -LiteralPath (Join-Path $Root 'source/server/statement_policy.py'))) { return }
    $bindings=Join-Path $Root 'writeoff-bindings.json'
    if (-not (Test-Path -LiteralPath $bindings)) {
        if ($Upgrade -or $CheckInstalled) { Fail-Release 'FINANCIAL_BINDINGS_PREPARE_FIRST' }
        $listing=Join-Path $Root ('accounts-'+[Guid]::NewGuid().ToString('N'))
        Invoke-ReleaseOwnerTool 'Invoke-ManagedPostgres.ps1' @('-Operation','statement-accounts','-Role','admin','-EnvFile',$s.adminEnv,'-OutputDirectory',$listing,'-Image',$s.imageId)
        $accounts=(Get-Content -Raw -Encoding UTF8 (Join-Path $listing 'accounts.json')|ConvertFrom-Json).accounts
        $accounts | Select-Object id,name,role | Format-Table | Out-Host
        $owner=Read-Host 'Permanent ID of active personal manager (owner)'
        $editor=Read-Host 'Permanent ID of active authorized inspector'
        if ($owner -cnotmatch '^[A-Za-z0-9_-]{1,128}($s) {
    # Explicit accepted policy baseline, independent of candidate file presence.
    return $s.oldBuild -ceq 'c2428c8b301c61112b9bb93f98204fd9c4ffaa65'
}
function Assert-RollbackPolicy($Root,$s) {
    if (Use-CodeOnlyRollback $s) {
        $ready=Invoke-ReleasePolicyCheck $Root $s
        if ($ready.policy_state -ne 'installed') { Fail-Release 'ACCEPTED_SITE_POLICIES_MISSING' }
        if ($s.published) { Invoke-ReleaseFinancialPolicy $Root $s -CheckInstalled } else { Invoke-ReleaseFinancialPolicy $Root $s }
    } else { Set-ReleaseSitePolicy $Root $s -Rollback }
}
function Rollback-Release($Root,$s) {
    $s.stage='rollback';Save-ReleaseState $Root $s
    $delivery=Join-Path $Root 'delivery'
    Invoke-ReleaseGit $delivery @('fetch','origin') | Out-Null
    $remote=(Invoke-ReleaseGit $delivery @('rev-parse','origin/master')).Text.Trim()
    if ($s.rollback -and $remote -eq $s.rollback) { Write-Host 'Rollback code already sent.';return }
    if ($remote -ceq $s.before -and -not $s.published) {
        # An upgrade can commit while subsequent publication is refused. Revert
        # only policies after the same backup/current-state gates; do not send code.
        Assert-RollbackPolicy $Root $s
        Ensure-ReleaseCurrentBackup $Root $s
        Write-Host 'Unpublished release cancelled: accepted policies retained; no code sent and no business rows restored.'
        return
    }
    if ($remote -cne $s.commit) { Fail-Release 'REMOTE_ADVANCED' }
    Export-ReleaseTree $delivery $s.before (Join-Path $Root 'rollback-source') $s.oldBuild
    Set-ReleasePolicyFields $s
    if ($s.requiredSitePolicy -eq 1) {
        Assert-RollbackPolicy $Root $s
        $s.rollbackBackup=$s.backupPath;$s.rollbackBackupStartedAt=$s.backupStartedAt
        Save-ReleaseState $Root $s
    }
    $backupValid=$false
    if ($s.rollbackBackup -and (Test-Path -LiteralPath $s.rollbackBackup)) {
        Get-ReleaseBackupPackage $s.rollbackBackup | Out-Null
        if ($s.rollbackBackupStartedAt) {
            $age=([DateTimeOffset]::UtcNow-[DateTimeOffset]::Parse($s.rollbackBackupStartedAt)).TotalMinutes
            $backupValid=$age -ge 0 -and $age -le 60
        }
    }
    if (-not $backupValid) {
        $directory=Join-Path $Root ('before-rollback-'+[Guid]::NewGuid().ToString('N'))
        $s.rollbackBackup=Join-Path $directory 'backup.ksubackup';$s.rollbackBackupStartedAt=[DateTimeOffset]::UtcNow.ToString('o');Save-ReleaseState $Root $s
        Invoke-ReleaseOwnerTool 'Invoke-ManagedPostgres.ps1' @('-Operation','backup','-Role','backup','-EnvFile',$s.backupEnv,'-OutputDirectory',$directory,'-Image',$s.imageId)
        Get-ReleaseBackupPackage $s.rollbackBackup | Out-Null
    }
    $head=(Invoke-ReleaseGit $delivery @('rev-parse','HEAD')).Text.Trim()
    if ($head -eq $s.commit) {
        Invoke-ReleaseGit $delivery @('revert','--no-edit',$s.commit) | Out-Null
    } elseif ((Invoke-ReleaseGit $delivery @('rev-parse','HEAD^')).Text.Trim() -cne $s.commit) { Fail-Release 'DELIVERY_CHANGED' }
    Invoke-ReleaseGit $delivery @('diff','--exit-code',$s.before,'HEAD','--','.') | Out-Null
    $s.rollback=(Invoke-ReleaseGit $delivery @('rev-parse','HEAD')).Text.Trim();Save-ReleaseState $Root $s
    Invoke-ReleaseGit $delivery @('push','origin',($s.rollback+':refs/heads/master')) | Out-Null
    Write-Host 'Previous code sent; current PostgreSQL data was not replaced.'
}

function Invoke-OwnerReleaseMain {
$preferences=Join-Path $env:LOCALAPPDATA 'INSTRAKT/owner-release-preferences.json'
$lock=$null
try {
    if ($Action -eq 'Prepare' -and -not $ExpectedSha) {
        $infoPath=Join-Path $PSScriptRoot '../release-info.json'
        if (Test-Path -LiteralPath $infoPath) {
            $info=Get-Content -Raw -Encoding UTF8 -LiteralPath $infoPath | ConvertFrom-Json
            $ExpectedSha=$info.source_sha;$ExpectedProductionSha=$info.production_base
        }
    }
    foreach ($program in @('git','docker')) { if (-not (Get-Command $program -ErrorAction SilentlyContinue)) { Fail-Release 'PREREQUISITE_MISSING' } }
    if (-not $WorkDirectory) {
        if ($Action -eq 'Prepare' -and $ExpectedSha -cmatch '^[a-f0-9]{40}$') { $WorkDirectory=Join-Path $env:LOCALAPPDATA ('INSTRAKT/Release-'+$ExpectedSha.Substring(0,12)) }
        elseif (Test-Path -LiteralPath $preferences) { $WorkDirectory=(Get-Content -Raw -Encoding UTF8 $preferences | ConvertFrom-Json).workDirectory }
        else { Fail-Release 'PREPARE_FIRST' }
    }
    $WorkDirectory=[IO.Path]::GetFullPath($WorkDirectory)
    if ((Test-Path -LiteralPath $WorkDirectory) -and -not (Test-Path -LiteralPath (Join-Path $WorkDirectory 'release-state.json'))) {
        $unexpected=@(Get-ChildItem -Force -LiteralPath $WorkDirectory | Where-Object { $_.Name -ne 'release.lock' })
        if ($unexpected.Count) { Fail-Release 'DIRECTORY_NOT_RELEASE_STATE' }
    }
    if (Test-Path -LiteralPath (Join-Path $WorkDirectory 'release-state.json')) { Read-ReleaseState $WorkDirectory | Out-Null }
    New-PrivateReleaseDirectory $WorkDirectory
    $lock=[IO.File]::Open((Join-Path $WorkDirectory 'release.lock'),[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
    $statePath=Join-Path $WorkDirectory 'release-state.json'
    if ($Action -eq 'Prepare') {
        if ($ExpectedSha -cnotmatch '^[a-f0-9]{40}$' -or $ExpectedProductionSha -cnotmatch '^[a-f0-9]{40}$') { Fail-Release 'FULL_SHA_REQUIRED' }
        if (-not $SourceDirectory) { $SourceDirectory=Join-Path $PSScriptRoot '../app-source' }
        $SourceDirectory=[IO.Path]::GetFullPath($SourceDirectory)
        Test-ReleaseSource $SourceDirectory $ExpectedSha | Out-Null
        if (-not (Test-Path -LiteralPath $Repository)) {
            if (Test-Path -LiteralPath $preferences) {
                $prior=(Get-Content -Raw -Encoding UTF8 $preferences|ConvertFrom-Json).workDirectory
                if ($prior -and (Test-Path -LiteralPath (Join-Path $prior 'release-state.json'))) { $Repository=(Read-ReleaseState $prior).repository }
            }
            if (-not (Test-Path -LiteralPath $Repository)) { $Repository=Read-Host 'Existing local Amvera Git delivery directory' }
        }
        Assert-ReleaseRemote $Repository
        Set-ReleaseAuthor $Repository
        if ((Invoke-ReleaseNative 'docker' @('info','--format','{{.OSType}}')).Text.Trim() -ne 'linux') { Fail-Release 'DOCKER_LINUX_REQUIRED' }
        $saved=if (Test-Path -LiteralPath $statePath) { Read-ReleaseState $WorkDirectory } else { $null }
        if ($saved -and ($saved.sha -cne $ExpectedSha -or $saved.oldBuild -cne $ExpectedProductionSha -or $saved.repository -cne $Repository -or $saved.origin -cne $Origin)) { Fail-Release 'STATE_OTHER_RELEASE' }
        $BackupEnv=Get-ReleaseEnv $BackupEnv $(if($saved){$saved.backupEnv}else{''}) $preferences
        if ((Invoke-ReleaseNative 'docker' @('image','inspect',$PgImage) -AllowFailure).Code -ne 0) {
            Write-Host 'Loading the approved pinned PG17 image before preparing code...'
            Invoke-ReleaseNative 'docker' @('pull',$PgImage) | Out-Null
        }
        if (-not $saved) {
            $health=Get-ReleaseHealth $Origin
            if ($health.build -cne $ExpectedProductionSha) { Fail-Release 'PRODUCTION_SHA_NOT_APPROVED' }
            Invoke-ReleaseGit $Repository @('fetch','origin') | Out-Null
            $before=(Invoke-ReleaseGit $Repository @('rev-parse','origin/master')).Text.Trim()
            $saved=New-ReleaseState $ExpectedSha $before $health.build $health.offline $Repository $Origin $BackupEnv
            Save-ReleaseState $WorkDirectory $saved
        }
        $saved.backupEnv=$BackupEnv
        Set-ReleasePolicyFields $saved
        $saved.requiredSitePolicy=if (Test-Path -LiteralPath (Join-Path $SourceDirectory 'server/site_passports.py')) { 1 } else { 0 }
        if ($saved.requiredSitePolicy -eq 1) {
            $saved.adminEnv=Get-ReleaseAdminEnv $AdminEnv $saved.adminEnv $BackupEnv
            $saved.adminEnvHash=(Get-FileHash $saved.adminEnv).Hash.ToLowerInvariant()
            Import-ReleaseBackup $WorkDirectory $saved $preferences
            Save-ReleaseState $WorkDirectory $saved
        }
        $source=Join-Path $WorkDirectory 'source'
        if (-not (Test-Path -LiteralPath $source)) {
            $attempt=$source+'.attempt-'+[Guid]::NewGuid().ToString('N')
            Copy-Item -LiteralPath $SourceDirectory -Destination $attempt -Recurse
            Test-ReleaseSource $attempt $ExpectedSha | Out-Null
            [IO.Directory]::Move($attempt,$source)
        }
        Test-ReleaseSource $source $ExpectedSha | Out-Null
        $saved.stage='previous-source';Save-ReleaseState $WorkDirectory $saved
        Export-ReleaseTree $saved.repository $saved.before (Join-Path $WorkDirectory 'before') $saved.oldBuild
        if ((Get-FileHash (Join-Path $source 'amvera.yml')).Hash -cne (Get-FileHash (Join-Path $WorkDirectory 'before/amvera.yml')).Hash) { Fail-Release 'AMVERA_CONFIGURATION_DIFFERS' }
        Prepare-ReleaseDelivery $WorkDirectory $saved
        Ensure-ReleaseImage $WorkDirectory $saved
        Invoke-ReleasePolicyCheck $WorkDirectory $saved -Full | Out-Null
        Invoke-ReleaseFinancialPolicy $WorkDirectory $saved
        $saved.stage='prepared';Save-ReleaseState $WorkDirectory $saved
        New-PrivateReleaseDirectory (Split-Path -Parent $preferences)
        $prefs=[pscustomobject]@{backupEnv=$BackupEnv;workDirectory=$WorkDirectory}
        [IO.File]::WriteAllText($preferences,($prefs | ConvertTo-Json),(New-Object Text.UTF8Encoding($false)))
        Write-Host ('PREPARED: '+$saved.sha+'; state: '+$statePath)
    } else {
        $saved=Read-ReleaseState $WorkDirectory
        Set-ReleasePolicyFields $saved
        if (Test-Path -LiteralPath (Join-Path $WorkDirectory 'source/server/site_passports.py')) { $saved.requiredSitePolicy=1 }
        $kitInfo=Join-Path $PSScriptRoot '../release-info.json'
        if ($Action -ne 'Status' -and (Test-Path -LiteralPath $kitInfo)) {
            $kitSha=(Get-Content -Raw -Encoding UTF8 $kitInfo | ConvertFrom-Json).source_sha
            if ($kitSha -cne $saved.sha) { Fail-Release 'NEW_KIT_REQUIRES_PREPARE' }
        }
        if ($Action -eq 'Check') {
            Invoke-ReleasePolicyCheck $WorkDirectory $saved -Full | Out-Null
            Invoke-ReleaseFinancialPolicy $WorkDirectory $saved
        } elseif ($Action -eq 'Status') {
            Write-Host ('Source: '+$saved.sha+'; delivery: '+$saved.commit+'; image: '+$saved.imageId)
            Write-Host ('Backup started: '+$saved.backupStartedAt+'; restore verified: '+$saved.verifiedAt)
            try { Assert-ReleaseBackup $saved;Write-Host 'Backup gate: PASS (hashes, 16 tables, config and age <=60 minutes)' } catch { Write-Host 'Backup gate: NOT READY; run Backup -WritesPaused, or -RefreshBackup after work resumed.' }
        } else {
            if (-not $WritesPaused) { Fail-Release 'CONFIRM_WRITES_PAUSED' }
            Test-ReleaseSource (Join-Path $WorkDirectory 'source') $saved.sha | Out-Null
            Assert-ReleaseRemote $saved.repository
            if ((Get-ReleaseImageId $saved.image) -cne $saved.imageId) { Fail-Release 'IMAGE_CHANGED_RUN_PREPARE' }
            if ($Action -eq 'Upgrade') {
                Invoke-ReleasePolicyCheck $WorkDirectory $saved -Full | Out-Null
                Set-ReleaseSitePolicy $WorkDirectory $saved
                Invoke-ReleaseFinancialPolicy $WorkDirectory $saved -Upgrade
                Write-Host 'POLICIES VERIFIED: no code published. Confirm publication separately.'
            } elseif ($Action -eq 'Backup') {
                Backup-Release $WorkDirectory $saved -Refresh:$RefreshBackup
                Write-Host 'BACKUP VERIFIED: PG17, all 16 tables, independent local restore.'
            } elseif ($Action -eq 'Publish') {
                if (-not $ConfirmDeployment) { Fail-Release 'EXPLICIT_DEPLOYMENT_CONFIRMATION_REQUIRED' }
                Publish-Release $WorkDirectory $saved
                Write-Host 'Code delivery sent. Check health source SHA before reopening writes.'
            } else {
                if (-not $ConfirmDeployment) { Fail-Release 'EXPLICIT_DEPLOYMENT_CONFIRMATION_REQUIRED' }
                Rollback-Release $WorkDirectory $saved
            }
        }
    }
} catch {
    $code=if ($_.Exception.Message -match 'KSU_RELEASE_[A-Z_]+') { $Matches[0] } else { 'KSU_RELEASE_OPERATION_FAILED' }
    if ($saved) { try { $saved.lastError=$code;Save-ReleaseState $WorkDirectory $saved } catch {} }
    $stage=if ($saved) { $saved.stage } else { 'preflight' }
    $safeDetail=''
    if ($_.Exception.Message -match 'stage=([a-zA-Z0-9_.-]+)') { $safeDetail+='; stage='+$Matches[1] }
    if ($_.Exception.Message -match 'sqlstate=([A-Z0-9]{5}|none)') { $safeDetail+='; sqlstate='+$Matches[1] }
    Write-Error ($Action+'/'+$stage+': '+$code+$safeDetail+'. State and private outputs retained; repeat the same action after correction. No automatic deployment or reset.') -ErrorAction Continue
    exit 1
} finally { if ($lock) { $lock.Dispose() } }

}

if ($LibraryOnly) { return }
Invoke-OwnerReleaseMain
 -or $editor -cnotmatch '^[A-Za-z0-9_-]{1,128}($s) {
    # Explicit accepted policy baseline, independent of candidate file presence.
    return $s.oldBuild -ceq 'c2428c8b301c61112b9bb93f98204fd9c4ffaa65'
}
function Assert-RollbackPolicy($Root,$s) {
    if (Use-CodeOnlyRollback $s) {
        $ready=Invoke-ReleasePolicyCheck $Root $s
        if ($ready.policy_state -ne 'installed') { Fail-Release 'ACCEPTED_SITE_POLICIES_MISSING' }
        Invoke-ReleaseFinancialPolicy $Root $s -CheckInstalled
    } else { Set-ReleaseSitePolicy $Root $s -Rollback }
}
function Rollback-Release($Root,$s) {
    $s.stage='rollback';Save-ReleaseState $Root $s
    $delivery=Join-Path $Root 'delivery'
    Invoke-ReleaseGit $delivery @('fetch','origin') | Out-Null
    $remote=(Invoke-ReleaseGit $delivery @('rev-parse','origin/master')).Text.Trim()
    if ($s.rollback -and $remote -eq $s.rollback) { Write-Host 'Rollback code already sent.';return }
    if ($remote -ceq $s.before -and -not $s.published) {
        # An upgrade can commit while subsequent publication is refused. Revert
        # only policies after the same backup/current-state gates; do not send code.
        Assert-RollbackPolicy $Root $s
        Ensure-ReleaseCurrentBackup $Root $s
        Write-Host 'Unpublished release cancelled: accepted policies retained; no code sent and no business rows restored.'
        return
    }
    if ($remote -cne $s.commit) { Fail-Release 'REMOTE_ADVANCED' }
    Export-ReleaseTree $delivery $s.before (Join-Path $Root 'rollback-source') $s.oldBuild
    Set-ReleasePolicyFields $s
    if ($s.requiredSitePolicy -eq 1) {
        Assert-RollbackPolicy $Root $s
        $s.rollbackBackup=$s.backupPath;$s.rollbackBackupStartedAt=$s.backupStartedAt
        Save-ReleaseState $Root $s
    }
    $backupValid=$false
    if ($s.rollbackBackup -and (Test-Path -LiteralPath $s.rollbackBackup)) {
        Get-ReleaseBackupPackage $s.rollbackBackup | Out-Null
        if ($s.rollbackBackupStartedAt) {
            $age=([DateTimeOffset]::UtcNow-[DateTimeOffset]::Parse($s.rollbackBackupStartedAt)).TotalMinutes
            $backupValid=$age -ge 0 -and $age -le 60
        }
    }
    if (-not $backupValid) {
        $directory=Join-Path $Root ('before-rollback-'+[Guid]::NewGuid().ToString('N'))
        $s.rollbackBackup=Join-Path $directory 'backup.ksubackup';$s.rollbackBackupStartedAt=[DateTimeOffset]::UtcNow.ToString('o');Save-ReleaseState $Root $s
        Invoke-ReleaseOwnerTool 'Invoke-ManagedPostgres.ps1' @('-Operation','backup','-Role','backup','-EnvFile',$s.backupEnv,'-OutputDirectory',$directory,'-Image',$s.imageId)
        Get-ReleaseBackupPackage $s.rollbackBackup | Out-Null
    }
    $head=(Invoke-ReleaseGit $delivery @('rev-parse','HEAD')).Text.Trim()
    if ($head -eq $s.commit) {
        Invoke-ReleaseGit $delivery @('revert','--no-edit',$s.commit) | Out-Null
    } elseif ((Invoke-ReleaseGit $delivery @('rev-parse','HEAD^')).Text.Trim() -cne $s.commit) { Fail-Release 'DELIVERY_CHANGED' }
    Invoke-ReleaseGit $delivery @('diff','--exit-code',$s.before,'HEAD','--','.') | Out-Null
    $s.rollback=(Invoke-ReleaseGit $delivery @('rev-parse','HEAD')).Text.Trim();Save-ReleaseState $Root $s
    Invoke-ReleaseGit $delivery @('push','origin',($s.rollback+':refs/heads/master')) | Out-Null
    Write-Host 'Previous code sent; current PostgreSQL data was not replaced.'
}

function Invoke-OwnerReleaseMain {
$preferences=Join-Path $env:LOCALAPPDATA 'INSTRAKT/owner-release-preferences.json'
$lock=$null
try {
    if ($Action -eq 'Prepare' -and -not $ExpectedSha) {
        $infoPath=Join-Path $PSScriptRoot '../release-info.json'
        if (Test-Path -LiteralPath $infoPath) {
            $info=Get-Content -Raw -Encoding UTF8 -LiteralPath $infoPath | ConvertFrom-Json
            $ExpectedSha=$info.source_sha;$ExpectedProductionSha=$info.production_base
        }
    }
    foreach ($program in @('git','docker')) { if (-not (Get-Command $program -ErrorAction SilentlyContinue)) { Fail-Release 'PREREQUISITE_MISSING' } }
    if (-not $WorkDirectory) {
        if ($Action -eq 'Prepare' -and $ExpectedSha -cmatch '^[a-f0-9]{40}$') { $WorkDirectory=Join-Path $env:LOCALAPPDATA ('INSTRAKT/Release-'+$ExpectedSha.Substring(0,12)) }
        elseif (Test-Path -LiteralPath $preferences) { $WorkDirectory=(Get-Content -Raw -Encoding UTF8 $preferences | ConvertFrom-Json).workDirectory }
        else { Fail-Release 'PREPARE_FIRST' }
    }
    $WorkDirectory=[IO.Path]::GetFullPath($WorkDirectory)
    if ((Test-Path -LiteralPath $WorkDirectory) -and -not (Test-Path -LiteralPath (Join-Path $WorkDirectory 'release-state.json'))) {
        $unexpected=@(Get-ChildItem -Force -LiteralPath $WorkDirectory | Where-Object { $_.Name -ne 'release.lock' })
        if ($unexpected.Count) { Fail-Release 'DIRECTORY_NOT_RELEASE_STATE' }
    }
    if (Test-Path -LiteralPath (Join-Path $WorkDirectory 'release-state.json')) { Read-ReleaseState $WorkDirectory | Out-Null }
    New-PrivateReleaseDirectory $WorkDirectory
    $lock=[IO.File]::Open((Join-Path $WorkDirectory 'release.lock'),[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
    $statePath=Join-Path $WorkDirectory 'release-state.json'
    if ($Action -eq 'Prepare') {
        if ($ExpectedSha -cnotmatch '^[a-f0-9]{40}$' -or $ExpectedProductionSha -cnotmatch '^[a-f0-9]{40}$') { Fail-Release 'FULL_SHA_REQUIRED' }
        if (-not $SourceDirectory) { $SourceDirectory=Join-Path $PSScriptRoot '../app-source' }
        $SourceDirectory=[IO.Path]::GetFullPath($SourceDirectory)
        Test-ReleaseSource $SourceDirectory $ExpectedSha | Out-Null
        Assert-ReleaseRemote $Repository
        Set-ReleaseAuthor $Repository
        if ((Invoke-ReleaseNative 'docker' @('info','--format','{{.OSType}}')).Text.Trim() -ne 'linux') { Fail-Release 'DOCKER_LINUX_REQUIRED' }
        $saved=if (Test-Path -LiteralPath $statePath) { Read-ReleaseState $WorkDirectory } else { $null }
        if ($saved -and ($saved.sha -cne $ExpectedSha -or $saved.oldBuild -cne $ExpectedProductionSha -or $saved.repository -cne $Repository -or $saved.origin -cne $Origin)) { Fail-Release 'STATE_OTHER_RELEASE' }
        $BackupEnv=Get-ReleaseEnv $BackupEnv $(if($saved){$saved.backupEnv}else{''}) $preferences
        if ((Invoke-ReleaseNative 'docker' @('image','inspect',$PgImage) -AllowFailure).Code -ne 0) {
            Write-Host 'Loading the approved pinned PG17 image before preparing code...'
            Invoke-ReleaseNative 'docker' @('pull',$PgImage) | Out-Null
        }
        if (-not $saved) {
            $health=Get-ReleaseHealth $Origin
            if ($health.build -cne $ExpectedProductionSha) { Fail-Release 'PRODUCTION_SHA_NOT_APPROVED' }
            Invoke-ReleaseGit $Repository @('fetch','origin') | Out-Null
            $before=(Invoke-ReleaseGit $Repository @('rev-parse','origin/master')).Text.Trim()
            $saved=New-ReleaseState $ExpectedSha $before $health.build $health.offline $Repository $Origin $BackupEnv
            Save-ReleaseState $WorkDirectory $saved
        }
        $saved.backupEnv=$BackupEnv
        Set-ReleasePolicyFields $saved
        $saved.requiredSitePolicy=if (Test-Path -LiteralPath (Join-Path $SourceDirectory 'server/site_passports.py')) { 1 } else { 0 }
        if ($saved.requiredSitePolicy -eq 1) {
            $saved.adminEnv=Get-ReleaseAdminEnv $AdminEnv $saved.adminEnv $BackupEnv
            $saved.adminEnvHash=(Get-FileHash $saved.adminEnv).Hash.ToLowerInvariant()
            Import-ReleaseBackup $WorkDirectory $saved $preferences
            Save-ReleaseState $WorkDirectory $saved
        }
        $source=Join-Path $WorkDirectory 'source'
        if (-not (Test-Path -LiteralPath $source)) {
            $attempt=$source+'.attempt-'+[Guid]::NewGuid().ToString('N')
            Copy-Item -LiteralPath $SourceDirectory -Destination $attempt -Recurse
            Test-ReleaseSource $attempt $ExpectedSha | Out-Null
            [IO.Directory]::Move($attempt,$source)
        }
        Test-ReleaseSource $source $ExpectedSha | Out-Null
        $saved.stage='previous-source';Save-ReleaseState $WorkDirectory $saved
        Export-ReleaseTree $saved.repository $saved.before (Join-Path $WorkDirectory 'before') $saved.oldBuild
        if ((Get-FileHash (Join-Path $source 'amvera.yml')).Hash -cne (Get-FileHash (Join-Path $WorkDirectory 'before/amvera.yml')).Hash) { Fail-Release 'AMVERA_CONFIGURATION_DIFFERS' }
        Prepare-ReleaseDelivery $WorkDirectory $saved
        Ensure-ReleaseImage $WorkDirectory $saved
        Invoke-ReleasePolicyCheck $WorkDirectory $saved -Full | Out-Null
        Invoke-ReleaseFinancialPolicy $WorkDirectory $saved
        $saved.stage='prepared';Save-ReleaseState $WorkDirectory $saved
        New-PrivateReleaseDirectory (Split-Path -Parent $preferences)
        $prefs=[pscustomobject]@{backupEnv=$BackupEnv;workDirectory=$WorkDirectory}
        [IO.File]::WriteAllText($preferences,($prefs | ConvertTo-Json),(New-Object Text.UTF8Encoding($false)))
        Write-Host ('PREPARED: '+$saved.sha+'; state: '+$statePath)
    } else {
        $saved=Read-ReleaseState $WorkDirectory
        Set-ReleasePolicyFields $saved
        if (Test-Path -LiteralPath (Join-Path $WorkDirectory 'source/server/site_passports.py')) { $saved.requiredSitePolicy=1 }
        $kitInfo=Join-Path $PSScriptRoot '../release-info.json'
        if ($Action -ne 'Status' -and (Test-Path -LiteralPath $kitInfo)) {
            $kitSha=(Get-Content -Raw -Encoding UTF8 $kitInfo | ConvertFrom-Json).source_sha
            if ($kitSha -cne $saved.sha) { Fail-Release 'NEW_KIT_REQUIRES_PREPARE' }
        }
        if ($Action -eq 'Check') {
            Invoke-ReleasePolicyCheck $WorkDirectory $saved -Full | Out-Null
            Invoke-ReleaseFinancialPolicy $WorkDirectory $saved
        } elseif ($Action -eq 'Status') {
            Write-Host ('Source: '+$saved.sha+'; delivery: '+$saved.commit+'; image: '+$saved.imageId)
            Write-Host ('Backup started: '+$saved.backupStartedAt+'; restore verified: '+$saved.verifiedAt)
            try { Assert-ReleaseBackup $saved;Write-Host 'Backup gate: PASS (hashes, 16 tables, config and age <=60 minutes)' } catch { Write-Host 'Backup gate: NOT READY; run Backup -WritesPaused, or -RefreshBackup after work resumed.' }
        } else {
            if (-not $WritesPaused) { Fail-Release 'CONFIRM_WRITES_PAUSED' }
            Test-ReleaseSource (Join-Path $WorkDirectory 'source') $saved.sha | Out-Null
            Assert-ReleaseRemote $saved.repository
            if ((Get-ReleaseImageId $saved.image) -cne $saved.imageId) { Fail-Release 'IMAGE_CHANGED_RUN_PREPARE' }
            if ($Action -eq 'Upgrade') {
                Invoke-ReleasePolicyCheck $WorkDirectory $saved -Full | Out-Null
                Set-ReleaseSitePolicy $WorkDirectory $saved
                Invoke-ReleaseFinancialPolicy $WorkDirectory $saved -Upgrade
                Write-Host 'POLICIES VERIFIED: no code published. Confirm publication separately.'
            } elseif ($Action -eq 'Backup') {
                Backup-Release $WorkDirectory $saved -Refresh:$RefreshBackup
                Write-Host 'BACKUP VERIFIED: PG17, all 16 tables, independent local restore.'
            } elseif ($Action -eq 'Publish') {
                if (-not $ConfirmDeployment) { Fail-Release 'EXPLICIT_DEPLOYMENT_CONFIRMATION_REQUIRED' }
                Publish-Release $WorkDirectory $saved
                Write-Host 'Code delivery sent. Check health source SHA before reopening writes.'
            } else {
                if (-not $ConfirmDeployment) { Fail-Release 'EXPLICIT_DEPLOYMENT_CONFIRMATION_REQUIRED' }
                Rollback-Release $WorkDirectory $saved
            }
        }
    }
} catch {
    $code=if ($_.Exception.Message -match 'KSU_RELEASE_[A-Z_]+') { $Matches[0] } else { 'KSU_RELEASE_OPERATION_FAILED' }
    if ($saved) { try { $saved.lastError=$code;Save-ReleaseState $WorkDirectory $saved } catch {} }
    $stage=if ($saved) { $saved.stage } else { 'preflight' }
    $safeDetail=''
    if ($_.Exception.Message -match 'stage=([a-zA-Z0-9_.-]+)') { $safeDetail+='; stage='+$Matches[1] }
    if ($_.Exception.Message -match 'sqlstate=([A-Z0-9]{5}|none)') { $safeDetail+='; sqlstate='+$Matches[1] }
    Write-Error ($Action+'/'+$stage+': '+$code+$safeDetail+'. State and private outputs retained; repeat the same action after correction. No automatic deployment or reset.') -ErrorAction Continue
    exit 1
} finally { if ($lock) { $lock.Dispose() } }

}

if ($LibraryOnly) { return }
Invoke-OwnerReleaseMain
 -or $owner -ceq $editor) { Fail-Release 'FINANCIAL_BINDINGS_INVALID' }
        if (-not @($accounts|Where-Object {$_.id -ceq $owner -and $_.role -eq 'manager'}).Count -or -not @($accounts|Where-Object {$_.id -ceq $editor -and $_.role -eq 'inspector'}).Count) { Fail-Release 'FINANCIAL_BINDING_ACCOUNT_MISMATCH' }
        if ((Read-Host 'Confirm these two permanent account IDs: type YES') -cne 'YES') { Fail-Release 'FINANCIAL_BINDINGS_NOT_CONFIRMED' }
        [IO.File]::WriteAllText($bindings,(@{owner=$owner;editor=$editor}|ConvertTo-Json),(New-Object Text.UTF8Encoding($false)))
    }
    $hash=(Get-FileHash $bindings).Hash
    if ($s.PSObject.Properties['financialBindingsHash'] -and $s.financialBindingsHash -cne $hash) { Fail-Release 'FINANCIAL_BINDINGS_CHANGED' }
    $op=if ($Upgrade) {'upgrade-statements'} else {'check-statements'}
    $output=Join-Path $Root ('financial-'+[Guid]::NewGuid().ToString('N'))
    if ($Upgrade) { Assert-ReleaseBackupCurrent $Root $s }
    Invoke-ReleaseOwnerTool 'Invoke-ManagedPostgres.ps1' @('-Operation',$op,'-Role','admin','-EnvFile',$s.adminEnv,'-Source',$bindings,'-OutputDirectory',$output,'-Image',$s.imageId)
    $report=Get-Content -Raw -Encoding UTF8 (Join-Path $output 'statement-policy.json')|ConvertFrom-Json
    if (-not $report.ready -or -not $report.bindings_valid -or (($Upgrade -or $CheckInstalled) -and -not $report.installed)) { Fail-Release 'FINANCIAL_POLICY_NOT_READY' }
    if (-not $s.PSObject.Properties['financialBindingsHash']) {$s|Add-Member -NotePropertyName financialBindingsHash -NotePropertyValue $hash}
    Save-ReleaseState $Root $s
}

function Use-CodeOnlyRollback($s) {
    # Explicit accepted policy baseline, independent of candidate file presence.
    return $s.oldBuild -ceq 'c2428c8b301c61112b9bb93f98204fd9c4ffaa65'
}
function Assert-RollbackPolicy($Root,$s) {
    if (Use-CodeOnlyRollback $s) {
        $ready=Invoke-ReleasePolicyCheck $Root $s
        if ($ready.policy_state -ne 'installed') { Fail-Release 'ACCEPTED_SITE_POLICIES_MISSING' }
        Invoke-ReleaseFinancialPolicy $Root $s -CheckInstalled
    } else { Set-ReleaseSitePolicy $Root $s -Rollback }
}
function Rollback-Release($Root,$s) {
    $s.stage='rollback';Save-ReleaseState $Root $s
    $delivery=Join-Path $Root 'delivery'
    Invoke-ReleaseGit $delivery @('fetch','origin') | Out-Null
    $remote=(Invoke-ReleaseGit $delivery @('rev-parse','origin/master')).Text.Trim()
    if ($s.rollback -and $remote -eq $s.rollback) { Write-Host 'Rollback code already sent.';return }
    if ($remote -ceq $s.before -and -not $s.published) {
        # An upgrade can commit while subsequent publication is refused. Revert
        # only policies after the same backup/current-state gates; do not send code.
        Assert-RollbackPolicy $Root $s
        Ensure-ReleaseCurrentBackup $Root $s
        Write-Host 'Unpublished release cancelled: accepted policies retained; no code sent and no business rows restored.'
        return
    }
    if ($remote -cne $s.commit) { Fail-Release 'REMOTE_ADVANCED' }
    Export-ReleaseTree $delivery $s.before (Join-Path $Root 'rollback-source') $s.oldBuild
    Set-ReleasePolicyFields $s
    if ($s.requiredSitePolicy -eq 1) {
        Assert-RollbackPolicy $Root $s
        $s.rollbackBackup=$s.backupPath;$s.rollbackBackupStartedAt=$s.backupStartedAt
        Save-ReleaseState $Root $s
    }
    $backupValid=$false
    if ($s.rollbackBackup -and (Test-Path -LiteralPath $s.rollbackBackup)) {
        Get-ReleaseBackupPackage $s.rollbackBackup | Out-Null
        if ($s.rollbackBackupStartedAt) {
            $age=([DateTimeOffset]::UtcNow-[DateTimeOffset]::Parse($s.rollbackBackupStartedAt)).TotalMinutes
            $backupValid=$age -ge 0 -and $age -le 60
        }
    }
    if (-not $backupValid) {
        $directory=Join-Path $Root ('before-rollback-'+[Guid]::NewGuid().ToString('N'))
        $s.rollbackBackup=Join-Path $directory 'backup.ksubackup';$s.rollbackBackupStartedAt=[DateTimeOffset]::UtcNow.ToString('o');Save-ReleaseState $Root $s
        Invoke-ReleaseOwnerTool 'Invoke-ManagedPostgres.ps1' @('-Operation','backup','-Role','backup','-EnvFile',$s.backupEnv,'-OutputDirectory',$directory,'-Image',$s.imageId)
        Get-ReleaseBackupPackage $s.rollbackBackup | Out-Null
    }
    $head=(Invoke-ReleaseGit $delivery @('rev-parse','HEAD')).Text.Trim()
    if ($head -eq $s.commit) {
        Invoke-ReleaseGit $delivery @('revert','--no-edit',$s.commit) | Out-Null
    } elseif ((Invoke-ReleaseGit $delivery @('rev-parse','HEAD^')).Text.Trim() -cne $s.commit) { Fail-Release 'DELIVERY_CHANGED' }
    Invoke-ReleaseGit $delivery @('diff','--exit-code',$s.before,'HEAD','--','.') | Out-Null
    $s.rollback=(Invoke-ReleaseGit $delivery @('rev-parse','HEAD')).Text.Trim();Save-ReleaseState $Root $s
    Invoke-ReleaseGit $delivery @('push','origin',($s.rollback+':refs/heads/master')) | Out-Null
    Write-Host 'Previous code sent; current PostgreSQL data was not replaced.'
}

function Invoke-OwnerReleaseMain {
$preferences=Join-Path $env:LOCALAPPDATA 'INSTRAKT/owner-release-preferences.json'
$lock=$null
try {
    if ($Action -eq 'Prepare' -and -not $ExpectedSha) {
        $infoPath=Join-Path $PSScriptRoot '../release-info.json'
        if (Test-Path -LiteralPath $infoPath) {
            $info=Get-Content -Raw -Encoding UTF8 -LiteralPath $infoPath | ConvertFrom-Json
            $ExpectedSha=$info.source_sha;$ExpectedProductionSha=$info.production_base
        }
    }
    foreach ($program in @('git','docker')) { if (-not (Get-Command $program -ErrorAction SilentlyContinue)) { Fail-Release 'PREREQUISITE_MISSING' } }
    if (-not $WorkDirectory) {
        if ($Action -eq 'Prepare' -and $ExpectedSha -cmatch '^[a-f0-9]{40}$') { $WorkDirectory=Join-Path $env:LOCALAPPDATA ('INSTRAKT/Release-'+$ExpectedSha.Substring(0,12)) }
        elseif (Test-Path -LiteralPath $preferences) { $WorkDirectory=(Get-Content -Raw -Encoding UTF8 $preferences | ConvertFrom-Json).workDirectory }
        else { Fail-Release 'PREPARE_FIRST' }
    }
    $WorkDirectory=[IO.Path]::GetFullPath($WorkDirectory)
    if ((Test-Path -LiteralPath $WorkDirectory) -and -not (Test-Path -LiteralPath (Join-Path $WorkDirectory 'release-state.json'))) {
        $unexpected=@(Get-ChildItem -Force -LiteralPath $WorkDirectory | Where-Object { $_.Name -ne 'release.lock' })
        if ($unexpected.Count) { Fail-Release 'DIRECTORY_NOT_RELEASE_STATE' }
    }
    if (Test-Path -LiteralPath (Join-Path $WorkDirectory 'release-state.json')) { Read-ReleaseState $WorkDirectory | Out-Null }
    New-PrivateReleaseDirectory $WorkDirectory
    $lock=[IO.File]::Open((Join-Path $WorkDirectory 'release.lock'),[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
    $statePath=Join-Path $WorkDirectory 'release-state.json'
    if ($Action -eq 'Prepare') {
        if ($ExpectedSha -cnotmatch '^[a-f0-9]{40}$' -or $ExpectedProductionSha -cnotmatch '^[a-f0-9]{40}$') { Fail-Release 'FULL_SHA_REQUIRED' }
        if (-not $SourceDirectory) { $SourceDirectory=Join-Path $PSScriptRoot '../app-source' }
        $SourceDirectory=[IO.Path]::GetFullPath($SourceDirectory)
        Test-ReleaseSource $SourceDirectory $ExpectedSha | Out-Null
        Assert-ReleaseRemote $Repository
        Set-ReleaseAuthor $Repository
        if ((Invoke-ReleaseNative 'docker' @('info','--format','{{.OSType}}')).Text.Trim() -ne 'linux') { Fail-Release 'DOCKER_LINUX_REQUIRED' }
        $saved=if (Test-Path -LiteralPath $statePath) { Read-ReleaseState $WorkDirectory } else { $null }
        if ($saved -and ($saved.sha -cne $ExpectedSha -or $saved.oldBuild -cne $ExpectedProductionSha -or $saved.repository -cne $Repository -or $saved.origin -cne $Origin)) { Fail-Release 'STATE_OTHER_RELEASE' }
        $BackupEnv=Get-ReleaseEnv $BackupEnv $(if($saved){$saved.backupEnv}else{''}) $preferences
        if ((Invoke-ReleaseNative 'docker' @('image','inspect',$PgImage) -AllowFailure).Code -ne 0) {
            Write-Host 'Loading the approved pinned PG17 image before preparing code...'
            Invoke-ReleaseNative 'docker' @('pull',$PgImage) | Out-Null
        }
        if (-not $saved) {
            $health=Get-ReleaseHealth $Origin
            if ($health.build -cne $ExpectedProductionSha) { Fail-Release 'PRODUCTION_SHA_NOT_APPROVED' }
            Invoke-ReleaseGit $Repository @('fetch','origin') | Out-Null
            $before=(Invoke-ReleaseGit $Repository @('rev-parse','origin/master')).Text.Trim()
            $saved=New-ReleaseState $ExpectedSha $before $health.build $health.offline $Repository $Origin $BackupEnv
            Save-ReleaseState $WorkDirectory $saved
        }
        $saved.backupEnv=$BackupEnv
        Set-ReleasePolicyFields $saved
        $saved.requiredSitePolicy=if (Test-Path -LiteralPath (Join-Path $SourceDirectory 'server/site_passports.py')) { 1 } else { 0 }
        if ($saved.requiredSitePolicy -eq 1) {
            $saved.adminEnv=Get-ReleaseAdminEnv $AdminEnv $saved.adminEnv $BackupEnv
            $saved.adminEnvHash=(Get-FileHash $saved.adminEnv).Hash.ToLowerInvariant()
            Import-ReleaseBackup $WorkDirectory $saved $preferences
            Save-ReleaseState $WorkDirectory $saved
        }
        $source=Join-Path $WorkDirectory 'source'
        if (-not (Test-Path -LiteralPath $source)) {
            $attempt=$source+'.attempt-'+[Guid]::NewGuid().ToString('N')
            Copy-Item -LiteralPath $SourceDirectory -Destination $attempt -Recurse
            Test-ReleaseSource $attempt $ExpectedSha | Out-Null
            [IO.Directory]::Move($attempt,$source)
        }
        Test-ReleaseSource $source $ExpectedSha | Out-Null
        $saved.stage='previous-source';Save-ReleaseState $WorkDirectory $saved
        Export-ReleaseTree $saved.repository $saved.before (Join-Path $WorkDirectory 'before') $saved.oldBuild
        if ((Get-FileHash (Join-Path $source 'amvera.yml')).Hash -cne (Get-FileHash (Join-Path $WorkDirectory 'before/amvera.yml')).Hash) { Fail-Release 'AMVERA_CONFIGURATION_DIFFERS' }
        Prepare-ReleaseDelivery $WorkDirectory $saved
        Ensure-ReleaseImage $WorkDirectory $saved
        Invoke-ReleasePolicyCheck $WorkDirectory $saved -Full | Out-Null
        Invoke-ReleaseFinancialPolicy $WorkDirectory $saved
        $saved.stage='prepared';Save-ReleaseState $WorkDirectory $saved
        New-PrivateReleaseDirectory (Split-Path -Parent $preferences)
        $prefs=[pscustomobject]@{backupEnv=$BackupEnv;workDirectory=$WorkDirectory}
        [IO.File]::WriteAllText($preferences,($prefs | ConvertTo-Json),(New-Object Text.UTF8Encoding($false)))
        Write-Host ('PREPARED: '+$saved.sha+'; state: '+$statePath)
    } else {
        $saved=Read-ReleaseState $WorkDirectory
        Set-ReleasePolicyFields $saved
        if (Test-Path -LiteralPath (Join-Path $WorkDirectory 'source/server/site_passports.py')) { $saved.requiredSitePolicy=1 }
        $kitInfo=Join-Path $PSScriptRoot '../release-info.json'
        if ($Action -ne 'Status' -and (Test-Path -LiteralPath $kitInfo)) {
            $kitSha=(Get-Content -Raw -Encoding UTF8 $kitInfo | ConvertFrom-Json).source_sha
            if ($kitSha -cne $saved.sha) { Fail-Release 'NEW_KIT_REQUIRES_PREPARE' }
        }
        if ($Action -eq 'Check') {
            Invoke-ReleasePolicyCheck $WorkDirectory $saved -Full | Out-Null
            Invoke-ReleaseFinancialPolicy $WorkDirectory $saved
        } elseif ($Action -eq 'Status') {
            Write-Host ('Source: '+$saved.sha+'; delivery: '+$saved.commit+'; image: '+$saved.imageId)
            Write-Host ('Backup started: '+$saved.backupStartedAt+'; restore verified: '+$saved.verifiedAt)
            try { Assert-ReleaseBackup $saved;Write-Host 'Backup gate: PASS (hashes, 16 tables, config and age <=60 minutes)' } catch { Write-Host 'Backup gate: NOT READY; run Backup -WritesPaused, or -RefreshBackup after work resumed.' }
        } else {
            if (-not $WritesPaused) { Fail-Release 'CONFIRM_WRITES_PAUSED' }
            Test-ReleaseSource (Join-Path $WorkDirectory 'source') $saved.sha | Out-Null
            Assert-ReleaseRemote $saved.repository
            if ((Get-ReleaseImageId $saved.image) -cne $saved.imageId) { Fail-Release 'IMAGE_CHANGED_RUN_PREPARE' }
            if ($Action -eq 'Upgrade') {
                Invoke-ReleasePolicyCheck $WorkDirectory $saved -Full | Out-Null
                Set-ReleaseSitePolicy $WorkDirectory $saved
                Invoke-ReleaseFinancialPolicy $WorkDirectory $saved -Upgrade
                Write-Host 'POLICIES VERIFIED: no code published. Confirm publication separately.'
            } elseif ($Action -eq 'Backup') {
                Backup-Release $WorkDirectory $saved -Refresh:$RefreshBackup
                Write-Host 'BACKUP VERIFIED: PG17, all 16 tables, independent local restore.'
            } elseif ($Action -eq 'Publish') {
                if (-not $ConfirmDeployment) { Fail-Release 'EXPLICIT_DEPLOYMENT_CONFIRMATION_REQUIRED' }
                Publish-Release $WorkDirectory $saved
                Write-Host 'Code delivery sent. Check health source SHA before reopening writes.'
            } else {
                if (-not $ConfirmDeployment) { Fail-Release 'EXPLICIT_DEPLOYMENT_CONFIRMATION_REQUIRED' }
                Rollback-Release $WorkDirectory $saved
            }
        }
    }
} catch {
    $code=if ($_.Exception.Message -match 'KSU_RELEASE_[A-Z_]+') { $Matches[0] } else { 'KSU_RELEASE_OPERATION_FAILED' }
    if ($saved) { try { $saved.lastError=$code;Save-ReleaseState $WorkDirectory $saved } catch {} }
    $stage=if ($saved) { $saved.stage } else { 'preflight' }
    $safeDetail=''
    if ($_.Exception.Message -match 'stage=([a-zA-Z0-9_.-]+)') { $safeDetail+='; stage='+$Matches[1] }
    if ($_.Exception.Message -match 'sqlstate=([A-Z0-9]{5}|none)') { $safeDetail+='; sqlstate='+$Matches[1] }
    Write-Error ($Action+'/'+$stage+': '+$code+$safeDetail+'. State and private outputs retained; repeat the same action after correction. No automatic deployment or reset.') -ErrorAction Continue
    exit 1
} finally { if ($lock) { $lock.Dispose() } }

}

if ($LibraryOnly) { return }
Invoke-OwnerReleaseMain
