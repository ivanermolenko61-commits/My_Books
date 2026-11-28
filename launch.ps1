Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$form = New-Object Windows.Forms.Form
$form.Text = 'Книжная очередь — Telegram'
$form.ClientSize = New-Object Drawing.Size(450,155)
$form.StartPosition = 'CenterScreen'
$form.TopMost = $true
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$label = New-Object Windows.Forms.Label
$label.SetBounds(14,12,420,20)
$label.Text = 'Вставь токен от BotFather (Ctrl+V)'
$field = New-Object Windows.Forms.TextBox
$field.SetBounds(14,36,420,26)
$field.UseSystemPasswordChar = $true
$button = New-Object Windows.Forms.Button
$button.SetBounds(14,68,145,30)
$button.Text = 'Запустить'
$status = New-Object Windows.Forms.Label
$status.SetBounds(14,107,420,45)
$form.Controls.AddRange(@($label,$field,$button,$status))
$form.AcceptButton = $button
$form.Add_Shown({$form.Activate(); $field.Focus()})
$button.Add_Click({
    $token = $field.Text.Trim()
    if ($token -notmatch '^\d+:[A-Za-z0-9_-]+$') {
        $status.Text = 'Проверь вставку: нужен один токен целиком. Выдели поле и вставь ещё раз.'
        $field.SelectAll()
        $field.Focus()
        return
    }
    $status.Text = 'Проверяю соединение с Telegram…'
    $form.Refresh()
    try {
        $me = Invoke-RestMethod -Method Post -Uri ('https://api.telegram.org/bot' + $token + '/getMe') -TimeoutSec 12 -ErrorAction Stop
    } catch {
        if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -in @(401,404)) {
            $status.Text = 'Telegram отклонил токен. Скопируй действующий токен в BotFather.'
        } else {
            $status.Text = 'Нет ответа от Telegram. Проверь подключение и нажми «Запустить» ещё раз.'
        }
        return
    }
    try {
        $start = New-Object Diagnostics.ProcessStartInfo
        $start.FileName = 'C:\Program Files\WindowsApps\OpenAI.CodexPrimaryRuntime.v26-1123-915-0_26.1123.915.0_x64__3k8sg7r9htsxt\dependencies\python\python.exe'
        $start.WorkingDirectory = $PSScriptRoot
        $start.Arguments = 'bot.py'
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $start.EnvironmentVariables['BOOK_BOT_TOKEN'] = $token
        $script:readyFile = Join-Path ([IO.Path]::GetTempPath()) ("book-queue-" + [guid]::NewGuid() + ".ready")
        $start.EnvironmentVariables['BOOK_BOT_READY_FILE'] = $script:readyFile
        $script:worker = [Diagnostics.Process]::Start($start)
        $field.Clear()
        $field.Enabled = $false
        $button.Enabled = $false
        $status.Text = "Подключаю @$($me.result.username) к очереди сообщений Telegram…"
        $form.TopMost = $false
        $script:botName = $me.result.username; $timer.Start()
    } catch {
        $status.Text = 'Не удалось запустить Python. Проверь установку.'
    }
})
$timer = New-Object Windows.Forms.Timer
$timer.Interval = 1000
$timer.Add_Tick({
    if ($script:worker.HasExited) {
        $timer.Stop()
        $status.Text = 'Бот остановился.'
        $status.Text = switch ($script:worker.ExitCode) {
            409 { 'Telegram сообщил о конфликте. Этот бот уже получает сообщения в другом месте или подключён через webhook.' }
            401 { 'Telegram отклонил токен.' }
            default { "Бот остановился. Код ошибки: $($script:worker.ExitCode)." }
        }
        $field.Enabled = $true
        $button.Enabled = $true
    }
})
$timer.Add_Tick({
    if (!$script:worker.HasExited -and (Test-Path -LiteralPath $script:readyFile)) {
        $status.Text = "Telegram подключён. Открой @$script:botName и нажми «Старт». Это окно можно закрыть."
    }
})
[void]$form.ShowDialog()
