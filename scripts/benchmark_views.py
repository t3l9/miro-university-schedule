"""Deterministic synthetic semester; no live DB, external board or performance assertions."""
import argparse
from itertools import product,islice
import json
from pathlib import Path
import platform
import statistics
import sys
import tempfile
import time
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app import planner,planner_render
from app.schedule_view import index_cells


def fixture(count):
    state=planner._empty()
    cells=product(range(1,17),[g['id'] for g in state['settings']['groups']],range(1,8),planner.DAYS)
    for number,(week,group,slot,day) in enumerate(islice(cells,count)):
        lesson=planner.LessonDraft(subject='Математический анализ',day=day,slot=slot,groups=[group],weeks=[week]).model_dump()
        lesson['id']=str(number);state['lessons'][str(number)]=lesson
    return state


def median_ms(function,repeats):
    values=[]
    for _ in range(repeats):
        start=time.perf_counter();function();values.append((time.perf_counter()-start)*1000)
    return round(statistics.median(values),3)


def benchmark(count,repeats):
    state=fixture(count);lessons=list(state['lessons'].values())
    keys=list(product(planner.DAYS,range(1,8),[g['id'] for g in state['settings']['groups']]))
    def scan():return [sorted([l for l in lessons if l['day']==d and group in l['groups'] and l['slot']<=slot<l['slot']+l['duration']],key=lambda l:(l['weeks'][0],l['subgroup'])) for d,slot,group in keys]
    def indexed():
        cells=index_cells(lessons)
        return [cells.get(key,[]) for key in keys]
    assert scan()==indexed()
    planner_render.sheet(state,day=planner.DAYS[0])  # warm font metrics
    result={'lessons':count,'cells':len(keys),'export_bytes':len(planner.serialize_document(planner._document(state))),
        'scan_ms':median_ms(scan,repeats),'index_and_lookup_ms':median_ms(indexed,repeats),
        'day_svg_ms':median_ms(lambda:planner_render.sheet(state,day=planner.DAYS[0]),repeats)}
    with tempfile.TemporaryDirectory(prefix='schedule-benchmark-') as tmp,patch.object(planner,'FILE',Path(tmp)/'planner.json'):
        planner.FILE.write_text(json.dumps(state,ensure_ascii=False));planner.initialize()
        result['load_validate_ms']=median_ms(planner.load,repeats)
        result['view_ms']=median_ms(planner.view,repeats)
        result['publication_status_ms']=median_ms(planner.publication_status,repeats)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repeats',type=int,default=5)
    arguments=parser.parse_args()
    if arguments.repeats<1:parser.error('repeats must be positive')
    print(json.dumps({'python':platform.python_version(),'platform':platform.platform(),'repeats':arguments.repeats}))
    for count in (0,200,1000):print(json.dumps(benchmark(count,arguments.repeats)),flush=True)


if __name__=='__main__':main()
