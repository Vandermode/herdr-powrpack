<p align="center">
  <img src="assets/powrpack.png" alt="Herdr Powr Pack" width="140" />
</p>

<h1 align="center">Herdr Powr Pack</h1>

<p align="center">
  <a href="#install">install</a> · <a href="#modules">modules</a> · <a href="#for-coding-agents">for coding agents</a> · <a href="#how-it-works">how it works</a> · <a href="https://herdr.dev">herdr.dev</a>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-666666?labelColor=333333" alt="MIT license" /></a>
  <a href="https://github.com/g00rek/herdr-powrpack/actions/workflows/check.yml"><img src="https://img.shields.io/github/actions/workflow/status/g00rek/herdr-powrpack/check.yml?branch=main&label=checks&labelColor=333333&color=666666" alt="checks" /></a>
  <img src="https://img.shields.io/badge/herdr-mod-666666?labelColor=333333" alt="Herdr mod" />
  <img src="https://img.shields.io/badge/platform-Linux-666666?labelColor=333333" alt="Linux" />
  <a href="https://x.com/michalgoreckipl"><img src="https://img.shields.io/badge/follow-%40michalgoreckipl-000000?logo=x&logoColor=white" alt="follow @michalgoreckipl on X" /></a>
</p>

---

**A set of modules for the [Herdr](https://herdr.dev) desktop app, installed once and
switched on or off from one control panel.**

- **Browsr** — every space gets its own group of browser tabs, in a browser of
  its own. Switch spaces and the browser follows.
- **Spacr** — your projects in folders, each with its own colour and icon, with
  worktrees hanging off the project they belong to.
- **Switchr** — each Claude Code or Codex agent on the account you choose,
  moved between accounts without logging out. Each Claude session also keeps
  its name on claude.ai (Remote Control): a new one is named after its Herdr
  tab, and every /rename, from the terminal or the phone, shows up there.
- **Powr panel** — one place to switch modules on and off, see whether the
  browser is healthy, and change their settings.
- **Remote Control** — share Codex, Claude and Antigravity sessions from a workspace.
  Open them inside the native Herdr app on Windows or macOS through the encrypted relay,
  or pair a browser by QR code. Devices can follow output, send messages, interrupt a
  running turn and handle supported one-time approvals. Install the native controller on
  each desktop that will connect. [Remote Control setup](https://github.com/Vandermode/herdr-mobile-relay/blob/feature/powr-mobile/docs/powr-mobile.md).

<p align="center">
  <img src="preview.png" alt="The Powr panel: modules on the left, Browsr's page on the right with Show browser and Restart buttons, its status, and its settings." width="820" />
</p>

## Requirements

- Linux
- The [Herdr desktop app](https://herdr.dev) (`herdr-app`)
- Python 3.9 or newer
- For Browsr: Chromium or Google Chrome. Hyprland only for raising the browser
  window; everything else works on any window manager.
- `npx`, only for the Chrome DevTools MCP integration for coding agents

## Install

```bash
git clone https://github.com/Vandermode/herdr-powrpack ~/Projects/herdr-powrpack
~/Projects/herdr-powrpack/install.py
```

The installer is safe to run again, for example after `git pull`. It:

1. finds your browser and registers the small helper that lets Browsr's
   extension talk to Herdr;
2. copies the `powr` and `spacr` mods into `~/.config/herdr-app/mods/`,
   pointed at your checkout;
3. binds `alt-b` to the Powr panel, unless you already use that key;
4. adds a **Powr Pack** button under Settings and puts Spacr in place of
   Herdr's project list. Herdr's own layouts are read-only, so a shipped
   layout is cloned first (`main-powr`) and the clone is switched to. Your old
   layout is still one `ctrl-shift-l` away.
5. makes Switchr's copy of Herdr's Agents list (see [Switchr](#switchr)) and
   lists your extra accounts in the new-agent menu.

### Windows agent notifications

To show native Windows banners when a local or connected remote agent reports
that it needs input (`blocked`) or finishes a turn, run this once from the checkout in Windows:

```powershell
powershell.exe -NoProfile -File .\scripts\windows-agent-notifications.ps1 -Install
```

The listener starts immediately and at sign-in. Click a banner or its entry
in Windows Notification Center (**Win+N**) to bring that agent's
Herdr tab and pane to the foreground. If the session has closed or its
machine is offline, Windows shows a status message. To stop future automatic starts, remove
**Herdr Agent Notifications** from your Windows Startup folder.

### macOS agent notifications

The Mac preset installs a per-user listener for local and connected remote
agents. A transition to `blocked` posts **needs input**. Finishing a turn
posts **finished a turn**. Both go to Notification Center, including while
another application is frontmost. Click a banner to activate Herdr. When Core
identifies the original agent process, the click also selects its session.

For a standalone install, make `hc`, `herdr-app` and `terminal-notifier` 3
available on PATH, then run this from the checkout in a logged-in Mac desktop:

```sh
python3 scripts/macos_agent_notifications.py install
```

Allow **terminal-notifier** when macOS first asks. You can change banner style
in **System Settings → Notifications → terminal-notifier**. The listener starts
at login. To uninstall it, run `launchctl bootout "gui/$(id -u)/dev.herdr.powrpack.agent-notifications"`
and remove `~/Library/LaunchAgents/dev.herdr.powrpack.agent-notifications.plist`.

## Modules

In a personal layout using Herdr's standard + menu, enabling Switchr lists the
active machine's Codex accounts directly in the tab bar's **+** menu.
Press **Ctrl+Shift+A**, release it, then press the digit beside the account.
**Alt+Shift+A** opens [Resume Codex](#resume-codex-from-herdr) directly on
configured Linux hosts and WSL.
With the two accounts `main` and `secondary`, **1** starts **Codex · main** and
**2** starts **Codex · secondary**. Claude Code and Gemini (Antigravity) follow
the machine's Codex accounts. Grok appears after them when its CLI is installed
on the selected machine and launches with its own login. A pending account keeps its digit and opens its
sign-in tab. Other programs are hidden from this launcher.
Remote Switchr menus default to [persistent sessions](#persistent-sessions-on-a-remote-linux-machine).
Press **N** in the menu for a standard launch this time. Local launches stay direct.
The installer preserves any different action you already assigned to the shortcut.

Open the panel with the **Powr Pack** button at the bottom of the sidebar or
`alt-b`. Each module has a switch next to its name.

### Browsr

One tab group per space, named after it. A space with two or more tabs gets a
group per tab, named `space:tab`, so switching tabs switches groups too. The space you are in is open; the
others are folded away and unfold when you switch to them. A new space gets a
group, a renamed one is renamed, a closed one takes its group with it.

Browsr drives a separate Chromium profile, with its own history and logins, so
your own browser is left alone. It never grabs the screen: the window comes
forward only when you press **Show browser**. If it is closed when an agent
needs a page, the agent starts it, behind your other windows.

In the panel:

| | |
|---|---|
| **Show browser** | Jump to the browser window, starting it if needed. |
| **Restart** | Close the browser and open it again. Also reloads the extension. |
| **Resync** | Shown only when groups and spaces disagree. Matches them again. |
| **New spaces** | Turn the browser on for every new space and worktree. |
| **Agent asks** | What happens when an agent needs a browser in a space that has none: ask you, turn it on, or refuse. |
| **Fold other groups** | Only the current space's tabs stay open. |
| **Herdr links** | Links you click in Herdr open in Browsr, in the current space's group, and the browser comes to the front. Links from other programs, and from spaces without a browser, still go to your usual browser. It puts itself first in every list of link handlers (a desktop's own list included, such as Omarchy's for Hyprland) and puts each back exactly as it was when switched off. |

Under the buttons, one line says what is wrong, if anything, and which button
fixes it.

When the browser goes down without being asked to (out of memory, a crash, or
it simply vanished) or one of its tabs crashes, Browsr writes it down, and the
panel says when it last happened if that was within a day. `./bridge.py crashes`
lists the last ten, with how each ended. The log of each earlier browser run is
kept too, the newest ten of them, next to that list.

### Spacr

Replaces Herdr's project list.

- **Folders.** Make one with the folder button, drag projects into it, right-click
  it for its name, colour and icon. Folders and their projects are drawn as one
  tree.
- **Colour and icon per project.** Right-click a project's tile.
- **Worktrees under their project.** A space checked out from the same repository
  hangs off its project with a line, and shows Herdr's branch icon.
- **Browser mark.** The mark at the end of a row turns Browsr on or off for that
  space.

Settings: how strongly a folder's colour tints its background.

Switching Spacr off puts Herdr's own list back.

#### Move a tab to another space

In the personal Sheet layout, right-click the tab and pick **Move to Space**
then choose a destination or **New Space…**. With Spacr enabled you can also
drag a tab onto a space in the sidebar. Moving the last tab asks before
closing the empty source space. Duplicate names show their list positions.

The entire tab moves on its own machine, including splits. It keeps its ID,
name, running processes, folders and Switchr accounts. A new space inherits
the source space's default folder. Moving into a shared space can make its
agents available to devices with access to that space.

The local Python 3 helper uses `hc connect` and the machine's versioned
`herdr-app` document. A concurrent layout edit can reject the move. Check the
current location and retry from the tab menu. No agent restart or remote
plugin install is needed.

### Switchr

Run each Claude Code, Codex or Gemini agent on the account you choose, side by side,
without logging out of anything. All accounts are equal: the one you were
already logged in with (Switchr calls it `main` until you rename it) is never
touched, and every other account is one you add.

Switchr is off after installing: switch it on in the Powr panel. Switching it
on swaps Herdr's Agents list for a copy that carries the badge and the
right-press menu; switching it off puts Herdr's own list back.

- **Adding an account.** On the Switchr page, press **Add Claude account** or
  **Add Codex account** and type a short name. A tab opens where you log in
  once. The same login can't be added twice.
- **The default account.** New agents start on it: the plain **Claude Code** and
  **Codex** entries of Herdr's new-agent menu run on it. Pick it with **Make
  default** on the Switchr page. Every other account is in the same menu as
  `Claude · <name>` or `Codex · <name>`.
- **Limits.** The page shows how much of each account's five-hour and weekly
  limit is used.
- **Moving Claude or Codex.** Right-press it in the Agents list and pick another
  account. The agent is closed and its conversation is resumed on the new
  account in the same terminal. An agent that has said nothing yet starts
  again, empty, on the new account. This works once the agent has finished
  its turn or stopped on an error, such as a used-up limit; a busy agent says
  so and stays where it is. Switchr never moves an agent on its own.
- **The badge.** Every agent shows its account's name in its row of the Agents
  list, in the account's colour. Press the dot beside an account on the
  Switchr page to pick one of the terminal's six colours; the colours follow
  the theme.
- **Thread titles.** Agents shows the working folder and the thread title.
  Hover over the label to read a long title. A custom pane name or a custom
  single-agent tab name takes priority. Switchr recognizes a launch label
  such as `Codex · main` by matching the current account badge. Tab names
  themselves stay unchanged. Without a title, the row uses the app name.

Codex and Claude supply live terminal titles. For Switchr-launched Antigravity
on Linux, the helper matches the foreground process's single open presence
lock to the title in that profile's local conversation index. It skips
ambiguous matches and never selects by folder or recency. Only the title
is added to the account snapshot in Herdr's persisted shared mod state.
Conversation text and previews are excluded.

On Linux, some Codex versions hide foreground details from Herdr. For an
explicit Switchr launch, the badge can still show the profile selected at
startup while the original shell is waiting for that Codex process.

If you run `codex resume <thread-uuid>` in a plain Linux shell, the Codex
app server may hold the thread's writer lock. Switchr checks the exact
foreground command, the live lock and the server's listening control socket
to identify a single account. This restores the badge, live title and
available subagents even when several threads share one server. If the
account is ambiguous, Switchr leaves the badge blank. A badge recovered by
either method cannot authorize an account move. Use **+** to start another
account in a separate tab.

**Subagents in the Agents list.** Click the chevron or the parent icon to
expand or fold the list. Groups start folded. For Codex, `2/3` means two
of three subagents are working. Expand to see names, nicknames and the latest
turn status. Working subagents appear first. Within the working and remaining
groups, the most recently updated thread comes first. Nested subagents stay
under their parent. To inspect a thread, use `/subagents` inside its Codex tab.
Herdr child terminals still open through their own rows.

**Read another agent's output.** Right-click its row in **Agents**.
Choose **Copy hc read** if the reader runs on the same machine as the
target (`hc read --lines 100 t7`). Choose **Copy hc read (desktop)** if the
reader runs on the connected desktop (`hc read --lines 100 box/t7`).
Paste the command into Claude Code or another agent and ask it to summarize
the output. Clicking the menu only copies the command.

The command requests the current screen and up to 100 lines of terminal
history. A full-screen CLI may briefly scroll and restore its view, or
return only the visible screen while busy. Use `--lines 0` for screen only.
The terminal ID can outlast a conversation or account change.
Codex subagents without separate Herdr terminals have no individual hc address.

**Work with an existing agent.** Right-click the agent you want to involve
in **Agents** and choose **Copy Collaboration Prompt**. Paste into the agent
that will coordinate the work and add your request after `[My request]`.
Copying alone sends nothing. Specify who should do each part in ordinary language.

- “Ask the selected agent to review my draft and summarize the tradeoffs.”
- “Have the selected agent write a new HTML report using my draft as reference.
  Keep the original intact. Check that the new file opens and give me its path.”

Discussion and review stay read-only, usually for up to three rounds.
Each agent can edit files within its assigned scope. The coordinating agent
checks the target and its input before sending, waits for the result and
verifies it where possible. For a message-only request, it reports delivery
without waiting for a reply.
It gets the terminal address, the app identifier when available, and both
routes for a remote target. Copy a fresh prompt after a session or account change.

The helper on the machine running Codex reads Linux writer locks and
the Codex state and turn indexes during the existing Switchr poll. It uses
the foreground process and the thread spawn tree, never a folder or title.
A conversation resumed in the CLI can retain its original desktop client
label. It still appears under the CLI that holds its writer lock.
It sends only a group key and display metadata to the desktop. A missing
or ambiguous root hides the group. An unconfirmed active turn shows as
**Unknown**. This integration requires a compatible Codex CLI metadata
schema (tested with 0.177.1), including on remote Linux hosts accessed
from a Mac or Windows. Update the remote helper as well as the desktop mod.

Every extra Claude or Codex account shares instructions, memory, skills, settings and history
with the main one; only the login is its own. So a moved agent keeps all of it.
User-wide changes made inside an extra-account session (a new MCP server, a
trusted folder, a setting changed from inside it) don't stick — make them from
a main-account session.

**Accounts on remote Linux servers.** The remote Switchr page lists Claude,
Codex and Gemini accounts on the selected server. Each account has a **Start**
button. The **+** menu also has **Claude · Switchr**, **Codex · Switchr** and
**Gemini · Switchr (Antigravity)** to start each CLI on its server-side default account.
Remote Codex uses device login and a dedicated CLI process. The remote panel
shows login status without polling quota APIs. To move a conversation, use
the Agents list after the CLI reports a status and saves the conversation.

**Gemini accounts in Antigravity.** Under **Powr Pack → Switchr → Gemini accounts**,
**Start** opens the selected Google profile in Antigravity CLI. **+ → Gemini · Switchr (Antigravity)**
opens the default profile on the workspace machine. Both select Gemini 4 Neon (Low).
The standalone Antigravity entry uses the CLI's own account.

**Add Gemini account** opens Antigravity's Google login for a new alias. Each extra
alias has its own private home, file-based login and conversation history on that
machine. Existing alias names and defaults carry over. Choose **Finish login**
for an extra alias that only has an old Gemini CLI login. Right-click a
Switchr-managed Antigravity agent to open another account in the same folder in
a new tab. The original conversation stays with its account.

A remote Linux account can opt into one existing local Codex inference proxy.
Set its exact `http://127.0.0.1:PORT/v1` address as `openai_base_url` in the
Codex account config. Put the same URL and the owning systemd user service in
`~/.config/herdr-switchr/codex-proxy.json`, for example
`{"url":"http://127.0.0.1:8123/v1","service":"my-codex-proxy.service","machine_id":"<contents of /etc/machine-id>"}`.
Give the file mode 600 and keep its enclosing directories owner-controlled.
Switchr checks the listener before launching or moving. For every new HTTP or
WebSocket connection, a session-local relay verifies that the service's main
process accepted that connection before forwarding the request path, headers or body. Login and account
management use the official endpoints.
The proxy receives the selected account's native inference requests. For web
models served by a browser session, the proxy's browser login determines the account.

To add a remote server, install this fork on the desktop and connect the
server in Herdr. On the server, put `hc`, `agy` and any
installed `claude` or `codex` executables on PATH,
then run the following as the user that owns its Herdr terminals:

```sh
git clone https://github.com/Vandermode/herdr-powrpack ~/.local/share/herdr-powrpack
python3 ~/.local/share/herdr-powrpack/scripts/install-remote-switchr.py
```

The installer creates `~/.local/bin/herdr-switchr`. Keep that directory
on your login shell's PATH for the **+** menu. After updating the checkout
or changing Node installations, rerun the installer to refresh its paths.

Codex moving was tested only with the native Codex binary. A Codex installed
through npm (a node wrapper) is not recognised yet; moving it then refuses and
leaves the agent as it is.

**Show the account in Claude Code's status line.** A status line script can
read `CLAUDE_CONFIG_DIR`: an extra account runs with
`${XDG_DATA_HOME:-~/.local/share}/switchr/claude/<name>`, and no variable means
main. This prints the account name (main's label comes from Switchr's
`accounts.json`):

```bash
#!/usr/bin/env bash
data="${XDG_DATA_HOME:-$HOME/.local/share}/switchr"
if [ -n "$CLAUDE_CONFIG_DIR" ] && [ "$(dirname "$CLAUDE_CONFIG_DIR")" = "$data/claude" ]; then basename "$CLAUDE_CONFIG_DIR"
else jq -r '.main.claude // "main"' "$data/accounts.json" 2>/dev/null || echo main; fi
```

The copy of the Agents list is made by the installer from the Agents list of
the Herdr you have, so run the installer again after a Herdr update to bring the
copy up to date. If a Herdr update changes the list too much to copy, the
installer says so; adding, starting and the new-agent menu still work, only the
badge and the right-press menu are missing.

#### Persistent sessions on a remote Linux machine

With Switchr enabled, open **+** or **Ctrl+Shift+A** in a remote space.
Press the agent digit directly or **0** for a shell. Each launch creates
a separate tmux session in the space's directory. Codex uses the selected
account. Claude and Gemini (Antigravity) use their Switchr defaults.
Pending sign-ins open the ordinary login flow. **Ctrl+Shift+T** keeps its
normal terminal binding.

For one direct launch, press **N** before the agent digit. Reopening the
menu restores the tmux default. If the helper or program is unavailable,
the menu requires this explicit choice before launching without protection.

On the Linux host, install remote Switchr, then run
`python3 -I scripts/herdr-safe.py install` from this checkout as the same
user. Use tmux 3.2a or newer and systemd with cgroup v2. Start tmux from
a separate SSH login outside Herdr. The helper checks the login scope
and requires tmux to stay up without clients. It leaves global tmux
options and systemd policy alone.

By default the helper uses the standard tmux server. If it is missing,
start it with `tmux new -d -s anchor`. To keep Herdr independent of tools
that restart that server, use the following commands in your SSH login
before starting any managed sessions. Switching sockets hides the previous
list and does not move any running process.

```sh
mkdir -p -m 700 "$HOME/.local/state/herdr-powrpack/private-tmux"
~/.local/bin/herdr-safe start-private
~/.local/bin/herdr-safe list
```

The directory selects a private socket for both the launcher and status relay.
The private server starts with an empty tmux configuration and one sleeping
anchor. After a reboot, repeat only `~/.local/bin/herdr-safe start-private`
over SSH and reopen **+**. On an existing private server the command keeps
sessions running and applies the Antigravity wheel adjustment described below
when the relevant keys still have their default bindings. To switch back,
finish all private sessions first, then move the private directory aside
after that server has exited.

**Automatic recovery.** On a compatible Herdr Core, a new or reconnected
persistent tab registers a resume command for its specific tmux pane.
If the terminal holder exits, Core can attach to the same process in
the original kept tab. Recovery checks the terminal, server, session,
pane and process identities. It skips shared clients, split layouts,
monitors and changed targets. An intentional detach stays detached.
Use **+ → R** for the most recent detached task, or **+ → T** to pick one.
If the host or tmux server itself stopped, only saved history may remain.
After confirming the original process has ended, an explicit history ID
can reopen a conversation in its project directory. Choose the correct
account. Run just the matching command with a full conversation UUID in
`$conversation_id`.

| Program | Reopen one saved conversation |
| --- | --- |
| Codex | `~/.local/bin/herdr-safe new codex secondary --resume "$conversation_id"` |
| Claude Code | `~/.local/bin/herdr-safe new claude --resume "$conversation_id"` |
| Gemini | `~/.local/bin/herdr-safe new gemini --resume "$conversation_id"` |

**Faster Bash startup.** For a Bash login that sources `~/.bashrc`, run
`python3 -I scripts/fast-resume.py install` on the Linux host. This
opt-in step saves a backup under `~/.local/state/herdr-powrpack/`.
A reconnect skips the rest of Bash startup, including Conda and NVM.
The guard also handles a second holder loss when Core opens a plain
Bash instead of replaying a resume command. It uses a private record
beside the Core socket, without capturing commands, prompts or tokens.

If recovery opens many ordinary shells, use
`python3 -I scripts/fast-resume.py install --conda-prefix "$HOME/anaconda3"`
with your actual prefix. The installer checks the stock Bash block, hook
and standard base activation before writing anything. Eligible Herdr shells
source the Conda profile and apply the verified base settings without
running the Conda CLI. Existing environments, ordinary SSH logins and fresh
agent launches keep their usual startup. Run the installer again after
a Conda update. Use `python3 -I scripts/fast-resume.py remove` to remove
both Bash changes and preserve unrelated edits.

- On a persistent **Terminal** or agent tab, use **×**, right-click **Close** or the
  standard tab-close shortcut (**Ctrl+Shift+W**, **Cmd+W** on macOS).
  When **End session** appears, press **Enter** or click it. **Esc** cancels.
  Ending closes the tmux pane and waits for its shell or agent to exit.
  This can interrupt a command or an agent you started inside the shell.
  Saved conversations remain available.
  Separate Claude background jobs may continue. **Keep running** closes the
  tab but leaves the process running, including any conversation lock it owns.
  **Cancel** leaves both open. Standard launches retain normal tab closing.
- Ending from an open tab requires one verified client, one window and one unshared pane.
  The remote helper checks the terminal, client and pane again before
  closing. For shells opened with **+ → 0** it also checks the original
  launcher and foreground job. If that job changes, reopen the dialog.
  Shared, split or unverified sessions have no End action.
  Network loss, app restarts and detaching with **Ctrl+B**, then **D** still
  preserve tmux. You can also end a shell at its prompt with `exit`.
- The **+** menu shows **Resume on this machine** as soon as tmux responds.
  Program and account discovery run in the background. Select a row or
  press **R** for the most recently active detached task. The helper checks again
  for another client before attaching. **T** opens the complete list.
  Clicking **Attached** there explicitly shares the existing terminal.
  Reconnect to the original process to keep working. Starting a second CLI
  on the same saved thread can leave Codex read-only or split Claude's work.
  If Codex already shows a read-only copy, end the original first and use
  **R** on the read-only screen to retry.
- In **Resume on this machine** or **Persistent sessions**, use **×** beside a
  detached task, then press **Enter** or click **End session**. **Esc** cancels.
  The menu stays open after a confirmed exit. This can interrupt running
  commands. Separate background jobs may continue. The helper rechecks the
  original launcher, pane, foreground job and absence of attached clients.
  Attached, linked, split and unverified sessions have no **×** here.
  Update both the desktop menu and the remote helper to enable this action.
- **T → M** starts or reconnects the optional pressure monitor. Stop it with
  **Ctrl+C**. Every two seconds it samples PSI, memory, disks and the top
  20 processes by RSS for this user. It keeps a minute of history in memory.
  A disappearing Herdr holder or memory PSI full avg10 crossing 50% saves
  that history and 90 seconds after the last trigger in private JSON Lines
  files under `~/.local/state/herdr-watch` (10 files, 4 MiB each).
  These events can also occur during ordinary restarts. No command lines,
  terminal content or environment variables are logged.

The **+** menu, remote Switchr **Start** button and persistent agent account
menu protect new launches. Sign-in tabs stay direct. A host reboot or loss
of the tmux server still ends persistent sessions.

New persistent sessions start at the terminal's reported size and hide
their own tmux status bar. They use `tmux-256color` when available and
pass through a truecolor capability advertised by the launching terminal.
These choices leave global tmux settings alone. Reattaching keeps the
environment of the original CLI process.

In persistent **Gemini (Antigravity)** sessions, scroll up to read tmux
history. Scroll to the bottom or press **q** to resume live output.
Hold **Shift** while dragging to select text in Herdr.

On the dedicated Herdr tmux server, the first upward wheel report
moves one line. Subsequent reports scroll one line in either direction,
including trackpad gestures. This applies to single-pane Antigravity
sessions with the standard tmux wheel bindings. Programs that handle
their own mouse events still receive them directly. The helper leaves
custom bindings and the default tmux server alone.

New Antigravity launches set this up automatically. To apply it to open
tabs after updating the Linux helper, run `~/.local/bin/herdr-safe start-private`
from an independent SSH login. This keeps the current sessions connected.

New persistent Codex sessions enable mouse reporting in their own tmux
session. The wheel scrolls Codex history. Hold **Shift** and drag for a
Herdr text selection. Full-screen selection covers the visible screen.
The launcher passes the Herdr foreground and background at startup so tmux
can answer OSC 10/11. Older menus default to Paper (`#25272c` on white).
Theme changes and reconnects leave the running CLI's original palette intact.

For the optional white-background preset, run
`python3 -I scripts/herdr-safe.py install-theme` from this checkout on
the Linux host. It adds `~/.codex/themes/herdr-paper-v1.tmTheme` without
editing Codex settings. The managed white-background launcher selects it
for new Codex processes. Codex uses the same theme for its colored status
line and code highlighting. Dark and direct launches keep their own theme.

**Agents and notifications.** For a managed single-pane agent, the helper
uses a per-pane tmux pipe to answer the OSC 7501 capability query and
forward validated status, reason and progress to attached Herdr clients.
It reads the live byte stream locally without logging it. It never forwards
terminal text, titles, prompts or commands. Ordinary shells and unrelated
tmux sessions have no such pipe. If another program owns the pipe, it is
left alone. Update both remote Switchr and the desktop Powr and Switchr
Agents mods along with the helpers.

Separately, Switchr reads the verified Codex or Claude pane title as
display metadata. The Agents list uses it in place of automatic tmux
labels and keeps custom names. The latest title can appear in Herdr's
local shared state. Title checks have a separate time budget and never
send the title to the terminal. Use Herdr panes for splits. Manually
splitting a managed tmux window or switching its client to another
session breaks the one-to-one identity check for accounts and reporting.

Claude can also supply status from its PID-verified session record.
When Claude parks the interactive session to display a background job,
the front end may report idle throughout that job. The helper looks for
a unique match between the managed pane title and a live worker
in that Claude profile and directory. It accepts the exact name with or
without Claude's leading `✳ ` marker. Overlapping names or pane titles
remain ambiguous. It checks the executable, PID,
start time, job ID and session ID before using the job's reported state.
The Claude worker lookup uses the title as a local matching hint.
A newer busy timestamp from the verified worker starts a turn even when
the job summary still says the previous turn finished. If the daemon marks
the job active and clears the completion time, a later metadata update does
not end that turn. A completed turn may include a suggested reply while
the daemon still reports a block. Herdr shows **Idle** once the verified
worker has returned to idle at or after the result, the suggestion matches
the follow-up record and no work remains in flight.
When the request clears, the summary can still say blocked for
the next turn. In that case the helper shows **Working** or **Idle** when
the worker and the daemon's activity indicator agree. Permission requests,
interactive questions and sign-in prompts still show **Needs you**.
For older interactive sessions without native reports, background shell
commands alone do not keep the agent Working.
For an attached job that remains running, the relay also checks the
daemon's idle indicator before treating those commands as background work.
If the match becomes ambiguous, existing viewers keep the last confirmed
state until the association recovers or Claude returns to the front end.
New viewers wait for a verified state. A failed lookup never ends a turn.

Run `~/.local/bin/herdr-status repair` once to follow older managed Claude
sessions that have no pipe. This leaves existing relays alone. New launches
use the installed version of the relay. Other pre-upgrade tabs need a new
launch for native reporting. The **Connected** row indicates a live program without
a reliable state, for example during some first-run prompts. Completion
alerts require an attached Herdr client and a reported turn. Reattaching
does not replay an old completion. Explicitly sharing one session in
multiple terminals can generate one alert per attached terminal.
For remote tmux alerts, the Windows listener records the verified session,
pane and process instance. Clicking the alert checks that identity again.
When the instance cannot be verified, the alert cannot redirect to it.

To use another account, right-click a reporting agent and select the account.
Switchr opens a separate persistent tab in the same project and leaves the
original conversation running. It never types a quit command into tmux.

#### Use the account's Codex app server by default

Switchr can start new Codex threads on the selected account's managed
Linux or WSL app server. Both the numbered **+** launches and **Start**
use that account's private control socket. The tmux option still controls
the lifetime of the terminal. The app server owns the thread. Reopening
an existing tmux session leaves its original process alone.

Update the desktop Switchr menu, the machine's Switchr launcher and
`herdr-safe` together. On each Linux machine or WSL distribution, install
the managed Codex app server and sign in with ChatGPT for each account.
Create `~/.config/herdr-switchr/codex-launch.json` with mode `0600` in
a private directory with mode `0700` and the following contents.

```json
{"version": 1, "mode": "shared"}
```

When using the WSL desktop integration, refresh the managed program
entries with Switchr's **Make default** action if they predate this update.
The new-menu mod resolves each account independently of those entries.
The launcher connects with `--remote unix://` and uses the managed CLI by default. It
starts a missing service on demand. A missing login, a custom provider
relay or a conflicting socket stops the launch. It never substitutes
another account. An explicit `--no-daemon` remains a standalone launch.
To restore standalone defaults set the mode to `standalone`.

**Connect your devices once per host and account.** In the new Codex
terminal open `/rc`, enable Remote if needed, then select **Add device**.
Use the pairing code only in the official device setup flow. Repeat for
each controller. Sign in with the matching ChatGPT account and workspace.
A desktop SSH connection to the default home reaches that home's live
threads. Select the other account's connected host to control its threads.
Account labels are local to each machine. The launcher does not enable
Remote, pair devices or change an existing thread's owner.

#### Resume Codex from Herdr

Press **Alt+Shift+A** in a personal layout. The picker opens on the active
machine, including when the terminal is already running an older Codex.
Search by name, folder, account or thread ID. Use **↑/↓** to select,
**Tab** to change the account under **Open with**, **Shift+Tab** to toggle
the current folder and all folders, and **Enter** to open. **Esc** cancels.
The installer leaves existing shortcut assignments intact.

The left column shows where a conversation was found. **shared** means
both sign-ins listed the same ID. The time shows the last conversation
update. **Locked by main** means the main server holds the write lock,
even when the agent is idle. Choose **main** to join it. To use
**secondary**, close the conversation on the clients using main, including
the desktop or mobile app, and let Codex release it. Closing a Herdr tab
with **Keep running** leaves its terminal connected.

The picker checks visible locks every 2.5 seconds and checks the selected
ID again on Enter or click. It keeps an explicit **Open with** choice
while you wait. Once the lock clears, press **Enter** to resume the
original thread. A refresh never opens a tab, releases a lock or forks a
conversation. Without an explicit choice the picker prefers the writer,
then the single listing account, then the configured default.

Install the updated menu and `switchr.py` with `switchr_history.py` beside
it on each machine. Use the shared mode above and the remote persistent
session helper for SSH spaces. The picker asks the installed Codex app
server for each signed-in profile's own active CLI and desktop threads.
It merges IDs in memory and passes the selected ID to `resume` in a new
tab in its original folder. Only the two configured aliases `main` and
`secondary` participate. The picker keeps no history database. It depends
on Codex's app-server listing API and resume command, independently of the
version or behavior of the terminal's built-in `/resume` screen.

**Optional native picker integration.** If you already maintain a trusted
two-profile Codex TUI build, you may opt into its in-terminal `/resume`
by placing a private `codex-resume.json` next to `codex-launch.json`.
Use the verified release and the SHA-256 of that build's executable.

```json
{"version":1,"release":"0.180.0","sha256":"<64 lowercase hexadecimal digits>"}
```

The picker executable and its private `resume-profiles.json` must live in
`~/.local/share/codex-shared-resume/<release>/bin/` with user-only access.
Keep all profile identifiers on the machine. Switchr checks the pin and
the installed release before launching that client. Only the official
managed executable starts the background service. A changed version or
invalid pin falls back to the stock client. The Herdr shortcut works
without this optional package. Remove the pin to opt out.

#### Share one Codex thread with desktop and Remote

The optional **Codex · shared** shortcut connects a Herdr terminal to the
existing Codex app server on the remote Linux host. It uses the default
`main` profile, the same client selection and the private Unix socket.
Use the same host and account in Codex desktop and in ChatGPT's Codex
Remote view. The original conversation stays on that host. Account filters
can hide conversations created under a different login.

After installing the menu and Linux helper, create the private file
`~/.config/herdr-switchr/shared-codex.json` on that host. The directory
must have mode `0700` and the file mode `0600`. Replace both placeholders
with the saved thread's absolute project directory and exact UUID.

```json
{
  "version": 1,
  "folder": "/absolute/project/directory",
  "thread": "12345678-1234-1234-1234-123456789abc"
}
```

By default the shortcut matches the space's saved folder. If this differs
from the current project, add a `"space"` field with the machine-local
`herdr.space` label from `hc get <terminal> --json` on the host. That
space ID takes precedence over folder matching. The helper still checks
the saved thread's actual project and starts there.

In the matching space open **+ → Codex · shared** or press **Ctrl+Shift+A**
then **S**. Check the title. **In use** means a separate process owns the
thread. Wait for its jobs to finish, quit that Codex client, and reopen
the menu. **Keep running** retains the lock. When **Ready** or **Join**
appears, press **Enter** in the preview to connect. The helper rechecks
the target and writer before launch. It never stops a client, removes a
lock, pairs a device or switches accounts. Removing the pin hides this
shortcut. Numbered shortcuts follow the machine’s default launch mode.

This integration uses the Linux Codex `state_5.sqlite` index and the managed
app-server layout. A missing server or incompatible index disables the
shortcut. Desktop and phone access still depend on the server's settings,
pairing and workspace permissions.

## For coding agents

From inside a Herdr pane:

```bash
./bridge.py workspace-tabs                     # the tabs of this space, as JSON
./bridge.py open-url http://localhost:3000     # open a page without taking focus
./bridge.py status                             # what the panel shows, as JSON
./bridge.py crashes                            # when the browser went down, and how
```

For Claude Code, a wrapper attaches the Chrome DevTools MCP to the running
Browsr instead of launching a browser of its own:

```bash
claude mcp add --scope user chrome-devtools ~/Projects/herdr-powrpack/browsr-chrome-mcp.py
```

It puts a filter between the agent and the browser, so nothing an agent does
can raise the window or open a separate one on top of your typing. New tabs are
made in the background, in the space's group.

`skills/browsr/SKILL.md` tells an agent how to pick the right tab. Copy it to
`~/.claude/skills/browsr/SKILL.md` and replace `<browsr>` with your checkout.

## How it works

```text
Herdr app ── powr / spacr mods ──exec──► bridge.py ──► Unix socket
                                                          │
                                                   native_host.py
                                                          │ native messaging
                                          dedicated Chromium + extension
                                                          │
         coding agent ── browsr-chrome-mcp.py ────────────┘  (DevTools on 127.0.0.1:39222)
```

The extension owns the tab groups, because nothing outside a browser extension
can see them. `bridge.py` follows the space in front from the app's
`view.json`, which the app rewrites on every switch, and tells the extension.

The DevTools port is fixed at `39222`, so restarting the browser does not strand
agent sessions, and is deliberately not `9222`, which a personal Chrome answers
on. Security model: [SECURITY.md](SECURITY.md).

If your browser is not found, point at it with
`export BROWSR_CHROMIUM=/path/to/your/browser` and run the installer again.

## Uninstall

```bash
~/Projects/herdr-powrpack/bridge.py cleanup
rm -r ~/.config/herdr-app/mods/powr ~/.config/herdr-app/mods/spacr
```

Switch Switchr off in the panel first, then
`rm -r ~/.config/herdr-app/mods/switchr-agents`. Extra accounts live in
`~/.local/share/switchr/`; delete it to forget them (main is never there), and
remove the `switchr-…` entries from `~/.config/herdr-app/programs.json`.

Cleanup also gives web links back to your previous browser if Herdr links
was on. Then switch back to your old layout (`ctrl-shift-l`) and delete `main-powr`,
and remove `alt-b` from `~/.config/herdr-app/keys.json`. Cleanup leaves the
browser profile, which holds your history and logins, and prints where it is.

## Development

```bash
./scripts/check.sh
```

Runs the Python tests, the extension tests and the syntax checks.
`herdr-app check mods/<name>` loads a mod once and reports what is wrong.

For the mobile integration test, run `python3 tests/run_native_sessions.py
--core /path/to/patched/herdr-core --agy /path/to/antigravity` inside an
isolated Linux network namespace with only loopback enabled. Put the test
Codex and Claude binaries on PATH. The harness starts a disposable Core,
agent homes and a local model endpoint, then exercises the native protocols.

This repository continues [Browsr](https://github.com/g00rek/browsr), with its
history.

## Licence

[MIT](LICENSE)
