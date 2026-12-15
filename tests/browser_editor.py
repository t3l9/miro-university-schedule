"""Full editor scenario on isolated storage and an ephemeral local port."""
from pathlib import Path
import sys
import tempfile
import json
import requests
from playwright.sync_api import sync_playwright, expect
from browser_support import launch_browser

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.planner import preset

def preset_with_resources():
    settings=preset()
    settings['resources']={'teachers':[{'id':'ivanov','name':'Иванов И.И.','aliases':[]}],'rooms':[]}
    return settings

def check_editor(base):
    response = requests.post(base + '/api/planner/import', headers={'If-Match':requests.get(base+'/api/planner').headers['ETag']}, json={'schema_version':1,'settings':preset_with_resources(),'lessons':[]})
    assert response.status_code == 200, response.text
    with sync_playwright() as p:
        browser=launch_browser(p)
        context = browser.new_context(viewport={'width':1512,'height':1050}, accept_downloads=True)
        page = context.new_page()
        errors=[]
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto(base, wait_until='networkidle')
        page.locator('#table-zoom').select_option('100')
        page.wait_for_function("state.settings.groups.length === 17")
        page.wait_for_function("state.lessons.length === 0")
        page.screenshot(path='/tmp/semester-editor-empty.png', full_page=True)
        page.locator('[data-add][data-day="Понедельник"][data-group="g1"][data-slot="1"]').click()
        expect(page.locator('#lesson-dialog')).to_be_visible()
        page.locator('[name=subject]').fill('Математический анализ')
        page.locator('[name=teacher]').fill('Иванов И.И.')
        page.locator('#resource-links summary').click()
        page.locator('[name=teacher_id]').select_option('ivanov')
        page.locator('[name=room]').fill('А-311')
        page.locator('[data-weeks=odd]').click()
        page.locator('#group-checks input[value=g2]').check()
        page.locator('#save-lesson').click()
        expect(page.locator('#lesson-dialog')).not_to_be_visible()
        page.wait_for_function("state.lessons.length === 1")
        expect(page.locator('.lesson-card')).to_have_count(2)
        page.screenshot(path='/tmp/semester-editor-filled.png',full_page=True)
        page.locator('#add-button').click()
        page.locator('[name=subject]').fill('Математический анализ')
        page.locator('[name=teacher]').fill('Иванов И.И.')
        page.locator('#resource-links summary').click()
        page.locator('[name=teacher_id]').select_option('ivanov')
        page.locator('[name=room]').fill('А-311')
        page.locator('[data-weeks=odd]').click()
        page.locator('#group-checks input[value=g2]').check()
        page.locator('[name=day]').select_option('Вторник')
        page.locator('#save-lesson').click()
        page.wait_for_function("state.lessons.length === 2")
        page.locator('#day-tabs [data-day="Вторник"]').click()
        source=page.locator('.lesson-card').first
        target=page.locator('[data-drop-day="Вторник"][data-drop-slot="2"][data-drop-group=g1]')
        with page.expect_response(lambda r:r.request.method=='PUT' and '/api/planner/lessons/' in r.url) as transfer:
            source.drag_to(target)
        assert transfer.value.status==200
        expect(target.locator('.lesson-card')).to_have_count(1)
        # Проверяем конфликт преподавателя в другой группе.
        page.locator('[data-add][data-group=g3][data-slot="2"]').click()
        page.locator('[name=subject]').fill('Другая дисциплина')
        page.locator('[name=teacher]').fill('Иванов И.И.')
        page.locator('#resource-links summary').click()
        page.locator('[name=teacher_id]').select_option('ivanov')
        page.locator('#save-lesson').click()
        expect(page.locator('#lesson-error')).to_contain_text('Преподаватель')
        page.screenshot(path='/tmp/semester-editor-conflict.png',full_page=True)
        page.locator('#close-lesson').click()
        page.locator('#confirm-ok').click()
        expect(page.locator('#lesson-dialog')).not_to_be_visible()
        page.locator('.lesson-card').first.click()
        page.locator('#delete-lesson').click()
        page.locator('#confirm-ok').click()
        page.wait_for_function("state.lessons.length === 1")
        page.locator('#day-tabs [data-day="Понедельник"]').click()
        page.locator('#group-filter').select_option('g1')
        expect(page.locator('.group-row th')).to_have_count(3)
        page.locator('#reset-filters').click()
        page.locator('#settings-button').click()
        page.locator('#settings-form [name=version]').fill('2')
        page.locator('#save-settings').click()
        expect(page.locator('#settings-dialog')).not_to_be_visible()
        expect(page.locator('#term-label')).to_contain_text('Версия 2')
        expect(page.locator('.file-tools')).to_have_count(0)
        with context.expect_page() as printed:
            page.locator('#print-button').click()
        print_page=printed.value
        print_page.wait_for_load_state('networkidle')
        expect(print_page.locator('#print')).to_be_enabled()
        assert print_page.locator('#sheet').evaluate('(img)=>img.naturalWidth')>0
        print_page.close()
        # Не публикуем тестовые занятия во внешний сервис; проверяем UI прогресса отдельно.
        job={'job_id':'browser-publication','status':'running','completed':0,'total':6,'board_url':'https://cnvs.app/#test','published_revision':0}
        page.route('**/api/planner/publish', lambda route:route.fulfill(status=202,json=job))
        page.route('**/api/planner/publication', lambda route:route.fulfill(json={**job,'status':'done','completed':6,'access_key':'k9x2m4p7'}))
        page.locator('#publish-button').click()
        expect(page.locator('#publish-dialog')).to_be_visible()
        expect(page.locator('#publish-url')).to_have_value('https://cnvs.app/#test')
        expect(page.locator('#publish-key')).to_have_value('k9x2m4p7')
        page.locator('#done-publish').click()
        expect(page.locator('#publish-dialog')).not_to_be_visible()
        expect(page.locator('#board-link')).to_be_visible()
        expect(page.locator('#publish-button')).to_be_enabled()
        page.set_viewport_size({'width':390,'height':844})
        page.screenshot(path='/tmp/semester-editor-mobile.png',full_page=True)
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        expect(page.locator('#settings-button')).to_be_visible()
        page.locator('#add-button').click()
        page.screenshot(path='/tmp/semester-editor-mobile-form.png',full_page=True)
        expect(page.locator('#save-lesson')).to_be_in_viewport()
        assert not errors, errors
        browser.close()
    print('PASS: create / shared groups / drag / conflict / delete / settings / filters / print / publication UI / mobile')

if __name__=='__main__':
    from browser_design import main
    main(check_editor)
