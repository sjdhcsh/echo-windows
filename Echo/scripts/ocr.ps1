# Windows.Media.Ocr 桥接：识别一张图片，输出一行 JSON。
# 用法: powershell -File ocr.ps1 -ImagePath <png>
param([Parameter(Mandatory = $true)][string]$ImagePath)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Write-Json($obj) {
    $obj | ConvertTo-Json -Compress -Depth 6
}

try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime

    # WinRT 异步操作转 .NET Task 的通用助手
    $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() |
        Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
                       $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
    function Await($asyncOp, $resultType) {
        $asTask = $asTaskGeneric.MakeGenericMethod($resultType)
        $task = $asTask.Invoke($null, @($asyncOp))
        $task.Wait(-1) | Out-Null
        return $task.Result
    }

    [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
    [Windows.Globalization.Language, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
    [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime] | Out-Null
    [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null

    # 优先中文识别器
    $engine = $null
    $langTag = ''
    foreach ($tag in @('zh-Hans-CN', 'zh-CN', 'zh-Hans', 'zh')) {
        try {
            $lang = New-Object Windows.Globalization.Language $tag
            if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lang)) {
                $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
                if ($engine) { $langTag = $tag; break }
            }
        } catch { }
    }
    if (-not $engine) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
        if ($engine) { $langTag = $engine.RecognizerLanguage.LanguageTag }
    }
    if (-not $engine) {
        Write-Json @{ ok = $false; words = @(); language = ''
                      error = '系统没有可用的 OCR 语言包，请在 Windows 设置 > 时间和语言 > 语言和区域 中添加中文语言包' }
        exit 0
    }

    $fullPath = (Resolve-Path $ImagePath).Path
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($fullPath)) ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])

    $words = @()
    foreach ($line in $result.Lines) {
        foreach ($word in $line.Words) {
            $r = $word.BoundingRect
            $words += @{ text = $word.Text; x = [double]$r.X; y = [double]$r.Y
                         w = [double]$r.Width; h = [double]$r.Height }
        }
    }
    Write-Json @{ ok = $true; words = $words; language = $langTag; error = '' }
}
catch {
    Write-Json @{ ok = $false; words = @(); language = ''
                  error = $_.Exception.Message }
}
