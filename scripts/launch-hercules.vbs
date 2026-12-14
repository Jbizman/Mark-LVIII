' Silent launcher for Hercules Voice (Mark-LVIII Fleet)
' Invokes switch-voice.ps1 -Target mark-lviii with hidden console window (0 = SW_HIDE).
Option Explicit

Dim fso, sh, scriptDir, ps1Path, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh  = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
ps1Path   = fso.BuildPath(scriptDir, "switch-voice.ps1")

cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & ps1Path & """ -Target mark-lviii"
sh.Run cmd, 0, False
