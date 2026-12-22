$ErrorActionPreference = "Stop"
$title = "Option Structure Scanner"

$setup = Start-Process dist/NIFTY-Option-Scanner-Setup.exe "/VERYSILENT /SUPPRESSMSGBOXES" -Wait -PassThru
if ($setup.ExitCode) { throw "installer exited with $($setup.ExitCode)" }
$link = Join-Path ([Environment]::GetFolderPath("Desktop")) "$title.lnk"
if (-not (Test-Path $link)) { throw "no desktop shortcut" }
Start-Process $link

$app = $null
foreach ($i in 1..60) {
    $app = Get-Process NIFTY-Option-Scanner -ErrorAction SilentlyContinue | Where-Object MainWindowTitle -eq $title
    if ($app) { break }
    Start-Sleep 1
}
if (-not $app) {
    Get-Process NIFTY-Option-Scanner -ErrorAction SilentlyContinue | Format-List Id, MainWindowTitle, Responding
    throw "the window never opened"
}
"window open after about $i s"
Start-Sleep 8

Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$screen = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$shot = New-Object System.Drawing.Bitmap $screen.Width, $screen.Height
[System.Drawing.Graphics]::FromImage($shot).CopyFromScreen(0, 0, 0, 0, $shot.Size)
$shot.Save("$PWD/dist/screenshot.png")

if (-not (Get-Process msedgewebview2 -ErrorAction SilentlyContinue)) { throw "not drawn by WebView2" }
$port = (Get-NetTCPConnection -OwningProcess $app.Id -State Listen).LocalPort | Select-Object -First 1
$page = (Invoke-WebRequest "http://127.0.0.1:$port/" -UseBasicParsing).Content
if ($page -notmatch "Where do you expect") { throw "wrong page" }
$body = '{"direction":"bullish","action":"sell","synthetic":true,"target":25600,"sort":"target","min_pop":0.4}'
$scan = Invoke-RestMethod "http://127.0.0.1:$port/api/scan" -Method Post -ContentType application/json -Body $body
if (-not $scan.rows.Count) { throw "the scan returned nothing" }
"scan returned $($scan.rows.Count) trades"

$null = $app.CloseMainWindow()
if (-not $app.WaitForExit(15000)) { throw "closing the window did not end the program" }
"closing the window ended the program"
