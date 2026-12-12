import copy
import unittest

from tab_move import move, MoveError


class MoveTest(unittest.TestCase):
    def setUp(self):
        self.tab = {"id": "tab", "name": "Codex · secondary", "future": {"ok": True},
                    "root": {"type": "row", "children": [
                        {"type": "block", "content": {"terminal": "t7"}},
                        {"type": "column", "children": [
                            {"content": {"mod": "reader", "props": {"name": "data"}}},
                            {"content": {"terminal": "t3"}},
                        ]},
                    ]}}
        self.doc = {"future": 1, "spaces": [
            {"id": "left", "name": "Same", "folder": "/old", "tabs": [self.tab, {"id": "stay"}]},
            {"id": "right", "name": "Same", "folder": "/other", "tabs": [{"id": "there"}]},
        ]}
        self.req = dict(source="box/left", tab="box/tab", target="box/right", machine="box",
                        terminals=["box/t7", "box/t3"])
        self.version = 13
        self.labels = []
        self.writes = 0

    def rpc(self, op, args):
        if op == "terminal.label":
            self.labels.append(args)
            return {}
        self.assertEqual(args["name"], "herdr-app")
        self.assertEqual(args["on"], self.req["machine"])
        if op == "doc.get":
            return {"version": self.version, "value": copy.deepcopy(self.doc)}
        self.assertEqual(op, "doc.set")
        self.assertEqual(args["version"], self.version)
        self.writes += 1
        self.doc = args["value"]
        self.version += 1
        return {"version": self.version}

    def test_split_remote_tab_moves_once_and_keeps_all_fields(self):
        self.assertEqual(move(self.rpc, self.req), {"target": "box/right"})
        a, b = self.doc["spaces"]
        self.assertEqual(a["tabs"], [{"id": "stay"}])
        self.assertEqual(b["tabs"], [{"id": "there"}, self.tab])
        self.assertEqual(b["folder"], "/other")
        self.assertEqual(self.writes, 1)
        self.assertEqual(self.doc["future"], 1)
        self.assertEqual(self.labels, [
            {"terminal": "box/" + t, "labels": {"herdr.space": "right", "herdr.tab": "tab"}}
            for t in ("t3", "t7")])
        with self.assertRaises(MoveError):
            move(self.rpc, self.req)
        self.assertEqual(self.writes, 1)

    def test_last_tab_requires_confirmation_and_new_space_is_created_in_one_write(self):
        self.doc["spaces"][0]["tabs"].pop()
        self.req = dict(source="left", tab="tab", target=None, name=" New folder ",
                        machine=None, terminals=["t7", "t3"])
        with self.assertRaises(MoveError):
            move(self.rpc, self.req)
        self.assertEqual(self.writes, 0)
        self.req["closeEmpty"] = True
        reply = move(self.rpc, self.req)
        self.assertEqual(self.writes, 1)
        self.assertEqual([s["name"] for s in self.doc["spaces"]], ["Same", "New folder"])
        new = self.doc["spaces"][-1]
        self.assertEqual(new["folder"], "/old")
        self.assertEqual(new["id"], reply["target"])
        self.assertEqual(new["tabs"], [self.tab])
        self.assertEqual(self.labels[0]["terminal"], "t3")

    def test_reject_stale_and_cross_machine_requests(self):
        for change in [dict(target="other/right"), dict(source="left"), dict(tab="box/there"),
                       dict(target="box/left"), dict(target="box/lost"), dict(machine=None),
                       dict(target=None, name="  "), dict(target=None, name="a\nb"),
                       dict(terminals=["box/t3"]), dict(terminals=["other/t7", "box/t3"])]:
            with self.subTest(change=change), self.assertRaises(MoveError):
                move(self.rpc, {**self.req, **change})
        self.assertEqual((self.writes, self.labels), (0, []))

    def test_no_replay_on_write_conflict(self):
        attempts = []
        def conflict(op, args):
            attempts.append(op)
            if op == "doc.set":
                raise MoveError("conflict")
            return self.rpc(op, args)
        with self.assertRaisesRegex(MoveError, "conflict"):
            move(conflict, self.req)
        self.assertEqual(attempts, ["doc.get", "doc.set"])
        self.assertEqual(self.doc["spaces"][0]["tabs"][0], self.tab)

    def test_no_rollback_on_lost_label_acknowledgment(self):
        def offline(op, args):
            if op == "terminal.label":
                raise OSError("offline")
            return self.rpc(op, args)
        result = move(offline, self.req)
        self.assertIn("warning", result)
        self.assertEqual(self.doc["spaces"][1]["tabs"][-1], self.tab)
        self.assertEqual(self.writes, 1)
