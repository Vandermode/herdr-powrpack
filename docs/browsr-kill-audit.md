# Who kills Browsr

Since 2026-11-19 the crash log holds 15 browser endings marked "closed or
ended without a trace". The one on 2026-12-03 16:57 was checked by hand: no
core dump, nothing from the kernel's or systemd-oomd's memory killers, no stop
mark from Powr, and the profile kept `SingletonLock` and `exit_type: Crashed`,
which a clean close (window closed, quit) removes. That leaves a signal sent
by another process, and Linux keeps no record of who sends one.

`system/browsr-kill.rules` asks the kernel audit subsystem to record every
SIGKILL and SIGTERM sent on the machine. journald collects the records once
its audit socket is on, so no auditd is needed. One-time setup, as root:

    sudo install -m 644 ~/Projects/powr/system/browsr-kill.rules /etc/audit/rules.d/browsr-kill.rules
    sudo systemctl enable systemd-journald-audit.socket audit-rules.service
    sudo systemctl start systemd-journald-audit.socket
    sudo systemctl restart systemd-journald
    sudo augenrules --load

Read back: `journalctl _TRANSPORT=audit --grep browsr-kill`. A record pairs
the sender (`pid`, `ppid`, `comm`, `exe`) with the target (`OBJ_PID opid=`).
