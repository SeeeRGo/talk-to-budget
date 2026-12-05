const form = document.querySelector('#form');
const field = document.querySelector('#question');
const mic = document.querySelector('#mic');
const send = document.querySelector('#send');
const state = document.querySelector('#state');
const speech = document.querySelector('#speech');
const messages = document.querySelector('#messages');
const source = document.querySelector('#source');
const history = [];
const notesPanel = document.querySelector('#notes');
const notesToggle = document.querySelector('#notes-toggle');
const notesList = document.querySelector('#notes-list');
let noteKey = null;
let latestReport = null;
let latestAnswer = null;
let briefAnswers = false;
let visibleResults = null;

function getNotes() {
  try { return noteKey ? JSON.parse(localStorage.getItem(noteKey) || '[]') : []; }
  catch { return []; }
}

function writeNotes(notes) {
  try {
    if (!noteKey) return false;
    localStorage.setItem(noteKey, JSON.stringify(notes));
    return true;
  } catch { return false; }
}

function renderNotes() {
  const notes = getNotes();
  notesToggle.textContent = notes.length ? `Заметки (${notes.length})` : 'Заметки';
  notesList.replaceChildren();
  if (!notes.length) {
    const empty = document.createElement('li');
    empty.textContent = 'Скажите «Сохрани этот вывод» после ответа или продиктуйте заметку.';
    notesList.append(empty);
  }
  for (const note of notes) {
    const item = document.createElement('li');
    const details = document.createElement('details');
    const title = document.createElement('summary');
    title.textContent = note.title;
    details.append(title);
    if (note.report) {
      const report = document.createElement('p');
      report.className = 'note-report';
      report.textContent = [note.report.question, note.report.text, note.report.source].filter(Boolean).join('\n\n');
      details.append(report);
      addTables(details, note.report.tables || []);
    }
    const date = document.createElement('small');
    date.textContent = new Date(note.created).toLocaleString('ru-RU', {timeZone: 'Europe/Samara'});
    const copy = document.createElement('button');
    copy.type = 'button';
    copy.textContent = 'Скопировать';
    copy.addEventListener('click', async () => {
      const tables = (note.report?.tables || []).map(t =>
        [t.title, t.columns.join(' · '), ...t.rows.map(row => row.join(' · '))].join('\n'));
      try {
        await navigator.clipboard.writeText([note.title, note.report?.question, note.report?.text,
          note.report?.source, ...tables].filter(Boolean).join('\n\n'));
        state.textContent = 'Заметка скопирована.';
      } catch { state.textContent = 'Не удалось скопировать заметку.'; }
    });
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.textContent = 'Удалить';
    remove.addEventListener('click', () => {
      if (writeNotes(getNotes().filter(entry => entry.id !== note.id))) renderNotes();
    });
    item.append(details, date, copy, remove);
    notesList.append(item);
  }
}

function showNotes(open) {
  notesPanel.hidden = !open;
  notesToggle.setAttribute('aria-expanded', String(open));
  if (open) {
    renderNotes();
    notesPanel.scrollIntoView({block: 'start'});
  }
}

notesToggle.addEventListener('click', () => showNotes(notesPanel.hidden));

function saveNote(title, report) {
  title = title.trim() || report?.headline || report?.question;
  if (!title) return 'Сначала задайте вопрос или продиктуйте текст заметки.';
  const notes = getNotes();
  if (notes.length >= 100) return 'В браузере уже 100 заметок. Удалите одну, чтобы сохранить новую.';
  if (!writeNotes([{id: crypto.randomUUID(), title, report, created: Date.now()}, ...notes])) {
    return 'Браузер не смог сохранить заметку.';
  }
  renderNotes();
  return `Сохранил заметку «${title}» в этом браузере.`;
}

function setAnswerFormat(answer, brief) {
  answer.box.classList.toggle('brief-answer', brief);
  answer.box.classList.remove('show-operations');
  answer.message.textContent = brief ? answer.conclusion : answer.text;
}

function workspaceAction({workspace, position, count, note, include_id}) {
  if (workspace === 'brief_answers' || workspace === 'full_answers') {
    briefAnswers = workspace === 'brief_answers';
    if (latestAnswer) {
      setAnswerFormat(latestAnswer, briefAnswers);
      return briefAnswers ? latestAnswer.conclusion : latestAnswer.text;
    }
    return briefAnswers ? 'Буду отвечать только выводом.' : 'Вернул подробные ответы.';
  }
  if (workspace === 'save_note') return saveNote(note, latestReport);
  if (workspace === 'open_notes') {
    showNotes(true);
    const notes = getNotes();
    return notes.length ? `Заметок: ${notes.length}. Последние: ${notes.slice(0, 3).map(n => n.title).join('; ')}.`
      : 'Заметок пока нет.';
  }
  if (!visibleResults) return 'Сначала запросите список операций или отчёт с таблицей.';
  if (workspace === 'open_results') visibleResults.box.classList.add('show-operations');
  for (const details of visibleResults.box.querySelectorAll('.operation-table')) details.open = true;
  const {records} = visibleResults;
  if (workspace === 'open_results') return `Открыл таблицу. Строк: ${records.length}. Скажите «Прочитай первые три».`;
  const start = workspace === 'next_results' ? visibleResults.cursor : workspace === 'operation_details' ? position - 1 : 0;
  if (start >= records.length) return `В таблице всего ${records.length} строк.`;
  const end = Math.min(records.length, start + (workspace === 'operation_details' ? 1 : count));
  visibleResults.cursor = end;
  return records.slice(start, end).map(({columns, row}, index) => {
    const fields = columns.flatMap((column, i) => column.startsWith('ID') && !include_id ? [] : [`${column}: ${row[i]}`]);
    return `Строка ${start + index + 1}. ${fields.join(', ')}.`;
  }).join(' ');
}
let context = null;
const idle = 'Даты и время · Самара';
let first = true;
let busy = false;
let liveAvailable = false;
let serverSpeechAvailable = false;

let audioContext;
const playing = new Set();
let speechRequest;

function stopSpeaking() {
  speechRequest?.abort();
  speechRequest = null;
  for (const playback of playing) playback.stop();
  playing.clear();
  if ('speechSynthesis' in window) speechSynthesis.cancel();
}

function unlockAudio() {
  const Context = window.AudioContext || window.webkitAudioContext;
  if (!Context) return;
  audioContext ||= new Context();
  if (audioContext.state !== 'running') audioContext.resume().catch(() => {});
}

async function speak(text, requested = false) {
  const canPlay = () => requested || speech.checked;
  const clean = text.replace(/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/gi, '').slice(0, 2400);
  const request = new AbortController();
  speechRequest = request;
  let started = false;
  try {
    if (!serverSpeechAvailable || !audioContext) throw new Error('Server audio unavailable');
    const response = await fetch('/api/speech', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({text: clean}), signal: request.signal
    });
    if (!response.ok) throw new Error('Speech generation failed');
    if (!response.body) throw new Error('Streaming audio unavailable');
    const reader = response.body.getReader();
    let nextStart = 0;
    let tail = new Uint8Array();
    try {
      while (!request.signal.aborted && canPlay()) {
        const {done, value} = await reader.read();
        if (done) break;
        const bytes = new Uint8Array(tail.length + value.length);
        bytes.set(tail);
        bytes.set(value, tail.length);
        const samples = bytes.length >> 1;
        tail = bytes.slice(samples * 2);
        if (!samples || request.signal.aborted || !canPlay()) continue;

        const data = new DataView(bytes.buffer);
        const buffer = audioContext.createBuffer(1, samples, 24000);
        const channel = buffer.getChannelData(0);
        for (let i = 0; i < samples; i++) channel[i] = data.getInt16(i * 2, true) / 32768;
        const playback = audioContext.createBufferSource();
        playback.buffer = buffer;
        playback.connect(audioContext.destination);
        playback.onended = () => playing.delete(playback);
        if (nextStart <= audioContext.currentTime) nextStart = audioContext.currentTime + 0.08;
        playback.start(nextStart);
        started = true;
        nextStart += buffer.duration;
        playing.add(playback);
      }
    } finally {
      await reader.cancel().catch(() => {});
    }
  } catch {
    if (!started && !request.signal.aborted && canPlay() && 'speechSynthesis' in window) {
      const utterance = new SpeechSynthesisUtterance(clean);
      utterance.lang = 'ru-RU';
      speechSynthesis.speak(utterance);
    }
  } finally {
    if (speechRequest === request) speechRequest = null;
  }
}

fetch('/api/source').then(r => r.json()).then(({demo, live, speech: serverSpeech}) => {
  noteKey = demo ? 'cashier-notes-demo-v1' : 'cashier-notes-store-v1';
  renderNotes();
  liveAvailable = live;
  serverSpeechAvailable = serverSpeech;
  if (demo) {
    source.textContent = 'Демо · учебные данные';
    document.querySelector('.intro p').textContent = 'Учебная история для сравнения периодов, разбора оборота, маржи и возвратов.';
  }
}).catch(() => { source.textContent = 'Источник недоступен'; })
  .finally(() => { mic.disabled = false; });

function add(text, kind) {
  const box = document.createElement('article');
  box.className = kind;
  const paragraph = document.createElement('p');
  paragraph.className = 'message';
  paragraph.textContent = text;
  box.append(paragraph);
  messages.append(box);
  return box;
}

function chart(box, metrics) {
  const container = document.createElement('div');
  container.className = 'chart';
  const max = Math.max(1, ...metrics.map(([, count]) => count));
  for (const [label, count] of metrics) {
    if (!count) continue;
    const row = document.createElement('div');
    row.className = 'bar';
    const name = document.createElement('span');
    const value = document.createElement('span');
    const meter = document.createElement('meter');
    name.textContent = label;
    value.textContent = count;
    meter.max = max;
    meter.value = count;
    meter.setAttribute('aria-label', label);
    row.append(name, meter, value);
    container.append(row);
  }
  box.append(container);
}

function addTables(box, tables) {
  let position = 0;
  for (const data of tables) {
    if (!data.rows.length) continue;
    const details = document.createElement('details');
    details.className = 'operation-table';
    const summary = document.createElement('summary');
    summary.textContent = `${data.title} (${data.rows.length})`;
    const wrapper = document.createElement('div');
    wrapper.className = 'operation-scroll';
    const table = document.createElement('table');
    table.setAttribute('aria-label', data.title);
    const header = table.createTHead().insertRow();
    for (const name of ['№', ...data.columns]) {
      const heading = document.createElement('th');
      heading.scope = 'col';
      heading.textContent = name;
      header.append(heading);
    }
    const body = table.createTBody();
    for (const cells of data.rows) {
      const row = body.insertRow();
      row.insertCell().textContent = ++position;
      for (const value of cells) row.insertCell().textContent = value;
    }
    wrapper.append(table);
    details.append(summary, wrapper);
    box.append(details);
  }
}

async function ask(raw, spoken = false) {
  const question = raw.trim();
  if (!question || busy) return 'Дождитесь ответа на предыдущий вопрос.';
  busy = send.disabled = true;
  if (first) {
    document.querySelector('#intro').hidden = true;
    first = false;
  }
  field.value = '';
  stopSpeaking();
  if (!spoken && speech.checked) unlockAudio();
  add(question, 'user');
  const wait = add('Проверяю историю операций…', 'answer');
  const message = wait.firstChild;
  wait.scrollIntoView({block: 'center'});
  state.textContent = 'Обрабатываю вопрос…';
  const started = performance.now();
  let scrollTarget = wait;
  try {
    const response = await fetch('/api/ask', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({question, history: history.slice(-8), context})
    });
    const result = await response.json();
    if (result.action) {
      const reply = workspaceAction(result.action);
      if (latestAnswer && ['brief_answers', 'full_answers'].includes(result.action.workspace)) {
        wait.remove();
        scrollTarget = latestAnswer.box;
        if (!spoken && speech.checked) speak(reply);
        return reply;
      }
      if (result.action.workspace === 'open_notes') scrollTarget = notesPanel;
      if (result.action.workspace === 'open_results' && visibleResults) scrollTarget = visibleResults.box;
      message.textContent = reply;
      if (!spoken && speech.checked) speak(reply);
      return reply;
    }
    message.textContent = result.error || result.text;
    if (result.headline) {
      const heading = document.createElement('h2');
      heading.className = 'answer-headline';
      heading.textContent = result.headline;
      wait.prepend(heading);
    }
    if (result.context) context = result.context;
    if (result.tables?.some(table => table.rows.length)) {
      addTables(wait, result.tables);
      visibleResults = {box: wait, cursor: 0, records: result.tables.flatMap(table =>
        table.rows.map(row => ({columns: table.columns, row})))};
    }
    if (result.tools?.length || result.demo || result.source) {
      history.push(question);
      const provenance = document.createElement('footer');
      provenance.textContent = result.source || (result.demo ? 'Учебные операции' : `ЮKassa MCP · ${result.tools.join(', ')}`);
      if (result.model) provenance.textContent += ` · ${result.model}`;
      provenance.textContent += ` · ${((performance.now() - started) / 1000).toLocaleString('ru-RU', {maximumFractionDigits: 2})} с`;
      if (result.metrics.length) chart(wait, result.metrics);
      wait.append(provenance);
      if (response.ok && !result.error) {
        const report = {question, text: result.text, headline: result.headline,
          source: provenance.textContent, tables: result.tables};
        latestReport = report;
        latestAnswer = {box: wait, message, text: result.text, conclusion: result.conclusion || result.headline || result.text};
        setAnswerFormat(latestAnswer, briefAnswers);
        const bookmark = document.createElement('button');
        bookmark.type = 'button';
        bookmark.className = 'save-note';
        bookmark.textContent = 'Сохранить вывод';
        bookmark.addEventListener('click', () => { state.textContent = saveNote('', report); });
        wait.append(bookmark);
      }
    }
    const conclusion = briefAnswers && result.conclusion;
    if (!spoken && speech.checked) speak(result.error || conclusion || result.text);
    return result.error || conclusion || result.headline || result.text;
  } catch {
    message.textContent = 'Сервер приложения недоступен. Попробуйте снова.';
    return message.textContent;
  } finally {
    busy = send.disabled = false;
    state.textContent = liveVoice.current?.started && !liveVoice.current.closing ? 'GPT-Live слушает…' : idle;
    scrollTarget.scrollIntoView({block: 'start'});
  }
}

const helpButton = document.querySelector('#help-button');
helpButton.addEventListener('click', async () => {
  if (busy) return;
  stopSpeaking();
  if (liveVoice.current) liveVoice.stop();
  unlockAudio();
  helpButton.disabled = true;
  try {
    const response = await fetch('/api/help');
    if (!response.ok) throw Error('Help unavailable');
    const {text} = await response.json();
    const instruction = add(text, 'answer');
    instruction.scrollIntoView({block: 'start'});
    await speak(text, true);
  } catch {
    state.textContent = 'Инструкция недоступна. Попробуйте снова.';
  } finally {
    helpButton.disabled = false;
  }
});

form.addEventListener('submit', event => {
  event.preventDefault();
  ask(field.value);
});
document.querySelectorAll('.suggestions button').forEach(button => {
  button.addEventListener('click', () => ask(button.textContent));
});

const liveVoice = new LiveVoice(question => ask(question, true), (message, active) => {
  mic.setAttribute('aria-pressed', String(active));
  mic.setAttribute('aria-label', active ? 'Завершить голосовой сеанс' : 'Начать голосовой сеанс');
  mic.title = mic.getAttribute('aria-label');
  state.textContent = message;
}, () => speech.checked);
speech.addEventListener('change', () => {
  liveVoice.setOutputEnabled(speech.checked);
  if (speech.checked) unlockAudio();
  else stopSpeaking();
});
mic.addEventListener('click', () => {
  if (liveVoice.current) {
    liveVoice.stop();
    return;
  }
  if (!liveAvailable || !navigator.mediaDevices?.getUserMedia || !window.RTCPeerConnection) {
    state.textContent = 'GPT-Live недоступен. Можно задать вопрос текстом.';
    field.focus();
    return;
  }
  if (busy) return;
  stopSpeaking();
  liveVoice.start();
});
window.addEventListener('pagehide', () => liveVoice.stop());
