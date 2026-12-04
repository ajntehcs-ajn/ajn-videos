' Starts the video downloader server + Cloudflare Tunnel with no window.
' A shortcut to this file sits in the Windows Startup folder, so it runs at login.
' Output goes to server.log next to this file. To stop it: Task Manager, end
' "cloudflared.exe" and the "python.exe" of this server (or restart the PC).
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command " & _
      """& '" & dir & "\start-server.ps1' *> '" & dir & "\server.log'"""
CreateObject("WScript.Shell").Run cmd, 0, False
