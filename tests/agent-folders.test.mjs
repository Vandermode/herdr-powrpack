import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';

const file = new URL('../mods/switchr-agents-addon/switchr.js', import.meta.url);
const source = (await readFile(file, 'utf8')).replace('from "herdr"', 'from "data:text/javascript,export let shared,openOverlay"');
const { connectedPanes, switchrAgentTitle, switchrFolderNames, switchrSubagents } = await import('data:text/javascript,' + encodeURIComponent(source));

test("verified live tmux panes can be focused before a report without inventing an idle state", () => {
  const address = "server/t1";
  const term = {address, state:"live", pid:45, argv:["sh","-c","helper","herdr-safe"]};
  const pane = {terminal:address,pane:"p1"};
  const records = {[address]:{terminalPid:45, persistent:true,kind:"claude",account:"main"}};
  const rows = connectedPanes([term], [pane], [], records);
  assert.equal(rows[0].pane, "p1");
  assert.equal(rows[0].status, undefined);
  const wrapped = { ...term, argv:["sh","-c","wrapper","sh",...term.argv] };
  assert.equal(connectedPanes([wrapped],[pane],[],records).length,1);
  assert.deepEqual(connectedPanes([term], [pane], [{address}], records), []);
  assert.deepEqual(connectedPanes([term], [pane], [], {"other/t1":records[address]}), []);
  for (const change of [{state:"finished"}, {pid:46}, {argv:["bash"]}])
    assert.deepEqual(connectedPanes([{...term,...change}], [pane], [], records), []);
});

const live = (tab, agent) => tab.named ? tab.name : agent.title || tab.name;
const codex = { app: 'codex', title: 'Audit launch flow', program: { name: 'Codex' } };
const auto = { named: true, name: 'Codex · main' };
const main = { kind: 'codex', account: 'main' };

test("verified tmux thread titles replace automatic labels but respect manual names and accounts", () => {
  const row = { ...main, persistent:true, threadTitle:"Find regression", persistentSession:"herdr-project--codex-main--012345abcdef" };
  const tab = { named:true, name:"tmux · Codex · main" };
  const resolved = (name, record=row) => switchrAgentTitle(codex, {...tab,name}, false, record, live);
  assert.equal(resolved(tab.name), row.threadTitle);
  assert.equal(resolved(tab.name, {...row,folder:"/tmp/demo",threadTitle:"Fix tests | demo"}),"Fix tests");
  assert.equal(resolved(tab.name, {...row,folder:"/tmp/demo",threadTitle:"demo"}),"Codex");
  assert.equal(resolved("tmux · project / Codex · main · 012345"), row.threadTitle);
  for (const name of ["tmux · project / Codex · main · 112345", "tmux · Design", "tmux · Codex · secondary"])
    assert.equal(resolved(name), name);
  for (const record of [main, {...row,kind:"claude"}, {...row,account:"secondary"}])
    assert.equal(resolved(tab.name, record), tab.name);
  assert.equal(switchrAgentTitle({...codex,pane_name:"Manual"},tab,false,row,live),"Manual");
  const claude = {app:"claude-code",program:{name:"Claude Code"}};
  const cr = {kind:"claude",persistent:true,account:"main",threadTitle:"Fix tests"};
  for (const name of ["tmux · Claude Code","tmux · Claude · main"])
    assert.equal(switchrAgentTitle(claude,{named:true,name},false,cr,live), cr.threadTitle);
  assert.equal(switchrAgentTitle({app:"antigravity"},{named:true,name:"tmux · Gemini (Antigravity)"},
    false,{...cr,kind:"gemini"},live), cr.threadTitle);
});

test('only matching automatic launch names give way to thread titles', () => {
	assert.equal(switchrAgentTitle(codex, auto, false, main, live), codex.title);
	assert.equal(switchrAgentTitle(codex, auto, false, { ...main, account: 'other' }, live), auto.name);
	assert.equal(switchrAgentTitle(codex, auto, false, undefined, live), auto.name);
	assert.equal(switchrAgentTitle(codex, { named: true, name: '42' }, false, main, live), '42');
	assert.equal(switchrAgentTitle({ ...codex, pane_name: 'Review' }, auto, false, main, live), 'Review');
	assert.equal(switchrAgentTitle(codex, { named: true, name: 'Shared' }, true, main, live), codex.title);
	assert.equal(switchrAgentTitle(codex, auto, false, main, () => ''), 'Codex');
	assert.equal(switchrAgentTitle({ app: 'pi' }, auto, false, main, live), null);
	const claude = { app: 'claude-code', title: 'Fix tests', program: { name: 'Claude Code' } };
	assert.equal(switchrAgentTitle(claude, { named: true, name: 'Claude · work' }, false,
		{ kind: 'claude', account: 'work' }, live), 'Fix tests');
});

test('Antigravity uses only its own account metadata and retains manual names', () => {
	const row = { kind: 'gemini', account: 'work', threadTitle: 'Compare models' };
	const tab = { named: true, name: 'Gemini · work' };
	for (const app of ['agy', 'antigravity', 'antigravity-cli']) {
		assert.equal(switchrAgentTitle({ app }, tab, false, row, live), row.threadTitle);
		assert.equal(switchrAgentTitle({ app }, { named: false, name: '3' }, false, row, live), row.threadTitle);
		assert.equal(switchrAgentTitle({ app }, { named: true, name: 'Custom' }, false, row, live), 'Custom');
		assert.equal(switchrAgentTitle({ app }, undefined, false, { ...row, kind: 'codex' }, live), 'Antigravity');
		assert.equal(switchrAgentTitle({ app }, undefined, false, { ...row, threadTitle: 123 }, live), 'Antigravity');
		assert.equal(switchrAgentTitle({ app, title: 'Live' }, tab, false, row, live), 'Live');
	}
});

test('each row uses its own terminal folder, including across machines', () => {
	const names = switchrFolderNames([
		{ address: 'server/t1', cwd: '/home/weik/code/DeepO' },
		{ address: 'server/t2', cwd: '/home/weik/code/LAFA/' },
		{ address: 't1', cwd: 'C:\\work\\faculty' },
		{ address: 't2', cwd: null },
	]);
	assert.deepEqual([...names], [['server/t1', 'DeepO'], ['server/t2', 'LAFA'], ['t1', 'faculty']]);
});

test('filesystem roots and UNC shares retain meaningful names', () => {
	const paths = ['/', 'C:\\', '\\\\host\\share\\', '/tmp/literal\\backslash'];
	const names = switchrFolderNames(paths.map((cwd, i) => ({address: 't' + i, cwd})));
	assert.deepEqual([...names.values()], ['/', 'C:\\', 'share', 'literal\\backslash']);
});

test('subagents start folded, stay open through refresh and reset on replacement', () => {
	const view = {};
	const remote = { address: 'server/t1', app: 'codex' };
	const local = { address: 't1', app: 'codex' };
	const rows = [{ name: 'fab', status: 'working' }, { name: 'apps', status: 'done' }];
	const data = { 'server/t1': { kind: 'codex', subagents: { key: 'one', rows } } };
	const render = () => switchrSubagents(view, [remote, local], data);
	let group = render();
	assert.equal(group.open(remote), false);
	assert.deepEqual(group.children(local, []), []);
	const kids = group.children(remote, []);
	assert.equal(group.count(kids, kids.map(k => k.t.status)), '1/2');
	group.toggle(remote);
	group = render();
	assert.equal(group.open(remote), true);
	assert.equal(group.open(local), false);
	group.toggle(remote);
	assert.equal(group.open(remote), false);
	group.toggle(remote);
	data['server/t1'].subagents.key = 'two';
	assert.equal(render().open(remote), false);
});

test('native terminals stay navigable and foreign or invalid trees are ignored', () => {
	const view = {};
	const agent = { address: 't1', app: 'claude-code' };
	const data = { t1: { kind: 'codex', subagents: { key: 'k', rows: [{ name: 'fab', status: 'working' }] } } };
	const group = switchrSubagents(view, [agent], data);
	const native = [{ t: { address: 't2', status: 'working' } }];
	assert.deepEqual(group.children(agent, native), native);
	assert.equal(group.count(native, ['working']), '1');
	assert.equal(group.open(agent), false);
	group.toggle(agent);
	assert.equal(group.open(agent), true);
	const replacement = switchrSubagents(view, [{...agent, app: 'codex'}], {});
	assert.deepEqual(replacement.children(agent, []), []);
});
