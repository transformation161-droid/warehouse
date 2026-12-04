# CI-only setup: create a real temporary Users account, then run production ACL code
# in non-elevated Windows PowerShell 5.1 and PowerShell 7 processes.
[CmdletBinding()]
param([string]$ReportDirectory)
$ErrorActionPreference='Stop'
function Assert($Value,$Message){if(-not $Value){throw $Message}}
function Utf8($Path,$Value){[IO.File]::WriteAllText($Path,$Value,(New-Object Text.UTF8Encoding($false)))}
if(-not $ReportDirectory){throw 'Explicit CI report directory required'}
New-Item -ItemType Directory -Force -Path $ReportDirectory | Out-Null
Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
public static class KsuAclTestPrivilege {
 [StructLayout(LayoutKind.Sequential)] struct Luid { public uint Low; public int High; }
 [StructLayout(LayoutKind.Sequential)] struct TokenPrivilege { public uint Count; public Luid Value; public uint Attributes; }
 [DllImport("advapi32.dll",SetLastError=true)] static extern bool OpenProcessToken(IntPtr process,uint access,out IntPtr token);
 [DllImport("advapi32.dll",SetLastError=true,CharSet=CharSet.Unicode)] static extern bool LookupPrivilegeValue(string system,string name,out Luid value);
 [DllImport("advapi32.dll",SetLastError=true)] static extern bool AdjustTokenPrivileges(IntPtr token,bool disable,ref TokenPrivilege value,uint length,IntPtr previous,IntPtr returned);
 [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr value);
 public static void SecurityPrivilege(bool enable) {
  IntPtr token;
  if(!OpenProcessToken(System.Diagnostics.Process.GetCurrentProcess().Handle,0x28,out token))throw new Win32Exception();
  try {
   Luid id;if(!LookupPrivilegeValue(null,"SeSecurityPrivilege",out id))throw new Win32Exception();
   TokenPrivilege value=new TokenPrivilege{Count=1,Value=id,Attributes=enable?2u:0u};
   if(!AdjustTokenPrivileges(token,false,ref value,0,IntPtr.Zero,IntPtr.Zero) || Marshal.GetLastWin32Error()!=0)throw new Win32Exception();
  } finally {CloseHandle(token);}
 }
}
'@
$root=Join-Path $env:PUBLIC ('KSU ACL synthetic '+[Guid]::NewGuid().ToString('N'))
$name='ksuacl'+[Guid]::NewGuid().ToString('N').Substring(0,9)
$created=$false
try {
    $password=[Convert]::ToBase64String((1..48 | ForEach-Object {[byte](Get-Random -Maximum 256)}))+'aA1!'
    $credential=New-Object Management.Automation.PSCredential(('.\'+$name),(ConvertTo-SecureString $password -AsPlainText -Force))
    $password=$null
    $account=New-LocalUser -Name $name -Password $credential.Password -AccountNeverExpires -PasswordNeverExpires -Description 'Synthetic disposable KSU ACL CI account'
    $created=$true
    $users=(New-Object Security.Principal.SecurityIdentifier('S-1-5-32-545')).Translate([Security.Principal.NTAccount]).Value.Split('\')[-1]
    Add-LocalGroupMember -Group $users -Member $name -ErrorAction SilentlyContinue
    $sid=$account.SID;$admin=[Security.Principal.WindowsIdentity]::GetCurrent().User
    New-Item -ItemType Directory -Path $root | Out-Null
    $shared=New-Object Security.AccessControl.DirectorySecurity
    $shared.SetAccessRuleProtection($true,$false)
    foreach($userSid in @($sid,$admin)){
        $shared.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($userSid,'FullControl','ContainerInherit,ObjectInherit','None','Allow')))
    }
    [IO.Directory]::SetAccessControl($root,$shared)
    $source=Join-Path $root 'source';New-Item -ItemType Directory -Path (Join-Path $source 'tools') | Out-Null
    foreach($file in @('Invoke-OwnerRelease.ps1','Invoke-ManagedPostgres.ps1','Test-ManagedPostgresBackup.ps1')){
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot ('../tools/'+$file)) -Destination (Join-Path $source ('tools/'+$file))
    }
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'windows_acl_child.ps1') -Destination (Join-Path $source 'child.ps1')
    # Only the CI setup process enables audit access. The actual account/process
    # tested below has none of SeSecurity/Restore/TakeOwnership/Backup privileges.
    [KsuAclTestPrivilege]::SecurityPrivilege($true)
    $expected=@{}
    foreach($shell in @('powershell','pwsh')){
        for($index=0;$index -lt 3;$index++){
            $path=Join-Path $root ('existing-'+$shell+'-'+$index)
            New-Item -ItemType Directory -Path $path | Out-Null
            $acl=New-Object Security.AccessControl.DirectorySecurity
            $acl.SetAccessRuleProtection($true,$false)
            foreach($userSid in @($sid,$admin)){
                $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($userSid,'FullControl','ContainerInherit,ObjectInherit','None','Allow')))
            }
            $acl.SetAuditRuleProtection($true,$false)
            $acl.AddAuditRule((New-Object Security.AccessControl.FileSystemAuditRule($sid,'ReadData','ContainerInherit,ObjectInherit','None','Success,Failure')))
            [IO.Directory]::SetAccessControl($path,$acl)
            Utf8 (Join-Path $path 'synthetic-state.json') '{"SYNTHETIC":"keep every byte","checkpoint":"prepared"}'
            $original=[IO.Directory]::GetAccessControl($path,[Security.AccessControl.AccessControlSections]::All)
            $expected[$shell+'-'+$index]=@{owner=$original.GetOwner([Security.Principal.SecurityIdentifier]).Value;group=$original.GetGroup([Security.Principal.SecurityIdentifier]).Value;audit=$original.GetSecurityDescriptorSddlForm([Security.AccessControl.AccessControlSections]::Audit)}
            Assert ($expected[$shell+'-'+$index].owner -cne $sid.Value) 'Existing-directory fixture must have a different owner'
        }
    }
    $denied=Join-Path $root 'no-write-dac';New-Item -ItemType Directory -Path $denied | Out-Null
    $acl=New-Object Security.AccessControl.DirectorySecurity;$acl.SetAccessRuleProtection($true,$false)
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($admin,'FullControl','ContainerInherit,ObjectInherit','None','Allow')))
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($sid,'ReadAndExecute','ContainerInherit,ObjectInherit','None','Allow')))
    [IO.Directory]::SetAccessControl($denied,$acl)
    Utf8 (Join-Path $denied 'release-state.json') (@{format='ksu-owner-release-v1';sha=('a'*40)} | ConvertTo-Json)
    Utf8 (Join-Path $root 'expected.json') ($expected | ConvertTo-Json -Depth 6)
    $reports=@()
    foreach($shell in @('powershell','pwsh')){
        $exe=(Get-Command ($shell+'.exe') -ErrorAction Stop).Source
        $stdout=Join-Path $root ($shell+'.stdout.txt');$stderr=Join-Path $root ($shell+'.stderr.txt')
        $arguments=@('-NoProfile','-ExecutionPolicy','Bypass','-File',('"'+(Join-Path $source 'child.ps1')+'"'),'-Root',('"'+$root+'"'),'-Source',('"'+$source+'"'),'-ShellName',$shell)
        $process=Start-Process -FilePath $exe -Credential $credential -LoadUserProfile -ArgumentList $arguments -WorkingDirectory $root -RedirectStandardOutput $stdout -RedirectStandardError $stderr -Wait -PassThru
        Get-Content -LiteralPath $stdout
        if($process.ExitCode -ne 0){
            Get-Content -LiteralPath $stderr
            throw ('Standard-user '+$shell+' process failed: exit='+$process.ExitCode)
        }
        $report=Get-Content -Raw (Join-Path $root ('report-'+$shell+'.json')) | ConvertFrom-Json
        Assert ($report.standard_user -and -not $report.administrator -and -not $report.security_privileges_present) 'No real unprivileged process proof'
        for($index=0;$index -lt 3;$index++){
            $path=Join-Path $root ('existing-'+$shell+'-'+$index)
            $after=[IO.Directory]::GetAccessControl($path,[Security.AccessControl.AccessControlSections]::All)
            Assert ($after.GetSecurityDescriptorSddlForm([Security.AccessControl.AccessControlSections]::Audit) -ceq $expected[$shell+'-'+$index].audit) 'Production ACL operation changed an existing protected SACL'
            Assert ($after.GetOwner([Security.Principal.SecurityIdentifier]).Value -ceq $expected[$shell+'-'+$index].owner) 'Production ACL operation changed the owner'
            $readDenied=$false
            try{[IO.File]::ReadAllText((Join-Path $path 'synthetic-state.json')) | Out-Null}catch [UnauthorizedAccessException]{$readDenied=$true}
            Assert $readDenied 'Another account can read private inherited files'
        }
        $report | Add-Member -NotePropertyName owner_group_sacl_preserved_verified_by_setup_account -NotePropertyValue $true
        $report | Add-Member -NotePropertyName other_account_file_read_denied -NotePropertyValue $true
        Utf8 (Join-Path $ReportDirectory ($shell+'.json')) ($report | ConvertTo-Json -Depth 6)
        $reports+=$report
        Write-Host ('PASS: '+$shell+' real standard user; all three scripts; protected SACL unchanged; another account cannot read files')
    }
    Assert ($reports.Count -eq 2) 'Both Windows runtimes are required'
} finally {
    # No real data/resources were used. Private synthetic child-owned directories
    # can survive this best-effort cleanup until the disposable CI VM is destroyed.
    if($created){Remove-LocalUser -Name $name -ErrorAction SilentlyContinue}
    try{[KsuAclTestPrivilege]::SecurityPrivilege($false)}catch{}
    Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue
}
