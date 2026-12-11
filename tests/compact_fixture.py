"""Synthetic, conflict-free sample for reviewing the compact sheet; no PDF import."""
from app import planner


def document():
    settings=planner.preset();settings['version']='11'
    rooms=['А-1','А-311','Б-209-1','И-312','ИВЦ-128','ФОК-10']
    settings['resources']['rooms']=[{'id':'r'+str(i),'name':room,'aliases':[]} for i,room in enumerate(rooms)]
    lessons=[];blocked=set();groups=settings['groups'];all_weeks=list(range(1,17))
    def add(day,slot,groups,**values):
        lessons.append({'subject':'Математический анализ','day':day,'slot':slot,'groups':groups,'weeks':all_weeks,'lesson_type':'практика',**values})
    for day,slot,group_ids,duration,subject,department in [
        ('Четверг',1,['g8','g9','g10','g11'],4,'НИР','vega'),
        ('Пятница',2,['g12','g13'],5,'Спецрасписание','other')]:
        add(day,slot,group_ids,duration=duration,subject=subject,lesson_type='блок',department=department)
        blocked.update((day,s,g) for s in range(slot,slot+duration) for g in group_ids)
    subjects=['Математический анализ','Дискретная математика','Информатика','Линейная алгебра и аналитическая геометрия',
              'Операционные системы','Иностранный язык','Методы и средства программирования','Проект. трансл.']
    for di,day in enumerate(planner.DAYS):
        for slot in range(1,8):
            for gi,g in enumerate(groups):
                if (day,slot,g['id']) in blocked:continue
                n=di*119+slot*17+gi;rule=n%6
                if rule==0:continue
                values={'subject':subjects[n%len(subjects)],'room':rooms[n%len(rooms)],
                    'department':'other' if n%7==0 else 'vm' if gi<7 else 'vega',
                    'lesson_type':'лекция' if n%3==0 else 'практика','changed':n%41==0}
                if rule==1:
                    add(day,slot,[g['id']],**values,weeks=list(range(1,17,2)))
                    add(day,slot,[g['id']],**{**values,'subject':subjects[(n+2)%len(subjects)]},weeks=list(range(2,17,2)))
                elif rule==2:
                    add(day,slot,[g['id']],**{**values,'subject':'Иностранный язык'},subgroup='1*')
                    add(day,slot,[g['id']],**{**values,'subject':'Иностранный язык','room':rooms[(n+1)%len(rooms)]},subgroup='2*')
                else:add(day,slot,[g['id']],**values)
    catalog={}
    for lesson in lessons:
        if not lesson.get('room'):continue
        variant=1 if lesson.get('subgroup')=='2*' else 0
        gi=int(lesson['groups'][0][1:]);key=f'r{gi}-{lesson["slot"]}-{variant}'
        name=('А-' if gi<8 else 'Б-')+str(100+gi*7+lesson['slot'])+('-2' if variant else '')
        catalog.setdefault(key,{'id':key,'name':name,'aliases':[]})
        lesson.update(room=name,room_id=key)
    settings['resources']['rooms']=list(catalog.values())
    return {'schema_version':2,'settings':settings,'lessons':lessons}
