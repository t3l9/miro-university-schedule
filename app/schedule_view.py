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
