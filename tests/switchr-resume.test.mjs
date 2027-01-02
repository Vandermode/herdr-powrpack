import assert from "node:assert/strict";
import test from "node:test";
import { accountFor, blocked, matches, validate } from "../mods/switchr-resume/history.js";

const row = { id: "12345678-1234-1234-1234-123456789012", title: "项目笔记", updated: 0,
  accounts: ["secondary"], folder: "/project" };
const data = { accounts: ["main", "secondary"], default: "main", rows: [row] };

test("filter titles, folders and IDs across accounts", () => {
  const other = { ...row, id: "abcdef01-1234-1234-1234-123456789012", title: row.id, folder: "/other" };
  assert.deepEqual(matches([other, row], "secondary 项目", "/project"), [row]);
  assert.deepEqual(matches([other, row], "12345678", null), [row, other]);
});

test("join a live server or use the chosen login, never force a writer out", () => {
  assert.equal(accountFor(row, data), "secondary");
  assert.equal(accountFor(row, data, "main"), "main");
  const live = { ...row, writer: "main" };
  assert.equal(accountFor(live, data), "main");
  assert.equal(blocked(live, "main"), "");
  assert.ok(blocked(live, "secondary"));
  assert.ok(blocked({ ...row, writer: "busy" }, "main"));
});

test("only known aliases and exact UUIDs can become command arguments", () => {
  assert.equal(validate(data), data);
  for (const edit of [{ accounts: ["other"] }, { id: "--all" }, { folder: "relative" }]) {
    assert.throws(() => validate({ ...data, rows: [{ ...row, ...edit }] }));
  }
});
