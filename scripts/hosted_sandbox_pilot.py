"""Hosted sandbox rendering ONLY; not network-denied or app acceptance.

No application import, providers, database, credentials, trace or profile dumps.
The offline_sheet_geometry helper deliberately retains its stronger isolation contract.
"""
import json
import os
from pathlib import Path
import re
import sys

CHECKS = frozenset({
    'launch_flags_safe', 'namespace_sandbox', 'seccomp_sandbox',
    'renderer_seccomp', 'renderer_no_new_privs',
    'renderer_namespace_isolated', 'synthetic_render',
})


def validate_evidence(evidence):
    return set(evidence) == CHECKS and all(evidence[k] is True for k in CHECKS)


def flags_safe(flags):
    forbidden = ('--no-sandbox', '--disable-sandbox', '--disable-setuid-sandbox',
                 '--disable-namespace-sandbox', '--disable-seccomp-filter-sandbox',
                 '--single-process', '--in-process-gpu', '--disable-gpu-sandbox', '--no-zygote')
    return bool(flags) and not any(
        f == bad or f.startswith(bad + '=') for f in flags for bad in forbidden
    )


# Pinned Chromium 147.0.7727.15 sandbox_internals.ts linuxHandler.
EXPECTED_ROWS = {
    'Layer 1 Sandbox': 'Namespace',
    'PID namespaces': 'Yes',
    'Network namespaces': 'Yes',
    'Seccomp-BPF sandbox': 'Yes',
}
STATUS_VALUES = frozenset({'yes', 'no', 'unknown', 'missing', 'duplicate'})
ROW_EXTRACTOR = """rows => rows.map(row =>
    Array.from(row.children, cell => cell.textContent.trim()))"""


def sandbox_diagnostic(rows):
    result = {}
    for label, affirmative in EXPECTED_ROWS.items():
        matches = [row for row in rows if row and row[0] == label]
        if not matches:
            status = 'missing'
        elif len(matches) != 1:
            status = 'duplicate'
        elif len(matches[0]) != 2:
            status = 'unknown'
        else:
            value = matches[0][1]
            status = ('yes' if value == affirmative else
                      'no' if value in {'No', 'None', 'SUID'} else 'unknown')
        result[label] = status
    return result


def sandbox_status(rows):
    status = sandbox_diagnostic(rows)
    return {
        'namespace_sandbox': all(status[label] == 'yes' for label in
            ('Layer 1 Sandbox', 'PID namespaces', 'Network namespaces')),
        'seccomp_sandbox': status['Seccomp-BPF sandbox'] == 'yes',
    }


def process_evidence(pid):
    status = Path(f'/proc/{pid}/status').read_text()
    return {
        'renderer_seccomp': bool(re.search(r'^Seccomp:\s+2\s*$', status, re.M)),
        'renderer_no_new_privs': bool(re.search(r'^NoNewPrivs:\s+1\s*$', status, re.M)),
        'renderer_namespace_isolated': (
            os.readlink(f'/proc/{pid}/ns/pid') != os.readlink('/proc/self/ns/pid')
        ),
    }


STAGES = frozenset({
    'host_guard', 'playwright_import', 'playwright_start', 'browser_launch',
    'browser_cdp', 'browser_process_info', 'launch_flags', 'context_create',
    'sandbox_navigation', 'sandbox_status', 'sandbox_page_close',
    'synthetic_page_create', 'synthetic_content', 'synthetic_interaction',
    'synthetic_evaluate', 'renderer_process_info', 'renderer_proc',
    'browser_close', 'validation', 'complete',
})
ERRORS = {
    'Error': 'browser_api', 'TimeoutError': 'timeout',
    'TargetClosedError': 'target_closed', 'RuntimeError': 'runtime',
    'PermissionError': 'permission', 'FileNotFoundError': 'proc_unavailable',
    'ProcessLookupError': 'proc_unavailable', 'StopIteration': 'missing_process',
    'KeyError': 'response_shape', 'ValueError': 'invalid_value',
    'ModuleNotFoundError': 'dependency', 'ImportError': 'dependency',
}


def run(state=None, prototype_check=None):
    state = state if state is not None else {'checks': {}}
    evidence = state['checks']
    state['stage'] = 'host_guard'
    # Guard against accidentally running this hosted-only experiment on the VPS.
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_OS') != 'Linux':
        raise RuntimeError('hosted Linux runner required')
    state['stage'] = 'playwright_import'
    from playwright.sync_api import sync_playwright
    state['stage'] = 'playwright_start'
    with sync_playwright() as p:
        state['stage'] = 'browser_launch'
        browser = p.chromium.launch(channel='chromium', headless=True, chromium_sandbox=True, timeout=30000)
        try:
            state['stage'] = 'browser_cdp'
            cdp = browser.new_browser_cdp_session()
            state['stage'] = 'browser_process_info'
            processes = cdp.send('SystemInfo.getProcessInfo')['processInfo']
            browser_pid = next(int(x['id']) for x in processes if x['type'] == 'browser')
            state['stage'] = 'launch_flags'
            flags = Path(f'/proc/{browser_pid}/cmdline').read_bytes().decode().split('\0')
            evidence['launch_flags_safe'] = flags_safe(flags)
            state['stage'] = 'context_create'
            context = browser.new_context(service_workers='block', viewport={'width': 390, 'height': 600})
            page = context.new_page()
            state['stage'] = 'sandbox_navigation'
            page.goto('chrome://sandbox', wait_until='domcontentloaded', timeout=15000)
            state['stage'] = 'sandbox_status'
            rows = page.locator('#sandbox-status tr').evaluate_all(ROW_EXTRACTOR)
            state['sandbox_status'] = sandbox_diagnostic(rows)
            evidence.update(sandbox_status(rows))
            state['stage'] = 'sandbox_page_close'
            page.close()
            state['stage'] = 'synthetic_page_create'
            page = context.new_page()
            # Self-contained synthetic fixture: NOT the stronger network-denied helper.
            state['stage'] = 'synthetic_content'
            page.set_content('''<!doctype html><meta charset="utf-8">
                <style>body{margin:16px;font:16px sans-serif}main{max-width:100%}
                button{min-height:44px}summary{padding:12px}</style>
                <main><h1>Synthetic rendering fixture</h1>
                <details><summary>Unknown nutrient explanation</summary>
                <p>Unknown values remain unknown.</p></details>
                <button type="button">Synthetic review</button></main>''')
            state['stage'] = 'synthetic_interaction'
            page.locator('summary').click()
            page.locator('button').focus()
            state['stage'] = 'synthetic_evaluate'
            evidence['synthetic_render'] = page.evaluate('''() => {
                const b=document.querySelector('button'), r=b.getBoundingClientRect();
                return document.querySelector('details').open && document.activeElement===b
                  && r.height>=44 && r.left>=0 && r.right<=innerWidth
                  && document.documentElement.scrollWidth<=innerWidth;
            }''')
            if prototype_check is not None:
                prototype_check(browser)
            state['stage'] = 'renderer_process_info'
            renderers = [int(x['id']) for x in cdp.send('SystemInfo.getProcessInfo')['processInfo']
                         if x['type'] == 'renderer']
            if not renderers:
                raise RuntimeError('renderer evidence unavailable')
            state['stage'] = 'renderer_proc'
            records = [process_evidence(pid) for pid in renderers]
            evidence.update({key: all(record[key] for record in records) for key in records[0]})
            return evidence
        finally:
            # Cleanup must not replace the original failure or its stage.
            if sys.exc_info()[0] is not None:
                try:
                    browser.close()
                except Exception:
                    pass
            else:
                state['stage'] = 'browser_close'
                browser.close()


def main(output):
    # Strict allowlist: no exception message/stack, command line, environment, PID or paths.
    result = {'schema': 2, 'scope': 'hosted-sandboxed-synthetic-rendering-only',
              'network_denied_acceptance': False, 'passed': False, 'checks': {}}
    state = {'stage': 'host_guard', 'checks': {}}
    try:
        run(state)
        state['stage'] = 'validation'
        result['passed'] = validate_evidence(state['checks'])
        if result['passed']:
            state['stage'] = 'complete'
        else:
            result['error_category'] = 'evidence_rejected'
    except Exception as exc:
        name = type(exc).__name__
        result['exception_class'] = name if name in ERRORS else 'Other'
        result['error_category'] = ERRORS.get(name, 'other')
        result['failure'] = 'sandbox-or-render-evidence-unavailable'
    result['stage'] = state['stage'] if state['stage'] in STAGES else 'unknown'
    result['checks'] = {key: value for key, value in state['checks'].items()
                        if key in CHECKS and type(value) is bool}
    diagnostic = state.get('sandbox_status', {})
    result['sandbox_status'] = {label: diagnostic.get(label)
        if diagnostic.get(label) in STATUS_VALUES else 'unknown'
        for label in EXPECTED_ROWS}
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, sort_keys=True) + '\n')
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]))
