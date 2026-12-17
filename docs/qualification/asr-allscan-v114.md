# AllScan v1.14 compatibility

Upstream moved from v1.10 to v1.14 between December 14 and 16, 2026 (v1.11–v1.13 were same-week intermediate tags of one series). The pin is 261600e5302d97fec9332b1e1ab1740c3a2e56c2 (main on December 17, 2026), tarball sha256 51e026edc253a685cdf7f14417d23b8fff2c2e1dd82988109a289ebf25731aa0.

Compared with the v1.10 pin, upstream changes only stock-owned files: include/common.php (version only), include/favsUtils.php (drops " [USA]" from favorite locations), index.php (update notice only when upstream is newer), js/common.js, js/main.js, js/simple.js (shared helper refactor, Keyed sort, TouchGUI polling hardening), css/simple.css, docs and screenshots. None of these are ASR overlay files, so the v1.14 overlay equals the v1.10 overlay apart from the version line. Stock assets remain sourced directly from the pinned upstream archive.

Why: the official AllScan installer always installs upstream main, so installs and updates from v1.09 or older failed the exact-version check ("Official AllScan is still v1.14; expected v1.10") and rolled back.
