; snap.ahk - F10 in Kingdom Come: Deliverance II = HDR shot through OBS + game state (tools/snap.py).
; AutoHotkey v2. Other key: change "F10::" below (^ = Ctrl, ! = Alt, + = Shift, e.g. "^F10::").
; Files: captures\snap\<date>\; one line per shot in captures\snap\snap.log.
#Requires AutoHotkey v2.0
#SingleInstance Force
SetWorkingDir(A_ScriptDir "\..")

snapPid := 0

#HotIf WinActive("ahk_exe KingdomCome.exe")
F10:: {
    global snapPid
    if (snapPid && ProcessExist(snapPid))   ; one shot at a time
        return
    try
        ; python.exe in a hidden console, not pythonw: ffmpeg would open a window of its own over the game
        Run('python.exe -I "' A_ScriptDir '\snap.py"', , "Hide", &snapPid)
    catch
        TrayTip("python.exe not found on PATH", "snap.ahk")
}
#HotIf
