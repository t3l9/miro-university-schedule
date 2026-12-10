import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

from fastapi.testclient import TestClient
from app import schedule, storage, cnvs_client
from app.api import app
from app.config import DAYS, TIME_SLOTS, WEEK_BOTH, WEEK_ODD, WEEK_EVEN, parse_board_id


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.board = {'boardId': 'test-board', 'mode': 'draw', 'texts': [], 'lines': [], 'images': []}
        self.patches = [
            patch.object(storage, 'STORAGE_FILE', Path(self.tmp.name) / 'state.json'),
            patch.object(storage, 'BACKUP_DIR', Path(self.tmp.name) / 'backups'),
            patch.object(cnvs_client, 'CNVS_BOARD_ID', 'test-board'),
            patch.object(cnvs_client, 'snapshot', side_effect=lambda: deepcopy(self.board)),
            patch.object(cnvs_client, 'full_snapshot', side_effect=lambda: deepcopy(self.board)),
            patch.object(cnvs_client, 'put_text', side_effect=self.put_text),
            patch.object(cnvs_client, 'put_stroke', side_effect=self.put_stroke),
            patch.object(cnvs_client, 'move_text', side_effect=self.move_text),
            patch.object(cnvs_client, 'delete_item', side_effect=self.delete_item),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(app)

    def put_text(self, *, item_id, **body):
        self.board['texts'] = [t for t in self.board['texts'] if t['id'] != item_id]
        node = {'id': item_id, **body}
        self.board['texts'].append(node)
        return deepcopy(node)

    def put_stroke(self, *, item_id, **body):
        self.board['lines'] = [t for t in self.board['lines'] if t['id'] != item_id]
        node = {'id': item_id, **body}
        self.board['lines'].append(node)
        return deepcopy(node)

    def move_text(self, item_id, x, y):
        node = self.node(item_id)
        node.update(x=x, y=y)
        return deepcopy(node)

    def delete_item(self, kind, item_id):
        key = 'lines' if kind == 'strokes' else kind
        self.board[key] = [t for t in self.board[key] if t['id'] != item_id]

    def node(self, item_id):
        return next(t for t in self.board['texts'] if t['id'] == item_id)

    def lesson(self, **kw):
        payload = dict(day=DAYS[0], slot=TIME_SLOTS[0], week=WEEK_BOTH,
                       subject='Математика', lesson_type='лекция', format='очно',
                       teacher='Иванов И.И.', room='414')
        payload.update(kw)
        return payload

    def create(self, **kw):
        response = self.client.post('/api/lessons', json=self.lesson(**kw))
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_api_crud_preserves_ids_and_only_deletes_owned_items(self):
        self.board['texts'].append({'id': 'human-note', 'content': 'Не трогать', 'x': -100, 'y': -100})
        first = self.client.post('/api/board/init').json()
        count = len(self.board['texts']) + len(self.board['lines'])
        second = self.client.post('/api/board/init').json()
        self.assertEqual(first['layout_id'], second['layout_id'])
        self.assertEqual(count, len(self.board['texts']) + len(self.board['lines']))
        lesson = self.create()
        self.move_text(lesson['item_id'], 333, 444)
        changed = self.client.patch('/api/lessons/' + lesson['id'], json={'room': '777'})
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.json()['item_id'], lesson['item_id'])
        self.assertEqual(self.node(lesson['item_id'])['x'], 333)
        self.assertIn('777', self.node(lesson['item_id'])['content'])
        moved = self.client.post('/api/lessons/' + lesson['id'] + '/move',
                                 json={'day': DAYS[1], 'slot': TIME_SLOTS[2], 'week': WEEK_EVEN})
        self.assertEqual(moved.status_code, 200, moved.text)
        self.assertEqual(moved.json()['item_id'], lesson['item_id'])
        self.assertIn('II', self.node(lesson['item_id'])['content'])
        self.assertEqual(self.client.delete('/api/lessons/' + lesson['id']).status_code, 200)
        result = self.client.delete('/api/board').json()
        self.assertTrue(result['grid_deleted'])
        self.assertEqual(self.board['texts'], [{'id': 'human-note', 'content': 'Не трогать', 'x': -100, 'y': -100}])
        self.assertEqual(self.board['lines'], [])

    def test_weekly_and_semester_apis_have_independent_state(self):
        from app import planner
        with patch.object(planner,'FILE',Path(self.tmp.name)/'semester.json'):
            weekly_before = storage.load()
            response = self.client.post('/api/planner/lessons',json={'subject':'Алгебра',
                'day':DAYS[0],'slot':1,'groups':['g1','g2'],'weeks':[1,3,7],'subgroup':'5*'})
            self.assertEqual(response.status_code,201,response.text)
            self.assertEqual(storage.load(),weekly_before)
            semester_before = planner.load()
            self.create(week=WEEK_EVEN)
            self.assertEqual(planner.load(),semester_before)

    def test_week_conflicts_and_concurrent_creates(self):
        self.create(week=WEEK_ODD)
        self.create(week=WEEK_EVEN)
        self.assertEqual(self.client.post('/api/lessons', json=self.lesson()).status_code, 400)
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(lambda _: self.client.post('/api/lessons', json=self.lesson(day=DAYS[1])).status_code, range(2)))
        self.assertEqual(sorted(statuses), [201, 400])

    def test_sync_preview_conflicts_detect_week_and_outside(self):
        first = self.create(week=WEEK_ODD)
        second = self.create(day=DAYS[1], week=WEEK_EVEN)
        x, y = schedule._card_position(DAYS[2], TIME_SLOTS[1], WEEK_EVEN)
        self.move_text(first['item_id'], x, y)
        before = storage.load()
        result = self.client.post('/api/board/sync?preview=true&detect_week=true').json()
        self.assertEqual(result['moved'][0]['to'], {'day': DAYS[2], 'slot': TIME_SLOTS[1], 'week': WEEK_EVEN})
        self.assertEqual(storage.load(), before)
        self.assertTrue(self.client.post('/api/board/sync?detect_week=true').json()['applied'])
        self.move_text(second['item_id'], *schedule._card_position(DAYS[2], TIME_SLOTS[1], WEEK_EVEN))
        before = storage.load()
        result = self.client.post('/api/board/sync?detect_week=true').json()
        self.assertTrue(result['conflicts'])
        self.assertFalse(result['applied'])
        self.assertEqual(storage.load(), before)
        self.move_text(second['item_id'], -9999, -9999)
        result = self.client.post('/api/board/sync').json()
        self.assertEqual(result['outside_grid'][0]['id'], second['id'])

    def test_sync_detects_both_plus_half_conflict_and_missing(self):
        a = self.create()
        b = self.create(day=DAYS[1], week=WEEK_ODD)
        self.move_text(b['item_id'], *schedule._card_position(DAYS[0], TIME_SLOTS[0], WEEK_ODD))
        result = self.client.post('/api/board/sync').json()
        self.assertFalse(result['applied'])
        self.assertEqual(len(result['conflicts']), 1)
        self.delete_item('texts', a['item_id'])
        result = self.client.post('/api/board/sync?preview=true').json()
        self.assertEqual(result['missing_on_board'][0]['id'], a['id'])

    def test_keep_grid_restore_and_backup(self):
        a = self.create()
        self.delete_item('texts', a['item_id'])
        self.assertEqual(self.client.post('/api/board/restore').status_code, 200)
        self.assertTrue(self.node(a['item_id']))
        result = self.client.post('/api/board/backup').json()
        saved = json.loads(Path(result['file']).read_text())
        self.assertEqual(saved['schedule']['lessons'][a['id']]['subject'], a['subject'])
        self.assertEqual(saved['board'], self.board)
        grid_count = len(storage.load()['grid_items'])
        self.client.delete('/api/board?keep_grid=true')
        self.assertTrue(storage.load()['initialized'])
        self.assertEqual(len(storage.load()['grid_items']), grid_count)
        self.create()
        self.assertEqual(len(storage.load()['grid_items']), grid_count)

    def test_failed_edit_keeps_local_and_remote_card(self):
        a = self.create()
        with patch.object(cnvs_client, 'put_text', side_effect=cnvs_client.CnvsError(503, 'offline')):
            result = self.client.patch('/api/lessons/' + a['id'], json={'subject': 'Другая'})
        self.assertEqual(result.status_code, 503)
        self.assertEqual(storage.get_lesson(a['id']), a)
        self.assertIn('Математика', self.node(a['item_id'])['content'])

    def test_partial_init_is_recoverable_without_duplicates(self):
        original = self.put_text
        calls = 0
        def flaky(**kw):
            nonlocal calls
            calls += 1
            if calls == 3:
                raise cnvs_client.CnvsError(503, 'offline')
            return original(**kw)
        with patch.object(cnvs_client, 'put_text', side_effect=flaky):
            self.assertEqual(self.client.post('/api/board/init').status_code, 503)
        self.assertFalse(storage.load()['initialized'])
        self.assertEqual(self.client.post('/api/board/init').status_code, 201)
        state = storage.load()
        self.assertEqual(len(self.board['texts']) + len(self.board['lines']), len(state['grid_items']))

    def test_pending_create_is_recovered_after_unknown_network_result(self):
        self.client.post('/api/board/init')
        def stored_but_timeout(**kw):
            self.put_text(**kw)
            raise cnvs_client.CnvsError(503, 'timeout after commit')
        with patch.object(cnvs_client, 'put_text', side_effect=stored_but_timeout):
            self.assertEqual(self.client.post('/api/lessons', json=self.lesson()).status_code, 503)
        self.assertEqual(self.client.post('/api/lessons', json=self.lesson(day=DAYS[1])).status_code, 409)
        self.assertEqual(len(storage.load()['lessons']), 0)
        self.assertTrue(self.client.post('/api/board/sync').json()['applied'])
        self.assertEqual(len(storage.load()['lessons']), 1)
        self.assertNotIn('pending_lesson', storage.load())

    def test_pending_uncommitted_create_can_be_restored(self):
        self.client.post('/api/board/init')
        with patch.object(cnvs_client, 'put_text', side_effect=cnvs_client.CnvsError(503, 'offline')):
            self.assertEqual(self.client.post('/api/lessons', json=self.lesson()).status_code, 503)
        self.assertEqual(self.client.post('/api/board/restore').status_code, 200)
        self.assertEqual(len(storage.load()['lessons']), 1)

    def test_wrong_board_and_corrupt_file_fail_without_reset(self):
        self.create()
        with patch.object(cnvs_client, 'CNVS_BOARD_ID', 'other-board'):
            self.assertEqual(self.client.post('/api/board/init').status_code, 400)
        path = Path(self.tmp.name) / 'state.json'
        path.write_text('{broken')
        # JSON is an immutable migration source once SQLite exists.
        self.assertEqual(len(storage.load()['lessons']), 1)
        source = Path(self.tmp.name) / 'invalid-source.json'
        source.write_text('{broken')
        with patch.object(storage, 'STORAGE_FILE', source):
            with self.assertRaises(RuntimeError):
                storage.load()
        self.assertEqual(source.read_text(), '{broken')

    def test_blank_and_null_updates_are_rejected(self):
        a = self.create()
        for payload in [{'subject': '   '}, {'teacher': None}, {'format': None}]:
            self.assertEqual(self.client.patch('/api/lessons/' + a['id'], json=payload).status_code, 400)

    def uncertain(self, kind, applied=True):
        lesson = self.create()
        before = storage.load()
        if kind == 'create':
            invoke = lambda:self.client.post('/api/lessons',json=self.lesson(day=DAYS[1]))
        elif kind == 'edit':
            invoke = lambda:self.client.patch('/api/lessons/'+lesson['id'],json={'room':'777'})
        elif kind == 'move':
            invoke = lambda:self.client.post('/api/lessons/'+lesson['id']+'/move',json={'day':DAYS[1],'slot':TIME_SLOTS[2],'week':WEEK_EVEN})
        else:
            invoke = lambda:self.client.delete('/api/lessons/'+lesson['id'])
        method = 'delete_item' if kind == 'delete' else 'put_text'
        original = self.delete_item if kind == 'delete' else self.put_text
        def lost(*args,**kwargs):
            if applied:
                original(*args,**kwargs)
            raise cnvs_client.CnvsError(503,'response lost')
        with patch.object(cnvs_client,method,side_effect=lost):
            self.assertEqual(invoke().status_code,503)
        self.assertEqual(storage.load()['lessons'],before['lessons'])
        journal = storage.load()['pending_operation']
        self.assertEqual(journal['kind'],kind)
        self.assertEqual(journal['status'],'uncertain')
        return lesson,before,journal

    def assert_complete(self, kind, applied=True):
        lesson,before,journal = self.uncertain(kind,applied)
        with patch.object(cnvs_client,'put_text',wraps=self.put_text) as put, patch.object(cnvs_client,'delete_item',wraps=self.delete_item) as delete:
            result = self.client.post('/api/board/operations/'+journal['id']+'/complete')
        self.assertEqual(result.status_code,200,result.text)
        self.assertNotIn('pending_operation',storage.load())
        self.assertEqual(storage.load()['revision'],before['revision']+1)
        self.assertNotIn('pending_operation',storage.repo().read(previous=True))
        if applied:
            self.assertEqual(put.call_count+delete.call_count,0)  # observe, don't replay a committed request
        if kind == 'create':
            self.assertEqual(len(storage.load()['lessons']),2)
        elif kind == 'delete':
            self.assertNotIn(lesson['id'],storage.load()['lessons'])
        elif kind == 'edit':
            self.assertEqual(storage.get_lesson(lesson['id'])['room'],'777')
        else:
            self.assertEqual(storage.get_lesson(lesson['id'])['day'],DAYS[1])

    def assert_cancel(self, kind):
        lesson,before,journal = self.uncertain(kind)
        result = self.client.post('/api/board/operations/'+journal['id']+'/cancel')
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(storage.load(),before)
        self.assertIn('414',self.node(lesson['item_id'])['content'])
        if kind == 'create':
            self.assertEqual(len(self.board['texts']),len(before['grid_items'])-len(self.board['lines'])+1)

    def test_complete_lost_create_response(self): self.assert_complete('create')
    def test_complete_lost_edit_response(self): self.assert_complete('edit')
    def test_complete_lost_move_response(self): self.assert_complete('move')
    def test_complete_lost_delete_response(self): self.assert_complete('delete')
    def test_complete_unapplied_edit(self): self.assert_complete('edit',False)
    def test_complete_unapplied_move(self): self.assert_complete('move',False)
    def test_complete_unapplied_delete(self): self.assert_complete('delete',False)
    def test_cancel_lost_create_response(self): self.assert_cancel('create')
    def test_cancel_lost_edit_response(self): self.assert_cancel('edit')
    def test_cancel_lost_move_response(self): self.assert_cancel('move')
    def test_cancel_lost_delete_response(self): self.assert_cancel('delete')

    def test_pending_create_blocks_move_into_its_cell_and_all_new_mutations(self):
        lesson,before,journal = self.uncertain('create')
        blocked = [lambda:self.client.post('/api/lessons/'+lesson['id']+'/move',json={'day':DAYS[1],'slot':TIME_SLOTS[0]}),
                   lambda:self.client.patch('/api/lessons/'+lesson['id'],json={'room':'888'}),
                   lambda:self.client.delete('/api/lessons/'+lesson['id']),
                   lambda:self.client.delete('/api/board'),lambda:self.client.post('/api/board/init')]
        with patch.object(cnvs_client,'_request') as request:
            for action in blocked:
                self.assertEqual(action().status_code,409)
        request.assert_not_called()
        preview_state = storage.load()
        self.assertTrue(self.client.post('/api/board/sync?preview=true').json()['ready_to_finalize'])
        self.assertEqual(storage.load(),preview_state)
        self.assertTrue(self.client.post('/api/board/sync').json()['applied'])
        self.assertEqual(len(storage.load()['lessons']),2)
        self.assertEqual(storage.get_lesson(lesson['id'])['day'],DAYS[0])

    def test_manual_drift_is_not_overwritten_during_cancel(self):
        lesson,before,journal = self.uncertain('edit')
        self.node(lesson['item_id'])['content'] = 'Ручная правка преподавателя'
        with patch.object(cnvs_client,'put_text') as put:
            response = self.client.post('/api/board/operations/'+journal['id']+'/cancel')
        self.assertEqual(response.status_code,409)
        put.assert_not_called()
        self.assertEqual(self.node(lesson['item_id'])['content'],'Ручная правка преподавателя')
        self.assertEqual(storage.load()['pending_operation']['status'],'blocked')

    def test_cancel_intent_survives_another_lost_response(self):
        lesson,before,journal = self.uncertain('edit')
        def reverted_but_lost(**kwargs):
            self.put_text(**kwargs)
            raise cnvs_client.CnvsError(503,'lost cancellation response')
        with patch.object(cnvs_client,'put_text',side_effect=reverted_but_lost):
            self.assertEqual(self.client.post('/api/board/operations/'+journal['id']+'/cancel').status_code,503)
        self.assertEqual(storage.load()['pending_operation']['goal'],'cancel')
        self.assertTrue(self.client.post('/api/board/sync').json()['applied'])
        self.assertEqual(storage.load(),before)

    def test_recovery_id_prevents_stale_confirmation(self):
        lesson,before,journal = self.uncertain('edit')
        with patch.object(cnvs_client,'put_text') as put:
            self.assertEqual(self.client.post('/api/board/operations/wrong-id/complete').status_code,404)
        put.assert_not_called()
        status = self.client.get('/api/board/operation').json()
        self.assertEqual(status['id'],journal['id'])
        self.assertTrue(status['blocks_writes'])

    def test_partial_clear_can_be_cancelled_without_deleting_human_objects(self):
        self.create()
        self.create(day=DAYS[1])
        before = storage.load()
        self.board['texts'].append({'id':'human','content':'Ручная заметка','x':0,'y':0})
        calls = 0
        def lost_second(kind,item_id):
            nonlocal calls
            calls += 1
            self.delete_item(kind,item_id)
            if calls == 2:
                raise cnvs_client.CnvsError(503,'lost second delete')
        with patch.object(cnvs_client,'delete_item',side_effect=lost_second):
            self.assertEqual(self.client.delete('/api/board').status_code,503)
        journal = storage.load()['pending_operation']
        self.assertEqual(journal['kind'],'clear')
        self.assertEqual(self.client.post('/api/board/operations/'+journal['id']+'/cancel').status_code,200)
        self.assertEqual(storage.load(),before)
        self.assertEqual(self.node('human')['content'],'Ручная заметка')


    def test_sync_finalizes_a_fully_applied_clear_without_reinitializing(self):
        self.create()
        calls = len(storage.load()['lessons']) + len(storage.load()['grid_items'])
        deleted = 0
        def last_response_lost(kind,item_id):
            nonlocal deleted
            self.delete_item(kind,item_id)
            deleted += 1
            if deleted == calls:
                raise cnvs_client.CnvsError(503,'last response lost')
        with patch.object(cnvs_client,'delete_item',side_effect=last_response_lost):
            self.assertEqual(self.client.delete('/api/board').status_code,503)
        self.assertEqual(self.client.post('/api/board/restore').status_code,409)
        result = self.client.post('/api/board/sync')
        self.assertEqual(result.status_code,200,result.text)
        self.assertTrue(result.json()['applied'])
        self.assertFalse(storage.load()['initialized'])
        self.assertNotIn('pending_operation',storage.load())

    def test_legacy_pending_create_has_stable_read_only_recovery_id(self):
        self.client.post('/api/board/init')
        legacy = {**self.lesson(),'id':'legacy-lesson','item_id':'legacy-item'}
        state = storage.load()
        state['pending_lesson'] = legacy
        storage.save(state)
        before = storage.load()
        one = self.client.get('/api/board/operation').json()
        two = self.client.get('/api/board/operation').json()
        self.assertEqual(one['id'],two['id'])
        self.assertEqual(storage.load(),before)
        result = self.client.post(one['cancel_url'])
        self.assertEqual(result.status_code,200,result.text)
        self.assertNotIn('pending_lesson',storage.load())
        self.assertNotIn('pending_operation',storage.load())


    def test_coordinate_only_move_recovers_lost_native_move_response(self):
        lesson = self.create()
        def moved_but_lost(item_id,x,y):
            self.move_text(item_id,x,y)
            raise cnvs_client.CnvsError(503,'move response lost')
        with patch.object(cnvs_client,'move_text',side_effect=moved_but_lost):
            response = self.client.post('/api/lessons/'+lesson['id']+'/move',json={'day':DAYS[1],'slot':TIME_SLOTS[1]})
        self.assertEqual(response.status_code,503)
        journal = storage.load()['pending_operation']
        with patch.object(cnvs_client,'move_text',wraps=self.move_text) as move:
            self.assertEqual(self.client.post('/api/board/operations/'+journal['id']+'/cancel').status_code,200)
        self.assertEqual(move.call_count,1)
        self.assertEqual(storage.get_lesson(lesson['id']),lesson)



class ClientTests(unittest.TestCase):
    def test_url_parsing(self):
        self.assertEqual(parse_board_id('https://cnvs.app/#a-b'), 'a-b')
        with self.assertRaises(ValueError):
            parse_board_id('https://other.example/#a-b')

    def test_requests_use_cnvs_paths_and_lock_header(self):
        session = Mock()
        response = session.request.return_value
        response.content = b'{}'
        response.json.return_value = {'id': 'stable'}
        response.ok = True
        with patch.object(cnvs_client, '_session', return_value=session), \
             patch.object(cnvs_client, 'CNVS_BOARD_ID', 'board'), \
             patch.object(cnvs_client, 'CNVS_BOARD_KEY', 'secret-key'), \
             patch.object(cnvs_client.time, 'sleep'):
            cnvs_client.put_text(item_id='stable', content='Lesson', x=1, y=2, width=380, color='blue')
            args, kw = session.request.call_args
            self.assertEqual(args, ('POST', 'https://cnvs.app/api/boards/board/texts'))
            self.assertEqual(kw['headers']['X-Board-Key'], 'secret-key')
            self.assertEqual(kw['json']['id'], 'stable')
            self.assertEqual(kw['json']['author'], 'ai:university-schedule')
            response.ok = False
            response.status_code = 429
            response.json.return_value = {'code': 'rate_limited'}
            with self.assertRaises(cnvs_client.CnvsError) as error:
                cnvs_client.snapshot()
            self.assertEqual(error.exception.status, 429)


if __name__ == '__main__':
    unittest.main()
