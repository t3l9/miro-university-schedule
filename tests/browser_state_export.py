"""Out-of-order network, editor drafts and real-browser SVG geometry regressions."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import urlparse, parse_qs
import xml.etree.ElementTree as ET

import requests
from playwright.sync_api import sync_playwright, expect
from browser_support import launch_browser
from browser_design import main


def wait_routes(page,pending,count):
    deadline=time.monotonic()+10
    while len(pending)<count:
        assert time.monotonic()<deadline,'GET requests did not reach the test barrier'
        page.wait_for_timeout(10)


def check(base):
    out=Path(tempfile.mkdtemp(prefix='schedule-state-export-'))
    with sync_playwright() as p:
        browser=launch_browser(p)
        try:
            page=browser.new_page(viewport={'width':1440,'height':1000})
            errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
            page.goto(base,wait_until='networkidle')
            original=requests.get(base+'/api/planner',timeout=10).json()
            pending=[]
            page.route('**/api/planner',lambda route:pending.append(route))
            page.evaluate('()=>{window.race=[load(),load()]}')
            wait_routes(page,pending,2)
            def version(revision):
                data=deepcopy(original);data['revision']=revision;data['settings']['version']=str(revision)
                return data
            pending[0].fulfill(json=version(11))
            expect(page.locator('#term-label')).to_contain_text('Версия 11')
            pending[1].fulfill(json=version(10))
            page.evaluate('Promise.all(window.race)')
            assert page.evaluate('state.revision')==11
            pending.clear();page.evaluate('()=>{window.race=[load(),load()]}');wait_routes(page,pending,2)
            pending[1].fulfill(json=version(13))
            expect(page.locator('#term-label')).to_contain_text('Версия 13')
            pending[0].fulfill(json=version(12))
            page.evaluate('Promise.all(window.race)')
            assert page.evaluate('state.revision')==13
            page.unroute('**/api/planner');page.reload(wait_until='networkidle')
            # Publication metadata has its own generation, even for the same academic revision.
            pending.clear();page.route('**/api/planner',lambda route:pending.append(route))
            page.evaluate('()=>{window.late=load()}');wait_routes(page,pending,1)
            pub={'job_id':'new','status':'done','published_revision':original['revision'],'board_url':'https://cnvs.app/#new'}
            page.evaluate('(publication)=>acceptPublication(publication)',pub)
            old=deepcopy(original);old['publication']={**pub,'job_id':'old','board_url':'https://cnvs.app/#old'}
            pending[0].fulfill(json=old);page.evaluate('window.late')
            assert page.evaluate('state.publication.job_id')=='new'
            expect(page.locator('#save-state')).to_have_text('Опубликована текущая ревизия')
            assert 'Ручные изменения' in page.locator('#save-state').get_attribute('title')
            page.evaluate('(publication)=>acceptPublication({...publication,status:"error",error:"Повторная попытка не завершена"})',pub)
            expect(page.locator('#save-state')).to_have_text('Опубликована текущая ревизия')
            expect(page.locator('#board-link')).to_have_text('Последняя успешная публикация')
            expect(page.locator('#publication-error')).to_contain_text('Повторная попытка')
            page.unroute('**/api/planner');page.reload(wait_until='networkidle')
            # Empty time remains empty when shrinking and expanding the form.
            data=requests.get(base+'/api/planner',timeout=10).json()
            settings=data['settings'];settings['slot_times'][0]='09:00-10:30'
            assert requests.put(base+'/api/planner/settings',headers={'If-Match':requests.get(base+'/api/planner').headers['ETag']},json=settings,timeout=10).status_code==200
            page.reload(wait_until='networkidle');page.locator('#settings-button').click()
            page.locator('.settings-details').filter(has=page.locator('#slot-time-inputs')).locator('summary').click()
            page.locator('#slot-time-inputs input').first.fill('')
            page.locator('[name=slots_count]').fill('6');page.locator('[name=slots_count]').fill('7')
            expect(page.locator('#slot-time-inputs input').first).to_have_value('')
            page.locator('#save-settings').click();expect(page.locator('#settings-dialog')).not_to_be_visible()
            assert requests.get(base+'/api/planner',timeout=10).json()['settings']['slot_times'][0]==''
            # Escape and close share the same guard, with actual draft retention.
            expect(page.locator('#settings-button')).to_be_enabled();page.locator('#settings-button').click()
            title=page.locator('#settings-form [name=title]');title.fill('Несохранённые настройки')
            assert page.evaluate("()=>{const event=new Event('beforeunload',{cancelable:true});window.dispatchEvent(event);return event.defaultPrevented}")
            page.keyboard.press('Escape');expect(page.locator('#confirm-dialog')).to_be_visible()
            page.locator('#confirm-cancel').click();expect(title).to_have_value('Несохранённые настройки')
            page.locator('#close-settings').click();page.locator('#confirm-ok').click()
            expect(page.locator('#settings-dialog')).not_to_be_visible()
            page.locator('#settings-button').click();expect(title).not_to_have_value('Несохранённые настройки')
            # Saving freezes the draft and prevents Escape from dropping its outcome.
            title.fill('Сохранённые настройки')
            puts=[];page.route('**/api/planner/settings',lambda route:puts.append(route))
            page.locator('#save-settings').click();wait_routes(page,puts,1)
            expect(title).to_be_disabled();page.keyboard.press('Escape')
            expect(page.locator('#settings-dialog')).to_be_visible();expect(page.locator('#confirm-dialog')).not_to_be_visible()
            response=puts[0].fetch();puts[0].fulfill(response=response)
            expect(page.locator('#settings-dialog')).not_to_be_visible();page.unroute('**/api/planner/settings')
            expect(page.locator('#add-button')).to_be_enabled()
            # A background snapshot must not rebase an open form onto someone else's revision.
            page.locator('#add-button').click();page.locator('[name=subject]').fill('Мой черновик')
            old_revision=page.evaluate('ui.editors.lesson.revision')
            settings=requests.get(base+'/api/planner',timeout=10).json()['settings'];settings['version']='remote'
            assert requests.put(base+'/api/planner/settings',headers={'If-Match':requests.get(base+'/api/planner').headers['ETag']},json=settings,timeout=10).status_code==200
            page.evaluate('load()');expect(page.locator('[name=subject]')).to_have_value('Мой черновик')
            with page.expect_response(lambda r:r.request.method=='POST' and r.url.endswith('/api/planner/lessons')) as attempted:
                page.locator('#save-lesson').click()
            assert attempted.value.status==409
            assert attempted.value.request.headers['if-match']==str(old_revision)
            expect(page.locator('#lesson-dialog')).to_be_visible();expect(page.locator('[name=subject]')).to_have_value('Мой черновик')
            page.locator('#close-lesson').click();page.locator('#confirm-ok').click()
            # Settings retain their own baseline too.
            page.locator('#settings-button').click();title.fill('Локальные настройки')
            baseline=page.evaluate('ui.editors.settings.revision')
            settings=requests.get(base+'/api/planner',timeout=10).json()['settings'];settings['version']='remote-2'
            requests.put(base+'/api/planner/settings',headers={'If-Match':requests.get(base+'/api/planner').headers['ETag']},json=settings,timeout=10);page.evaluate('load()')
            with page.expect_response(lambda r:r.request.method=='PUT' and r.url.endswith('/api/planner/settings')) as attempted:
                page.locator('#save-settings').click()
            assert attempted.value.status==409 and attempted.value.request.headers['if-match']==str(baseline)
            expect(title).to_have_value('Локальные настройки')
            page.locator('#close-settings').click();page.locator('#confirm-ok').click()
            # All filters survive print and SVG download.
            settings=requests.get(base+'/api/planner',timeout=10).json()['settings']
            document={'schema_version':1,'settings':settings,'lessons':[
                {'subject':'Верный предмет','day':'Вторник','slot':1,'groups':['g1'],'weeks':[1],'notes':'маркер'},
                {'subject':'Исключённый предмет','day':'Вторник','slot':2,'groups':['g1'],'weeks':[1]},
                {'subject':'Другой курс','day':'Вторник','slot':1,'groups':['g5'],'weeks':[1],'notes':'маркер'}]}
            assert requests.post(base+'/api/planner/import',headers={'If-Match':requests.get(base+'/api/planner').headers['ETag']},json=document,timeout=10).status_code==200
            page.reload(wait_until='networkidle');page.locator('#course-filter').select_option('1 курс');page.locator('#group-filter').select_option('g1')
            page.locator('#week-filter').select_option('1');page.locator('#search-filter').fill('маркер')
            page.locator('#day-tabs [data-day="Вторник"]').click()
            svg_url=page.locator('#export-svg').get_attribute('href')
            params=parse_qs(urlparse(svg_url).query)
            assert params['course']==['1 курс'] and params['search']==['маркер']
            with page.expect_popup() as popup:
                page.locator('#print-button').click()
            printed=popup.value;printed.wait_for_load_state('networkidle')
            expect(printed.locator('#print-filters')).to_contain_text('Поиск: маркер')
            image_url=printed.locator('#sheet').get_attribute('src')
            for key in ('course','search','day','week','group'):
                assert parse_qs(urlparse(image_url).query)[key]==params[key]
            text=' '.join(ET.fromstring(requests.get(base+image_url,timeout=10).text).itertext())
            assert 'Верный предмет' in text and 'Исключённый предмет' not in text and 'Другой курс' not in text
            printed.close()
            # Measure actual SVG text boxes with browser fallback fonts, not estimates alone.
            document['settings']['title']='Ш'*200
            document['settings']['groups'][0]['name']='Ш'*80
            document['settings']['groups'][0]['course']='Ш'*80
            document['lessons']=[{'subject':'Ш'*300,'day':'Вторник','slot':1,'groups':['g1'],'weeks':[1,3,5,7,9,11,13,15],
                'teacher':'W'*200,'room':'А'*100,'notes':('Длинное примечание 中文 😀 '*60)[:1000],'subgroup':'8*','duration':2}]
            assert requests.post(base+'/api/planner/import',headers={'If-Match':requests.get(base+'/api/planner').headers['ETag']},json=document,timeout=10).status_code==200
            page.goto(base+'/api/planner/sheet.svg?group=g1&day=Вторник',wait_until='networkidle')
            geometry=page.evaluate("""() => {
                const svg=document.documentElement,w=svg.width.baseVal.value,h=svg.height.baseVal.value,bad=[];
                for(const node of document.querySelectorAll('text')) {
                    if(!node.textContent)continue;
                    const b=node.getBBox(),card=node.closest('[data-card]');
                    if(b.x < -1 || b.y < -1 || b.x+b.width > w+1 || b.y+b.height > h+1)bad.push({text:node.textContent,box:[b.x,b.y,b.width,b.height],w,h});
                    if(card) {const x=+card.dataset.x,y=+card.dataset.y,cw=+card.dataset.width,ch=+card.dataset.height;
                        if(b.x<x-1||b.y<y-1||b.x+b.width>x+cw+1||b.y+b.height>y+ch+1)bad.push({card:card.dataset.card,text:node.textContent});}
                }
                return {bad,w,h};
            }""")
            assert geometry['w']==432 and not geometry['bad'],geometry
            svg_source=page.content()
            preview=browser.new_page(viewport={'width':480,'height':1000})
            preview.set_content('<!doctype html><body style="margin:0;background:white">'+svg_source+'</body>')
            preview.screenshot(path=str(out/'single-group-top.png'))
            preview.evaluate('scrollTo(0,document.documentElement.scrollHeight)')
            preview.screenshot(path=str(out/'single-group-legend.png'))
            preview.close()
            assert not errors,errors
            (out/'results.json').write_text(json.dumps({'geometry':geometry,'js_errors':errors,'state_and_filters':'pass'},ensure_ascii=False,indent=2))
        finally:browser.close()
    print('PASS: response order; publication generation; independent form revisions; empty time; Escape/close; saving; all print/SVG filters; browser SVG bounds. Artifacts:',out)


if __name__=='__main__':main(check)
