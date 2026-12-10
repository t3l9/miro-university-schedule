'use strict';
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const shortDays = ['Пн','Вт','Ср','Чт','Пт','Сб'];
const plural = (n,one,few,many) => n%100>=11&&n%100<=14?many:n%10===1?one:n%10>=2&&n%10<=4?few:many;
// The server snapshot never contains unsaved form values.
let state, day = 'Понедельник', editing = null, toastTimer;
const ui = {
  load:{requestId:0,acceptedId:0,active:0,minimumRevision:0,error:null},
  editors:{
    lesson:{draft:null,baseline:null,revision:null,dirty:false,saving:false,closing:false},
    settings:{draft:null,baseline:null,revision:null,dirty:false,saving:false,closing:false,timeValues:[]}
  },
  publication:{epoch:0,pollingJob:null,starting:false}
};
const form = $('#lesson-form');
const field = name => form.elements.namedItem(name);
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
  editor.draft = kind === 'lesson' ? lessonDraft() : settingsDraft();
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
  $('#save-'+kind).textContent = value ? 'Сохраняем…' : kind === 'lesson' ? 'Сохранить занятие' : 'Сохранить настройки';
}
async function closeEditorForm(kind) {
  const editor = ui.editors[kind];
  if (editor.saving || editor.closing) return;
  editor.closing = true;
  try {
    trackEditor(kind);
    if (editor.dirty && !await confirmAction('Закрыть без сохранения?',
       kind === 'lesson' ? 'Введённые изменения занятия будут потеряны.' : 'Введённые изменения настроек будут потеряны.','Закрыть')) return;
    finishEditor(kind);
  } finally { editor.closing = false; }
}
async function refreshAfterSave(message) {
  try { await load(); toast(message); }
  catch (error) { toast(message+'. Не удалось обновить таблицу; нажмите «Обновить».'); }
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
  if (eq(all.filter(n => n%2))) return 'I · нечётные';
  if (eq(all.filter(n => !(n%2)))) return 'II · чётные';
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
  $('#publish-button').disabled = !!working || ui.publication.starting || state.revision < ui.load.minimumRevision;
  $('#publish-button').textContent = working ? 'Публикуем…' : 'Опубликовать на доску';
  const phaseLabel = {queued:'Публикация в очереди…',prepared:'Все листы подготовлены…',submitting:'Создаём новую доску целиком…',verifying:'Проверяем опубликованные листы…'};
  const current = !!pub?.board_url && pub.published_revision === state.revision && state.revision >= ui.load.minimumRevision;
  $('#save-state').title = 'Статус относится к последней подтверждённой публикации. Ручные изменения на cnvs.app не проверяются.';
  $('#save-state').dataset.saved = String(state.revision >= ui.load.minimumRevision);
  $('#save-state').dataset.current = String(current);
  $('#save-state').textContent = state.revision < ui.load.minimumRevision ? 'Изменения сохранены; обновляем таблицу…' : working ? (phaseLabel[pub.phase] || 'Готовим листы расписания…') : current ? 'Опубликована текущая ревизия' : 'Черновик сохранён' + (pub?.board_url ? ' · есть неопубликованные изменения' : '');
  $('#board-link').textContent = working || pub?.status === 'error' ? 'Последняя успешная публикация' : 'Открыть доску';
  $('#board-link').hidden = !pub?.board_url; if (pub?.board_url) $('#board-link').href = pub.board_url;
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
function render() {
  const settings = state.settings;
  $('#term-label').textContent = `${settings.academic_year} учебный год · Версия ${settings.version}`;
  $('#term-description').textContent = settings.title;
  $('#stat-groups').textContent = state.stats.groups; $('#stat-lessons').textContent = state.stats.lessons; $('#stat-teachers').textContent = state.stats.teachers;
  $('#stat-groups').nextElementSibling.textContent=plural(state.stats.groups,'группа','группы','групп');
  $('#stat-lessons').nextElementSibling.textContent=plural(state.stats.lessons,'занятие','занятия','занятий');
  $('#stat-teachers').nextElementSibling.textContent=plural(state.stats.teachers,'преподаватель','преподавателя','преподавателей');
  $('#status-hint').textContent = state.lessons.length ? 'Нажмите на занятие для редактирования.' : 'Пустой шаблон готов. Начните с любой ячейки.';
  $('#day-tabs').innerHTML = state.days.map((d,i) => `<button type="button" data-day="${esc(d)}" class="${d===day?'active':''}" aria-pressed="${d===day}"><span class="day-long">${esc(d)}</span><span class="day-short-tab">${shortDays[i]}</span></button>`).join('') + `<button type="button" data-day="" class="${!day?'active':''}" aria-pressed="${!day}"><span class="day-long">Вся неделя</span><span class="day-short-tab">Неделя</span></button>`;
  const groups = settings.groups.filter(g => (!$('#course-filter').value || g.course === $('#course-filter').value) && (!$('#group-filter').value || g.id === $('#group-filter').value));
  const week = Number($('#week-filter').value), search = $('#search-filter').value.trim().toLowerCase();
  const lessons = state.lessons.filter(l => (!week || l.weeks.includes(week)) && (!search || [l.subject,l.teacher,l.room,l.notes].join(' ').toLowerCase().includes(search)));
  const cells=indexScheduleCells(lessons);
  const days = day ? [day] : state.days;
  let courses = '', i = 0;
  while (i < groups.length) { let j=i+1; while (j<groups.length && groups[j].course===groups[i].course) j++; courses += `<th colspan="${j-i}">${esc(groups[i].course)}</th>`; i=j; }
  let html = `<colgroup><col style="width:48px"><col style="width:56px">${groups.map(()=>'<col style="width:240px">').join('')}</colgroup><thead><tr class="course-row"><th class="corner" colspan="2">День / пара</th>${courses}</tr><tr class="group-row"><th class="corner" colspan="2"></th>${groups.map(g=>`<th scope="col">${esc(g.name)}</th>`).join('')}</tr></thead><tbody>`;
  for (const d of days) {
    for (let slot=1;slot<=settings.slots_count;slot++) {
      html += '<tr>';
      if (slot===1) html += `<th class="day" rowspan="${settings.slots_count}" scope="rowgroup"><span class="day-short">${shortDays[state.days.indexOf(d)]}</span><span class="day-full">${esc(d)}</span></th>`;
      html += `<th class="time" scope="row"><strong>${slot}</strong>${settings.slot_times[slot-1]?'<small>'+esc(settings.slot_times[slot-1]).replace('-', '<br>')+'</small>':''}</th>`;
      for (const g of groups) {
        const cell = cells.get(JSON.stringify([d,slot,g.id])) || [];
        html += `<td class="cell" data-drop-day="${esc(d)}" data-drop-slot="${slot}" data-drop-group="${esc(g.id)}">` + cell.map(l => {
          const detail = [l.room,l.teacher, l.format==='дистанционно'?'Дистанционно':''].filter(Boolean).join(' · ');
          const rule = [l.lesson_type, weekLabel(l.weeks), l.subgroup?`${l.subgroup} пг`:'', l.duration>1?`${l.slot}–${l.slot+l.duration-1} пары`:''].filter(Boolean).join(' · ');
          return `<button type="button" class="lesson-card ${esc(l.department)} ${l.changed?'changed':''} ${slot!==l.slot?'continuation':''}" draggable="true" data-lesson="${l.id}" title="${esc([l.subject,l.notes].filter(Boolean).join('. '))}"><span class="lesson-rule">${esc(rule)}</span><strong>${slot!==l.slot?'Продолжение: ':''}${esc(l.subject)}</strong>${detail?`<span class="lesson-detail">${esc(detail)}</span>`:''}<span class="lesson-category">${esc({vm:'Кафедра ВМ',vega:'Кафедра Веги',other:'Другая кафедра'}[l.department])}</span>${resourceWarning(l)}${l.changed?'<span class="lesson-flag">Изменено</span>':''}${l.groups.length>1?`<span class="lesson-detail">Общее занятие · ${l.groups.length} ${plural(l.groups.length,'группа','группы','групп')}</span>`:''}</button>`;
        }).join('') + `<button type="button" class="cell-add ${cell.length?'compact':''}" data-add="1" data-day="${esc(d)}" data-slot="${slot}" data-group="${esc(g.id)}" aria-label="Добавить занятие: ${esc(g.name)}, ${esc(d)}, ${slot} пара"><span><i class="ui-icon icon-plus" aria-hidden="true"></i>Добавить</span></button></td>`;
      }
      html += '</tr>';
    }
  }
  html += '</tbody>';
  $('#schedule-table').innerHTML = html; $('#schedule-table').hidden = false; $('#loading').hidden = true;
  for (const [id,key] of [['subjects','subject'],['teachers','teacher'],['rooms','room']]) $('#'+id).innerHTML = [...new Set(state.lessons.map(l=>l[key]).filter(Boolean))].sort().map(v=>`<option value="${esc(v)}"></option>`).join('');
  $('#export-svg').href = '/api/planner/sheet.svg?'+sheetParams();
  updatePublication();
}
function renderLoadState() {
  $('#workspace').setAttribute('aria-busy',String(ui.load.active>0));
  $('#refresh-button').disabled = ui.load.active>0;
  for (const id of ['add-button','settings-button']) $('#'+id).disabled = !state || state.revision < ui.load.minimumRevision;
  if (state) updatePublication();
  $('#load-status').hidden = !ui.load.error && !ui.load.active;
  $('#load-status').textContent = ui.load.error ? 'Не удалось обновить данные: '+ui.load.error+'. Нажмите «Обновить».' : 'Обновляем серверный снимок…';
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
function populateLessonChoices() {
  const labels = {
    subgroup: {'':'Вся группа', '1*':'1* · иностранный язык', '2*':'2* · иностранный язык'},
    department: {vm:'Кафедра ВМ', vega:'Кафедра Веги', other:'Другая кафедра'}
  };
  for (const [name, values] of Object.entries(state.choices)) {
    field(name).replaceChildren(...values.map(value => new Option(labels[name]?.[value] ?? value, value)));
  }
}
function openEditor(lesson=null, cell={}) {
  if(state.revision < ui.load.minimumRevision) { toast('Дождитесь обновления серверного снимка.'); return; }
  editing = lesson?.id || null; clearFieldErrors(form); form.reset(); $('#lesson-error').hidden = true;
  const settings=state.settings;
  ui.editors.lesson.weeksCount = settings.weeks_count;
  ui.editors.lesson.slotsCount = settings.slots_count;
  ui.editors.lesson.groups = structuredClone(settings.groups);
  ui.editors.lesson.resources=structuredClone(settings.resources);
  for(const kind of ['teacher','room']) field(kind+'_id').innerHTML='<option value="">Свободный текст / не выбран</option>'+settings.resources[kind==='teacher'?'teachers':'rooms'].map(r=>`<option value="${esc(r.id)}">${esc(r.name)} · ${esc(r.description||r.id)}</option>`).join('');
  populateLessonChoices();
  field('day').innerHTML = state.days.map(d=>`<option>${esc(d)}</option>`).join('');
  field('slot').innerHTML = Array.from({length:settings.slots_count},(_,i)=>`<option value="${i+1}">${i+1} пара</option>`).join('');
  field('duration').innerHTML = Array.from({length:settings.slots_count},(_,i)=>`<option value="${i+1}">${i+1} ${plural(i+1,'пара','пары','пар')}</option>`).join('');
  const defaults={subject:'',day:cell.day||day||state.days[0],slot:cell.slot||1,duration:1,groups:[cell.group||$('#group-filter').value||settings.groups.find(g=>!$('#course-filter').value||g.course===$('#course-filter').value)?.id||settings.groups[0].id],weeks:Number($('#week-filter').value)?[Number($('#week-filter').value)]:Array.from({length:settings.weeks_count},(_,i)=>i+1),subgroup:'',lesson_type:'лекция',teacher_id:null,room_id:null,teacher:'',room:'',format:'очно',department:'vm',notes:'',changed:false};
  const values = lesson || defaults;
  for (const [key,value] of Object.entries(values)) {const el=field(key);if(el){const normalizedValue=value??'';if(el.type==='checkbox') el.checked=value; else {
    // Preserve a stored value even if a newer/older server omitted its option.
    if (el.tagName === 'SELECT' && ![...el.options].some(option => option.value === String(normalizedValue))) el.add(new Option(String(normalizedValue), String(normalizedValue)));
    el.value=normalizedValue;
  }}}
  $('#group-checks').innerHTML = settings.groups.map(g=>`<label><input type="checkbox" value="${esc(g.id)}" ${values.groups.includes(g.id)?'checked':''}>${esc(g.name)}</label>`).join('');
  $('#week-checks').innerHTML = Array.from({length:settings.weeks_count},(_,i)=>`<label><input type="checkbox" value="${i+1}" aria-label="${i+1} учебная неделя" ${values.weeks.includes(i+1)?'checked':''}><span>${i+1}</span></label>`).join('');
  $('#lesson-heading').textContent = editing ? 'Редактировать занятие' : 'Новое занятие';
  $('#lesson-context').textContent = lesson ? `${lesson.day} · ${lesson.slot} пара` : 'Занятие в черновике';
  $('#delete-lesson').hidden = !editing; $('#duplicate-lesson').hidden = !editing; beginEditor('lesson');updateWeeksCaption();updateResourceStatus();
  if (!$('#lesson-dialog').open) $('#lesson-dialog').showModal();
  field('subject').focus();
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
    const data = formPayload(); setSaving(true);
    await api('/api/planner/lessons'+(editing?'/'+editing:''),editing?'PUT':'POST',data,{expected:ui.editors.lesson.revision});
    finishEditor('lesson'); refreshAfterSave('Занятие сохранено в черновике');
  } catch (error) { setSaving(false); showError($('#lesson-error'),error); }
  finally { setSaving(false); }
});
form.addEventListener('input',()=>trackEditor('lesson'));
form.addEventListener('change',()=>{trackEditor('lesson');updateWeeksCaption();updateResourceStatus();});
$('#close-lesson').onclick=closeEditor;
$('#lesson-dialog').addEventListener('cancel',e=>{e.preventDefault();closeEditor();});
$('#delete-lesson').onclick=async()=>{if(!await confirmAction('Удалить занятие?', 'Занятие будет удалено из всех выбранных групп. На доске изменение появится после публикации.', 'Удалить'))return;setSaving(true);try{await api('/api/planner/lessons/'+editing,'DELETE',undefined,{expected:ui.editors.lesson.revision});finishEditor('lesson');refreshAfterSave('Занятие удалено');}catch(error){setSaving(false);showError($('#lesson-error'),error);}finally{setSaving(false);}};
$('#duplicate-lesson').onclick=()=>{try{const value=formPayload();openEditor({...value,id:null});ui.editors.lesson.baseline=null;trackEditor('lesson');toast('Выберите другое время, группы или недели для копии');}catch(error){showError($('#lesson-error'),error);}};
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
$('#settings-button').onclick=()=>{
  const f=$('#settings-form'); clearFieldErrors(f);
  for (const key of ['title','academic_year','version','weeks_count','slots_count']) f.elements.namedItem(key).value=state.settings[key];
  for(const kind of ['teachers','rooms']) { $('#catalog-'+kind).replaceChildren();state.settings.resources[kind].forEach(r=>catalogRow(kind,r)); }
  $('#settings-groups').innerHTML=''; state.settings.groups.forEach(settingsGroup);
  $('#slot-time-inputs').innerHTML=''; ui.editors.settings.timeValues=structuredClone(state.settings.slot_times);
  renderTimeInputs(state.settings.slots_count); $('#settings-error').hidden=true;
  beginEditor('settings'); $('#settings-dialog').showModal();
};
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
$('#import-button').onclick=()=>{$('#import-file').click();$('.export-menu').open=false;};
$('#import-file').onchange=async e=>{const file=e.target.files[0];e.target.value='';if(!file)return;try{if(file.size>state.limits.document_bytes)throw new Error('Размер файла не должен превышать 2 МБ.');const data=JSON.parse(await file.text());if(!await confirmAction('Открыть файл расписания?', 'Текущий черновик будет заменён содержимым файла. Сначала сохраните JSON, если хотите оставить текущую версию.', 'Открыть файл'))return;await api('/api/planner/import','POST',data);await load();toast('Расписание загружено из файла');}catch(error){toast(error.message);}};
$('#print-button').onclick=()=>{
  const params=sheetParams();
  if(params.has('group')) params.set('group_label',$('#group-filter').selectedOptions[0].textContent);
  window.open('/print?'+params,'_blank','noopener');
};
function acceptPublication(pub) {
  ui.publication.epoch++;
  state={...state,publication:pub}; updatePublication();
}
async function pollPublication() {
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
    acceptPublication(publication); pollPublication();
  } catch(error) { toast(error.message); }
  finally { ui.publication.starting=false; updatePublication(); }
};
window.addEventListener('beforeunload',e=>{
  const dirty=Object.entries(ui.editors).some(([kind,editor])=>$('#'+kind+'-dialog').open&&(editor.dirty||editor.saving));
  if(dirty) {e.preventDefault();e.returnValue='';}
});
load().catch(()=>{});

$('#schedule-table').addEventListener('dragstart', e => {
  const card=e.target.closest('[data-lesson]');
  if(card){e.dataTransfer.setData('application/x-schedule-lesson',card.dataset.lesson);e.dataTransfer.effectAllowed='move';}
});
$('#schedule-table').addEventListener('dragover',e=>{
  const cell=e.target.closest('[data-drop-day]');
  if(cell&&[...e.dataTransfer.types].includes('application/x-schedule-lesson')){e.preventDefault();e.dataTransfer.dropEffect='move';}
});
$('#schedule-table').addEventListener('drop', async e=>{
  const cell=e.target.closest('[data-drop-day]'),id=e.dataTransfer.getData('application/x-schedule-lesson');
  if(!cell||!id)return;e.preventDefault();
  const original=state.lessons.find(l=>l.id===id);if(!original)return;
  const {id:ignore,...data}=original;
  data.day=cell.dataset.dropDay;data.slot=Number(cell.dataset.dropSlot);
  if(data.groups.length===1)data.groups=[cell.dataset.dropGroup];
  try{await api('/api/planner/lessons/'+id,'PUT',data);await load();toast(data.groups.length>1?'Общее занятие перенесено для всех его групп':'Занятие перенесено');}
  catch(error){await confirmAction('Не удалось перенести занятие',error.message+(error.conflicts?.length?' '+error.conflicts.map(c=>c.subject+': '+c.reasons.join('; ')).join('. '):''),'Понятно');}
});

$('#refresh-button').onclick=async()=>{try{await load();toast('Черновик обновлён');}catch(error){toast(error.message);}};

$('#rail-settings').onclick=()=>$('#settings-button').click();

function resourceWarning(lesson) {
  const checks=state.resource_checks?.[lesson.id];
  const labels=[];
  for(const kind of ['teacher','room']) if(['unverified','ambiguous','missing'].includes(checks?.[kind]?.status)) labels.push(kind==='teacher'?'преподаватель':'аудитория');
  return labels.length ? `<span class="lesson-detail resource-warning">Не проверено: ${esc(labels.join(', '))}</span>` : '';
}
function updateResourceStatus() {
  for(const kind of ['teacher','room']) {
    const id=field(kind+'_id').value,text=field(kind).value.trim();
    const catalog=ui.editors.lesson.resources[kind==='teacher'?'teachers':'rooms'];
    const record=catalog.find(r=>r.id===id);
    const key=s=>s.normalize('NFKC').trim().replace(/\s+/gu,' ').toLocaleLowerCase();
    const matches=catalog.filter(r=>[r.name,...r.aliases].some(label=>key(label)===key(text)));
    const message=kind==='room'&&(field('format').value==='дистанционно'||record?.virtual) ? 'Физическая аудитория не требуется.' : record ? 'Выбрана запись: '+record.name+' · '+(record.description||record.id) : !text ? 'Не указано — пересечения ресурса не проверяются.' : matches.length===1 ? 'При сохранении будет связан ID: '+matches[0].id : matches.length>1 ? 'Неоднозначное имя — выберите запись справочника. Пока не проверено.' : 'Нет в справочнике — пересечения ресурса не проверяются.';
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
