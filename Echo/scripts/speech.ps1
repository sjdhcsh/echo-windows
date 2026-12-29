# System.Speech 中文语音识别桥接：逐行输出 JSON。
# 用法: powershell -File speech.ps1 [-TargetsFile <utf8文本，每行一个屏幕标签>]
param([string]$TargetsFile = '')

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Write-JsonLine($obj) {
    [Console]::Out.WriteLine(($obj | ConvertTo-Json -Compress -Depth 5))
    [Console]::Out.Flush()
}

try {
    Add-Type -AssemblyName System.Speech

    # 找中文识别器
    $recognizerInfo = $null
    foreach ($info in [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers()) {
        if ($info.Culture.Name -like 'zh*') { $recognizerInfo = $info; break }
    }
    if (-not $recognizerInfo) {
        Write-JsonLine @{ type = 'error'; code = 'no_zh_recognizer'
            error = '系统没有中文语音识别器。请打开 Windows 设置 > 时间和语言 > 语音，安装中文语音包后重试；现在可以先用文字命令。' }
        exit 2
    }

    $engine = New-Object System.Speech.Recognition.SpeechRecognitionEngine $recognizerInfo
    try {
        $engine.SetInputToDefaultAudioDevice()
    } catch {
        Write-JsonLine @{ type = 'error'; code = 'microphone'
            error = "麦克风用不了（没有默认录音设备或没给权限）：$($_.Exception.Message)" }
        exit 3
    }

    # 语法 1：固定命令
    $fixed = New-Object System.Speech.Recognition.Choices
    @('停止', '取消', '确认', '重新识别', '向下滚动', '向上滚动',
      '往下滚', '往上滚', '下滑', '上滑', '按回车', '按空格', '按退格',
      '复制', '粘贴', '全选', '撤销', '保存',
      '第一个', '第二个', '第三个', '第四个', '第五个',
      '帮助', '自检', '下一步', '清除标记', '停止朗读', '删除上一句',
      '撤销上次输入', '提取文字', '朗读', '放图片', '粘贴图片', '截图钉住',
      '保存标注截图', '最小化窗口', '最大化窗口', '靠左分屏', '靠右分屏',
      '关闭窗口', '切换窗口', '显示桌面', '新标签', '关闭标签', '后退',
      '前进', '刷新页面', '放大页面', '缩小页面', '向左滚动', '向右滚动',
      '剪贴板历史', '提醒列表', '停止录制', '宏列表', '常用语列表',
      '放大镜', '放大这里', '隐私遮罩', '关闭隐私遮罩', '复制标注截图',
      '发送消息', '发出去', '查看队列', '执行队列', '清空队列',
      '复制选中', '全选文字', '删除选中',
      '暂停', '暂停一下', '继续', '继续执行', '提取表格', '提取图片文字',
      '开启播报', '关闭播报', '权限向导', '收起成状态条', '展开助手',
      '下一个桌面', '上一个桌面', '新建桌面', '任务视图',
      '打开开始菜单', '打开任务管理器', '打开记事本', '打开计算器',
      '打开设置', '打开回收站', '打开通知', '打开快速设置', '截图工具',
      '切换输入法', '调大音量', '调小音量', '静音', '播放暂停', '下一首',
      '上一首', '停止播放', '快进', '快退', '现在几点', '今天星期几',
      '滚到底部', '回到顶部', '保存文件', '另存为', '新建文件', '全屏',
      '退出全屏', '恢复关闭的标签', '下一个标签', '上一个标签', '地址栏',
      '复制当前网址', '只找不点', '可以点击了', '改成唤醒词模式',
      '改成常开模式', '改成按住说话模式', '再来一次', '重复上一个命令',
      '点错了', '锁屏', '关闭当前应用', '最小化所有窗口',
      '清空回收站', '关闭当前桌面', '恢复所有窗口', '还原窗口',
      '音量大一点', '音量小一点', '取消静音', '屏幕亮一点', '屏幕暗一点',
      '鼠标回中间', '打开画图', '打开控制面板', '打开浏览器',
      '打开文件资源管理器', '关闭图片', '截图保存', '总结屏幕文字',
      '收藏页面', '开启持续识别', '关闭持续识别',
      '打开桌面文件夹', '打开下载文件夹', '打开文档文件夹',
      '打开图片文件夹', '打开音乐文件夹', '打开视频文件夹',
      '助手', '小助手') | ForEach-Object { $fixed.Add($_) }
    $gb1 = New-Object System.Speech.Recognition.GrammarBuilder
    $gb1.Culture = $recognizerInfo.Culture
    $gb1.Append($fixed)
    $engine.LoadGrammar((New-Object System.Speech.Recognition.Grammar $gb1))

    # 语法 2：动作 + 当前屏幕标签（动态）
    if ($TargetsFile -and (Test-Path $TargetsFile)) {
        $targets = @(Get-Content $TargetsFile -Encoding UTF8 |
                     Where-Object { $_.Trim().Length -ge 1 } |
                     Select-Object -First 80)
        if ($targets.Count -gt 0) {
            $verbs = New-Object System.Speech.Recognition.Choices
            @('点击', '双击', '右键', '打开', '查找', '点', '标记', '圈出', '长按', '中键', '教我点') |
                ForEach-Object { $verbs.Add($_) }
            $names = New-Object System.Speech.Recognition.Choices
            $targets | ForEach-Object { $names.Add($_.Trim()) }
            $gb2 = New-Object System.Speech.Recognition.GrammarBuilder
            $gb2.Culture = $recognizerInfo.Culture
            $gb2.Append($verbs)
            $gb2.Append($names)
            $engine.LoadGrammar((New-Object System.Speech.Recognition.Grammar $gb2))

            # 语法 3：只说标签本身
            $gb3 = New-Object System.Speech.Recognition.GrammarBuilder
            $gb3.Culture = $recognizerInfo.Culture
            $gb3.Append($names)
            $engine.LoadGrammar((New-Object System.Speech.Recognition.Grammar $gb3))
        }
    }

    # 语法 4：自由听写（兜底，置信度低时上层会结合屏幕候选判断）
    $dictation = New-Object System.Speech.Recognition.DictationGrammar
    $dictation.Name = 'dictation'
    $engine.LoadGrammar($dictation)

    Register-ObjectEvent -InputObject $engine -EventName SpeechRecognized -Action {
        $r = $Event.SourceEventArgs.Result
        $alts = @()
        try {
            foreach ($a in $r.Alternates) {
                if ($a.Text -ne $r.Text) { $alts += $a.Text }
            }
        } catch { }
        $obj = @{ type = 'result'; text = $r.Text
                  confidence = [double]$r.Confidence
                  alternates = @($alts | Select-Object -First 4) }
        [Console]::Out.WriteLine(($obj | ConvertTo-Json -Compress -Depth 5))
        [Console]::Out.Flush()
    } | Out-Null

    # 没听清时通知上层给用户提示（上层会节流，避免刷屏）
    Register-ObjectEvent -InputObject $engine -EventName SpeechRecognitionRejected -Action {
        [Console]::Out.WriteLine('{"type":"rejected"}')
        [Console]::Out.Flush()
    } | Out-Null

    Write-JsonLine @{ type = 'ready'; recognizer = $recognizerInfo.Name }
    $engine.RecognizeAsync([System.Speech.Recognition.RecognizeMode]::Multiple)

    # 保持进程存活，直到被上层终止
    while ($true) { Start-Sleep -Seconds 3600 }
}
catch {
    Write-JsonLine @{ type = 'error'; error = $_.Exception.Message }
    exit 1
}
