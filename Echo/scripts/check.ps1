# 环境自检：中文语音识别器 / OCR 语言 / PowerShell 版本，输出一行 JSON。
# 只读检查，不改任何设置，不联网。
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$result = @{
    powershell = $PSVersionTable.PSVersion.ToString()
    zh_speech  = $false
    recognizers = @()
    ocr_languages = @()
    ocr_zh = $false
}

try {
    Add-Type -AssemblyName System.Speech
    foreach ($info in [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers()) {
        $result.recognizers += $info.Culture.Name
        if ($info.Culture.Name -like 'zh*') { $result.zh_speech = $true }
    }
} catch { }

try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
    foreach ($lang in [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages) {
        $result.ocr_languages += $lang.LanguageTag
        if ($lang.LanguageTag -like 'zh*') { $result.ocr_zh = $true }
    }
} catch { }

$result | ConvertTo-Json -Compress -Depth 4
