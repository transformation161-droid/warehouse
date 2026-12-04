# Actual standard-user Windows process. Only synthetic directories and Docker boundaries.
[CmdletBinding()]
param([string]$Root,[string]$Source,[string]$ShellName='powershell')
$ErrorActionPreference='Stop'
function Assert($Value,$Message){if(-not $Value){throw $Message}}
function Utf8($Path,$Value){[IO.File]::WriteAllText($Path,$Value,(New-Object Text.UTF8Encoding($false)))}
function ReadAcl($Path){
    $sections=[Security.AccessControl.AccessControlSections]::Access -bor [Security.AccessControl.AccessControlSections]::Owner -bor [Security.AccessControl.AccessControlSections]::Group
    if($PSVersionTable.PSEdition -eq 'Desktop'){return [IO.Directory]::GetAccessControl($Path,$sections)}
    [IO.FileSystemAclExtensions]::GetAccessControl((New-Object IO.DirectoryInfo($Path)),$sections)
}
function Private($Path,$Sid){
    $acl=ReadAcl $Path;$rules=@($acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]))
    Assert ($acl.AreAccessRulesProtected -and $rules.Count -eq 1) 'DACL is not protected/current-user only'
    Assert ($rules[0].IdentityReference.Value -ceq $Sid -and $rules[0].FileSystemRights -eq [Security.AccessControl.FileSystemRights]::FullControl) 'Wrong private-directory rights'
}
$checks=New-Object 'System.Collections.Generic.List[string]'
function Passed($Name){$checks.Add($Name);Write-Host "PASS: $Name"}
$identity=[Security.Principal.WindowsIdentity]::GetCurrent()
$principal=New-Object Security.Principal.WindowsPrincipal($identity)
Assert (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) 'Test is accidentally elevated'
$privileges=(& whoami.exe /priv /fo csv) -join [Environment]::NewLine
Assert ($LASTEXITCODE -eq 0) 'Cannot inspect actual token privileges'
Assert ($privileges -notmatch 'SeRestorePrivilege|SeBackupPrivilege|SeTakeOwnershipPrivilege|SeSecurityPrivilege') 'Privileged security token is not a standard-user test'
Passed 'actual_standard_account_without_administrator_or_security_privileges'
$env:LOCALAPPDATA=Join-Path $Root ('local-app-data-'+$ShellName)
$expected=Get-Content -Raw (Join-Path $Root 'expected.json') | ConvertFrom-Json
$files=@('Invoke-OwnerRelease.ps1','Invoke-ManagedPostgres.ps1','Test-ManagedPostgresBackup.ps1')
$first=''
for($index=0;$index -lt $files.Count;$index++){
    $file=Join-Path $Source ('tools/'+$files[$index])
    $tokens=$null;$errors=$null
    $ast=[Management.Automation.Language.Parser]::ParseFile($file,[ref]$tokens,[ref]$errors)
    Assert ($errors.Count -eq 0) 'Production PowerShell parse failed'
    $node=$ast.Find({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Set-PrivateDirectoryDacl'},$true)
    Assert ($null -ne $node) 'Missing production ACL function'
    if($first){Assert ($first -ceq $node.Extent.Text) 'Standalone scripts have divergent ACL implementations'}else{$first=$node.Extent.Text}
    . ([scriptblock]::Create($node.Extent.Text))
    $new=Join-Path $Root ('new-'+$ShellName+'-'+$index)
    New-Item -ItemType Directory -Path $new | Out-Null
    $before=ReadAcl $new;$owner=$before.GetOwner([Security.Principal.SecurityIdentifier]).Value;$group=$before.GetGroup([Security.Principal.SecurityIdentifier]).Value
    Set-PrivateDirectoryDacl $new;Private $new $identity.User.Value
    $after=ReadAcl $new
    Assert ($after.GetOwner([Security.Principal.SecurityIdentifier]).Value -ceq $owner -and $after.GetGroup([Security.Principal.SecurityIdentifier]).Value -ceq $group) 'New directory owner/group changed'
    $existing=Join-Path $Root ('existing-'+$ShellName+'-'+$index)
    $state=Join-Path $existing 'synthetic-state.json';$bytes=[IO.File]::ReadAllBytes($state)
    $wanted=$expected.($ShellName+'-'+$index)
    Set-PrivateDirectoryDacl $existing;Set-PrivateDirectoryDacl $existing
    Private $existing $identity.User.Value
    $after=ReadAcl $existing
    Assert ($after.GetOwner([Security.Principal.SecurityIdentifier]).Value -ceq $wanted.owner -and $after.GetGroup([Security.Principal.SecurityIdentifier]).Value -ceq $wanted.group) 'Existing owner/group changed'
    Assert ([Convert]::ToBase64String([IO.File]::ReadAllBytes($state)) -ceq [Convert]::ToBase64String($bytes)) 'Existing synthetic state bytes changed'
    $childAcl=Get-Acl -LiteralPath $state
    $childRules=@($childAcl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]))
    Assert ($childRules.Count -eq 1 -and $childRules[0].IdentityReference.Value -ceq $identity.User.Value) 'Inherited file DACL is not current-user only'
    $denied=Join-Path $Root 'no-write-dac'
    $deniedBefore=(ReadAcl $denied).GetSecurityDescriptorSddlForm([Security.AccessControl.AccessControlSections]::Access)
    $refused=$false
    try{Set-PrivateDirectoryDacl $denied}catch{
        Assert ($_.Exception.Message -match '^KSU_RELEASE_ACL_FAILED\.') 'ACL denial lost its diagnostic code'
        Assert ($_.Exception.Message -notmatch [regex]::Escape($denied)) 'Diagnostic exposed private path'
        $refused=$true
    }
    Assert $refused 'Directory without WRITE_DAC unexpectedly succeeded'
    Assert ((ReadAcl $denied).GetSecurityDescriptorSddlForm([Security.AccessControl.AccessControlSections]::Access) -ceq $deniedBefore) 'Denied DACL was changed'
    Passed ('production_acl_'+$files[$index]+'_new_existing_idempotent_owner_group_preserved_and_real_denial')
}
. (Join-Path $Source 'tools/Invoke-OwnerRelease.ps1') -LibraryOnly
# Resume the owner-reported preflight shape: created empty directory/lock, no checkpoint.
$resume=Join-Path $Root ('resume-'+$ShellName);New-Item -ItemType Directory -Path $resume | Out-Null
Utf8 (Join-Path $resume 'release.lock') ''
New-PrivateReleaseDirectory $resume;Private $resume $identity.User.Value
$state=New-ReleaseState ('a'*40) ('b'*40) ('c'*40) 'off' 'SYNTHETIC' 'https://synthetic.invalid' (Join-Path $Root 'synthetic.env')
$state.stage='previous-source';$state.commit='d'*40;Save-ReleaseState $resume $state
$beforeHash=(Get-FileHash (Join-Path $resume 'release-state.json')).Hash
New-PrivateReleaseDirectory $resume
$loaded=Read-ReleaseState $resume
Assert ($loaded.commit -ceq ('d'*40) -and $loaded.stage -eq 'previous-source') 'Resume lost the completed checkpoint'
Assert ((Get-FileHash (Join-Path $resume 'release-state.json')).Hash -ceq $beforeHash) 'Resume rewrote state'
Passed 'resume_from_empty_preflight_directory_and_existing_checkpoint_without_reset'
# Real driver processes under this same ordinary user: a denied DACL must keep
# the dedicated public diagnostic, while the repaired preflight reaches the next
# input-validation gate without performing any external operation.
$wrapper=Join-Path $Root ('driver-wrapper-'+$ShellName+'.ps1')
Utf8 $wrapper @'
param([string]$Tool,[string]$Directory)
function global:git { throw 'UNEXPECTED_EXTERNAL_GIT' }
function global:docker { throw 'UNEXPECTED_EXTERNAL_DOCKER' }
& $Tool -Action Prepare -WorkDirectory $Directory
exit $LASTEXITCODE
'@
foreach($kind in @('denied','repaired')){
    $dir=if($kind -eq 'denied'){Join-Path $Root 'no-write-dac'}else{Join-Path $Root ('driver-resume-'+$ShellName)}
    if($kind -eq 'repaired'){New-Item -ItemType Directory -Path $dir | Out-Null}
    $stdout=Join-Path $Root ('driver-'+$kind+'-'+$ShellName+'.out')
    $stderr=Join-Path $Root ('driver-'+$kind+'-'+$ShellName+'.err')
    $args=@('-NoProfile','-ExecutionPolicy','Bypass','-File',('"'+$wrapper+'"'),'-Tool',('"'+(Join-Path $Source 'tools/Invoke-OwnerRelease.ps1')+'"'),'-Directory',('"'+$dir+'"'))
    $p=Start-Process powershell.exe -ArgumentList $args -RedirectStandardOutput $stdout -RedirectStandardError $stderr -Wait -PassThru
    Assert ($p.ExitCode -eq 1) 'Expected controlled validation stop'
    $errorText=Get-Content -Raw -LiteralPath $stderr
    $expectedCode=if($kind -eq 'denied'){'KSU_RELEASE_ACL_FAILED'}else{'KSU_RELEASE_FULL_SHA_REQUIRED'}
    Assert ($errorText.Contains($expectedCode) -and -not $errorText.Contains('KSU_RELEASE_OPERATION_FAILED')) 'Public driver lost its precise preflight code'
    Assert (-not $errorText.Contains('UNEXPECTED_EXTERNAL')) 'Driver crossed an external-operation boundary'
    if($kind -eq 'repaired'){Private $dir $identity.User.Value}
}
Passed 'actual_driver_acl_diagnostic_and_repaired_preflight_progress_without_external_operations'

$refused=$false
try{Invoke-ReleaseNative powershell.exe @('-NoProfile','-Command','Write-Error "KSU_RELEASE_ACL_FAILED SECRET_SENTINEL"; exit 1') | Out-Null}catch{
    Assert ($_.Exception.Message -match 'KSU_RELEASE_ACL_FAILED' -and $_.Exception.Message -notmatch 'SECRET_SENTINEL') 'Nested ACL error was hidden or disclosed stderr'
    $refused=$true
}
Assert $refused 'Native child ACL failure accepted'
Passed 'nested_owner_tool_acl_code_propagated_without_stderr_or_secret'
$refused=$false
try{Invoke-ReleaseNative powershell.exe @('-NoProfile','-Command','Write-Error "PG_SITE_OPERATION_REFUSED; stage=ddl.policy; sqlstate=42501 SECRET_SENTINEL"; exit 1') | Out-Null}catch{
    Assert ($_.Exception.Message -match 'KSU_RELEASE_PG_SITE_OPERATION_REFUSED' -and $_.Exception.Message -match 'stage=ddl.policy' -and $_.Exception.Message -match 'sqlstate=42501' -and $_.Exception.Message -notmatch 'SECRET_SENTINEL') 'Nested PostgreSQL stage/SQLSTATE was lost or raw stderr disclosed'
    $refused=$true
}
Assert $refused 'Native child PostgreSQL failure accepted'
Passed 'nested_pg_stage_sqlstate_propagated_without_stderr_or_secret'

# Real public entrypoints through creation+ACL, with discovery stubbed and a hard
# stop BEFORE any Docker volume/container can be created. This is not a PG test.
$global:KsuAclBoundaryCalls=0
function global:docker {
    $global:LASTEXITCODE=0
    if($args[0] -eq 'info'){return 'linux'}
    if($args[0] -eq 'image' -and $args[1] -eq 'inspect'){return ('sha256:'+('0'*64))}
    $global:KsuAclBoundaryCalls++;throw 'SYNTHETIC_DOCKER_BOUNDARY_AFTER_ACL'
}
$envFile=Join-Path $Root 'synthetic.env';Utf8 $envFile 'SYNTHETIC_ONLY=1'
foreach($name in @('managed','restore')){
    $target=Join-Path $Root ($name+'-entry-'+$ShellName);$stopped=$false
    try{
        if($name -eq 'managed'){& (Join-Path $Source 'tools/Invoke-ManagedPostgres.ps1') -Operation backup -EnvFile $envFile -OutputDirectory $target}
        else{
            $backup=Join-Path $Root 'synthetic.ksubackup';Utf8 $backup 'SYNTHETIC boundary fixture, not a backup verification'
            & (Join-Path $Source 'tools/Test-ManagedPostgresBackup.ps1') -Backup $backup -OutputDirectory $target
        }
    }catch{Assert ($_.Exception.Message -match 'SYNTHETIC_DOCKER_BOUNDARY_AFTER_ACL') 'Public entrypoint failed before protected directory creation';$stopped=$true}
    Assert $stopped 'Docker boundary was not reached'
    Private $target $identity.User.Value
    Assert (@(Get-ChildItem -Force $target).Count -eq 0) 'Public ACL stage wrote secrets before the boundary'
    $again=$false
    try{
        if($name -eq 'managed'){& (Join-Path $Source 'tools/Invoke-ManagedPostgres.ps1') -Operation backup -EnvFile $envFile -OutputDirectory $target}
        else{& (Join-Path $Source 'tools/Test-ManagedPostgresBackup.ps1') -Backup $backup -OutputDirectory $target}
    }catch{$again=$true}
    Assert $again 'Existing output overwrite guard changed'
    Passed ('actual_'+$name+'_entrypoint_acl_before_secrets_and_existing_output_refused')
}
Assert ($global:KsuAclBoundaryCalls -eq 2) 'A forbidden Docker resource call ran'
$report=@{standard_user=$true;administrator=$false;security_privileges_present=$false;ps_version=$PSVersionTable.PSVersion.ToString();edition=$PSVersionTable.PSEdition;
    checks=@($checks);production_accessed=$false;docker_desktop_tested=$false;docker_boundary_fixture=$true}
Utf8 (Join-Path $Root ('report-'+$ShellName+'.json')) ($report | ConvertTo-Json -Depth 6)
