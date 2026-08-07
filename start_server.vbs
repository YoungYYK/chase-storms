' ============================================================
' 启动暴雨前兆数据服务器（无窗口后台运行）
' 用法：双击运行，或添加到开机启动
' ============================================================

Dim objShell
Set objShell = CreateObject("WScript.Shell")

' ----- 配置路径 -----
' 如果 Python 已加入 PATH，可直接用 "python"
' 如果使用虚拟环境，请指定虚拟环境中的 python.exe 路径
' Auto-detect script directory
Set fso = CreateObject("Scripting.FileSystemObject")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)

pythonPath = baseDir & "\.venv\Scripts\python.exe"   ' 虚拟环境
' pythonPath = "python"   ' 或使用系统 PATH 中的 python

' 脚本路径
scriptPath = baseDir & "\server.py"

' ----- 启动服务器（隐藏窗口） -----
' 参数 0 表示隐藏窗口，False 表示不等待脚本结束（异步）
If Not fso.FileExists(pythonPath) Then pythonPath = "python"
objShell.Run """" & pythonPath & """ """ & scriptPath & """", 0, False

' 可选：延时等待并检查进程是否存在（日志记录）
WScript.Sleep 2000   ' 等待2秒

' 简单的启动成功提示（弹窗，非必须）
MsgBox "服务器已启动，请访问 http://192.168.1.114:4000", vbInformation, "暴雨前兆系统"

' 释放对象
Set objShell = Nothing