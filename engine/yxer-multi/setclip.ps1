Add-Type -AssemblyName System.Windows.Forms
$html = [System.IO.File]::ReadAllText($args[0], [System.Text.Encoding]::UTF8)
[System.Windows.Forms.Clipboard]::SetText($html, [System.Windows.Forms.TextDataFormat]::Html)
Write-Output "CLIP_SET"
