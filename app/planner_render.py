"""Compact timetable sheet, using the reference's notation, grid and room columns."""
from html import escape
import math
from .config import DAYS
from .svg_text import wrap,measure,xml_text,require_xml_text,font
from .schedule_view import index_cells,merged_slots
from .planner_notation import COLORS,legend,lesson_label,room_label,subject_label,week_label,background

CW,RH,LEFT,RIGHT,MARGIN,ROOM=224,32,64,48,16,64


def sheet(state,day=None,week=0,group=None,course=None,search=''):
    settings=state['settings']
    groups=[g for g in settings['groups'] if (not group or group==g['id']) and (not course or course==g['course'])]
    if not groups:raise ValueError('Группа или курс не найдены')
    if day and day not in DAYS:raise ValueError('Неизвестный день')
    if week<0 or week>settings['weeks_count']:raise ValueError('Неделя вне семестра')
    search=require_xml_text(search).strip();days=[day] if day else DAYS
    selected={g['id'] for g in groups}
    lessons=[l for l in state['lessons'].values() if (not day or l['day']==day) and selected.intersection(l['groups'])
        and (not week or week in l['weeks']) and (not search or search.lower() in ' '.join([l['subject'],subject_label(l['subject']),l['teacher'],l['room'],l['notes']]).lower())]
    indexed=index_cells(lessons);spans,covered=merged_slots(indexed,days,groups,settings['slots_count'])
    width=LEFT+len(groups)*CW+RIGHT+MARGIN
    content_right=LEFT+len(groups)*CW

    def block(value,size=12,available=CW-ROOM-8,bold=False):
        lines=[]
        for value in wrap(value,available-2,size,bold):
            _,top,_,bottom=font(size,bold).getbbox(xml_text(value),anchor='ls')
            baseline=max(size,-top);height=math.ceil(baseline+max(1,bottom)+1)
            lines.append((value,size,bold,baseline,height))
        return lines
    def size(lines):return sum(line[4] for line in lines)
    layouts={l['id']:(block(('* ' if l['changed'] else '')+lesson_label(l,settings['weeks_count'])),block(room_label(l),available=ROOM-8)) for l in lessons}
    heights={key:max(size(value[0]),size(value[1]))+4 for key,value in layouts.items()}
    row_heights={(d,s):RH for d in days for s in range(1,settings['slots_count']+1)}
    for (d,s,g),cell in indexed.items():
        if d not in days or g not in selected or (d,s,g) in covered or (d,s,g) in spans:continue
        row_heights[d,s]=max(row_heights[d,s],sum(heights[l['id']] for l in cell))
    for (d,s,g),duration in spans.items():
        need=heights[indexed[d,s,g][0]['id']]-sum(row_heights[d,i] for i in range(s,s+duration))
        if need>0:
            for i in range(s,s+duration):row_heights[d,i]+=math.ceil(need/duration)

    title=block(settings['title'].upper()+' '+settings['academic_year']+' УЧЕБНОГО ГОДА',24,width-2*MARGIN-16,True)
    import re
    raw_version=settings['version'].strip()
    stripped=re.sub(r'^(?:версия\s+)+','',raw_version,flags=re.IGNORECASE).strip()
    version_text=('версия '+stripped) if re.match(r'^версия(?:\s|$)',raw_version,flags=re.IGNORECASE) else 'версия '+raw_version
    version=block(version_text,12,width-2*MARGIN-16)
    filters=[v for v in [day, str(week)+'н' if week else '',course,'Группа: '+groups[0]['name'] if group else '', 'Поиск: '+search if search else ''] if v]
    filter_lines=block(' · '.join(filters),12,width-2*MARGIN-16) if filters else []
    banner_height=size(title+version+filter_lines)+12
    names=[block(g['name'],14,CW-8) for g in groups]
    group_height=max(map(size,names))+8;header_y=MARGIN+banner_height
    top=header_y+group_height;cursor=top;rows={}
    for d in days:
        for slot in range(1,settings['slots_count']+1):
            rows[d,slot]=(cursor,row_heights[d,slot]);cursor+=row_heights[d,slot]
    courses=[];i=0
    while i<len(groups):
        j=i+1
        while j<len(groups) and groups[j]['course']==groups[i]['course']:j+=1
        label=block(groups[i]['course'],14,(j-i)*CW-8)
        courses.append((i,j,label));i=j
    course_height=max(size(item[2]) for item in courses)+8
    footer_y=cursor;legend_y=footer_y+course_height+16
    legend_width=min(1200,width-2*MARGIN)
    legend_lines=block('Легенда:',12,legend_width)+[line for value in legend(settings['weeks_count']) for line in block(value,12,legend_width)]
    color_x=MARGIN+legend_width+32
    color_y=legend_y
    if color_x+300>width-MARGIN:color_x=MARGIN;color_y=legend_y+size(legend_lines)+12
    legend_height=max(size(legend_lines),color_y-legend_y+100)
    height=legend_y+legend_height+MARGIN
    out=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="Компактное расписание занятий" font-family="Onest,Arial,sans-serif" font-size="12" fill="#111111"><style>rect{{stroke:#c6c6c6;stroke-width:.7}}.background{{stroke:none}}</style>','<rect class="background" width="100%" height="100%" fill="white"/>']

    def rect(x,y,w,h,fill,stroke='#c6c6c6'):
        style=f' style="stroke:{stroke}"' if stroke!='#c6c6c6' else ''
        out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}"{style}/>')
    def text(x,y,value,size=12,fill='#111111',bold=False,available=CW-8,center=False):
        value=xml_text(value);length=min(measure(value,size,bold),max(0,available-2))
        fit=f' textLength="{length:.3f}" lengthAdjust="spacingAndGlyphs"' if length else ''
        anchor=' text-anchor="middle"' if center else ''
        attributes=(f' font-size="{size}"' if size!=12 else '')+(f' fill="{fill}"' if fill!='#111111' else '')+(' font-weight="600"' if bold else '')
        out.append(f'<text x="{x}" y="{y}"{attributes}{anchor}{fit}>{escape(value)}</text>')
    def draw(lines,x,y,available,fill='#111111',center=False):
        for value,point,bold,baseline,line_height in lines:
            text(x,y+baseline,value,point,fill,bold,available,center);y+=line_height

    rect(MARGIN,MARGIN,width-2*MARGIN,banner_height,'#000000','#000000')
    draw(title+version+filter_lines,width/2,MARGIN+6,width-2*MARGIN-16,'#ffffff',True)
    rect(MARGIN,header_y,LEFT-MARGIN,group_height,'#595959')
    rect(content_right,header_y,RIGHT,group_height,'#595959')
    for index,g in enumerate(groups):
        x=LEFT+index*CW;rect(x,header_y,CW,group_height,'#595959')
        draw(names[index],x+CW/2,header_y+4,CW-8,'#ffffff',True)
    for d in days:
        start=rows[d,1][0];day_height=sum(row_heights[d,s] for s in range(1,settings['slots_count']+1))
        rect(MARGIN,start,32,day_height,'#595959');rect(content_right+16,start,32,day_height,'#595959')
        for x in (MARGIN+16,content_right+32):text(x,start+day_height/2+4,['ПН','ВТ','СР','ЧТ','ПТ','СБ'][DAYS.index(d)],12,'#ffffff',available=28,center=True)
        for slot in range(1,settings['slots_count']+1):
            y,rh=rows[d,slot]
            for x in (48,content_right):
                rect(x,y,16,rh,'#ededed');text(x+8,y+rh/2+4,str(slot),12,available=14,center=True)
            for gi in range(len(groups)):rect(LEFT+gi*CW,y,CW,rh,'#ffffff')
    # Draw cards after the whole grid so later rows cannot paint over merged blocks.
    for d in days:
        for slot in range(1,settings['slots_count']+1):
            y,rh=rows[d,slot]
            for gi,g in enumerate(groups):
                key=(d,slot,g['id']);cell=indexed.get(key,[])
                if key in covered or not cell:continue
                duration=spans.get(key,1);cell_height=sum(row_heights[d,s] for s in range(slot,slot+duration))
                total=sum(heights[l['id']] for l in cell);cy=y;x=LEFT+gi*CW
                for lesson in cell:
                    card_height=cell_height*heights[lesson['id']]/total
                    label,room=layouts[lesson['id']];color='#c90000' if lesson['changed'] else '#111111'
                    out.append(f'<g data-card="{escape(xml_text(lesson["id"]))}" data-x="{x}" data-y="{cy}" data-width="{CW}" data-height="{card_height}" data-duration="{duration}">')
                    details=' · '.join(filter(None,[lesson['subject'],lesson['teacher'],lesson['room'],lesson['notes'], 'Изменено' if lesson['changed'] else '']))
                    out.append('<title>'+escape(xml_text(details))+'</title>')
                    rect(x,cy,CW,card_height,background(lesson))
                    block_cell=lesson['lesson_type']=='блок' and not room_label(lesson)
                    if not block_cell:out.append(f'<path d="M{x+CW-ROOM} {cy} v{card_height}" stroke="#bbbbbb" stroke-width="0.6"/>')
                    draw(label,x+CW/2 if block_cell else x+4,cy+(card_height-size(label))/2,CW-8 if block_cell else CW-ROOM-8,color,block_cell)
                    draw(room,x+CW-ROOM+4,cy+(card_height-size(room))/2,ROOM-8,color)
                    out.append('</g>');cy+=card_height
    for d in days:
        y=rows[d,1][0];out.append(f'<path d="M{MARGIN} {y} H{width-MARGIN}" stroke="#333333" stroke-width="1.5"/>')
    rect(MARGIN,footer_y,LEFT-MARGIN,course_height,'#595959');rect(content_right,footer_y,RIGHT,course_height,'#595959')
    for first,last,label in courses:
        x=LEFT+first*CW;cw=(last-first)*CW
        rect(x,footer_y,cw,course_height,'#595959');draw(label,x+cw/2,footer_y+4,cw-8,'#ffffff',True)
        out.append(f'<path d="M{x} {header_y} V{footer_y+course_height}" stroke="#555555" stroke-width="1.5"/>')
    draw(legend_lines,MARGIN,legend_y,legend_width)
    for n,(color,label) in enumerate([(COLORS['vega'],'Ведет кафедра Веги'),(COLORS['vm'],'Ведет кафедра ВМ'),(COLORS['other'],'Ведут другие кафедры'),('#ffffff','* Изменения')]):
        cw=min(300,width-2*MARGIN);rect(color_x,color_y+n*24,cw,24,color)
        text(color_x+4,color_y+n*24+16,label,12,'#c90000' if n==3 else '#111111',available=cw-8)
    out.append('</svg>');return ''.join(out)
