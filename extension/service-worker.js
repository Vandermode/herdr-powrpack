const HOST = 'dev.herdr.browser';
const STATE_KEY = 'herdrBrowserState';

let port;
let reconnectTimer;
let messageQueue = Promise.resolve();
let managedWindowId;
const groups = new Map();
const lastActiveTabs = new Map();
// The space in front, as the last `focused` message said. A group made for it
// opens instead of starting folded.
let focusedKey;

function workspaceKey(sessionId, workspaceId) {
	return `${sessionId || 'default'}\u001f${workspaceId}`;
}

function normalizeLabel(label, workspaceId) {
	const clean = String(label || '')
		.trim()
		.replace(/\s+/g, ' ');
	return (clean || workspaceId || 'Herdr').slice(0, 80);
}

function isLocalUrl(raw) {
	try {
		const url = new URL(raw);
		return (
			(url.protocol === 'http:' || url.protocol === 'https:') &&
			['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)
		);
	} catch {
		return false;
	}
}

async function loadState() {
	const stored = (await chrome.storage.local.get(STATE_KEY))[STATE_KEY] || {};
	managedWindowId = stored.windowId;
	// Chromium hands out fresh window, tab and group ids on every start, so
	// everything read back here is a guess until it is checked. Carrying a dead
	// id forward is not harmless: it counts as an owned group, and an owned
	// group is one the merge below refuses to touch, so a whole set of real
	// duplicates would stay on the strip untouched.
	const liveGroups = new Set((await chrome.tabGroups.query({})).map(group => group.id));
	const liveTabs = new Set((await chrome.tabs.query({})).map(tab => tab.id));
	for (const [key, groupId] of Object.entries(stored.groups || {})) {
		if (liveGroups.has(Number(groupId))) groups.set(key, Number(groupId));
	}
	for (const [key, tabId] of Object.entries(stored.lastActiveTabs || {})) {
		if (liveTabs.has(Number(tabId))) lastActiveTabs.set(key, Number(tabId));
	}
	if (managedWindowId != null) {
		try {
			await chrome.windows.get(managedWindowId);
		} catch {
			managedWindowId = undefined;
		}
	}
	await saveState();
}

async function saveState() {
	await chrome.storage.local.set({
		[STATE_KEY]: {
			windowId: managedWindowId,
			groups: Object.fromEntries(groups),
			lastActiveTabs: Object.fromEntries(lastActiveTabs),
		},
	});
}

async function dedupeUnownedGroups() {
	const allGroups = await chrome.tabGroups.query({});
	const ownedIds = new Set(groups.values());
	const byTitle = new Map();
	for (const group of allGroups) {
		const title = group.title || '';
		if (!byTitle.has(title)) byTitle.set(title, []);
		byTitle.get(title).push(group);
	}

	for (const sameTitle of byTitle.values()) {
		const owned = sameTitle.filter(group => ownedIds.has(group.id));
		if (owned.length !== 1) continue;
		const canonical = owned[0];
		for (const duplicate of sameTitle) {
			if (duplicate.id === canonical.id || ownedIds.has(duplicate.id)) continue;
			const tabs = await chrome.tabs.query({ groupId: duplicate.id });
			if (tabs.length) {
				await chrome.tabs.group({
					groupId: canonical.id,
					tabIds: tabs.map(tab => tab.id),
				});
			}
		}
	}
}

async function getManagedWindow() {
	if (managedWindowId != null) {
		try {
			return await chrome.windows.get(managedWindowId);
		} catch {
			managedWindowId = undefined;
		}
	}
	const all = await chrome.windows.getAll({ windowTypes: ['normal'] });
	// Prefer whichever window already holds the workspace groups. A stray second
	// launch leaves an empty window behind, and picking that one would put new
	// tabs somewhere other than the strip the user is actually looking at.
	const owned = new Set(groups.values());
	const settled = (await chrome.tabGroups.query({})).find(group => owned.has(group.id));
	const home = settled && all.find(win => win.id === settled.windowId);
	const win = home || all[0] || (await chrome.windows.create({ url: 'chrome://newtab/' }));
	managedWindowId = win.id;
	await saveState();
	return win;
}

async function validGroup(key) {
	const groupId = groups.get(key);
	if (groupId == null) return undefined;
	try {
		// Deliberately not checking the window. Tying a group's identity to one
		// window is what multiplied the strip: a duplicate launch adds an empty
		// window, and every group in the other one turns invisible and is
		// remade from scratch on the next sync.
		return await chrome.tabGroups.get(groupId);
	} catch {}
	groups.delete(key);
	return undefined;
}

async function findUnownedGroupByTitle(title) {
	const owned = new Set(groups.values());
	const candidates = await chrome.tabGroups.query({ title });
	return candidates.find(group => !owned.has(group.id));
}

async function mergeUnownedGroups(canonical, title) {
	const owned = new Set(groups.values());
	const candidates = await chrome.tabGroups.query({ title });
	for (const duplicate of candidates) {
		if (duplicate.id === canonical.id || owned.has(duplicate.id)) continue;
		const tabs = await chrome.tabs.query({ groupId: duplicate.id });
		if (tabs.length) {
			await chrome.tabs.group({
				groupId: canonical.id,
				tabIds: tabs.map(tab => tab.id),
			});
		}
	}
}

// The nine Chromium allows. Anything else is refused and would throw.
const GROUP_COLORS = new Set([
	"grey", "blue", "red", "yellow", "green", "pink", "purple", "cyan", "orange",
]);

// The group of a space, or undefined when it has none yet. A group is made only
// around a page (`firstTabId`): Chromium cannot hold an empty group, and making
// one for every space meant an empty tab for every space, 26 of 27 tabs on the
// live strip. Given a tab, the tab is also put into the group that exists.
async function ensureGroup(sessionId, workspaceId, label, color, firstTabId) {
	const key = workspaceKey(sessionId, workspaceId);
	// Empty when the caller knows the workspace id but not its label, which is
	// what `open_url` sends on purpose. Falling back to the id here gave that
	// path a title — the raw id — and then used it to look up and merge groups
	// by title, so a page opened before the labelled list arrived could leave a
	// second group called `w14` beside the user's own. An untitled group is
	// renamed by the next list, seconds later; a wrongly titled one is not.
	const title = label ? normalizeLabel(label, workspaceId) : '';
	// Migrate the short-lived 0.1.0 development state from workspace-only keys.
	if (!groups.has(key) && groups.has(workspaceId)) {
		groups.set(key, groups.get(workspaceId));
		groups.delete(workspaceId);
		if (lastActiveTabs.has(workspaceId)) {
			lastActiveTabs.set(key, lastActiveTabs.get(workspaceId));
			lastActiveTabs.delete(workspaceId);
		}
	}
	let group = await validGroup(key);
	if (!group && title) group = await findUnownedGroupByTitle(title);
	const isNew = !group;
	if (!group && title) {
		// Left in the browser log (chromium.log) on purpose: a second group
		// for a space that already has one is how the strip doubled after a
		// restart, and what made it is not yet known.
		const sameTitle = await chrome.tabGroups.query({ title });
		if (sameTitle.length) {
			const owners = sameTitle.map(item =>
				[...groups].find(([, id]) => id === item.id)?.[0] || 'nobody');
			console.warn(`Browsr: new group for ${JSON.stringify(key)} beside ${JSON.stringify(owners)}`);
		}
	}
	if (!group && firstTabId == null) return undefined;
	if (!group) {
		const groupId = await chrome.tabs.group({ tabIds: [firstTabId] });
		group = await chrome.tabGroups.get(groupId);
	} else if (firstTabId != null) {
		await chrome.tabs.group({ groupId: group.id, tabIds: [firstTabId] });
	}
	groups.set(key, group.id);
	if (title) await mergeUnownedGroups(group, title);
	// A caller that knows the workspace id but not its label must not rename the
	// group: the user reads these titles off the strip.
	const keepTitle = !title;
	// Collapsed only when this group is new. Collapsing on every refresh of the
	// list closed whatever the user was looking at, and nothing reopened it,
	// because from the outside the workspace in front had not changed.
	const update = keepTitle ? {} : { title };
	// Herdr says what colour a project is, so the strip reads the same as the
	// list of projects. Only when it has said: a project nobody painted keeps
	// whatever Chromium gave it, which is better than everything turning grey.
	if (color && GROUP_COLORS.has(color)) update.color = color;
	if (isNew) update.collapsed = key !== focusedKey;
	await chrome.tabGroups.update(group.id, update);
	await saveState();
	return group;
}

async function closeWorkspaceGroup(key) {
	const group = await validGroup(key);
	if (group) {
		const tabs = await chrome.tabs.query({ groupId: group.id });
		if (tabs.length) await chrome.tabs.remove(tabs.map(tab => tab.id));
	}
	groups.delete(key);
	lastActiveTabs.delete(key);
}

// A group cannot exist without a tab, so ensureGroup makes each new one with an
// empty tab. Left there, it outlived every page opened beside it (44 of 93 tabs
// on the live strip were these) and was the tab shown on switching to a space,
// with the agent's page waiting behind it. Once the group holds anything else
// it goes. A tab still on the new-tab page is one nobody used; `pendingUrl`
// covers a tab that has only just been sent somewhere.
//
// When the empty tab is the one on screen (the space in front, typically right
// after the browser started), the page just opened takes its place there:
// that is the page the person came to see. Without a page to put there (a
// sync), the tab on screen stays, so what they are looking at never changes
// by itself.
function isUnusedTab(tab) {
	return (tab.pendingUrl || tab.url) === 'chrome://newtab/';
}

async function dropUnusedTabs(groupId, replacementId) {
	const tabs = await chrome.tabs.query({ groupId });
	const unused = tabs.filter(tab => isUnusedTab(tab) && tab.id !== replacementId);
	if (!unused.length) return;
	const onScreen = unused.find(tab => tab.active);
	let going = unused;
	if (unused.length === tabs.length) {
		// Nothing but empty tabs: the group has no reason to exist any more,
		// unless these are the last tabs of the window, which would close it.
		const windowTabs = await chrome.tabs.query({ windowId: tabs[0].windowId });
		if (windowTabs.length === tabs.length) going = unused.slice(1);
	} else if (onScreen && replacementId == null) {
		going = unused.filter(tab => tab !== onScreen);
	}
	if (!going.length) return;
	try {
		if (onScreen && going.includes(onScreen) && replacementId != null) {
			await chrome.tabs.update(replacementId, { active: true });
		}
		await chrome.tabs.remove(going.map(tab => tab.id));
	} catch {}
}

async function syncWorkspaceSet(message) {
	// Groups left behind by a Herdr that is gone. Moving between the terminal
	// Herdr and the desktop app changes which one a group belongs to, and
	// without this every project ends up with a second group beside its own:
	// the old one is still owned, so the title lookup below will not take it.
	// Only the ownership is dropped, never a tab — the lookup then adopts the
	// group it finds, which is the same path a group made by hand goes through.
	const released = new Set();
	for (const session of message.adopt_sessions || []) {
		const stale = `${session}\u001f`;
		for (const [key, groupId] of [...groups.entries()]) {
			if (!key.startsWith(stale)) continue;
			released.add(groupId);
			groups.delete(key);
			lastActiveTabs.delete(key);
		}
	}

	const wanted = new Set();
	for (const workspace of message.workspaces || []) {
		wanted.add(workspaceKey(message.session_id, workspace.workspace_id));
		const group = await ensureGroup(message.session_id, workspace.workspace_id,
			workspace.label, workspace.color);
		if (group) await dropUnusedTabs(group.id);
	}
	// An empty answer is not a claim that Herdr has no workspaces, it is Herdr
	// failing to answer, and acting on it would wipe the strip.
	if (wanted.size) {
		// Herdr is the authority on its own session. A group left behind by a
		// workspace closed while the bridge was down — the event never arrived
		// and is never resent — goes now, so the strip cannot drift upwards.
		const prefix = `${message.session_id || 'default'}\u001f`;
		for (const key of [...groups.keys()]) {
			if (!key.startsWith(prefix) || wanted.has(key)) continue;
			await closeWorkspaceGroup(key);
		}
		// What the other Herdr owned and this one has no name for. The loop
		// above adopts every released group whose title matches a project
		// here; the rest belonged to projects that only ever existed in the
		// Herdr being left behind. Without this they stay on the strip for
		// good: nothing owns them any more, so nothing ever prunes them, and
		// the count never agrees with the list of projects again.
		const claimed = new Set(groups.values());
		for (const groupId of released) {
			if (claimed.has(groupId)) continue;
			const tabs = await chrome.tabs.query({ groupId });
			if (tabs.length) await chrome.tabs.remove(tabs.map(tab => tab.id));
		}
	}
	await saveState();
}

async function activateWorkspace(workspaceId, label, sessionId, mark, rest, fold = true) {
	const key = workspaceKey(sessionId, workspaceId);
	focusedKey = key;
	const group = await ensureGroup(sessionId, workspaceId, label);
	const tabs = group ? await chrome.tabs.query({ groupId: group.id }) : [];
	const remembered = lastActiveTabs.get(key);
	// A page before an empty tab when nothing is remembered, which is the case
	// for every space right after the browser starts.
	const tab = tabs.find(item => item.id === remembered)
		|| tabs.find(item => !isUnusedTab(item)) || tabs[0];
	if (tab) {
		await chrome.tabs.update(tab.id, { active: true });
		lastActiveTabs.set(key, tab.id);
	}
	// The group you have arrived at is expanded and wears the mark; every
	// other one is collapsed and back to the resting colour. Both colours
	// come from Herdr, which knows the theme — without them this is only a
	// collapse, exactly as it was before there was a mark.
	const paint = name => (name && GROUP_COLORS.has(name) ? name : null);
	const here = paint(mark);
	const away = paint(rest);
	for (const [otherKey, otherGroupId] of groups) {
		const current = otherKey === key;
		const color = current ? here : away;
		try {
			// Folding off: the one you arrive at still opens, the rest stay
			// as they are.
			await chrome.tabGroups.update(otherGroupId, {
				...(current || fold ? { collapsed: !current } : {}),
				...(color ? { color } : {}),
			});
		} catch {}
	}
	await saveState();
}

async function openLocalUrl(message) {
	if (!isLocalUrl(message.url)) throw new Error('Only localhost URLs are routed');
	const key = workspaceKey(message.session_id, message.workspace_id);
	let group = await ensureGroup(
		message.session_id,
		message.workspace_id,
		message.workspace_label
	);
	const tabs = group ? await chrome.tabs.query({ groupId: group.id }) : [];
	let tab = tabs.find(item => item.id === lastActiveTabs.get(key) && isLocalUrl(item.url));
	if (!tab) tab = tabs.find(item => isLocalUrl(item.url));
	// `focus: false` has to cover the tab as well as the window. Activating the tab
	// regardless meant an agent opening a page moved the user off whatever tab they
	// were on inside the window, even though the window itself was never raised.
	const activate = message.focus !== false;
	if (tab) {
		tab = await chrome.tabs.update(tab.id, { url: message.url, active: activate });
	} else {
		const win = await getManagedWindow();
		tab = await chrome.tabs.create({ windowId: win.id, url: message.url, active: activate });
		group = await ensureGroup(message.session_id, message.workspace_id,
			message.workspace_label, undefined, tab.id);
		await dropUnusedTabs(group.id, tab.id);
		if (!activate) await showInSpaceInFront(key, tab);
	}
	lastActiveTabs.set(key, tab.id);
	// Expanding the group is visible too: with another workspace active this one is
	// collapsed on purpose, and expanding it rearranges the user's tab strip. A silent
	// open leaves the strip exactly as it was; the group expands when the workspace
	// is next activated.
	if (activate) {
		await chrome.tabGroups.update(group.id, { collapsed: false });
		await chrome.windows.update((await getManagedWindow()).id, { focused: true });
	}
	await saveState();
}

// A background page for the space in front, while the window shows only an
// empty tab, is the page the person is waiting for: show it there. Anything
// else on screen stays where it is.
async function showInSpaceInFront(key, tab) {
	if (key !== focusedKey) return;
	const inWindow = await chrome.tabs.query({ windowId: tab.windowId });
	const onScreen = inWindow.find(item => item.active);
	if (onScreen && onScreen.id !== tab.id && !isUnusedTab(onScreen)) return;
	try {
		await chrome.tabs.update(tab.id, { active: true });
	} catch {}
}

// What may be opened by `open_tab`: web pages and about:blank. Never chrome://,
// file:// or javascript:, which would turn an agent's "open a tab" into a way
// to reach the browser's own pages or run script with no page to confine it.
function isOpenableUrl(raw) {
	try {
		const url = new URL(raw);
		return url.protocol === 'http:' || url.protocol === 'https:' || raw.startsWith('about:blank');
	} catch {
		return false;
	}
}

// A new tab for an agent, in the background, in the workspace's group. This
// exists because a tab created over DevTools (Target.createTarget) raises the
// browser window even when asked for a background tab, which steals the user's
// focus. chrome.tabs.create with active:false does not touch the window: no
// windows.update, no tab activation, no expanding of a collapsed group.
async function openTab(message) {
	if (!isOpenableUrl(message.url)) throw new Error('Only http(s) and about:blank tabs can be opened');
	const win = await getManagedWindow();
	// In the background unless asked otherwise. An agent's tab must never
	// take the user's place in the strip; a link the user clicked in Herdr is
	// the page they want to look at, so it comes to the front.
	const show = message.focus === true;
	const tab = await chrome.tabs.create({ windowId: win.id, url: message.url, active: show });
	const group = await ensureGroup(message.session_id, message.workspace_id,
		message.workspace_label, undefined, tab.id);
	await dropUnusedTabs(group.id, tab.id);
	const key = workspaceKey(message.session_id, message.workspace_id);
	if (!show) await showInSpaceInFront(key, tab);
	// The agent's page is the one shown on arriving at this space, instead of
	// whichever tab happens to be first in the group.
	lastActiveTabs.set(key, tab.id);
	if (show) {
		await chrome.tabGroups.update(group.id, { collapsed: false });
		await chrome.windows.update(win.id, { focused: true });
	}
	await saveState();
	return { tab_id: tab.id, url: message.url };
}

async function workspaceTabs(message) {
	const key = workspaceKey(message.session_id, message.workspace_id);
	const group = await validGroup(key);
	if (!group) return { workspace_id: message.workspace_id, tabs: [] };
	const tabs = await chrome.tabs.query({ groupId: group.id });
	return {
		workspace_id: message.workspace_id,
		group_id: group.id,
		group_title: group.title,
		tabs: tabs.map(tab => ({
			tab_id: tab.id,
			url: tab.url || '',
			title: tab.title || '',
			active: Boolean(tab.active),
		})),
	};
}

async function browserStatus() {
	const windows = await chrome.windows.getAll({ windowTypes: ['normal'] });
	const tabs = await chrome.tabs.query({});
	const owned = new Set(groups.values());
	const all = await chrome.tabGroups.query({});
	return {
		windows: windows.length,
		ungrouped: tabs.filter(tab => tab.groupId === -1).length,
		groups: all.map(group => ({
			title: group.title,
			tabs: tabs.filter(tab => tab.groupId === group.id).length,
			// A group nobody owns is one no workspace will ever take away.
			adopted: !owned.has(group.id),
			// Exactly one group should be open at a time: the project in
			// front. Without this, "the tabs are not following" and "the
			// tabs are following the wrong project" look identical from
			// outside the browser, and neither can be checked.
			open: !group.collapsed,
		})),
	};
}

async function handleMessage(message) {
	switch (message.type) {
		case 'workspace':
			if (message.event === 'created')
				await ensureGroup(message.session_id, message.workspace_id, message.label);
			if (message.event === 'renamed') {
				const group = await validGroup(workspaceKey(message.session_id, message.workspace_id));
				if (group)
					await chrome.tabGroups.update(group.id, {
						title: normalizeLabel(message.label, message.workspace_id),
					});
			}
			if (message.event === 'focused')
				await activateWorkspace(message.workspace_id, message.label,
					message.session_id, message.color, message.rest, message.fold !== false);
			if (message.event === 'closed') {
				await closeWorkspaceGroup(workspaceKey(message.session_id, message.workspace_id));
				await saveState();
			}
			return;
		case 'workspace_set':
			await syncWorkspaceSet(message);
			return;
		case 'open_url':
			await openLocalUrl(message);
			return;
		case 'open_tab':
			return openTab(message);
		case 'ping':
			return;
		case 'workspace_tabs':
			return workspaceTabs(message);
		case 'status':
			return browserStatus();
		default:
			throw new Error(`Unknown bridge message: ${message.type}`);
	}
}

function sendResponse(message, ok, error, result) {
	if (!message.request_id || !port) return;
	port.postMessage({ type: 'response', request_id: message.request_id, ok, error, result });
}

function connect() {
	clearTimeout(reconnectTimer);
	try {
		port = chrome.runtime.connectNative(HOST);
		port.onMessage.addListener(message => {
			messageQueue = messageQueue
				.then(() => handleMessage(message))
				.then(result => sendResponse(message, true, undefined, result))
				.catch(error => sendResponse(message, false, String(error?.message || error)));
		});
		port.onDisconnect.addListener(() => {
			port = undefined;
			reconnectTimer = setTimeout(connect, 1000);
		});
		port.postMessage({ type: 'ready' });
	} catch {
		reconnectTimer = setTimeout(connect, 1000);
	}
}

chrome.tabs.onActivated.addListener(async ({ tabId }) => {
	for (const [workspaceId, groupId] of groups) {
		try {
			const tab = await chrome.tabs.get(tabId);
			if (tab.groupId === groupId) {
				lastActiveTabs.set(workspaceId, tabId);
				await saveState();
				break;
			}
		} catch {}
	}
});

chrome.tabGroups.onRemoved.addListener(async group => {
	for (const [workspaceId, groupId] of groups) {
		if (groupId === group.id) {
			groups.delete(workspaceId);
			lastActiveTabs.delete(workspaceId);
		}
	}
	await saveState();
});

loadState()
	.then(dedupeUnownedGroups)
	.then(connect)
	.catch(() => connect());
