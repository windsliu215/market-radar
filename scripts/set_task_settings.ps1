$names = @('MarketRadar_AM_0700','MarketRadar_AM_0730','MarketRadar_PRE_2050','MarketRadar_PRE_2110')
foreach ($n in $names) {
    try {
        $t = Get-ScheduledTask -TaskName $n
        $s = $t.Settings
        $s.StartWhenAvailable = $true
        $s.WakeToRun = $true
        $s.ExecutionTimeLimit = 'PT30M'
        Set-ScheduledTask -TaskName $n -Settings $s | Out-Null
        Write-Output "$n : settings OK"
    } catch {
        Write-Output "$n : FAILED $($_.Exception.Message)"
    }
}
Write-Output '--- 当前状态 ---'
foreach ($n in $names) {
    $i = Get-ScheduledTaskInfo -TaskName $n
    $t = Get-ScheduledTask -TaskName $n
    Write-Output ("{0,-24} next={1} state={2} wake={3}" -f $n, $i.NextRunTime, $t.State, $t.Settings.WakeToRun)
}