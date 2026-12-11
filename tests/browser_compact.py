"""Dense mock semester compared with the PDF's visible structure, on isolated data."""
from pathlib import Path
import requests
from playwright.sync_api import sync_playwright,expect
from browser_design import main,INSPECT
from browser_support import launch_browser
from compact_fixture import document

ROOT=Path(__file__).resolve().parents[1]


def check(base):
    response=requests.get(base+'/api/planner')
    result=requests.post(base+'/api/planner/import',json=document(),headers={'If-Match':response.headers['ETag']},timeout=30)
    assert result.status_code==200,result.text
    state=result.json();nir=state['lessons'][0]['id'];special=state['lessons'][1]['id']
    out=ROOT/'artifacts/visual';out.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as p:
        browser=launch_browser(p)
        try:
            page=browser.new_page(viewport={'width':1512,'height':1100});errors=[]
            page.on('pageerror',lambda error:errors.append(str(error)))
            page.goto(base,wait_until='networkidle');page.evaluate('document.fonts.ready')
            expect(page.locator('#table-zoom')).to_have_value('fit')
            expect(page.locator('#day-tabs [data-day=""]')).to_have_attribute('aria-pressed','true')
            expect(page.locator('#schedule-table tbody .day')).to_have_count(12)
            expect(page.locator('#schedule-table .cell button')).to_have_count(0)
            expect(page.locator('#overview-edit')).to_be_visible()
            assert page.locator('#schedule-table caption').evaluate('(n)=>getComputedStyle(n).backgroundColor')=='rgb(0, 0, 0)'
            for id,duration in [(nir,'4'),(special,'5')]:
                expect(page.locator(f'[data-lesson="{id}"]').first.locator('..')).to_have_attribute('rowspan',duration)
            assert page.locator(f'[data-lesson="{special}"]').first.evaluate('(n)=>getComputedStyle(n).backgroundColor')=='rgb(255, 255, 255)'
            geometry=page.evaluate('''() => {const t=document.querySelector('#schedule-table').getBoundingClientRect(),p=document.querySelector('#table-scroll');return {w:t.width,h:t.height,pw:p.clientWidth,ph:p.clientHeight}}''')
            assert geometry['w']<=geometry['pw']+1 and geometry['h']<=geometry['ph']+1,geometry
            page.screenshot(path=str(out/'compact-overview.png'),full_page=True)
            page.locator('#workspace').screenshot(path=str(out/'compact-sheet.png'))
            printed=browser.new_page(viewport={'width':1512,'height':1000})
            printed.goto(base+'/print',wait_until='networkidle')
            expect(printed.locator('#print')).to_be_enabled()
            printed.pdf(path=str(out/'compact-sample.pdf'),format='A3',landscape=True,print_background=True,prefer_css_page_size=True)
            printed.close()
            page.locator('#overview-edit').click();expect(page.locator('#table-zoom')).to_have_value('100')
            page.locator('#day-tabs [data-day="Понедельник"]').click()
            page.locator('#course-filter').select_option('1 курс')
            assert not page.evaluate(INSPECT)['small']
            card=page.locator('button.lesson-card').first;identity=card.get_attribute('data-lesson')
            original=next(lesson for lesson in state['lessons'] if lesson['id']==identity)
            card.click();expect(page.locator('[name=subject]')).to_have_value(original['subject'])
            page.locator('#close-lesson').click()
            page.screenshot(path=str(out/'compact-editing.png'),full_page=True)
            # Publication status must not claim the old layout already matches the new sheet.
            page.evaluate('(rev)=>acceptPublication({status:"done",board_url:"https://cnvs.app/#old",published_revision:rev})',state['revision'])
            expect(page.locator('#save-state')).to_have_text('Новое оформление ещё не опубликовано')
            page.evaluate('acceptPublication({...state.publication,published_layout:state.notation.version})')
            expect(page.locator('#save-state')).to_have_text('Опубликована текущая ревизия')
            assert requests.get(base+'/api/planner').json()['lessons']==state['lessons']
            assert not errors,errors
            print('PASS: compact full-week overview; PDF colors/room columns; merged blocks; accessible editing; full values; layout-aware publication status; screenshots:',out)
        finally:browser.close()


if __name__=='__main__':main(check)
