import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';

const file = new URL('../mods/switchr-agents-addon/switchr.js', import.meta.url);
const source = (await readFile(file, 'utf8')).replace('from "herdr"', 'from "data:text/javascript,export let shared,openOverlay"');
const { switchrFolderNames } = await import('data:text/javascript,' + encodeURIComponent(source));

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
