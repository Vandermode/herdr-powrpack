import NativeMenu from "./native-menu.js";
import { checking, spaces, knownAgents, exec, shared, run } from "herdr";
import { switchrArgv } from "./switchr-machine.js";
import { hasCodex, isCodexRow, withCodexAccounts } from "./accounts.js";

const LOCAL_SWITCHR = "herdr-switchr";

export default class SwitchrMenu extends NativeMenu {
  init(_props, cx) {
    const space = spaces().find(s => s.active);
    this.spaceId = space?.id;
    const on = space?.machine ?? null;
    const enabled = shared("powr.modules")?.switchr === true;
    const launcher = args => switchrArgv(LOCAL_SWITCHR, on, args);
    this.agents = [];
    this.handle = cx.focus_handle();
    this.handle.focus();
    if (checking()) return;
    cx.spawn(async cx => {
      // Leave digits unassigned until discovery finishes so an async refresh
      // cannot move an already displayed shortcut to another account.
      let agents = [];
      try {
        agents = await knownAgents({ on });
        if (enabled && hasCodex(agents)) {
          const [cmd, ...args] = launcher(["list", "--kind", "codex", "--no-usage", "--json"]);
          const result = await exec(cmd, args, { on, timeout: 8000 });
          if (result.code !== 0) throw new Error("Account lookup failed");
          agents = withCodexAccounts(agents, JSON.parse(result.stdout), launcher);
        } else if (enabled) {
          agents = agents.filter(a => !isCodexRow(a) || a.key === "codex");
        }
      } catch {
        this.failed = true;
        if (agents.length) {
          this.problem = "Switchr could not list Codex accounts on this machine.";
          agents = agents.filter(a => !isCodexRow(a) || (a.key === "codex" && a.run?.[0] === "codex"));
        }
      }
      this.agents = agents;
      cx.notify();
    });
  }

  launch(agent, space) {
    if (space?.id !== this.spaceId || spaces().find(s => s.active)?.id !== this.spaceId) return;
    run("tab.new", { space: this.spaceId, argv: agent.run, ...(agent.tabName ? { name: agent.tabName } : {}) });
  }
}
