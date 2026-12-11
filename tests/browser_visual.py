import json
from pathlib import Path
from playwright.sync_api import sync_playwright,expect
from browser_support import launch_browser

import tempfile

def check_visual(base):
    out=Path(tempfile.mkdtemp(prefix='schedule-visual-'))
    with sync_playwright() as p:
        browser=launch_browser(p)
        results=[]
        for width,height in [(1440,900),(1024,900),(768,1024),(390,844),(320,844)]:
            page=browser.new_page(viewport={'width':width,'height':height})
            errors=[]; failures=[]
            page.on('pageerror',lambda e: errors.append(str(e)))
            page.on('response',lambda r: failures.append((r.status,r.url)) if r.status>=400 else None)
            page.goto(base,wait_until='networkidle')
            page.evaluate('document.fonts.ready')
            expect(page.locator('#schedule-table')).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'),width
            assert page.evaluate('document.fonts.check("16px Onest")'),width
            page.screenshot(path=str(out/f'{width}-editor.png'),full_page=True)
            page.locator('#add-button').click()
            expect(page.locator('#save-lesson')).to_be_in_viewport()
            assert page.locator('#lesson-dialog').evaluate('(n)=>n.scrollWidth<=n.clientWidth'),width
            page.screenshot(path=str(out/f'{width}-form.png'),full_page=True)
            # Форма должна прокручиваться до примечания, сохраняя кнопку сохранения.
            page.locator('[name=notes]').scroll_into_view_if_needed()
            expect(page.locator('[name=notes]')).to_be_in_viewport()
            expect(page.locator('#save-lesson')).to_be_in_viewport()
            page.locator('#close-lesson').click()
            page.locator('#settings-button').click()
            expect(page.locator('#settings-dialog')).to_be_visible()
            assert page.locator('#settings-dialog').evaluate('(n)=>n.scrollWidth<=n.clientWidth'),width
            page.screenshot(path=str(out/f'{width}-settings.png'),full_page=True)
            page.locator('#close-settings').click()
            # Первый Tab после перезагрузки должен вести на ссылку перехода к расписанию.
            page.reload(wait_until='networkidle');page.keyboard.press('Tab')
            assert page.evaluate('document.activeElement.classList.contains("skip-link")'),width
            assert not errors,errors
            assert not failures,failures
            results.append({'width':width,'overflow':False,'js_errors':errors,'failed_resources':failures,'font':'Onest','forms':'pass'})
            page.close()
        page=browser.new_page(viewport={'width':1440,'height':900},reduced_motion='reduce')
        page.goto(base,wait_until='networkidle')
        assert page.locator('#add-button').evaluate('(n)=>getComputedStyle(n).transitionDuration')=='0s'
        browser.close()
    (out/'results.json').write_text(json.dumps(results,ensure_ascii=False,indent=2))
    print('PASS: 1440 / 1024 / 768 / 390 / 320; no horizontal page overflow; Cyrillic font; notes + save reachable; settings; keyboard skip; reduced motion; no JS/resource errors')

if __name__=='__main__':
    from browser_design import main
    main(check_visual)
