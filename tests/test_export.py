from copy import deepcopy
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from planner_client import PlannerClient as TestClient
from app import planner, planner_render
from app.api import app
from app.svg_text import wrap, measure, line_metrics

NS = {'s':'http://www.w3.org/2000/svg'}


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        file_patch = patch.object(planner,'FILE',Path(self.tmp.name)/'state.json')
        file_patch.start(); self.addCleanup(file_patch.stop)
        self.client = TestClient(app)

    def lesson(self,**changes):
        return {'subject':'Алгебра','day':'Понедельник','slot':1,'groups':['g1'],
                'weeks':[1,3,5],**changes}

    def create(self,**changes):
        response = self.client.post('/api/planner/lessons',json=self.lesson(**changes))
        self.assertEqual(response.status_code,201,response.text)
        return response.json()['lesson']

    def test_illegal_xml_characters_rejected_in_all_lesson_text_fields(self):
        before = planner.load()
        for field in ('subject','teacher','room','notes'):
            for char in ('\x00','\x01','\x0b','\x1f','\ufffe','\uffff'):
                with self.subTest(field=field,char=repr(char)):
                    response = self.client.post('/api/planner/lessons',json=self.lesson(**{field:'Текст'+char+'текст'}))
                    self.assertEqual(response.status_code,422,response.text)
                    self.assertEqual(planner.load(),before)

    def test_settings_and_import_reject_incompatible_strings_atomically(self):
        before = planner.load()
        for key in ('title','academic_year','version'):
            settings = {**before['settings'],key:'Текст\x01'}
            self.assertEqual(self.client.put('/api/planner/settings',json=settings).status_code,422)
        settings = deepcopy(before['settings'])
        settings['groups'][0]['name']='Группа\x02'
        self.assertEqual(self.client.put('/api/planner/settings',json=settings).status_code,422)
        settings['groups'][0]['name']='Группа'
        settings['groups'][0]['course']='Курс\x03'
        self.assertEqual(self.client.put('/api/planner/settings',json=settings).status_code,422)
        document = {'schema_version':1,'settings':before['settings'],'lessons':[self.lesson(notes='Примечание\x01')]}
        self.assertEqual(self.client.post('/api/planner/import',json=document).status_code,422)
        self.assertEqual(planner.load(),before)
        # JSON-escaped isolated surrogates must not reach persistence either.
        document['lessons'][0]['notes']='\ud800'
        response=self.client.post('/api/planner/import',content=json.dumps(document))
        self.assertGreaterEqual(response.status_code,400)
        self.assertEqual(planner.load(),before)

    def test_permitted_unicode_and_legacy_snapshot_make_valid_xml(self):
        self.create(subject='Текст <>& «цитаты» 中文 😀',notes='Строка 1\nСтрока 2\tи CR\rконец')
        response=self.client.get('/api/planner/sheet.svg?group=g1')
        self.assertEqual(response.status_code,200)
        ET.fromstring(response.text)
        state=planner.load()
        next(iter(state['lessons'].values()))['subject']='Старый\x01снимок'
        root=ET.fromstring(planner_render.sheet(state,group='g1'))
        self.assertIn('Старый\ufffdснимок',' '.join(root.itertext()))
        self.assertIn('\x01',next(iter(state['lessons'].values()))['subject'])  # no source mutation

    def test_single_group_all_elements_fit_sheet(self):
        self.create(subject='Ш'*300,teacher='W'*200,room='А'*100,notes=('Примечание 😀 '*100)[:1000])
        root=ET.fromstring(self.client.get('/api/planner/sheet.svg?group=g1&day=Понедельник').text)
        width,height=float(root.attrib['width']),float(root.attrib['height'])
        self.assertEqual(width,352)
        for text in root.findall('.//s:text',NS):
            x,y=float(text.attrib['x']),float(text.attrib['y'])
            length=float(text.attrib.get('textLength',0))
            self.assertGreaterEqual(x,0)
            if text.attrib.get('text-anchor')=='middle':x-=length/2
            self.assertGreaterEqual(x,0)
            self.assertLessEqual(x+length,width)
            self.assertLessEqual(y,height)
        for rect in root.findall('.//s:rect',NS):
            if rect.attrib.get('width')=='100%':continue
            self.assertLessEqual(float(rect.attrib['x'])+float(rect.attrib['width']),width)
            self.assertLessEqual(float(rect.attrib['y'])+float(rect.attrib['height']),height)
        self.assertIn('Ведут другие кафедры',' '.join(root.itertext()))

    def test_wrapping_uses_font_metrics_without_truncating_long_words(self):
        wide='Ш'*90
        narrow='i'*90
        self.assertGreater(len(wrap(wide,200,16)),len(wrap(narrow,200,16)))
        for value in (wide,narrow,'😀'*80,'А\u0301'*80):
            lines=wrap(value,200,16)
            self.assertEqual(''.join(lines),value)
            self.assertTrue(all(measure(line,16)<=200 for line in lines))
        baseline,height=line_metrics('А'+'\u0301'*30,16)
        self.assertGreaterEqual(baseline,16)
        self.assertGreaterEqual(height,24)

    def test_export_applies_course_search_day_week_and_group_together(self):
        self.create(subject='Верный предмет',notes='маркер')
        self.create(subject='Исключенный предмет',slot=2)
        self.create(subject='Другой курс',groups=['g5'],notes='маркер')
        response=self.client.get('/api/planner/sheet.svg',params={'day':'Понедельник','week':1,
            'group':'g1','course':'1 курс','search':'маркер'})
        self.assertEqual(response.status_code,200,response.text)
        text=' '.join(ET.fromstring(response.text).itertext())
        self.assertIn('Верный предмет',text)
        self.assertNotIn('Исключенный предмет',text)
        self.assertNotIn('Другой курс',text)
        self.assertNotIn('КМБО-21-25',text)
        self.assertIn('Поиск: маркер',text)
        self.assertEqual(self.client.get('/api/planner/sheet.svg',params={'group':'g1','course':'2 курс'}).status_code,400)
