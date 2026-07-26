' ============================================================
' 优雅停止暴雨前兆数据服务器
' 向 /shutdown 发送 GET 请求，触发服务器自我关闭
' ============================================================

Dim http, url, resultMsg
url = "http://127.0.0.1:4000/shutdown"

' 创建 HTTP 对象
On Error Resume Next
Set http = CreateObject("WinHttp.WinHttpRequest.5.1")
If Err.Number <> 0 Then
    MsgBox "创建网络组件失败，请确认系统支持 WinHTTP。" & vbCrLf & "错误: " & Err.Description, vbCritical, "关闭服务器"
    WScript.Quit
End If
On Error GoTo 0

' 发送请求
On Error Resume Next
http.Open "GET", url, False
http.Send

' 检查是否连接成功
If Err.Number <> 0 Then
    MsgBox "无法连接到服务器，请确认服务器是否正在运行。" & vbCrLf & "错误: " & Err.Description, vbExclamation, "关闭服务器"
    WScript.Quit
End If
On Error GoTo 0

' 检查响应状态
If http.Status = 200 Then
    resultMsg = "服务器已收到关闭指令，正在关闭..." & vbCrLf & "服务器将在几秒后停止。"
    MsgBox resultMsg, vbInformation, "关闭服务器"
Else
    MsgBox "?? 服务器返回状态码: " & http.Status & vbCrLf & "可能未正常关闭。", vbExclamation, "关闭服务器"
End If

Set http = Nothing