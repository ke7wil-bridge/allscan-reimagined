#!/usr/bin/env python3
"""Guard the Apache worker replacement required after an ASR release swap."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    reapply = (ROOT / "scripts/asr-reapply.sh").read_text(encoding="utf-8")
    block_start = reapply.index("if command -v apache2ctl >/dev/null 2>&1; then")
    block_end = reapply.index("\nfi", block_start)
    apache_block = reapply[block_start:block_end]

    preserve = apache_block.index('asr-apache-listeners.py" capture')
    configtest = apache_block.index("apache2ctl configtest")
    restart = apache_block.index("systemctl restart apache2")
    assert preserve < configtest, "Custom listeners must be persisted before Apache validation"
    assert configtest < restart, "Apache must pass configtest before restart"
    assert configtest < apache_block.index("apache2ctl -k restart") < restart, (
        "Restart Apache in place first so the port stays open during updates"
    )
    assert "systemctl reload apache2" not in apache_block, (
        "A graceful reload can preserve stale long-lived PHP/SSE workers"
    )
    assert "systemctl restart asterisk" not in apache_block
    assert "APACHE_TOTAL_KB" in apache_block and "-ge 1800000" in apache_block
    assert "APACHE_WORKERS=10" in apache_block and "APACHE_WORKERS=20" in apache_block and "APACHE_WORKERS=32" in apache_block
    assert "APACHE_MAX_CONNECTIONS=200" in apache_block and "APACHE_MAX_CONNECTIONS=500" in apache_block
    assert "MaxConnectionsPerChild $APACHE_MAX_CONNECTIONS" in apache_block
    assert "APACHE_EXISTING" in apache_block and "MaxRequestWorkers $APACHE_WORKERS" in apache_block
    assert "${APACHE_TOTAL_KB:-0}" in apache_block and "-ge 1800000 ]; then APACHE_WORKERS=$APACHE_EXISTING" in apache_block, "low-RAM profiles must not inherit unsafe higher worker overrides"
    assert "bridge" not in apache_block[restart:], (
        "The Apache refresh must not restart bridge services"
    )
    assert "ServerTokens Prod" in apache_block and "ServerSignature Off" in apache_block
    assert 'Header always set Referrer-Policy "same-origin"' in apache_block
    assert 'Header always set X-Frame-Options "SAMEORIGIN"' in apache_block
    assert 'Header onsuccess unset Referrer-Policy' in apache_block
    assert 'Header onsuccess unset X-Frame-Options' in apache_block
    assert '<FilesMatch "^(index\\.html|asr-api\\.php)$">' in reapply
    assert 'Header always set Cache-Control "no-store, max-age=0"' in reapply
    assert 'Header set Cache-Control "public, max-age=31536000, immutable"' in reapply
    assert "allscan-reimagined-apache-listeners" in reapply
    dockerfile_path = ROOT / "Dockerfile.layered"
    layered_entrypoint_path = ROOT / "docker/layered-entrypoint.sh"
    if dockerfile_path.is_file() and layered_entrypoint_path.is_file():
        dockerfile = dockerfile_path.read_text(encoding="utf-8")
        layered_entrypoint = layered_entrypoint_path.read_text(encoding="utf-8")
        assert "a2enmod rewrite headers" in dockerfile
        assert 'Header always set Cache-Control "no-store, max-age=0"' in layered_entrypoint
        assert 'Header set Cache-Control "public, max-age=31536000, immutable"' in layered_entrypoint
    print("Apache SSE worker replacement self-test: PASS")


if __name__ == "__main__":
    main()
