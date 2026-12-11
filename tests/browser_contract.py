"""Real-browser regression: changing the room preserves every other lesson field.

Uses the isolated server/storage and external-I/O guard from browser_design.
Run: .venv/bin/python tests/browser_contract.py
"""
import os
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright, expect
from browser_support import launch_browser

from browser_design import main


def check_contract(base):
    initial = requests.get(base + '/api/planner', timeout=10).json()
    with sync_playwright() as p:
        browser = launch_browser(p)
        try:
            page = browser.new_page(viewport={'width':1440,'height':900})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            for subgroup in initial['choices']['subgroup']:
                document = {'schema_version':1,'settings':initial['settings'],'lessons':[{
                    'subject':'Математический анализ', 'day':'Понедельник', 'slot':2,
                    'duration':2, 'groups':['g1','g2'], 'weeks':[1,3,7,15],
                    'subgroup':subgroup, 'lesson_type':'лабораторная', 'department':'vega',
                    'teacher':'Иванов И.И.', 'room':'А-311', 'format':'гибрид',
                    'changed':True, 'notes':'Кампус «Вега»; исключения <нет> 😀',
                }]}
                imported = requests.post(base + '/api/planner/import', headers={'If-Match':requests.get(base+'/api/planner').headers['ETag']}, json=document, timeout=10)
                assert imported.status_code == 200, imported.text
                before = imported.json()['lessons'][0]
                page.goto(base, wait_until='load')
                page.wait_for_function('typeof state!=="undefined" && state && state.lessons.length===1')
                page.locator('#table-zoom').select_option('100')
                page.locator('.lesson-card').first.click()
                expect(page.locator('[name=subgroup]')).to_have_value(subgroup)
                for name, values in initial['choices'].items():
                    assert page.locator(f'[name={name}] option').evaluate_all('(nodes)=>nodes.map(n=>n.value)') == values, name
                page.locator('[name=room]').fill('Б-405')
                page.locator('#save-lesson').click()
                expect(page.locator('#lesson-dialog')).not_to_be_visible()
                after = requests.get(base + '/api/planner', timeout=10).json()['lessons'][0]
                assert after == {**before, 'room':'Б-405'}, (subgroup, before, after)
            # Even a missing option must not silently turn a stored subgroup into ''.
            page.route('**/api/planner', lambda route: route.fulfill(json={
                **requests.get(base + '/api/planner', timeout=10).json(),
                'choices':{**initial['choices'], 'subgroup':['','1','2']},
            }))
            page.reload(wait_until='networkidle')
            page.locator('#table-zoom').select_option('100')
            page.locator('.lesson-card').first.click()
            expect(page.locator('[name=subgroup]')).to_have_value('8*')
            page.locator('[name=room]').fill('В-601')
            page.locator('#save-lesson').click()
            expect(page.locator('#lesson-dialog')).not_to_be_visible()
            after = requests.get(base + '/api/planner', timeout=10).json()['lessons'][0]
            assert after == {**before, 'room':'В-601'}
            assert not errors, errors
        finally:
            browser.close()
    print('PASS: all 17 subgroups, API/UI choices, imported values, room-only edits, missing-option fallback; every other field preserved')


if __name__ == '__main__':
    main(check_contract)
