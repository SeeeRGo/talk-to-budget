class LiveVoice {
  constructor(onQuestion, onStatus, getOutputEnabled) {
    this.onQuestion = onQuestion;
    this.onStatus = onStatus;
    this.getOutputEnabled = getOutputEnabled;
    this.current = null;
  }

  async start() {
    const session = {calls: new Set(), started: false, closing: false};
    this.current = session;
    this.onStatus('Подключаю GPT-Live…', true);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {echoCancellation: true, noiseSuppression: true}
      });
      if (this.current !== session) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      session.stream = stream;
      const peer = session.peer = new RTCPeerConnection();
      const audio = session.audio = new Audio();
      audio.autoplay = true;
      audio.muted = !this.getOutputEnabled();
      peer.ontrack = ({track}) => {
        audio.srcObject = new MediaStream([track]);
        audio.play().catch(() => {
          this.onStatus('Нажмите на страницу, чтобы включить звук.', true);
          document.addEventListener('click', () => audio.play().catch(() => {}), {once: true});
        });
      };
      for (const track of stream.getAudioTracks()) peer.addTrack(track, stream);

      const channel = session.channel = peer.createDataChannel('oai-events');
      channel.onmessage = ({data}) => this.handle(session, data);
      channel.onclose = () => this.release(session, 'Голосовой сеанс завершён.');
      peer.onconnectionstatechange = () => {
        if (peer.connectionState === 'failed') this.release(session, 'Голосовое соединение прервалось.');
      };
      await peer.setLocalDescription(await peer.createOffer());
      await this.waitForIce(peer);
      if (this.current !== session) return;
      const response = await fetch('/api/live', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({sdp: peer.localDescription.sdp})
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error);
      if (this.current !== session) return;
      await peer.setRemoteDescription({type: 'answer', sdp: result.sdp});
      if (this.current === session && !session.started) {
        session.connectionTimer = setTimeout(() => {
          this.release(session, 'GPT-Live не ответил. Попробуйте подключиться снова.');
        }, 15000);
      }
    } catch (error) {
      const message = error.name === 'NotAllowedError'
        ? 'Разрешите доступ к микрофону в браузере.'
        : 'Не удалось подключить GPT-Live. Можно продолжить текстом.';
      this.release(session, message);
    }
  }

  waitForIce(peer) {
    if (peer.iceGatheringState === 'complete') return Promise.resolve();
    return new Promise((resolve, reject) => {
      const timeout = setTimeout(() => {
        peer.removeEventListener('icegatheringstatechange', onState);
        reject(new Error('ICE gathering timed out'));
      }, 10000);
      function onState() {
        if (peer.iceGatheringState !== 'complete') return;
        clearTimeout(timeout);
        peer.removeEventListener('icegatheringstatechange', onState);
        resolve();
      }
      peer.addEventListener('icegatheringstatechange', onState);
      onState();
    });
  }

  handle(session, raw) {
    if (this.current !== session) return;
    let event;
    try { event = JSON.parse(raw); } catch { return; }
    if (event.type === 'session.started') {
      session.started = true;
      clearTimeout(session.connectionTimer);
      session.lifetime = setTimeout(() => this.stop(), 5 * 60 * 1000);
      this.onStatus('GPT-Live слушает…', true);
    } else if (event.type === 'session.closed') {
      this.release(session, 'Голосовой сеанс завершён.');
    } else if (event.type === 'error') {
      this.release(session, 'Ошибка GPT-Live. Можно продолжить текстом.');
    } else if (event.type === 'response.event' && event.event?.type === 'response.output_item.done') {
      const item = event.event.item;
      if (item?.type === 'function_call' && item.name === 'ask_store_analytics' && !session.closing) {
        this.runTool(session, item);
      }
    }
  }

  async runTool(session, item) {
    if (!item.call_id || session.calls.has(item.call_id)) return;
    session.calls.add(item.call_id);
    let answer = 'Не удалось разобрать вопрос. Попроси пользователя повторить.';
    try {
      const {question} = JSON.parse(item.arguments);
      if (typeof question === 'string' && question.trim() && question.length <= 800) {
        answer = await this.onQuestion(question);
      }
    } catch {
      // Send a tool result even when the arguments are unusable.
    }
    if (this.current !== session || session.closing || session.channel.readyState !== 'open') return;
    session.channel.send(JSON.stringify({type: 'response.item.create', item: {
      type: 'function_call_output', call_id: item.call_id,
      output: JSON.stringify({answer: answer.slice(0, 3000)})
    }}));
    session.channel.send(JSON.stringify({type: 'response.create'}));
  }

  setOutputEnabled(enabled) {
    const audio = this.current?.audio;
    if (audio) {
      audio.muted = !enabled;
      if (enabled && audio.srcObject) audio.play().catch(() => {});
    }
  }

  stop() {
    const session = this.current;
    if (!session || session.closing) return;
    session.closing = true;
    session.stream?.getTracks().forEach(track => track.stop());
    if (session.started && session.channel.readyState === 'open') {
      session.channel.send(JSON.stringify({type: 'session.close'}));
      session.closeTimer = setTimeout(() => this.release(session, 'Голосовой сеанс завершён.'), 1500);
    } else {
      this.release(session, 'Голосовой сеанс завершён.');
    }
  }

  release(session, message) {
    if (this.current !== session) return;
    this.current = null;
    clearTimeout(session.connectionTimer);
    clearTimeout(session.closeTimer);
    clearTimeout(session.lifetime);
    session.stream?.getTracks().forEach(track => track.stop());
    session.channel?.close();
    session.peer?.close();
    if (session.audio) session.audio.srcObject = null;
    this.onStatus(message, false);
  }
}
