# Production deployment

## Mandatory: preserve production seen IDs

**Never overwrite or modify production seen IDs during deployment, restart, rollback, testing, or cleanup.** This applies to every profile's effective `STATE_FILE` and its `seen_ids` history, regardless of where the file is stored.

- Never upload local seen-history files, clear or delete production history, replace it with an empty file, or run ClipSourcer with `--clear` in production.
- The only permitted way to add local IDs is the append-only `sync_seen_ids.py` (see "Syncing locally published clip IDs"); it never removes IDs.
- Do not reset or migrate seen history to accommodate application changes. Existing IDs must remain intact.
- Deploy only explicitly selected application files; exclude runtime state from every copy, archive extraction, and synchronization operation.
- If stopping services for deployment, record seen-history checksums after stopping and verify they are unchanged before starting services again. Legitimate successful publishes may update history after services resume.
- A request to deploy or restart is **not** permission to edit seen IDs. If any operation requires changing them, stop and obtain explicit user authorization for that specific history change.

## Archive media retention

`cleanup_archive_media.py` prevents published videos from accumulating indefinitely.
It only removes `.mp4` files from `source` and `editor` of successfully published
archive runs at least 5 days old, and keeps manifests, publish records, failed or
unfinished runs, queue state, and seen IDs. To protect YouTube replay, it skips
any run referenced by the saved replay plan and retains clips newer than the most
recent successful replay date. Missing or invalid replay history or plans stop
cleanup for that account; accounts without replay history are not automatically
cleaned. Increase the retention period if older media must remain locally.

The script defaults to a dry run. Run it as the queue owner with explicit queue
paths and timezone; add `--apply` only after reviewing the output:

```bash
python cleanup_archive_media.py --timezone America/New_York --retention-days 5 \
  --queue-dir /home/ubuntu/queue/CarootClips --queue-dir /home/ubuntu/queue/VrlClipMoments
```

The checked-in `deploy/systemd/clipper-archive-retention.service` and `.timer`
run this policy daily for the two named accounts. Install the script in the
remote application directory and the units in `/etc/systemd/system`, then run
`sudo systemctl daemon-reload` and
`sudo systemctl enable --now clipper-archive-retention.timer`. Update the unit
when configured accounts, queue paths, timezone, or retention needs change.
Monitor the service exit status and available disk capacity: retention
deliberately fails closed for uncertain replay state, and it does not replace
capacity planning.

## Host and access

- AWS region: `us-east-2`
- Host and EC2 instance ID are stored in the ignored root `.env` as `PRODUCTION_HOST` and `PRODUCTION_INSTANCE_ID`.
- SSH user: `ubuntu`
- SSH key: repository-local `.ssh\clipper-ec2.pem`; falls back to `$HOME\.ssh\clipper-ec2.pem` when absent or empty.
- Remote application directory: `/home/ubuntu/Clipper`
- SSH host-key verification is enabled. Use repository-local `.ssh\known_hosts`, falling back to `$HOME\.ssh\known_hosts` when absent or empty.

The entire repository-local `.ssh` folder is gitignored. Populate the empty
`clipper-ec2.pem` with your private key and `known_hosts` with a verified server
entry. Empty placeholders do not count as configured credentials. Never commit
these files; cloning does not transfer them. Copy them securely between machines
and restrict private-key access to your user. Neither location depends on a
hardcoded Windows username.

From PowerShell, run commands from the local repository root:

```powershell
function Resolve-SshFile($name) {
    $local = Join-Path (Get-Location).Path ".ssh\$name"
    if ((Test-Path -LiteralPath $local -PathType Leaf) -and (Get-Item -LiteralPath $local).Length -gt 0) { return $local }
    return Join-Path $HOME ".ssh\$name"
}
$key = Resolve-SshFile 'clipper-ec2.pem'
$knownHosts = Resolve-SshFile 'known_hosts'
$settings = @{}
Get-Content .env | ForEach-Object {
    if ($_ -match '^(PRODUCTION_HOST|PRODUCTION_PROFILES|PRODUCTION_SSH_KEY)=(.*)$') {
        $settings[$matches[1]] = $matches[2].Trim().Trim('"').Trim("'")
    }
}
if ($settings.PRODUCTION_SSH_KEY) {
    $key = $settings.PRODUCTION_SSH_KEY
    if ($key -eq '~' -or $key.StartsWith('~/') -or $key.StartsWith('~\')) {
        $key = Join-Path $HOME $key.Substring(1).TrimStart('\', '/')
    } elseif (-not [System.IO.Path]::IsPathRooted($key)) {
        $key = Join-Path (Get-Location).Path $key
    }
}
$sshOptions = @('-i', $key, '-o', ('UserKnownHostsFile="{0}"' -f $knownHosts),
    '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes')
$productionHost = $settings.PRODUCTION_HOST
if (-not $productionHost) { throw 'Set PRODUCTION_HOST in the ignored root .env.' }
ssh @sshOptions "ubuntu@$productionHost"
```

Do not print or commit the private key. Transfer it only through a secure channel.
`sync_seen_ids.py` uses the same local-first selection, including the optional
`PRODUCTION_SSH_KEY` override. Run the setup block above before the commands below.

For a new machine without an authorized key, generate one locally with
`ssh-keygen -t ed25519 -f .ssh\clipper-ec2.pem` (remove only the empty key placeholder
first, or confirm overwriting it). Install the contents of the resulting `.pub`
file in the production `ubuntu` user's `~/.ssh/authorized_keys` using existing
access or AWS EC2 Instance Connect. Keep existing authorized keys.
Generating a key alone does not grant server access; AWS cannot re-download an
existing private key.

Before the first local connection, independently verify the server's ED25519
fingerprint using `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` through a
trusted server console. Then connect with:

```powershell
ssh -i $key -o ('UserKnownHostsFile="{0}"' -f (Join-Path (Get-Location).Path '.ssh\known_hosts')) -o StrictHostKeyChecking=ask "ubuntu@$productionHost"
```

Accept only a matching fingerprint. Rerun the setup block to select the newly
populated local `known_hosts`; automated commands continue to require strict verification.

## Applications and services

Each account named in `PRODUCTION_PROFILES` runs one five-app pipeline as a `clipper-<account>.service` systemd unit. `PRODUCTION_PROFILES` retains its existing deployment-variable name, but now lists account config filenames, not creator names:

- Both use `/home/ubuntu/Clipper` and `/home/ubuntu/venv/bin/python`

For the account/creator refactor, provision host-only `accounts\carootclips.env`,
`accounts\vrlclipmoments.env`, `creators\n3on.env`, `creators\navaeh.env`, and any
additional configured creator files (currently `creators\blueface.env`) from the
committed templates using **server-side** values. Merge each old profile and its local
secrets into the account file; move only sourcing/branding/streamer settings to the creator.
Keep `ACCOUNT_NAME` and all existing queue, state and token paths unchanged. Set
`CREATORS=n3on:8:0.8` for CarootClips or `CREATORS=navaeh:5:0.8,blueface:3:0` for
VrlClipMoments, and set creator `REQUIRE_SOURCE_KICK_BRANDING=false` for N3on
and `true` for Navaeh and Blueface. Deploy each creator's overlay asset as well.
Set `KICK_PLACEMENT_MODEL=gemini-2.5-flash` for the single-call protected-region placement and
`KICK_OVERLAY_TOP_Y=0.1`, `KICK_OVERLAY_BOTTOM_Y=0.8` consistently for AI and Editor.
Remove the old profile/local-env files only after verifying the new host-only files.

Stop the old creator-named units before enabling account-named units; never run old and
new services against the same queue. Update each systemd `ExecStart` to run
`/home/ubuntu/venv/bin/python /home/ubuntu/Clipper/run_all_apps.py --carootclips`
(or `--vrlclipmoments`), update `PRODUCTION_PROFILES`, and run `systemctl daemon-reload`.
Perform this cutover before the next day's plan: existing YouTube plans retain the old
profile identity and safely block same-day reuse under a different account selector.
Do not rewrite plans, token state, or seen history to force a cutover.
New creator assignments are persisted in the shared account schedule. If multiple
creators' combined quotas cannot fit the posting window with the current minimum gap,
explicitly adjust `MIN_GAP_MINUTES` or the window before enabling that configuration.

After deploying shared application code, restart all listed services and verify that each is active:

```powershell
$profiles = $settings.PRODUCTION_PROFILES -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ }
if (-not $profiles) { throw 'Set PRODUCTION_PROFILES in the ignored root .env.' }
$services = $profiles | ForEach-Object { "clipper-$($_).service" }
$serviceList = $services -join ' '
ssh @sshOptions "ubuntu@$productionHost" "sudo -n systemctl restart $serviceList"
ssh @sshOptions "ubuntu@$productionHost" "systemctl is-active $serviceList"
```

### Stable AWS media hosting and pipeline retries

The `clipper-vrlclipmoments` account uses a temporary Cloudflare Quick Tunnel when
`MEDIA_BASE_URL` is blank. That URL is ephemeral and tunnel startup failure stops
the Publisher and the account launcher. Prefer the provisioned AWS S3 bucket
`clipper-vrlclipmoments-public-media-353633200000-us-east-2` in `us-east-2`.
Its `vrlclipmoments/` prefix is public-read for Meta's media download, objects
expire after three days, and the EC2 instance profile can upload only to that
prefix. No AWS keys belong in the account env file. Public media URLs are
intended for Instagram publishing; S3 storage/transfer beyond free allowances
may incur charges.

Set these non-secret values in the **server-side**
`accounts\vrlclipmoments.env`:

```dotenv
S3_BUCKET_NAME=clipper-vrlclipmoments-public-media-353633200000-us-east-2
S3_REGION=us-east-2
S3_KEY_PREFIX=vrlclipmoments
```

The launcher now restarts the entire account pipeline after a failed worker
using delays of 1, 2, 4, 8, 16, 32, 64, 128, then 240 minutes. If it still
fails after the four-hour retry, it waits until midnight in the account's
configured timezone and starts a fresh retry sequence. If midnight arrives
during a backoff wait, it retries at midnight. Both account systemd drop-ins
disable start-rate limiting and keep a one-minute systemd fallback for launcher
crashes. Remove VrlClipMoments' old host-only `90-restart-hold.conf`, reload
systemd, and restart the affected account after deploying `run_all_apps.py`;
deploy the S3-capable Publisher files only for VrlClipMoments.

Verify S3 connectivity and the application logs after restart. Never copy
production queue/state/token files as part of this deployment.

For a change affecting only one profile, restart only its service. Check recent logs if a service does not return `active`:

```powershell
$unitList = $services -join ' -u '
ssh @sshOptions "ubuntu@$productionHost" "sudo -n journalctl -u $unitList -n 100 --no-pager"
```

The VrlClipMoments retry behavior and obsolete hold-override removal are covered
in "Stable AWS media hosting and pipeline retries" below.

### Pausing an account

Set `ACCOUNT_ENABLED=false` in the **server-side** `accounts\<account>.env`, then
restart only `clipper-<account>.service`. Leave `CREATORS`, credentials and all
state paths unchanged. Each service owns that account's five-app pipeline; confirm
its systemd `ExecStart` selects the intended account and its `KillMode` is
`control-group` (the systemd default), so stopping/restarting it also stops its
workers without touching other accounts' units.

The launcher reads the switch before starting any app. A disabled service remains
`active` with only its idle launcher, not five workers; check the journal for
`ACCOUNT_ENABLED=false` and verify its cgroup has no workers. This avoids restart
loops even with `Restart=always`. Disabled one-off launcher commands exit without
work. Direct single-app/maintenance commands are not gated by this launcher switch.
An exported `ACCOUNT_ENABLED` overrides the account file; check unit overrides if
the file setting appears ineffective. Keep the account in `PRODUCTION_PROFILES`
so shared deployments can still restart it safely.

To resume, set `ACCOUNT_ENABLED=true` and restart the account service. Changes are
not hot-reloaded. Pausing/resuming does not delete or rewrite queues, saved plans,
tokens or seen IDs. Follow the checksum procedure above when stopping services.
An empty `CREATORS` or an all-zero account is invalid; quota edits also do not
cancel saved same-day assignments and are not an account pause mechanism.

## Deploying code changes

### Rotating Instagram credentials

Code deployment does not copy or rotate tokens. Never upload local token-state files or secrets.
When a deployment request also calls for token replacement, deploy the Publisher CLI and token
manager changes first, then rotate on the server using a newly authorized, unexposed token.
Do not request tokens in chat or place them in deployment commands/logs.

In an interactive SSH session, from the remote application directory:

```bash
sudo -n systemctl stop clipper-carootclips.service
/home/ubuntu/venv/bin/python apps/ClipPublisher/main.py --refresh-token --carootclips --token-prompt
```

Enter the new token at the hidden prompt. Only after the command succeeds:

```bash
sudo -n systemctl start clipper-carootclips.service
systemctl is-active clipper-carootclips.service
```

Use `--vrlclipmoments` and `clipper-vrlclipmoments.service` for that account. The same CLI also supports
`--token=TOKEN`, but the hidden prompt avoids credentials in shell history/process arguments.
For automated rotation from a workstation, pipe the token over SSH standard input with
`--token-stdin` (never as a command-line argument), with the service stopped as above.
The server uses its own profile configuration, app credentials and `TOKEN_STATE_FILE` path.
No local state is transferred. The token command does not publish or modify seen IDs, queues,
candidate caches, or YouTube credentials. Starting the service resumes normal scheduled work.
If rotation fails, the previous saved token remains; repair authorization/configuration and retry
before restarting. A revoked previous token will not become usable just because its file remains.

### Copying application files

The remote application directory is not a Git checkout. Deploy only the changed, required application files from the repository root with `scp`, preserving their paths. For example:

```powershell
scp @sshOptions .\apps\ClipAI\src\clipai\service.py "ubuntu@${productionHost}:/home/ubuntu/Clipper/apps/ClipAI/src/clipai/service.py"
```

Repeat for each changed runtime file, then restart the affected service or both services if the change is shared. Confirm the service state and review logs when needed. Do not use a destructive sync or delete remote-only files.

Code deployment does not update ignored application configuration. Compare the effective
non-secret settings for every affected app/profile, and update approved settings on the
server explicitly rather than copying local `.env` files. In particular, verify
the intended `MINIMUM_VIEW_COUNT` for ClipSourcer and that ClipPublisher can load the existing
server-side Gemini credentials and `youtube_policy_screening.txt` prompt.
Check cached candidates against the effective threshold; clearing candidate caches must
never clear published seen IDs, attempted-candidate history, or YouTube upload history.

Never deploy local `.env` files, account/creator env files, production state/token files, queue or archive data, or test output over their production counterparts. Both account and creator envs are ignored and host-only; templates contain no credentials. `.local.env` overrides are no longer supported. Preserve host-specific credentials in each account's single env file or service environment.

The root `.env.example` lists the deployment settings. Add their real values to the ignored root `.env`; never place the host address or profile names in tracked files.

### Syncing locally published clip IDs

A real publish from a workstation records its clip ID only in the local seen history. To stop
production from posting the same clip again, append local seen IDs to production:

```powershell
python sync_seen_ids.py --carootclips --dry-run   # report how many IDs would be added
python sync_seen_ids.py --carootclips             # append them (use --vrlclipmoments for that account)
```

The IDs travel over SSH standard input to `sync_seen_ids.py --merge-stdin` on the server, which
validates them, locks and atomically rewrites the profile's `STATE_FILE`, and verifies that no
existing ID was removed. With `SYNC_SEEN_TO_PRODUCTION=true` in the workstation's root `.env`, the
Publisher runs this automatically after each successful local publish and logs the manual command
if it fails. Never set that flag on the server. No service restart is needed.

## Backups

Amazon Data Lifecycle Manager policy `clipper-daily-snapshots` takes a daily EBS snapshot of the
instance's root volume (tag `Backup=clipper-daily`) and keeps the latest 7 (about $0.50/month).
One-time setup after `aws login` (see AWS CLI below), from the repository root:

```powershell
$p = @('--region','us-east-2','--profile','clipper')
$instance = ((Get-Content .env) -match '^PRODUCTION_INSTANCE_ID=' -replace '^PRODUCTION_INSTANCE_ID=','').Trim()
$volume = aws ec2 describe-instances @p --instance-ids $instance --query 'Reservations[0].Instances[0].BlockDeviceMappings[0].Ebs.VolumeId' --output text
aws ec2 create-tags @p --resources $volume --tags Key=Backup,Value=clipper-daily
aws dlm create-default-role @p --resource-type snapshot 2>$null | Out-Null   # no-op error if it already exists
$role = aws iam get-role @p --role-name AWSDataLifecycleManagerDefaultRole --query 'Role.Arn' --output text
$details = '{"ResourceTypes":["VOLUME"],"TargetTags":[{"Key":"Backup","Value":"clipper-daily"}],"Schedules":[{"Name":"daily-7","CreateRule":{"Interval":24,"IntervalUnit":"HOURS","Times":["08:00"]},"RetainRule":{"Count":7},"CopyTags":true}]}'
$details | Set-Content -Encoding ascii "$env:TEMP\clipper-dlm.json"
aws dlm create-lifecycle-policy @p --description clipper-daily-snapshots --state ENABLED --execution-role-arn $role --policy-details "file://$env:TEMP\clipper-dlm.json"
aws dlm get-lifecycle-policies @p --query 'Policies[].[PolicyId,Description,State]' --output table
```

`08:00` UTC is 4 AM Eastern (outside posting hours). Console alternative: EC2 → Elastic Block
Store → Lifecycle Manager → Create lifecycle policy → EBS snapshot policy, target the instance's
volume, every 24 hours, retain 7. To restore, create a volume from a snapshot (EC2 → Snapshots)
and swap it in as the root volume.

## AWS CLI

The configured CLI profile is `clipper`, in region `us-east-2`. AWS CLI API calls require a current browser login; SSH access to the host does not. To renew AWS CLI access when needed:

```powershell
aws login --region us-east-2 --profile clipper
aws sts get-caller-identity --region us-east-2 --profile clipper
```
