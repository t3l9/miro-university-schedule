"""Standalone API contract, off-loop import, and resource identity regressions."""
import asyncio
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from app.api import app
from app import planner
from app.planner_contracts import ApiError, PlannerView


class ApiResourcesTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        patched=patch.object(planner,'FILE',Path(tmp.name)/'planner.json')
        patched.start();self.addCleanup(patched.stop)
        self.client=TestClient(app)

    def lesson(self,**changes):
        return {'subject':'Алгебра','day':planner.DAYS[0],'slot':1,'groups':['g1'],'weeks':[1],**changes}

    def headers(self):return {'If-Match':self.client.get('/api/planner').headers['etag']}

    def catalog(self,**changes):
        data={'teachers':[{'id':'t1','name':'Иванов','description':'Математика','aliases':['Иванов И.И.']}],
              'rooms':[{'id':'r1','name':'А-311','aliases':['311 / А']}],**changes}
        result=self.client.put('/api/planner/resources',json=data,headers=self.headers())
        self.assertEqual(result.status_code,200,result.text)
        return result.json()

    def create(self,**changes):
        result=self.client.post('/api/planner/lessons',json=self.lesson(**changes))
        self.assertEqual(result.status_code,201,result.text)
        return result.json()

    def test_openapi_has_real_requests_responses_and_errors(self):
        schema=app.openapi();paths=schema['paths'];models=schema['components']['schemas']
        self.assertEqual(paths['/api/planner/import']['post']['requestBody']['content']['application/json']['schema'],{'$ref':'#/components/schemas/ImportDocument'})
        self.assertIn('ImportDocument',models)
        for path,item in paths.items():
            if not path.startswith('/api/planner'):continue
            for operation in item.values():
                for status,response in operation['responses'].items():
                    for media,content in response.get('content',{}).items():
                        self.assertTrue(content.get('schema'),(path,status,media))
                for status in ('400','409','422','500'):
                    self.assertEqual(operation['responses'][status]['content']['application/json']['schema']['$ref'],'#/components/schemas/ApiError')
        response=self.client.get('/api/planner')
        PlannerView.model_validate(response.json())
        self.assertEqual(response.headers['etag'],'"0"')

    def test_required_and_strict_revision_preconditions(self):
        original=planner.load();settings=original['settings']
        for headers,status in [({},422),({'If-Match':'W/"0"'},400),({'If-Match':'*'},400),({'If-Match':'0, 1'},400),({'If-Match':'-1'},400),({'If-Match':'01'},400),({'If-Match':'1'},409)]:
            result=self.client.put('/api/planner/settings',json=settings,headers=headers)
            self.assertEqual(result.status_code,status,result.text)
            ApiError.model_validate(result.json());self.assertEqual(planner.load(),original)
        result=self.client.put('/api/planner/settings',json=settings,headers={'If-Match':'"0"'})
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.headers['etag'],'"1"')

    def test_validation_and_domain_errors_share_envelope(self):
        for payload,status in [({},422),(self.lesson(subject='x\x01'),422),(self.lesson(groups=['missing']),400)]:
            result=self.client.post('/api/planner/lessons',json=payload)
            self.assertEqual(result.status_code,status);ApiError.model_validate(result.json())
        result=self.client.post('/api/planner/import',content=b'{bad',headers=self.headers())
        self.assertEqual(result.status_code,422);ApiError.model_validate(result.json())
        result=self.client.delete('/api/planner/lessons/missing',headers=self.headers())
        self.assertEqual(result.status_code,404);ApiError.model_validate(result.json())

    def test_chunked_import_keeps_limit_without_content_length(self):
        original=planner.load()
        def chunks():
            for i in range(3):yield b' ' * 800_000
        response=self.client.post('/api/planner/import',content=chunks(),headers={'If-Match':'0','Content-Type':'application/json'})
        self.assertEqual(response.status_code,413,response.text)
        self.assertEqual(response.json()['code'],'payload_too_large')
        self.assertEqual(planner.load(),original)

    def test_import_does_not_block_event_loop(self):
        raw=planner.serialize_document(planner.export_document())
        entered=threading.Event();release=threading.Event();original=planner.import_json
        def slow(raw,expected):
            entered.set()
            if not release.wait(5):raise RuntimeError('Test timed out')
            return original(raw,expected=expected)
        async def probe():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                request=asyncio.create_task(client.post('/api/planner/import',content=raw,headers={'If-Match':'0'}))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait,2))
                    response=await asyncio.wait_for(client.get('/api/planner'),timeout=1)
                    self.assertEqual(response.status_code,200)
                finally:release.set()
                self.assertEqual((await request).status_code,200)
        with patch.object(planner,'import_json',side_effect=slow):asyncio.run(probe())

    def test_unknown_and_missing_are_explicit_and_never_merged(self):
        first=self.create(teacher='Иванов',room='311')
        second=self.create(groups=['g2'],teacher='Иванов',room='311')
        for result in (first,second):
            self.assertIsNone(result['lesson']['teacher_id'])
            self.assertEqual(result['resource_checks']['teacher']['status'],'unverified')
            self.assertEqual(result['resource_checks']['room']['status'],'unverified')
        blank=self.create(groups=['g3'])
        self.assertEqual(blank['resource_checks']['teacher']['status'],'missing')
        self.assertEqual(blank['resource_checks']['room']['status'],'missing')
        self.assertEqual(self.client.get('/api/planner').json()['resource_checks'][first['lesson']['id']],first['resource_checks'])

    def test_aliases_bind_ids_and_detect_cross_group_conflicts(self):
        self.catalog()
        first=self.create(teacher='  ИВАНОВ   И.И. ',room='311 / А',teacher_id='t1',room_id='r1')
        self.assertEqual(first['lesson']['teacher'],'Иванов')
        self.assertEqual(first['lesson']['room'],'А-311')
        self.assertEqual(first['lesson']['teacher_id'],'t1')
        self.assertEqual(first['resource_checks']['teacher']['status'],'verified')
        for changes in ({'teacher_id':'t1'},{'room_id':'r1'}):
            response=self.client.post('/api/planner/lessons',json=self.lesson(groups=['g2'],**changes))
            self.assertEqual(response.status_code,409,response.text)
            self.assertTrue(response.json()['conflicts'])

    def test_homonyms_require_explicit_selection(self):
        self.catalog(teachers=[{'id':'a','name':'Иванов','description':'Математика'},{'id':'b','name':'Иванов','description':'Физика'}])
        ambiguous=self.create(teacher='Иванов')
        self.assertEqual(ambiguous['resource_checks']['teacher']['status'],'ambiguous')
        self.assertEqual(ambiguous['resource_checks']['teacher']['candidates'],['a','b'])
        a=self.create(groups=['g2'],teacher_id='a')
        b=self.create(groups=['g3'],teacher_id='b')
        self.assertNotEqual(a['lesson']['teacher_id'],b['lesson']['teacher_id'])
        self.assertEqual(a['lesson']['teacher'],b['lesson']['teacher'])

    def test_matching_free_text_does_not_require_catalog_binding(self):
        self.catalog()
        first=self.create(teacher='Иванов И.И.',room='А-311')
        second=self.create(groups=['g2'],teacher='Иванов И.И.',room='А-311')
        for result in (first,second):
            self.assertIsNone(result['lesson']['teacher_id']);self.assertIsNone(result['lesson']['room_id'])
            self.assertEqual(result['resource_checks']['teacher']['status'],'unverified')
        exported=self.client.get('/api/planner/export').content
        restored=self.client.post('/api/planner/import',content=exported,headers=self.headers())
        self.assertEqual(restored.status_code,200,restored.text)
        self.assertEqual(self.client.get('/api/planner/export').content,exported)

    def test_id_must_exist_and_match_label(self):
        self.catalog();before=planner.load()
        for changes in ({'teacher_id':'unknown'},{'room_id':'r1','room':'Другой корпус'}):
            response=self.client.post('/api/planner/lessons',json=self.lesson(**changes))
            self.assertEqual(response.status_code,400,response.text)
            self.assertEqual(planner.load(),before)

    def test_virtual_and_remote_rooms_are_not_exclusive(self):
        self.catalog(rooms=[{'id':'zoom','name':'Zoom','virtual':True}])
        for group in ('g1','g2'):
            self.assertEqual(self.create(groups=[group],room_id='zoom')['resource_checks']['room']['status'],'not_required')
        self.catalog(rooms=[{'id':'zoom','name':'Zoom','virtual':True},{'id':'r1','name':'311'}])
        for group in ('g3','g4'):
            self.create(groups=[group],room_id='r1',format='дистанционно')

    def test_catalog_removal_is_atomic_and_new_alias_does_not_bind_free_text(self):
        self.catalog();self.create(teacher_id='t1');before=planner.load()
        response=self.client.put('/api/planner/resources',json={'teachers':[],'rooms':[]},headers=self.headers())
        self.assertEqual(response.status_code,400);self.assertEqual(planner.load(),before)
        self.create(groups=['g2'],teacher='Другой алиас')
        before=planner.load();catalog=deepcopy(before['settings']['resources'])
        catalog['teachers'][0]['aliases'].append('Другой алиас')
        response=self.client.put('/api/planner/resources',json=catalog,headers=self.headers())
        self.assertEqual(response.status_code,200,response.text)
        free=next(lesson for lesson in response.json()['lessons'] if lesson['teacher']=='Другой алиас')
        self.assertIsNone(free['teacher_id'])
        self.assertEqual(response.json()['resource_checks'][free['id']]['teacher']['status'],'unverified')

    def test_catalog_rename_and_export_roundtrip_keep_identity(self):
        view=self.catalog();self.create(teacher_id='t1',room_id='r1')
        catalog=view['settings']['resources'];catalog['teachers'][0]['name']='Иванов Иван Иванович'
        self.assertEqual(self.client.put('/api/planner/resources',json=catalog,headers=self.headers()).status_code,200)
        exported=self.client.get('/api/planner/export').content
        self.assertEqual(json.loads(exported)['lessons'][0]['teacher_id'],'t1')
        restored=self.client.post('/api/planner/import',content=exported,headers=self.headers())
        self.assertEqual(restored.status_code,200,restored.text)
        self.assertEqual(self.client.get('/api/planner/export').content,exported)
        self.assertEqual(restored.json()['lessons'][0]['teacher'],'Иванов Иван Иванович')

    def test_catalog_validation_and_legacy_settings_preserve_catalog(self):
        view=self.catalog();before=planner.load()
        for teachers in ([{'id':'same','name':'A'},{'id':'same','name':'B'}],
                         [{'id':'a','name':'A','aliases':['Alias',' ALIAS ']}],
                         [{'id':'a','name':'A','aliases':['bad'+chr(1)]}],):
            response=self.client.put('/api/planner/resources',json={'teachers':teachers},headers=self.headers())
            self.assertEqual(response.status_code,422,response.text)
            self.assertEqual(planner.load(),before)
        settings=deepcopy(view['settings']);settings.pop('resources');settings['version']='2'
        response=self.client.put('/api/planner/settings',json=settings,headers=self.headers())
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['settings']['resources'],view['settings']['resources'])

    def test_v1_migration_does_not_inflate_export_budget(self):
        self.create(teacher='Свободный текст',room='311',notes='Кириллица 😀')
        old=deepcopy(planner.export_document());old['schema_version']=1;old['settings'].pop('resources')
        for lesson in old['lessons']:lesson.pop('teacher_id');lesson.pop('room_id')
        old_bytes=json.dumps(old,ensure_ascii=False,indent=2).encode('utf-8')
        exported=self.client.get('/api/planner/export').content
        self.assertEqual(len(exported),len(old_bytes))
        with patch.object(planner,'MAX_DOCUMENT_BYTES',len(old_bytes)):
            restored=self.client.post('/api/planner/import',content=exported,headers=self.headers())
            self.assertEqual(restored.status_code,200,restored.text)
            self.assertEqual(self.client.get('/api/planner/export').content,exported)

    def test_v1_database_and_history_migrate_without_inventing_resources(self):
        lesson=self.create(teacher='Иванов',room='311')['lesson'];current=planner.load()
        old=deepcopy(current);old['schema_version']=1;old['settings'].pop('resources')
        for record in old['lessons'].values():record.pop('teacher_id');record.pop('room_id')
        with closing(sqlite3.connect(planner.repo().path)) as connection:
            connection.execute('UPDATE state SET value=?,previous=NULL',(json.dumps(old),))
            connection.execute('DELETE FROM academic_history')
            history={k:v for k,v in old.items() if k!='publication'}
            connection.execute('INSERT INTO academic_history VALUES(1,?,?,?,1)',(json.dumps(history),old['updated_at'],'create'))
            connection.execute('PRAGMA user_version=1')
            connection.commit()
        # A fresh repository emulates process startup without changing production files.
        from app.repository import StateRepository
        repository=StateRepository(str(planner.FILE.resolve()),planner._read_legacy,planner.validate_state,planner.academic_projection,planner.migrate_state)
        migrated=repository.read()
        self.assertEqual(migrated['revision'],current['revision'])
        self.assertEqual(migrated['lessons'],current['lessons'])
        self.assertEqual(repository.historical(1)['lessons'][lesson['id']]['teacher_id'],None)
        self.assertEqual(migrated['settings']['resources'],{'teachers':[],'rooms':[]})

    def test_lesson_templates_crud_catalog_sync_and_roundtrip(self):
        self.catalog()
        templates=[{'id':'tpl1','subject':'Математический анализ','lesson_type':'лекция','department':'vm','duration':1,'format':'очно','teacher_id':'t1','teacher':'Иванов','room_id':'r1','room':'А-311','notes':'Поток'}]
        response=self.client.put('/api/planner/templates',json=templates,headers=self.headers())
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(len(response.json()['settings']['templates']),1)
        # Renaming a teacher in catalog syncs template teacher name; deleting clears teacher_id without failing.
        catalog=response.json()['settings']['resources']
        catalog['teachers'][0]['name']='Иванов И.И.'
        renamed=self.client.put('/api/planner/resources',json=catalog,headers=self.headers())
        self.assertEqual(renamed.status_code,200,renamed.text)
        self.assertEqual(renamed.json()['settings']['templates'][0]['teacher'],'Иванов И.И.')
        removed=self.client.put('/api/planner/resources',json={'teachers':[],'rooms':catalog['rooms']},headers=self.headers())
        self.assertEqual(removed.status_code,200,removed.text)
        self.assertIsNone(removed.json()['settings']['templates'][0]['teacher_id'])
        self.assertEqual(removed.json()['settings']['templates'][0]['teacher'],'Иванов И.И.')
        # Export/import preserves templates.
        exported=self.client.get('/api/planner/export').content
        restored=self.client.post('/api/planner/import',content=exported,headers=self.headers())
        self.assertEqual(restored.status_code,200,restored.text)
        self.assertEqual(restored.json()['settings']['templates'],removed.json()['settings']['templates'])
