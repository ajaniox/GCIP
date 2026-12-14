# Recovery instructions

| Situation | What the collector does | What you do |
|---|---|---|
| PC restarts, crash, power cut | Starts again at logon (startup task, restarted every minute if it stops). On start it finishes or re-queues interrupted jobs; a click that may have used a download is counted. Missed slots are not replayed if they are too old. | Nothing. |
| Network or Barchart down | The job is retried (2 attempts, then back-off); after 3 failures in a row the report is paused for 60 minutes. | Nothing; *Unpause* on the report to retry at once. |
| Barchart shows login / CAPTCHA / access message | Pauses without using downloads, notifies you, shows its browser window. | Complete the step in that window. |
| Barchart says the daily limit is reached | Stops scheduled downloads until the allowance resets. | Nothing. |
| A file fails a check (empty, HTML instead of CSV, wrong view, changed columns) | Moved to `quarantine\<date>\` with the reason and a screenshot; retried once. | Look at Activity > problems. |
| OneDrive / external drive unavailable | Files stay in the data folder; copies are retried every 5 minutes; a warning is shown. | Reconnect the drive / start OneDrive. |
| Browser misbehaves | Restarted automatically when unhealthy, every 200 jobs, and closed after 10 idle minutes. | Nothing. |
| Two copies started | The second one refuses to start (single instance). | Nothing. |

## Manual steps

* **Restart**: dashboard *Restart*, or Start > GCIP Barchart Collector > Barchart Collector.
* **Logged out**: Start > GCIP Barchart Collector > Log in to Barchart (stop the collector first if it holds the browser).
* **A configuration file was broken by hand**: the collector keeps running with the last valid version and shows an
  alert. Every dashboard change keeps a copy in `config\backups\` - copy the last good one back.
* **Database**: `data\collector.db` (jobs, allowance, file catalog). Back it up with the collector stopped. If it is
  lost, files are not affected; a new one is created on start (today's allowance count starts again from 0).
* **Logs**: `logs\collector.log` (rotated).
* **Move the data folder**: Settings > Data folder, Restart; move the old files yourself if wanted.
