const form = document.querySelector('#form');
const field = document.querySelector('#question');
const mic = document.querySelector('#mic');
const send = document.querySelector('#send');
const state = document.querySelector('#state');
const speech = document.querySelector('#speech');
const messages = document.querySelector('#messages');
const source = document.querySelector('#source');
const history = [];
const idle = 'Даты и время · Самара';
let first = true;
let busy = false;

fetch('/api/source').then(r => r.json()).then(({demo}) => {
  if (demo) {
    source.textContent = 'Демо · учебные данные';
    document.querySelector('.intro p').textContent = 'Учебная история для сравнения периодов, разбора оборота, маржи и возвратов.';
  }
}).catch(() => { source.textContent = 'Источник недоступен'; });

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

async function ask(raw, spoken = false) {
  const question = raw.trim();
  if (!question || busy) return;
  busy = send.disabled = true;
  if (first) {
    document.querySelector('#intro').hidden = true;
    first = false;
  }
  field.value = '';
  if ('speechSynthesis' in window) speechSynthesis.cancel();
  add(question, 'user');
  const wait = add('Проверяю историю операций…', 'answer');
  wait.scrollIntoView({block: 'center'});
  state.textContent = 'Обрабатываю вопрос…';
  const started = performance.now();
  try {
    const response = await fetch('/api/ask', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({question, history: history.slice(-8)})
    });
    const result = await response.json();
    wait.firstChild.textContent = result.error || result.text;
    if (result.tools?.length || result.demo || result.source) {
      history.push(question);
      const provenance = document.createElement('footer');
      provenance.textContent = result.source || (result.demo ? 'Учебные операции' : `ЮKassa MCP · ${result.tools.join(', ')}`);
      if (result.model) provenance.textContent += ` · ${result.model}`;
      provenance.textContent += ` · ${((performance.now() - started) / 1000).toLocaleString('ru-RU', {maximumFractionDigits: 2})} с`;
      if (result.metrics.length) chart(wait, result.metrics);
      wait.append(provenance);
    }
    if ((speech.checked || spoken) && 'speechSynthesis' in window) {
      const voice = new SpeechSynthesisUtterance((result.error || result.text).replace(/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/gi, ''));
      voice.lang = 'ru-RU';
      speechSynthesis.speak(voice);
    }
  } catch {
    wait.firstChild.textContent = 'Сервер приложения недоступен. Проверьте, запущен ли он, и повторите вопрос.';
  } finally {
    busy = send.disabled = false;
    state.textContent = idle;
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

const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
if (Recognition) {
  const recognition = new Recognition();
  recognition.lang = 'ru-RU';
  recognition.onresult = event => ask(event.results[0][0].transcript, true);
  recognition.onstart = () => {
    mic.setAttribute('aria-pressed', 'true');
    mic.setAttribute('aria-label', 'Остановить запись');
    state.textContent = 'Слушаю…';
  };
  recognition.onend = () => {
    mic.setAttribute('aria-pressed', 'false');
    mic.setAttribute('aria-label', 'Включить микрофон');
    if (state.textContent === 'Слушаю…') state.textContent = idle;
  };
  recognition.onerror = event => {
    state.textContent = event.error === 'not-allowed'
      ? 'Разрешите доступ к микрофону в браузере.'
      : 'Голос не распознан. Повторите или введите текст.';
  };
  mic.addEventListener('click', () => {
    if (busy) return;
    try {
      if (mic.getAttribute('aria-pressed') === 'true') recognition.stop();
      else {
        if ('speechSynthesis' in window) speechSynthesis.cancel();
        recognition.start();
      }
    } catch {
      state.textContent = 'Микрофон уже запускается.';
    }
  });
} else {
  mic.addEventListener('click', () => {
    state.textContent = 'Этот браузер не поддерживает диктовку. Введите вопрос текстом.';
    field.focus();
  });
}
