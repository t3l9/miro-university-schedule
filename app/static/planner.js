'use strict';
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const shortDays = ['Пн','Вт','Ср','Чт','Пт','Сб'];
const plural = (n,one,few,many) => n%100>=11&&n%100<=14?many:n%10===1?one:n%10>=2&&n%10<=4?few:many;
// The server snapshot never contains unsaved form values.
let state, day = '', editing = null, editingTemplate = null, toastTimer, activeView = 'schedule';
const ui = {
  load:{requestId:0,acceptedId:0,active:0,minimumRevision:0,error:null},
  editors:{
    lesson:{draft:null,baseline:null,revision:null,dirty:false,saving:false,closing:false},
    template:{draft:null,baseline:null,revision:null,dirty:false,saving:false,closing:false},
    period:{draft:null,baseline:null,revision:null,dirty:false,saving:false,closing:false},
    version:{draft:null,baseline:null,revision:null,dirty:false,saving:false,closing:false},
    settings:{draft:null,baseline:null,revision:null,dirty:false,saving:false,closing:false,timeValues:[]}
  },
  workspaceBusy:false,
  publication:{epoch:0,pollingJob:null,starting:false}
};
const form = $('#lesson-form');
const field = name => form.elements.namedItem(name);
const templateForm = $('#template-form');
const templateField = name => templateForm.elements.namedItem('tpl_' + name);
function templateDraft() {
  const raw = Object.fromEntries(new FormData(templateForm));
  const data = Object.fromEntries(Object.entries(raw).map(([k,v]) => [k.replace(/^tpl_/,''), v]));
  return {...data,teacher_id:data.teacher_id||null,room_id:data.room_id||null,duration:Number(data.duration)};
}
function lessonDraft() {
  const data = Object.fromEntries(new FormData(form));
  return {...data,teacher_id:data.teacher_id||null,room_id:data.room_id||null,slot:Number(data.slot),duration:Number(data.duration),groups:selectedGroups(),
          weeks:selectedWeeks(),changed:field('changed').checked};
}
function settingsDraft() {
  const owner = $('#settings-form');
  syncTimeValues();
  const data = Object.fromEntries(new FormData(owner));
  return {...data,resources:catalogDraft(),weeks_count:Number(data.weeks_count),slots_count:Number(data.slots_count),
    slot_times:ui.editors.settings.timeValues.slice(0,Number(data.slots_count)),
    groups:[...document.querySelectorAll('.settings-group-row')].map(row=>({id:row.dataset.id,
      name:row.querySelector('[data-group-field=name]').value,course:row.querySelector('[data-group-field=course]').value}))};
}
function trackEditor(kind) {
  const editor = ui.editors[kind];
  editor.draft = kind === 'lesson' ? lessonDraft() : kind === 'template' ? templateDraft() : kind==='settings'?settingsDraft():Object.fromEntries(new FormData($('#'+kind+'-form')));
  editor.dirty = JSON.stringify(editor.draft) !== editor.baseline;
}
function beginEditor(kind) {
  const editor = ui.editors[kind];
  editor.revision = state.revision;
  trackEditor(kind);
  editor.baseline = JSON.stringify(editor.draft);
  editor.dirty = false; $('#'+kind+'-form').dataset.state='editing';
}
function finishEditor(kind) {
  const editor = ui.editors[kind];
  editor.dirty = false; editor.draft = null; editor.baseline = null;
  $('#'+kind+'-dialog').close(); $('#'+kind+'-form').dataset.state='idle';
}
function setEditorSaving(kind,value) {
  const editor = ui.editors[kind], owner = $('#'+kind+'-form');
  editor.saving = value;
  if (value) {
    editor.disabled = new Map([...owner.querySelectorAll('input,select,textarea,button')].map(n=>[n,n.disabled]));
    editor.disabled.forEach((previous,n)=>n.disabled=true);
  } else {
    editor.disabled?.forEach((previous,n)=>n.disabled=previous);
    editor.disabled = null;
  }
  owner.dataset.state = value ? 'saving' : $('#'+kind+'-dialog').open ? 'editing' : 'idle';
  $('#save-'+kind).textContent = value ? 'Сохраняем…' : kind === 'lesson' ? 'Сохранить занятие' : (editor.saveLabel||({template:'Сохранить шаблон',settings:'Сохранить настройки',period:'Создать период',version:'Сохранить версию'})[kind]);
}
async function closeEditorForm(kind) {
  const editor = ui.editors[kind];
  if (editor.saving || editor.closing) return;
  editor.closing = true;
  try {
    trackEditor(kind);
    if (editor.dirty && !await confirmAction('Закрыть без сохранения?',
       'Введенные изменения будут потеряны.','Закрыть')) return;
    finishEditor(kind);
  } finally { editor.closing = false; }
}
async function refreshAfterSave(message) {
  try { await load(); toast(message); }
  catch (error) { toast(message+'. Не удалось обновить таблицу; обновите страницу.'); }
}

function toast(text) { clearTimeout(toastTimer); $('#toast').textContent = text; $('#toast').hidden = false; toastTimer = setTimeout(() => $('#toast').hidden = true, 5000); }
async function api(url, method='GET', body, options={}) {
  const headers = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (method !== 'GET' && state) headers['If-Match'] = String(options.expected ?? state.revision);
  const res = await fetch(url, {method, headers, body: body === undefined ? undefined : JSON.stringify(body)});
  const data = await res.json();
  if (!res.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map(d => d.msg).join('; ') : data.detail;
    const error = new Error(data.error || detail || 'Не удалось выполнить действие.');
    if(res.status>=500 && data.request_id) error.message+=' · Код запроса: '+data.request_id;
    error.issues = Array.isArray(data.detail) ? data.detail.map(d => ({name:d.loc?.filter(v=>v!=='body').join('.'), message:d.msg})) : []; error.conflicts = data.conflicts || []; error.status = res.status; throw error;
  }
  if (method !== 'GET' && Number.isInteger(data.revision)) ui.load.minimumRevision = Math.max(ui.load.minimumRevision,data.revision);
  return data;
}
function showError(target, error) {
  target.hidden = false;
  target.innerHTML = esc(error.message) + (error.conflicts?.length ? '<ul>' + error.conflicts.map(c => `<li>${esc(c.subject)} · ${esc(c.reasons.join('; '))} · недели ${esc(c.weeks.join(', '))}</li>`).join('') + '</ul>' : '');
  const owner = target.closest('form');
  const issues = [...(error.issues || [])];
  if (owner === form) for (const conflict of error.conflicts || []) for (const reason of conflict.reasons) {
    const name = reason.startsWith('Преподаватель:') ? 'teacher' : reason.startsWith('Аудитория:') ? 'room' : reason.startsWith('Группа:') ? 'groups' : null;
    if (name) issues.push({name,message:`Пересечение с «${conflict.subject}», недели ${conflict.weeks.join(', ')}. ${reason}`});
  }
  const first = owner && displayFieldErrors(owner, issues);
  if (first) first.focus(); else target.scrollIntoView({block:'nearest'});
}
// Field messages share one accessible presentation for native and API validation.
let errorSequence = 0;
function clearFieldErrors(owner) {
  owner.querySelectorAll('.field-error').forEach(n => n.remove());
  owner.querySelectorAll('[aria-invalid]').forEach(n => n.removeAttribute('aria-invalid'));
  owner.querySelectorAll('[data-error-description]').forEach(n => {
    const ids = (n.getAttribute('aria-describedby') || '').split(' ').filter(id => id !== n.dataset.errorDescription);
    if (ids.length) n.setAttribute('aria-describedby', ids.join(' ')); else n.removeAttribute('aria-describedby');
    delete n.dataset.errorDescription;
  });
}
function displayFieldErrors(owner, issues) {
  clearFieldErrors(owner);
  let first;
  const seen = new Set();
  for (const issue of issues) {
    const parts = (issue.name || '').split('.');
    let control = owner.elements.namedItem(parts[0]);
    if (parts[0] === 'groups' && owner.id === 'settings-form') {
      control = owner.querySelectorAll('.settings-group-row')[Number(parts[1])]?.querySelector(`[data-group-field="${parts[2] === 'course' ? 'course' : 'name'}"]`);
    }
    if(parts[0]==='resources') control=owner.querySelectorAll('#catalog-'+parts[1]+' .resource-row')[Number(parts[2])]?.querySelector('[data-resource="'+parts[3]+'"]');
    if (parts[0] === 'slot_times') control = owner.querySelectorAll('#slot-time-inputs input')[Number(parts[1])];
    const container = control?.closest('label') || owner.querySelector(`[data-field="${parts[0]}"]`);
    if (!container || seen.has(container)) continue;
    seen.add(container);
    const message = document.createElement('span');
    message.className = 'field-error'; message.id = 'field-error-' + (++errorSequence); message.textContent = issue.message;
    container.append(message);
    const controls = control ? [control] : [...container.querySelectorAll('input')];
    container.setAttribute('aria-invalid', 'true');
    controls.forEach(n => { n.setAttribute('aria-invalid','true'); n.dataset.errorDescription=message.id; n.setAttribute('aria-describedby', [n.getAttribute('aria-describedby'),message.id].filter(Boolean).join(' ')); });
    first ||= controls[0];
    const details = container.closest('details'); if (details) details.open = true;
  }
  return first;
}
function validateForm(owner) {
  clearFieldErrors(owner);
  const issues = [];
  owner.querySelectorAll('input,select,textarea').forEach(control => {
    if (control.disabled || control.type === 'checkbox') return;
    let message = '';
    if (control.required && !control.value.trim()) message = 'Заполните это поле.';
    else if (!control.validity.valid) message = control.validity.rangeUnderflow || control.validity.rangeOverflow ? `Введите число от ${control.min} до ${control.max}.` : 'Проверьте значение поля.';
    if (message) {
      let name = control.name;
      const row = control.closest('.settings-group-row');
      if (row) name = `groups.${[...owner.querySelectorAll('.settings-group-row')].indexOf(row)}.${control.dataset.groupField}`;
      const resource=control.closest('.resource-row');
      if(resource) {const kind=resource.parentElement.id.replace('catalog-','');name=`resources.${kind}.${[...resource.parentElement.children].indexOf(resource)}.${control.dataset.resource}`;}
      issues.push({name,message});
    }
  });
  if (owner === form) {
    if (!selectedGroups().length) issues.push({name:'groups',message:'Выберите хотя бы одну группу.'});
    if (!selectedWeeks().length) issues.push({name:'weeks',message:'Выберите хотя бы одну учебную неделю.'});
    if (Number(field('slot').value)+Number(field('duration').value)-1 > (ui.editors.lesson.slotsCount ?? state.settings.slots_count)) issues.push({name:'duration',message:'Занятие должно закончиться до последней пары дня.'});
  }
  if (issues.length) { const error = new Error('Проверьте отмеченные поля.'); error.issues = issues; throw error; }
}
function confirmAction(title, text, label='Продолжить') {
  return new Promise(resolve => {
    const dialog = $('#confirm-dialog');
    $('#confirm-title').textContent = title; $('#confirm-text').textContent = text; $('#confirm-ok').textContent = label;
    const finish = result => { dialog.close(); dialog.oncancel = null; resolve(result); };
    $('#confirm-ok').onclick = () => finish(true); $('#confirm-cancel').onclick = () => finish(false);
    dialog.oncancel = e => { e.preventDefault(); finish(false); }; dialog.showModal();
  });
}
function weekLabel(weeks, total=state.settings.weeks_count) {
  const all = Array.from({length:total}, (_,i) => i+1);
  const eq = a => JSON.stringify(a) === JSON.stringify(weeks);
  if (eq(all)) return 'Все недели';
  if (eq(all.filter(n => n%2))) return 'I · нечетные';
  if (eq(all.filter(n => !(n%2)))) return 'II · четные';
  const ranges = []; let start = weeks[0], end = start;
  for (const n of weeks.slice(1)) { if (n === end+1) end=n; else {ranges.push(start===end ? start : `${start}–${end}`); start=end=n;} }
  if (start) ranges.push(start===end ? start : `${start}–${end}`);
  return ranges.length ? ranges.join(', ') + ' нед.' : 'Недели не выбраны';
}
function populateFilters() {
  const prev = {course:$('#course-filter').value, group:$('#group-filter').value, week:$('#week-filter').value};
  const courses = [...new Set(state.settings.groups.map(g => g.course))];
  $('#course-filter').innerHTML = '<option value="">Все курсы</option>' + courses.map(c => `<option>${esc(c)}</option>`).join('');
  $('#course-filter').value = courses.includes(prev.course) ? prev.course : '';
  groupOptions(prev.group);
  $('#week-filter').innerHTML = '<option value="0">Все недели</option>' + Array.from({length:state.settings.weeks_count}, (_,i) => `<option value="${i+1}">${i+1} неделя · ${i%2 ? 'II' : 'I'}</option>`).join('');
  $('#week-filter').value = Number(prev.week) <= state.settings.weeks_count ? (prev.week || '0') : '0';
}
function groupOptions(selected='') {
  const groups = state.settings.groups.filter(g => !$('#course-filter').value || g.course === $('#course-filter').value);
  $('#group-filter').innerHTML = '<option value="">Все группы</option>' + groups.map(g => `<option value="${esc(g.id)}">${esc(g.name)}</option>`).join('');
  $('#group-filter').value = groups.some(g => g.id === selected) ? selected : '';
}
function updatePublication() {
  const pub = state.publication;
  const working = pub?.status === 'running';
  $('#publication-error').hidden = pub?.status !== 'error';
  $('#publication-error').textContent = pub?.status === 'error' ? 'Публикация не завершена: '+pub.error+(pub.error_id?' · Код ошибки: '+pub.error_id:'')+' Повторите публикацию после устранения ошибки.' : '';
  $('#publish-button').disabled = !!working || ui.workspaceBusy || ui.publication.starting || state.revision < ui.load.minimumRevision;
  $('#publish-button').textContent = working ? 'Публикуем…' : 'Опубликовать на доску';
  const phaseLabel = {queued:'Публикация в очереди…',prepared:'Все листы подготовлены…',submitting:'Создаем доску с недельным листом…',verifying:'Проверяем опубликованные листы…'};
  const academicCurrent=!!pub?.board_url&&pub.published_revision===state.revision&&state.revision>=ui.load.minimumRevision;
  const current=academicCurrent&&pub.published_layout===state.notation.version;
  $('#save-state').title = 'Статус относится к последней подтвержденной публикации. Ручные изменения на cnvs.app не проверяются.';
  $('#save-state').dataset.saved = String(state.revision >= ui.load.minimumRevision);
  $('#save-state').dataset.current = String(current);
  $('#save-state').textContent = state.revision < ui.load.minimumRevision ? 'Изменения сохранены; обновляем таблицу…' : working ? (phaseLabel[pub.phase] || 'Готовим листы расписания…') : current ? 'Опубликована текущая ревизия' : academicCurrent&&!current?'Новое оформление еще не опубликовано':'Черновик сохранен' + (pub?.board_url ? ' · есть неопубликованные изменения' : '');
  $('#board-link').textContent = working || pub?.status === 'error' ? 'Последняя успешная публикация' : 'Открыть доску';
  $('#board-link').hidden = !pub?.board_url; if (pub?.board_url) $('#board-link').href = pub.board_url;
  updateWorkspaceControls();
}
function indexScheduleCells(lessons) {
  const cells=new Map();
  for(const lesson of lessons) for(let slot=lesson.slot;slot<lesson.slot+lesson.duration;slot++) for(const group of lesson.groups) {
    const key=JSON.stringify([lesson.day,slot,group]);
    if(!cells.has(key)) cells.set(key,[]);
    cells.get(key).push(lesson);
  }
  for(const cell of cells.values()) cell.sort((a,b)=>a.weeks[0]-b.weeks[0]||a.subgroup.localeCompare(b.subgroup));
  return cells;
}
function compactSubject(value) {
  const key=value.trim().replace(/\s+/gu,' ').toLocaleLowerCase();
  return state.notation.subjects[key]||value;
}
function compactWeeks(weeks) {
  const total=state.settings.weeks_count===17?16:state.settings.weeks_count;
  const all=Array.from({length:total},(_,i)=>i+1),eq=a=>JSON.stringify(a)===JSON.stringify(weeks);
  if(state.settings.weeks_count===17&&eq(Array.from({length:9},(_,i)=>1+i*2)))return 'Iн 1-17н';
  if(eq(all)) return '';
  if(eq(all.filter(n=>n%2))) return 'Iн';
  if(eq(all.filter(n=>!(n%2)))) return 'IIн';
  if(weeks.every((n,i)=>n===weeks[0]+i)) return (weeks.length===1?weeks[0]:weeks[0]+'-'+weeks.at(-1))+'н';
  return weeks.join(',')+'н';
}
function compactLabel(lesson) {
  let label=compactSubject(lesson.subject),kind=state.notation.types[lesson.lesson_type];
  if(kind&&!label.replace(/\.$/u,'').endsWith(' '+kind.replace(/\.$/u,''))) label+=' '+kind;
  if(lesson.subgroup) label+=' ('+lesson.subgroup+'пг)';
  return [compactWeeks(lesson.weeks),label].filter(Boolean).join(' ');
}
function compactRoom(lesson) {
  if(lesson.format!=='дистанционно') return lesson.room;
  return lesson.room&&!['дист','дистанционно'].includes(lesson.room.toLocaleLowerCase().replace(/\.$/u,''))?lesson.room+' · Дист.':'Дист.';
}
function applyTableZoom() {
  if($('#workspace').hidden)return;
  const value=$('#table-zoom').value,table=$('#schedule-table'),paper=$('#table-paper'),overview=value==='fit';
  table.dataset.overview=String(overview);table.style.zoom='1';table.style.transform='none';table.style.margin='0';
  table.style.position=overview?'absolute':'relative';
  const width=Number(table.dataset.width),height=table.offsetHeight;
  const scale=overview?Math.min(1,($('#table-scroll').clientWidth-2)/width,($('#table-scroll').clientHeight-2)/height):Number(value)/100;
  if(overview)table.style.transform='scale('+scale+')';else table.style.zoom=String(scale);
  paper.style.width=Math.ceil(width*scale)+'px';paper.style.height=Math.ceil(height*scale)+'px';
  paper.style.marginInline=overview?'auto':'0';paper.style.overflow=overview?'hidden':'visible';
  $('#overview-edit').hidden=!overview;
  $('#grid-hint').textContent=overview?'Весь лист, как в PDF. Нажмите на лист или выберите 100%, чтобы редактировать.':'Нажмите занятие для редактирования, пустую ячейку - для добавления. Полные сведения - в форме.';
}
function formatVersion(value, capitalized=true) {
  const text = String(value ?? '').trim();
  if (!text) return '';
  if (/^версия(?:\s|$)/iu.test(text)) {
    const stripped = text.replace(/^(?:версия\s+)+/iu, '').trim();
    const clean = stripped ? 'версия ' + stripped : 'версия';
    return capitalized ? clean[0].toLocaleUpperCase() + clean.slice(1) : clean;
  }
  return (capitalized ? 'Версия ' : 'версия ') + text;
}
function render() {
  const settings=state.settings,overview=$('#table-zoom').value==='fit';
  $('#term-label').textContent=`${settings.academic_year} учебный год · ${formatVersion(settings.version, true)}`;
  $('#day-tabs').innerHTML=state.days.map((d,i)=>`<button type="button" data-day="${esc(d)}" class="${d===day?'active':''}" aria-pressed="${d===day}"><span class="day-long">${esc(d)}</span><span class="day-short-tab">${shortDays[i]}</span></button>`).join('')+`<button type="button" data-day="" class="${!day?'active':''}" aria-pressed="${!day}"><span class="day-long">Вся неделя</span><span class="day-short-tab">Неделя</span></button>`;
  const groups=settings.groups.filter(g=>(!$('#course-filter').value||g.course===$('#course-filter').value)&&(!$('#group-filter').value||g.id===$('#group-filter').value));
  const week=Number($('#week-filter').value),search=$('#search-filter').value.trim().toLowerCase();
  const lessons=state.lessons.filter(l=>(!week||l.weeks.includes(week))&&(!search||[l.subject,compactSubject(l.subject),l.teacher,l.room,l.notes].join(' ').toLowerCase().includes(search)));
  const cells=indexScheduleCells(lessons),days=day?[day]:state.days,covered=new Set(),spans=new Map();
  for(const d of days) for(const g of groups) for(let slot=1;slot<=settings.slots_count;slot++) {
    const key=JSON.stringify([d,slot,g.id]),cell=cells.get(key)||[];
    if(covered.has(key)||cell.length!==1) continue;
    const lesson=cell[0];if(lesson.slot!==slot||lesson.duration<2) continue;
    const keys=Array.from({length:lesson.duration},(_,i)=>JSON.stringify([d,slot+i,g.id]));
    if(keys.every(k=>cells.get(k)?.length===1&&cells.get(k)[0].id===lesson.id)) {spans.set(key,lesson.duration);keys.slice(1).forEach(k=>covered.add(k));}
  }
  let courses='',i=0;
  while(i<groups.length) {let j=i+1;while(j<groups.length&&groups[j].course===groups[i].course)j++;courses+=`<th colspan="${j-i}">${esc(groups[i].course)}</th>`;i=j;}
  const width=128+groups.length*224;
  let html=`<caption><strong>${esc(settings.title.toLocaleUpperCase())} ${esc(settings.academic_year)} УЧЕБНОГО ГОДА</strong><span>${esc(formatVersion(settings.version, false))}</span></caption><colgroup><col style="width:32px"><col style="width:32px">${groups.map(()=>'<col style="width:224px">').join('')}<col style="width:32px"><col style="width:32px"></colgroup><thead><tr class="group-row"><th class="corner" colspan="2">День / пара</th>${groups.map(g=>`<th scope="col">${esc(g.name)}</th>`).join('')}<th colspan="2" class="mirror-corner"></th></tr></thead><tbody>`;
  for(const d of days) for(let slot=1;slot<=settings.slots_count;slot++) {
    html+=`<tr class="${slot===1?'day-start':''}">`;
    if(slot===1)html+=`<th class="day" aria-label="${esc(d)}" rowspan="${settings.slots_count}" scope="rowgroup">${shortDays[state.days.indexOf(d)].toLocaleUpperCase()}</th>`;
    html+=`<th class="time" scope="row" title="${esc(settings.slot_times[slot-1])}">${slot}</th>`;
    for(const g of groups) {
      const key=JSON.stringify([d,slot,g.id]),cell=cells.get(key)||[];if(covered.has(key))continue;
      const duration=spans.get(key)||1,tag=overview?'div':'button';
      html+=`<td class="cell ${cell.length?'has-lessons':''} ${duration>1?'merged-cell':''}" rowspan="${duration}" ${duration>1?`style="background:${state.notation.colors[cell[0].department]}"`:''} data-drop-day="${esc(d)}" data-drop-slot="${slot}" data-drop-group="${esc(g.id)}">`;
      html+=cell.map(l=>{
        const details=[l.subject,l.teacher,l.room,l.notes,weekLabel(l.weeks),l.subgroup?l.subgroup+' пг':'',l.duration>1?l.duration+' пары':'',l.changed?'Изменено':''].filter(Boolean).join(' · ');
        const teacherLine=!overview&&l.teacher?`<span class="lesson-teacher">${esc(l.teacher)}</span>`:'';
        return `<${tag} ${overview?'':'type="button" draggable="true"'} class="lesson-card ${esc(l.department)} ${l.lesson_type==='блок'&&!compactRoom(l)?'block-card':''} ${l.lesson_type==='блок'&&l.subject.trim().toLocaleLowerCase()==='спецрасписание'?'special-block':''} ${l.changed?'changed':''}" data-lesson="${l.id}" title="${esc(details)}" aria-label="${esc(details)}" ${duration>1?`style="min-height:${duration*(overview?32:44)}px"`:''}><span class="lesson-subject"><span class="lesson-title">${l.changed?'<span class="change-mark" aria-label="Изменено">*</span>':''}${esc(compactLabel(l))}</span>${teacherLine}</span><span class="lesson-room">${esc(compactRoom(l))}</span></${tag}>`;
      }).join('');
      if(!overview && cell.length < 2) html+=`<button type="button" class="cell-add ${cell.length?'compact':''}" data-add="1" data-day="${esc(d)}" data-slot="${slot}" data-group="${esc(g.id)}" aria-label="Добавить занятие: ${esc(g.name)}, ${esc(d)}, ${slot} пара"><span><i class="ui-icon icon-plus" aria-hidden="true"></i>Добавить</span></button>`;
      html+='</td>';
    }
    html+=`<th class="time mirror" aria-hidden="true">${slot}</th>`;
    if(slot===1) html+=`<th class="day mirror" aria-hidden="true" rowspan="${settings.slots_count}">${shortDays[state.days.indexOf(d)].toLocaleUpperCase()}</th>`;
    html+='</tr>';
  }
  html+=`</tbody><tfoot><tr class="course-row"><th colspan="2"></th>${courses}<th colspan="2"></th></tr></tfoot>`;
  const table=$('#schedule-table');table.innerHTML=html;table.style.width=width+'px';table.dataset.width=width;table.hidden=false;$('#loading').hidden=true;
  $('#notation-legend').replaceChildren(...state.notation.legend.map(text=>{const line=document.createElement('span');line.textContent=text;return line;}));
  const templates=state.settings.templates||[];
  const datalistSources={
    subjects:[...state.lessons.map(l=>l.subject),...templates.map(t=>t.subject)],
    teachers:[...state.lessons.map(l=>l.teacher),...templates.map(t=>t.teacher),...state.settings.resources.teachers.map(r=>r.name)],
    rooms:[...state.lessons.map(l=>l.room),...templates.map(t=>t.room),...state.settings.resources.rooms.map(r=>r.name)]
  };
  for(const [id,values] of Object.entries(datalistSources)) $('#'+id).innerHTML=[...new Set(values.filter(Boolean))].sort().map(v=>`<option value="${esc(v)}"></option>`).join('');
  const hasFilters=Boolean($('#course-filter').value||$('#group-filter').value||Number($('#week-filter').value)||search);
  $('#reset-filters').classList.toggle('is-active',hasFilters);
  const shownCount=lessons.filter(l=>l.groups.some(gid=>groups.some(g=>g.id===gid))&&(!day||l.day===day)).length;
  $('#filter-summary').textContent=hasFilters||day?`Показано: ${shownCount} из ${state.lessons.length}`:`Всего: ${state.lessons.length} ${plural(state.lessons.length,'занятие','занятия','занятий')}`;
  applyTableZoom();updatePublication();renderDatabase();renderWorkspace();
}
function renderLoadState() {
  $('#workspace').setAttribute('aria-busy',String(ui.load.active>0));
  for (const id of ['add-button','settings-button','database-add','database-extract','new-period','new-version']) $('#'+id).disabled = !state || ui.workspaceBusy || state.revision < ui.load.minimumRevision;
  if (state) {updatePublication();updateWorkspaceControls();}
  $('#load-status').hidden = !ui.load.error && !ui.load.active;
  $('#load-status').textContent = ui.load.error ? 'Не удалось обновить данные: '+ui.load.error+'. Обновите страницу.' : 'Обновляем серверный снимок…';
  if (!state) {
    $('#publish-button').disabled = true;
    if (ui.load.error) {
      $('#loading').innerHTML = 'Не удалось загрузить черновик. <button class="button" id="retry-load">Повторить</button>';
      $('#retry-load').onclick = ()=>load().catch(()=>{});
    }
  }
}
async function load() {
  const id = ++ui.load.requestId, epoch = ui.publication.epoch;
  ui.load.active++; ui.load.error = null; renderLoadState();
  try {
    const incoming = await api('/api/planner');
    const floor = Math.max(ui.load.minimumRevision,state?.revision ?? -1);
    if (incoming.revision < floor || (incoming.revision === state?.revision && id < ui.load.acceptedId)) {
      if ((state?.revision ?? -1) < ui.load.minimumRevision) throw new Error('Сервер вернул предыдущую ревизию');
      return false;
    }
    state = epoch === ui.publication.epoch || !state ? incoming : {...incoming,publication:state.publication};
    ui.load.acceptedId = id; ui.load.error = null;
    populateFilters(); render();
    if (state.publication?.status === 'running') pollPublication();
    return true;
  } catch (error) {
    if (id < ui.load.acceptedId) return false;
    ui.load.error = error.message;
    throw error;
  } finally { ui.load.active--; renderLoadState(); }
}
function sheetParams() {
  const params = new URLSearchParams({week:$('#week-filter').value});
  for (const [key,value] of Object.entries({day,group:$('#group-filter').value,course:$('#course-filter').value,search:$('#search-filter').value.trim()})) if (value) params.set(key,value);
  return params;
}
function selectedWeeks() { return [...document.querySelectorAll('#week-checks input:checked')].map(n=>Number(n.value)); }
function selectedGroups() { return [...document.querySelectorAll('#group-checks input:checked')].map(n=>n.value); }
function updateWeeksCaption() { $('#weeks-caption').textContent = weekLabel(selectedWeeks(),ui.editors.lesson.weeksCount ?? state.settings.weeks_count); }
function populateLessonChoices(targetField=field) {
  const labels = {
    subgroup: {'':'Вся группа', '1*':'1* · иностранный язык', '2*':'2* · иностранный язык'},
    department: {vm:'Кафедра ВМ', vega:'Кафедра Веги', other:'Другая кафедра'}
  };
  for (const [name, values] of Object.entries(state.choices)) {
    const el = targetField(name);
    if (el) el.replaceChildren(...values.map(value => new Option(labels[name]?.[value] ?? value, value)));
  }
}
function applyTemplateToLessonForm(template) {
  if (!template) return;
  for (const key of ['subject','lesson_type','department','duration','format','teacher','room','notes']) {
    const el = field(key);
    if (el && template[key] !== undefined && template[key] !== null) el.value = String(template[key]);
  }
  for (const kind of ['teacher','room']) {
    const idVal = template[kind+'_id'] || '';
    const el = field(kind+'_id');
    el.value = [...el.options].some(o => o.value === idVal) ? idVal : '';
  }
  if (template.teacher_id || template.room_id) $('#resource-links').open = true;
  updateResourceStatus();
  trackEditor('lesson');
}
function renderGroupChecks(groups, selectedIds) {
  const byCourse = [];
  for (const g of groups) {
    let bucket = byCourse.find(b => b.course === g.course);
    if (!bucket) { bucket = {course: g.course, items: []}; byCourse.push(bucket); }
    bucket.items.push(g);
  }
  $('#group-checks').innerHTML = byCourse.map(b =>
    `<div class="group-course-block"><button type="button" class="group-course-btn" data-toggle-course="${esc(b.course)}">${esc(b.course)}</button><div class="group-course-grid">${b.items.map(g => `<label><input type="checkbox" value="${esc(g.id)}" ${selectedIds.includes(g.id)?'checked':''}>${esc(g.name)}</label>`).join('')}</div></div>`
  ).join('');
}
function openEditor(lesson=null, cell={}, template=null) {
  if(ui.workspaceBusy)return;
  if(state.revision < ui.load.minimumRevision) { toast('Дождитесь обновления серверного снимка.'); return; }
  editing = lesson?.id || null; clearFieldErrors(form); form.reset(); $('#lesson-error').hidden = true;
  const settings=state.settings;
  const templates=settings.templates||[];
  ui.editors.lesson.weeksCount = settings.weeks_count;
  ui.editors.lesson.slotsCount = settings.slots_count;
  ui.editors.lesson.groups = structuredClone(settings.groups);
  ui.editors.lesson.resources=structuredClone(settings.resources);
  for(const kind of ['teacher','room']) field(kind+'_id').innerHTML='<option value="">Без выбора записи</option>'+settings.resources[kind==='teacher'?'teachers':'rooms'].map(r=>`<option value="${esc(r.id)}">${esc(r.name)} · ${esc(r.description||r.id)}</option>`).join('');
  populateLessonChoices();
  field('day').innerHTML = state.days.map(d=>`<option>${esc(d)}</option>`).join('');
  field('slot').innerHTML = Array.from({length:settings.slots_count},(_,i)=>{const t=settings.slot_times?.[i];return `<option value="${i+1}">${i+1} пара${t?' · '+esc(t):''}</option>`;}).join('');
  field('duration').innerHTML = Array.from({length:settings.slots_count},(_,i)=>`<option value="${i+1}">${i+1} ${plural(i+1,'пара','пары','пар')}</option>`).join('');
  const defaults={subject:'',day:cell.day||day||state.days[0],slot:cell.slot||1,duration:1,groups:[cell.group||$('#group-filter').value||settings.groups.find(g=>!$('#course-filter').value||g.course===$('#course-filter').value)?.id||settings.groups[0].id],weeks:Number($('#week-filter').value)?[Number($('#week-filter').value)]:Array.from({length:settings.weeks_count},(_,i)=>i+1),subgroup:'',lesson_type:'лекция',teacher_id:null,room_id:null,teacher:'',room:'',format:'очно',department:'vm',notes:'',changed:false};
  const values = lesson ? lesson : template ? {...defaults, subject:template.subject, lesson_type:template.lesson_type, department:template.department, duration:Math.min(template.duration, settings.slots_count), format:template.format, teacher_id:template.teacher_id||null, teacher:template.teacher||'', room_id:template.room_id||null, room:template.room||'', notes:template.notes||''} : defaults;
  $('#template-picker').hidden = !!editing || !templates.length;
  $('#lesson-template-select').innerHTML = '<option value="">Без шаблона (заполнить вручную)</option>' + templates.map(t => {
    const meta = [t.lesson_type, t.teacher, t.room].filter(Boolean).join(' · ');
    return `<option value="${esc(t.id)}">${esc(t.subject)}${meta?' ('+esc(meta)+')':''}</option>`;
  }).join('');
  $('#lesson-template-select').value = template?.id || '';
  $('#resource-links').open=!!(values.teacher_id||values.room_id);
  for (const [key,value] of Object.entries(values)) {const el=field(key);if(el){const normalizedValue=value??'';if(el.type==='checkbox') el.checked=value; else {
    // Preserve a stored value even if a newer/older server omitted its option.
    if (el.tagName === 'SELECT' && ![...el.options].some(option => option.value === String(normalizedValue))) el.add(new Option(String(normalizedValue), String(normalizedValue)));
    el.value=normalizedValue;
  }}}
  renderGroupChecks(settings.groups, values.groups);
  $('#week-checks').innerHTML = Array.from({length:settings.weeks_count},(_,i)=>`<label><input type="checkbox" value="${i+1}" aria-label="${i+1} учебная неделя" ${values.weeks.includes(i+1)?'checked':''}><span>${i+1}</span></label>`).join('');
  $('#lesson-heading').textContent = editing ? 'Редактировать занятие' : template ? 'Занятие по шаблону' : 'Новое занятие';
  const slotTime = settings.slot_times?.[values.slot - 1];
  $('#lesson-context').textContent = lesson ? `${lesson.day} · ${lesson.slot} пара${slotTime?' · '+slotTime:''}` : cell.day ? `${cell.day} · ${cell.slot} пара${slotTime?' · '+slotTime:''}` : 'Занятие в черновике';
  $('#delete-lesson').hidden = !editing;
  $('#save-as-template').checked = false;
  $('#save-template-wrap').hidden = !!template;
  beginEditor('lesson');updateWeeksCaption();updateResourceStatus();
  if (!$('#lesson-dialog').open) $('#lesson-dialog').showModal();
  if (template) field('day').focus(); else field('subject').focus();
}
function closeEditor() { return closeEditorForm('lesson'); }
function formPayload() {
  validateForm(form); trackEditor('lesson');
  return structuredClone(ui.editors.lesson.draft);
}
function setSaving(value) { setEditorSaving('lesson',value); }
form.addEventListener('submit',async e=>{
  e.preventDefault(); if (ui.editors.lesson.saving) return;
  $('#lesson-error').hidden = true;
  try {
    const data = formPayload(); const shouldSaveTemplate = $('#save-as-template').checked; setSaving(true);
    const saved = await api('/api/planner/lessons'+(editing?'/'+editing:''),editing?'PUT':'POST',data,{expected:ui.editors.lesson.revision});
    if (shouldSaveTemplate) {
      const existing = state.settings.templates || [];
      const next = [...existing, {
        id: 'tpl-' + crypto.randomUUID(),
        subject: data.subject, lesson_type: data.lesson_type, department: data.department,
        duration: data.duration, format: data.format,
        teacher_id: data.teacher_id || null, teacher: data.teacher || '',
        room_id: data.room_id || null, room: data.room || '', notes: data.notes || ''
      }];
      try { await api('/api/planner/templates', 'PUT', next, {expected: saved.revision}); } catch (_) {}
    }
    finishEditor('lesson'); refreshAfterSave(shouldSaveTemplate ? 'Занятие и шаблон сохранены' : 'Занятие сохранено в черновике');
  } catch (error) { setSaving(false); showError($('#lesson-error'),error); }
  finally { setSaving(false); }
});
$('#lesson-template-select').onchange = e => {
  const tpl = (state.settings.templates || []).find(t => t.id === e.target.value);
  if (tpl) { applyTemplateToLessonForm(tpl); $('#save-as-template').checked = false; }
};
$('#group-checks').addEventListener('click', e => {
  const btn = e.target.closest('[data-toggle-course]');
  if (!btn) return;
  const block = btn.closest('.group-course-block');
  const boxes = [...block.querySelectorAll('input[type=checkbox]')];
  const allChecked = boxes.every(b => b.checked);
  boxes.forEach(b => b.checked = !allChecked);
  trackEditor('lesson');
});
form.addEventListener('input',()=>trackEditor('lesson'));
form.addEventListener('change',()=>{trackEditor('lesson');updateWeeksCaption();updateResourceStatus();});
$('#close-lesson').onclick=closeEditor;
$('#lesson-dialog').addEventListener('cancel',e=>{e.preventDefault();closeEditor();});
$('#delete-lesson').onclick=async()=>{if(!await confirmAction('Удалить занятие?', 'Занятие будет удалено из всех выбранных групп. На доске изменение появится после публикации.', 'Удалить'))return;setSaving(true);try{await api('/api/planner/lessons/'+editing,'DELETE',undefined,{expected:ui.editors.lesson.revision});finishEditor('lesson');refreshAfterSave('Занятие удалено');}catch(error){setSaving(false);showError($('#lesson-error'),error);}finally{setSaving(false);}};
$('.week-presets').onclick=e=>{const type=e.target.dataset.weeks;if(!type)return;document.querySelectorAll('#week-checks input').forEach(n=>n.checked=type==='all'||(type==='odd'?Number(n.value)%2:!(Number(n.value)%2)));trackEditor('lesson');updateWeeksCaption();};
$('#select-course').onclick=()=>{
  const groups=ui.editors.lesson.groups,selected=selectedGroups();
  const course=groups.find(g=>g.id===selected[0])?.course||$('#course-filter').value||groups[0].course;
  document.querySelectorAll('#group-checks input').forEach(n=>n.checked=groups.find(g=>g.id===n.value)?.course===course);
  trackEditor('lesson');
};
$('#clear-groups').onclick=()=>{document.querySelectorAll('#group-checks input').forEach(n=>n.checked=false);trackEditor('lesson');};
$('#add-button').onclick=()=>openEditor();$('#day-tabs').onclick=e=>{const target=e.target.closest('[data-day]');if(target){day=target.dataset.day;render();}};
$('#schedule-table').onclick=e=>{const lesson=e.target.closest('[data-lesson]'),cell=e.target.closest('[data-add]');if(lesson)openEditor(state.lessons.find(l=>l.id===lesson.dataset.lesson));else if(cell)openEditor(null,{day:cell.dataset.day,slot:Number(cell.dataset.slot),group:cell.dataset.group});};
$('#course-filter').onchange=()=>{groupOptions();render();};$('#group-filter').onchange=render;$('#week-filter').onchange=render;$('#search-filter').oninput=render;$('#reset-filters').onclick=()=>{$('#course-filter').value='';groupOptions();$('#week-filter').value='0';$('#search-filter').value='';render();};
function settingsGroup(g) {const row=document.createElement('div');row.className='settings-group-row';row.dataset.id=g.id;row.innerHTML=`<label>Название группы<input data-group-field="name" value="${esc(g.name)}" placeholder="Например, КМБО-21-26" required maxlength="80"></label><label>Курс<input data-group-field="course" value="${esc(g.course)}" placeholder="Например, 1 курс" required maxlength="80"></label><button type="button" class="icon-button" aria-label="Убрать группу"><i class="ui-icon icon-close" aria-hidden="true"></i></button>`;row.querySelector('button').onclick=()=>{row.remove();trackEditor('settings');};$('#settings-groups').append(row);}
function syncTimeValues() {
  document.querySelectorAll('#slot-time-inputs input').forEach((n,i)=>ui.editors.settings.timeValues[i]=n.value);
}
function renderTimeInputs(count) {
  syncTimeValues();
  $('#slot-time-inputs').innerHTML=Array.from({length:count},(_,i)=>`<label>${i+1} пара<input placeholder="ЧЧ:ММ-ЧЧ:ММ" aria-label="Время ${i+1} пары" value="${esc(ui.editors.settings.timeValues[i] ?? '')}" maxlength="11"></label>`).join('');
}
function openSettings(kind=null,focusId=null,add=false){
  if(ui.workspaceBusy)return;
  const f=$('#settings-form'); clearFieldErrors(f);
  for (const key of ['title','academic_year','version','weeks_count','slots_count']) f.elements.namedItem(key).value=state.settings[key];
  for(const kind of ['teachers','rooms']) { $('#catalog-'+kind).replaceChildren();state.settings.resources[kind].forEach(r=>catalogRow(kind,r)); }
  $('#settings-groups').innerHTML=''; state.settings.groups.forEach(settingsGroup);
  $('#slot-time-inputs').innerHTML=''; ui.editors.settings.timeValues=structuredClone(state.settings.slot_times);
  renderTimeInputs(state.settings.slots_count); $('#settings-error').hidden=true;
  const dialog=$('#settings-dialog');dialog.dataset.catalog=kind||'';
  $('#settings-heading').textContent=kind==='teachers'?'База преподавателей':kind==='rooms'?'База аудиторий':'Настройки семестра';
  ui.editors.settings.saveLabel=kind?'Сохранить базу':'Сохранить настройки';
  $('#save-settings').textContent=ui.editors.settings.saveLabel;
  dialog.querySelectorAll('.drawer-body > *').forEach(node=>{
    if(node.id==='settings-error')return;
    const catalog=node.querySelector?.('[id^="catalog-"]');
    node.hidden=kind?node.id!=='settings-error'&&catalog?.id!=='catalog-'+kind:!!catalog;
    if(catalog&&kind)node.open=true;
  });
  beginEditor('settings'); dialog.showModal();
  if(add)$('#add-'+kind).click();
  if(focusId){const row=[...$('#catalog-'+kind).children].find(n=>n.dataset.id===focusId);row?.querySelector('input').focus();}
}
$('#settings-button').onclick=()=>openSettings();
$('#settings-form').elements.namedItem('slots_count').oninput=e=>{
  const count=Number(e.target.value); if(count>=1&&count<=12) renderTimeInputs(count);
};
$('#settings-form').addEventListener('input',()=>trackEditor('settings'));
$('#settings-form').addEventListener('change',()=>trackEditor('settings'));
$('#add-group').onclick=()=>{settingsGroup({id:'g-'+crypto.randomUUID(),name:'',course:''});trackEditor('settings');};
$('#close-settings').onclick=()=>closeEditorForm('settings');
$('#settings-dialog').addEventListener('cancel',e=>{e.preventDefault();closeEditorForm('settings');});
$('#settings-form').onsubmit=async e=>{
  e.preventDefault(); if(ui.editors.settings.saving) return;
  $('#settings-error').hidden=true;
  try {
    validateForm(e.target); trackEditor('settings');
    const data=structuredClone(ui.editors.settings.draft); setEditorSaving('settings',true);
    await api('/api/planner/settings','PUT',data,{expected:ui.editors.settings.revision});
    finishEditor('settings'); refreshAfterSave('Настройки сохранены');
  } catch(error) { setEditorSaving('settings',false); showError($('#settings-error'),error); }
  finally { setEditorSaving('settings',false); }
};
$('#print-button').onclick=()=>{
  const params=sheetParams();
  if(params.has('group')) params.set('group_label',$('#group-filter').selectedOptions[0].textContent);
  window.open('/print?'+params,'_blank','noopener');
};
function acceptPublication(pub) {
  ui.publication.epoch++;
  state={...state,publication:pub}; updatePublication();
}
function openPublishDialog(pub) {
  if (!pub?.board_url) return;
  $('#publish-url').value = pub.board_url;
  $('#publish-open-link').href = pub.board_url;
  const hasKey = !!pub.access_key;
  $('#publish-key-wrap').hidden = !hasKey;
  if (hasKey) $('#publish-key').value = pub.access_key;
  const dialog = $('#publish-dialog');
  if (!dialog.open) dialog.showModal();
  $('#copy-publish-url').focus();
}
async function copyFieldText(input, label) {
  const value = input.value;
  if (!value) return;
  try {
    await navigator.clipboard.writeText(value);
  } catch (_) {
    input.focus(); input.select(); document.execCommand('copy');
  }
  toast(label);
}
$('#copy-publish-url').onclick = () => copyFieldText($('#publish-url'), 'Ссылка скопирована');
$('#copy-publish-key').onclick = () => copyFieldText($('#publish-key'), 'Ключ скопирован');
$('#close-publish').onclick = () => $('#publish-dialog').close();
$('#done-publish').onclick = () => $('#publish-dialog').close();
async function pollPublication(showModalOnDone=false) {
  const jobId=state.publication?.job_id;
  if(!jobId || ui.publication.pollingJob===jobId) return;
  ui.publication.pollingJob=jobId;
  try {
    while(state.publication?.job_id===jobId) {
      const pub=await api('/api/planner/publication');
      if(state.publication?.job_id!==jobId) break;
      if(pub?.job_id!==jobId) { await load(); break; }
      acceptPublication(pub);
      if(pub.status!=='running') {
        toast(pub.status==='done'?'Расписание опубликовано на доске':pub.error||'Не удалось опубликовать. Можно повторить.');
        if (pub.status === 'done' && showModalOnDone) openPublishDialog(pub);
        break;
      }
      await new Promise(resolve=>setTimeout(resolve,1200));
    }
  } catch(error) { toast(error.message); }
  finally { if(ui.publication.pollingJob===jobId) ui.publication.pollingJob=null; }
}
$('#publish-button').onclick=async()=>{
  if(ui.publication.starting) return;
  ui.publication.starting=true; ui.publication.epoch++; updatePublication();
  try {
    const publication=await api('/api/planner/publish','POST');
    acceptPublication(publication);
    if (publication.status === 'done') openPublishDialog(publication);
    else pollPublication(true);
  } catch(error) { toast(error.message); }
  finally { ui.publication.starting=false; updatePublication(); }
};
window.addEventListener('beforeunload',e=>{
  const dirty=Object.entries(ui.editors).some(([kind,editor])=>$('#'+kind+'-dialog').open&&(editor.dirty||editor.saving));
  if(dirty) {e.preventDefault();e.returnValue='';}
});
load().catch(()=>{});

let dropCell = null;
function clearDropTarget(){ if(dropCell){dropCell.classList.remove('drop-target');dropCell=null;} }
$('#schedule-table').addEventListener('dragstart', e => {
  const card=e.target.closest('[data-lesson]');
  if(card){card.classList.add('dragging');e.dataTransfer.setData('application/x-schedule-lesson',card.dataset.lesson);e.dataTransfer.effectAllowed='move';}
});
$('#schedule-table').addEventListener('dragend', e => {
  e.target.closest('[data-lesson]')?.classList.remove('dragging');
  clearDropTarget();
});
$('#schedule-table').addEventListener('dragover',e=>{
  const cell=e.target.closest('[data-drop-day]');
  if(cell&&[...e.dataTransfer.types].includes('application/x-schedule-lesson')){
    e.preventDefault();e.dataTransfer.dropEffect='move';
    if(dropCell!==cell){clearDropTarget();dropCell=cell;cell.classList.add('drop-target');}
  }
});
$('#schedule-table').addEventListener('dragleave',e=>{
  if(dropCell&&!dropCell.contains(e.relatedTarget)) clearDropTarget();
});
$('#schedule-table').addEventListener('drop', async e=>{
  clearDropTarget();
  const cell=e.target.closest('[data-drop-day]'),id=e.dataTransfer.getData('application/x-schedule-lesson');
  if(!cell||!id)return;e.preventDefault();
  const original=state.lessons.find(l=>l.id===id);if(!original)return;
  const {id:ignore,...data}=original;
  data.day=cell.dataset.dropDay;data.slot=Number(cell.dataset.dropSlot);
  if(data.groups.length===1)data.groups=[cell.dataset.dropGroup];
  try{await api('/api/planner/lessons/'+id,'PUT',data);await load();toast(data.groups.length>1?'Общее занятие перенесено для всех его групп':'Занятие перенесено');}
  catch(error){await confirmAction('Не удалось перенести занятие',error.message+(error.conflicts?.length?' '+error.conflicts.map(c=>c.subject+': '+c.reasons.join('; ')).join('. '):''),'Понятно');}
});




function updateResourceStatus() {
  for(const kind of ['teacher','room']) {
    const id=field(kind+'_id').value,text=field(kind).value.trim();
    const catalog=ui.editors.lesson.resources[kind==='teacher'?'teachers':'rooms'];
    const record=catalog.find(r=>r.id===id);
    const key=s=>s.normalize('NFKC').trim().replace(/\s+/gu,' ').toLocaleLowerCase();
    const matches=catalog.filter(r=>[r.name,...r.aliases].some(label=>key(label)===key(text)));
    const message=kind==='room'&&(field('format').value==='дистанционно'||record?.virtual) ? 'Физическая аудитория не требуется.' : record ? 'Выбрана запись: '+record.name+' · '+(record.description||record.id) : !text ? 'Не указано - пересечения ресурса не проверяются.' : matches.length===1 ? 'Есть совпадение: '+matches[0].name+'. Выберите запись выше для проверки занятости.' : matches.length>1 ? 'Имя есть у нескольких записей. Можно сохранить текстом или выбрать конкретную запись для проверки занятости.' : 'Можно сохранить обычным текстом. Занятость ресурса без привязки не проверяется.';
    $('#'+kind+'-status').textContent=message;
  }
}
for(const kind of ['teacher','room']) {
  field(kind+'_id').addEventListener('change',()=>{
    const record=ui.editors.lesson.resources[kind==='teacher'?'teachers':'rooms'].find(r=>r.id===field(kind+'_id').value);
    if(record) field(kind).value=record.name;
    updateResourceStatus();trackEditor('lesson');
  });
  field(kind).addEventListener('input',()=>{field(kind+'_id').value='';updateResourceStatus();trackEditor('lesson');});
}
function catalogDraft() {
  return Object.fromEntries(['teachers','rooms'].map(kind=>[kind,[...document.querySelectorAll('#catalog-'+kind+' .resource-row')].map(row=>({
    id:row.dataset.id,name:row.querySelector('[data-resource=name]').value,
    description:row.querySelector('[data-resource=description]').value,
    aliases:row.querySelector('[data-resource=aliases]').value.split('\n').map(s=>s.trim()).filter(Boolean),
    ...(kind==='rooms'?{virtual:row.querySelector('[data-resource=virtual]').checked}:{})
  }))]));
}
function catalogRow(kind,record) {
  const row=document.createElement('fieldset');row.className='resource-row';row.dataset.id=record.id;
  row.innerHTML=`<legend>${kind==='teachers'?'Преподаватель':'Аудитория'}</legend><label>Имя / название<input data-resource="name" value="${esc(record.name)}" required maxlength="${kind==='teachers'?200:100}"></label><label>Пояснение<input data-resource="description" value="${esc(record.description)}" maxlength="200" placeholder="Кафедра, корпус или полное имя"></label><label>Алиасы<textarea data-resource="aliases" rows="2">${esc(record.aliases.join('\n'))}</textarea></label>${kind==='rooms'?`<label class="check-label"><input type="checkbox" data-resource="virtual" ${record.virtual?'checked':''}>Виртуальная аудитория (без ограничения вместимости по занятиям)</label>`:''}<p class="field-help resource-id">ID: ${esc(record.id)}</p><button type="button" class="text-button danger">Убрать запись</button>`;
  row.querySelector('button').onclick=()=>{row.remove();trackEditor('settings');};
  $('#catalog-'+kind).append(row);
}
for(const kind of ['teachers','rooms']) $('#add-'+kind).onclick=()=>{
  const rows=$('#catalog-'+kind);
  if(rows.children.length>=1000) {toast('В справочнике может быть не более 1000 записей.');return;}
  catalogRow(kind,{id:crypto.randomUUID(),name:'',description:'',aliases:[],virtual:false});
  trackEditor('settings'); rows.lastElementChild.querySelector('input').focus();
};

$('#table-zoom').onchange=render;
$('#overview-edit').onclick=()=>{$('#table-zoom').value='100';render();$('#table-scroll').focus();};
new ResizeObserver(()=>{if(state)applyTableZoom();}).observe($('#table-scroll'));

// Navigation leaves form drafts in their guarded modal editors.
const viewTitles={schedule:'Расписание',lessons:'База занятий',teachers:'Преподаватели',rooms:'Аудитории'};
function navigate(view){
  activeView=view;
  const isSchedule=view==='schedule';
  $('#workspace').hidden=!isSchedule;$('#database').hidden=isSchedule;
  $('.period-toolbar').hidden=!isSchedule;
  $('.header-actions').hidden=!isSchedule;
  $('#page-title').textContent=viewTitles[view];
  document.querySelectorAll('[data-view]').forEach(n=>{n.classList.toggle('active',n.dataset.view===view);if(n.dataset.view===view)n.setAttribute('aria-current','page');else n.removeAttribute('aria-current');});
  $('#database-search').value='';renderDatabase();if(isSchedule)applyTableZoom();
}
$('.sidebar nav').onclick=e=>{const target=e.target.closest('[data-view]');if(target)navigate(target.dataset.view);};
const departmentNames = {vm:'Кафедра ВМ', vega:'Кафедра Веги', other:'Другая кафедра'};
function templateKey(item) {
  return [item.subject, item.lesson_type, item.department, item.format, item.duration, item.teacher].map(v => String(v ?? '').trim().toLocaleLowerCase()).join('|');
}
function extractableTemplates() {
  const existingKeys = new Set((state?.settings?.templates || []).map(templateKey));
  const result = [];
  for (const l of state?.lessons || []) {
    const key = templateKey(l);
    if (existingKeys.has(key)) continue;
    existingKeys.add(key);
    result.push({
      id: 'tpl-' + crypto.randomUUID(),
      subject: l.subject, lesson_type: l.lesson_type, department: l.department,
      duration: l.duration, format: l.format,
      teacher_id: l.teacher_id || null, teacher: l.teacher || '',
      room_id: l.room_id || null, room: l.room || '', notes: l.notes || ''
    });
  }
  return result;
}
function openTemplateEditor(template=null) {
  if(ui.workspaceBusy)return;
  if(state.revision < ui.load.minimumRevision) { toast('Дождитесь обновления серверного снимка.'); return; }
  editingTemplate = template?.id || null;
  clearFieldErrors(templateForm); templateForm.reset(); $('#template-error').hidden = true;
  const settings = state.settings;
  populateLessonChoices(templateField);
  templateField('duration').innerHTML = Array.from({length:settings.slots_count},(_,i)=>`<option value="${i+1}">${i+1} ${plural(i+1,'пара','пары','пар')}</option>`).join('');
  for(const kind of ['teacher','room']) templateField(kind+'_id').innerHTML='<option value="">Без выбора записи</option>'+settings.resources[kind==='teacher'?'teachers':'rooms'].map(r=>`<option value="${esc(r.id)}">${esc(r.name)} · ${esc(r.description||r.id)}</option>`).join('');
  const defaults = {subject:'',lesson_type:'лекция',department:'vm',duration:1,format:'очно',teacher_id:null,room_id:null,teacher:'',room:'',notes:''};
  const values = template || defaults;
  for (const [key,value] of Object.entries(values)) {
    const el = templateField(key);
    if (el) {
      const norm = value ?? '';
      if (el.tagName === 'SELECT' && ![...el.options].some(o => o.value === String(norm))) el.add(new Option(String(norm), String(norm)));
      el.value = norm;
    }
  }
  $('#template-resource-links').open = !!(values.teacher_id || values.room_id);
  $('#template-heading').textContent = editingTemplate ? 'Редактировать шаблон' : 'Новый шаблон занятия';
  $('#delete-template').hidden = !editingTemplate;
  beginEditor('template');
  if (!$('#template-dialog').open) $('#template-dialog').showModal();
  templateField('subject').focus();
}
for (const kind of ['teacher','room']) {
  templateField(kind+'_id').addEventListener('change', () => {
    const record = state.settings.resources[kind==='teacher'?'teachers':'rooms'].find(r => r.id === templateField(kind+'_id').value);
    if (record) templateField(kind).value = record.name;
    trackEditor('template');
  });
  templateField(kind).addEventListener('input', () => { templateField(kind+'_id').value = ''; trackEditor('template'); });
}
templateForm.addEventListener('input', () => trackEditor('template'));
templateForm.addEventListener('change', () => trackEditor('template'));
$('#close-template').onclick = () => closeEditorForm('template');
$('#template-dialog').addEventListener('cancel', e => { e.preventDefault(); closeEditorForm('template'); });
closeOnBackdrop($('#template-dialog'), () => closeEditorForm('template'));
templateForm.addEventListener('submit', async e => {
  e.preventDefault(); if (ui.editors.template.saving) return;
  $('#template-error').hidden = true;
  try {
    validateForm(templateForm); trackEditor('template');
    const draft = structuredClone(ui.editors.template.draft);
    const id = editingTemplate || ('tpl-' + crypto.randomUUID());
    const item = {id, ...draft};
    const current = state.settings.templates || [];
    const next = editingTemplate ? current.map(t => t.id === editingTemplate ? item : t) : [...current, item];
    setEditorSaving('template', true);
    await api('/api/planner/templates', 'PUT', next, {expected: ui.editors.template.revision});
    finishEditor('template');
    refreshAfterSave(editingTemplate ? 'Шаблон обновлен' : 'Шаблон добавлен в базу');
  } catch (error) { setEditorSaving('template', false); showError($('#template-error'), error); }
  finally { setEditorSaving('template', false); }
});
$('#delete-template').onclick = async () => {
  if (!await confirmAction('Удалить шаблон?', 'Уже расставленные занятия в расписании сохранятся.', 'Удалить')) return;
  setEditorSaving('template', true);
  try {
    const next = (state.settings.templates || []).filter(t => t.id !== editingTemplate);
    await api('/api/planner/templates', 'PUT', next, {expected: ui.editors.template.revision});
    finishEditor('template');
    refreshAfterSave('Шаблон удален');
  } catch (error) { setEditorSaving('template', false); showError($('#template-error'), error); }
  finally { setEditorSaving('template', false); }
};
async function extractTemplatesFromSchedule() {
  const fresh = extractableTemplates();
  if (!fresh.length) { toast('Все уникальные занятия из расписания уже есть в базе шаблонов'); return; }
  try {
    ui.workspaceBusy = true; renderLoadState();
    const next = [...(state.settings.templates || []), ...fresh];
    await api('/api/planner/templates', 'PUT', next, {expected: state.revision});
    await load();
    toast(`Добавлено ${fresh.length} ${plural(fresh.length,'шаблон','шаблона','шаблонов')} из расписания`);
  } catch (error) { toast(error.message); }
  finally { ui.workspaceBusy = false; renderLoadState(); }
}
$('#database-extract').onclick = extractTemplatesFromSchedule;
function renderDatabase(){
  if(!state||activeView==='schedule')return;
  const query=$('#database-search').value.trim().toLocaleLowerCase();
  const isTemplates=activeView==='lessons',kind=activeView;
  const templates=state.settings.templates||[];
  const extractable=isTemplates?extractableTemplates():[];
  $('#database-extract').hidden=!isTemplates||!extractable.length;
  $('#database-extract').textContent=extractable.length?`Собрать из расписания (${extractable.length})`:'Собрать из расписания';
  $('#database-description').textContent=isTemplates
    ? 'Шаблоны занятий без дублей. Задайте дисциплину, тип и преподавателя один раз - затем подставляйте нужной группе при добавлении в расписание.'
    : 'Справочник используется по желанию для проверки занятости. В занятиях можно по-прежнему вводить обычный текст.';
  $('#database-add').lastChild.textContent=isTemplates?'Добавить шаблон':kind==='teachers'?'Добавить преподавателя':'Добавить аудиторию';
  if (isTemplates) {
    const rows = templates.filter(t => [t.subject,t.lesson_type,departmentNames[t.department],t.teacher,t.room,t.format,t.notes].join(' ').toLocaleLowerCase().includes(query));
    if (!rows.length) {
      $('#database-list').innerHTML = query
        ? '<p class="database-empty">Ничего не найдено.</p>'
        : `<div class="database-empty-box"><p>Шаблонов пока нет. Создайте шаблон с основной информацией о занятии${extractable.length?' или соберите уникальные шаблоны из текущего расписания':''}.</p>${extractable.length?`<button type="button" class="button secondary" id="empty-extract">Собрать шаблоны из расписания (${extractable.length})</button>`:''}</div>`;
      const btn = $('#empty-extract'); if (btn) btn.onclick = extractTemplatesFromSchedule;
      return;
    }
    const usageKey = s => String(s ?? '').trim().toLocaleLowerCase();
    $('#database-list').innerHTML = rows.map(t => {
      const used = state.lessons.filter(l => usageKey(l.subject) === usageKey(t.subject) && l.lesson_type === t.lesson_type).length;
      const badges = [t.lesson_type, departmentNames[t.department], t.duration > 1 ? `${t.duration} ${plural(t.duration,'пара','пары','пар')}` : '', t.format !== 'очно' ? t.format : ''].filter(Boolean);
      const details = [t.teacher ? 'Преподаватель: ' + t.teacher : '', t.room ? 'Аудитория: ' + t.room : '', t.notes, used ? `В расписании: ${used}` : ''].filter(Boolean).join(' · ');
      return `<div class="database-row template-row dept-${esc(t.department)}" data-record="${esc(t.id)}"><div class="template-info"><div class="template-title-row"><strong>${esc(t.subject)}</strong><span class="template-badges">${badges.map(b=>`<span class="badge">${esc(b)}</span>`).join('')}</span></div><small>${esc(details || 'Основной шаблон · преподаватель и аудитория задаются при постановке')}</small></div><div class="template-actions"><button type="button" class="button secondary" data-use-template="${esc(t.id)}">В расписание</button><button type="button" class="text-button" data-edit-template="${esc(t.id)}">Изменить</button></div></div>`;
    }).join('');
    return;
  }
  const rows=state.settings.resources[kind].filter(r=>JSON.stringify(r).toLocaleLowerCase().includes(query));
  $('#database-list').innerHTML=rows.length?rows.map(r=>{
    const used = state.lessons.filter(l => kind === 'teachers' ? (l.teacher_id === r.id || (!l.teacher_id && l.teacher && l.teacher.toLocaleLowerCase() === r.name.toLocaleLowerCase())) : (l.room_id === r.id || (!l.room_id && l.room && l.room.toLocaleLowerCase() === r.name.toLocaleLowerCase()))).length;
    const detail=[r.description,...r.aliases, used ? `Занятий: ${used}` : ''].filter(Boolean).join(' · ');
    return `<button type="button" class="database-row" data-record="${esc(r.id)}"><span><strong>${esc(r.name)}</strong><small>${esc(detail||'Без дополнительных сведений')}</small></span><span class="record-edit">Изменить</span></button>`;
  }).join(''):'<p class="database-empty">'+(query?'Ничего не найдено.':'Записей пока нет. Нажмите «Добавить», чтобы создать первую.')+'</p>';
}
$('#database-search').oninput=renderDatabase;
$('#database-add').onclick=()=>{if(!state)return;if(activeView==='lessons')openTemplateEditor();else openSettings(activeView,null,true);};
$('#database-list').onclick=e=>{
  const useBtn = e.target.closest('[data-use-template]');
  if (useBtn) {
    const tpl = (state.settings.templates || []).find(t => t.id === useBtn.dataset.useTemplate);
    if (tpl) openEditor(null, {}, tpl);
    return;
  }
  const editBtn = e.target.closest('[data-edit-template]');
  if (editBtn) {
    const tpl = (state.settings.templates || []).find(t => t.id === editBtn.dataset.editTemplate);
    if (tpl) openTemplateEditor(tpl);
    return;
  }
  const row=e.target.closest('[data-record]');if(!row)return;
  if(activeView==='lessons'){const tpl=(state.settings.templates||[]).find(t=>t.id===row.dataset.record);if(tpl)openTemplateEditor(tpl);}
  else openSettings(activeView,row.dataset.record);
};
// A gesture that starts inside a dialog must not dismiss it when released outside.
function closeOnBackdrop(dialog,close){
  let startedOutside=false;
  const outside=event=>{
    const rect=dialog.getBoundingClientRect();
    return event.target===dialog&&(event.clientX<rect.left||event.clientX>rect.right||event.clientY<rect.top||event.clientY>rect.bottom);
  };
  dialog.addEventListener('pointerdown',event=>{startedOutside=event.button===0&&outside(event);});
  dialog.addEventListener('pointercancel',()=>{startedOutside=false;});
  dialog.addEventListener('click',event=>{
    const dismiss=startedOutside&&outside(event);startedOutside=false;
    if(dismiss)close();
  });
}
closeOnBackdrop($('#lesson-dialog'),()=>closeEditorForm('lesson'));
closeOnBackdrop($('#settings-dialog'),()=>closeEditorForm('settings'));
closeOnBackdrop($('#publish-dialog'),()=>$('#publish-dialog').close());
closeOnBackdrop($('#confirm-dialog'),()=>$('#confirm-cancel').click());

function renderWorkspace(){
  if(!state?.workspace)return;
  const workspace=state.workspace,previous=$('#version-select').value;
  $('#period-select').innerHTML=workspace.periods.map(p=>`<option value="${esc(p.id)}">${esc(p.academic_year)} · ${p.term==='autumn'?'осенний':'весенний'} семестр</option>`).join('');
  $('#period-select').value=workspace.active_period_id;
  $('#version-select').innerHTML='<option value="">Выберите версию</option>'+workspace.versions.map(v=>`<option value="${esc(v.id)}">${esc(v.name)} · ${v.lesson_count} ${plural(v.lesson_count,'занятие','занятия','занятий')}</option>`).join('');
  $('#version-select').value=workspace.versions.some(v=>v.id===previous)?previous:'';
  updateWorkspaceControls();
}
function updateWorkspaceControls(){
  const busy=!state||ui.workspaceBusy||state.revision<ui.load.minimumRevision;
  const publishing=state?.publication?.status==='running'||ui.publication.starting;
  $('#period-select').disabled=busy||publishing;
  $('#version-select').disabled=busy||!state?.workspace?.versions.length;
  $('#restore-version').disabled=busy||publishing||!$('#version-select').value;
  $('#delete-version').disabled=busy||publishing||!$('#version-select').value;
  $('#new-period').disabled=busy||publishing;
}
function openWorkspaceEditor(kind){
  if(!state||ui.workspaceBusy)return;
  const owner=$('#'+kind+'-form');owner.reset();clearFieldErrors(owner);$('#'+kind+'-error').hidden=true;
  if(kind==='period'){
    const active=state.workspace.periods.find(p=>p.id===state.workspace.active_period_id);
    const year=Number(active.academic_year.slice(0,4))+(active.term==='spring'?1:0);
    owner.elements.academic_year.value=Number.isFinite(year)&&year>=2000?year+'/'+String((year+1)%100).padStart(2,'0'):'';
    owner.elements.term.value=active.term==='autumn'?'spring':'autumn';
  }else{
    const versionNums = state.workspace.versions
      .filter(v => !v.name.startsWith('Автокопия'))
      .map(v => String(v.name).match(/\d+/))
      .filter(Boolean)
      .map(m => parseInt(m[0], 10));
    let next;
    if (versionNums.length) {
      next = Math.max(...versionNums) + 1;
    } else {
      const match = String(state.settings.version || '').match(/\d+/);
      next = (match ? parseInt(match[0], 10) : 0) + 1;
    }
    while(state.workspace.versions.some(v=>v.name==='Версия '+next))next++;
    owner.elements.name.value='Версия '+next;
  }
  beginEditor(kind);$('#'+kind+'-dialog').showModal();
}
for(const kind of ['period','version']){
  $('#new-'+kind).onclick=()=>openWorkspaceEditor(kind);
  $('#close-'+kind).onclick=()=>closeEditorForm(kind);
  $('#'+kind+'-dialog').addEventListener('cancel',e=>{e.preventDefault();closeEditorForm(kind);});
  closeOnBackdrop($('#'+kind+'-dialog'),()=>closeEditorForm(kind));
  const owner=$('#'+kind+'-form');
  owner.addEventListener('input',()=>trackEditor(kind));owner.addEventListener('change',()=>trackEditor(kind));
  owner.onsubmit=async e=>{
    e.preventDefault();if(ui.editors[kind].saving)return;
    $('#'+kind+'-error').hidden=true;
    try{
      validateForm(owner);trackEditor(kind);setEditorSaving(kind,true);ui.workspaceBusy=true;renderLoadState();
      ui.publication.epoch++;
      await api('/api/planner/'+(kind==='period'?'periods':'versions'),'POST',structuredClone(ui.editors[kind].draft),{expected:ui.editors[kind].revision});
      finishEditor(kind);await refreshAfterSave(kind==='period'?'Учебный период создан':'Версия сохранена');
    }catch(error){showError($('#'+kind+'-error'),error);}
    finally{setEditorSaving(kind,false);ui.workspaceBusy=false;renderLoadState();}
  };
}
$('#period-select').onchange=async e=>{
  const identifier=e.target.value,expected=state.revision;
  try{
    ui.workspaceBusy=true;renderLoadState();ui.publication.epoch++;
    await api('/api/planner/periods/'+identifier+'/activate','POST',undefined,{expected});
    await load();toast('Учебный период открыт');
  }catch(error){toast(error.message);$('#period-select').value=state.workspace.active_period_id;}
  finally{ui.workspaceBusy=false;renderLoadState();}
};
$('#version-select').onchange=updateWorkspaceControls;
$('#restore-version').onclick=async()=>{
  const identifier=$('#version-select').value,expected=state.revision;
  if(!identifier||!await confirmAction('Восстановить сохраненную версию?','Рабочее расписание этого периода будет заменено. Его текущее состояние автоматически сохранится отдельной версией.','Восстановить'))return;
  try{
    ui.workspaceBusy=true;renderLoadState();ui.publication.epoch++;
    await api('/api/planner/versions/'+identifier+'/restore','POST',undefined,{expected});
    await load();toast('Версия восстановлена');
  }catch(error){toast(error.message);}
  finally{ui.workspaceBusy=false;renderLoadState();}
};
$('#delete-version').onclick=async()=>{
  const identifier=$('#version-select').value,expected=state.revision;
  if(!identifier||!await confirmAction('Удалить сохраненную версию?','Выбранная версия будет удалена из списка. Текущее расписание не изменится.','Удалить'))return;
  try{
    ui.workspaceBusy=true;renderLoadState();ui.publication.epoch++;
    await api('/api/planner/versions/'+identifier,'DELETE',undefined,{expected});
    $('#version-select').value='';
    await load();toast('Версия удалена');
  }catch(error){toast(error.message);}
  finally{ui.workspaceBusy=false;renderLoadState();}
};
