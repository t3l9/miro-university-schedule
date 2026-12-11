"""Display notation from the compact university timetable. Stored fields stay full."""
VERSION='pdf-compact-2'
COLORS={'vm':'#fff56d','vega':'#eaff9f','other':'#d1f3ff'}
TYPES={'лекция':'лк','практика':'','лабораторная':'лаб.','семинар':'сем.','блок':''}
SUBJECTS={
    'математический анализ':'Мат. анализ',
    'дискретная математика':'Дискр. математика',
    'иностранный язык':'Ин. язык',
    'линейная алгебра и аналитическая геометрия':'Лин. алг. и ан. геом.',
    'операционные системы':'Опер. системы',
    'методы и средства программирования':'Мет. и ст. прогр-я',
    'введение в разработку программного обеспечения':'Введ. в разр. ПО',
    'основы российской государственности':'Осн. росс. госуд.',
    'теория вероятностей и математическая статистика':'ТВ и МС',
    'функциональный анализ':'Функц. анализ',
    'дифференциальная геометрия':'Дифф. геометрия',
    'физическая культура':'Физ-ра',
    'научно-исследовательская работа':'НИР',
}
LEGEND=[
    'Iн — нечётные недели; IIн — чётные недели',
    '10н — отдельная неделя; 1-12н — диапазон; 2,4,6,8н — перечень недель',
    'лк — лекция; лаб. — лабораторная; сем. — семинар; пг — подгруппа',
    '*пг — отдельное разбиение на подгруппы для иностранного языка',
    'Дист. — дистанционно; МП-1 — ул. Малая Пироговская, д. 1',
    'стр. 9 Полигон — проспект Вернадского, 78, строение 9; ФОК — физкультурно-оздоровительный комплекс',
    'кр. — кроме; * — изменения',
]


def legend(total=16):
    if total!=17:return list(LEGEND)
    return ['Без префикса — недели 1–16; Iн — нечётные 1–15; IIн — чётные 2–16; 17-я неделя указывается явно',*LEGEND[1:]]


def notation(total=16):return {'version':VERSION,'colors':COLORS,'types':TYPES,'subjects':SUBJECTS,'legend':legend(total)}


def subject_label(subject):return SUBJECTS.get(' '.join(subject.split()).casefold(),subject)


def week_label(weeks,total):
    weeks=sorted(weeks)
    if total==17 and weeks==list(range(1,18,2)):return 'Iн 1-17н'
    total=16 if total==17 else total
    if weeks==list(range(1,total+1)):return ''
    if weeks==list(range(1,total+1,2)):return 'Iн'
    if weeks==list(range(2,total+1,2)):return 'IIн'
    # Sparse selections stay explicit, as in 2,4,6,8н in the reference.
    if weeks==list(range(weeks[0],weeks[-1]+1)):
        return (str(weeks[0]) if len(weeks)==1 else f'{weeks[0]}-{weeks[-1]}')+'н'
    return ','.join(map(str,weeks))+'н'


def lesson_label(lesson,total):
    subject=subject_label(lesson['subject'])
    kind=TYPES[lesson['lesson_type']]
    if kind and not subject.rstrip('.').endswith(' '+kind.rstrip('.')):subject+=' '+kind
    if lesson['subgroup']:subject+=' ('+lesson['subgroup']+'пг)'
    return ' '.join(filter(None,[week_label(lesson['weeks'],total),subject]))


def room_label(lesson):
    room=lesson['room']
    if lesson['format']=='дистанционно':
        return room+' · Дист.' if room and room.casefold().rstrip('.') not in ('дист','дистанционно') else 'Дист.'
    return room


def background(lesson):
    return '#ffffff' if lesson['lesson_type']=='блок' and lesson['subject'].strip().casefold()=='спецрасписание' else COLORS[lesson['department']]
