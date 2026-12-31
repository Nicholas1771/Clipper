$ErrorActionPreference = 'Stop'
$global:AwsCalls = @()
function global:aws {
    $global:AwsCalls += ,@($args)
    $global:LASTEXITCODE = 0
    if ($args[0] -eq 'sns' -and $args[1] -eq 'create-topic') {
        return 'arn:aws:sns:us-east-2:123456789012:clipper-monitor-test'
    }
    if ($args[0] -eq 'sns' -and $args[1] -eq 'list-subscriptions-by-topic') {
        return '{"Subscriptions":[]}'
    }
}

$script = Join-Path $PSScriptRoot '..\provision_external_alarms.ps1'
& $script -InstanceId 'i-0123456789abcdef0' -Email 'operator@example.com'
$alarms = @($global:AwsCalls | Where-Object { $_[0] -eq 'cloudwatch' -and $_[1] -eq 'put-metric-alarm' })
if ($alarms.Count -ne 5) { throw "Expected five alarms; found $($alarms.Count)." }
$heartbeat = @($alarms | Where-Object { $_ -contains 'Heartbeat' })
if ($heartbeat.Count -ne 1 -or $heartbeat[0] -notcontains 'breaching') {
    throw 'Heartbeat alarm must treat missing data as breaching.'
}
foreach ($metric in @('SchedulerHealthy', 'StateDatabaseHealthy', 'UncertainRuns', 'MissedSlots')) {
    $match = @($alarms | Where-Object { $_ -contains $metric })
    if ($match.Count -ne 1 -or $match[0] -notcontains 'ignore') {
        throw "Alarm $metric is missing or has an invalid missing-data policy."
    }
}
Write-Output 'CloudWatch provisioning command tests passed.'
