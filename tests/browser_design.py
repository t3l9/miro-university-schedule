"""Design checks: isolated temporary storage, free port, no external board writes.

Run: .venv/bin/python tests/browser_design.py
Requires Playwright + Chromium (or PLAYWRIGHT_CHROMIUM_EXECUTABLE).
"""
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
from unittest.mock import patch

from playwright.sync_api import sync_playwright, expect
from browser_support import launch_browser
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def contrast(a, b):
    def luminance(color):
        channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in channels]
        return sum(v * w for v, w in zip(linear, (.2126, .7152, .0722)))
    light, dark = sorted([luminance(a), luminance(b)], reverse=True)
    return (light + .05) / (dark + .05)


INSPECT = """() => {
 const visible = n => {const r=n.getBoundingClientRect();return r.width&&r.height&&r.bottom>0&&r.top<innerHeight&&r.right>0&&r.left<innerWidth&&getComputedStyle(n).visibility!=='hidden'};
 const scope = document.querySelector('dialog[open]') || document;
 const small = [...scope.querySelectorAll('button,a,summary,input:not([type=checkbox]),select,textarea,#group-checks label,#week-checks label,.check-label')].filter(visible).filter(n=>{const r=n.getBoundingClientRect();return r.width<43.9||r.height<43.9}).map(n=>({name:n.getAttribute('aria-label')||n.textContent.trim()||n.name,width:n.getBoundingClientRect().width,height:n.getBoundingClientRect().height}));
 const sizes = [...scope.querySelectorAll('*')].filter(visible).map(n=>parseFloat(getComputedStyle(n).fontSize)).filter(n=>n>0&&!([12,14,16,20,24,32].includes(n)));
 return {small,sizes,overflow:document.documentElement.scrollWidth>innerWidth};
}"""


def main(check=None):
    with tempfile.TemporaryDirectory(prefix='schedule-design-') as tmp:
        with patch.dict(os.environ, {'PLANNER_STORAGE_FILE': str(Path(tmp) / 'planner.json'),
                                    'STORAGE_FILE': str(Path(tmp) / 'weekly.json'),
                                    'CNVS_BOARD_ID': 'design-test', 'CNVS_BOARD_KEY': ''}):
            from app import cnvs_client, planner, storage
            from app.api import app
            with patch.object(planner, 'FILE', Path(tmp) / 'planner.json'), patch.object(storage, 'STORAGE_FILE', Path(tmp) / 'weekly.json'):
                server = uvicorn.Server(uvicorn.Config(app, log_level='error'))
                listener = socket.socket()
                listener.bind(('127.0.0.1', 0))
                base = f'http://127.0.0.1:{listener.getsockname()[1]}'
                with patch.object(cnvs_client, '_request', side_effect=AssertionError('External board I/O forbidden')):
                    thread = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
                    thread.start()
                    try:
                        deadline = time.monotonic() + 10
                        while not server.started:
                            if time.monotonic() > deadline:
                                raise RuntimeError('Test server did not start')
                            time.sleep(.05)
                        (check or check_browser)(base)
                    finally:
                        server.should_exit = True
                        thread.join(timeout=10)
                        listener.close()


def check_browser(base):
    out = Path(tempfile.mkdtemp(prefix='schedule-design-results-'))
    results = []
    with sync_playwright() as p:
        browser = launch_browser(p)
        try:
            for width, height in [(1440,900),(1024,900),(768,1024),(390,844),(320,844)]:
                page = browser.new_page(viewport={'width': width, 'height': height})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(base, wait_until='networkidle')
                page.evaluate('document.fonts.ready')
                expect(page.locator('#schedule-table')).to_be_visible()
                expect(page.locator('.sidebar')).to_have_count(1)
                expect(page.locator('.app-header #settings-button')).to_have_count(0)
                expect(page.locator('#settings-button')).to_have_count(1)
                assert page.evaluate('document.fonts.check("16px Onest")')
                palette = page.evaluate("""() => {
                    const s=getComputedStyle(document.documentElement);
                    return Object.fromEntries(['p-action','p-action-ink','p-muted','p-bg','success','success-bg','error','error-bg','warning','warning-bg','control-border','focus','p-accent','p-accent-ink'].map(k=>[k,s.getPropertyValue('--'+k).trim()]));
                }""")
                pairs = [('p-action','p-action-ink',4.5),('p-muted','p-bg',4.5),
                         ('success','success-bg',4.5),('error','error-bg',4.5),
                         ('warning','warning-bg',4.5),('control-border','p-bg',3),
                         ('focus','p-bg',3),('p-accent-ink','p-accent',4.5)]
                for ink, background, minimum in pairs:
                    assert contrast(palette[ink],palette[background]) >= minimum, (ink,background,palette)

                for view in ['editor', 'form', 'settings']:
                    if view == 'form':
                        page.locator('#add-button').click()
                    if view == 'settings':
                        page.locator('#close-lesson').click()
                        page.locator('#settings-button').click()
                    inspected = page.evaluate(INSPECT)
                    assert not inspected['overflow'], (width, view, inspected)
                    assert not inspected['sizes'], (width, view, inspected)
                    assert not inspected['small'], (width, view, inspected)
                    page.screenshot(path=str(out / f'{width}-{view}.png'), full_page=True)
                # Required settings field: red message below it, accessible link, focus.
                title = page.locator('#settings-form [name=title]')
                title.fill('')
                page.locator('#save-settings').click()
                expect(title).to_have_attribute('aria-invalid', 'true')
                expect(title).to_be_focused()
                expect(title.locator('..').locator('.field-error')).to_have_text('Заполните это поле.')
                page.locator('#close-settings').click()
                page.locator('#confirm-ok').click()
                page.locator('#add-button').click()
                page.locator('#clear-groups').click()
                page.locator('#week-checks input').evaluate_all('(nodes)=>nodes.forEach(n=>n.checked=false)')
                page.locator('#save-lesson').click()
                expect(page.locator('#lesson-form .field-error')).to_have_count(3)
                expect(page.locator('[name=subject]')).to_be_focused()
                expect(page.locator('[data-field=groups] .field-error')).to_be_visible()
                page.screenshot(path=str(out / f'{width}-errors.png'), full_page=True)
                # API validation uses the same field presentation without real writes.
                page.locator('[name=subject]').fill('Проверка ошибки API')
                page.locator('#group-checks input').first.check()
                page.locator('[data-weeks=all]').click()
                page.route('**/api/planner/lessons', lambda route: route.fulfill(status=422, json={'detail':[{'loc':['body','room'],'msg':'Проверьте номер аудитории'}]}))
                page.locator('#save-lesson').click()
                room = page.locator('[name=room]')
                expect(room).to_have_attribute('aria-invalid','true')
                expect(room).to_be_focused()
                expect(room.locator('..').locator('.field-error')).to_have_text('Проверьте номер аудитории')
                assert not errors, errors
                results.append({'width':width, 'targets':'44px+', 'font_scale':'pass', 'overflow':False, 'field_errors':'pass', 'js_errors':errors})
                page.close()
            page = browser.new_page(reduced_motion='reduce')
            page.goto(base, wait_until='networkidle')
            page.keyboard.press('Tab')
            expect(page.locator('.skip-link')).to_be_focused()
            page.locator('#add-button').focus()
            assert page.locator('#add-button').evaluate('(n)=>getComputedStyle(n).outlineStyle') == 'solid'
            assert page.locator('#add-button').evaluate('(n)=>getComputedStyle(n).transitionDuration') == '0s'
            page.locator('#add-button').evaluate('(n)=>n.disabled=true')
            assert page.locator('#add-button').evaluate('(n)=>getComputedStyle(n).cursor') == 'not-allowed'
        finally:
            browser.close()
    (out / 'results.json').write_text(json.dumps({'views':results,'contrast_pairs':len(pairs),'keyboard':'pass','reduced_motion':'pass'}, ensure_ascii=False, indent=2))
    print(f'PASS: 5 widths; targets; font scale; inline validation; contrast; focus; disabled; reduced motion. Artifacts: {out}')


if __name__ == '__main__':
    main()
