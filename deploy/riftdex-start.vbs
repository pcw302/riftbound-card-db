' Starts WSL when you sign in to Windows, so the live site comes up by itself
' (docs/hosting-plan.md, "Keeping it running"). WSL then starts the riftdex service,
' Tailscale and cron. "sleep infinity" keeps one WSL process open, because WSL can shut
' itself down when no terminal is open. 0 = no window, False = don't wait for it to end.
' Install: copy this file into the Windows Startup folder (Win+R, shell:startup).
' Remove:  delete it from that folder.
CreateObject("WScript.Shell").Run "wsl.exe -d Ubuntu --exec /bin/sleep infinity", 0, False
