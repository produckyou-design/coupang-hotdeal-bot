Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = "C:\Project\coupang"
WshShell.Environment("Process")("ENABLE_CHANNEL_STATUS_BUTTONS") = "1"
WshShell.Environment("Process")("ENABLE_TOSS_DEALS") = "1"
rc = WshShell.Run("""C:\Users\user\AppData\Local\Programs\Python\Python312\pythonw.exe"" push_deals.py --local-kr-only", 0, True)
WScript.Quit rc
