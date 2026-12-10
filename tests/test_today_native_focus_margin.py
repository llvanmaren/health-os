"""Narrow CSS guard; actual native keyboard geometry is browser-gated externally."""
from pathlib import Path
import re

STATIC = Path(__file__).resolve().parents[1] / 'app/static'


def test_today_native_focus_reserves_mobile_navigation_without_other_panels():
    css = (STATIC / 'styles.css').read_text()
    mobile = css.split('/* ---------- Mobile: bottom nav + tighter layout ---------- */', 1)[1]
    mobile = mobile.split('@media (max-width: 680px) {', 1)[1]
    match = re.search(r'(#overview-panel :is\(button, a, input, select, textarea, summary, \[tabindex\]\))\s*\{([^}]+)\}', mobile)
    assert match, 'Today focus targets must reserve the fixed navigation during native scrolling'
    # Same clearance, now read from the one --mobile-nav-height definition.
    assert 'scroll-margin-block: 8px calc(var(--mobile-nav-height) + 48px);' in match[2]
    nav_height = css.split('--mobile-nav-height:', 1)[1].split(';', 1)[0]
    assert '1.3rem' in nav_height and 'env(safe-area-inset-bottom)' in nav_height
    assert '#nutrition-panel' not in match[1] and 'html' not in match[1]
    assert 'padding-bottom: calc(var(--mobile-nav-height) + 48px);' in mobile
