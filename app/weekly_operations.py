"""One durable, reversible weekly command, including an exact remote before/after plan."""
from copy import deepcopy
from datetime import datetime, timezone
import uuid

from . import cnvs_client as canvas, storage, weekly_state


class PendingOperationError(ValueError):
    pass


def require_ready(state):
    if state.get('pending_operation') or state.get('pending_lesson'):
        raise PendingOperationError('Есть незавершенная недельная операция. Проверьте /api/board/operation '
                                    'и завершите или отмените ее перед новыми изменениями.')


def observed(snapshot, kind, item_id):
    collection = 'lines' if kind == 'strokes' else 'texts'
    item = next((node for node in snapshot.get(collection,[]) if node['id'] == item_id),None)
    return weekly_state.remote_body(kind,item)


def step(kind, item_id, before, after):
    return {'kind':kind,'id':item_id,'before':weekly_state.remote_body(kind,before),
            'after':weekly_state.remote_body(kind,after)}


def begin(state, after, steps, kind, *, persist=True):
    require_ready(state)
    state = deepcopy(state)
    state['pending_operation'] = {'id':uuid.uuid4().hex,'kind':kind,'board_id':canvas.board_id(),
        'created_at':datetime.now(timezone.utc).isoformat(),'goal':'complete','status':'pending',
        'before':weekly_state.project(state),'after':weekly_state.project(deepcopy(after)),
        'steps':steps,'completed':0,'error':None}
    if persist:
        storage.save(state)
    return state


def finalize(state):
    operation = state['pending_operation']
    target = deepcopy(operation['after' if operation['goal'] == 'complete' else 'before'])
    if target['revision'] != state['revision']:
        raise PendingOperationError('Ревизия операции больше не совпадает с состоянием')
    if target != weekly_state.project(state):
        storage.commit(target,operation['kind'])
    else:
        storage.save(target)  # cancellation and repair do not create fake academic versions
    return target


def inspect(state, snapshot):
    operation = state['pending_operation']
    key = 'after' if operation['goal'] == 'complete' else 'before'
    return all(observed(snapshot,step['kind'],step['id']) == step[key] for step in operation['steps'])


def drive(state, operation_id, action='complete'):
    operation = state.get('pending_operation')
    if operation is None or operation['id'] != operation_id:
        raise LookupError('Незавершенная операция с таким ID не найдена')
    if operation['board_id'] != canvas.board_id():
        raise ValueError('Для восстановления нужна исходная доска операции')
    operation.update(goal=action,status='pending',completed=0,error=None)
    storage.save(state)  # changing recovery intent must survive a crash too
    target_key, other_key = ('after','before') if action == 'complete' else ('before','after')
    try:
        snapshot = canvas.snapshot()
        for index, item in enumerate(operation['steps']):
            actual = observed(snapshot,item['kind'],item['id'])
            target, other = item[target_key], item[other_key]
            if actual != target:
                if actual != other:
                    operation['status'] = 'blocked'
                    raise PendingOperationError('Объект изменен вручную после начала операции. '
                                                'Верните его к одному из сохраненных состояний; автоматическая перезапись отменена.')
                if target is None:
                    canvas.delete_item(item['kind'],item['id'])
                elif item['kind'] == 'texts':
                    if actual is not None and {k:v for k,v in actual.items() if k not in ('x','y')} == {k:v for k,v in target.items() if k not in ('x','y')}:
                        # Keep provider move semantics, including anchored annotations.
                        canvas.move_text(item['id'],target['x'],target['y'])
                    else:
                        canvas.put_text(item_id=item['id'],**target)
                else:
                    canvas.put_stroke(item_id=item['id'],**target)
                snapshot = canvas.snapshot()
                if observed(snapshot,item['kind'],item['id']) != target:
                    raise PendingOperationError('Доска не подтвердила ожидаемый результат. Операция остается в журнале.')
            operation['completed'] = index + 1
            storage.save(state)
        return finalize(state)
    except Exception as exc:
        if operation['status'] != 'blocked':
            operation['status'] = 'uncertain'
        operation['error'] = str(exc)
        storage.save(state)
        raise


def description(state):
    operation = state.get('pending_operation')
    if not operation:
        return {'pending':bool(state.get('pending_lesson')),'legacy':bool(state.get('pending_lesson')),
                'blocks_writes':bool(state.get('pending_lesson'))}
    return {'pending':True,'blocks_writes':True,**{key:operation[key] for key in
        ('id','kind','goal','status','created_at','completed','error')},'total':len(operation['steps']),
        'complete_url':f"/api/board/operations/{operation['id']}/complete",
        'cancel_url':f"/api/board/operations/{operation['id']}/cancel"}
