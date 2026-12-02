import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { makeChrome } from './chrome_stub.mjs';

// The worker is a script that only ever touches the browser through the global
// `chrome`, so running its source with `chrome` bound as an argument gives every
// test a genuinely fresh worker. Importing it repeatedly would not: Node hands
// back the same module instance, side effects and all.
const SOURCE = readFileSync(
	fileURLToPath(new URL('../extension/service-worker.js', import.meta.url)),
	'utf8'
);
const SESSION = '/home/tester/.config/herdr/herdr.sock';
// Herdr's session id and the workspace id are joined by a unit separator.
const key = workspaceId => `${SESSION}\u001f${workspaceId}`;

/** Boot one fresh service worker against a fresh in-memory browser. */
async function boot(model) {
	const harness = makeChrome(model);
	// eslint-disable-next-line no-new-func
	new Function('chrome', SOURCE)(harness.chrome);
	for (let attempt = 0; attempt < 200 && !harness.port; attempt += 1) {
		await new Promise(resolve => setTimeout(resolve, 1));
	}
	assert.ok(harness.port, 'the worker never opened its native port');
	return harness;
}

// Groups are made around a page, so a space gets one when a page opens there.
function withPage(workspaceId, label) {
	return {
		type: 'open_tab', session_id: SESSION, workspace_id: workspaceId,
		workspace_label: label, url: `https://example.com/${workspaceId}`,
	};
}

function created(workspaceId, label) {
	return { type: 'workspace', event: 'created', session_id: SESSION, workspace_id: workspaceId, label };
}

test('a workspace that already owns a group in another window is not given a second one', async () => {
	// The reboot shape: a stray launch left a second window behind, and the
	// group Herdr made earlier sits in the window that is not the managed one.
	const harness = await boot({
		windows: [1, 2],
		tabs: [{ id: 50, windowId: 2, groupId: 500 }],
		groups: [{ id: 500, windowId: 2, title: 'api' }],
		storage: {
			herdrBrowserState: {
				windowId: 1,
				groups: { [`${SESSION}w16`]: 500 },
				lastActiveTabs: {},
			},
		},
	});

	await harness.deliver(withPage('w16', 'api'));

	assert.deepEqual(harness.strip().map(({ title, windowId, tabs }) => ({ title, windowId, tabs })), [{ title: "api", windowId: 2, tabs: 1 }]);
});

test('syncing the same workspaces twice leaves the strip unchanged', async () => {
	const harness = await boot({ windows: [1] });

	for (const round of [1, 2]) {
		await harness.deliver(withPage('w16', 'api'));
		await harness.deliver(withPage('w1M', 'docs-site'));
		await harness.deliver(withPage('w1R', 'web'));
		assert.equal(harness.strip().length, 3, `round ${round} changed the strip`);
	}

	assert.deepEqual(
		harness.strip().map(group => group.title),
		['api', 'docs-site', 'web']
	);
});

test('two workspaces sharing a label keep one group each', async () => {
	const harness = await boot({ windows: [1] });

	await harness.deliver(withPage('w16', 'api'));
	await harness.deliver(withPage('w22', 'api'));

	assert.deepEqual(
		harness.strip().map(group => group.title),
		['api', 'api']
	);
});

test('closing a workspace closes its group', async () => {
	const harness = await boot({ windows: [1] });
	await harness.deliver(withPage('w16', 'api'));
	await harness.deliver(withPage('w1M', 'docs-site'));

	await harness.deliver({
		type: 'workspace',
		event: 'closed',
		session_id: SESSION,
		workspace_id: 'w16',
	});

	assert.deepEqual(
		harness.strip().map(group => group.title),
		['docs-site']
	);
	assert.equal(harness.state.tabs.filter(tab => tab.groupId !== -1).length, 1);
});

test('opening a page from an agent does not rename the group', async () => {
	const harness = await boot({ windows: [1] });
	await harness.deliver(withPage('w1R', 'web'));

	// The agent shell knows the workspace id and nothing else.
	await harness.deliver({
		type: 'open_url',
		session_id: SESSION,
		workspace_id: 'w1R',
		url: 'http://localhost:5173/',
		focus: false,
	});

	assert.deepEqual(harness.strip().map(group => group.title), ['web']);
	assert.ok(harness.state.tabs.some(tab => tab.url === 'http://localhost:5173/'));
});

/** Spaces that each have a page open, then the list that names them. */
async function withPages(harness, session, ...pairs) {
	for (const [workspace_id, label] of pairs) {
		await harness.deliver({ ...withPage(workspace_id, label), session_id: session });
	}
	return harness.deliver(workspaceSet(session, ...pairs));
}

function workspaceSet(session, ...pairs) {
	return {
		type: 'workspace_set',
		session_id: session,
		workspaces: pairs.map(([workspace_id, label]) => ({ workspace_id, label })),
	};
}

test('a sync takes away the group of a workspace Herdr no longer has', async () => {
	// The event that would have closed it arrived while the bridge was down and
	// is never resent, so only the full list can put this right.
	const harness = await boot({ windows: [1] });
	await withPages(harness, SESSION, ['w16', 'api'], ['w1R', 'web'], ['w9', 'tmp']);
	assert.equal(harness.strip().length, 3);

	await harness.deliver(workspaceSet(SESSION, ['w16', 'api'], ['w1R', 'web']));

	assert.deepEqual(harness.strip().map(group => group.title), ['api', 'web']);
});

test('a sync leaves another Herdr session alone', async () => {
	const other = '/home/tester/.config/herdr/other.sock';
	const harness = await boot({ windows: [1] });
	await withPages(harness, other, ['w1', 'their-app']);
	await withPages(harness, SESSION, ['w16', 'api']);

	await harness.deliver(workspaceSet(SESSION, ['w16', 'api']));

	assert.deepEqual(harness.strip().map(group => group.title), ['their-app', 'api']);
});

test('a sync that lists nothing takes nothing away', async () => {
	// Herdr failing to answer must not read as "the user has no workspaces".
	const harness = await boot({ windows: [1] });
	await withPages(harness, SESSION, ['w16', 'api']);

	await harness.deliver(workspaceSet(SESSION));

	assert.deepEqual(harness.strip().map(group => group.title), ['api']);
});

test('the extension can describe the strip it is showing', async () => {
	// Nothing outside the extension can see tab groups, so a panel that reports
	// on Browsr has to be able to ask it.
	const harness = await boot({ windows: [1] });
	await withPages(harness, SESSION, ['w16', 'api'], ['w1R', 'web']);

	const answer = await harness.deliver({ type: 'status', session_id: SESSION });

	assert.equal(answer.ok, true);
	assert.equal(answer.result.windows, 1);
	assert.deepEqual(
		answer.result.groups.map(group => group.title),
		['api', 'web']
	);
	assert.equal(answer.result.groups[0].tabs, 1);
	assert.equal(typeof answer.result.ungrouped, 'number');
});

test('refreshing the list does not collapse the group the user is in', async () => {
	// Collapsing every group on each refresh left nothing open whenever a
	// workspace was closed, because the active one had not changed and so
	// nothing expanded it again.
	const harness = await boot({ windows: [1] });
	await withPages(harness, SESSION, ['w16', 'api'], ['w1R', 'web']);
	await harness.deliver({
		type: 'workspace', event: 'focused', session_id: SESSION,
		workspace_id: 'w16', label: 'api',
	});
	const open = () => harness.state.groups.filter(group => !group.collapsed).map(g => g.title);
	assert.deepEqual(open(), ['api']);

	await harness.deliver(workspaceSet(SESSION, ['w16', 'api'], ['w1R', 'web'], ['w2', 'new']));

	assert.deepEqual(open(), ['api'], 'the refresh closed the group in front');
});

test('a list of spaces makes no groups, so no empty tabs', async () => {
	const harness = await boot({ windows: [1] });
	await harness.deliver(workspaceSet(SESSION, ['w16', 'api'], ['w1R', 'web']));
	assert.deepEqual(harness.strip(), []);
	assert.equal(harness.state.tabs.length, 0);
});

test('a group starts folded, unless its space is the one in front', async () => {
	const harness = await boot({ windows: [1] });
	await harness.deliver({
		type: 'workspace', event: 'focused', session_id: SESSION, workspace_id: 'w1R', label: 'web',
	});
	await harness.deliver(withPage('w16', 'api'));
	await harness.deliver(withPage('w1R', 'web'));
	assert.deepEqual(harness.state.groups.map(g => [g.title, g.collapsed]), [['api', true], ['web', false]]);
});

test('group ids left over from a previous browser run are dropped, not carried', async () => {
	const harness = await boot({
		windows: [1],
		storage: {
			herdrBrowserState: {
				windowId: 99,
				groups: { [`${SESSION}w16`]: 777, [`${SESSION}w1M`]: 778 },
				lastActiveTabs: { [`${SESSION}w16`]: 6001 },
			},
		},
	});

	await harness.deliver(withPage('w16', 'api'));

	const stored = harness.state.storage.herdrBrowserState;
	assert.equal(harness.strip().length, 1);
	assert.deepEqual(Object.values(stored.groups), harness.state.groups.map(group => group.id));
	assert.ok(!Object.values(stored.lastActiveTabs).includes(6001), 'a dead tab id survived');
});

test('a page opened before the label arrives does not title the group with the id', async () => {
	// `open_url` sends the workspace id and no label on purpose, so that an
	// agent opening a page cannot rename the group the user reads off the
	// strip. The id was still used as the title whenever the group had to be
	// created — which is the case right after a service-worker restart, since
	// the stored group ids do not survive one — leaving a group called `w1R`.
	const harness = await boot({ windows: [1] });

	await harness.deliver({
		type: 'open_url',
		session_id: SESSION,
		workspace_id: 'w1R',
		url: 'http://localhost:5173/',
		focus: false,
	});

	assert.deepEqual(harness.strip().map(group => group.title), ['']);

	// The labelled list lands a moment later and names it, without making a second one.
	await harness.deliver(workspaceSet(SESSION, ['w1R', 'web']));

	assert.deepEqual(harness.strip().map(group => group.title), ['web']);
	assert.ok(harness.state.tabs.some(tab => tab.url === 'http://localhost:5173/'));
});

test('a page opened without a label does not swallow a group named after the id', async () => {
	// The title lookup and the merge both ran on that fabricated title, so an
	// unrelated group the user happened to name `w1R` was adopted and filled
	// with the agent's tab.
	const harness = await boot({
		windows: [1],
		tabs: [{ id: 70, windowId: 1, groupId: 700 }],
		groups: [{ id: 700, windowId: 1, title: 'w1R' }],
	});

	await harness.deliver({
		type: 'open_url',
		session_id: SESSION,
		workspace_id: 'w1R',
		url: 'http://localhost:5173/',
		focus: false,
	});

	const theirs = harness.state.groups.find(group => group.id === 700);
	assert.equal(harness.state.tabs.filter(tab => tab.groupId === 700).length, 1,
		"the user's own group was given the agent's tab");
	assert.equal(theirs.title, 'w1R');
	assert.equal(harness.strip().length, 2, 'no group of its own was made');
});

test('open_tab makes a background tab in the workspace group and never touches the window', async () => {
	const harness = await boot({ windows: [1] });
	await harness.deliver(withPage('w1R', 'web'));
	const windowUpdates = [];
	const originalUpdate = harness.chrome.windows.update;
	harness.chrome.windows.update = async (...args) => {
		windowUpdates.push(args);
		return originalUpdate(...args);
	};
	const activations = [];
	const originalTabUpdate = harness.chrome.tabs.update;
	harness.chrome.tabs.update = async (...args) => {
		activations.push(args);
		return originalTabUpdate(...args);
	};

	const reply = await harness.deliver({
		type: 'open_tab',
		session_id: SESSION,
		workspace_id: 'w1R',
		url: 'about:blank#browsr-abc',
	});

	assert.equal(reply.ok, true);
	const tab = harness.state.tabs.find(item => item.url === 'about:blank#browsr-abc');
	assert.ok(tab, 'the tab was created');
	assert.equal(tab.active, false);
	const group = harness.state.groups.find(item => item.title === 'web');
	assert.equal(tab.groupId, group.id);
	assert.equal(reply.result.tab_id, tab.id);
	assert.deepEqual(windowUpdates, []);
	assert.deepEqual(activations, []);
	assert.equal(harness.state.windows.length, 1);
});

test('open_tab asked to focus brings the tab and its group to the front', async () => {
	const harness = await boot({ windows: [1] });
	await harness.deliver(withPage('w1R', 'web'));
	const group = harness.state.groups.find(item => item.title === 'web');
	group.collapsed = true;

	const reply = await harness.deliver({
		type: 'open_tab',
		session_id: SESSION,
		workspace_id: 'w1R',
		url: 'https://example.com/docs',
		focus: true,
	});

	assert.equal(reply.ok, true);
	const tab = harness.state.tabs.find(item => item.url === 'https://example.com/docs');
	assert.equal(tab.active, true);
	assert.equal(tab.groupId, group.id);
	assert.equal(harness.state.groups.find(item => item.id === group.id).collapsed, false);
});

test('open_tab refuses addresses that are not web pages', async () => {
	const harness = await boot({ windows: [1] });
	await harness.deliver(withPage('w1R', 'web'));
	for (const url of ['chrome://settings', 'file:///etc/passwd', 'javascript:alert(1)']) {
		const reply = await harness.deliver({ type: 'open_tab', session_id: SESSION, workspace_id: 'w1R', url });
		assert.equal(reply.ok, false, url);
	}
	assert.equal(harness.state.tabs.filter(tab => tab.url.startsWith('file:')).length, 0);
});

// The other Herdr's namespace. Deliberately nothing like SESSION: both tests
// below are about one session not touching another's groups, and giving them
// the same string would have made them pass by pruning instead of adopting.
const OTHER_HERDR = '/home/tester/.config/herdr-app';

test('groups of a Herdr that is gone are taken over, not duplicated', async () => {
	// Moving from the terminal Herdr to the desktop app changes the session a
	// group belongs to. The old group is still owned, so the title lookup skips
	// it and every project ends up with a second, empty group beside the one it
	// already has.
	const harness = await boot({
		windows: [1],
		tabs: [{ id: 80, windowId: 1, groupId: 800 }],
		groups: [{ id: 800, windowId: 1, title: 'api' }],
		storage: {
			herdrBrowserState: {
				windowId: 1,
				groups: { [`${OTHER_HERDR}\u001fw16`]: 800 },
				lastActiveTabs: {},
			},
		},
	});

	await harness.deliver({
		...workspaceSet(SESSION, ['sp1', 'api']),
		adopt_sessions: [OTHER_HERDR],
	});

	assert.deepEqual(harness.strip().map(group => group.title), ['api']);
	assert.equal(harness.state.groups.find(g => g.title === 'api').id, 800,
		'made a new group instead of taking over the one that was there');
});

test('a taken-over group with no project here is closed, not left behind', async () => {
	// The leftovers of a retired Herdr: projects that only ever existed there.
	// Dropping ownership alone left them on the strip for good — nothing owned
	// them any more, so nothing ever pruned them, and the number of groups
	// could not be made to agree with the list of projects again.
	const harness = await boot({
		windows: [1],
		tabs: [
			{ id: 80, windowId: 1, groupId: 800, url: 'https://example.com/a' },
			{ id: 81, windowId: 1, groupId: 801, url: 'https://example.com/b' },
		],
		groups: [
			{ id: 800, windowId: 1, title: 'api' },
			{ id: 801, windowId: 1, title: 'retired' },
		],
		storage: {
			herdrBrowserState: {
				windowId: 1,
				groups: {
					[`${OTHER_HERDR}\u001fw16`]: 800,
					[`${OTHER_HERDR}\u001fw17`]: 801,
				},
				lastActiveTabs: {},
			},
		},
	});

	await harness.deliver({
		...workspaceSet(SESSION, ['sp1', 'api']),
		adopt_sessions: [OTHER_HERDR],
	});

	assert.deepEqual(harness.strip().map(group => group.title), ['api'],
		'the retired Herdr\'s own project was left on the strip');
});

test('an empty answer never closes a taken-over group', async () => {
	// The same guard the prune has: no workspaces means Herdr failed to
	// answer, not that it has none, and acting on it would wipe the strip.
	const harness = await boot({
		windows: [1],
		tabs: [{ id: 80, windowId: 1, groupId: 800 }],
		groups: [{ id: 800, windowId: 1, title: 'retired' }],
		storage: {
			herdrBrowserState: {
				windowId: 1,
				groups: { [`${OTHER_HERDR}\u001fw17`]: 800 },
				lastActiveTabs: {},
			},
		},
	});

	await harness.deliver({
		type: 'workspace_set',
		session_id: SESSION,
		workspaces: [],
		adopt_sessions: [OTHER_HERDR],
	});

	assert.deepEqual(harness.strip().map(group => group.title), ['retired']);
});

test('every group is the one quiet colour, and nothing else is accepted', async () => {
	// A colour per project turned the strip into a rainbow and said what the
	// list of projects already says. Chromium takes nine names and throws on
	// anything else, so the guard is worth having even with one colour.
	const harness = await boot({ windows: [1] });
	await harness.deliver(withPage('sp1', 'api'));
	await harness.deliver(withPage('sp2', 'notes'));
	await harness.deliver({
		type: 'workspace_set',
		session_id: SESSION,
		workspaces: [
			{ workspace_id: 'sp1', label: 'api', color: 'grey' },
			{ workspace_id: 'sp2', label: 'notes', color: 'chartreuse' },
		],
	});
	const strip = harness.strip();
	assert.equal(strip.find(g => g.title === 'api').color, 'grey');
	assert.notEqual(strip.find(g => g.title === 'notes').color, 'chartreuse',
		'passed Chromium a colour it does not have');
});

test('switching marks the group you moved to and clears the one you left', async () => {
	// Twelve grey groups in a strip and no way to see which one is yours.
	// Both colours come from Herdr with the switch; the extension decides
	// nothing, so the mark cannot survive on a group you have left.
	const harness = await boot({ windows: [1] });
	await withPages(harness, SESSION, ['w16', 'api'], ['w1R', 'web']);
	const wear = title => harness.strip().find(g => g.title === title).color;

	await harness.deliver({
		type: 'workspace', event: 'focused', session_id: SESSION,
		workspace_id: 'w16', label: 'api', color: 'orange', rest: 'grey',
	});
	assert.equal(wear('api'), 'orange');
	assert.equal(wear('web'), 'grey');

	await harness.deliver({
		type: 'workspace', event: 'focused', session_id: SESSION,
		workspace_id: 'w1R', label: 'web', color: 'orange', rest: 'grey',
	});
	assert.equal(wear('web'), 'orange');
	assert.equal(wear('api'), 'grey', 'the group left behind kept the mark');
});

test('a switch that names no colour only collapses, as it always did', async () => {
	// An older bridge sends neither, and a colour Chromium does not know
	// would throw and take the whole switch with it.
	const harness = await boot({ windows: [1] });
	await withPages(harness, SESSION, ['w16', 'api'], ['w1R', 'web']);
	await harness.deliver({
		type: 'workspace', event: 'focused', session_id: SESSION,
		workspace_id: 'w16', label: 'api', color: 'chartreuse',
	});
	const strip = harness.strip();
	assert.notEqual(strip.find(g => g.title === 'api').color, 'chartreuse',
		'passed Chromium a colour it does not have');
	assert.deepEqual(
		harness.state.groups.filter(g => !g.collapsed).map(g => g.title), ['api']);
});

test('a switch with folding off leaves the other groups open', async () => {
	const harness = await boot({ windows: [1] });
	await withPages(harness, SESSION, ['w16', 'api'], ['w1R', 'web']);
	await harness.deliver({
		type: 'workspace', event: 'focused', session_id: SESSION,
		workspace_id: 'w16', label: 'api', color: 'orange', rest: 'grey', fold: false,
	});
	await harness.deliver({
		type: 'workspace', event: 'focused', session_id: SESSION,
		workspace_id: 'w1R', label: 'web', color: 'orange', rest: 'grey', fold: false,
	});
	assert.deepEqual(
		harness.state.groups.filter(g => !g.collapsed).map(g => g.title).sort(), ['api', 'web']);
});

test('a Herdr that is still running does not lose its groups', async () => {
	// Two Herdrs side by side is a supported setup: the bridge names a session
	// only when it is not answering, and nothing else may be taken.
	const harness = await boot({ windows: [1] });
	await withPages(harness, OTHER_HERDR, ['w16', 'api']);
	await withPages(harness, SESSION, ['sp1', 'docs']);

	await harness.deliver({
		...workspaceSet(SESSION, ['sp1', 'docs']),
		adopt_sessions: [],
	});

	assert.deepEqual(harness.strip().map(group => group.title).sort(), ['api', 'docs']);
});

// A group cannot exist without a tab. Groups used to be made for every space
// with an empty tab inside: on the live strip 26 of 27 tabs were these. Now a
// group is made around the first page, and empty tabs left by older runs go.
test('the first page of a space makes its group, with no empty tab', async () => {
	const harness = await boot({ windows: [1] });
	const reply = await harness.deliver({
		type: 'open_tab', session_id: SESSION, workspace_id: 'w1R', workspace_label: 'web',
		url: 'about:blank#browsr-abc',
	});
	const group = harness.state.groups.find(item => item.title === 'web');
	assert.deepEqual(harness.state.tabs.map(tab => [tab.url, tab.groupId]), [['about:blank#browsr-abc', group.id]]);
	assert.equal(reply.result.tab_id, harness.state.tabs[0].id);
});

test('a page for the space in front shows in place of an empty tab on screen', async () => {
	for (const message of [
		{ type: 'open_tab', url: 'https://example.com/' },
		{ type: 'open_url', url: 'http://localhost:3002/#project/what-connects', focus: false },
	]) {
		const harness = await boot({ windows: [1], tabs: [{ id: 5, windowId: 1, active: true }] });
		await harness.deliver({
			type: 'workspace', event: 'focused', session_id: SESSION, workspace_id: 'w1R', label: 'web',
		});
		await harness.deliver({ session_id: SESSION, workspace_id: 'w1R', ...message });
		const page = harness.state.tabs.find(tab => tab.url === message.url);
		assert.equal(page.active, true, message.type);
	}
});

test('a page for another space never changes what is on screen', async () => {
	const harness = await boot({ windows: [1], tabs: [{ id: 5, windowId: 1, active: true }] });
	await harness.deliver({
		type: 'workspace', event: 'focused', session_id: SESSION, workspace_id: 'w2R', label: 'api',
	});
	await harness.deliver({ type: 'open_tab', session_id: SESSION, workspace_id: 'w1R', url: 'https://example.com/' });
	assert.equal(harness.state.tabs.find(tab => tab.id === 5).active, true);
});

test('a page an agent opened is what you see when you switch to its space', async () => {
	const harness = await boot({ windows: [1] });
	await harness.deliver(withPage('w1R', 'web'));
	await harness.deliver(withPage('w2R', 'api'));
	const reply = await harness.deliver({
		type: 'open_tab', session_id: SESSION, workspace_id: 'w1R', url: 'https://example.com/second',
	});
	assert.equal(harness.state.tabs.find(tab => tab.id === reply.result.tab_id).active, false);

	await harness.deliver({
		type: 'workspace', event: 'focused', session_id: SESSION, workspace_id: 'w1R', label: 'web',
	});

	assert.equal(harness.state.tabs.find(tab => tab.id === reply.result.tab_id).active, true);
});

test('a sync clears the empty tabs older runs left, groups and all', async () => {
	const harness = await boot({
		windows: [1],
		tabs: [
			{ id: 40, windowId: 1 },
			{ id: 50, windowId: 1, groupId: 500 },
			{ id: 51, windowId: 1, groupId: 500, url: 'https://example.com/' },
			{ id: 60, windowId: 1, groupId: 600 },
			{ id: 61, windowId: 1, groupId: 600 },
		],
		groups: [{ id: 500, windowId: 1, title: 'web' }, { id: 600, windowId: 1, title: 'api' }],
	});

	await harness.deliver(workspaceSet(SESSION, ['w1R', 'web'], ['w2R', 'api']));

	assert.deepEqual(harness.state.tabs.map(tab => tab.id).sort(), [40, 51]);
	assert.deepEqual(harness.strip().map(group => group.title), ['web']);
});

test('the last tabs of the window are never closed', async () => {
	const harness = await boot({
		windows: [1],
		tabs: [{ id: 60, windowId: 1, groupId: 600 }, { id: 61, windowId: 1, groupId: 600 }],
		groups: [{ id: 600, windowId: 1, title: 'api' }],
	});
	await harness.deliver(workspaceSet(SESSION, ['w2R', 'api']));
	assert.equal(harness.state.tabs.length, 1);
});

test('a sync leaves the empty tab that is on screen beside a page', async () => {
	const harness = await boot({
		windows: [1],
		tabs: [
			{ id: 50, windowId: 1, groupId: 500, active: true },
			{ id: 51, windowId: 1, groupId: 500, url: 'https://example.com/' },
		],
		groups: [{ id: 500, windowId: 1, title: 'web' }],
	});
	await harness.deliver(workspaceSet(SESSION, ['w1R', 'web']));
	assert.deepEqual(harness.state.tabs.map(tab => tab.id).sort(), [50, 51]);
});

test('switching to a space shows a page, not an empty tab, when nothing is remembered', async () => {
	const harness = await boot({
		windows: [1],
		tabs: [
			{ id: 50, windowId: 1, groupId: 500, active: true },
			{ id: 51, windowId: 1, groupId: 500, url: 'https://example.com/' },
		],
		groups: [{ id: 500, windowId: 1, title: 'web' }],
	});
	await harness.deliver({
		type: 'workspace', event: 'focused', session_id: SESSION, workspace_id: 'w1R', label: 'web',
	});
	assert.equal(harness.state.tabs.find(tab => tab.id === 51).active, true);
});
