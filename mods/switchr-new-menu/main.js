import NativeMenu from "./native-menu.js";
import { checking, spaces, panes, terminals, knownAgents, exec, shared, run } from "herdr";
import { switchrArgv } from "./switchr-machine.js";
import { agentMenu, codexAccounts, findLoginTab, hasCodex } from "./accounts.js";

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
      let codex = [];
      try {
        agents = await knownAgents({ on });
        const native = agents.find(a => a.key === "codex" && a.installed);
        if (native && (!enabled || native.run?.[0] === "codex")) codex = [native];
        if (enabled && hasCodex(agents)) {
          const [cmd, ...args] = launcher(["list", "--kind", "codex", "--no-usage", "--json"]);
          const result = await exec(cmd, args, { on, timeout: 8000 });
          if (result.code !== 0) throw new Error("Account lookup failed");
          codex = codexAccounts(agents, JSON.parse(result.stdout), launcher);
        }
      } catch {
        this.failed = true;
        if (agents.length) {
          this.problem = "Switchr could not list Codex accounts on this machine.";
        }
      }
      this.agents = agentMenu(agents, codex, enabled ? launcher : null);
      cx.notify();
    });
  }

  launch(agent, space) {
    const all = spaces();
    if (space?.id !== this.spaceId || all.find(s => s.active)?.id !== this.spaceId) return;
    if (agent.signIn) {
      let login;
      try {
        login = findLoginTab(all, panes(), terminals(), space?.machine, agent.run);
      } catch {
        // If the core snapshot is unavailable, open the explicit login command below.
      }
      if (login) {
        if (login.space !== this.spaceId) run("space.select", { id: login.space });
        run("tab.select", { id: login.tab });
        return;
      }
    }
    run("tab.new", { space: this.spaceId, argv: agent.run, ...(agent.tabName ? { name: agent.tabName } : {}) });
  }
}
