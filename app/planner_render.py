"""Векторное представление семестровой таблицы для печати и cnvs.app."""
from html import escape
from .config import DAYS
from .svg_text import wrap, measure, xml_text, require_xml_text, line_metrics

COLORS = {'vm': '#fff3a6', 'vega': '#e5f6b6', 'other': '#d8f1fc'}
CW, RH, LEFT = 280, 116, 128


def week_label(weeks, total):
    weeks = sorted(weeks)
    if weeks == list(range(1, total + 1)):
        return 'Все недели'
    if weeks == list(range(1, total + 1, 2)):
        return 'I · нечётные'
    if weeks == list(range(2, total + 1, 2)):
        return 'II · чётные'
    ranges = []
    start = end = weeks[0]
    for value in weeks[1:]:
        if value == end + 1:
            end = value
        else:
            ranges.append(str(start) if start == end else f'{start}–{end}')
            start = end = value
    ranges.append(str(start) if start == end else f'{start}–{end}')
    return ', '.join(ranges) + ' нед.'


def sheet(state, day=None, week=0, group=None, course=None, search=''):
    settings = state['settings']
    groups = [g for g in settings['groups'] if (not group or group == g['id']) and (not course or course == g['course'])]
    if not groups:
        raise ValueError('Группа или курс не найдены')
    if day and day not in DAYS:
        raise ValueError('Неизвестный день')
    if week < 0 or week > settings['weeks_count']:
        raise ValueError('Неделя вне семестра')
    search = require_xml_text(search).strip()
    days = [day] if day else DAYS
    lessons = [lesson for lesson in state['lessons'].values() if (not week or week in lesson['weeks'])
               and (not search or search.lower() in ' '.join(lesson[key] for key in ('subject','teacher','room','notes')).lower())]
    width = LEFT + len(groups)*CW + 24
    inner = CW-24

    def block(value,size,bold=False,fill='#172536',available=inner):
        return [(line,size,bold,fill,line_metrics(line,size,bold)[1],line_metrics(line,size,bold)[0])
                for line in wrap(value,available-4,size,bold)]

    def block_height(lines):
        return sum(line[4] for line in lines)

    layouts = {}
    for lesson in lessons:
        label = lesson['lesson_type']+' · '+week_label(lesson['weeks'],settings['weeks_count'])
        if lesson['subgroup']:
            label += ' · '+lesson['subgroup']+' пг'
        if lesson['duration'] > 1:
            label += f" · {lesson['slot']}–{lesson['slot']+lesson['duration']-1} пары"
        details = ' · '.join(v for v in (lesson['room'],lesson['teacher'],
                         'дист.' if lesson['format']=='дистанционно' else '') if v)
        lines = block(label,12,fill='#536274')
        lines += block(lesson['subject'],16,True,'#a12b3e' if lesson['changed'] else '#172536')
        if details:
            lines += block(details,14)
        if lesson['notes']:
            lines += block(lesson['notes'],12,fill='#536274')
        layouts[lesson['id']] = (lines,block_height(lines)+24)

    title = block(settings['title'],24,True,'#ffffff',width-88)
    metadata = block(settings['academic_year']+' учебный год · версия '+settings['version']+
                     (f' · {week} неделя' if week else ' · все недели'),14,fill='#e1e9f2',available=width-88)
    filters = [day or 'Вся неделя']
    if course:
        filters.append('Курс: '+course)
    if group:
        filters.append('Группа: '+groups[0]['name'])
    if search:
        filters.append('Поиск: '+search)
    filter_lines = block(' · '.join(filters),14,fill='#e1e9f2',available=width-88)
    banner_height = block_height(title+metadata+filter_lines)+32
    course_lines = [block(g['course'],14,fill='#536274') for g in groups]
    name_lines = [block(g['name'],16,True,'#ffffff') for g in groups]
    course_height = max(map(block_height,course_lines))+16
    name_height = max(map(block_height,name_lines))+16
    headers_y = 20+banner_height+16
    top = headers_y+course_height+name_height
    rows, cursor = [], top
    for d in days:
        for slot in range(1,settings['slots_count']+1):
            cells = [[lesson for lesson in lessons if lesson['day']==d and g['id'] in lesson['groups']
                      and lesson['slot']<=slot<lesson['slot']+lesson['duration']] for g in groups]
            for cell in cells:
                cell.sort(key=lambda lesson:(min(lesson['weeks']),lesson['subgroup']))
            height = max(RH,max((sum(layouts[lesson['id']][1] for lesson in cell) for cell in cells),default=0))
            rows.append((d,slot,cursor,height,cells))
            cursor += height

    # Legend and explanatory text are ordinary flow blocks, including single-group sheets.
    legend, lx, ly = [], 24, cursor+24
    for color,label in [(COLORS['vm'],'Кафедра ВМ'),(COLORS['vega'],'Кафедра Веги'),(COLORS['other'],'Другие кафедры')]:
        item_width = 24+measure(label,16)+20
        if lx+item_width > width-24 and lx>24:
            lx,ly = 24,ly+32
        legend.append((lx,ly,color,label))
        lx += item_width
    explanation = block('I — нечётные недели · II — чётные недели · пг — подгруппа · красный текст — изменения',
                        14,fill='#536274',available=width-48)
    explanation_y = ly+40
    height = explanation_y+block_height(explanation)+24
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="Расписание занятий">',
           '<rect width="100%" height="100%" fill="white"/>']

    def rect(x,y,w,h,fill,stroke='#c9d1da'):
        out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" stroke="{stroke}"/>')

    def text(x,y,value,size=16,fill='#172536',bold=False,available=inner):
        value = xml_text(value)
        # SVG fallback fonts must obey the same measured line width as layout.
        length = min(measure(value,size,bold),available-4)
        fit = f' textLength="{length:.3f}" lengthAdjust="spacingAndGlyphs"' if length>0 else ''
        out.append(f'<text x="{x}" y="{y}" font-family="Onest,Arial,sans-serif" font-size="{size}" fill="{fill}" font-weight="{600 if bold else 400}" data-max-width="{available}"{fit}>{escape(value)}</text>')

    def draw(lines,x,y,available=inner):
        for value,size,bold,fill,line_height,baseline in lines:
            text(x,y+baseline,value,size,fill,bold,available)
            y += line_height
        return y

    rect(24,20,width-48,banner_height,'#13253e','#13253e')
    draw(title+metadata+filter_lines,44,36,width-88)
    for index,g in enumerate(groups):
        x = LEFT+index*CW
        rect(x,headers_y,CW,course_height,'#eaf0f6')
        draw(course_lines[index],x+12,headers_y+8)
        rect(x,headers_y+course_height,CW,name_height,'#13253e')
        draw(name_lines[index],x+12,headers_y+course_height+8)
    for d in days:
        day_rows = [row for row in rows if row[0]==d]
        start = day_rows[0][2]
        rect(24,start,54,sum(row[3] for row in day_rows),'#eaf0f6')
        text(32,start+30,['ПН','ВТ','СР','ЧТ','ПТ','СБ'][DAYS.index(d)],16,'#13253e',True,38)
        for _,slot,y,row_height,cells in day_rows:
            rect(78,y,LEFT-78,row_height,'#f4f7fa')
            text(92,y+28,str(slot),20,'#526174',True,30)
            if settings['slot_times'][slot-1]:
                start_time,end_time = settings['slot_times'][slot-1].split('-')
                text(80,y+54,start_time,12,available=46)
                text(80,y+72,end_time,12,available=46)
            for gi,cell in enumerate(cells):
                x = LEFT+gi*CW
                rect(x,y,CW,row_height,'#ffffff')
                cy = y
                for lesson in cell:
                    lines,card_height = layouts[lesson['id']]
                    out.append(f'<g data-card="{escape(xml_text(lesson["id"]))}" data-x="{x}" data-y="{cy}" data-width="{CW}" data-height="{card_height}">')
                    rect(x,cy,CW,card_height,COLORS[lesson['department']])
                    draw(lines,x+12,cy+12)
                    out.append('</g>')
                    cy += card_height
        out.append(f'<path d="M24 {start} H{width-24}" stroke="#74869a" stroke-width="3"/>')
    for x,y,color,label in legend:
        rect(x,y,16,16,color)
        text(x+24,y+16,label,available=width-24-(x+24))
    draw(explanation,24,explanation_y,width-48)
    out.append('</svg>')
    return ''.join(out)
