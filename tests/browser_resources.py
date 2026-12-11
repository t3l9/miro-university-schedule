"""Catalog editing, stable selections, uncertainty, and mobile controls on isolated data."""
import os
from pathlib import Path
import requests
from playwright.sync_api import sync_playwright,expect
from browser_support import launch_browser
from browser_design import main,INSPECT


def check(base):
    with sync_playwright() as p:
        browser=launch_browser(p)
        page=browser.new_page(viewport={'width':1440,'height':1000})
        errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        try:
            page.goto(base,wait_until='networkidle')
            page.locator('#table-zoom').select_option('100')
            page.locator('[data-view=teachers]').click()
            page.locator('#database-add').click()
            teachers=page.locator('#catalog-teachers')
            page.locator('#add-teachers').evaluate('(n)=>n.closest("details").open=true')
            first=teachers.locator('.resource-row').nth(0)
            first.locator('[data-resource=name]').fill('Иванов')
            first.locator('[data-resource=description]').fill('Математика')
            first.locator('[data-resource=aliases]').fill('Иванов И.И.')
            page.locator('#add-teachers').click()
            second=teachers.locator('.resource-row').nth(1)
            second.locator('[data-resource=name]').fill('Иванов')
            second.locator('[data-resource=description]').fill('Физика')
            page.locator('#save-settings').click()
            expect(page.locator('#settings-dialog')).not_to_be_visible()
            page.locator('[data-view=rooms]').click()
            page.locator('#database-add').click()
            room=page.locator('#catalog-rooms .resource-row')
            room.locator('[data-resource=name]').fill('А-311')
            room.locator('[data-resource=aliases]').fill('311 / А')
            expect(page.locator('#settings-form')).to_have_attribute('data-state','editing')
            page.locator('#save-settings').click()
            expect(page.locator('#settings-dialog')).not_to_be_visible()
            expect(page.locator('#save-state')).to_have_text('Черновик сохранён')
            page.locator('[data-view=schedule]').click()
            page.locator('#add-button').click()
            page.locator('[name=subject]').fill('Алгебра')
            page.locator('[name=teacher]').fill('Иванов')
            expect(page.locator('#resource-links')).not_to_have_attribute('open','')
            page.locator('#resource-links summary').click()
            expect(page.locator('#teacher-status')).to_contain_text('нескольких записей')
            option=page.locator('[name=teacher_id] option').filter(has_text='Математика').get_attribute('value')
            page.locator('[name=teacher_id]').select_option(option)
            expect(page.locator('[name=teacher]')).to_have_value('Иванов')
            expect(page.locator('#teacher-status')).to_contain_text('Выбрана запись')
            page.locator('[name=room]').fill('311 / А')
            expect(page.locator('#room-status')).to_contain_text('Есть совпадение')
            room_id=page.locator('[name=room_id] option').filter(has_text='А-311').get_attribute('value')
            page.locator('[name=room_id]').select_option(room_id)
            page.locator('#save-lesson').click()
            page.wait_for_function("state.lessons.length === 1")
            state=requests.get(base+'/api/planner').json();lesson=state['lessons'][0]
            assert lesson['teacher_id']==option and lesson['room_id']
            assert state['resource_checks'][lesson['id']]['teacher']['status']=='verified'
            page.locator('[data-lesson]').first.click()
            page.locator('[name=room]').fill('Неизвестный корпус')
            expect(page.locator('[name=room_id]')).to_have_value('')
            expect(page.locator('#room-status')).to_contain_text('не проверяется')
            page.locator('#save-lesson').click()
            expect(page.locator('#lesson-dialog')).not_to_be_visible()
            expect(page.locator('.resource-warning')).to_have_count(0)
            updated=requests.get(base+'/api/planner').json()['lessons'][0]
            assert updated['teacher_id']==option and updated['room_id'] is None
            for width in (390,320):
                page.set_viewport_size({'width':width,'height':844})
                page.locator('[data-lesson]').first.click()
                page.locator('[name=teacher_id]').scroll_into_view_if_needed()
                inspected=page.evaluate(INSPECT)
                assert not inspected['small'],inspected
                assert not inspected['sizes'] and not inspected['overflow'],inspected
                page.locator('#close-lesson').click()
            assert not errors,errors
            print('PASS: catalogs; homonyms; alias binding; IDs preserved on unrelated edits; unknown status; mobile controls')
        finally:browser.close()


if __name__=='__main__':main(check)
