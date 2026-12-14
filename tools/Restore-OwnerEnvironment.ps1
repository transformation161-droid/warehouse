# Windows PowerShell 5.1. Local recovery only: no deployment, reset, DDL or production login.
[CmdletBinding()]
param(
 [ValidateSet('Setup','Status','Backup','Access')][string]$Mode='Setup',
 [string]$CurrentDirectory='C:\KSU-Current',
 [string]$PrivateDirectory='C:\KSU-private',
 [switch]$LibraryOnly
)
$ErrorActionPreference='Stop'
$script:RecoveryBundle=$PSScriptRoot
$script:RecoveryProduction='c2428c8b301c61112b9bb93f98204fd9c4ffaa65'
$script:RecoveryOrigin='https://instrakt-ksu-control-kiyanish.msk1.amvera.tech'
$script:RecoveryRemote='https://git.msk1.amvera.ru/kiyanish/instrakt-ksu-control'
$script:RecoveryPgImage='postgres:17-bookworm@sha256:839fbb5a4942a7758dd93e18b42ea5649807491a0545b5eeeb8f0b8bb11857a5'
$script:RecoveryImage='ksu-managed:owner-c2428c8b301c'
$script:RecoveryUtf8=New-Object Text.UTF8Encoding($false)
function Stop-Recovery([string]$Code) { throw ('KSU_RECOVERY_'+$Code) }
function Write-RecoveryJson($Path,$Value) {
 $temp=$Path+'.'+[Guid]::NewGuid().ToString('N')
 [IO.File]::WriteAllText($temp,($Value | ConvertTo-Json -Depth 12),$script:RecoveryUtf8)
 if(Test-Path -LiteralPath $Path) {
  $old=$Path+'.previous'
  if(Test-Path -LiteralPath $old){Stop-Recovery 'PREVIOUS_FILE_EXISTS'}
  [IO.File]::Replace($temp,$Path,$old);[IO.File]::Delete($old)
 }else{[IO.File]::Move($temp,$Path)}
}
function Assert-RecoveryPath([string]$Path) {
 $next=[IO.Path]::GetFullPath($Path)
 while($next){
  if(Test-Path -LiteralPath $next){
   if((Get-Item -Force -LiteralPath $next).Attributes -band [IO.FileAttributes]::ReparsePoint){Stop-Recovery 'REPARSE_PATH'}
   if(Test-Path -LiteralPath (Join-Path $next '.git')){Stop-Recovery 'PRIVATE_PATH_IN_GIT'}
  }
  $parent=Split-Path -Parent $next;if($parent -eq $next){break};$next=$parent
 }
}
function Set-RecoveryDacl([string]$Path) {
 try{
  $d=New-Object IO.DirectoryInfo([IO.Path]::GetFullPath($Path))
  if(-not $d.Exists -or ($d.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'not regular'}
  $sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
  $acl=New-Object Security.AccessControl.DirectorySecurity
  $acl.SetAccessRuleProtection($true,$false)
  $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow')))
  if($PSVersionTable.PSEdition -eq 'Desktop'){
   [IO.Directory]::SetAccessControl($d.FullName,$acl)
   $actual=[IO.Directory]::GetAccessControl($d.FullName,[Security.AccessControl.AccessControlSections]::Access)
  }else{
   [IO.FileSystemAclExtensions]::SetAccessControl($d,$acl)
   $actual=[IO.FileSystemAclExtensions]::GetAccessControl($d,[Security.AccessControl.AccessControlSections]::Access)
  }
  $rules=@($actual.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]))
  if(-not $actual.AreAccessRulesProtected -or $rules.Count -ne 1 -or $rules[0].IdentityReference.Value -cne $sid.Value -or
   $rules[0].FileSystemRights -ne [Security.AccessControl.FileSystemRights]::FullControl -or $rules[0].IsInherited -or
   $rules[0].AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow -or
   $rules[0].InheritanceFlags -ne ([Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [Security.AccessControl.InheritanceFlags]::ObjectInherit) -or
   $rules[0].PropagationFlags -ne [Security.AccessControl.PropagationFlags]::None){throw 'verification'}
 }catch{Stop-Recovery ('ACL_FAILED type='+$_.Exception.GetBaseException().GetType().Name)}
}
function Claim-RecoveryDirectory([string]$Path,[string]$Kind) {
 $full=[IO.Path]::GetFullPath($Path)
 if($full.TrimEnd('\') -eq ([IO.Path]::GetPathRoot($full)).TrimEnd('\')){Stop-Recovery 'ROOT_DIRECTORY_FORBIDDEN'}
 Assert-RecoveryPath $full
 $marker=Join-Path $full '.ksu-recovery-directory.json'
 $sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
 if(Test-Path -LiteralPath $full){
  if(-not (Test-Path -LiteralPath $marker)){
   if(@(Get-ChildItem -Force -LiteralPath $full).Count){Stop-Recovery 'DIRECTORY_OCCUPIED_KEEP_EXISTING_FILES'}
  }else{
   $m=Get-Content -Raw -Encoding UTF8 -LiteralPath $marker | ConvertFrom-Json
   if($m.format -ne 'ksu-owner-recovery-v1' -or $m.kind -cne $Kind -or $m.sid -cne $sid){Stop-Recovery 'DIRECTORY_BELONGS_TO_ANOTHER_SETUP'}
   # Refuse explicit foreign ACLs/reparse entries before touching any existing secrets.
   foreach($entry in @(Get-ChildItem -LiteralPath $full -Recurse -Force)){
    if($entry.Attributes -band [IO.FileAttributes]::ReparsePoint){Stop-Recovery 'REPARSE_PATH'}
    $rules=@((Get-Acl -LiteralPath $entry.FullName).GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]))
    if(@($rules | Where-Object {$_.IdentityReference.Value -cne $sid}).Count){Stop-Recovery 'EXISTING_CHILD_ACL_NOT_PRIVATE'}
   }
  }
 }else{[IO.Directory]::CreateDirectory($full) | Out-Null}
 Set-RecoveryDacl $full
 if(-not (Test-Path -LiteralPath $marker)){Write-RecoveryJson $marker @{format='ksu-owner-recovery-v1';kind=$Kind;sid=$sid}}
 return $full
}
function Invoke-RecoveryNative([string]$Exe,[string[]]$Arguments,[switch]$AllowFailure) {
 $ErrorActionPreference='Continue'
 $output=@(& $Exe @Arguments 2>&1);$code=$LASTEXITCODE
 if($code -ne 0 -and -not $AllowFailure){Stop-Recovery ('NATIVE_FAILED exit='+$code+' tool='+[IO.Path]::GetFileName($Exe))}
 [pscustomobject]@{Code=$code;Text=(($output | ForEach-Object {$_.ToString()}) -join [Environment]::NewLine)}
}
function Find-RecoveryExecutable([string]$Name,[string[]]$Candidates) {
 $cmd=Get-Command ($Name+'.exe') -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
 $paths=@();if($cmd){$paths+=@($cmd.Source)};$paths+=@($Candidates)
 foreach($path in $paths){if($path -and (Test-Path -LiteralPath $path -PathType Leaf)){return [IO.Path]::GetFullPath($path)}}
 Stop-Recovery ('COMPONENT_MISSING_'+$Name.ToUpperInvariant())
}
function Test-RecoveryComponents {
 if($env:OS -ne 'Windows_NT' -or $PSVersionTable.PSVersion -lt [Version]'5.1'){Stop-Recovery 'WINDOWS_POWERSHELL_51_REQUIRED'}
 $script:RecoveryGit=Find-RecoveryExecutable 'git' @('C:\Program Files\Git\cmd\git.exe',(Join-Path $env:LOCALAPPDATA 'Programs\Git\cmd\git.exe'))
 $script:RecoveryDocker=Find-RecoveryExecutable 'docker' @('C:\Program Files\Docker\Docker\resources\bin\docker.exe')
 foreach($exe in @($script:RecoveryGit,$script:RecoveryDocker)){
  $env:PATH=(Split-Path -Parent $exe)+';'+$env:PATH
  Invoke-RecoveryNative $exe @('--version') | Out-Null
 }
 $engine=Invoke-RecoveryNative $script:RecoveryDocker @('info','--format','{{.OSType}}') -AllowFailure
 if($engine.Code -ne 0){
  $desktop='C:\Program Files\Docker\Docker\Docker Desktop.exe'
  if(Test-Path -LiteralPath $desktop){Start-Process -FilePath $desktop | Out-Null}
  for($n=0;$n -lt 60 -and $engine.Code -ne 0;$n++){Start-Sleep -Seconds 2;$engine=Invoke-RecoveryNative $script:RecoveryDocker @('info','--format','{{.OSType}}') -AllowFailure}
 }
 if($engine.Code -ne 0){Stop-Recovery 'DOCKER_DESKTOP_NOT_READY_OR_ACCESS_DENIED'}
 if($engine.Text.Trim() -cne 'linux'){Stop-Recovery 'DOCKER_LINUX_CONTAINERS_REQUIRED'}
 $script:RecoveryShell=Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
}
function Test-RecoveryHealth {
 [Net.ServicePointManager]::SecurityProtocol=[Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
 try{$h=Invoke-RestMethod -Uri ($script:RecoveryOrigin+'/api/health') -TimeoutSec 20}catch{Stop-Recovery 'HEALTH_UNREACHABLE_NO_PRODUCTION_CHANGE'}
 if($h.status -ne 'ok' -or $h.backend -ne 'postgresql' -or $h.build -cne $script:RecoveryProduction -or $h.offline -ne 'off'){Stop-Recovery 'PRODUCTION_DIFFERS_FROM_ACCEPTED_SHA'}
 return $h
}
function Test-RecoveryBundle([string]$Root) {
 $manifest=Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $Root 'kit-manifest.json') | ConvertFrom-Json
 if($manifest.format -ne 'ksu-owner-recovery-v1' -or $manifest.production_sha -cne $script:RecoveryProduction){Stop-Recovery 'KIT_IDENTITY_INVALID'}
 foreach($f in $manifest.files.PSObject.Properties){
  if($f.Name -notmatch '^[A-Za-z0-9_./-]+$' -or $f.Name -match '(^|/)\.\.(/|$)' -or $f.Name.StartsWith('/')){Stop-Recovery 'KIT_PATH_INVALID'}
  $file=Join-Path $Root $f.Name
  if(-not (Test-Path -LiteralPath $file -PathType Leaf) -or (Get-Item -Force -LiteralPath $file).Attributes -band [IO.FileAttributes]::ReparsePoint){Stop-Recovery 'KIT_FILE_MISSING_OR_REPARSE'}
  if((Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash.ToLowerInvariant() -cne $f.Value){Stop-Recovery 'KIT_CHECKSUM_FAILED'}
 }
 return $manifest
}
function Install-RecoveryBundle($From,$To,$Manifest) {
 foreach($f in $Manifest.files.PSObject.Properties){
  $destination=Join-Path $To $f.Name
  if(Test-Path -LiteralPath $destination){
   if((Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash.ToLowerInvariant() -cne $f.Value){Stop-Recovery 'EXISTING_KIT_CHANGED'}
  }else{
   [IO.Directory]::CreateDirectory((Split-Path -Parent $destination)) | Out-Null
   [IO.File]::Copy((Join-Path $From $f.Name),$destination,$false)
  }
 }
 $target=Join-Path $To 'kit-manifest.json'
 if(-not (Test-Path -LiteralPath $target)){[IO.File]::Copy((Join-Path $From 'kit-manifest.json'),$target,$false)}
 Test-RecoveryBundle $To | Out-Null
}
function Invoke-RecoveryGit([string]$Repo,[string[]]$Arguments,[switch]$AllowFailure){
 $argsList=@('-c','core.autocrlf=false','-c','core.eol=lf')
 if($Repo){$argsList+=@('-C',$Repo)}
 Invoke-RecoveryNative $script:RecoveryGit ($argsList+$Arguments) -AllowFailure:$AllowFailure
}
function Ensure-RecoveryDelivery($Root) {
 $repo=Join-Path $Root 'delivery'
 if(-not (Test-Path -LiteralPath $repo)){
  Write-Host 'Чтение существующего Git Amvera. При запросе Git введите актуальный доступ Amvera; не пароль приложения.'
  Invoke-RecoveryGit '' @('clone','--no-checkout','--single-branch','--branch','master',$script:RecoveryRemote,$repo) | Out-Null
 }
 $remote=(Invoke-RecoveryGit $repo @('remote','get-url','origin')).Text.Trim().TrimEnd('/')
 if($remote -cne $script:RecoveryRemote){Stop-Recovery 'DELIVERY_REMOTE_NOT_APPROVED'}
 $dirty=(Invoke-RecoveryGit $repo @('status','--porcelain')).Text.Trim()
 # A clone --no-checkout has deletions until its first checkout.
 $stamp=Join-Path $Root 'delivery-verified.json'
 if(Test-Path -LiteralPath $stamp){
  if($dirty){Stop-Recovery 'DELIVERY_HAS_LOCAL_CHANGES'}
  $old=Get-Content -Raw -LiteralPath $stamp | ConvertFrom-Json
  if((Invoke-RecoveryGit $repo @('rev-parse','HEAD')).Text.Trim() -cne $old.commit){Stop-Recovery 'DELIVERY_HEAD_CHANGED'}
 }else{
  Invoke-RecoveryGit $repo @('checkout','master') | Out-Null
 }
 Set-ReleaseAuthor $repo
 $commit=(Invoke-RecoveryGit $repo @('rev-parse','HEAD')).Text.Trim()
 # Existing production tooling verifies manifest, exact LF bytes and all source files.
 Export-ReleaseTree $repo $commit (Join-Path $Root ('delivery-check-'+$commit)) $script:RecoveryProduction
 Write-RecoveryJson $stamp @{commit=$commit;production_sha=$script:RecoveryProduction;remote=$script:RecoveryRemote}
 return $commit
}
function Ensure-RecoveryImage($Root) {
 $image=Invoke-RecoveryNative $script:RecoveryDocker @('image','inspect','--format','{{.Id}}',$script:RecoveryImage) -AllowFailure
 if($image.Code -ne 0){
  Invoke-RecoveryNative $script:RecoveryDocker @('build','--tag',$script:RecoveryImage,'--file',(Join-Path $Root 'source\Dockerfile.managed-postgres'),(Join-Path $Root 'source')) | Out-Null
  $image=Invoke-RecoveryNative $script:RecoveryDocker @('image','inspect','--format','{{.Id}}',$script:RecoveryImage)
 }
 $id=$image.Text.Trim()
 if($id -cnotmatch '^sha256:[a-f0-9]{64}$'){Stop-Recovery 'IMAGE_ID_INVALID'}
 $sha=(Invoke-RecoveryNative $script:RecoveryDocker @('run','--rm','--pull','never','--network','none','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--entrypoint','cat',$id,'/app/RELEASE_SHA')).Text.Trim()
 $labels=(Invoke-RecoveryNative $script:RecoveryDocker @('image','inspect','--format','{{json .Config.Labels}}',$id)).Text | ConvertFrom-Json
 if($sha -cne $script:RecoveryProduction -or $labels.'org.opencontainers.image.revision' -cne $script:RecoveryProduction){Stop-Recovery 'IMAGE_BUILD_MISMATCH'}
 $probe=Invoke-RecoveryNative $script:RecoveryDocker @('run','--rm','--pull','never','--network','none','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--entrypoint','python',$id,'-c',"import os,tempfile; assert os.getuid()==10001; print('LOCAL_IMAGE_OK')")
 if($probe.Text.Trim() -cne 'LOCAL_IMAGE_OK'){Stop-Recovery 'LOCAL_IMAGE_CHECK_FAILED'}
 Invoke-RecoveryNative $script:RecoveryDocker @('pull',$script:RecoveryPgImage) | Out-Null
 return $id
}
function Quote-RecoveryPg([string]$Value){
 if($Value.IndexOfAny(@([char]0,[char]10,[char]13)) -ge 0){Stop-Recovery 'INVALID_CREDENTIAL_CHARACTERS'}
 return "'"+$Value.Replace('\','\\').Replace("'","\'")+"'"
}
function Get-RecoveryAccess($Private,[switch]$Replace) {
 $vault=Join-Path $Private 'vault';[IO.Directory]::CreateDirectory($vault) | Out-Null
 $metaFile=Join-Path $vault 'access.json'
 if((Test-Path -LiteralPath $metaFile) -and -not $Replace){
  $meta=Get-Content -Raw -Encoding UTF8 -LiteralPath $metaFile | ConvertFrom-Json
  foreach($role in @('backup','admin')){if(-not (Test-Path -LiteralPath (Join-Path $vault ($role+'.clixml')))){Stop-Recovery 'ACCESS_VAULT_INCOMPLETE'}}
  return $meta
 }
 Write-Host 'Реквизиты берите из действующей PostgreSQL Amvera или актуальной приватной записи. Старые тестовые файлы не используются.'
 $hostName=(Read-Host 'Внешний DNS-адрес PostgreSQL без https и порта').Trim().ToLowerInvariant()
 if($hostName -notmatch '^(?=.{1,253}$)([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z0-9]([a-z0-9-]*[a-z0-9])?$' -or $hostName -match '(^|\.)localhost$|\.invalid$'){Stop-Recovery 'EXTERNAL_HOST_INVALID'}
 $database=(Read-Host 'Имя действующей базы PostgreSQL').Trim()
 if(-not $database -or $database.Length -gt 120){Stop-Recovery 'DATABASE_NAME_REQUIRED'}
 foreach($role in @('backup','admin')){
  $password=Read-Host ('Текущий служебный пароль ksu_'+$role+' (ввод скрыт)') -AsSecureString
  if(-not $password.Length){Stop-Recovery 'SERVICE_PASSWORD_REQUIRED'}
  $credential=New-Object Management.Automation.PSCredential(('ksu_'+$role),$password)
  $credential | Export-Clixml -LiteralPath (Join-Path $vault ($role+'.clixml'))
 }
 $login=(Read-Host 'Логин руководителя приложения (не служебная роль PostgreSQL)').Trim()
 if(-not $login -or $login.Length -gt 120){Stop-Recovery 'MANAGER_LOGIN_REQUIRED'}
 $candidate=Read-Host 'Известный пароль руководителя; Enter, если неизвестен (ввод скрыт)' -AsSecureString
 if($candidate.Length){(New-Object Management.Automation.PSCredential($login,$candidate)) | Export-Clixml -LiteralPath (Join-Path $vault 'manager.clixml')}
 elseif(Test-Path -LiteralPath (Join-Path $vault 'manager.clixml')){Remove-Item -LiteralPath (Join-Path $vault 'manager.clixml')}
 $meta=[pscustomobject]@{host=$hostName;database=$database;login=$login}
 Write-RecoveryJson $metaFile $meta
 return $meta
}
function New-RecoverySession($Private,$Access){
 $root=Join-Path $Private ('sessions\'+[Guid]::NewGuid().ToString('N'));[IO.Directory]::CreateDirectory($root) | Out-Null
 foreach($role in @('backup','admin')){
  try{$credential=Import-Clixml -LiteralPath (Join-Path $Private ('vault\'+$role+'.clixml'));$password=$credential.GetNetworkCredential().Password}
  catch{Stop-Recovery 'DPAPI_NOT_THIS_WINDOWS_ACCOUNT_REENTER_ACCESS'}
  if($credential.UserName -cne ('ksu_'+$role)){Stop-Recovery 'VAULT_ROLE_INVALID'}
  $dsn='host='+(Quote-RecoveryPg $Access.host)+' port=5432 dbname='+(Quote-RecoveryPg $Access.database)+' user=ksu_'+$role+' password='+(Quote-RecoveryPg $password)+' sslmode=require'
  $key=if($role -eq 'backup'){'KSU_PG_BACKUP_DSN'}else{'KSU_PG_ADMIN_DSN'}
  $text=@('KSU_PG_TRANSPORT_PROFILE=amvera-external',('KSU_AMVERA_PG_EXTERNAL_HOST='+$Access.host),($key+'='+$dsn)) -join [char]10
  [IO.File]::WriteAllText((Join-Path $root ($role+'.env')),$text+[char]10,$script:RecoveryUtf8)
  $password=$null;$dsn=$null;$text=$null
 }
 return $root
}
function Invoke-RecoveryTool($Root,$Name,[string[]]$Arguments){
 $file=Join-Path $Root ('owner-tools\'+$Name)
 Invoke-RecoveryNative $script:RecoveryShell (@('-NoProfile','-ExecutionPolicy','Bypass','-File',$file)+$Arguments) | Out-Null
}
function Test-RecoveryRoles($Root,$Private,$Session,$Image){
 $reports=@()
 foreach($role in @('admin','backup')){
  $output=Join-Path $Private ('checks\'+$role+'-'+[Guid]::NewGuid().ToString('N'))
  Invoke-RecoveryTool $Root 'Invoke-ManagedPostgres.ps1' @('-Operation','check-sites','-Role',$role,'-EnvFile',(Join-Path $Session ($role+'.env')),'-OutputDirectory',$output,'-Image',$Image)
  $report=Get-Content -Raw -LiteralPath (Join-Path $output 'site-policy.json') | ConvertFrom-Json
  if(-not $report.readiness_verified -or $report.policy_state -ne 'installed'){Stop-Recovery 'POSTGRESQL_READINESS_FAILED'}
  $reports+=@($report)
 }
 if($reports[0].connection_identity -cne $reports[1].connection_identity){Stop-Recovery 'SERVICE_ROLES_TARGET_DIFFERENT_DATABASES'}
}
function Test-RecoveryManager($Root,$Private,$Session,$Access,$Image){
 $OutputEncoding=$script:RecoveryUtf8
 $payload=@{username=$Access.login;candidate=$null}
 $candidateFile=Join-Path $Private 'vault\manager.clixml'
 if(Test-Path -LiteralPath $candidateFile){$c=Import-Clixml -LiteralPath $candidateFile;$payload.candidate=$c.GetNetworkCredential().Password}
 $argsList=@('run','--rm','-i','--pull','never','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--memory','256m',
  '--env-file',(Join-Path $Session 'admin.env'),'--mount',('type=bind,src='+(Join-Path $Root 'helpers\access_probe.py')+',dst=/owner/access_probe.py,readonly'),
  '-e','PYTHONPATH=/app','--entrypoint','python',$Image,'/owner/access_probe.py')
 $ErrorActionPreference='Continue'
 $text=$payload | ConvertTo-Json -Compress
 $out=@($text | & $script:RecoveryDocker @argsList 2>&1);$code=$LASTEXITCODE
 $text=$null;$payload.candidate=$null
 if($code -ne 0){Stop-Recovery 'MANAGER_READ_ONLY_CHECK_FAILED'}
 $report=(($out | ForEach-Object {$_.ToString()}) -join [Environment]::NewLine) | ConvertFrom-Json
 if(-not $report.read_only -or -not $report.target -or $report.target.role -ne 'manager' -or -not $report.target.active){Stop-Recovery 'ACTIVE_MANAGER_NOT_FOUND_NO_ACCOUNT_CHANGED'}
 Write-RecoveryJson (Join-Path $Private 'manager-access.json') $report
 if($report.password_verified -eq $true){Write-Host 'Пароль руководителя проверен. Вход в приложение не выполнялся, учётная запись не менялась.';return 'verified'}
 Write-RecoveryJson (Join-Path $Private 'manager-reset-request.json') @{
  format='ksu-targeted-reset-request-v1';approved=$false;production_sha=$script:RecoveryProduction
  target=$report.target;required_action='Explicit owner approval, fresh backup, targeted password replacement and target-session revocation only; no action executed.'
 }
 Write-Host 'Текущий пароль не подтверждён. Проверьте личный менеджер паролей браузера. Адресный план сброса подготовлен; сброс НЕ выполнен.'
 return 'reset_plan_only'
}
function Invoke-RecoveryBackup($Root,$Private,$Session,$Image,[switch]$ForceNew){
 $checkpoint=Join-Path $Private 'last-backup.json'
 if((Test-Path -LiteralPath $checkpoint) -and -not $ForceNew){
  $old=Get-Content -Raw -LiteralPath $checkpoint | ConvertFrom-Json
  if((Test-Path -LiteralPath $old.backup) -and (Test-Path -LiteralPath $old.proof)){
   if((Get-FileHash -LiteralPath $old.backup).Hash.ToLowerInvariant() -ceq $old.sha256){
    Assert-RecoveryRestore $old.backup $old.proof
    Write-Host 'Подтверждённое восстановление этого комплекта сохранено; повторный backup не нужен для восстановления ноутбука.'
    return $old
   }
   Stop-Recovery 'PREVIOUS_BACKUP_CHANGED'
  }
 }
 $id=Get-Date -Format 'yyyyMMdd-HHmmss';$id+='-'+[Guid]::NewGuid().ToString('N').Substring(0,8)
 $output=Join-Path $Private ('backups\'+$id)
 [IO.Directory]::CreateDirectory((Split-Path -Parent $output)) | Out-Null
 Invoke-RecoveryTool $Root 'Invoke-ManagedPostgres.ps1' @('-Operation','backup','-EnvFile',(Join-Path $Session 'backup.env'),'-OutputDirectory',$output,'-Image',$Image)
 $backup=Join-Path $output 'backup.ksubackup';$restore=Join-Path $output 'independent-restore'
 Invoke-RecoveryTool $Root 'Test-ManagedPostgresBackup.ps1' @('-Backup',$backup,'-OutputDirectory',$restore,'-Image',$Image)
 $proof=Join-Path $restore 'restore.json'
 Assert-RecoveryRestore $backup $proof
 $result=@{backup=$backup;proof=$proof;sha256=(Get-FileHash -LiteralPath $backup).Hash.ToLowerInvariant();verified_at=[DateTimeOffset]::UtcNow.ToString('o')}
 Write-RecoveryJson $checkpoint $result
 return $result
}
function Assert-RecoveryRestore($Backup,$Proof){
 $package=Get-ReleaseBackupPackage $Backup
 $proofData=Get-Content -Raw -LiteralPath $Proof | ConvertFrom-Json
 if($proofData.verified -isnot [bool] -or -not $proofData.verified -or $proofData.sessions_revoked -isnot [bool] -or -not $proofData.sessions_revoked -or $proofData.package_sha256 -cne $package.Hash){Stop-Recovery 'RESTORE_NOT_VERIFIED'}
 if((@($proofData.tables.PSObject.Properties.Name | Sort-Object) -join ',') -cne (@($package.Manifest.tables.PSObject.Properties.Name | Sort-Object) -join ',')){Stop-Recovery 'RESTORE_TABLE_SET_MISMATCH'}
 foreach($t in $package.Manifest.tables.PSObject.Properties){
  if($proofData.tables.($t.Name).sha256 -cne $t.Value.sha256 -or $proofData.tables.($t.Name).count -ne $t.Value.count){Stop-Recovery 'RESTORE_TABLE_CHECKSUM_MISMATCH'}
 }
}
function Start-Recovery {
 Test-RecoveryComponents
 $manifest=Test-RecoveryBundle $script:RecoveryBundle
 Test-RecoveryHealth | Out-Null
 if([IO.Path]::GetFullPath($CurrentDirectory).TrimEnd('\') -eq [IO.Path]::GetFullPath($PrivateDirectory).TrimEnd('\') -or
  [IO.Path]::GetFullPath($PrivateDirectory).StartsWith([IO.Path]::GetFullPath($CurrentDirectory).TrimEnd('\')+'\',[StringComparison]::OrdinalIgnoreCase) -or
  [IO.Path]::GetFullPath($CurrentDirectory).StartsWith([IO.Path]::GetFullPath($PrivateDirectory).TrimEnd('\')+'\',[StringComparison]::OrdinalIgnoreCase)){Stop-Recovery 'PUBLIC_AND_PRIVATE_ROOTS_OVERLAP'}
 $private=Claim-RecoveryDirectory $PrivateDirectory 'private'
 $root=Claim-RecoveryDirectory $CurrentDirectory 'current'
 Install-RecoveryBundle $script:RecoveryBundle $root $manifest
 . (Join-Path $root 'owner-tools\Invoke-OwnerRelease.ps1') -LibraryOnly
 $drive=New-Object IO.DriveInfo([IO.Path]::GetPathRoot($private))
 if($drive.AvailableFreeSpace -lt 4GB){Stop-Recovery 'LOCAL_DISK_NEEDS_4_GIB_FREE'}
 $image=Ensure-RecoveryImage $root
 $delivery=Ensure-RecoveryDelivery $root
 $statePath=Join-Path $private 'environment-status.json'
 if($Mode -eq 'Status'){
  if(Test-Path -LiteralPath $statePath){Get-Content -Raw -LiteralPath $statePath | Write-Host}
  else{Stop-Recovery 'SETUP_NOT_COMPLETED'}
  return
 }
 $access=Get-RecoveryAccess $private -Replace:($Mode -eq 'Access')
 $session=$null
 try{
  $session=New-RecoverySession $private $access
  Test-RecoveryRoles $root $private $session $image
  $manager=Test-RecoveryManager $root $private $session $access $image
  $backup=Invoke-RecoveryBackup $root $private $session $image -ForceNew:($Mode -eq 'Backup')
  Test-RecoveryHealth | Out-Null
  $state=@{format='ksu-owner-environment-v1';ready=$true;production_sha=$script:RecoveryProduction;expected_production_sha=$script:RecoveryProduction
   image_id=$image;delivery_commit=$delivery;backup_verified=$true;manager_access=$manager;checked_at=[DateTimeOffset]::UtcNow.ToString('o')
   production_modified=$false;deployment_performed=$false}
  Write-RecoveryJson $statePath $state
  Write-Host ('Готово. Исходники и инструменты: '+$root+'. Приватные файлы: '+$private+'. Backup/restore: все 16 таблиц подтверждены.')
  if($manager -ne 'verified'){Write-Host 'Рабочее окружение готово; доступ руководителя требует подтверждения пароля либо отдельно согласованного сброса.'}
 }finally{
  if($session -and (Test-Path -LiteralPath $session)){Remove-Item -LiteralPath $session -Recurse -Force}
 }
}
if($LibraryOnly){return}
$mutex=$null;$locked=$false
try{
 $sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
 $mutex=New-Object Threading.Mutex($false,('Local\KSUOwnerRecovery-'+$sid))
 $locked=$mutex.WaitOne(0);if(-not $locked){Stop-Recovery 'ANOTHER_RECOVERY_IS_RUNNING'}
 Start-Recovery
}catch{
 $code=$_.Exception.Message
 if($code -notmatch '^KSU_RECOVERY_'){ $code='KSU_RECOVERY_OPERATION_FAILED type='+$_.Exception.GetBaseException().GetType().Name }
 Write-Host $code
 Write-Host 'Исправьте указанную причину и повторите тот же запуск. Старые файлы, рабочая БД и Amvera не заменялись. Реквизиты не отправляйте в чат.'
 exit 1
}finally{
 if($locked){$mutex.ReleaseMutex()};if($mutex){$mutex.Dispose()}
}
