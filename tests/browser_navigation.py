"""Sidebar workflows and regressions reported in the four UI screenshots."""
from pathlib import Path
import tempfile
import requests
from playwright.sync_api import sync_playwright, expect
from browser_design import main, INSPECT
from browser_support import launch_browser


def check(base):
    initial = requests.get(base + '/api/planner')
    document = {'schema_version': 2, 'settings': initial.json()['settings'], 'lessons': [
        {'subject': 'Математический анализ', 'day': 'Понедельник', 'slot': 1,
         'groups': ['g1'], 'weeks': [1], 'room': 'А-207'},
        {'subject': 'Информатика', 'day': 'Понедельник', 'slot': 1,
         'groups': ['g1'], 'weeks': [2], 'room': 'А-1'},
        {'subject': 'Одиночное занятие', 'day': 'Понедельник', 'slot': 1,
         'groups': ['g2'], 'weeks': [1], 'room': 'А-2'},
    ]}
    response = requests.post(base + '/api/planner/import', json=document,
                             headers={'If-Match': initial.headers['ETag']})
    assert response.status_code == 200, response.text
    before = requests.get(base + '/api/planner/export').json()
    out = Path(tempfile.mkdtemp(prefix='schedule-sidebar-'))
    with sync_playwright() as p:
        browser = launch_browser(p)
        try:
            page = browser.new_page(viewport={'width': 1440, 'height': 900})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(base, wait_until='networkidle')
            expect(page.locator('.app-header #settings-button')).to_have_count(0)
            expect(page.locator('.sidebar #settings-button')).to_be_visible()
            expect(page.locator('.export-menu')).to_have_count(0)
            expect(page.locator('#print-button')).to_be_visible()
            expect(page.locator('.file-tools, #export-svg, #import-button')).to_have_count(0)
            expect(page.locator('.search-control #add-button')).to_be_visible()
            page.locator('#table-zoom').select_option('100')
            occupied = page.locator('[data-lesson]').first.locator('..')
            plus = occupied.locator('.cell-add')
            page.mouse.move(220, 100)
            expect(plus).not_to_be_visible()
            before_height=occupied.bounding_box()['height']
            occupied.hover()
            expect(plus).to_be_visible()
            assert occupied.bounding_box()['height']>=before_height+40
            card_box, plus_box = page.locator('[data-lesson]').first.bounding_box(), plus.bounding_box()
            assert card_box['y'] + card_box['height'] <= plus_box['y'] + 1
            single = page.locator('[data-drop-group=g2][data-drop-slot="1"]').first
            assert abs(single.locator('[data-lesson]').bounding_box()['y'] - single.bounding_box()['y']) < 2
            expect(page.locator('#publish-button')).to_have_text('Опубликовать на доску')
            assert 'Помощник Веги' in page.title()
            expect(page.locator('[data-view=schedule]')).to_have_text('Расписание')
            plus.click()
            expect(page.locator('#lesson-heading')).to_have_text('Новое занятие')
            expect(page.locator('[name=slot]')).to_have_value('1')
            expect(page.locator('#group-checks input[value=g1]')).to_be_checked()
            page.locator('#close-lesson').click()
            page.locator('[data-view=lessons]').click()
            expect(page.locator('#workspace')).not_to_be_visible()
            expect(page.locator('.database-row')).to_have_count(3)
            page.locator('#database-search').fill('Математический')
            expect(page.locator('.database-row')).to_have_count(1)
            page.screenshot(path=str(out / 'lessons.png'), full_page=True)
            page.locator('.database-row').click()
            for width in (1440, 390, 320):
                page.set_viewport_size({'width': width, 'height': 900})
                teacher = page.locator('[name=teacher]')
                room = page.locator('[name=room]')
                teacher.scroll_into_view_if_needed()
                t, r = teacher.bounding_box(), room.bounding_box()
                assert abs(t['y'] - r['y']) < 1 and abs(t['height'] - r['height']) < 1, (width, t, r)
                inspection = page.evaluate(INSPECT)
                assert not inspection['small'] and not inspection['overflow'], inspection
                page.screenshot(path=str(out / f'{width}-aligned-fields.png'), full_page=True)
            page.set_viewport_size({'width': 1440, 'height': 900})
            page.locator('#close-lesson').click()
            for view in ('teachers', 'rooms'):
                page.locator(f'[data-view={view}]').click()
                expect(page.locator('.database-empty')).to_be_visible()
                page.locator('#database-add').click()
                expect(page.locator(f'#catalog-{view}')).to_be_visible()
                expect(page.locator('#settings-form [name=title]')).not_to_be_visible()
                page.locator(f'#catalog-{view} [data-resource=name]').fill('Несохранённая запись')
                page.keyboard.press('Escape')
                expect(page.locator('#confirm-dialog')).to_be_visible()
                page.locator('#confirm-ok').click()
            page.locator('[data-view=schedule]').click()
            expect(page.locator('#schedule-table')).to_be_visible()
            assert requests.get(base + '/api/planner/export').json() == before
            assert not errors, errors
        finally:
            browser.close()
    print('PASS: sidebar views; searchable lessons; aligned optional inputs at 3 widths; hover add below lessons; single lesson at top; file toolbar removed; service naming; catalog draft guards; data unchanged. Artifacts:', out)


if __name__ == '__main__':
    main(check)
