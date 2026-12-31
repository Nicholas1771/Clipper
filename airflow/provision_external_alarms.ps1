param(
    [Parameter(Mandatory = $true)][string]$InstanceId,
    [Parameter(Mandatory = $true)][string]$Email,
    [string]$Region = "us-east-2",
    [string]$Profile = "clipper"
)

$ErrorActionPreference = "Stop"
if ($InstanceId -notmatch '^i-[0-9a-f]{8,17}$') { throw "Invalid EC2 instance ID." }
if ($Email -notmatch '^[^@\s]+@[^@\s]+\.[^@\s]+$') { throw "Invalid notification email address." }
$common = @("--region", $Region, "--profile", $Profile, "--no-cli-pager")
$topic = "clipper-monitor-$InstanceId"
$topicArn = aws sns create-topic @common --name $topic --query TopicArn --output text
if ($LASTEXITCODE -ne 0 -or -not $topicArn) { throw "Could not create or retrieve the SNS topic." }

$subscriptions = aws sns list-subscriptions-by-topic @common --topic-arn $topicArn --output json
if ($LASTEXITCODE -ne 0) { throw "Could not list SNS subscriptions." }
$existing = (ConvertFrom-Json ($subscriptions -join "`n")).Subscriptions |
    Where-Object { $_.Protocol -eq "email" -and $_.Endpoint -eq $Email }
if (-not $existing) {
    aws sns subscribe @common --topic-arn $topicArn --protocol email --notification-endpoint $Email | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not subscribe the notification email." }
}

$alarms = @(
    @{ Metric = "Heartbeat"; Comparison = "LessThanThreshold"; Threshold = "1"; Periods = "3"; Missing = "breaching" },
    @{ Metric = "SchedulerHealthy"; Comparison = "LessThanThreshold"; Threshold = "1"; Periods = "2"; Missing = "ignore" },
    @{ Metric = "StateDatabaseHealthy"; Comparison = "LessThanThreshold"; Threshold = "1"; Periods = "2"; Missing = "ignore" },
    @{ Metric = "UncertainRuns"; Comparison = "GreaterThanOrEqualToThreshold"; Threshold = "1"; Periods = "1"; Missing = "ignore" },
    @{ Metric = "MissedSlots"; Comparison = "GreaterThanOrEqualToThreshold"; Threshold = "1"; Periods = "1"; Missing = "ignore" }
)
foreach ($alarm in $alarms) {
    $args = @(
        "cloudwatch", "put-metric-alarm"
    ) + $common + @(
        "--alarm-name", "Clipper-$InstanceId-$($alarm.Metric)",
        "--namespace", "Clipper/Production",
        "--metric-name", $alarm.Metric,
        "--dimensions", "Name=InstanceId,Value=$InstanceId",
        "--statistic", "Maximum",
        "--period", "60",
        "--evaluation-periods", $alarm.Periods,
        "--threshold", $alarm.Threshold,
        "--comparison-operator", $alarm.Comparison,
        "--treat-missing-data", $alarm.Missing,
        "--alarm-actions", $topicArn
    )
    aws @args
    if ($LASTEXITCODE -ne 0) { throw "Could not configure alarm $($alarm.Metric)." }
}
Write-Output "Alarms configured for $InstanceId. Confirm the SNS email subscription, then verify actual alert delivery."
