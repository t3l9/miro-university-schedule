"""An uncached cell projection. A multi-slot/shared lesson appears by reference."""
def index_cells(lessons):
    cells={}
    for lesson in lessons:
        for slot in range(lesson['slot'],lesson['slot']+lesson['duration']):
            for group in lesson['groups']:
                cells.setdefault((lesson['day'],slot,group),[]).append(lesson)
    for cell in cells.values():
        cell.sort(key=lambda lesson:(lesson['weeks'][0],lesson['subgroup']))
    return cells


def merged_slots(cells,days,groups,slots_count):
    """Merge a block only when every occupied slot contains exactly that lesson."""
    spans={};covered=set()
    for day in days:
        for group in groups:
            for slot in range(1,slots_count+1):
                key=(day,slot,group['id']);cell=cells.get(key,[])
                if key in covered or len(cell)!=1:continue
                lesson=cell[0];duration=lesson['duration']
                if slot!=lesson['slot'] or duration<2:continue
                keys=[(day,index,group['id']) for index in range(slot,slot+duration)]
                if all(len(cells.get(item,[]))==1 and cells[item][0]['id']==lesson['id'] for item in keys):
                    spans[key]=duration;covered.update(keys[1:])
    return spans,covered
