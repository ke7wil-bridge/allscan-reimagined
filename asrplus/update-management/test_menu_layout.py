import unittest
from menu_layout import organize_menu, organize_css

THEME='<label class="theme-control"><span>Theme</span><select id="theme"></select></label>'
PREF='<button id="preferences-menu" type="button" aria-haspopup="dialog">Preferences</button>'
FAV='<button id="favorites-toggle" type="button" aria-expanded="true">Hide Favorites</button>'
CRON='<div id="cron-menu-controls" class="cron-menu-controls"><span id="cron-menu-status" role="status">Cron jobs: Checking…</span><button id="cron-disable" type="button" hidden disabled>Disable Cron Jobs</button><button id="cron-enable" type="button" hidden disabled>Enable Cron Jobs</button></div>'
REPORT='<a id="reports-portal" href="/asr/reports/" target="_blank" rel="noopener noreferrer">Reports Portal</a>'

class MenuLayout(unittest.TestCase):
    def test_native_and_passkey(self):
        for security, logout in [('<a id="security-menu" href="/security" target="_blank">Security</a>', '<a id="logout-link" href="/asr/user/?logout=1">Logout</a>'), ('<a id="security-menu" href="/asr/asrplus/passkey/auth/manage.php">Security</a>', '<form class="asrplus-logout-form"><input type="hidden" name="csrf" value="<?=htmlspecialchars($logoutCsrf,ENT_QUOTES,\'UTF-8\')?>"><button type="submit">Logout</button></form>')]:
            before='<nav class="system-access menu-wrap" aria-label="System access"><button id="menu-toggle">Menu</button><div id="menu-panel" hidden>'+THEME+PREF+FAV+CRON+REPORT+security+logout+'</div></nav>'
            after=organize_menu(before)
            self.assertIn(THEME+FAV+'<details id="admin-menu"',after)
            self.assertIn(PREF.replace('>Preferences<','>Show Preferences<')+CRON+REPORT+security+'<button id="update-manager-menu"',after)
            self.assertIn('</div></details>'+logout,after)
            self.assertEqual(after.count('id="update-menu-indicator"'),1)
            self.assertEqual(after.count('id="update-manager-indicator"'),1)
            for item in (CRON,FAV,REPORT,security,logout): self.assertEqual(after.count(item),1)
            with self.assertRaises(ValueError): organize_menu(after)
            self.assertIn('id="update-manager-menu"',organize_menu(before.replace(CRON,'')))
            with self.assertRaises(ValueError): organize_menu(before.replace(PREF,PREF+'<button>Extra</button>'))
    def test_css(self):
        after=organize_css('/* original */')
        self.assertTrue(after.startswith('/* original */'))
        rule=next(line for line in after.splitlines() if line.startswith('.menu-panel .admin-menu > summary {'))
        self.assertIn('border: 1px solid var(--asrp-control-border);',rule)
        self.assertNotIn('currentColor',rule)
        with self.assertRaises(ValueError): organize_css(after)

if __name__=='__main__': unittest.main()
