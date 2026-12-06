# Daily cache warm-up as a systemd user timer (not installed, not enabled)

`~/.config/systemd/user/scouter-warm@.service`
```
[Unit]
Description=Warm the Scouter forum cache for %i

[Service]
Type=oneshot
WorkingDirectory=%h/Desktop/Scouter
ExecStart=%h/Desktop/Scouter/scout-cli warm %i
TimeoutStartSec=6h
Nice=10
```

`~/.config/systemd/user/scouter-warm@.timer`
```
[Unit]
Description=Daily Scouter cache warm-up for %i

[Timer]
OnCalendar=*-*-* 04:30:00
RandomizedDelaySec=15min
Persistent=true

[Install]
WantedBy=timers.target
```

Later, if you decide to use it:
```
systemctl --user daemon-reload
systemctl --user enable --now scouter-warm@gen9ou.timer
systemctl --user list-timers 'scouter-warm@*'
journalctl --user -u scouter-warm@gen9ou.service
```
Do not run it while a scout or the bot's job is crawling; `touch scout_stop` stops a warm after its current slice.
