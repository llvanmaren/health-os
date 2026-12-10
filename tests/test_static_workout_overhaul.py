"""S1 data truth and actual monochrome token contrast."""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_workout_overhaul_calendar_and_summary():
    result = subprocess.run(['node', 'tests/assets/workout_overhaul_check.mjs'], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def luminance(value):
    values = [int(value[i:i+2], 16) / 255 for i in (1, 3, 5)]
    linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in values]
    return sum(v * weight for v, weight in zip(linear, [.2126, .7152, .0722]))


# S16 collapsed the three stacked token layers into one :root plus one dark
# remap, so the monochrome values these tests score are no longer declared
# after the "Shared monochrome shell" marker — they are the sheet's own first
# block. Read that, let the dark block override only the names it restates,
# and follow one level of var() aliasing (--focus: var(--accent)), exactly as
# the cascade does.
def token_values():
    css = (ROOT / 'app/static/styles.css').read_text()
    light = css.split(':root {', 1)[1].split('\n}\n', 1)[0]
    dark = css.split('@media (prefers-color-scheme: dark) {', 1)[1].split('\n}\n', 1)[0]
    literal = lambda block: dict(re.findall(r'(--[\w-]+):\s*(#[a-fA-F0-9]{6})', block))
    alias = {**dict(re.findall(r'(--[\w-]+):\s*var\((--[\w-]+)\)', light)),
             **dict(re.findall(r'(--[\w-]+):\s*var\((--[\w-]+)\)', dark))}
    themes = (literal(light), {**literal(light), **literal(dark)})
    for tokens in themes:
        for name, target in alias.items():
            if name not in tokens and target in tokens:
                tokens[name] = tokens[target]
    return themes


def test_workout_overhaul_contrast():
    for tokens in token_values():
        for foreground in ('--ink', '--ink-2'):
            for background in ('--bg', '--surface', '--surface-2'):
                a, b = sorted([luminance(tokens[foreground]), luminance(tokens[background])])
                assert (b + .05) / (a + .05) >= 4.5, (foreground, background)
        for foreground, background in [('--accent-ink', '--accent'), ('--focus', '--surface'), ('--accent', '--surface-2')]:
            a, b = sorted([luminance(tokens[foreground]), luminance(tokens[background])])
            assert (b + .05) / (a + .05) >= 4.5


def test_session_signal_contrast():
    for theme, tokens in zip(('light', 'dark'), token_values()):
        for signal in ('up', 'hold'):
            a, b = sorted(luminance(tokens[f'--signal-{signal}-{role}']) for role in ('fg', 'bg'))
            ratio = (b + .05) / (a + .05)
            print(theme, signal, round(ratio, 2))
            assert ratio >= 4.5, (theme, signal, ratio)
