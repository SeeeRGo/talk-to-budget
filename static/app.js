const form = document.querySelector('#form');
const field = document.querySelector('#question');
const mic = document.querySelector('#mic');
const send = document.querySelector('#send');
const state = document.querySelector('#state');
const speech = document.querySelector('#speech');
const messages = document.querySelector('#messages');
const source = document.querySelector('#source');
const history = [];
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

async function speak(text) {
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
      while (!request.signal.aborted && speech.checked) {
        const {done, value} = await reader.read();
        if (done) break;
        const bytes = new Uint8Array(tail.length + value.length);
        bytes.set(tail);
        bytes.set(value, tail.length);
        const samples = bytes.length >> 1;
        tail = bytes.slice(samples * 2);
        if (!samples || request.signal.aborted || !speech.checked) continue;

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
    if (!started && !request.signal.aborted && speech.checked && 'speechSynthesis' in window) {
      const utterance = new SpeechSynthesisUtterance(clean);
      utterance.lang = 'ru-RU';
      speechSynthesis.speak(utterance);
    }
  } finally {
    if (speechRequest === request) speechRequest = null;
  }
}

fetch('/api/source').then(r => r.json()).then(({demo, live, speech: serverSpeech}) => {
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
    for (const name of data.columns) {
      const heading = document.createElement('th');
      heading.scope = 'col';
      heading.textContent = name;
      header.append(heading);
    }
    const body = table.createTBody();
    for (const cells of data.rows) {
      const row = body.insertRow();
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
  try {
    const response = await fetch('/api/ask', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({question, history: history.slice(-8), context})
    });
    const result = await response.json();
    message.textContent = result.error || result.text;
    if (result.headline) {
      const heading = document.createElement('h2');
      heading.className = 'answer-headline';
      heading.textContent = result.headline;
      wait.prepend(heading);
    }
    if (result.context) context = result.context;
    if (result.tables?.length) addTables(wait, result.tables);
    if (result.tools?.length || result.demo || result.source) {
      history.push(question);
      const provenance = document.createElement('footer');
      provenance.textContent = result.source || (result.demo ? 'Учебные операции' : `ЮKassa MCP · ${result.tools.join(', ')}`);
      if (result.model) provenance.textContent += ` · ${result.model}`;
      provenance.textContent += ` · ${((performance.now() - started) / 1000).toLocaleString('ru-RU', {maximumFractionDigits: 2})} с`;
      if (result.metrics.length) chart(wait, result.metrics);
      wait.append(provenance);
    }
    if (!spoken && speech.checked) speak(result.error || result.text);
    return result.error || result.text;
  } catch {
    message.textContent = 'Сервер приложения недоступен. Попробуйте снова.';
    return message.textContent;
  } finally {
    busy = send.disabled = false;
    state.textContent = liveVoice.current?.started && !liveVoice.current.closing ? 'GPT-Live слушает…' : idle;
    wait.scrollIntoView({block: 'start'});
  }
}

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
