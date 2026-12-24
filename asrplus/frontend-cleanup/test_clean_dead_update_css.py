"""#234: the old Update Manager CSS cleanup removes only rules that cannot match."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clean_dead_update_css as c  # noqa: E402

CSS = ("body { color: red; }\n" + c.SHADOWED +
       ".asrplus-update-badge, .asrplus-update-target { color: #fff; }\n"
       ".asrplus-update-badge, .um-row { color: #fff; }\n"
       "#update-manager-progress:not([open]) #update-manager-batch-steps { display: none; }\n"
       "#update-check-button { min-height: 40px; }\n"
       "@media (max-width: 760px) { .asrplus-update-node { padding: 0; } }\n"
       ".asrplus-update-dialog { width: min(600px, calc(100vw - 24px)); max-height: 88dvh; overflow: auto; }\n")


class Clean(unittest.TestCase):
    def test_removes_only_rules_every_selector_of_which_is_dead(self):
        out = c.clean(CSS)
        self.assertNotIn("560px", out)
        self.assertIn("600px", out)
        self.assertNotIn(".asrplus-update-target", out)
        self.assertNotIn("update-manager-progress", out)
        # A mixed selector list and a nested at-rule are left for a person to review.
        self.assertIn(".asrplus-update-badge, .um-row", out)
        self.assertIn("@media (max-width: 760px) { .asrplus-update-node", out)
        self.assertIn("#update-check-button", out)
        self.assertEqual(c.clean(out), out)

    def test_shadowed_dialog_rule_kept_without_its_override(self):
        css = "body{}\n" + c.SHADOWED
        self.assertEqual(c.clean(css), css)

    def test_refuses_when_a_dead_name_is_still_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "asrplus.css").write_text(CSS)
            (root / "index.php").write_text('<div id="update-check-panel"></div>')
            self.assertEqual(c.used(root), ["update-check-panel"])
            (root / "index.php").write_text('<div id="update-check-panel-x"></div>')
            self.assertEqual(c.used(root), [])


if __name__ == "__main__":
    unittest.main()
