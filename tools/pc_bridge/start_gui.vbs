Option Explicit
Dim shell, fso, base, pyw, script
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
base = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = fso.BuildPath(base, "..\..\.venv\Scripts\pythonw.exe")
If Not fso.FileExists(pyw) Then pyw = fso.BuildPath(base, ".venv\Scripts\pythonw.exe")
If Not fso.FileExists(pyw) Then pyw = "pythonw.exe"
script = fso.BuildPath(base, "gui.py")
shell.CurrentDirectory = base
shell.Run """" & pyw & """ """ & script & """", 0, False
