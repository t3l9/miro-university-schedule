"""Switch school years/semesters, save and restore versions through the UI."""
from pathlib import Path
import tempfile
import requests
from playwright.sync_api import sync_playwright, expect
from browser_design import main, INSPECT
from browser_support import launch_browser


def check(base):
    initial = requests.get(base + '/api/planner')
    document = {'schema_version': 2, 'settings': initial.json()['settings'], 'lessons': [
        {'subject':'Математика','day':'Понедельник','slot':1,'groups':['g1'],'weeks':[1],'room':'А-1'},
        {'subject':'Физика','day':'Понедельник','slot':1,'groups':['g1'],'weeks':[2],'room':'А-2'}]}
    response = requests.post(base + '/api/planner/import', json=document, headers={'If-Match': initial.headers['ETag']})
    assert response.status_code == 200, response.text
    first_id = response.json()['workspace']['active_period_id']
    out = Path(tempfile.mkdtemp(prefix='schedule-periods-'))
    with sync_playwright() as p:
        browser = launch_browser(p)
        try:
            page = browser.new_page(viewport={'width': 1440, 'height': 1000})
            errors = []; page.on('pageerror', lambda e: errors.append(str(e)))
            page.goto(base, wait_until='networkidle')
            expect(page.locator('.file-tools')).to_have_count(0)
            page.locator('#new-version').click()
            page.locator('#version-form [name=name]').fill('Версия кафедры')
            page.locator('#save-version').click()
            expect(page.locator('#version-dialog')).not_to_be_visible()
            expect(page.locator('#version-select option')).to_have_count(2)
            version = requests.get(base + '/api/planner').json()['workspace']['versions'][0]['id']
            page.locator('#table-zoom').select_option('100')
            page.locator('[data-lesson]').first.click()
            page.locator('[name=room]').fill('Изменённая аудитория')
            page.locator('#save-lesson').click()
            expect(page.locator('#lesson-dialog')).not_to_be_visible()
            page.locator('#version-select').select_option(version)
            page.locator('#restore-version').click()
            page.locator('#confirm-ok').click()
            page.wait_for_function("state.lessons[0].room === 'А-1'")
            expect(page.locator('#version-select option')).to_have_count(3)
            page.locator('#new-period').click()
            expect(page.locator('#period-form [name=term]')).to_have_value('spring')
            expect(page.locator('#period-form [name=academic_year]')).to_have_value('2026/27')
            page.locator('#period-form [name=academic_year]').fill('2027/28')
            page.locator('#period-form [name=term]').select_option('autumn')
            page.locator('#save-period').click()
            expect(page.locator('#period-dialog')).not_to_be_visible()
            page.wait_for_function("state.lessons.length === 0 && state.settings.academic_year==='2027/28'")
            second_id = requests.get(base + '/api/planner').json()['workspace']['active_period_id']
            page.locator('#add-button').click()
            page.locator('[name=subject]').fill('Новый учебный год')
            page.locator('#save-lesson').click()
            expect(page.locator('#lesson-dialog')).not_to_be_visible()
            page.wait_for_function('state.lessons.length === 1')
            page.locator('#period-select').select_option(first_id)
            page.wait_for_function('(id)=>state.workspace.active_period_id===id', arg=first_id)
            expect(page.locator('#term-label')).to_contain_text('2026/27')
            assert len(requests.get(base + '/api/planner').json()['lessons']) == 2
            page.locator('#new-period').click()
            page.locator('#period-form [name=academic_year]').fill('2027/28')
            page.locator('#period-form [name=term]').select_option('spring')
            page.locator('#period-form [name=mode]').select_option('copy')
            page.locator('#save-period').click()
            expect(page.locator('#period-dialog')).not_to_be_visible()
            page.wait_for_function("state.settings.academic_year==='2027/28' && state.lessons.length===2")
            page.locator('#period-select').select_option(second_id)
            page.wait_for_function('(id)=>state.workspace.active_period_id===id', arg=second_id)
            page.reload(wait_until='networkidle')
            expect(page.locator('#period-select')).to_have_value(second_id)
            assert [l['subject'] for l in requests.get(base + '/api/planner').json()['lessons']] == ['Новый учебный год']
            for width in (1440, 1024, 768, 390, 320):
                page.set_viewport_size({'width':width,'height':1000})
                inspected = page.evaluate(INSPECT)
                assert not inspected['overflow'] and not inspected['small'], (width, inspected)
                page.screenshot(path=str(out / f'{width}-workspace.png'), full_page=True)
                page.locator('#new-period').click()
                page.locator('#period-form [name=academic_year]').fill('2028/29')
                page.keyboard.press('Escape')
                expect(page.locator('#confirm-dialog')).to_be_visible()
                page.locator('#confirm-ok').click()
            assert not errors, errors
        finally:
            browser.close()
    print('PASS: save/restore immutable version; automatic pre-restore snapshot; next semester/year; empty/copy period; switch and reload isolation; guarded drafts; 5 widths. Artifacts:', out)


if __name__ == '__main__':
    main(check)
