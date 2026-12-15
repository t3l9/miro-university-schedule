"""Backdrop dismissal, draft protection, and non-overlapping search actions."""
from pathlib import Path
import tempfile
import requests
from playwright.sync_api import sync_playwright, expect
from browser_design import main, INSPECT
from browser_support import launch_browser


def check(base):
    initial = requests.get(base + '/api/planner')
    response = requests.post(base + '/api/planner/import',
        headers={'If-Match': initial.headers['ETag']}, json={
            'schema_version': 2, 'settings': initial.json()['settings'], 'lessons': [{
                'subject': 'Математический анализ', 'day': 'Понедельник', 'slot': 1,
                'groups': ['g1'], 'weeks': [1], 'room': 'А-207'}]})
    assert response.status_code == 200, response.text
    before = requests.get(base + '/api/planner/export').json()
    out = Path(tempfile.mkdtemp(prefix='schedule-dialogs-'))
    with sync_playwright() as p:
        browser = launch_browser(p)
        try:
            page = browser.new_page(viewport={'width': 1440, 'height': 900})
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.goto(base, wait_until='networkidle')
            for width in (1920, 1440, 1280, 1024, 800, 768, 601, 600, 390, 320):
                page.set_viewport_size({'width': width, 'height': 900})
                page.locator('#search-filter').fill('Длинное название предмета и преподавателя')
                search = page.locator('#search-filter').bounding_box()
                add = page.locator('#add-button').bounding_box()
                overlap_x = min(search['x'] + search['width'], add['x'] + add['width']) - max(search['x'], add['x'])
                overlap_y = min(search['y'] + search['height'], add['y'] + add['height']) - max(search['y'], add['y'])
                assert overlap_x <= 0 or overlap_y <= 0, (width, search, add)
                assert search['width'] >= 140, (width, search)
                assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), width
                if width in (1440, 390):
                    page.screenshot(path=str(out / f'{width}-search.png'), full_page=True)
            page.set_viewport_size({'width': 1440, 'height': 900})
            page.locator('#reset-filters').click()
            page.locator('#add-button').click()
            page.mouse.click(220, 300)
            expect(page.locator('#lesson-dialog')).not_to_be_visible()
            page.locator('#add-button').click()
            page.locator('[name=subject]').fill('Несохраненное занятие')
            page.mouse.click(220, 300)
            expect(page.locator('#confirm-dialog')).to_be_visible()
            # Backdrop of confirmation means cancel, never discard.
            page.mouse.click(20, 20)
            expect(page.locator('#confirm-dialog')).not_to_be_visible()
            expect(page.locator('#lesson-dialog')).to_be_visible()
            expect(page.locator('[name=subject]')).to_have_value('Несохраненное занятие')
            page.mouse.click(220, 300)
            page.locator('#confirm-ok').click()
            expect(page.locator('#lesson-dialog')).not_to_be_visible()
            page.locator('#settings-button').click()
            # Dragging from inside to the backdrop must not dismiss the dialog.
            box = page.locator('#settings-dialog .drawer-header').bounding_box()
            page.mouse.move(box['x'] + 20, box['y'] + 20)
            page.mouse.down()
            page.mouse.move(20, 20)
            page.mouse.up()
            expect(page.locator('#settings-dialog')).to_be_visible()
            page.mouse.click(20, 20)
            expect(page.locator('#settings-dialog')).not_to_be_visible()
            page.locator('[data-view=teachers]').click()
            page.locator('#database-add').click()
            page.locator('#catalog-teachers [data-resource=name]').fill('Черновик преподавателя')
            page.mouse.click(20, 20)
            expect(page.locator('#confirm-dialog')).to_be_visible()
            page.locator('#confirm-ok').click()
            expect(page.locator('#settings-dialog')).not_to_be_visible()
            page.locator('[data-view=schedule]').click()
            page.locator('#table-zoom').select_option('100')
            page.locator('[data-lesson]').first.click()
            for width in (1440, 390, 320):
                page.set_viewport_size({'width': width, 'height': 900})
                for name in ('delete-lesson', 'save-lesson'):
                    button = page.locator('#' + name)
                    expect(button).to_be_in_viewport()
                    assert button.evaluate('(n)=>getComputedStyle(n).borderTopStyle') == 'solid'
                delete, save = [page.locator('#'+name).bounding_box() for name in ('delete-lesson', 'save-lesson')]
                assert abs(delete['y']+delete['height']/2-save['y']-save['height']/2)<1
                expect(page.locator('#duplicate-lesson, #add-at-time')).to_have_count(0)
                inspection = page.evaluate(INSPECT)
                assert not inspection['small'] and not inspection['overflow'], inspection
                page.screenshot(path=str(out / f'{width}-footer.png'), full_page=True)
            page.set_viewport_size({'width': 1440, 'height': 900})
            page.mouse.click(220, 300)
            expect(page.locator('#lesson-dialog')).not_to_be_visible()
            assert requests.get(base + '/api/planner/export').json() == before
            assert not errors, errors
        finally:
            browser.close()
    print('PASS: outside click; clean/dirty lesson, settings, catalog; confirmation cancel; inside-to-outside drag; search separation at 10 widths; footer buttons at 3 widths; data unchanged. Artifacts:', out)


if __name__ == '__main__':
    main(check)
