"""Offline tests for the shared Favorites reconciliation decisions."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "common"))
import asrplus_favorites as fav


def row(node="12345", label="Test", **kw):
    result = {"node": node, "label": label, "mode": 3,
              "description": "", "color": ""}
    result.update(kw)
    return result


class FavoritesTests(unittest.TestCase):
    def test_disabled_and_offline(self):
        self.assertFalse(fav.DEFAULT_ENABLED)
        self.assertEqual(fav.plan(False, None, None, None), {"status": "off"})
        self.assertEqual(fav.plan(True, [], None, None), {"status": "offline"})
        self.assertEqual(fav.compare_update(False, None, None), {"status": "off"})

    def test_initial_mismatch_prompts_even_empty(self):
        self.assertEqual(fav.plan(True, [row()], [], None)["status"], "differs")

    def test_master_change_pushes_only_from_confirmed_baseline(self):
        old, new = [row()], [row(label="Updated")]
        baseline = fav.fingerprint(old)
        update = fav.plan(True, new, old, baseline)
        self.assertEqual(update["status"], "pending")
        payload = {key: update[key] for key in ("expected", "desired")}
        self.assertEqual(fav.compare_update(True, old, payload)["status"], "apply")
        self.assertEqual(fav.compare_update(True, new, payload),
                         {"status": "in sync", "confirmed": fav.fingerprint(new)})
        self.assertEqual(fav.plan(True, new, new, baseline)["confirmed"],
                         fav.fingerprint(new))

    def test_offline_return_and_race(self):
        old, new, local = [row()], [row(label="Master")], [row(label="Member")]
        baseline = fav.fingerprint(old)
        self.assertEqual(fav.plan(True, new, None, baseline)["status"], "offline")
        self.assertEqual(fav.plan(True, new, local, baseline)["status"], "differs")
        self.assertEqual(fav.compare_update(True, local, {"expected": baseline, "desired": new})["status"],
                         "differs")

    def test_explicit_merge_and_deletion(self):
        a, b = [row(), row("22222")], [row(label="Other"), row("33333")]
        token = fav.preview(a, b)["token"]
        self.assertEqual(fav.reconcile(a, b, token, "master"), a)
        self.assertEqual(fav.reconcile(a, b, token, "member"), b)
        choices = {"12345": "member", "22222": "member", "33333": "member"}
        self.assertEqual(fav.reconcile(a, b, token, "merge", choices), b)
        with self.assertRaises(fav.FavoritesError):
            fav.reconcile(a, b, token, "merge", {})
        with self.assertRaises(fav.FavoritesError):
            fav.reconcile(a, [row(label="Changed")], token, "master")

    def test_order_and_metadata(self):
        a = [row(color="#FF0000"), row("22222", description="Friend")]
        b = list(reversed(a))
        self.assertNotEqual(fav.fingerprint(a), fav.fingerprint(b))
        view = fav.preview(a, b)
        self.assertEqual(view["differences"], [])
        self.assertTrue(view["orderDiffers"])
        self.assertEqual(fav.reconcile(a, b, view["token"], "merge", {}, order="member"),
                         fav.validate(b))

    def test_confirmation_requires_exact_post_write_fingerprint(self):
        old, desired = [row()], [row(label="Updated")]
        confirmed = {"observed": fav.fingerprint(desired)}
        self.assertEqual(fav.confirm_update(desired, confirmed),
                         {"status": "in sync", "confirmed": fav.fingerprint(desired)})
        self.assertEqual(fav.confirm_update(desired, {"observed": fav.fingerprint(old)}),
                         {"status": "differs", "expected": fav.fingerprint(desired),
                          "observed": fav.fingerprint(old)})
        for bad in ({}, {"observed": "bad"},
                    {"observed": fav.fingerprint(desired), "member": "12345"}):
            with self.subTest(bad=bad):
                with self.assertRaises(fav.FavoritesError):
                    fav.confirm_update(desired, bad)

    def test_malformed_lists_and_payloads(self):
        for bad in (None, {}, [row(), row()], [row("abc")], [row(mode=True)],
                    [row(mode=4)], [row(label="evil\ncmd")], [row(label="\x24{bad}")],
                    [row(color="red")], [row(command="shell")], [row(label="a"*501)],
                    [row(str(10000+i)) for i in range(501)]):
            with self.subTest(bad_type=type(bad)):
                with self.assertRaises(fav.FavoritesError):
                    fav.validate(bad)
        for bad in ({}, {"expected": "bad", "desired": []},
                    {"expected": fav.fingerprint([]), "desired": [], "path": "/etc/passwd"}):
            with self.assertRaises(fav.FavoritesError):
                fav.validate_update(bad)

    def test_zero_is_an_intentional_list(self):
        old = [row()]
        change = fav.plan(True, [], old, fav.fingerprint(old))
        self.assertEqual(fav.compare_update(True, old,
                         {"expected": change["expected"], "desired": []})["status"], "apply")


if __name__ == "__main__":
    unittest.main()
