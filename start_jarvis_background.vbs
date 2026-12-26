Set FSO = CreateObject("Scripting.FileSystemObject")
BaseDir = FSO.GetParentFolderName(WScript.ScriptFullName)
Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = BaseDir
WshShell.Run chr(34) & BaseDir & "\start_jarvis.bat" & chr(34), 0
Set WshShell = Nothing
Set FSO = Nothing
