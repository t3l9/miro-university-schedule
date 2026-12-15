from copy import deepcopy
import json
from itertools import islice, product
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from planner_client import PlannerClient as TestClient
from app.api import app
from app import planner, planner_render


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file_patch = patch.object(planner, 'FILE', Path(self.tmp.name) / 'planner.json')
        self.file_patch.start()
        self.addCleanup(self.file_patch.stop)
        initial=planner._empty()
        initial['settings']['resources']={'teachers':[{'id':'ivanov','name':'Иванов И.И.','description':'','aliases':[]}],
            'rooms':[{'id':'a311','name':'А-311','description':'','aliases':[],'virtual':False}]}
        planner.FILE.write_text(json.dumps(initial,ensure_ascii=False))
        self.client = TestClient(app)

    def lesson(self, **kw):
        payload = dict(subject='Математический анализ', day='Понедельник', slot=1,
                       groups=['g1'], weeks=list(range(1,17)), teacher='Иванов И.И.', room='А-311')
        payload.update(kw)
        if payload['teacher']=='Иванов И.И.':payload.setdefault('teacher_id','ivanov')
        if payload['room']=='А-311':payload.setdefault('room_id','a311')
        return payload

    def create(self, **kw):
        result = self.client.post('/api/planner/lessons', json=self.lesson(**kw))
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()['lesson']

    def test_preset_empty_from_pdf_and_editor_served(self):
        state = self.client.get('/api/planner').json()
        self.assertEqual(len(state['settings']['groups']), 17)
        self.assertEqual(state['settings']['groups'][-1]['name'], 'КММО-12-25')
        self.assertEqual(state['lessons'], [])
        self.assertEqual(len(state['days']), 6)
        self.assertEqual(self.client.get('/').status_code, 200)
        self.assertEqual(self.client.get('/static/planner.js').status_code, 200)

    def test_check_operation_is_read_only_and_validates_references(self):
        lesson = self.create()
        before = planner.load()
        result = self.client.post('/api/planner/check',json=self.lesson())
        self.assertEqual(result.status_code,200,result.text)
        self.assertTrue(result.json()['conflicts'])
        own = self.client.post('/api/planner/check?exclude_id='+lesson['id'],json=self.lesson())
        self.assertEqual(own.json()['conflicts'],[])
        invalid = self.client.post('/api/planner/check',json=self.lesson(groups=['unknown']))
        self.assertEqual(invalid.status_code,400)
        self.assertEqual(planner.load(),before)

    def test_common_lecture_one_record_and_multiple_slots(self):
        a = self.create(groups=['g1','g2','g3'], duration=2)
        self.assertEqual(a['duration'], 2)
        self.assertEqual(len(planner.load()['lessons']), 1)
        result = self.client.post('/api/planner/lessons', json=self.lesson(groups=['g3'], slot=2, teacher='', room=''))
        self.assertEqual(result.status_code, 409)
        self.assertIn('Группа', result.json()['conflicts'][0]['reasons'][0])

    def test_subgroups_parity_and_independent_partitions(self):
        self.create(subgroup='1', weeks=list(range(1,17,2)))
        self.create(subgroup='2', weeks=list(range(1,17,2)), teacher='Петров', room='А-312')
        self.create(slot=2, subgroup='1', weeks=list(range(1,17,2)))
        self.create(slot=2, subgroup='1', weeks=list(range(2,17,2)))
        result = self.client.post('/api/planner/lessons', json=self.lesson(subgroup='2*', teacher='',room=''))
        self.assertEqual(result.status_code, 409)

    def test_teacher_room_conflicts_across_groups_and_weeks(self):
        self.create(weeks=[1,4,8], duration=2)
        result = self.client.post('/api/planner/lessons', json=self.lesson(groups=['g2'], slot=2, weeks=[4], room='Другой'))
        self.assertEqual(result.status_code, 409)
        self.assertIn('Преподаватель', result.json()['conflicts'][0]['reasons'][0])
        result = self.client.post('/api/planner/lessons', json=self.lesson(groups=['g2'], slot=2, weeks=[8], teacher='Другой'))
        self.assertEqual(result.status_code, 409)
        self.assertIn('Аудитория', result.json()['conflicts'][0]['reasons'][0])
        self.create(groups=['g2'], slot=2, weeks=[2])

    def test_online_room_is_not_a_physical_conflict(self):
        self.create(room='Zoom', teacher='', format='дистанционно')
        self.create(groups=['g2'], room='Zoom', teacher='', format='дистанционно')

    def test_revision_lock_and_atomic_rejected_change(self):
        a = self.create()
        before = planner.load()
        result = self.client.put('/api/planner/lessons/'+a['id'], json=self.lesson(subject='Новая'), headers={'If-Match':'0'})
        self.assertEqual(result.status_code, 409)
        self.assertEqual(planner.load(), before)
        result = self.client.put('/api/planner/lessons/'+a['id'], json=self.lesson(subject='Новая'), headers={'If-Match':'1'})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()['revision'], 2)
        self.assertEqual(self.client.delete('/api/planner/lessons/'+a['id'], headers={'If-Match':'2'}).status_code, 200)

    def test_settings_validate_existing_lessons(self):
        self.create(weeks=[16], groups=['g17'], slot=7)
        before = planner.load()
        for change in [{'weeks_count':15}, {'slots_count':6,'slot_times':['']*6}, {'groups':before['settings']['groups'][:-1]}]:
            result = self.client.put('/api/planner/settings', json={**before['settings'],**change})
            self.assertEqual(result.status_code, 400, result.text)
            self.assertEqual(planner.load(), before)

    def test_json_roundtrip_and_atomic_conflict_import(self):
        self.create(notes='Кампус: МП-1', changed=True)
        data = self.client.get('/api/planner/export').json()
        self.assertNotIn('id',data['lessons'][0])
        result = self.client.post('/api/planner/import', json=data)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()['lessons'][0]['changed'])
        before = planner.load()
        data['lessons'].append(deepcopy(data['lessons'][0]))
        self.assertEqual(self.client.post('/api/planner/import',json=data).status_code, 409)
        self.assertEqual(planner.load(), before)

    def test_limits_and_invalid_references(self):
        for change in [{'groups':['unknown']}, {'weeks':[17]}, {'slot':7, 'duration':2}]:
            result=self.client.post('/api/planner/lessons',json=self.lesson(**change))
            self.assertEqual(result.status_code, 400, result.text)
        self.assertEqual(self.client.post('/api/planner/import', content='x'*2_000_001).status_code, 413)

    def document(self, count, **changes):
        settings = planner.preset()
        cells = product(planner.DAYS, range(1, settings['slots_count'] + 1),
                        [g['id'] for g in settings['groups']], range(1, 3))
        lessons = [self.lesson(day=day, slot=slot, groups=[group], weeks=[week],
                               teacher='', room='', **changes)
                   for day, slot, group, week in islice(cells, count)]
        return {'schema_version': 1, 'settings': settings, 'lessons': lessons}

    def assert_raw_roundtrip(self):
        exported = self.client.get('/api/planner/export')
        self.assertEqual(exported.status_code, 200, exported.text)
        self.assertLessEqual(len(exported.content), planner.MAX_DOCUMENT_BYTES)
        restored = self.client.post('/api/planner/import', content=exported.content,
                                    headers={'Content-Type': 'application/json'})
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(self.client.get('/api/planner/export').json(), exported.json())

    def test_max_count_crud_and_raw_export_roundtrip(self):
        document = self.document(planner.MAX_LESSONS + 1)
        extra = document['lessons'].pop()
        response = self.client.post('/api/planner/import', json=document)
        self.assertEqual(response.status_code, 200, response.text)
        self.assert_raw_roundtrip()
        before = planner.load()
        response = self.client.post('/api/planner/lessons', json=extra)
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn('1000', response.json()['error'])
        self.assertEqual(planner.load(), before)
        # Editing and replacing a deleted record still work at the limit.
        lesson = self.client.get('/api/planner').json()['lessons'][0]
        lesson_id = lesson.pop('id')
        response = self.client.put('/api/planner/lessons/' + lesson_id,
                                   json={**lesson, 'notes': 'Обновлено на границе лимита'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.delete('/api/planner/lessons/' + lesson_id).status_code, 200)
        self.assertEqual(self.client.post('/api/planner/lessons', json=extra).status_code, 201)
        self.assert_raw_roundtrip()
        document['lessons'].append(extra)
        before = planner.load()
        self.assertEqual(self.client.post('/api/planner/import', json=document).status_code, 422)
        self.assertEqual(planner.load(), before)

    def test_utf8_export_budget_and_atomic_crud_settings_import(self):
        # Exact byte boundary, with Cyrillic, emoji, escaped controls and formatting.
        document = self.document(2, notes='Кириллица 😀 \" \n' * 30)
        document = planner.ImportDocument.model_validate(document).model_dump()
        exact_size = len(planner.serialize_document(document))
        with patch.object(planner, 'MAX_DOCUMENT_BYTES', exact_size):
            response = self.client.post('/api/planner/import', content=planner.serialize_document(document))
            self.assertEqual(response.status_code, 200, response.text)
            self.assert_raw_roundtrip()
            before = planner.load()
            before_previous = planner.repo().read(previous=True)
            lesson = self.client.get('/api/planner').json()['lessons'][0]
            lesson_id = lesson.pop('id')
            too_large = self.client.put('/api/planner/lessons/' + lesson_id,
                                        json={**lesson, 'notes': lesson['notes'] + '😀'})
            self.assertEqual(too_large.status_code, 400, too_large.text)
            self.assertIn('2 МБ', too_large.json()['error'])
            settings = {**document['settings'], 'title': document['settings']['title'] + 'Я'}
            self.assertEqual(self.client.put('/api/planner/settings', json=settings).status_code, 400)
            # Compact input can fit the transport budget while its export exceeds it.
            enlarged = deepcopy(document)
            enlarged['lessons'][0]['notes'] += '😀'
            compact = json.dumps(enlarged, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            self.assertLess(len(compact), exact_size)
            self.assertEqual(self.client.post('/api/planner/import', content=compact).status_code, 400)
            extra = self.document(3)['lessons'][-1]
            self.assertEqual(self.client.post('/api/planner/lessons', json=extra).status_code, 400)
            self.assertEqual(planner.load(), before)
            self.assertEqual(planner.repo().read(previous=True), before_previous)
            # A smaller edit remains possible; the next export restores too.
            lesson['notes'] = ''
            self.assertEqual(self.client.put('/api/planner/lessons/' + lesson_id, json=lesson).status_code, 200)
            self.assert_raw_roundtrip()

    def test_real_two_megabyte_utf8_export_roundtrip(self):
        document = self.document(500, notes='😀' * 1000)
        # The real UTF-8 payload exceeds the transport budget; a smaller one restores.
        response = self.client.post('/api/planner/import', json=document)
        self.assertEqual(response.status_code, 413, response.text[:200])
        document['lessons'] = document['lessons'][:400]
        response = self.client.post('/api/planner/import', json=document)
        self.assertEqual(response.status_code, 200, response.text[:200])
        self.assert_raw_roundtrip()

    def test_editor_choices_share_the_validation_contract(self):
        state = self.client.get('/api/planner').json()
        expected = ['', *map(str, range(1, 9)), *(f'{n}*' for n in range(1, 9))]
        self.assertEqual(state['choices']['subgroup'], expected)
        self.assertEqual(state['limits'], {'lessons': planner.MAX_LESSONS,
                                          'document_bytes': planner.MAX_DOCUMENT_BYTES})
        for name, values in state['choices'].items():
            for value in values:
                with self.subTest(field=name, value=value):
                    self.assertEqual(getattr(planner.LessonDraft(**self.lesson(**{name:value})), name), value)
        for value in ['0', '9', '9*', '1**']:
            self.assertEqual(self.client.post('/api/planner/lessons', json=self.lesson(subgroup=value)).status_code, 422)
        self.create(subgroup='8*')
        self.assert_raw_roundtrip()

    def test_svg_escapes_all_content_and_filters(self):
        self.create(subject='<script>alert("x")</script>', notes='Длинное примечание ' * 35)
        result = self.client.get('/api/planner/sheet.svg?day=Понедельник&group=g1&week=1')
        self.assertEqual(result.status_code,200)
        svg=result.text
        ET.fromstring(svg)
        self.assertNotIn('<script>',svg)
        self.assertIn('&lt;script&gt;',svg)
        self.assertIn('КМБО-21-26',svg)
        self.assertNotIn('КММО-12-25',svg)
        self.assertEqual(self.client.get('/api/planner/sheet.svg?week=20').status_code,400)

    def test_cell_limit_max_two_lessons(self):
        first = self.create(subject='Алгебра', weeks=[1])
        self.create(subject='Физика', weeks=[2])
        third = self.client.post('/api/planner/lessons', json=self.lesson(subject='История', weeks=[3]))
        self.assertEqual(third.status_code, 409, third.text)
        self.assertTrue(any('не более 2 занятий в ячейке' in r for c in third.json()['conflicts'] for r in c['reasons']))
        # Editing an existing lesson in a 2-lesson cell still succeeds.
        rev = self.client.get('/api/planner').json()['revision']
        edited = self.client.put('/api/planner/lessons/' + first['id'],
                                 json=self.lesson(subject='Алгебра (обн.)', weeks=[1, 3]),
                                 headers={'If-Match': str(rev)})
        self.assertEqual(edited.status_code, 200, edited.text)


if __name__=='__main__':unittest.main()
